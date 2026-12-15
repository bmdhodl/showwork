"""Append-only claims ledger and session lifecycle.

Layout (under the project root):
    .showwork/
      sessions/<id>.jsonl       session.start / session.finish for one session
      claims/<id>.jsonl         claims and retractions for one session
      snapshots/<id>.json       tree snapshot taken at session.start
      claims-YYYY-MM-DD.jsonl   legacy shared day file (read, not written)
      sessions.jsonl            legacy shared session file (read, not written)

New writes go to per-session files so two agents never share a path.
Readers still load the legacy files. Records are never rewritten.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from .checks import apply_append_retractions, evaluate_records, gaps_payload, validate_check_shape
from .snapshot import (
    escape_result,
    merge_undeclared,
    snapshot_file,
    split_base_matches,
    undeclared_results,
    unreferenced_artifacts,
    write_tree_snapshot,
    validate_ignore_patterns,
    scope_from_events,
    IGNORE_SEMANTIC,
)

LEDGER_DIRNAME = ".showwork"
ROOT_ENV = "SHOWWORK_ROOT"
GENESIS_PREFIX = "showwork:genesis:"
# Ledger day files are claims-YYYY-MM-DD.jsonl only. Reject anything else so a
# hostile --date cannot turn claims_path into a multi-segment escape.
_CLAIMS_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SESSION_STEM_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_SESSION_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_RESERVED = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

# Appends are usually serialized within one agent process. Cache the last
# record hash for that hot path, while using file metadata to notice an append
# from another process and fall back to the full, correctness-first scan.
# The cache is an optimization only: audit remains the authority for ledger
# integrity, and a changed file that is not noticed by the filesystem still
# produces a broken chain on the next audit.
_PREV_HASH_CACHE: dict[Path, tuple[int, int, str]] = {}


def resolve_root(root: str | Path | None = None) -> Path:
    """Resolve a project root to the checkout that will commit the receipt.

    Linked worktrees keep their own working tree. Receipts live there so they
    ship with the branch. Two agents in two worktrees then write two paths.
    Non-git temporary directories remain valid roots for isolated tests.
    """
    if root:
        candidate = Path(root).resolve()
    else:
        env = os.environ.get(ROOT_ENV)
        candidate = Path(env).resolve() if env else Path.cwd().resolve()
    if not candidate.exists():
        return candidate

    git_marker = candidate / ".git"
    if not git_marker.exists():
        return candidate
    try:
        show_top = _git_value(candidate, "--show-toplevel")
    except (FileNotFoundError, subprocess.CalledProcessError, OSError) as exc:
        # Preserve non-git roots such as pytest's tmp_path. A linked worktree
        # has a .git file; if Git cannot resolve it, fail before writing.
        if git_marker.is_file():
            raise RuntimeError(
                f"cannot resolve git toplevel for {candidate}: {exc}"
            ) from exc
        return candidate

    return Path(show_top).resolve()


def _git_value(root: Path, flag: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", flag],
        check=True,
        capture_output=True,
        text=True,
    )
    value = result.stdout.strip()
    if not value:
        raise RuntimeError(f"git rev-parse {flag} returned no path for {root}")
    return value


def session_file_stem(session: str) -> str:
    """Turn a session id into a single path component.

    Two agents that share a slug still collide. Distinct slugs must map to
    distinct files: when sanitization or truncation would collide distinct
    inputs, prefix the stem with h- and a short hash of the original id so
    the stem stays injective.
    Empty ids, path separators, and Windows reserved device names are rejected
    or rewritten, never joined.
    """
    original = session if session is not None else ""
    raw = original.strip()
    if not raw:
        raise ValueError("session id is empty")
    if raw in {".", ".."}:
        raise ValueError(f"session id is not a safe file stem: {session!r}")
    cleaned = _SESSION_UNSAFE_RE.sub("-", raw).strip(".-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    base = cleaned.split(".")[0].lower()
    if cleaned.lower() in _WINDOWS_RESERVED or base in _WINDOWS_RESERVED:
        cleaned = f"sess-{cleaned}"
    digest = hashlib.sha256(original.encode("utf-8")).hexdigest()[:10]
    # Lossy when whitespace was stripped, characters were rewritten, reserved
    # names were prefixed, case differs, or the id was truncated.
    # Hashed stems live under h- so they cannot collide with an exact id,
    # including a lowercase id that looks like "{cleaned}-{digest}".
    lossy = cleaned != raw or len(raw) > 120 or original != raw or cleaned != cleaned.lower() or cleaned.lower().startswith("h-")
    if lossy:
        base = cleaned.lower()
        prefix = f"h-{digest}-"
        max_base = 120 - len(prefix)
        if len(base) > max_base:
            base = base[:max_base].rstrip(".-")
        cleaned = f"{prefix}{base}" if base else f"h-{digest}"
    if not cleaned or cleaned in {".", ".."} or not _SESSION_STEM_RE.fullmatch(cleaned):
        raise ValueError(f"session id is not a safe file stem: {session!r}")
    return cleaned


def has_minimum_proof(state: dict) -> bool:
    """True when the verify state has at least one non-skipped check result.

    Synthetic rows do not count. The checker writes those itself, so counting
    them would let a session with no claims at all and one unreferenced file
    close clean.
    """
    return any(
        r.get("status") != "skipped" and not r.get("synthetic")
        for r in state.get("results", [])
    )


def _record_belongs_to_session(rec: dict, session: str) -> bool:
    if rec.get("session") == session:
        return True
    retracts = rec.get("retracts")
    return isinstance(retracts, dict) and retracts.get("session") == session


_ClaimFiles = list[tuple[Path, Path, Path, list[dict]]]


def _existing_session_jsonl(folder: Path, session: str, current: Path, *,
                            claim_files: _ClaimFiles | None = None) -> Path | None:
    """Reuse a leftover file for this session instead of splitting the stem.

    If the current stem already has a file, keep writing there. If not, and
    exactly one other jsonl already holds this session, keep appending there.
    """
    if current.is_file():
        owners: set[str] = set()
        records = (_read_jsonl(current) if claim_files is None else next(
            (records for _, resolved, _, records in claim_files if resolved == current), []))
        for rec in records:
            name = rec.get("session")
            if isinstance(name, str) and name:
                owners.add(name)
            retracts = rec.get("retracts")
            if isinstance(retracts, dict):
                other = retracts.get("session")
                if isinstance(other, str) and other:
                    owners.add(other)
        if owners and session not in owners:
            raise ValueError(
                f"session file stem collides with existing ledger {current.name}"
            )
        return current
    if not folder.is_dir():
        return None
    found: list[Path] = []
    if claim_files is None:
        candidates = ((path, path.resolve(), folder, None)
                      for path in sorted(folder.glob("*.jsonl")))
    else:
        candidates = (row for row in claim_files if row[2] == folder)
    for path, resolved, _, records in candidates:
        if resolved == current:
            continue
        if any(_record_belongs_to_session(rec, session) for rec in (
                _read_jsonl(path) if records is None else records)):
            found.append(path)
        if len(found) > 1:
            return None
    if len(found) == 1:
        return found[0]
    return None


def _session_subdir_path(root: Path, subdir: str, session: str, *,
                         claim_files: _ClaimFiles | None = None) -> Path:
    base = ledger_dir(root).resolve()
    folder = (base / subdir).resolve()
    current = (folder / f"{session_file_stem(session)}.jsonl").resolve()
    existing = _existing_session_jsonl(folder, session, current, claim_files=claim_files)
    path = (existing or current).resolve()
    try:
        path.relative_to(folder)
        folder.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"session ledger path escapes ledger dir: {session!r}") from exc
    return path


def session_claims_path(root: Path, session: str) -> Path:
    return _session_subdir_path(root, "claims", session)


def session_events_path(root: Path, session: str) -> Path:
    return _session_subdir_path(root, "sessions", session)


def session_artifacts_dir(root: Path, session: str) -> Path:
    """Directory this session writes proof artifacts into.

    An artifact is an evidence file a claim points at. One directory per
    session lets `verify` tell proof from clutter: anything in here that no
    active claim names is dead weight that still ships in the PR.
    """
    base = ledger_dir(root).resolve()
    folder = (base / "artifacts").resolve()
    path = (folder / session_file_stem(session)).resolve()
    try:
        path.relative_to(folder)
        folder.relative_to(base)
    except ValueError as exc:
        raise ValueError(
            f"session artifacts path escapes ledger dir: {session!r}") from exc
    return path


def ledger_dir(root: Path) -> Path:
    return resolve_root(root) / LEDGER_DIRNAME


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def claims_path(root: Path, date_str: str | None = None) -> Path:
    """Path to a legacy day file. ``date_str`` MUST be YYYY-MM-DD when set.

    New claims write to ``session_claims_path``. This path remains for
    ``verify --date`` against historical day files and for tests that seed
    them. Unvalidated dates were joined as ``claims-{date}.jsonl``; values
    containing ``..`` / separators resolved outside ``.showwork/``.
    """
    label = date_str if date_str is not None else _today()
    if not _CLAIMS_DATE_RE.fullmatch(str(label)):
        raise ValueError(f"claims date must be YYYY-MM-DD, got {date_str!r}")
    base = ledger_dir(root).resolve()
    path = (base / f"claims-{label}.jsonl").resolve()
    try:
        path.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"claims path escapes ledger dir: {date_str!r}") from exc
    return path


def sessions_path(root: Path, session: str | None = None) -> Path:
    """Per-session events file, or the legacy shared file when session is None."""
    if session is not None:
        return session_events_path(root, session)
    return ledger_dir(root) / "sessions.jsonl"


def iter_claim_paths(root: Path) -> list[Path]:
    """Legacy day files plus per-session claim files, in a stable order."""
    directory = ledger_dir(root)
    files: list[Path] = []
    if directory.is_dir():
        files.extend(sorted(directory.glob("claims-*.jsonl")))
        claims_dir = directory / "claims"
        if claims_dir.is_dir():
            files.extend(sorted(claims_dir.glob("*.jsonl")))
    return files


def iter_session_event_paths(root: Path) -> list[Path]:
    """Legacy shared sessions file plus per-session event files."""
    directory = ledger_dir(root)
    files: list[Path] = []
    legacy = directory / "sessions.jsonl"
    if legacy.is_file():
        files.append(legacy)
    sessions_dir = directory / "sessions"
    if sessions_dir.is_dir():
        files.extend(sorted(sessions_dir.glob("*.jsonl")))
    return files


def iter_ledger_jsonl(root: Path) -> list[Path]:
    """Every chained JSONL under the ledger, including spec-v0.2 leftovers."""
    seen: set[Path] = set()
    files: list[Path] = []
    for path in [*iter_claim_paths(root), *iter_session_event_paths(root)]:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        files.append(path)
    return files


def line_hash(line: str) -> str:
    """SHA-256 of one record line's content. EOL-agnostic on purpose: the
    hash covers the stripped line, so an editor or checkout that only
    rewrites line endings does not break the chain, while any content
    change does."""
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


def genesis_hash(path: Path) -> str:
    """Anchor for the first record of a ledger file."""
    return hashlib.sha256((GENESIS_PREFIX + path.name).encode("utf-8")).hexdigest()


# --- record framing (shared with showwork.audit and js/showwork-audit) ---
#
# All three readers must agree byte-for-byte on where one record ends and the
# next begins, so the split rule and the JSON dialect live here and nowhere
# else. See SPEC.md, "Storage and framing".

_RECORD_SEP = re.compile(r"\r?\n")


def read_record_text(path: Path) -> str:
    r"""Read a ledger file as text with the BOM stripped and newlines left
    untranslated. ``Path.read_text`` opens in universal-newline mode, which
    folds a lone CR (and CRLF) into ``\n`` *before* any split runs — silently
    re-introducing the very segmentation divergence ``split_record_lines``
    exists to kill, since the JS auditor reads raw bytes and never translates.
    Reading bytes and decoding with ``utf-8-sig`` strips the BOM and keeps
    every ``\r`` and ``\n`` intact, so ``\r?\n`` is the *only* boundary rule.

    Raises ``ValueError`` (not bare ``UnicodeDecodeError``) when the file is
    not valid UTF-8 so verify/audit/append can surface a clear non-GREEN result
    or a clear write failure instead of an uncaught codec exception.
    """
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"ledger file {path.name} is not valid UTF-8: {e}") from e


def split_record_lines(text: str) -> list[str]:
    r"""Segment a ledger file into physical lines on LF or CRLF only, matching
    the JS auditor's ``text.split(/\r?\n/)``. Deliberately *not*
    ``str.splitlines()``: that also breaks on U+2028, U+2029, U+0085, VT, FF,
    the FS/GS/RS/US controls, and a lone CR — none of which a ``JSON.parse``
    reader treats as a boundary. Splitting on those would cut a JSON string
    that legitimately contains one, so the implementations would disagree on
    record counts, head hashes, and the line a break is reported at.
    Feed it text from ``read_record_text`` so newlines are untranslated."""
    return _RECORD_SEP.split(text)


def _reject_nonfinite(literal: str) -> float:
    """``json.loads`` calls this for the bare tokens ``NaN``, ``Infinity``, and
    ``-Infinity``. They are not valid JSON and ``JSON.parse`` rejects them, so
    raise to make both implementations treat such a line as a parse error (a
    pre-chain/YELLOW record), never a live record with a numeric ``prev``."""
    raise ValueError(f"non-standard JSON constant {literal!r}")


def strict_json_loads(line: str):
    """Parse one record line in the strict JSON dialect the JS auditor enforces:
    ``NaN``/``Infinity``/``-Infinity`` are parse errors, not values. Raises
    ``ValueError`` (``json.JSONDecodeError`` is a subclass) on any
    non-conforming line."""
    return json.loads(line, parse_constant=_reject_nonfinite)


def _record_lines(path: Path) -> list[str]:
    """The record lines of a ledger file: BOM-safe, blank and comment lines
    skipped, exactly the framing the reader uses."""
    if not path.is_file():
        return []
    lines = []
    for line in split_record_lines(read_record_text(path)):
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            lines.append(stripped)
    return lines


def _prev_hash(path: Path) -> str:
    key = path.resolve()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return genesis_hash(path)
    cached = _PREV_HASH_CACHE.get(key)
    fingerprint = (stat.st_size, stat.st_mtime_ns)
    if cached and cached[:2] == fingerprint:
        return cached[2]
    lines = _record_lines(path)
    previous = line_hash(lines[-1]) if lines else genesis_hash(path)
    _PREV_HASH_CACHE[key] = (*fingerprint, previous)
    return previous


# Same-machine simultaneous writers on one slug must serialize. Windows
# `open("a")` is seek-to-end plus write and can overwrite a whole record;
# POSIX O_APPEND is atomic for small writes, so Linux CI hid the loss.
# Lock the target file, read the chain head, then one os.write of the line.
_APPEND_LOCK_TIMEOUT_SECONDS = 10.0
_APPEND_LOCK_POLL_SECONDS = 0.01
_LOCKFILE_EXCLUSIVE = 0x00000002
_LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
_WINDOWS_LOCK_BUSY = frozenset({32, 33})  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
_WINDOWS_LOCK_API = None


def _open_append_fd(path: Path) -> int:
    flags = os.O_APPEND | os.O_WRONLY | os.O_CREAT
    binary = getattr(os, "O_BINARY", 0)
    if binary:
        flags |= binary
    return os.open(path, flags, 0o644)


def _is_lock_busy(exc: OSError) -> bool:
    if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
        return True
    return getattr(exc, "winerror", None) in _WINDOWS_LOCK_BUSY


def _windows_lock_api():
    """LockFileEx via msvcrt.get_osfhandle.

    ``msvcrt.locking`` cannot lock an empty file (locks cannot extend past
    EOF), and the first record of every session is written to an empty file.
    LockFileEx can lock past EOF, so it is the Windows exclusive lock that
    covers the first writer and every later one with the same mechanism.
    """
    global _WINDOWS_LOCK_API
    if _WINDOWS_LOCK_API is not None:
        return _WINDOWS_LOCK_API
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    lockfileex = kernel32.LockFileEx
    lockfileex.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(OVERLAPPED),
    ]
    lockfileex.restype = wintypes.BOOL
    unlockfileex = kernel32.UnlockFileEx
    unlockfileex.argtypes = [
        wintypes.HANDLE, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(OVERLAPPED),
    ]
    unlockfileex.restype = wintypes.BOOL
    _WINDOWS_LOCK_API = (msvcrt, ctypes, OVERLAPPED, lockfileex, unlockfileex)
    return _WINDOWS_LOCK_API


def _point_past_ledger_data(overlapped) -> None:
    # Windows byte-range locks are mandatory: a lock on byte 0 blocks every
    # read of it, including this writer's own chain-head read. Lock one byte
    # far past any ledger data instead, so readers never wait on the lock.
    overlapped.Offset = 0xFFFFFFFE
    overlapped.OffsetHigh = 0x7FFFFFFF


def _try_exclusive_lock(fd: int) -> None:
    if os.name == "nt":
        msvcrt, ctypes, overlapped_cls, lockfileex, _unlock = _windows_lock_api()
        handle = msvcrt.get_osfhandle(fd)
        overlapped = overlapped_cls()
        _point_past_ledger_data(overlapped)
        if not lockfileex(
            handle,
            _LOCKFILE_EXCLUSIVE | _LOCKFILE_FAIL_IMMEDIATELY,
            0,
            1,
            0,
            ctypes.byref(overlapped),
        ):
            err = ctypes.get_last_error()
            raise OSError(errno.EACCES, "ledger file is locked", None, err)
        return
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_exclusive_lock(fd: int) -> None:
    if os.name == "nt":
        msvcrt, ctypes, overlapped_cls, _lock, unlockfileex = _windows_lock_api()
        handle = msvcrt.get_osfhandle(fd)
        overlapped = overlapped_cls()
        _point_past_ledger_data(overlapped)
        unlockfileex(handle, 0, 1, 0, ctypes.byref(overlapped))
        return
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)


def _acquire_exclusive_lock(
    fd: int,
    path: Path,
    timeout: float | None = None,
) -> None:
    if timeout is None:
        timeout = _APPEND_LOCK_TIMEOUT_SECONDS
    deadline = time.monotonic() + timeout
    while True:
        try:
            _try_exclusive_lock(fd)
            return
        except OSError as exc:
            if not _is_lock_busy(exc):
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"could not lock ledger file {path} for append "
                    f"within {timeout:g}s"
                ) from exc
            time.sleep(_APPEND_LOCK_POLL_SECONDS)


def _append(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = _open_append_fd(path)
    try:
        _acquire_exclusive_lock(fd, path)
        try:
            # Read the head after the lock so concurrent writers chain
            # instead of forking off the same parent or overwriting.
            record["prev"] = _prev_hash(path)
            line = json.dumps(record, ensure_ascii=False)
            payload = (line + "\n").encode("utf-8")
            written = os.write(fd, payload)
            if written != len(payload):
                raise OSError(
                    f"short write to ledger file {path}: "
                    f"wrote {written} of {len(payload)} bytes"
                )
            stat = os.fstat(fd)
            _PREV_HASH_CACHE[path.resolve()] = (
                stat.st_size, stat.st_mtime_ns, line_hash(line),
            )
        finally:
            _release_exclusive_lock(fd)
    finally:
        os.close(fd)


def _read_jsonl(path: Path) -> list[dict]:
    """BOM-safe, comment-tolerant JSONL reader. Unparseable lines become
    YELLOW records instead of being silently dropped. Invalid UTF-8 becomes a
    single YELLOW error record instead of raising."""
    if not path.is_file():
        return []
    try:
        text = read_record_text(path)
    except ValueError as e:
        return [{"claim": f"(unreadable ledger file {path.name})",
                 "check": None, "_parse_error": str(e),
                 "severity": "YELLOW"}]
    records: list[dict] = []
    for i, line in enumerate(split_record_lines(text), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = strict_json_loads(line)
        except ValueError as e:
            records.append({"claim": f"(unparseable line {i} in {path.name})",
                            "check": None, "_parse_error": str(e),
                            "severity": "YELLOW"})
            continue
        if not isinstance(obj, dict):
            records.append({
                "claim": f"(non-object line {i} in {path.name})",
                "check": None,
                "_parse_error": f"expected JSON object, got {type(obj).__name__}",
                "severity": "YELLOW",
            })
            continue
        records.append(obj)
    return records


# ---------- writing ----------


def record_claim(root: Path, session: str, claim: str, check: dict | None = None,
                 severity: str = "RED", artifact: str | None = None) -> dict:
    # None is prose (no check). Any explicit value, including {}, is a check
    # and must pass shape validation. Do not use truthiness: {} is falsy.
    if check is not None:
        shape_err = validate_check_shape(check, root)
        if shape_err is not None:
            raise ValueError(shape_err)
        from .contract import runner_use_error
        runner_err = runner_use_error(root, session, None, check)
        if runner_err is not None:
            raise ValueError(runner_err)
    rec: dict = {"session": session, "ts": _now(), "claim": claim,
                 "severity": severity.upper()}
    if check is not None:
        rec["check"] = check
    if artifact:
        rec["artifact"] = artifact
    _append(session_claims_path(root, session), rec)
    return rec


def record_retraction(root: Path, session: str, claim: str, reason: str) -> dict:
    rec = {"session": session, "ts": _now(), "retracted": True,
           "retracts": {"session": session, "claim": claim},
           "retraction_reason": reason}
    _append(session_claims_path(root, session), rec)
    return rec


def record_supersession(root: Path, session: str, target_session: str, claim: str,
                        reason: str) -> dict:
    """Record that this session's change replaced another session's claim.

    A retraction says a claim was wrong when made; it belongs to its own
    session. This marker goes to the superseding session's own file, so the
    other session's closed receipt stays byte-identical. It pins the target's
    latest record by ts: the same text claimed again later is checked again.
    """
    if not _latest_session_start(root, session):
        raise ValueError("start the session before recording a supersession")
    if target_session == session:
        raise ValueError("a session cannot supersede its own claim; retract it instead")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("supersession reason must not be empty")
    matches = [rec for rec in apply_append_retractions(claims_for_session(root, target_session))
               if rec.get("session") == target_session and rec.get("claim") == claim
               and not rec.get("_parse_error")]
    if not matches:
        raise ValueError(f"session {target_session!r} has no claim {claim!r}")
    target = matches[-1]
    if target.get("retracted") or target.get("_append_retraction_reason"):
        raise ValueError(f"claim {claim!r} of session {target_session!r} is retracted; "
                         "there is nothing to supersede")
    ts = target.get("ts")
    if not isinstance(ts, str) or not ts:
        raise ValueError(f"claim {claim!r} has no ts to pin")
    rec = {"session": session, "ts": _now(),
           "supersedes": {"session": target_session, "claim": claim, "ts": ts},
           "supersession_reason": reason.strip()}
    _append(session_claims_path(root, session), rec)
    return rec


def record_event(root: Path, event: str, session: str, **fields) -> dict:
    rec = {"event": event, "session": session, "ts": _now()}
    rec.update({k: v for k, v in fields.items() if v is not None})
    _append(session_events_path(root, session), rec)
    return rec


# ---------- reading ----------


def _first_record_ts(records: list[dict]) -> str:
    for rec in records:
        ts = rec.get("ts")
        if isinstance(ts, str) and ts:
            return ts
    return ""


def _merge_record_streams(
    streams: list[list[dict]],
    trailing: list[dict] | None = None,
) -> list[dict]:
    """Concatenate file streams. Keep append order inside each file.

    A stem remap can split one session across two files. Put the current
    write-path stream last so a later re-claim is not pulled before an
    older retraction when the clock rolls back. Other streams are ordered
    by first-record ``ts``. Do not sort records inside a file.
    """
    nonempty = [recs for recs in streams if recs]
    nonempty.sort(key=_first_record_ts)
    out: list[dict] = []
    for recs in nonempty:
        out.extend(recs)
    if trailing:
        out.extend(trailing)
    return out


def _session_ids_in(records: list[dict]) -> set[str]:
    names: set[str] = set()
    for rec in records:
        name = rec.get("session")
        if isinstance(name, str) and name:
            names.add(name)
        retracts = rec.get("retracts")
        if isinstance(retracts, dict):
            other = retracts.get("session")
            if isinstance(other, str) and other:
                names.add(other)
    return names


def _merge_files_for_sessions(
    root: Path, file_streams: list[tuple[Path, list[dict]]]
) -> list[dict]:
    """Merge file streams per session, with the current write-path last."""
    by_session: dict[str, list[tuple[Path, list[dict]]]] = {}
    leftover: list[list[dict]] = []
    for path, recs in file_streams:
        names = _session_ids_in(recs)
        if not names:
            leftover.append(recs)
            continue
        for sess in names:
            subset = [
                rec for rec in recs
                if _record_belongs_to_session(rec, sess) or rec.get("_parse_error")
            ]
            by_session.setdefault(sess, []).append((path, subset))
    out = list(_merge_record_streams(leftover))
    for sess in sorted(by_session):
        try:
            current = session_claims_path(root, sess).resolve()
        except ValueError:
            current = None
        others: list[list[dict]] = []
        trailing: list[dict] = []
        for path, recs in by_session[sess]:
            if current is not None and path.resolve() == current:
                trailing = recs
            else:
                others.append(recs)
        out.extend(_merge_record_streams(others, trailing=trailing))
    return out


def load_claims(root: Path, date_str: str | None = None) -> list[dict]:
    """Claims for one calendar day.

    The matching legacy day file is loaded in full (records with no ``ts``
    stay there). Per-session files contribute records whose ``ts`` starts
    with that YYYY-MM-DD label.
    """
    label = date_str if date_str is not None else _today()
    if not _CLAIMS_DATE_RE.fullmatch(str(label)):
        raise ValueError(f"claims date must be YYYY-MM-DD, got {date_str!r}")
    file_streams: list[tuple[Path, list[dict]]] = []
    daily = claims_path(root, label)
    daily_key = daily.resolve() if daily.is_file() else None
    if daily.is_file():
        file_streams.append((daily, _read_jsonl(daily)))
    for path in iter_claim_paths(root):
        if daily_key is not None and path.resolve() == daily_key:
            continue
        file_recs = _read_jsonl(path)
        dated: list[dict] = []
        errors: list[dict] = []
        for rec in file_recs:
            ts = rec.get("ts")
            if isinstance(ts, str) and ts.startswith(str(label)):
                dated.append(rec)
            if rec.get("_parse_error"):
                errors.append(rec)
        if dated:
            file_streams.append((path, dated + errors))
            continue
        if not errors:
            continue
        try:
            mtime_day = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
        except OSError:
            continue
        if mtime_day == str(label):
            file_streams.append((path, errors))
    return _merge_files_for_sessions(root, file_streams)


def load_all_claims(root: Path) -> list[dict]:
    file_streams: list[tuple[Path, list[dict]]] = []
    for path in iter_claim_paths(root):
        recs = _read_jsonl(path)
        if recs:
            file_streams.append((path, recs))
    return _merge_files_for_sessions(root, file_streams)


def load_all_events(root: Path) -> list[dict]:
    records: list[dict] = []
    for path in iter_session_event_paths(root):
        records.extend(_read_jsonl(path))
    return records


def _snapshot_claim_files(root: Path) -> _ClaimFiles:
    """Read once: original path, resolved file, resolved parent, parsed rows.

    Resolve the parent independently: a file symlink may point outside its
    directory, while a directory junction changes the spelling of the parent.
    """
    return [(path, path.resolve(), path.parent.resolve(), _read_jsonl(path))
            for path in iter_claim_paths(root)]


def claims_for_session(root: Path, session: str, *,
                       claim_files: _ClaimFiles | None = None) -> list[dict]:
    """Read one session, optionally reusing a caller-owned file snapshot."""
    try:
        current: Path | None = _session_subdir_path(root, "claims", session, claim_files=claim_files)
    except ValueError:
        current = None
    others: list[list[dict]] = []
    trailing: list[dict] = []
    if claim_files is None:
        files = ((path, path.resolve(), None, None) for path in iter_claim_paths(root))
    else:
        files = claim_files
    for path, resolved, _, records in files:
        recs: list[dict] = []
        errors: list[dict] = []
        belongs = False
        is_current = current is not None and resolved == current
        for rec in (_read_jsonl(path) if records is None else records):
            if rec.get("_parse_error"):
                errors.append(rec)
            elif _record_belongs_to_session(rec, session):
                recs.append(rec)
                belongs = True
        if belongs or is_current:
            recs.extend(errors)
        if not recs:
            continue
        if is_current:
            trailing = recs
        else:
            others.append(recs)
    return _merge_record_streams(others, trailing=trailing)


def load_supersessions(root: Path) -> list[dict]:
    """Supersession markers from every claims file, for any day or session.

    A marker sits in the superseding session's file, often on another day
    than its target, so neither a day nor a session view finds it alone.
    """
    return [rec for path in iter_claim_paths(root) for rec in _read_jsonl(path)
            if "supersedes" in rec]


# ---------- verification entry points ----------


def verify_date(root: str | Path | None = None, date_str: str | None = None) -> dict:
    rt = resolve_root(root)
    label = date_str or _today()
    return evaluate_records(load_claims(rt, label), rt, label=label,
                            supersessions=load_supersessions(rt))


def verify_session(root: str | Path | None = None, session: str = "", *,
                   allowed_check_types: frozenset[str] | None = None,
                   base_revision: str | None = None) -> dict:
    """Verify one session. `base_revision` is a resolved commit the caller
    trusts; undeclared changes that now equal it are the base's, not the session's."""
    rt = resolve_root(root)
    claims = claims_for_session(rt, session)
    from .outcomes import evaluate_requirements, outcome_summary, requirement_records
    state = evaluate_records(claims, rt, label=f"session {session}",
                             supersessions=load_supersessions(rt),
                             allowed_check_types=allowed_check_types)
    start = _latest_session_start(rt, session)
    state["outcome"] = outcome_summary(state)
    try:
        stem = session_file_stem(session)
    except ValueError:
        return state
    extra: list[dict] = evaluate_requirements(rt, session, allowed_check_types=allowed_check_types)
    session_rows = [row for row in load_all_events(rt) if row.get("session") == session]
    from .lock import lock_results
    lock_rows, lock_summary = lock_results(rt, session_rows, requirement_records(rt, session))
    extra += lock_rows
    if lock_summary is not None:
        state["lock"] = lock_summary
    try:
        scope, _ = scope_from_events(session_rows)
        state["snapshot_scope"] = {"ignore_patterns": [], **scope}
    except ValueError as exc:
        extra.append(escape_result("snapshot exclusions invalid", str(exc)))
    declared = claims + requirement_records(rt, session)
    try:
        artifacts = session_artifacts_dir(rt, session)
    except ValueError as exc:
        # An artifacts path that escapes the ledger is itself a finding. Never
        # return here: that would skip the undeclared-change gate below, so a
        # planted symlink would buy a GREEN close on a damaged tree.
        extra.append(escape_result(
            "artifacts path escapes the ledger",
            f"{exc}; the undeclared-change gate still ran",
        ))
    else:
        extra += unreferenced_artifacts(rt, declared, artifacts)
    try:
        snap_path = snapshot_file(ledger_dir(rt), stem)
    except ValueError as exc:
        extra.append(escape_result("snapshot path escapes the ledger", str(exc)))
    else:
        undeclared = undeclared_results(rt, declared, start, snap_path)
        if base_revision is not None:
            undeclared, matched = split_base_matches(rt, undeclared, base_revision)
            state["base_matches"] = {"revision": base_revision, "paths": matched}
        extra += undeclared
        from .lock import LOCK_EVENT
        from .tests_intact import covered_edit_results
        lock_event = next((row for row in session_rows
                           if row.get("event") == LOCK_EVENT), None)
        extra += covered_edit_results(rt, requirement_records(rt, session), start,
                                      snap_path, lock=lock_event)
    # The init contract binds at start; the committed contract (at the base
    # when given, else at HEAD) decides whether this session still carries it.
    from .contract import contract_results
    extra += contract_results(rt, requirement_records(rt, session), claims,
                              base_revision=base_revision)
    state = merge_undeclared(state, extra)
    state["outcome"] = outcome_summary(state)
    return state


def _latest_session_start(root: Path, session: str) -> dict | None:
    starts = [
        rec for rec in load_all_events(root)
        if rec.get("session") == session and rec.get("event") == "session.start"
    ]
    return starts[-1] if starts else None


# ---------- session lifecycle ----------


def start_session(root: Path, session: str, agent: str | None = None,
                  note: str | None = None, host_session: str | None = None,
                  *, ignore: list[str] | None = None) -> dict:
    requested = validate_ignore_patterns(ignore)
    snap_path = snapshot_file(ledger_dir(root), session_file_stem(session))
    previous = _latest_session_start(root, session)
    scope, _ = scope_from_events([row for row in load_all_events(root)
                                 if row.get("session") == session])
    if previous and ignore is not None and requested != scope.get("ignore_patterns", []):
        raise ValueError("snapshot exclusions are frozen; use a new session to change them")
    if previous and isinstance(previous.get("tree_snapshot"), dict):
        # Reopening a slug must not erase its original damage baseline.
        tree_snapshot = previous["tree_snapshot"]
    else:
        tree_snapshot = write_tree_snapshot(root, snap_path, ignore=requested)
    semantics = {"required_semantics": [IGNORE_SEMANTIC]} if scope or requested else {}
    from . import __version__
    return record_event(
        root, "session.start", session, agent=agent, note=note,
        host_session=host_session, tree_snapshot=tree_snapshot,
        verifier_version=__version__,
        **semantics,
    )


def finish_session(root: Path, session: str, status: str = "ok",
                   no_verify: bool = False, note: str | None = None,
                   checks_only: bool = False,
                   base: str | None = None) -> tuple[int, dict | None]:
    """Close a session. A clean close (`status=ok`) verifies this session's own
    claims first and REFUSES (exit 2) if any is RED: a green exit with a red
    ledger is not done. A clean close also REFUSES when the session has no
    check-backed claims (prose-only or empty is not proof). `status=blocked` or
    `no_verify=True` closes without gating. `--no-verify` stamps
    `verify_bypassed` on an `ok` close. A blocked close still verifies and
    stamps `claims_verdict` so FDR does not treat it as a clean close.

    `base` is the trusted revision the change merges into, resolved as the gate
    resolves it: an undeclared change that now equals it is the base's, not the
    session's. An unusable base raises ValueError before any event is written.

    Status is matched case-insensitively (`OK` == `ok`) so the Python API cannot
    silently skip the gate with a capitalization variant.
    """
    status_norm = str(status or "").strip().lower()
    if status_norm not in ("ok", "blocked"):
        raise ValueError(f"status must be 'ok' or 'blocked', got {status!r}")
    status = status_norm
    from .outcomes import receipt_manifest, resolve_base
    base_revision = resolve_base(root, base) if base is not None else None
    state = None
    verdict = None
    if not no_verify:
        state = verify_session(root, session, base_revision=base_revision)
        verdict = state["verdict"]
    if status == "ok" and not no_verify:
        refuse_reason = None
        unverified = gaps_payload(state)
        if not has_minimum_proof(state):
            refuse_reason = "no_check_backed_claims"
            verdict = "RED"
            unverified = [{
                "claim": "(session has no check-backed claims)",
                "severity": "RED",
                "status": "fail",
                "detail": "clean close needs at least one falsifiable claim that verifies",
                "type": None,
            }]
        elif verdict != "GREEN":
            refuse_reason = weakened_reason(state) or "claims_red"
        elif not checks_only and state["outcome"]["verdict"] != "VERIFIED":
            refuse_reason = "acceptance_requirements_unverified"
        if refuse_reason is not None:
            record_event(root, "session.finish.refused", session,
                         status=status, claims_verdict=verdict, note=note,
                         refuse_reason=refuse_reason,
                         claims_unverified=unverified,
                         lock_check=state.get("lock"))
            if state is not None:
                # Surface the refuse reason on the returned state for CLI/tests.
                state = dict(state)
                state["verdict"] = "RED"
                state["gaps"] = unverified
                state["refuse_reason"] = refuse_reason
            return 2, state
    record_event(root, "session.finish", session, status=status,
                 claims_verdict=verdict,
                 completion_scope="checks_only" if checks_only else "outcome",
                 outcome=(state or {}).get("outcome"),
                 receipt_manifest=receipt_manifest(root, session),
                 command_evidence=[{k: r[k] for k in ("requirement_id", "evidence")}
                                   for r in (state or {}).get("results", [])
                                   if "requirement_id" in r and "evidence" in r],
                 verify_bypassed=(True if (no_verify and status == "ok") else None),
                 lock_check=(state or {}).get("lock"),
                 note=note)
    return 0, state


def weakened_reason(state: dict) -> str | None:
    """Name a refusal caused by a moved finish line rather than unfinished work."""
    failed = [r for r in state.get("results", []) if r.get("status") == "fail"]
    if any(r.get("type") == "locked_check" for r in failed):
        return "locked_checks_changed"
    if any(r.get("type") in {"tests_intact", "covered_test"} for r in failed):
        return "tests_weakened"
    if any(r.get("type") == "default_contract" for r in failed):
        return "default_contract_mismatch"
    return None
