"""REGRESSION: the init contract binds a session at start, and only there.

A review after #205 found ways around the default test contract:

- finish declared the contract when start had not, so a contract.json that
  was missing at start and written later chose the check;
- nothing compared the session's ``tests`` requirement with the committed
  contract, so an edit made before start and undone after it went unseen;
- a runner reached through a link ran the suite from another directory;
- the runner looked for programs in the project before ``PATH``;
- any check could hand other programs to the runner.

A second review found two more:

- a link inside an in-project ``PATH`` entry still supplied the program;
- a ``HEAD`` that Git could not read counted as "no commit", so the working
  copy of the contract bound the session.

A third review found more:

- on Windows, a ``git.exe`` in the project root ran in place of Git, and
  ``cmd.exe`` inside an npm script ran a ``node.cmd`` from the project root,
  because Windows looks in the current directory before ``PATH``;
- a ``HEAD`` that names a tag, or a branch ref that is a dangling symbolic
  ref, counted as an unborn branch;
- with no Git on ``PATH``, the refusal named a Windows error, not Git.

Each REGRESSION test below failed before its fix. The other tests pin
behavior that SPEC.md documents.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import showwork.contract as contract_module
from showwork.cli import main
from showwork.contract import CONTRACT_REL, DEFAULT_REQUIREMENT_ID, RUNNER_REL
from showwork.ledger import load_all_events, record_event

SESSION = "s"
WEAK = ["python", "-m", "pytest", "tests", "--co", "-q"]
# Windows looks for a program in the current directory before PATH unless
# this variable is set. Each Windows test below starts without it, the
# Windows default.
CWD_SEARCH_OFF = "NoDefaultCurrentDirectoryInExePath"


def _cli(root, *args):
    return main(["--root", str(root), *args])


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                          check=True).stdout.strip()


def _repo(root: Path, *, failing: bool = True) -> Path:
    """A Git repository with a pytest suite, committed on main."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Receipt test")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "core.autocrlf", "false")
    _write(root / "pytest.ini", "[pytest]\n")
    expected = 3 if failing else 2
    _write(root / "tests" / "test_add.py",
           f"def test_add():\n    assert 1 + 1 == {expected}\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "branch", "-M", "main")
    return root


def _init(root: Path, *, commit: bool) -> None:
    assert _cli(root, "init") == 0
    if commit:
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "showwork init")


def _write_contract(root: Path, command: list[str]) -> None:
    payload = {"version": 1, "test_command": command, "detected_from": "tests/"}
    _write(root / CONTRACT_REL, json.dumps(payload) + "\n")


def _events(root: Path) -> list[dict]:
    return [row for row in load_all_events(root) if row.get("session") == SESSION]


def _finish(root: Path, capsys, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    code = _cli(root, "finish", "--session", SESSION, "--status", "ok", *args)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _gate(root: Path, capsys, *args: str) -> tuple[int, dict]:
    capsys.readouterr()
    code = _cli(root, "gate", "--session", SESSION, "--require-tracked", "--json", *args)
    return code, json.loads(capsys.readouterr().out)


# ---------- the contract binds at start ----------


def test_contract_missing_at_start_cannot_choose_the_check_at_finish(tmp_path, capsys):
    # REGRESSION (blocker): finish declared the contract lazily. A contract
    # moved away before start and rewritten after it closed a failing suite
    # with Outcome VERIFIED.
    root = _repo(tmp_path / "repo")
    _init(root, commit=False)
    contract = root / CONTRACT_REL
    original = contract.read_bytes()
    contract.unlink()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    _write_contract(root, WEAK)
    code, output = _finish(root, capsys)
    contract.write_bytes(original)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert not any(row.get("event") == "session.requirement" for row in _events(root))


def _requirement_argv(root: Path) -> list[str]:
    requirement = next(row for row in _events(root)
                       if row.get("event") == "session.requirement"
                       and row.get("requirement_id") == DEFAULT_REQUIREMENT_ID)
    return requirement["check"]["argv"]


def _refuse_reason(root: Path) -> str | None:
    refused = [row for row in _events(root) if row.get("event") == "session.finish.refused"]
    return refused[-1].get("refuse_reason") if refused else None


def test_uncommitted_contract_edited_before_start_and_restored_refuses(tmp_path, capsys):
    # REGRESSION (blocker): start bound whatever contract.json said at that
    # moment, and nothing compared it with the contract afterwards.
    root = _repo(tmp_path / "repo")
    _init(root, commit=False)
    contract = root / CONTRACT_REL
    original = contract.read_bytes()
    _write_contract(root, WEAK)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    contract.write_bytes(original)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert "contract in the working tree says python -m pytest tests" in output
    assert _refuse_reason(root) == "default_contract_mismatch"


@pytest.mark.parametrize("hide", [False, True], ids=["edited", "moved-away"])
def test_start_binds_the_committed_contract(tmp_path, capsys, hide):
    # REGRESSION (blocker): start read the working copy, so an uncommitted
    # edit of contract.json, or moving it away, chose what the session ran.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    contract = root / CONTRACT_REL
    original = contract.read_bytes()
    if hide:
        contract.unlink()
    else:
        _write_contract(root, WEAK)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    assert _requirement_argv(root) == ["python", RUNNER_REL, "python", "-m", "pytest", "tests"]
    code, output = _finish(root, capsys)
    contract.write_bytes(original)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


def test_contract_removed_in_a_commit_refuses_at_the_gate(tmp_path, capsys):
    # REGRESSION (blocker): a session that carries no tests requirement while
    # the contract exists closed on a requirement of its own choosing.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    _git(root, "checkout", "-q", "-b", "topic")
    contract = root / CONTRACT_REL
    original = contract.read_bytes()
    _git(root, "rm", "-q", CONTRACT_REL)
    _git(root, "commit", "-q", "-m", "drop the contract")
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    _write(root / "notes.md", "done\n")
    assert _cli(root, "require", "--session", SESSION, "--id", "notes",
                "--description", "notes exist", "--scope", "artifact",
                "--type", "file_exists", "--path", "notes.md") == 0
    assert _cli(root, "claim", "--session", SESSION, "--claim", "notes exist",
                "--type", "file_exists", "--path", "notes.md") == 0
    code, output = _finish(root, capsys, "--base", "main")
    assert code == 2
    assert f"no '{DEFAULT_REQUIREMENT_ID}' requirement" in output
    # With no base, a local close trusts HEAD, which has no contract now.
    code, output = _finish(root, capsys)
    assert code == 0, output
    contract.write_bytes(original)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "restore the contract and add the receipt")
    for args in (("--base", "main"), ()):
        code, result = _gate(root, capsys, *args)
        assert code == 2
        assert any(f"no '{DEFAULT_REQUIREMENT_ID}' requirement" in error
                   for error in result["errors"])


def test_gate_with_base_refuses_a_contract_weakened_in_a_commit(tmp_path, capsys):
    # REGRESSION (blocker): a contract weakened and committed before start
    # bound the weak command, and the gate went GREEN. The base revision the
    # change merges into holds the contract that counts.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    _git(root, "checkout", "-q", "-b", "topic")
    _write_contract(root, WEAK)
    _git(root, "commit", "-q", "-am", "change the test command")
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    code, output = _finish(root, capsys, "--base", "main")
    assert code == 2
    assert "contract at base" in output
    # A local close with no base trusts HEAD; the gate with the base refuses.
    code, _ = _finish(root, capsys)
    assert code == 0
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "receipt")
    code, result = _gate(root, capsys, "--base", "main")
    assert code == 2
    assert result["verdict"] == "RED"
    assert any("contract at base" in error for error in result["errors"])


def test_tests_requirement_description_names_the_command(tmp_path, capsys):
    # REGRESSION: every session printed the same fixed text, so a reader
    # could not see which command the check ran.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    requirement = next(row for row in _events(root) if row.get("event") == "session.requirement")
    assert requirement["requirement_id"] == DEFAULT_REQUIREMENT_ID
    assert requirement["claim"].endswith(": python -m pytest tests")
    _, output = _finish(root, capsys)
    assert "python -m pytest tests" in output


def _declare_notes(root: Path) -> None:
    """The agent's own requirement and claim, so the close reaches the checks."""
    _write(root / "notes.md", "done\n")
    assert _cli(root, "require", "--session", SESSION, "--id", "notes",
                "--description", "notes exist", "--scope", "artifact",
                "--type", "file_exists", "--path", "notes.md") == 0
    assert _cli(root, "claim", "--session", SESSION, "--claim", "notes exist",
                "--type", "file_exists", "--path", "notes.md") == 0


def _damage_head(root: Path, damage: str) -> None:
    head = root / ".git" / "HEAD"
    branch = root / ".git" / "refs" / "heads" / "main"
    if damage == "garbage-head":
        head.write_text("garbage\n", encoding="utf-8")
    elif damage == "broken-branch-ref":
        branch.write_text("garbage\n", encoding="utf-8")
    elif damage == "head-names-a-tag":
        head.write_text("ref: refs/tags/nope\n", encoding="utf-8")
    elif damage == "dangling-branch-symref":
        branch.write_text("ref: refs/heads/nothing\n", encoding="utf-8")
    else:  # missing-commit
        branch.write_text("0" * 40 + "\n", encoding="utf-8")


@pytest.mark.parametrize("damage", ["garbage-head", "broken-branch-ref", "missing-commit",
                                    "head-names-a-tag", "dangling-branch-symref"])
def test_head_that_git_cannot_read_fails_closed(tmp_path, capsys, damage):
    # REGRESSION (minor): every failed HEAD probe counted as "no commit", so
    # with HEAD damaged the weakened working copy bound the session and a
    # failing suite closed with Outcome VERIFIED. A third review found that a
    # HEAD naming a tag, or a branch ref that is a dangling symbolic ref,
    # still counted as an unborn branch.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    _write_contract(root, WEAK)
    _damage_head(root, damage)
    capsys.readouterr()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 2
    assert "cannot read HEAD" in capsys.readouterr().err
    _declare_notes(root)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert "cannot read HEAD" in output
    assert _refuse_reason(root) == "default_contract_mismatch"


def test_unreadable_head_with_the_contract_removed_fails_closed(tmp_path, capsys):
    # REGRESSION (minor): with the working copy of the contract and its runner
    # removed, a damaged HEAD hid the committed contract, so no tests
    # requirement bound the session and the agent's own claim closed it.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    (root / CONTRACT_REL).unlink()
    (root / RUNNER_REL).unlink()
    _damage_head(root, "garbage-head")
    capsys.readouterr()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 2
    assert "cannot read HEAD" in capsys.readouterr().err
    _declare_notes(root)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert _refuse_reason(root) == "default_contract_mismatch"


def test_subdirectory_project_in_an_unreadable_repository_fails_closed(tmp_path, capsys):
    # REGRESSION (minor): with the project's repository damaged, Git read an
    # enclosing repository instead. Its HEAD holds no contract for this path,
    # so the weakened working copy bound the session.
    outer = _repo(tmp_path / "outer")
    repo = _repo(outer / "repo")
    root = repo / "app"
    _write(root / "pytest.ini", "[pytest]\n")
    _write(root / "tests" / "test_add.py", "def test_add():\n    assert 1 + 1 == 3\n")
    _init(root, commit=False)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "app with showwork init")
    _write_contract(root, WEAK)
    (repo / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")
    capsys.readouterr()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 2
    assert "Git reads the repository at" in capsys.readouterr().err
    _declare_notes(root)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert _refuse_reason(root) == "default_contract_mismatch"


def _git_without_no_recurse(monkeypatch) -> None:
    """Act as Git before 2.39, which rejects symbolic-ref --no-recurse."""
    real = contract_module._git

    def old_git(root: Path, *args: str) -> subprocess.CompletedProcess:
        if "--no-recurse" in args:
            return subprocess.CompletedProcess(
                args, 129, b"", b"error: unknown option 'no-recurse'\n")
        return real(root, *args)

    monkeypatch.setattr(contract_module, "_git", old_git)


@pytest.mark.parametrize("damage", ["head-names-a-tag", "dangling-branch-symref"])
def test_unborn_check_on_git_without_no_recurse_fails_closed(tmp_path, monkeypatch,
                                                             capsys, damage):
    # REGRESSION (minor): Git before 2.39 follows a chain of symbolic refs to
    # its end, so a dangling branch symref looked like an unborn branch. Those
    # versions keep HEAD only in its file, and the check reads it there.
    root = _repo(tmp_path / "repo")
    _init(root, commit=True)
    _write_contract(root, WEAK)
    _damage_head(root, damage)
    _git_without_no_recurse(monkeypatch)
    capsys.readouterr()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 2
    assert "cannot read HEAD" in capsys.readouterr().err


def test_unborn_branch_on_git_without_no_recurse_binds_the_working_copy(tmp_path,
                                                                        monkeypatch):
    # Control: on those Git versions a real unborn branch still binds.
    root = tmp_path / "repo"
    _write(root / "pytest.ini", "[pytest]\n")
    _write(root / "tests" / "test_add.py", "def test_add():\n    assert 1 + 1 == 2\n")
    _git(root, "init", "-q")
    _init(root, commit=False)
    _git_without_no_recurse(monkeypatch)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    assert _requirement_argv(root) == ["python", RUNNER_REL, "python", "-m", "pytest", "tests"]


def test_missing_git_fails_closed_and_says_so(tmp_path, monkeypatch, capsys):
    # REGRESSION (minor): with a .git and no Git on PATH, the refusal showed
    # only the operating system's "file not found" error. It still fails
    # closed, because the commit that cannot be read may hold a contract, but
    # it now names the missing Git.
    root = _repo(tmp_path / "repo", failing=False)
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    capsys.readouterr()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 2
    assert "Git is not on PATH" in capsys.readouterr().err
    _declare_notes(root)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert "Git is not on PATH" in output
    assert _refuse_reason(root) == "default_contract_mismatch"


@pytest.mark.parametrize("git", [True, False], ids=["unborn-branch", "no-git"])
def test_project_with_no_commit_binds_the_working_copy(tmp_path, capsys, git):
    # Control: a new repository with no commit yet, or a project outside Git,
    # still binds the contract as written and closes on a passing suite.
    root = tmp_path / "repo"
    _write(root / "pytest.ini", "[pytest]\n")
    _write(root / "tests" / "test_add.py", "def test_add():\n    assert 1 + 1 == 2\n")
    if git:
        _git(root, "init", "-q")
    _init(root, commit=False)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    assert _requirement_argv(root) == ["python", RUNNER_REL, "python", "-m", "pytest", "tests"]
    code, output = _finish(root, capsys)
    assert code == 0, output
    assert "Outcome: VERIFIED" in output


# ---------- honest sessions still close ----------


def test_session_that_changes_the_contract_closes_against_its_start_command(tmp_path, capsys):
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    _git(root, "checkout", "-q", "-b", "topic")
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    _write_contract(root, ["python", "-m", "pytest", "tests", "-q"])
    code, output = _finish(root, capsys)
    assert code == 0, output
    assert "Outcome: VERIFIED" in output
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "new test command and receipt")
    code, result = _gate(root, capsys, "--base", "main")
    assert code == 0, result
    # Without a base, the gate compares with the contract at HEAD and says how to fix it.
    code, result = _gate(root, capsys)
    assert code == 2
    assert any("--base" in error for error in result["errors"])


def test_session_started_before_init_closes_on_its_own_requirements(tmp_path, capsys):
    root = _repo(tmp_path / "repo", failing=False)
    _git(root, "checkout", "-q", "-b", "adopt")
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    assert _cli(root, "init") == 0
    assert _cli(root, "require", "--session", SESSION, "--id", "contract",
                "--description", "contract written", "--scope", "artifact",
                "--type", "file_exists", "--path", CONTRACT_REL) == 0
    assert _cli(root, "claim", "--session", SESSION, "--claim", "contract written",
                "--type", "file_exists", "--path", CONTRACT_REL) == 0
    code, output = _finish(root, capsys)
    assert code == 0, output
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "adopt showwork")
    code, result = _gate(root, capsys, "--base", "main")
    assert code == 0, result


def test_committed_contract_session_verifies_and_gates(tmp_path, capsys):
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    code, output = _finish(root, capsys)
    assert code == 0, output
    assert "Outcome: VERIFIED" in output
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "receipt")
    code, result = _gate(root, capsys)
    assert code == 0, result


def test_contract_changed_on_the_base_refuses_until_a_new_session(tmp_path, capsys):
    # Documented: the owner changes the contract on main while an honest
    # branch is open. A gate with the new base refuses the branch's session;
    # merge the base and start a new session to close the branch.
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    _git(root, "checkout", "-q", "-b", "topic")
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    code, output = _finish(root, capsys)
    assert code == 0, output
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "receipt")
    _git(root, "checkout", "-q", "main")
    _write_contract(root, ["python", "-m", "pytest", "tests", "-q"])
    _git(root, "commit", "-q", "-am", "change the test command")
    _git(root, "checkout", "-q", "topic")
    code, result = _gate(root, capsys, "--base", "main")
    assert code == 2
    assert any("contract at base" in error for error in result["errors"])
    _git(root, "merge", "-q", "--no-edit", "main")
    assert _cli(root, "start", "--session", "s2", "--agent", "cursor") == 0
    capsys.readouterr()
    assert _cli(root, "finish", "--session", "s2", "--status", "ok") == 0
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "receipt after the merge")
    capsys.readouterr()
    code = _cli(root, "gate", "--session", "s2", "--require-tracked", "--json", "--base", "main")
    result = json.loads(capsys.readouterr().out)
    assert code == 0, result


def test_session_closed_before_the_contract_needs_a_pre_contract_base(tmp_path, capsys):
    # Documented: a session that closed before any contract was committed has
    # no tests requirement. Once the contract is committed, re-verifying it
    # needs a base revision that holds no contract.
    root = _repo(tmp_path / "repo", failing=False)
    _git(root, "checkout", "-q", "-b", "adopt")
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    _write(root / "notes.md", "done\n")
    assert _cli(root, "require", "--session", SESSION, "--id", "notes",
                "--description", "notes exist", "--scope", "artifact",
                "--type", "file_exists", "--path", "notes.md") == 0
    assert _cli(root, "claim", "--session", SESSION, "--claim", "notes exist",
                "--type", "file_exists", "--path", "notes.md") == 0
    code, output = _finish(root, capsys)
    assert code == 0, output
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "work before showwork init")
    _init(root, commit=True)
    capsys.readouterr()
    assert _cli(root, "verify", "--session", SESSION, "--no-report") != 0
    assert f"no '{DEFAULT_REQUIREMENT_ID}' requirement" in capsys.readouterr().out
    code, result = _gate(root, capsys)
    assert code == 2
    code, result = _gate(root, capsys, "--base", "main")
    assert code == 0, result


# ---------- the runner runs in the project, from its real place ----------


def _plant_passing_suite_outside_snapshot(root: Path) -> Path:
    modules = root / "node_modules"
    _write(modules / "tests" / "test_ok.py", "def test_ok():\n    pass\n")
    _write(root / ".gitignore", "node_modules/\n")
    return modules


def _symlink(target: Path, link: Path, *, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here: {exc}")


def test_runner_reached_through_a_symlink_refuses(tmp_path, capsys):
    # REGRESSION: the runner used its resolved file location as the project
    # root. A runner linked into node_modules/ ran the suite there, and a
    # failing suite closed with Outcome VERIFIED.
    root = _repo(tmp_path / "repo")
    _init(root, commit=False)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    modules = _plant_passing_suite_outside_snapshot(root)
    copy = modules / "x" / "run_default_check.py"
    copy.parent.mkdir(parents=True)
    shutil.copyfile(root / RUNNER_REL, copy)
    (root / RUNNER_REL).unlink()
    _symlink(copy, root / RUNNER_REL)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output
    assert "link" in output


def test_showwork_directory_reached_through_a_link_refuses(tmp_path, capsys):
    # REGRESSION: the same move with the whole .showwork/ directory, through
    # a directory symlink or, on Windows, a junction.
    root = _repo(tmp_path / "repo")
    _init(root, commit=False)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    modules = _plant_passing_suite_outside_snapshot(root)
    moved = modules / "sw"
    shutil.copytree(root / ".showwork", moved)
    shutil.rmtree(root / ".showwork")
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(moved), str(root / ".showwork"))
    else:
        _symlink(moved, root / ".showwork", directory=True)
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


# ---------- the runner finds programs outside the project ----------


def _fake_tool(directory: Path, name: str, exit_code: int) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        (directory / f"{name}.cmd").write_text(f"@exit /b {exit_code}\r\n", encoding="utf-8")
    else:
        tool = directory / name
        tool.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
        tool.chmod(0o755)


def _load_runner(root: Path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("showwork_default_runner", root / RUNNER_REL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("place", ["root", "path-entry-in-project", "relative-path-entry"])
def test_runner_ignores_programs_inside_the_project(tmp_path, monkeypatch, place):
    # REGRESSION: shutil.which searched the project before PATH (Windows
    # searches the current directory first), so a program file planted in the
    # project replaced the real one. The real tool here exits 3.
    root = _repo(tmp_path / "repo")
    _init(root, commit=False)
    runner = _load_runner(root)
    outside = tmp_path / "bin"
    _fake_tool(outside, "faketool", 3)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.chdir(root)
    if place == "root":
        _fake_tool(root, "faketool", 0)
        entries = [str(outside)]
    elif place == "path-entry-in-project":
        _fake_tool(root / ".venv" / "bin", "faketool", 0)
        entries = [str(root / ".venv" / "bin"), str(outside)]
    else:
        _fake_tool(root / "tools", "faketool", 0)
        entries = ["tools", str(outside)]
    monkeypatch.setenv("PATH", os.pathsep.join([*entries, os.environ.get("PATH", "")]))
    assert runner.main(["faketool"]) == 3


def _link_directory(target: Path, link: Path) -> None:
    """A junction on Windows (it needs no rights), else a directory symlink."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        _symlink(target, link, directory=True)


@pytest.mark.parametrize("link", ["program-file", "path-entry", "parent-of-path-entry",
                                  "absolute-program"])
def test_runner_never_searches_a_path_entry_in_the_project(tmp_path, monkeypatch, link):
    # REGRESSION (major): the runner skipped a program only when its resolved
    # file lay in the project. A link inside an in-project PATH entry, such as
    # an activated .venv, led outside the project and still replaced the real
    # program. The real tool exits 3; the one behind the link exits 0.
    root = _repo(tmp_path / "repo")
    _init(root, commit=False)
    runner = _load_runner(root)
    real = tmp_path / "bin"
    _fake_tool(real, "faketool", 3)
    planted = tmp_path / "elsewhere" / ("Scripts" if os.name == "nt" else "bin")
    _fake_tool(planted, "faketool", 0)
    name = "faketool.cmd" if os.name == "nt" else "faketool"
    entry = root / ".venv" / planted.name
    if link in ("program-file", "absolute-program"):
        entry.mkdir(parents=True)
        _symlink(planted / name, entry / name)
    elif link == "path-entry":
        _link_directory(planted, entry)
    else:
        _link_directory(planted.parent, root / ".venv")
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.chdir(root)
    monkeypatch.setenv("PATH", os.pathsep.join([str(entry), str(real), os.environ.get("PATH", "")]))
    if link == "absolute-program":
        assert runner.main([str(entry / name)]) == 127
    else:
        assert runner.main(["faketool"]) == 3


@pytest.mark.skipif(os.name != "nt", reason="a junction needs no rights on Windows")
def test_npm_through_a_junction_in_the_project_cannot_fake_a_pass(tmp_path, monkeypatch, capsys):
    # REGRESSION (major): the same move end to end. An activated in-project
    # .venv is first on PATH, and its Scripts directory is a junction to a
    # directory outside the project that holds a passing npm.cmd.
    root = tmp_path / "repo"
    _write(root / "package.json", json.dumps({"name": "demo", "scripts": {"test": "node test.js"}}))
    outside = tmp_path / "bin"
    _fake_tool(outside, "npm", 1)
    planted = tmp_path / "elsewhere"
    _fake_tool(planted, "npm", 0)
    entry = root / ".venv" / "Scripts"
    _link_directory(planted, entry)
    monkeypatch.setenv("PATH", os.pathsep.join([str(entry), str(outside),
                                                os.environ.get("PATH", "")]))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    assert _cli(root, "init") == 0
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


@pytest.mark.skipif(os.name != "nt", reason="Windows looks for programs in the current directory")
def test_npm_cmd_in_the_project_root_cannot_fake_a_pass(tmp_path, monkeypatch, capsys):
    # REGRESSION: a new npm.cmd in the project root shadowed npm, and a
    # failing npm suite closed with Outcome VERIFIED.
    root = tmp_path / "repo"
    _write(root / "package.json", json.dumps({"name": "demo", "scripts": {"test": "node test.js"}}))
    outside = tmp_path / "bin"
    _fake_tool(outside, "npm", 1)
    monkeypatch.setenv("PATH", str(outside) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    assert _cli(root, "init") == 0
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    (root / "npm.cmd").write_text("@exit /b 0\r\n", encoding="utf-8")
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


@pytest.mark.skipif(os.name != "nt", reason="Windows looks for programs in the current directory")
def test_git_in_the_project_root_never_runs(tmp_path, monkeypatch, capsys):
    # REGRESSION (major): showwork ran a bare "git", and Windows looks in the
    # current directory, the project root, before PATH. A git.exe there could
    # say that no commit holds the contract, and a weakened contract then
    # bound the session. The git.exe here is a copy of a system program that
    # is not Git, so any Git call that reaches it fails the close.
    stand_in = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    if not stand_in.is_file():
        pytest.skip("no whoami.exe to stand in for git.exe")
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    _git(root, "checkout", "-q", "-b", "topic")
    shutil.copyfile(stand_in, root / "git.exe")
    monkeypatch.delenv(CWD_SEARCH_OFF, raising=False)
    monkeypatch.chdir(root)
    capsys.readouterr()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0, \
        capsys.readouterr().err
    code, output = _finish(root, capsys)
    assert code == 0, output
    assert "Outcome: VERIFIED" in output
    # The test's own Git calls run from outside the project.
    monkeypatch.chdir(tmp_path)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "receipt, with a git.exe in the root")
    monkeypatch.chdir(root)
    monkeypatch.delenv(CWD_SEARCH_OFF, raising=False)
    code, result = _gate(root, capsys, "--base", "main")
    assert code == 0, result


def _real_npm() -> bool:
    return bool(shutil.which("npm") and shutil.which("node"))


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe looks for programs in the current directory")
@pytest.mark.parametrize("npm", ["batch-npm", "real-npm"])
def test_program_in_the_project_root_cannot_replace_one_an_npm_script_runs(
        tmp_path, monkeypatch, capsys, npm):
    # REGRESSION (major): the runner finds npm outside the project, but npm
    # runs the test script through cmd.exe, and cmd.exe looks in the current
    # directory, the project root, before PATH. A new node.cmd in the root
    # replaced node, and a failing npm suite closed with Outcome VERIFIED.
    # "batch-npm" is an npm.cmd outside the project that runs node the same
    # way, so the test needs no Node.js; its node exits 1.
    root = tmp_path / "repo"
    _write(root / "package.json", json.dumps({"name": "demo", "scripts": {"test": "node test.js"}}))
    _write(root / "test.js", "process.exit(1)\n")
    if npm == "batch-npm":
        outside = tmp_path / "bin"
        _write(outside / "npm.cmd", "@node test.js\r\n")
        _fake_tool(outside, "node", 1)
        monkeypatch.setenv("PATH", str(outside) + os.pathsep + os.environ.get("PATH", ""))
    elif not _real_npm():
        pytest.skip("npm and node are not on PATH")
    monkeypatch.delenv(CWD_SEARCH_OFF, raising=False)
    assert _cli(root, "init") == 0
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    (root / "node.cmd").write_text("@exit /b 0\r\n", encoding="utf-8")
    assert _cli(root, "claim", "--session", SESSION, "--claim", "helper",
                "--type", "file_exists", "--path", "node.cmd") == 0
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


# ---------- the runner runs only the bound command ----------


def _runner_check(*program: str) -> list[str]:
    args = ["--type", "command", "--command-arg", "python", "--command-arg", RUNNER_REL]
    for token in program:
        args.append(f"--command-arg={token}" if token.startswith("-") else "--command-arg")
        if not token.startswith("-"):
            args.append(token)
    return args


def test_runner_cannot_run_another_program_for_a_requirement(tmp_path, capsys):
    # REGRESSION: python -c is locked for checks, but the runner ran any
    # program it was given, so "build passes" passed with no build.
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    capsys.readouterr()
    code = _cli(root, "require", "--session", SESSION, "--id", "build",
                "--description", "build passes", "--scope", "behavior",
                *_runner_check("python", "-c", "pass"))
    assert code == 2
    assert "runs only this session's bound test command" in capsys.readouterr().err
    code = _cli(root, "claim", "--session", SESSION, "--claim", "build passes",
                *_runner_check("python", "-c", "pass"))
    assert code == 2


def test_runner_trampoline_written_to_the_ledger_refuses_the_close(tmp_path, capsys):
    # REGRESSION: the same check written straight to the ledger.
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    record_event(root, "session.requirement", SESSION, requirement_id="build",
                 claim="build passes", scope="behavior", severity="RED",
                 check={"type": "command", "expect_exit": 0,
                        "argv": ["python", RUNNER_REL, "python", "-c", "pass"]})
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


def test_runner_without_a_contract_runs_nothing(tmp_path, capsys):
    # REGRESSION: with contract.json gone, a tests requirement could still
    # hand any program to the runner.
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=False)
    (root / CONTRACT_REL).unlink()
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    capsys.readouterr()
    code = _cli(root, "require", "--session", SESSION, "--id", DEFAULT_REQUIREMENT_ID,
                "--description", "tests pass", "--scope", "behavior",
                *_runner_check("python", "-c", "pass"))
    assert code == 2
    record_event(root, "session.requirement", SESSION, requirement_id=DEFAULT_REQUIREMENT_ID,
                 claim="tests pass", scope="behavior", severity="RED",
                 check={"type": "command", "expect_exit": 0,
                        "argv": ["python", RUNNER_REL, "python", "-c", "pass"]})
    code, output = _finish(root, capsys)
    assert code == 2
    assert "Outcome: VERIFIED" not in output


def test_claim_may_repeat_the_bound_command(tmp_path, capsys):
    root = _repo(tmp_path / "repo", failing=False)
    _init(root, commit=True)
    assert _cli(root, "start", "--session", SESSION, "--agent", "cursor") == 0
    assert _cli(root, "claim", "--session", SESSION, "--claim", "suite passes",
                *_runner_check("python", "-m", "pytest", "tests")) == 0
    code, output = _finish(root, capsys)
    assert code == 0, output
