"""Self-contained Git message hooks. Installed by commit_stamp."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HOOKS = (".git/hooks/prepare-commit-msg", ".git/hooks/commit-msg")
CACHE = ".git/showwork-commit-stamp.json"
OWNER = ".git/showwork-commit-stamp.owner"
DRAFT = ".git/showwork-commit-source.json"
RECEIPTS = (".showwork/sessions/", ".showwork/claims/", ".showwork/snapshots/")


def _installed(root: Path) -> bytes | None:
    # A different interpreter may run finish or uninstall. Compare with
    # the digest from installation, which is stable across Python aliases.
    marker = root / OWNER
    if not marker.is_file() or marker.resolve() != marker or marker.stat().st_size > 130:
        return None
    expected = marker.read_bytes().partition(b" ")[0]
    for name in HOOKS:
        path = root / name
        if not path.is_file() or path.resolve() != path or path.stat().st_size > 65536:
            return None
        if hashlib.sha256(path.read_bytes()).hexdigest().encode() != expected:
            return None
    return expected


def _git(root: Path, *args: str, data: bytes = b"") -> bytes:
    return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=root,
                          input=data, capture_output=True, timeout=5, check=True).stdout


def _blob(path: Path, algorithm: str) -> str:
    """Compare raw Git blob IDs, without invoking clean filters or writing objects."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.resolve() != path:
        raise ValueError("unsupported path")
    digest = hashlib.new(algorithm, f"blob {info.st_size}\0".encode())
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
    return f"{mode} {digest.hexdigest()}"


def _tree(root: Path, files: dict[str, str]) -> str:
    """Bind the parent and all source names, modes and bytes, including new files."""
    digest = hashlib.sha256(_git(root, "rev-parse", "--revs-only", "HEAD"))
    digest.update(b"\0" + _git(root, "branch", "--show-current") + b"\0")
    for name in sorted(files):
        if not name.startswith(RECEIPTS):
            digest.update(os.fsencode(name) + b"\0" + files[name].encode() + b"\0")
    return digest.hexdigest()


def _receipt_names(session_path: str) -> tuple[str, str, str]:
    stem = Path(session_path).stem
    return (session_path, f".showwork/claims/{stem}.jsonl", f".showwork/snapshots/{stem}.json")


_VALUE = re.compile(rb"(?:PASS [0-9]+/[0-9]+ checks|"
                    rb"REFUSED [0-9]+/[0-9]+ checks \([a-zA-Z0-9_-]{1,80} failed\))"
                    rb", receipt [0-9a-f]{12}")


def _stamp(root: Path) -> str:
    cache = root / CACHE
    if not cache.is_file() or cache.is_symlink():
        return "none"
    cached = json.loads(cache.read_bytes())
    # ls-files shows the empty blob for intent-to-add. Compare changes,
    # not just paths: replacing a tracked file can look modified vs deleted.
    diff = ("diff", "--cached", "--no-renames", "--no-ext-diff", "--raw", "--no-abbrev", "-z")
    if _git(root, *diff, "--ita-visible-in-index") != _git(root, *diff, "--ita-invisible-in-index"):
        return "none"
    indexed = {}
    for entry in _git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if entry:
            header, raw = entry.split(b"\t", 1)
            mode, oid, stage = header.decode("ascii").split()
            if stage != "0":
                return "none"
            indexed[os.fsdecode(raw)] = f"{mode} {oid}"
    if _tree(root, indexed) != cached["tree"]:
        return "none"
    # Receipts may be local. If staged, they must match finish too.
    receipts = cached["receipts"]
    if any(receipts.get(k) != v for k, v in indexed.items() if k.startswith(RECEIPTS)):
        return "none"
    name = cached["session"]
    if not re.fullmatch(r"\.showwork/sessions/[A-Za-z0-9._-]+\.jsonl", name):
        return "none"
    algorithm = _git(root, "rev-parse", "--show-object-format").decode().strip()
    for rel in _receipt_names(name):
        if (root / rel).exists() or rel in receipts:
            if _blob(root / rel, algorithm) != receipts[rel]:
                return "none"  # Reopened, replaced or no longer the same close.
    if (root / OWNER).read_bytes().partition(b" ")[2] != cached["head"].encode():
        return "none"
    text = cached["text"]
    if not _VALUE.fullmatch(text.encode("ascii")) or not text.endswith(cached["head"][:12]):
        return "none"
    return text


def _generated(line: bytes) -> bool:
    key, _, value = line.partition(b":")
    return key.lower() == b"showwork" and (
        value.strip() == b"none" or _VALUE.fullmatch(value.strip()) is not None)


def _replace(path: Path, data: bytes) -> None:
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _message_digest(clean: bytes) -> str | None:
    # Sign-offs alone do not turn an empty message into a commit.
    lines = [line for line in clean.split(b"\n") if not line.startswith(b"Signed-off-by:")]
    content = b"\n".join(lines).strip()
    return hashlib.sha256(content).hexdigest() if content else None


def message_hook(root: Path, hook: str, parent: str, path: str, source: str = "", *_args) -> None:
    message = Path(path)
    if (not parent.isdecimal() or not _installed(root)
            or message.is_symlink() or not message.is_file()):
        return
    draft = root / DRAFT
    preparing = Path(hook).name == "prepare-commit-msg"
    if not preparing:
        # Without the matching prepare phase we cannot distinguish -t from
        # an ordinary message. Leave Git's empty/template checks intact.
        if not draft.is_file() or draft.is_symlink():
            return
        saved = json.loads(draft.read_bytes())
        if saved["parent"] != parent:
            return
        draft.unlink()
        source = saved["source"]

    original = message.read_bytes()
    # Even -m can open the verbose editor or use --cleanup=strip. The
    # flags are unavailable to hooks. A stamp must never rescue a message
    # Git would reject after discarding its diff, comments and sign-offs.
    body = re.split(rb"(?m)^. ------------------------ >8 ------------------------\r?$",
                    original, maxsplit=1)[0]
    clean = _git(root, "stripspace", "--strip-comments", data=body)
    digest = _message_digest(clean)
    if preparing:
        # Keep only the origin and a fingerprint, never the draft's text.
        meta = {"parent": parent, "source": source, "digest": digest}
        _replace(draft, json.dumps(meta).encode())
        return
    if not digest or (source == "template" and saved["digest"] == digest):
        return
    try:
        value = _stamp(root)
    except Exception:
        value = "none"
    # --parse only reads input. Letting Git *add* trailers here could also
    # run unrelated trailer.<key>.cmd commands from the user's configuration.
    parsed = _git(root, "interpret-trailers", "--parse", "--no-divider", data=clean)
    # Keep the stamp with existing trailers, before any editor comments.
    # Otherwise preserve literal hash lines passed via -m or -F.
    if source in ("message", "commit") and not parsed:
        clean = body
    lines = body.split(b"\n")
    last = clean.rstrip().split(b"\n")[-1]
    end = max(i for i, line in enumerate(lines) if line.rstrip() == last) + 1
    cr = b"\r" if b"\r\n" in body else b""
    trailer = b"Showwork: " + value.encode("ascii") + cr
    if parsed:
        # A reused commit message can still carry the previous stamp.
        start = end
        while start and lines[start - 1].strip():
            start -= 1
        lines[start:end] = [line for line in lines[start:end] if not _generated(line)] + [trailer]
    else:
        lines[end:end] = [cr, trailer]
    stamped = b"\n".join(lines) + original[len(body):]
    _replace(message, stamped)


if __name__ == "__main__":
    try:
        message_hook(Path.cwd(), *sys.argv[1:])
    except Exception:
        print("showwork: could not stamp commit message", file=sys.stderr)
