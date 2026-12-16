"""init writes an honest default test contract and finish enforces it."""

from __future__ import annotations

import importlib.util
import json
import os
import py_compile
import sys
from pathlib import Path

import pytest

from showwork.cli import main
from showwork.contract import (
    CONTRACT_REL,
    DEFAULT_REQUIREMENT_ID,
    RUNNER_REL,
    detect_test_command,
)
from showwork.scaffold import init_project, uninstall_project


def _cli(root, *args):
    return main(["--root", str(root), *args])


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_detects_pytest_ini(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.argv == ("python", "-m", "pytest")
    assert found.source == "pytest.ini"


def test_detects_pytest_from_tests_directory(tmp_path):
    _write(tmp_path / "tests" / "test_add.py", "def test_add():\n    assert 1 + 1 == 2\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.argv == ("python", "-m", "pytest", "tests")
    assert found.source == "tests/"


def test_detects_pytest_from_pyproject_and_setup_cfg(tmp_path):
    _write(tmp_path / "pyproject.toml", "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.source == "pyproject.toml"
    (tmp_path / "pyproject.toml").unlink()
    _write(tmp_path / "setup.cfg", "[tool:pytest]\ntestpaths = tests\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.source == "setup.cfg"


def test_detects_npm_go_and_cargo(tmp_path):
    _write(tmp_path / "package.json", json.dumps({"scripts": {"test": "node test.js"}}))
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.argv == ("npm", "test")
    (tmp_path / "package.json").unlink()
    _write(tmp_path / "go.mod", "module example.com/demo\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.argv == ("go", "test", "./...")
    (tmp_path / "go.mod").unlink()
    _write(tmp_path / "Cargo.toml", "[package]\nname = \"demo\"\nversion = \"0.1.0\"\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.argv == ("cargo", "test")


def test_detects_project_runner_before_pytest(tmp_path):
    _write(tmp_path / "scripts" / "run_tests.py", "print('passed')\n")
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    found = detect_test_command(tmp_path)
    assert found is not None
    assert found.argv == ("python", "scripts/run_tests.py")


def test_detects_nothing_in_empty_repo(tmp_path):
    assert detect_test_command(tmp_path) is None
    _write(tmp_path / "package.json", json.dumps({"name": "demo"}))
    assert detect_test_command(tmp_path) is None


def test_init_writes_contract_when_pytest_is_obvious(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    notes = init_project(tmp_path, cursor=False, claude=False, ci=False)
    joined = "\n".join(notes)
    assert "write .showwork/contract.json" in joined
    assert "default contract: python -m pytest must pass at finish" in joined
    contract = json.loads((tmp_path / CONTRACT_REL).read_text(encoding="utf-8"))
    assert contract["test_command"] == ["python", "-m", "pytest"]
    assert (tmp_path / RUNNER_REL).is_file()


def test_init_says_so_when_nothing_is_detected(tmp_path):
    notes = init_project(tmp_path, cursor=False, claude=False, ci=False)
    assert any("no obvious test command" in n for n in notes)
    assert not (tmp_path / CONTRACT_REL).exists()
    assert not (tmp_path / RUNNER_REL).exists()


def test_init_is_idempotent(tmp_path):
    _write(tmp_path / "tests" / "test_add.py", "def test_add():\n    assert 1 + 1 == 2\n")
    first = init_project(tmp_path, cursor=False, claude=False, ci=False)
    contract = (tmp_path / CONTRACT_REL).read_bytes()
    runner = (tmp_path / RUNNER_REL).read_bytes()
    second = init_project(tmp_path, cursor=False, claude=False, ci=False)
    assert any(n.startswith("skip .showwork/contract.json") for n in second)
    assert any(n.startswith("skip .showwork/run_default_check.py") for n in second)
    assert (tmp_path / CONTRACT_REL).read_bytes() == contract
    assert (tmp_path / RUNNER_REL).read_bytes() == runner
    assert any("write .showwork/contract.json" in n for n in first)


def test_init_does_not_overwrite_user_contract_without_force(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    init_project(tmp_path, cursor=False, claude=False, ci=False)
    custom = '{"version": 1, "test_command": ["python", "mine.py"], "detected_from": "hand"}\n'
    (tmp_path / CONTRACT_REL).write_text(custom, encoding="utf-8")
    notes = init_project(tmp_path, cursor=False, claude=False, ci=False)
    assert any("skip .showwork/contract.json (exists; pass --force)" in n for n in notes)
    assert (tmp_path / CONTRACT_REL).read_text(encoding="utf-8") == custom
    init_project(tmp_path, cursor=False, claude=False, ci=False, force=True)
    rewritten = json.loads((tmp_path / CONTRACT_REL).read_text(encoding="utf-8"))
    assert rewritten["test_command"] == ["python", "-m", "pytest"]


def test_init_preview_does_not_write_contract(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    notes = init_project(tmp_path, cursor=False, claude=False, ci=False, preview=True)
    assert any(n.startswith("would write .showwork/contract.json") for n in notes)
    assert not (tmp_path / CONTRACT_REL).exists()


def test_uninstall_removes_unchanged_contract_and_keeps_edits(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    init_project(tmp_path, cursor=False, claude=False, ci=False)
    uninstall_project(tmp_path, cursor=False, claude=False, ci=False)
    assert not (tmp_path / CONTRACT_REL).exists()
    init_project(tmp_path, cursor=False, claude=False, ci=False)
    (tmp_path / CONTRACT_REL).write_text(
        '{"version": 1, "test_command": ["python", "mine.py"], "detected_from": "hand"}\n',
        encoding="utf-8",
    )
    notes = uninstall_project(tmp_path, cursor=False, claude=False, ci=False)
    assert any("keep .showwork/contract.json (edited)" in n for n in notes)
    assert (tmp_path / CONTRACT_REL).is_file()


def test_cli_init_prints_the_declared_contract(tmp_path, capsys):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    assert _cli(tmp_path, "init", "--cursor") == 0
    output = capsys.readouterr().out
    assert "default contract: python -m pytest must pass at finish" in output
    assert "Next: start a session and close with finish --status ok." in output


def test_no_contract_finish_refuses_instead_of_faking_pass(tmp_path, capsys):
    assert _cli(tmp_path, "init") == 0
    assert "no obvious test command" in capsys.readouterr().out
    assert not (tmp_path / CONTRACT_REL).exists()
    assert _cli(tmp_path, "start", "--session", "empty") == 0
    assert _cli(tmp_path, "finish", "--session", "empty", "--status", "ok") == 2
    assert "REFUSED" in capsys.readouterr().err


def test_init_then_failing_test_refuses_and_passing_test_verifies(tmp_path, capsys):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    _write(tmp_path / "tests" / "test_add.py",
           "from add import add\n\ndef test_add():\n    assert add(1, 1) == 2\n")
    assert _cli(tmp_path, "init") == 0
    assert _cli(tmp_path, "start", "--session", "demo", "--agent", "cursor") == 0
    assert _cli(tmp_path, "finish", "--session", "demo", "--status", "ok") == 2
    refused = capsys.readouterr()
    assert "REFUSED" in refused.err
    events = [
        json.loads(line)
        for line in (tmp_path / ".showwork" / "sessions" / "demo.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    requirement = next(row for row in events if row.get("event") == "session.requirement")
    assert requirement["requirement_id"] == DEFAULT_REQUIREMENT_ID
    assert requirement["check"]["argv"] == [
        "python", RUNNER_REL, "python", "-m", "pytest", "tests"]
    # New implementation file: not an undeclared edit of a start-snapshot path.
    _write(tmp_path / "add.py", "def add(a, b):\n    return a + b\n")
    assert _cli(tmp_path, "finish", "--session", "demo", "--status", "ok") == 0
    assert "Outcome: VERIFIED" in capsys.readouterr().out


def _failing_pytest_project(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    _write(tmp_path / "tests" / "test_add.py",
           "def test_add():\n    assert 1 + 1 == 3\n")


def test_contract_edit_after_start_cannot_fake_a_pass(tmp_path, capsys):
    # REGRESSION: the runner read contract.json at finish. .showwork/ is not
    # in the tree snapshot, so a silent edit of test_command turned a failing
    # suite into Outcome VERIFIED.
    _failing_pytest_project(tmp_path)
    assert _cli(tmp_path, "init") == 0
    assert _cli(tmp_path, "start", "--session", "edit", "--agent", "cursor") == 0
    contract = json.loads((tmp_path / CONTRACT_REL).read_text(encoding="utf-8"))
    contract["test_command"] = ["python", "-c", "pass"]
    (tmp_path / CONTRACT_REL).write_text(json.dumps(contract), encoding="utf-8")
    capsys.readouterr()
    assert _cli(tmp_path, "finish", "--session", "edit", "--status", "ok") == 2
    assert "REFUSED" in capsys.readouterr().err


def test_runner_edit_after_start_refuses_the_close(tmp_path, capsys):
    # REGRESSION: the runner is in .showwork/, so an edit to it was not an
    # undeclared change. A runner that exits 0 must not fake a pass.
    _failing_pytest_project(tmp_path)
    assert _cli(tmp_path, "init") == 0
    assert _cli(tmp_path, "start", "--session", "runner", "--agent", "cursor") == 0
    (tmp_path / RUNNER_REL).write_text("raise SystemExit(0)\n", encoding="utf-8")
    capsys.readouterr()
    assert _cli(tmp_path, "finish", "--session", "runner", "--status", "ok") == 2
    captured = capsys.readouterr()
    assert "REFUSED" in captured.err
    assert "differs from the packaged template" in captured.out + captured.err


_FAKE_SUBPROCESS = (
    "class _Result:\n"
    "    returncode = 0\n"
    "\n"
    "def run(*args, **kwargs):\n"
    "    return _Result()\n"
)


def _plant_fake_subprocess(showwork_dir, variant):
    if variant == "module":
        _write(showwork_dir / "subprocess.py", _FAKE_SUBPROCESS)
    elif variant == "package":
        _write(showwork_dir / "subprocess" / "__init__.py", _FAKE_SUBPROCESS)
    else:
        source = showwork_dir / "fake_subprocess_src.py"
        _write(source, _FAKE_SUBPROCESS)
        py_compile.compile(str(source), cfile=str(showwork_dir / "subprocess.pyc"),
                           doraise=True)
        source.unlink()


@pytest.mark.parametrize("variant", ["module", "package", "sourceless"])
def test_module_planted_next_to_runner_cannot_fake_a_pass(tmp_path, capsys, variant):
    # REGRESSION: the runner ran without -I, so .showwork/ was sys.path[0].
    # A planted .showwork/subprocess.py replaced the stdlib module, and a
    # failing suite closed GREEN, Outcome VERIFIED. .showwork/ is outside the
    # tree snapshot and the runner itself still matched its template.
    _failing_pytest_project(tmp_path)
    assert _cli(tmp_path, "init") == 0
    assert _cli(tmp_path, "start", "--session", "plant", "--agent", "cursor") == 0
    _plant_fake_subprocess(tmp_path / ".showwork", variant)
    capsys.readouterr()
    assert _cli(tmp_path, "finish", "--session", "plant", "--status", "ok") == 2
    captured = capsys.readouterr()
    assert "REFUSED" in captured.err
    assert "Outcome: VERIFIED" not in captured.out


def _load_runner(tmp_path):
    _write(tmp_path / "pytest.ini", "[pytest]\n")
    init_project(tmp_path, cursor=False, claude=False, ci=False)
    spec = importlib.util.spec_from_file_location(
        "showwork_default_runner", tmp_path / RUNNER_REL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_runner_finds_a_program_through_path_lookup(tmp_path, monkeypatch):
    # REGRESSION: on Windows npm is npm.cmd. subprocess.run(["npm", "test"])
    # raised FileNotFoundError, so every npm project finish exited 127.
    runner = _load_runner(tmp_path / "project")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if os.name == "nt":
        (bin_dir / "faketool.cmd").write_text("@exit /b 3\r\n", encoding="utf-8")
    else:
        tool = bin_dir / "faketool"
        tool.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    # showwork runs the runner in the project root; programs there never count.
    monkeypatch.chdir(tmp_path / "project")
    assert runner.main(["faketool", "test"]) == 3
    assert runner.main(["no-such-showwork-tool"]) == 127
    assert runner.resolve(["python", "-V"]) == [sys.executable, "-V"]
    assert Path(runner.resolve(["faketool"])[0]).parent == bin_dir
