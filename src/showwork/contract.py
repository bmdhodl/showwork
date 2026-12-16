"""Detect an obvious test command and write an honest default contract.

``showwork init`` uses this so a new repository can close through ``finish``
without a handwritten ``require`` / ``claim``. A vacuous contract is worse
than none: if nothing is detected, nothing is written.

``contract.json`` only seeds new sessions. ``start`` copies its command into
the hash-chained ``tests`` requirement, and only ``start`` does; ``finish``
never declares it. Verification then compares that requirement with the
committed contract: the one at the trusted base revision when the caller gives
one, else the one at ``HEAD``. A session that has no ``tests`` requirement, or
one that runs another command, cannot close while a committed contract binds
it. The runner must equal the packaged template, must not be reached through a
link, and runs only the bound command. A change to any of them refuses the
close instead of faking a pass.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

CONTRACT_REL = ".showwork/contract.json"
RUNNER_REL = ".showwork/run_default_check.py"
CONTRACT_VERSION = 1
DEFAULT_REQUIREMENT_ID = "tests"
DEFAULT_DESCRIPTION = "the project test command must pass"
RUNNER_CHANGED = (
    f"{RUNNER_REL} differs from the packaged template; "
    "re-run showwork init --force"
)
RUNNER_LINKED = (
    f"{RUNNER_REL} is reached through a link, so it would run outside the project; "
    "the runner and .showwork/ must be a regular file and directory in the project root"
)
RUNNER_ONLY_BOUND = (
    f"{RUNNER_REL} runs only this session's bound test command "
    f"(its '{DEFAULT_REQUIREMENT_ID}' requirement); give other checks their own script"
)
CONTRACT_ROW = "default test contract"
GIT_MISSING = (
    "Git is not on PATH, so showwork cannot read the committed contract; "
    "install Git or add it to PATH"
)
NO_COMMAND_NOTE = (
    "no obvious test command (looked for pytest, npm test, go test, cargo test); "
    "no default contract written"
)

_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
_PYTEST_FILE = re.compile(r"(?:^|/)test_[^/]+\.py$|(?:^|/).+_test\.py$")


@dataclass(frozen=True)
class DetectedCommand:
    argv: tuple[str, ...]
    source: str


def detect_test_command(root: Path) -> DetectedCommand | None:
    """Return the first obvious test command, or None.

    Order is the first honest match, not a scored ranking: a project-local
    runner, then pytest markers, then ``npm test``, then Go, then Cargo.
    """
    root = root.resolve()
    if not root.is_dir():
        return None
    runner = root / "scripts" / "run_tests.py"
    if runner.is_file():
        return DetectedCommand(("python", "scripts/run_tests.py"), "scripts/run_tests.py")
    if (root / "pytest.ini").is_file() or _setup_cfg_has_pytest(root) or _pyproject_has_pytest(root):
        return DetectedCommand(_pytest_argv(root), _pytest_source(root))
    if _has_pytest_files(root / "tests"):
        return DetectedCommand(_pytest_argv(root), "tests/")
    npm = _npm_test(root)
    if npm is not None:
        return npm
    if (root / "go.mod").is_file():
        return DetectedCommand(("go", "test", "./..."), "go.mod")
    if (root / "Cargo.toml").is_file():
        return DetectedCommand(("cargo", "test"), "Cargo.toml")
    return None


def _pytest_argv(root: Path) -> tuple[str, ...]:
    if (root / "tests").is_dir():
        return ("python", "-m", "pytest", "tests")
    return ("python", "-m", "pytest")


def _pytest_source(root: Path) -> str:
    if (root / "pytest.ini").is_file():
        return "pytest.ini"
    if _setup_cfg_has_pytest(root):
        return "setup.cfg"
    return "pyproject.toml"


def _setup_cfg_has_pytest(root: Path) -> bool:
    text = _read_text(root / "setup.cfg")
    return text is not None and "[tool:pytest]" in text


def _pyproject_has_pytest(root: Path) -> bool:
    text = _read_text(root / "pyproject.toml")
    return text is not None and "[tool.pytest" in text


def _has_pytest_files(tests_dir: Path) -> bool:
    if not tests_dir.is_dir():
        return False
    try:
        for path in tests_dir.rglob("*.py"):
            relative = path.relative_to(tests_dir).as_posix()
            if _PYTEST_FILE.search(relative):
                return True
    except OSError:
        return False
    return False


def _npm_test(root: Path) -> DetectedCommand | None:
    path = root / "package.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return None
    test = scripts.get("test")
    if isinstance(test, str) and test.strip():
        return DetectedCommand(("npm", "test"), "package.json scripts.test")
    return None


def _read_text(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def render_contract(detected: DetectedCommand) -> str:
    payload = {
        "version": CONTRACT_VERSION,
        "test_command": list(detected.argv),
        "detected_from": detected.source,
    }
    return json.dumps(payload, indent=2) + "\n"


def runner_text() -> str:
    return (_TEMPLATE_DIR / "run_default_check.py").read_text(encoding="utf-8")


def is_default_runner(root: Path, script: Path) -> bool:
    """True when ``script`` is this project's generated default runner."""
    return script.resolve() == (root.resolve() / RUNNER_REL).resolve()


def runs_default_runner(root: Path, check: object) -> bool:
    """True when a command check names the runner, by its path or through a link."""
    if not isinstance(check, dict) or check.get("type") != "command":
        return False
    argv = check.get("argv")
    if not isinstance(argv, list) or len(argv) < 2 or not isinstance(argv[1], str):
        return False
    root = root.resolve()
    named = os.path.normcase(os.path.normpath(os.path.join(root, argv[1])))
    if named == os.path.normcase(os.path.normpath(os.path.join(root, RUNNER_REL))):
        return True
    try:
        return is_default_runner(root, root / argv[1])
    except (OSError, RuntimeError, ValueError):
        return False


def runner_location_error(root: Path) -> str | None:
    """Refuse a runner or ``.showwork/`` that a link or junction moves elsewhere.

    The test command runs in the project root. A linked runner used to place
    the suite in another directory, such as node_modules/, which the tree
    snapshot skips.
    """
    root = root.resolve()
    runner = root / RUNNER_REL
    if runner.parent.is_symlink() or runner.is_symlink():
        return RUNNER_LINKED
    try:
        real = runner.resolve(strict=True)
    except (OSError, RuntimeError):
        return f"{RUNNER_REL} is missing; re-run showwork init"
    if real != runner:
        return RUNNER_LINKED
    return None


def runner_matches_template(script: Path) -> bool:
    """Compare as text, so a CRLF checkout of the runner still matches."""
    try:
        return script.read_text(encoding="utf-8") == runner_text()
    except (OSError, UnicodeError):
        return False


def default_check(test_command: list[str]) -> dict:
    """The runner gets the command as arguments; the ledger pins them."""
    return {
        "type": "command",
        "argv": ["python", RUNNER_REL, *test_command],
        "expect_exit": 0,
    }


def describe(command: list[str] | tuple[str, ...]) -> str:
    """The requirement text names the exact command, so a reader sees what runs."""
    return f"{DEFAULT_DESCRIPTION}: {shlex.join(command)}"


def load_contract(root: Path) -> dict | None:
    path = root.resolve() / CONTRACT_REL
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{CONTRACT_REL} is not valid JSON: {exc}") from exc
    return parse_contract(text, CONTRACT_REL)


def parse_contract(text: str, label: str = CONTRACT_REL) -> dict:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{label} must contain a JSON object")
    if data.get("version") != CONTRACT_VERSION:
        raise ValueError(f"{label} version must be {CONTRACT_VERSION}")
    command = data.get("test_command")
    if not isinstance(command, list) or not command or not all(isinstance(item, str) for item in command):
        raise ValueError(f"{label} test_command must be a non-empty list of strings")
    return data


def write_default_contract(root: Path, *, force: bool = False, preview: bool = False) -> list[str]:
    """Write or skip the default contract. Never invents a command."""
    root = root.resolve()
    detected = detect_test_command(root)
    if detected is None:
        return [NO_COMMAND_NOTE]
    notes = [
        _write_generated(root, CONTRACT_REL, render_contract(detected), force, preview),
        _write_generated(root, RUNNER_REL, runner_text(), force, preview),
        (
            f"default contract: {shlex.join(detected.argv)} must pass at finish "
            f"(requirement id: {DEFAULT_REQUIREMENT_ID}). Commit {CONTRACT_REL}; start binds "
            "the committed command. Edit and commit it to change the command for sessions "
            "you start later."
        ),
    ]
    return notes


def uninstall_default_contract(root: Path, *, preview: bool = False) -> list[str]:
    """Remove only unchanged generated contract files."""
    root = root.resolve()
    notes: list[str] = []
    detected = detect_test_command(root)
    expected = {
        CONTRACT_REL: render_contract(detected) if detected is not None else None,
        RUNNER_REL: runner_text(),
    }
    for relative, text in expected.items():
        dest = root / relative
        if not dest.is_file():
            continue
        current = dest.read_text(encoding="utf-8")
        if text is None or current != text:
            notes.append(f"keep {relative} (edited)")
            continue
        notes.append(f"{'would remove' if preview else 'remove'} {relative}")
        if not preview:
            dest.unlink()
    return notes


def apply_default_contract(root: Path, session: str) -> dict | None:
    """Declare the init contract on a session that ``start`` just recorded.

    Only ``start`` calls this. It binds the committed contract at ``HEAD``
    when there is one, so an uncommitted edit, or a contract.json moved away,
    does not change what the session must run. A contract that appears later
    binds the next session; verification refuses a session that a committed
    contract should have bound and did not.
    """
    bound = bound_contract(root)
    if bound is None:
        return None
    runner = root.resolve() / RUNNER_REL
    if not runner.is_file():
        raise ValueError(
            f"{CONTRACT_REL} exists but {RUNNER_REL} is missing; re-run showwork init"
        )
    from .ledger import _latest_session_start, claims_for_session
    from .outcomes import record_requirement, requirement_records

    if not _latest_session_start(root, session):
        return None
    if any(row.get("requirement_id") == DEFAULT_REQUIREMENT_ID
           for row in requirement_records(root, session)):
        return None
    if claims_for_session(root, session):
        return None
    return record_requirement(
        root, session, DEFAULT_REQUIREMENT_ID, describe(bound.command),
        "behavior", default_check(list(bound.command)),
    )


@dataclass(frozen=True)
class BoundContract:
    """The contract a session must carry, and where it was read ("at HEAD")."""

    command: tuple[str, ...]
    source: str
    committed: bool


class GitMissing(OSError):
    """Git is not on PATH, so no committed contract can be read."""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    # Replace refs live under .git, and no fresh clone fetches them. Never let
    # one stand in for the committed contract.
    try:
        return subprocess.run(["git", "--no-replace-objects", "--literal-pathspecs",
                               "-C", str(root), *args], capture_output=True, timeout=15)
    except FileNotFoundError as exc:
        raise GitMissing(GIT_MISSING) from exc


def _git_marker(root: Path) -> Path | None:
    """The nearest directory, from the root up, that has a .git entry."""
    for place in (root, *root.parents):
        if os.path.lexists(place / ".git"):
            return place
    return None


def _head_target(root: Path) -> str | None:
    """The ref that HEAD names directly, or None when HEAD is not symbolic.

    A plain symbolic-ref follows a chain of symbolic refs to its end, so a
    branch ref that is a dangling symbolic ref looked like an unborn branch.
    Git before 2.39 cannot stop after one step (exit 129 for the unknown
    option); those versions keep HEAD only in its file, so read it there.
    """
    direct = _git(root, "symbolic-ref", "--quiet", "--no-recurse", "HEAD")
    if direct.returncode == 0:
        return direct.stdout.decode("utf-8", "replace").strip()
    if direct.returncode != 129:
        return None
    where = _git(root, "rev-parse", "--git-path", "HEAD")
    if where.returncode:
        return None
    head = root / where.stdout.decode("utf-8", "replace").strip()
    try:
        text = head.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return text[len("ref:"):].strip() if text.startswith("ref:") else None


def _unborn_branch(root: Path) -> bool:
    """True when HEAD names a branch that has no commit yet.

    HEAD must name a ref under refs/heads/ directly, and no ref of that name
    may exist. Under --quiet, Git reports a broken or dangling branch ref the
    same way as an unborn one, so check both kinds: for-each-ref lists a
    regular ref and warns about a broken one, and symbolic-ref reads a
    symbolic one even when it dangles. An unborn branch gives none of them.
    """
    name = _head_target(root)
    if not name or not name.startswith("refs/heads/"):
        return False
    listing = _git(root, "for-each-ref", "--format=%(refname)", name)
    if listing.returncode or listing.stdout.strip() or listing.stderr.strip():
        return False
    symbolic = _git(root, "symbolic-ref", "--quiet", name)
    return symbolic.returncode == 1 and not symbolic.stdout.strip()


def _other_repository(root: Path, marker: Path) -> str | None:
    """Why Git does not read the repository at ``marker``, or None when it does.

    With a damaged .git, Git reports no repository, or it reads an enclosing
    one whose HEAD holds no contract at this path.
    """
    top = _git(root, "rev-parse", "--show-toplevel")
    if top.returncode:
        detail = top.stderr.decode("utf-8", "replace").strip()
        return detail or "Git reads no repository there"
    top_path = top.stdout.decode("utf-8", "replace").strip()
    try:
        if os.path.samefile(top_path, marker):
            return None
    except OSError:
        pass
    return f"Git reads the repository at {top_path} instead"


def _has_head(root: Path) -> bool:
    """True when HEAD names a commit; False when no commit can hold a contract.

    No commit holds one when Git finds no repository at the project, or when
    HEAD is an unborn branch. Raises ValueError when the project has a .git
    that Git does not read as its repository, or when HEAD names no commit
    for any other reason, so a damaged HEAD cannot let the working copy of
    the contract bind the session.
    """
    marker = _git_marker(root)
    if marker is None:
        try:
            probe = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        except (OSError, subprocess.TimeoutExpired):
            return False
        return probe.returncode == 0
    unreadable = f"cannot read HEAD in the Git repository at {marker}"
    try:
        problem = _other_repository(root, marker)
        if problem is not None:
            raise ValueError(f"{unreadable}: {problem}")
        probe = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        if probe.returncode == 0:
            return True
        if probe.returncode == 1 and _unborn_branch(root):
            return False
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"{unreadable}: {exc}") from exc
    raise ValueError(f"{unreadable}: HEAD names no commit and is not an unborn branch")


def _committed_contract(root: Path, revision: str, label: str) -> dict | None:
    """The contract at a revision; None when the revision has none.

    Raises ValueError when Git cannot answer, so verification fails closed.
    """
    try:
        listing = _git(root, "ls-tree", "-z", revision, "--", CONTRACT_REL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cannot read {CONTRACT_REL} at {label}: {exc}") from exc
    if listing.returncode:
        detail = listing.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"cannot read {CONTRACT_REL} at {label}: {detail}")
    entry = listing.stdout.split(b"\0", 1)[0]
    if not entry:
        return None
    mode, kind, oid = entry.partition(b"\t")[0].split()
    if kind != b"blob" or mode not in (b"100644", b"100755"):
        raise ValueError(f"{CONTRACT_REL} at {label} is not a regular file")
    try:
        blob = _git(root, "cat-file", "blob", oid.decode("ascii"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cannot read {CONTRACT_REL} at {label}: {exc}") from exc
    if blob.returncode:
        raise ValueError(f"cannot read {CONTRACT_REL} at {label}")
    try:
        text = blob.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{CONTRACT_REL} at {label} is not UTF-8") from exc
    return parse_contract(text, f"{CONTRACT_REL} at {label}")


def bound_contract(root: Path, base_revision: str | None = None) -> BoundContract | None:
    """The contract that binds a session, or None when there is none.

    The committed contract counts: the one at ``base_revision`` (a trusted,
    resolved commit) when given, else the one at ``HEAD``. When it has none,
    the working copy is returned with ``committed=False``: nothing committed
    binds the session yet, but a runner check must still match it.
    """
    root = root.resolve()
    if base_revision is not None:
        label = f"base {base_revision[:12]}"
        contract = _committed_contract(root, base_revision, label)
        if contract is not None:
            return BoundContract(tuple(contract["test_command"]), f"at {label}", True)
    elif _has_head(root):
        contract = _committed_contract(root, "HEAD", "HEAD")
        if contract is not None:
            return BoundContract(tuple(contract["test_command"]), "at HEAD", True)
    contract = load_contract(root)
    if contract is None:
        return None
    return BoundContract(tuple(contract["test_command"]), "in the working tree", False)


def _contract_row(detail: str) -> dict:
    return {"claim": CONTRACT_ROW, "session": "", "severity": "RED",
            "type": "default_contract", "status": "fail", "detail": detail,
            "synthetic": True}


def _same_check(record: dict, expected: dict) -> bool:
    return record.get("scope") == "behavior" and record.get("check") == expected


def _shown(record: dict) -> str:
    argv = (record.get("check") or {}).get("argv")
    if isinstance(argv, list) and all(isinstance(item, str) for item in argv):
        return shlex.join(argv)
    return "a different check"


def contract_results(root: Path, requirements: list[dict], claims: list[dict],
                     base_revision: str | None = None) -> list[dict]:
    """Failing rows when a session is not held to its contract.

    - A committed contract binds the session. Its ``tests`` requirement must
      exist and run exactly that contract's command.
    - With no committed contract, a ``tests`` requirement that runs the runner
      must match the working copy, and the runner needs a contract.
    - Any other claim or requirement may hand the runner only the command
      that the session's ``tests`` requirement runs.
    """
    tests = next((row for row in requirements
                  if row.get("requirement_id") == DEFAULT_REQUIREMENT_ID), None)
    tests_runs_runner = tests is not None and runs_default_runner(root, tests.get("check"))
    try:
        bound = bound_contract(root, base_revision)
    except ValueError as exc:
        return [_contract_row(str(exc))]
    findings: list[str] = []
    if bound is not None and (bound.committed or tests_runs_runner):
        expected = default_check(list(bound.command))
        command = shlex.join(bound.command)
        if tests is None:
            findings.append(
                f"{CONTRACT_REL} {bound.source} says {command} must pass, but this "
                f"session has no '{DEFAULT_REQUIREMENT_ID}' requirement. Only start "
                "declares it; start a new session with the contract in place")
        elif not _same_check(tests, expected):
            detail = (f"the '{DEFAULT_REQUIREMENT_ID}' requirement runs {_shown(tests)}, "
                      f"but the contract {bound.source} says {command}")
            if bound.source == "at HEAD":
                detail += ("; if this session changed the contract, gate it with "
                           "--base <the branch it merges into>, and start later "
                           "sessions after the change is committed")
            findings.append(detail)
    elif tests_runs_runner:
        findings.append(f"the '{DEFAULT_REQUIREMENT_ID}' requirement runs {RUNNER_REL}, "
                        f"but there is no {CONTRACT_REL} to bind its command")
    bound_args = tests["check"]["argv"][2:] if tests_runs_runner else None
    for row in [*requirements, *claims]:
        if row is tests or not runs_default_runner(root, row.get("check")):
            continue
        if bound_args is None or row["check"]["argv"][2:] != bound_args:
            label = row.get("requirement_id") or row.get("claim") or "check"
            findings.append(f"{label}: {RUNNER_ONLY_BOUND}")
    return [_contract_row(detail) for detail in findings]


def runner_use_error(root: Path, session: str, requirement_id: str | None,
                     check: object) -> str | None:
    """Refuse, when it is declared, a check that misuses the default runner."""
    if not runs_default_runner(root, check):
        return None
    if requirement_id == DEFAULT_REQUIREMENT_ID:
        try:
            bound = bound_contract(root)
        except ValueError as exc:
            return str(exc)
        if bound is None:
            return f"{RUNNER_REL} runs only the command in {CONTRACT_REL}, and there is none"
        if check != default_check(list(bound.command)):
            return (f"the '{DEFAULT_REQUIREMENT_ID}' requirement must run the command in "
                    f"{CONTRACT_REL} {bound.source}: {shlex.join(bound.command)}")
        return None
    from .outcomes import requirement_records
    tests = next((row for row in requirement_records(root, session)
                  if row.get("requirement_id") == DEFAULT_REQUIREMENT_ID), None)
    if (tests is None or not runs_default_runner(root, tests.get("check"))
            or check["argv"][2:] != tests["check"]["argv"][2:]):
        return RUNNER_ONLY_BOUND
    return None


def _write_generated(root: Path, relative: str, text: str, force: bool, preview: bool) -> str:
    dest = root / relative
    if dest.is_file() and not force:
        return f"skip {relative} (exists; pass --force)"
    if preview:
        return f"would write {relative}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")
    return f"write {relative}"
