"""Deterministic checkers for falsifiable agent claims.

Observability tools log what an agent DID. showwork verifies what an agent
CLAIMED it did. An agent (or its harness) appends structured, falsifiable
claims to an append-only ledger; verification checks each claim against
reality and refuses to bless a "done" that is not real.

Only falsifiable, structured claims are verified. Free-form prose carries no
`check` spec and is recorded but skipped: we do not judge prose, we check
facts.

Check types:
    file_exists   {path}
    file_contains {path, pattern (regex), absent?: bool}
    path_moved    {from, to}                  # from must be gone, to must exist
    frontmatter   {path, field, equals}       # YAML frontmatter field equality
    glob_count    {pattern, op (==|>=|<=|>|<), n}
    command       {argv: [...], expect_exit?: 0, stdout_contains?: str}
                  # LOCKED: `python <script under the project root>` only.
                  # No shell, no metacharacters, no `..` escape, no PowerShell.
    http_probe    {url, expect_status, body_contains?: str}
                  # Fixed timeout, bounded response, no redirects, HTTP(S) only.
    git_state     {clean?: bool, branch?: str, commit?: hex prefix}
                  # Fixed git subcommands; at least one assertion is required.
    tests_intact  {path, base: full commit ID}
                  # Static ast comparison of Python test files with the base:
                  # no deleted tests, new skips/xfails, or fewer assertions.

Vacuous checks are rejected, not blessed: a regex that matches the empty
string proves nothing, and a glob count that is always true (>= 0) proves
nothing. A checker that lets an agent record a bogus "done" is worse than no
checker at all.
"""

from __future__ import annotations

import json
import hashlib
import os
import fnmatch
import re
import subprocess
from .process import run_process
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

SHELL_META = set(";|&$<>`\n\r")
MAX_GLOB_MATCHES = 100_000
MAX_GLOB_TRAVERSAL = MAX_GLOB_MATCHES

# Set in the environment of any child process spawned by a `command` check.
# If that child in turn triggers verification, nested `command` checks refuse
# to run instead of recursing forever.
VERIFYING_ENV = "SHOWWORK_VERIFYING"

# Policy switch for hostile-input contexts (CI verifying a fork PR): when set,
# `command` checks refuse to execute and report an error instead. The verdict
# honestly degrades to YELLOW ("not fully verified") rather than either
# running untrusted repo code or silently passing.
NO_COMMANDS_ENV = "SHOWWORK_NO_COMMANDS"

# Policy switch for hostile-input contexts (CI verifying a fork PR): when set,
# `http_probe` checks refuse to make network requests. Network access is an
# explicit opt-in because a claim ledger is repository-controlled input.
NO_NETWORK_ENV = "SHOWWORK_NO_NETWORK"

HTTP_TIMEOUT_S = 10
MAX_HTTP_BODY_BYTES = 1024 * 1024
GIT_TIMEOUT_S = 10

EXIT_BY_VERDICT = {"GREEN": 0, "YELLOW": 3, "RED": 2}

GLOB_OPS = frozenset({"==", ">=", "<=", ">", "<"})

# Keys a writer may store per type. Extra keys (including file_exists.absent)
# are rejected before the ledger records them.
CHECK_FIELDS = {
    "file_exists": frozenset({"type", "path"}),
    "file_contains": frozenset({"type", "path", "pattern", "absent"}),
    "path_moved": frozenset({"type", "from", "to"}),
    "frontmatter": frozenset({"type", "path", "field", "equals"}),
    "glob_count": frozenset({"type", "pattern", "op", "n"}),
    "command": frozenset({"type", "argv", "expect_exit", "stdout_contains"}),
    "http_probe": frozenset({"type", "url", "expect_status", "body_contains"}),
    "git_state": frozenset({"type", "clean", "branch", "commit"}),
    "tests_intact": frozenset({"type", "path", "base"}),
}

# Claim-time and verify-time hint when a command check cannot run.
COMMAND_REMEDIATION = (
    "use: python <script under project root> [args]; "
    "for tests prefer scripts/run_tests.py with expect_exit=0 "
    "and stdout_contains='passed' "
    "(not exact 'N passed', not git, not python -m)"
)

# Exact pytest-style counts go stale when the suite grows.
_BRITTLE_PASSED_COUNT = re.compile(r"^\d+\s+passed$")


# ---------- per-type checkers: return (status, detail) ----------
# status in {"pass", "fail", "error"}.


class PathEscapeError(ValueError):
    """A claim tried to use evidence outside the declared project root."""


class PathArgError(ValueError):
    """A claim path field is missing, empty, or not a string."""


def _resolve(root: Path, path_str: str) -> Path:
    if not isinstance(path_str, str) or path_str.strip() == "":
        raise PathArgError(
            f"path must be a non-empty string, got {path_str!r}"
        )
    resolved_root = root.resolve()
    resolved = (resolved_root / path_str).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise PathEscapeError(f"path escapes project root: {path_str}") from exc
    return resolved


def chk_file_exists(c: dict, root: Path) -> tuple[str, str]:
    p = _resolve(root, c["path"])
    if p.is_file():
        return ("pass", f"{c['path']} exists")
    if p.exists():
        return ("fail", f"{c['path']} is not a regular file")
    return ("fail", f"{c['path']} missing")


# A fork PR controls both the `pattern` of a file_contains claim and the file
# text it runs against. Python's `re` has no timeout, and a thread stuck in
# catastrophic backtracking cannot be killed, so the match runs in a child
# process we CAN kill. Measured: `(a+)+$` against forty 'a' characters and one
# non-matching byte does not finish. Forty bytes, one pinned CPU, until the job
# times out.
REGEX_TIMEOUT_S = 5
MAX_SCAN_BYTES = 4 * 1024 * 1024

# The pattern's budget starts after the child is up. Interpreter start-up is
# not the pattern's fault: under `showwork finish` a child took longer than
# REGEX_TIMEOUT_S to start, and the pattern `beta` was reported as unbounded.
# This start-up budget is only a backstop for a child that never gets going.
REGEX_CHILD_START_BUDGET_S = 60

# Runs in a bare child. It imports nothing from showwork on purpose: with the
# spawn start method a child re-imports __main__, and re-entering our own CLI
# to evaluate a regex is a trap. Pattern and text go over stdin, never argv.
# `re` holds the GIL for the whole search, so a Python timer thread could not
# stop it. faulthandler's watchdog is a C thread: it fires anyway, writes
# "Timeout (" to stderr and exits the child with status 1.
_SEARCH_CHILD = """\
import faulthandler, json, re, sys
d = json.loads(sys.stdin.read())
faulthandler.dump_traceback_later(d["s"], exit=True)
try:
    sys.stdout.write(json.dumps({"found": re.search(d["p"], d["t"]) is not None}))
except re.error as e:
    sys.stdout.write(json.dumps({"error": str(e)}))
"""


def _search_bounded(pattern: str, text: str) -> tuple[str, object]:
    """`re.search` with a hard wall-clock bound that starts after start-up.

    Returns ("ok", bool) | ("error", msg) | ("timeout", None).
    """
    payload = json.dumps({"p": pattern, "t": text, "s": REGEX_TIMEOUT_S})
    backstop = REGEX_CHILD_START_BUDGET_S + REGEX_TIMEOUT_S
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _SEARCH_CHILD],
            input=payload, capture_output=True, text=True,
            timeout=backstop,
        )
    except subprocess.TimeoutExpired:
        return ("error",
                f"regex child did not start in {REGEX_CHILD_START_BUDGET_S}s; "
                "the host stalled, so the pattern was not judged")
    if proc.returncode != 0:
        if proc.stderr.startswith("Timeout ("):
            return ("timeout", None)
        return ("error", f"regex evaluation failed: {proc.stderr.strip()[:200]}")
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        return ("error", "regex evaluation returned no verdict")
    if "error" in out:
        return ("error", out["error"])
    return ("ok", bool(out["found"]))


def chk_file_contains(c: dict, root: Path) -> tuple[str, str]:
    p = _resolve(root, c["path"])
    if not p.is_file():
        if p.exists():
            return ("fail", f"{c['path']} is not a regular file")
        return ("fail", f"{c['path']} missing")
    pattern = c["pattern"]
    if not isinstance(pattern, str):
        return ("error", f"pattern must be a string, got {type(pattern).__name__}")
    want_absent = bool(c.get("absent"))
    # A pattern that matches the empty string (e.g. "", "^", "$", ".*") matches
    # ANY text, so a positive file_contains claim using it always passes. It
    # verifies nothing and lets an agent record a bogus "done". Reject it as a
    # bad claim rather than bless the lie.
    try:
        matches_empty = re.search(pattern, "") is not None
    except re.error as e:
        return ("error", f"invalid regex /{pattern}/: {e}")
    if matches_empty and not want_absent:
        return ("error", f"pattern /{pattern}/ matches any text (vacuous check); tighten it")
    if p.stat().st_size > MAX_SCAN_BYTES:
        return ("error",
                f"{c['path']} is larger than the {MAX_SCAN_BYTES} byte scan cap")
    text = p.read_text(encoding="utf-8-sig")  # BOM-safe
    status, result = _search_bounded(pattern, text)
    if status == "timeout":
        return ("error",
                f"/{c['pattern']}/ did not finish in {REGEX_TIMEOUT_S}s against "
                f"{c['path']}; treating an unbounded pattern as a bad claim")
    if status == "error":
        return ("error", str(result))
    found = bool(result)
    if want_absent:
        return ("pass", f"/{c['pattern']}/ absent as claimed") if not found \
            else ("fail", f"/{c['pattern']}/ present but claimed absent")
    return ("pass", f"/{c['pattern']}/ found in {c['path']}") if found \
        else ("fail", f"/{c['pattern']}/ NOT in {c['path']}")


def chk_path_moved(c: dict, root: Path) -> tuple[str, str]:
    # Empty path strings resolve to the project root under Path join, so a
    # claim like {from: "gone", to: ""} would pass whenever the root exists.
    # That is a vacuous false proof — reject empty from/to before resolve.
    for key in ("from", "to"):
        val = c.get(key)
        if not isinstance(val, str) or val.strip() == "":
            return ("error", f"path_moved.{key} must be a non-empty path string")
    src = _resolve(root, c["from"])
    dst = _resolve(root, c["to"])
    if src.exists():
        return ("fail", f"source still exists: {c['from']}")
    if not dst.exists():
        return ("fail", f"destination missing: {c['to']}")
    return ("pass", f"{c['from']} -> {c['to']}")



def _frontmatter_equals_str(value) -> str:
    """Normalize a check `equals` value for scalar comparison.

    CLI `--equals` always supplies strings. `--check-json` may supply JSON
    booleans/null; str(True) is 'True', which never matches YAML `true`.
    Map bool/None to JSON/YAML-ish lowercase scalars; leave other values as
    stripped strings (quotes trimmed for parity with the file side).
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value).strip().strip("\"'")


def chk_frontmatter(c: dict, root: Path) -> tuple[str, str]:
    p = _resolve(root, c["path"])
    if not p.is_file():
        if p.exists():
            return ("fail", f"{c['path']} is not a regular file")
        return ("fail", f"{c['path']} missing")
    text = p.read_text(encoding="utf-8-sig")
    opening = re.match(r"\A---[ \t]*(?:\r?\n|\Z)", text)
    if opening is None:
        return ("fail", f"{c['path']} has no frontmatter")
    body = text[opening.end():]
    closing = re.search(r"(?m)^---[ \t]*(?:\r?\n|\Z)", body)
    if closing is None:
        return ("fail", f"{c['path']} has no closed frontmatter block")
    fm = body[:closing.start()]
    field = c["field"]
    if not isinstance(field, str) or field == "":
        return ("error", f"field must be a non-empty string, got {type(field).__name__}")
    m = re.search(rf"(?m)^{re.escape(field)}\s*:\s*(.+?)\s*$", fm)
    if not m:
        return ("fail", f"field `{field}` not in frontmatter")
    actual = m.group(1).strip().strip("\"'")
    want = _frontmatter_equals_str(c["equals"])
    return ("pass", f"{field}={actual}") if actual == want \
        else ("fail", f"{field}={actual}, claimed {want}")

def _count_glob_matches(root: Path, pattern: str) -> tuple[int, str | None]:
    try:
        normalized_parts, directory_only = _glob_parts(pattern)
        count, inspected = _bounded_glob_count(root, normalized_parts, directory_only)
    except (ValueError, OSError) as exc:
        return 0, f"invalid glob pattern {pattern!r}: {exc}"
    if inspected > MAX_GLOB_TRAVERSAL:
        return 0, (
            f"glob traversal limit exceeded: {MAX_GLOB_TRAVERSAL} for pattern "
            f"{pattern!r} after inspecting {inspected} entries"
        )
    return count, None


def _glob_parts(pattern: str) -> tuple[tuple[str, ...], bool]:
    parts = [p for p in Path(pattern).parts if p and p != "."]
    if not parts:
        raise ValueError("invalid empty glob pattern")
    directory_only = pattern.endswith("/") or (
        (os.path.sep != "/" and pattern.endswith("\\"))
    )
    return tuple(parts), directory_only


def _has_recursive_glob(parts: tuple[str, ...]) -> bool:
    return any(part == "**" for part in parts)


def _bounded_glob_count(
    root: Path,
    parts: tuple[str, ...],
    directory_only: bool,
) -> tuple[int, int]:
    """Return (match_count, traversed_entries) with a hard traversal cap."""
    if not parts:
        return 0, 0

    def _is_pattern_component(segment: str) -> bool:
        return any(ch in segment for ch in "*?[")

    def _iter_dir_entries(directory: Path):
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        is_dir = entry.is_dir()
                    except OSError as exc:  # pragma: no cover - platform-specific
                        raise OSError(f"cannot read directory entry {entry.name}: {exc}")
                    yield (entry.name, is_dir)
        except OSError as exc:
            raise OSError(f"cannot read directory {directory}: {exc}") from exc

    def walk_dir(directory: Path, idx: int, inspected: int) -> tuple[int, int]:
        if idx >= len(parts):
            return 0, inspected
        segment = parts[idx]
        if idx == len(parts) - 1:
            if not _is_pattern_component(segment):
                inspected += 1
                if inspected > MAX_GLOB_TRAVERSAL:
                    return 0, inspected
                candidate = directory / segment
                exists = os.path.lexists(candidate)
                if exists:
                    if not directory_only or candidate.is_dir():
                        return 1, inspected
                return 0, inspected
            count = 0
            for name, is_dir in _iter_dir_entries(directory):
                inspected += 1
                if inspected > MAX_GLOB_TRAVERSAL:
                    return count, inspected
                if directory_only and not is_dir:
                    continue
                if fnmatch.fnmatch(name, segment):
                    count += 1
            return count, inspected
        if not _is_pattern_component(segment):
            inspected += 1
            if inspected > MAX_GLOB_TRAVERSAL:
                return 0, inspected
            child = directory / segment
            if not child.is_dir():
                return 0, inspected
            return walk_dir(child, idx + 1, inspected)
        count = 0
        matching_children: list[Path] = []
        for name, is_dir in _iter_dir_entries(directory):
            inspected += 1
            if inspected > MAX_GLOB_TRAVERSAL:
                return count, inspected
            if not fnmatch.fnmatch(name, segment):
                continue
            if not is_dir:
                continue
            matching_children.append(directory / name)

        for child in matching_children:
            nested_count, inspected = walk_dir(child, idx + 1, inspected)
            count += nested_count
            if inspected > MAX_GLOB_TRAVERSAL:
                return count, inspected
        return count, inspected

    count, inspected = walk_dir(root, 0, 0)
    return count, inspected


def chk_glob_count(c: dict, root: Path) -> tuple[str, str]:
    op = c["op"]
    raw_n = c.get("n")
    if isinstance(raw_n, bool) or raw_n is None:
        return ("error", f"glob_count.n must be an integer, got {type(raw_n).__name__}")
    if isinstance(raw_n, int):
        want = raw_n
    else:
        try:
            want = int(raw_n)
            if isinstance(raw_n, float) and float(want) != float(raw_n):
                return ("error", f"glob_count.n must be an integer, got {raw_n!r}")
        except (TypeError, ValueError):
            return ("error", f"glob_count.n must be an integer, got {raw_n!r}")
    pattern = c.get("pattern")
    if not isinstance(pattern, str) or pattern == "":
        return ("error", "glob pattern must be a non-empty string")
    pattern_path = Path(pattern)
    if pattern_path.is_absolute() or ".." in pattern_path.parts:
        return ("fail", f"glob escapes project root: {pattern}")
    # Reject counts that are always true regardless of the glob result: a count
    # is never negative, so `>= 0` / `> -1` verify nothing.
    if (op == ">=" and want <= 0) or (op == ">" and want < 0):
        return ("error", f"count {op} {want} is always true (vacuous check); tighten it")
    pattern_parts, _ = _glob_parts(pattern)
    if _has_recursive_glob(pattern_parts):
        return ("error", "glob pattern must be non-recursive in verifier context")
    n, error = _count_glob_matches(root, pattern)
    if error is not None:
        return ("error", error)
    ok = {
        "==": n == want, ">=": n >= want, "<=": n <= want,
        ">": n > want, "<": n < want,
    }.get(op)
    if ok is None:
        return ("error", f"bad op {op!r}")
    return ("pass", f"count {n} {op} {want}") if ok else ("fail", f"count {n} !{op} {want}")


def _command_shape_error(c: dict, root: Path, *, require_script_file: bool) -> str | None:
    """Shared lock checks for claim-time validation and verify-time execution."""
    argv = c.get("argv")
    if not isinstance(argv, list) or not argv:
        return "command.argv must be a non-empty list"
    if any((not isinstance(t, str)) or (set(t) & SHELL_META) for t in argv):
        return "command contains a non-string or shell metacharacter"
    argv0_name = Path(argv[0]).name.lower()
    if argv0_name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe") \
            or any(a.lower().endswith(".ps1") for a in argv):
        return f"shell scripts are locked; {COMMAND_REMEDIATION}"
    if argv0_name not in ("python", "python.exe", "python3"):
        return f"command must invoke python; {COMMAND_REMEDIATION}"
    if len(argv) < 2:
        return f"command needs a script path; {COMMAND_REMEDIATION}"
    if argv[1] in ("-m", "-c") or argv[1].startswith("-"):
        return f"python flags like -m/-c are locked; {COMMAND_REMEDIATION}"
    script = (root / argv[1]).resolve()
    try:
        script.relative_to(root.resolve())
    except ValueError:
        return (f"script must live under the project root: {argv[1]}; "
                f"{COMMAND_REMEDIATION}")
    if require_script_file and not script.is_file():
        return f"script not found: {argv[1]}; {COMMAND_REMEDIATION}"
    raw_expect = c.get("expect_exit", 0)
    if isinstance(raw_expect, bool) or (
        not isinstance(raw_expect, int)
        and not (isinstance(raw_expect, str) and raw_expect.strip().lstrip("-").isdigit())
    ):
        return f"expect_exit must be an integer, got {raw_expect!r}"
    try:
        int(raw_expect)
    except (TypeError, ValueError):
        return f"expect_exit must be an integer, got {raw_expect!r}"
    needle = c.get("stdout_contains")
    if needle is not None and needle != "" and not isinstance(needle, str):
        return f"stdout_contains must be a string, got {type(needle).__name__}"
    return None


def command_stdout_warning(c: dict) -> str | None:
    """Warn when stdout_contains uses a brittle exact pass count."""
    needle = c.get("stdout_contains")
    if isinstance(needle, str) and _BRITTLE_PASSED_COUNT.match(needle.strip()):
        return (
            f"stdout_contains={needle!r} goes stale when the suite grows; "
            "prefer stdout_contains='passed' with expect_exit=0"
        )
    return None


def validate_check_shape(check: dict, root: Path) -> str | None:
    """Return an error if the check can never verify; else None.

    Claim-time guardrail: reject known-invalid shapes before they pollute the
    ledger. Does not require the command script file to exist yet (agents often
    claim then write the script).
    """
    if not isinstance(check, dict):
        return f"check must be a JSON object, got {type(check).__name__}"
    ctype = check.get("type")
    if ctype not in CHECKERS:
        return f"unknown check type {ctype!r}"
    allowed = CHECK_FIELDS[ctype]
    extra = sorted(key for key in check if key not in allowed)
    if extra:
        return (f"{ctype} does not accept {extra}; "
                f"supported fields are {sorted(allowed)}")
    if ctype == "command":
        return _command_shape_error(check, root, require_script_file=False)
    if ctype == "glob_count":
        op = check.get("op")
        if op not in GLOB_OPS:
            return (f"glob_count.op must be one of {sorted(GLOB_OPS)}, "
                    f"got {op!r} (use '==', not 'eq')")
        raw_n = check.get("n")
        if isinstance(raw_n, bool) or raw_n is None:
            return f"glob_count.n must be an integer, got {type(raw_n).__name__}"
        try:
            want = int(raw_n) if not isinstance(raw_n, int) else raw_n
            if isinstance(raw_n, float) and float(want) != float(raw_n):
                return f"glob_count.n must be an integer, got {raw_n!r}"
        except (TypeError, ValueError):
            return f"glob_count.n must be an integer, got {raw_n!r}"
        if (op == ">=" and want <= 0) or (op == ">" and want < 0):
            return f"count {op} {want} is always true (vacuous check); tighten it"
        pattern = check.get("pattern")
        if not isinstance(pattern, str) or pattern == "":
            return "glob pattern must be a non-empty string"
        pattern_path = Path(pattern)
        if pattern_path.is_absolute() or ".." in pattern_path.parts:
            return f"glob escapes project root: {pattern}"
        pattern_parts, _ = _glob_parts(pattern)
        if _has_recursive_glob(pattern_parts):
            return "glob pattern must be non-recursive in verifier context"
        return None
    if ctype == "file_exists":
        return _required_path_field(check, "path")
    if ctype == "file_contains":
        err = _required_path_field(check, "path")
        if err:
            return err
        pattern = check.get("pattern")
        if not isinstance(pattern, str) or pattern == "":
            return "file_contains.pattern must be a non-empty string"
        if "absent" in check and not isinstance(check["absent"], bool):
            return "file_contains.absent must be a boolean"
        return None
    if ctype == "path_moved":
        for key in ("from", "to"):
            err = _required_path_field(check, key)
            if err:
                return err
        return None
    if ctype == "frontmatter":
        err = _required_path_field(check, "path")
        if err:
            return err
        field = check.get("field")
        if not isinstance(field, str) or field == "":
            return "frontmatter.field must be a non-empty string"
        if "equals" not in check:
            return "frontmatter.equals is required"
        return None
    if ctype == "http_probe":
        url = check.get("url")
        if not isinstance(url, str) or url.strip() == "":
            return "http_probe.url must be a non-empty string"
        expected = check.get("expect_status")
        if isinstance(expected, bool) or not isinstance(expected, int):
            return "http_probe.expect_status must be an integer"
        if not 100 <= expected <= 599:
            return "http_probe.expect_status must be between 100 and 599"
        if "body_contains" in check:
            needle = check["body_contains"]
            if not isinstance(needle, str) or needle == "":
                return "http_probe.body_contains must be a non-empty string"
        return None
    if ctype == "git_state":
        requested = {key for key in ("clean", "branch", "commit") if key in check}
        if not requested:
            return "git_state requires at least one assertion: clean, branch, or commit"
        if "clean" in check and not isinstance(check["clean"], bool):
            return "git_state.clean must be a boolean"
        if "branch" in check and (
            not isinstance(check["branch"], str) or check["branch"] == ""
        ):
            return "git_state.branch must be a non-empty string"
        expected_commit = check.get("commit")
        if "commit" in check and (
            not isinstance(expected_commit, str)
            or re.fullmatch(r"[0-9a-fA-F]{7,64}", expected_commit) is None
        ):
            return (
                "git_state.commit must be a hexadecimal prefix of at least 7 characters"
            )
        return None
    if ctype == "tests_intact":
        from .tests_intact import shape_error
        return shape_error(check)
    return None


def _required_path_field(check: dict, key: str) -> str | None:
    val = check.get(key)
    if not isinstance(val, str) or val.strip() == "":
        ctype = check.get("type") or "check"
        return f"{ctype}.{key} must be a non-empty string"
    return None


def chk_command(c: dict, root: Path, *, evidence: dict | None = None,
                command_cache: dict | None = None,
                snapshot_scope: dict | None = None) -> tuple[str, str]:
    """Run a LOCKED command. Only `python <script under the project root>`,
    no shell, no metacharacters, no `..` escape. A ledger data file must never
    be able to run arbitrary commands."""
    if os.environ.get(NO_COMMANDS_ENV):
        return ("error", "command checks disabled by SHOWWORK_NO_COMMANDS "
                         "(policy: do not execute repo code in this context)")
    if os.environ.get(VERIFYING_ENV):
        return ("error", "nested command verification refused (recursion guard)")
    shape_err = _command_shape_error(c, root, require_script_file=True)
    if shape_err is not None:
        return ("error", shape_err)
    # The init runner lives in .showwork/, which the tree snapshot skips, so
    # an edit to it is not an undeclared change. Refuse it before it runs, and
    # refuse a runner that a link moves out of the project root.
    from .contract import (RUNNER_CHANGED, RUNNER_REL, runner_location_error,
                           runner_matches_template, runs_default_runner as _runs_runner)
    runs_default_runner = _runs_runner(root, c)
    if runs_default_runner:
        location_error = runner_location_error(root)
        if location_error is not None:
            return ("fail", location_error)
        if not runner_matches_template(root.resolve() / RUNNER_REL):
            return ("fail", RUNNER_CHANGED)
    # Runner policy, rather than a mutable claim, chooses the execution budget.
    # Keep a finite upper bound and reject malformed settings before execution.
    timeout_value = os.environ.get("SHOWWORK_COMMAND_TIMEOUT_SECONDS", "120")
    if not re.fullmatch(r"[0-9]{1,4}", timeout_value) or not 1 <= int(timeout_value) <= 3600:
        return ("error", "SHOWWORK_COMMAND_TIMEOUT_SECONDS must be an integer from 1 to 3600")
    timeout_seconds = int(timeout_value)
    argv = c["argv"]
    expect = int(c.get("expect_exit", 0))
    script = (root / argv[1]).resolve()
    # Run the init runner isolated (-I). Without it, .showwork/ is sys.path[0],
    # so a planted .showwork/subprocess.py replaces the stdlib module the
    # runner imports and fakes a pass. The test command it starts is not
    # isolated.
    isolate = ["-I"] if runs_default_runner else []
    run_argv = [sys.executable or "python", *isolate, str(script), *argv[2:]]
    env = {**os.environ, VERIFYING_ENV: "1"}
    # Opt-in repository replay only. Arbitrary scripts may change state relevant
    # to the tests, so executing one invalidates previously shared suite output.
    reusable = command_cache is not None and run_argv == [
        sys.executable or "python", str((root / "scripts/run_tests.py").resolve())]
    if command_cache is not None and not reusable:
        command_cache.clear()
    if command_cache is not None and evidence is None:
        evidence = {}
    if evidence is not None:
        from . import __version__
        from .snapshot import capture_tree
        scope = snapshot_scope or {}
        before = capture_tree(root, ignore=scope.get("ignore_patterns"))
        source = {"files": before, **scope} if scope else before
        git_status, git_head = _run_git(root, ["rev-parse", "HEAD"])
        evidence.update(argv=list(run_argv), python=sys.version.split()[0],
                        timeout_seconds=timeout_seconds,
                        showwork_version=__version__,
                        git_commit=git_head.strip() if git_status == "pass" else None,
                        script_sha256=hashlib.sha256(script.read_bytes()).hexdigest(),
                        source_sha256=hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest(),
                        source_files=len(before), source_scope="bounded showwork tree snapshot")
        if scope:
            evidence["source_exclusions"] = scope
    cache_key = None
    if reusable:
        cache_key = hashlib.sha256(json.dumps({
            "root": str(root.resolve()), "argv": run_argv,
            "environment": env, "timeout": timeout_seconds,
            "source": evidence["source_sha256"],
            "script": evidence["script_sha256"],
        }, sort_keys=True).encode()).hexdigest()
    try:
        reused = cache_key is not None and cache_key in command_cache
        if reused:
            proc, execution_id = command_cache[cache_key]
        else:
            proc = run_process(run_argv, capture_output=True,
                               timeout=timeout_seconds, cwd=str(root), env=env)
            execution_id = uuid.uuid4().hex
    except Exception as e:  # noqa: BLE001
        if command_cache is not None:
            command_cache.clear()
        return ("error", f"command failed to run: {e}")
    if evidence is not None:
        evidence.update(exit_code=proc.returncode,
                        stdout_sha256=hashlib.sha256(proc.stdout.encode()).hexdigest(),
                        stderr_sha256=hashlib.sha256(proc.stderr.encode()).hexdigest())
        try:
            script_changed = (script.resolve() != script or
                              hashlib.sha256(script.read_bytes()).hexdigest() != evidence["script_sha256"])
        except OSError:
            script_changed = True
        if script_changed:
            if command_cache is not None:
                command_cache.clear()
            return ("fail", "command script changed while the acceptance command was running")
        if capture_tree(root, ignore=scope.get("ignore_patterns")) != before:
            if command_cache is not None:
                command_cache.clear()
            return ("fail", "source tree changed while the acceptance command was running")
        if cache_key is not None:
            command_cache[cache_key] = (proc, execution_id)
            evidence.update(execution_id=execution_id, execution_reused=reused,
                            execution_input_sha256=cache_key)
    if proc.returncode != expect:
        return ("fail", f"exit {proc.returncode}, expected {expect}" + _command_diagnostics(proc))
    needle = c.get("stdout_contains")
    if needle is not None and needle != "":
        if needle not in proc.stdout:
            from .explain import redact
            return ("fail", f"stdout missing {redact(needle)!r}" + _command_diagnostics(proc))
    return ("pass", f"exit {proc.returncode}"
            + (f", stdout has {needle!r}" if needle else ""))


def _command_diagnostics(proc) -> str:
    """Failure context: a bounded, redacted tail of each stream that has output.

    Both streams, because a one-line warning on stderr used to hide the real
    reason on stdout, where pytest prints its failures (#174).
    """
    runtime = f"Python {sys.version.split()[0]}; interpreter {_command_context_text(sys.executable)}"
    text = f"\n       {runtime}"
    for stream, raw in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        lines = [line for line in (raw or "").splitlines() if line.strip()][-6:]
        if lines:
            safe = [_command_context_text(line) for line in lines]
            text += f"\n       {stream} tail:\n       " + "\n       ".join(safe)
    return text


def _command_context_text(text: str) -> str:
    from .explain import redact
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"(?i)\b(?:password|token|secret|authorization|credential)\s*[:=]\s*\S+", "<secret>", text)
    text = re.sub(r"([\"'])(?:[A-Za-z]:[/\\]|/)[^\r\n]*?\1", "<path>", text)
    text = re.sub(r"[A-Za-z]:[/\\][^\s\"']+", "<path>", text)
    text = re.sub(r"(?<![\w:/])/(?!/)[^\s\"'<>]+", "<path>", text)
    return redact("".join(char for char in text if char.isprintable()))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keep the observed response status instead of following redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_url(url) -> tuple[str, str | None]:
    if not isinstance(url, str) or url == "":
        return ("error", "http_probe.url must be a non-empty string")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        return ("error", "http_probe.url must not contain whitespace or control characters")
    try:
        parsed = urllib.parse.urlsplit(url)
        hostname = parsed.hostname
        parsed.port  # Force malformed/out-of-range ports to raise ValueError.
    except ValueError as exc:
        return ("error", f"invalid http_probe.url: {exc}")
    if parsed.scheme not in ("http", "https"):
        return ("error", "http_probe.url scheme must be http or https")
    if not hostname:
        return ("error", "http_probe.url must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        return ("error", "http_probe.url must not include username or password")
    if parsed.fragment:
        return ("error", "http_probe.url must not include a fragment")
    return ("pass", None)


def chk_http_probe(c: dict, root: Path) -> tuple[str, str]:
    """GET one URL and verify its exact status plus optional UTF-8 body bytes."""
    del root  # Network evidence is intentionally independent of the project root.
    if os.environ.get(NO_NETWORK_ENV):
        return ("error", "http_probe checks disabled by SHOWWORK_NO_NETWORK "
                "(policy: do not make network requests in this context)")

    url = c.get("url")
    url_status, url_detail = _http_url(url)
    if url_status == "error":
        return ("error", url_detail or "invalid http_probe.url")

    expected = c.get("expect_status")
    if isinstance(expected, bool) or not isinstance(expected, int):
        return ("error", "http_probe.expect_status must be an integer")
    if not 100 <= expected <= 599:
        return ("error", "http_probe.expect_status must be between 100 and 599")

    if "body_contains" in c:
        needle = c["body_contains"]
        if not isinstance(needle, str) or needle == "":
            return ("error", "http_probe.body_contains must be a non-empty string")
    else:
        needle = None

    request = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        response = opener.open(request, timeout=HTTP_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        # HTTP errors are still HTTP responses. This lets a claim explicitly
        # prove a deliberate 404/401/redirect without following it.
        response = exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return ("error", f"http_probe request failed: {exc}")

    try:
        body = response.read(MAX_HTTP_BODY_BYTES + 1)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return ("error", f"http_probe response read failed: {exc}")
    finally:
        response.close()

    if len(body) > MAX_HTTP_BODY_BYTES:
        return ("error", f"http_probe response body exceeds {MAX_HTTP_BODY_BYTES}-byte cap")

    actual = getattr(response, "status", None)
    if actual is None:
        actual = getattr(response, "code", None)
    if actual != expected:
        return ("fail", f"HTTP status {actual}, expected {expected}")
    if needle is not None and needle.encode("utf-8") not in body:
        return ("fail", f"HTTP body missing {needle!r}")
    detail = f"HTTP status {actual}"
    if needle is not None:
        detail += f", body has {needle!r}"
    return ("pass", detail)


def _run_git(root: Path, args: list[str]) -> tuple[str, str]:
    """Run one fixed, non-shell Git query against the declared project root."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "-c", "core.fsmonitor=false",
             "--no-optional-locks", *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ("error", f"git_state command failed: {exc}")
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or "unknown Git error"
        return ("error", f"git_state command failed: {detail[:300]}")
    return ("pass", proc.stdout)


def chk_git_state(c: dict, root: Path) -> tuple[str, str]:
    """Verify selected local Git state without accepting claim-supplied argv."""
    requested = {key for key in ("clean", "branch", "commit") if key in c}
    if not requested:
        return ("error", "git_state requires at least one assertion: clean, branch, or commit")

    if "clean" in c and not isinstance(c["clean"], bool):
        return ("error", "git_state.clean must be a boolean")
    if "branch" in c and (not isinstance(c["branch"], str) or c["branch"] == ""):
        return ("error", "git_state.branch must be a non-empty string")
    expected_commit = c.get("commit")
    if "commit" in c and (
        not isinstance(expected_commit, str)
        or re.fullmatch(r"[0-9a-fA-F]{7,64}", expected_commit) is None
    ):
        return ("error", "git_state.commit must be a hexadecimal prefix of at least 7 characters")

    if "clean" in requested:
        status, output = _run_git(root, ["status", "--porcelain=v1", "--untracked-files=all"])
        if status == "error":
            return (status, output)
        actual_clean = output == ""
        if actual_clean != c["clean"]:
            state = "clean" if actual_clean else "dirty"
            expected = "clean" if c["clean"] else "dirty"
            return ("fail", f"working tree is {state}, expected {expected}")

    if "branch" in requested:
        status, output = _run_git(root, ["branch", "--show-current"])
        if status == "error":
            return (status, output)
        actual_branch = output.strip()
        if actual_branch != c["branch"]:
            return ("fail", f"branch {actual_branch!r}, expected {c['branch']!r}")

    if "commit" in requested:
        status, output = _run_git(root, ["rev-parse", "--verify", "HEAD"])
        if status == "error":
            return (status, output)
        actual_commit = output.strip().lower()
        if not actual_commit.startswith(expected_commit.lower()):
            return ("fail", f"commit {actual_commit[:12]!r}, expected prefix {expected_commit!r}")

    details = []
    if "clean" in requested:
        details.append("clean" if c["clean"] else "dirty")
    if "branch" in requested:
        details.append(f"branch={c['branch']}")
    if "commit" in requested:
        details.append(f"commit={expected_commit}")
    return ("pass", "Git state matches: " + ", ".join(details))


def chk_tests_intact(c: dict, root: Path) -> tuple[str, str]:
    from .tests_intact import chk_tests_intact as compare_with_base
    return compare_with_base(c, root)


CHECKERS = {
    "file_exists": chk_file_exists,
    "file_contains": chk_file_contains,
    "path_moved": chk_path_moved,
    "frontmatter": chk_frontmatter,
    "glob_count": chk_glob_count,
    "command": chk_command,
    "http_probe": chk_http_probe,
    "git_state": chk_git_state,
    "tests_intact": chk_tests_intact,
}


# ---------- verification driver ----------


def verify_claim(record: dict, root: Path, *, allowed_check_types: frozenset[str] | None = None,
                 acceptance_requirement: bool = False,
                 command_cache: dict | None = None,
                 superseded_by: dict | None = None) -> dict:
    claim = record.get("claim", "(no description)")
    # SPEC: severity is RED or YELLOW. Anything else (empty, GREEN, typos)
    # must not demote a failed claim out of the exit gate — default to RED.
    raw_sev = record.get("severity", "RED")
    severity = str(raw_sev if raw_sev is not None else "RED").upper().strip()
    if severity not in ("RED", "YELLOW"):
        severity = "RED"
    check = record.get("check")
    base = {"claim": claim, "session": record.get("session", ""),
            "severity": severity, "verification_scope": "check only"}
    # Only the requirement-event evaluator grants this role. Claim-file fields
    # are author input and cannot promote a string check to an acceptance check.
    if acceptance_requirement:
        base.update(requirement_id=record["requirement_id"], scope=record.get("scope"),
                    verification_scope="declared acceptance check")
    if record.get("_parse_error"):
        # A corrupt ledger line is never harmless: it could be a real claim.
        return {**base, "type": None, "status": "error",
                "detail": f"unparseable ledger line: {record['_parse_error']}"}
    if "supersedes" in record:
        # evaluate_records drops sound markers, so only a broken one gets here.
        # Test it before retraction: retraction fields must not hide it.
        problem = supersession_error(record) or "a supersession marker is not a claim"
        return {**base, "type": None, "status": "error",
                "detail": f"invalid supersession record: {problem}"}
    if record.get("_append_retraction_reason"):
        return {**base, "type": None, "status": "skipped", "retracted": True,
                "detail": f"retracted: {record['_append_retraction_reason']}"}
    if record.get("retracted"):
        reason = str(record.get("retraction_reason", "claim retracted")).strip()
        return {**base, "type": None, "status": "skipped", "retracted": True,
                "detail": f"retracted: {reason or 'claim retracted'}"}
    # Like the acceptance role, only the evaluator grants this, from a sound
    # marker that pins this exact record. Claim-file fields cannot claim it.
    if superseded_by is not None:
        return {**base, "type": None, "status": "skipped",
                "superseded_by": superseded_by["session"],
                "detail": f"superseded by session {superseded_by['session']}: "
                          f"{superseded_by['reason']}"}
    if check is None:
        return {**base, "type": None, "status": "skipped",
                "detail": "no check spec (non-falsifiable); recorded only"}
    if not isinstance(check, dict):
        return {**base, "type": None, "status": "error",
                "detail": f"check must be a JSON object, got {type(check).__name__}"}
    ctype = check.get("type")
    if not isinstance(ctype, str):
        return {**base, "type": None, "status": "error", "detail": "check type must be a string"}
    if allowed_check_types is not None and ctype not in allowed_check_types:
        return {**base, "type": ctype, "status": "error",
                "policy_disabled": True,
                "detail": "check disabled by read-only verification policy"}
    fn = CHECKERS.get(ctype)
    if fn is None:
        return {**base, "type": ctype, "status": "error",
                "detail": f"unknown check type {ctype!r}"}
    try:
        if ctype == "command":
            from .snapshot import session_exclusions
            scope = session_exclusions(root, record.get("session", ""))
            evidence = {} if acceptance_requirement or command_cache is not None else None
            status, detail = chk_command(check, root, evidence=evidence,
                                         command_cache=command_cache, snapshot_scope=scope)
            if evidence is not None:
                base["evidence"] = evidence
        else:
            status, detail = fn(check, root)
    except PathEscapeError as e:
        status, detail = "fail", str(e)
    except PathArgError as e:
        status, detail = "error", str(e)
    except KeyError as e:
        status, detail = "error", f"missing arg {e}"
    except TypeError as e:
        # Bad field types (non-string paths, etc.) — surface the message cleanly.
        status, detail = "error", str(e)
    except Exception as e:  # noqa: BLE001
        status, detail = "error", f"checker raised: {e}"
    return {**base, "type": ctype, "status": status, "detail": detail}


def _record_key(record: dict) -> tuple[str, str]:
    return (str(record.get("session", "")), str(record.get("claim", "")))


def apply_append_retractions(records: list[dict]) -> list[dict]:
    """Honor later append-only retraction records without rewriting history.

    Inline retractions (`"retracted": true` on the claim itself) still work.
    This form lets the ledger keep the original bad claim and append a later
    record that identifies it:
        {"retracted": true, "retracts": {"session": "...", "claim": "..."},
         "retraction_reason": "..."}

    A retraction suppresses only *prior* targets in ledger order. A later
    re-claim with the same session+claim text is a new live claim and is not
    permanently killed by an earlier retraction.
    """
    # (index, key, reason) for each referencing retraction, in file order.
    events: list[tuple[int, tuple[str, str], str]] = []
    for i, record in enumerate(records):
        target = record.get("retracts")
        if not record.get("retracted") or not isinstance(target, dict):
            continue
        key = (str(target.get("session", "")), str(target.get("claim", "")))
        if key == ("", ""):
            continue
        reason = str(record.get("retraction_reason", "claim retracted by later record")).strip()
        events.append((i, key, reason or "claim retracted by later record"))

    if not events:
        return records

    out: list[dict] = []
    for i, record in enumerate(records):
        # Referencing retraction markers are bookkeeping; leave them untouched
        # (evaluate_records drops them from the active claim list separately).
        if record.get("retracted") and isinstance(record.get("retracts"), dict):
            out.append(record)
            continue
        key = _record_key(record)
        reason = None
        for j, rkey, rreason in events:
            # Only a retraction that appears *after* this record can suppress it.
            if j > i and rkey == key:
                reason = rreason
                break
        if reason is not None:
            patched = dict(record)
            patched["_append_retraction_reason"] = reason
            out.append(patched)
        else:
            out.append(record)
    return out


def supersession_error(record: dict) -> str | None:
    """Why a supersession marker cannot be honored, or None when it can.

    A marker records that a later session's change replaced another
    session's claim. It lives in the superseding session's own file:
        {"session": "...", "supersedes": {"session": "...", "claim": "...",
         "ts": "..."}, "supersession_reason": "..."}
    """
    target = record.get("supersedes")
    if not isinstance(target, dict) or not all(
            isinstance(target.get(key), str) and target[key]
            for key in ("session", "claim", "ts")):
        return "supersedes must name the session, claim and ts of one claim record"
    reason = record.get("supersession_reason")
    if not isinstance(reason, str) or not reason.strip():
        return "supersession_reason must not be empty"
    session = record.get("session")
    if not isinstance(session, str) or not session:
        return "the superseding session is missing"
    if session == target["session"]:
        return "a session cannot supersede its own claim; retract it instead"
    # A sound marker is dropped from the claim list, so it must not carry one.
    if any(key in record for key in ("claim", "check", "retracted", "retracts")):
        return "a supersession record cannot also be a claim or a retraction"
    return None


def _supersession_targets(markers: list[dict]) -> dict[tuple[str, str, str], dict]:
    """Map each pinned (session, claim, ts) to the session that superseded it."""
    targets: dict[tuple[str, str, str], dict] = {}
    for marker in markers:
        if "supersedes" in marker and supersession_error(marker) is None:
            target = marker["supersedes"]
            targets[(target["session"], target["claim"], target["ts"])] = {
                "session": marker["session"],
                "reason": marker["supersession_reason"].strip(),
            }
    return targets


def is_scored(row: dict) -> bool:
    """Retracted and superseded rows are rendered, but they are not outstanding."""
    return not (row.get("retracted") or row.get("superseded_by"))


def evaluate_records(records: list[dict], root: Path, label: str = "", *,
                     supersessions: list[dict] | None = None,
                     allowed_check_types: frozenset[str] | None = None,
                     command_cache: dict | None = None) -> dict:
    """Verify a list of claim records. Verdict: any failed RED claim => RED;
    any other failure or checker error => YELLOW; else GREEN.

    `supersessions` adds markers from outside `records`: another session's
    file or another day can acknowledge a claim listed here.
    """
    records = apply_append_retractions(records)
    superseded = _supersession_targets([*records, *(supersessions or [])])
    results = []
    acknowledged = []
    for r in records:
        # Sound supersession and retraction markers are bookkeeping, not
        # claims; do not list them. A broken supersession stays visible.
        if "supersedes" in r and supersession_error(r) is None:
            target = r["supersedes"]
            acknowledged.append({"session": target["session"], "claim": target["claim"],
                                 "ts": target["ts"], "by": r["session"],
                                 "reason": r["supersession_reason"].strip()})
            continue
        if "supersedes" not in r and r.get("retracted") and isinstance(r.get("retracts"), dict):
            continue
        key = (str(r.get("session", "")), str(r.get("claim", "")), str(r.get("ts", "")))
        results.append(verify_claim(r, root, allowed_check_types=allowed_check_types,
                                    command_cache=command_cache,
                                    superseded_by=superseded.get(key)))
    fails = [r for r in results if r["status"] == "fail"]
    errors = [r for r in results if r["status"] == "error"]
    red = [r for r in fails if r["severity"] == "RED"]
    if red:
        verdict = "RED"
    elif fails or errors:
        verdict = "YELLOW"
    else:
        verdict = "GREEN"
    gaps = gaps_payload({"results": results})
    # A retracted or superseded claim is not outstanding. It is never checked,
    # so counting it in the denominator makes a clean run look incomplete. It
    # is still rendered; it just is not scored.
    scored = [r for r in results if is_scored(r)]
    passed = sum(1 for r in scored if r["status"] == "pass")
    return {"label": label, "verdict": verdict, "total": len(scored),
            "passed": passed, "results": results, "gaps": gaps,
            "supersedes": acknowledged}


def gaps_payload(state: dict) -> list[dict]:
    """Compact unverified-claim list for refuse events and stop-hook stamps."""
    rows = state.get("results")
    if rows is None:
        rows = state.get("gaps", [])
    return [
        {
            "claim": r["claim"],
            "severity": r["severity"],
            "status": r["status"],
            "detail": r["detail"],
            "type": r.get("type"),
        }
        for r in rows
        if r.get("status") in ("fail", "error")
    ]


def render_report(state: dict) -> str:
    lines = [f"# Claims audit - {state['label']}", "",
             f"**Check verdict: {state['verdict']}**  "
             f"({state['passed']}/{state['total']} checks passed)", ""]
    outcome = state.get("outcome", {"verdict": "UNVERIFIED", "reason": "Individual checks only."})
    lines += [f"**Outcome: {outcome['verdict']}**. {outcome['reason']}", "",
              "Claim descriptions are author supplied. Results establish only the stated check.", ""]
    if not state["results"]:
        lines += ["No claims recorded.", ""]
        return "\n".join(lines)
    mark = {"pass": "OK", "fail": "XX", "error": "!!", "skipped": ".."}
    for r in state["results"]:
        # Severity says how bad a FAILURE would be and defaults to RED, so it
        # is only meaningful where the row actually failed. Printed on a pass it
        # is noise that reads as a failure.
        sev = f", {r['severity']}" if r["status"] in ("fail", "error") else ""
        lines.append(f"- {mark.get(r['status'], '??')} Check for claim: **{r['claim']}** "
                     f"(`{r['type']}`{sev})")
        lines.append(f"    - {r['detail']}")
    lines.append("")
    if state["gaps"]:
        lines += [f"## {len(state['gaps'])} gap(s) - a claimed 'done' is not real", ""]
        for g in state["gaps"]:
            lines.append(f"- [{g['severity']}/{g['status']}] {g['claim']} - {g['detail']}")
        lines.append("")
    from .explain import explain_state, render_explanation
    lines += ["## Explanation", "", render_explanation(explain_state(state)), ""]
    return "\n".join(lines)
