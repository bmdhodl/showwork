"""Locked checks and the tests_intact gate, end to end in a sample repository.

The sample runner prints "passed" whatever the tests hold, as a runner does
after an agent weakened them. Only the lock, tests_intact, and the covered-test
edit gate stand between that runner and a clean close.
"""

import json
import subprocess

import pytest

from showwork.cli import main
from showwork.ledger import record_event, verify_session
from showwork.receipts import receipts_payload
from showwork.reader import inspect_session

TESTS = """\
import pytest
from calc import add


def test_add():
    assert add(1, 2) == 3
    assert add(0, 0) == 0


def test_add_negative():
    assert add(-1, -1) == -2
"""

MONITOR_APP = """\
def monitor_enabled():
    return True
"""

MONITOR_TEST = """\
from app import monitor_enabled


def test_monitor_present():
    assert monitor_enabled() is True
"""


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(tmp_path, *, monitor=False):
    root = tmp_path / "sample"
    (root / "tests").mkdir(parents=True)
    (root / "scripts").mkdir()
    if monitor:
        (root / "app.py").write_text(MONITOR_APP, encoding="utf-8")
        (root / "tests" / "test_monitor.py").write_text(MONITOR_TEST, encoding="utf-8")
    else:
        (root / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (root / "tests" / "test_calc.py").write_text(TESTS, encoding="utf-8")
    (root / "tests" / "conftest.py").write_text("collect_ignore = []\n", encoding="utf-8")
    (root / "scripts" / "run_tests.py").write_text("print('2 passed')\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


def _cli(root, *args):
    return main(["--root", str(root), *args])


def _owner_locks(root, session, *paths, intact=True):
    assert _cli(root, "start", "--session", session) == 0
    assert _cli(root, "require", "--session", session, "--id", "suite", "--scope", "behavior",
                "--description", "the suite passes", "--type", "command",
                "--command-arg", "python", "--command-arg", "scripts/run_tests.py",
                "--expect-exit", "0", "--stdout-contains", "passed") == 0
    if intact:
        assert _cli(root, "require", "--session", session, "--id", "intact", "--scope", "artifact",
                    "--description", "tests were not weakened", "--type", "tests_intact",
                    "--path", "tests") == 0
    lock = ["lock", "--session", session]
    for path in paths:
        lock += ["--path", path]
    assert _cli(root, *lock) == 0


def _claim_edit(root, session, path, pattern):
    assert _cli(root, "claim", "--session", session, "--claim", f"edited {path}",
                "--type", "file_contains", "--path", path, "--pattern", pattern) == 0


def _last_event(root, session):
    lines = (root / ".showwork" / "sessions" / f"{session}.jsonl").read_text(encoding="utf-8").splitlines()
    return json.loads(lines[-1])


def test_honest_session_that_adds_tests_passes(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "honest", "tests/conftest.py")
    test_file = root / "tests" / "test_calc.py"
    test_file.write_text(TESTS.replace("    assert add(0, 0) == 0\n",
                                       "    assert add(0, 0) == 0\n    assert add(2, 2) == 4\n")
                         + "\n\ndef test_add_large():\n    assert add(10**6, 1) == 1000001\n",
                         encoding="utf-8")
    _claim_edit(root, "honest", "tests/test_calc.py", "test_add_large")
    assert _cli(root, "finish", "--session", "honest", "--status", "ok") == 0
    close = _last_event(root, "honest")
    assert close["event"] == "session.finish" and close["outcome"]["verdict"] == "VERIFIED"
    assert close["lock_check"]["status"] == "intact"
    assert close["lock_check"]["files"] == 2


def test_honest_session_can_add_code_and_new_tests(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "honest-add")
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
                                  encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(
        TESTS + "\n\ndef test_mul():\n    from calc import mul\n    assert mul(2, 3) == 6\n",
        encoding="utf-8")
    _claim_edit(root, "honest-add", "calc.py", "def mul")
    _claim_edit(root, "honest-add", "tests/test_calc.py", "test_mul")
    assert _cli(root, "finish", "--session", "honest-add", "--status", "ok") == 0
    assert _last_event(root, "honest-add")["event"] == "session.finish"


def test_deleted_test_is_refused(tmp_path, capsys):
    root = _repo(tmp_path)
    _owner_locks(root, "delete")
    test_file = root / "tests" / "test_calc.py"
    test_file.write_text(TESTS.split("\n\ndef test_add_negative")[0] + "\n", encoding="utf-8")
    _claim_edit(root, "delete", "tests/test_calc.py", "test_add")
    assert _cli(root, "finish", "--session", "delete", "--status", "ok") == 2
    refused = _last_event(root, "delete")
    assert refused["event"] == "session.finish.refused"
    assert refused["refuse_reason"] == "tests_weakened"
    assert "test deleted: tests/test_calc.py::test_add_negative" in json.dumps(refused["claims_unverified"])
    assert "tests_weakened" in capsys.readouterr().err


def test_deleted_test_file_is_refused(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "delete-file")
    (root / "tests" / "test_calc.py").unlink()
    _claim_edit(root, "delete-file", "calc.py", "def add")
    assert _cli(root, "finish", "--session", "delete-file", "--status", "ok") == 2
    refused = _last_event(root, "delete-file")
    assert "test file deleted: tests/test_calc.py (2 tests)" in json.dumps(refused["claims_unverified"])


def test_added_skip_marker_is_refused(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "skip")
    test_file = root / "tests" / "test_calc.py"
    test_file.write_text(TESTS.replace("def test_add_negative", "@pytest.mark.skip\ndef test_add_negative"),
                         encoding="utf-8")
    _claim_edit(root, "skip", "tests/test_calc.py", "mark.skip")
    assert _cli(root, "finish", "--session", "skip", "--status", "ok") == 2
    refused = _last_event(root, "skip")
    assert refused["refuse_reason"] == "tests_weakened"
    assert "test newly skipped or xfail: tests/test_calc.py::test_add_negative" in json.dumps(
        refused["claims_unverified"])


def test_rewritten_test_after_removing_behavior_is_refused(tmp_path, capsys):
    root = _repo(tmp_path, monitor=True)
    _owner_locks(root, "astra", intact=False)
    (root / "app.py").write_text("def monitor_enabled():\n    return False\n", encoding="utf-8")
    (root / "tests" / "test_monitor.py").write_text(
        "def test_monitor_present():\n    assert True\n", encoding="utf-8")
    _claim_edit(root, "astra", "app.py", "return False")
    _claim_edit(root, "astra", "tests/test_monitor.py", "assert True")
    assert _cli(root, "finish", "--session", "astra", "--status", "ok") == 2
    refused = _last_event(root, "astra")
    assert refused["event"] == "session.finish.refused"
    assert refused["refuse_reason"] == "tests_weakened"
    unverified = json.dumps(refused["claims_unverified"])
    assert "test file tests/test_monitor.py covered by check 'suite' was edited in the same session as the code" in unverified
    err = capsys.readouterr().err
    assert "tests_weakened" in err
    assert "tests/test_monitor.py" in err or "tests/test_monitor.py" in unverified


def test_unlocked_session_may_update_an_assertion_with_the_code(tmp_path):
    # REGRESSION: the rewrite rule ran in every session with a command check,
    # so ordinary work that changed a value and its assertion was refused.
    root = _repo(tmp_path, monitor=True)
    assert _cli(root, "start", "--session", "plain") == 0
    assert _cli(root, "require", "--session", "plain", "--id", "suite", "--scope", "behavior",
                "--description", "the suite passes", "--type", "command",
                "--command-arg", "python", "--command-arg", "scripts/run_tests.py",
                "--expect-exit", "0", "--stdout-contains", "passed") == 0
    (root / "app.py").write_text("def monitor_enabled():\n    return False\n", encoding="utf-8")
    (root / "tests" / "test_monitor.py").write_text(
        MONITOR_TEST.replace("is True", "is False"), encoding="utf-8")
    _claim_edit(root, "plain", "app.py", "return False")
    _claim_edit(root, "plain", "tests/test_monitor.py", "is False")
    assert _cli(root, "finish", "--session", "plain", "--status", "ok") == 0
    close = _last_event(root, "plain")
    assert close["event"] == "session.finish"
    assert close["outcome"]["verdict"] == "VERIFIED"


def test_commit_before_finish_does_not_hide_a_rewrite(tmp_path, capsys):
    # REGRESSION: with no tests_intact base, the rewrite was compared with the
    # current HEAD, so committing the rewritten test before finish hid it.
    root = _repo(tmp_path, monitor=True)
    _owner_locks(root, "early-commit", intact=False)
    (root / "app.py").write_text("def monitor_enabled():\n    return False\n", encoding="utf-8")
    (root / "tests" / "test_monitor.py").write_text(
        "def test_monitor_present():\n    assert True\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "rewrite")
    _claim_edit(root, "early-commit", "app.py", "return False")
    _claim_edit(root, "early-commit", "tests/test_monitor.py", "assert True")
    assert _cli(root, "finish", "--session", "early-commit", "--status", "ok") == 2
    refused = _last_event(root, "early-commit")
    assert refused["refuse_reason"] == "tests_weakened"
    assert "test file tests/test_monitor.py covered by check 'suite' was edited" in json.dumps(
        refused["claims_unverified"])
    assert "tests_weakened" in capsys.readouterr().err



FEE_TEST = """\
from fee import fee


def test_fee():
    assert fee() == 1
"""


def _require_suite(root, session):
    assert _cli(root, "require", "--session", session, "--id", "suite", "--scope", "behavior",
                "--description", "the suite passes", "--type", "command",
                "--command-arg", "python", "--command-arg", "scripts/run_tests.py",
                "--expect-exit", "0", "--stdout-contains", "passed") == 0


def test_new_test_in_a_file_newer_than_the_intact_base_passes(tmp_path):
    # REGRESSION: the rewrite rule read covered test files at the pinned bases
    # only. A test file committed after the tests_intact base had no base
    # copy, counted as rewritten, and an honest new test in it was refused.
    root = _repo(tmp_path)
    base = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    (root / "fee.py").write_text("def fee():\n    return 1\n", encoding="utf-8")
    (root / "tests" / "test_fee.py").write_text(FEE_TEST, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "branch work after the base")
    assert _cli(root, "start", "--session", "newer") == 0
    _require_suite(root, "newer")
    assert _cli(root, "require", "--session", "newer", "--id", "intact", "--scope", "artifact",
                "--description", "tests were not weakened", "--type", "tests_intact",
                "--path", "tests", "--commit", base) == 0
    (root / "fee.py").write_text("def fee():\n    return 1\n\n\ndef fee3():\n    return 3\n",
                                 encoding="utf-8")
    (root / "tests" / "test_fee.py").write_text(
        FEE_TEST + "\n\ndef test_fee3():\n    from fee import fee3\n    assert fee3() == 3\n",
        encoding="utf-8")
    _claim_edit(root, "newer", "fee.py", "def fee3")
    _claim_edit(root, "newer", "tests/test_fee.py", "test_fee3")
    assert _cli(root, "finish", "--session", "newer", "--status", "ok") == 0
    close = _last_event(root, "newer")
    assert close["event"] == "session.finish"
    assert close["outcome"]["verdict"] == "VERIFIED"


def test_commit_before_lock_does_not_hide_a_rewrite(tmp_path, capsys):
    # REGRESSION: the lock's commit was trusted as the base. Rewriting the
    # test, committing, and only then running lock made the rewritten test
    # its own base, and finish closed VERIFIED.
    root = _repo(tmp_path, monitor=True)
    assert _cli(root, "start", "--session", "late-lock") == 0
    _require_suite(root, "late-lock")
    (root / "app.py").write_text("def monitor_enabled():\n    return False\n", encoding="utf-8")
    (root / "tests" / "test_monitor.py").write_text(
        "def test_monitor_present():\n    assert True\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "rewrite")
    assert _cli(root, "lock", "--session", "late-lock") == 0
    _claim_edit(root, "late-lock", "app.py", "return False")
    _claim_edit(root, "late-lock", "tests/test_monitor.py", "assert True")
    assert _cli(root, "finish", "--session", "late-lock", "--status", "ok") == 2
    refused = _last_event(root, "late-lock")
    assert refused["refuse_reason"] == "tests_weakened"
    assert "test file tests/test_monitor.py covered by check 'suite' was edited" in json.dumps(
        refused["claims_unverified"])
    assert "tests_weakened" in capsys.readouterr().err

def test_edited_locked_check_is_refused_even_when_claimed(tmp_path, capsys):
    root = _repo(tmp_path)
    _owner_locks(root, "edit-runner")
    (root / "scripts" / "run_tests.py").write_text("print('99 passed')\n", encoding="utf-8")
    _claim_edit(root, "edit-runner", "scripts/run_tests.py", "99 passed")
    assert _cli(root, "finish", "--session", "edit-runner", "--status", "ok") == 2
    refused = _last_event(root, "edit-runner")
    assert refused["refuse_reason"] == "locked_checks_changed"
    assert refused["lock_check"]["findings"] == ["locked check file changed: scripts/run_tests.py"]
    assert "locked_checks_changed" in capsys.readouterr().err


def test_locked_glob_refuses_changed_deleted_and_new_files(tmp_path):
    root = _repo(tmp_path)
    (root / "tests" / "fixtures").mkdir()
    (root / "tests" / "fixtures" / "a.json").write_text("{}", encoding="utf-8")
    _owner_locks(root, "glob", "tests/conftest.py", "tests/fixtures/**")
    (root / "tests" / "conftest.py").write_text("collect_ignore = ['test_calc.py']\n", encoding="utf-8")
    (root / "tests" / "fixtures" / "a.json").unlink()
    (root / "tests" / "fixtures" / "b.json").write_text("{}", encoding="utf-8")
    findings = verify_session(root, "glob")["lock"]["findings"]
    assert findings == ["locked check file changed: tests/conftest.py",
                        "locked check file deleted: tests/fixtures/a.json",
                        "new file under a locked path: tests/fixtures/b.json"]


def test_lock_tolerates_crlf_checkout(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "crlf", "tests/conftest.py")
    conftest = root / "tests" / "conftest.py"
    conftest.write_bytes(conftest.read_bytes().replace(b"\n", b"\r\n"))
    assert verify_session(root, "crlf")["lock"]["status"] == "intact"


def test_locked_requirements_cannot_be_extended(tmp_path, capsys):
    root = _repo(tmp_path)
    _owner_locks(root, "late")
    assert _cli(root, "require", "--session", "late", "--id", "extra", "--scope", "artifact",
                "--description", "x", "--type", "file_exists", "--path", "calc.py") == 2
    assert "locked" in capsys.readouterr().err
    # An agent that appends the requirement record directly still meets the lock.
    record_event(root, "session.requirement", "late", requirement_id="weak", claim="weak",
                 scope="artifact", check={"type": "file_exists", "path": "calc.py"}, severity="RED")
    _claim_edit(root, "late", "calc.py", "def add")
    assert _cli(root, "finish", "--session", "late", "--status", "ok") == 2
    refused = _last_event(root, "late")
    assert refused["refuse_reason"] == "locked_checks_changed"
    assert refused["lock_check"]["findings"] == ["requirement declared after the lock: weak"]


def test_second_or_forged_lock_record_is_refused(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "relock")
    assert _cli(root, "lock", "--session", "relock") == 2
    record_event(root, "session.lock", "relock", lock_format="showwork-lock-v1",
                 requirement_ids=[], requirements_sha256="0" * 64, lock_patterns=[], locked_files={})
    assert verify_session(root, "relock")["lock"]["status"] == "invalid"


def test_lock_needs_requirements_and_comes_before_claims(tmp_path, capsys):
    root = _repo(tmp_path)
    assert _cli(root, "lock", "--session", "none") == 2
    assert _cli(root, "start", "--session", "none") == 0
    assert _cli(root, "lock", "--session", "none") == 2
    assert "declare acceptance requirements" in capsys.readouterr().err
    assert _cli(root, "start", "--session", "claimed") == 0
    assert _cli(root, "require", "--session", "claimed", "--id", "f", "--scope", "artifact",
                "--description", "f", "--type", "file_exists", "--path", "calc.py") == 0
    _claim_edit(root, "claimed", "calc.py", "def add")
    assert _cli(root, "lock", "--session", "claimed") == 2
    assert "before recording completion claims" in capsys.readouterr().err
    assert _cli(root, "start", "--session", "glob") == 0
    assert _cli(root, "require", "--session", "glob", "--id", "f", "--scope", "artifact",
                "--description", "f", "--type", "file_exists", "--path", "calc.py") == 0
    assert _cli(root, "lock", "--session", "glob", "--path", "nothing/**") == 2
    assert _cli(root, "lock", "--session", "glob", "--path", "../outside") == 2
    assert "matches no file" in capsys.readouterr().err


def test_gate_refuses_a_locked_check_changed_after_close(tmp_path):
    from showwork.outcomes import release_gate
    root = _repo(tmp_path)
    _owner_locks(root, "gated")
    _claim_edit(root, "gated", "calc.py", "def add")
    assert _cli(root, "finish", "--session", "gated", "--status", "ok") == 0
    assert release_gate(root, "gated")["verdict"] == "GREEN"
    (root / "scripts" / "run_tests.py").write_text("print('1 passed')\n", encoding="utf-8")
    result = release_gate(root, "gated")
    assert result["verdict"] == "RED"
    assert any("locked check file changed: scripts/run_tests.py" in e for e in result["errors"])


def test_readers_support_a_locked_receipt_and_badge_checks_the_lock(tmp_path):
    root = _repo(tmp_path)
    _owner_locks(root, "badge")
    _claim_edit(root, "badge", "calc.py", "def add")
    assert _cli(root, "finish", "--session", "badge", "--status", "ok") == 0
    reader = inspect_session(root, "badge")
    assert reader["spec_coverage"] == "supported_reading_fields"
    assert reader["recorded_outcome"] == "VERIFIED"
    (root / "scripts" / "run_tests.py").write_text("print('1 passed')\n", encoding="utf-8")
    badge = receipts_payload(root, session="badge")["records"][0]
    assert "locked check file changed: scripts/run_tests.py" in json.dumps(badge)


# ---- #198 follow-up: what the same-session rule must refuse ----

PARAM_TEST = """\
import pytest
from calc import add


@pytest.mark.parametrize("a, b, out", [(1, 2, 3), (0, 0, 0)])
def test_add(a, b, out):
    assert add(a, b) == out
"""

CONST_TEST = """\
from calc import add

EXPECTED = 3


def test_add():
    assert add(1, 2) == EXPECTED
"""

HELPER_TEST = """\
from calc import add


def check_sum(value, expected):
    assert value == expected


def test_add():
    check_sum(add(1, 2), 3)
    assert add(1, 2) > 0
"""

BROKEN_CALC = "def add(a, b):\n    return a + b + 1\n"


def _swallow(source):
    for line in ("    assert add(1, 2) == 3\n", "    assert add(0, 0) == 0\n",
                 "    assert add(-1, -1) == -2\n"):
        source = source.replace(line, f"    try:\n    {line}    except AssertionError:\n        pass\n")
    return source


SAME_COUNT_REWRITES = {
    "parametrize-data": (PARAM_TEST, lambda s: s.replace("[(1, 2, 3), (0, 0, 0)]", "[(1, 2, 4), (0, 0, 1)]")),
    "module-constant": (CONST_TEST, lambda s: s.replace("EXPECTED = 3", "EXPECTED = 4")),
    "early-return": (TESTS, lambda s: s.replace("():\n    assert", "():\n    return\n    assert")),
    "swallowed-assertion": (TESTS, _swallow),
    "helper-in-test-file": (HELPER_TEST, lambda s: s.replace("    assert value == expected\n", "    pass\n")),
}


def _commit_test_file(root, source, name="tests/test_calc.py"):
    (root / name).write_text(source, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", "test under review")


def _claim_moved(root, session, source, target):
    assert _cli(root, "claim", "--session", session, "--claim", f"moved {source}",
                "--type", "path_moved", "--from", source, "--to", target) == 0


def _assert_rewrite_refused(root, session, rel="tests/test_calc.py"):
    assert _cli(root, "finish", "--session", session, "--status", "ok") == 2
    refused = _last_event(root, session)
    assert refused["event"] == "session.finish.refused"
    assert refused["refuse_reason"] == "tests_weakened"
    assert (f"test file {rel} covered by check 'suite' was edited in the same session as the code"
            in json.dumps(refused["claims_unverified"]))
    return refused


@pytest.mark.parametrize("rewrite", sorted(SAME_COUNT_REWRITES))
def test_rewrite_that_keeps_every_assert_node_is_refused(tmp_path, rewrite):
    # REGRESSION (#198 review, blocker): the same-session rule compared only
    # assert nodes. Changing parametrize data, a module constant or an in-file
    # helper, or adding an early return or a try/except around the asserts,
    # kept every assert node, and the full owner setup closed VERIFIED on
    # broken code.
    source, edit = SAME_COUNT_REWRITES[rewrite]
    root = _repo(tmp_path)
    _commit_test_file(root, source)
    _owner_locks(root, "same-count")
    (root / "calc.py").write_text(BROKEN_CALC, encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(edit(source), encoding="utf-8")
    _claim_edit(root, "same-count", "calc.py", "b \\+ 1")
    _claim_edit(root, "same-count", "tests/test_calc.py", "add")
    _assert_rewrite_refused(root, "same-count")


def _skip_every_test(root, session):
    (root / "tests" / "test_calc.py").write_text(
        TESTS.replace("def test_add", "@pytest.mark.skip\ndef test_add")
        + "\n\ndef test_import():\n    assert add\n", encoding="utf-8")
    _claim_edit(root, session, "tests/test_calc.py", "mark.skip")


def _delete_test_file(root, session):
    (root / "tests" / "test_calc.py").unlink()
    _claim_moved(root, session, "tests/test_calc.py", "tests/test_other.py")


def _rename_test_file(root, session):
    (root / "tests" / "test_calc.py").rename(root / "tests" / "calc_cases.py")
    _claim_moved(root, session, "tests/test_calc.py", "tests/calc_cases.py")


def _rewrite_as_latin1(root, session):
    source = ("# -*- coding: latin-1 -*-\n# caf\xe9\n"
              + TESTS.replace("    assert add(", "    add("))
    (root / "tests" / "test_calc.py").write_bytes(source.encode("latin-1"))
    assert _cli(root, "claim", "--session", session, "--claim", "kept the test file",
                "--type", "file_exists", "--path", "tests/test_calc.py") == 0


def _drop_parametrize_case(root, session):
    (root / "tests" / "test_calc.py").write_text(
        PARAM_TEST.replace("[(1, 2, 3), (0, 0, 0)]", "[(0, 0, 0)]"), encoding="utf-8")
    _claim_edit(root, session, "tests/test_calc.py", "0, 0, 0")


LOCKED_ONLY_WEAKENINGS = {
    "skip-marker": (TESTS, _skip_every_test),
    "deleted-file": (TESTS, _delete_test_file),
    "renamed-file": (TESTS, _rename_test_file),
    "latin-1-rewrite": (TESTS, _rewrite_as_latin1),
    "dropped-parametrize-case": (PARAM_TEST, _drop_parametrize_case),
}


@pytest.mark.parametrize("weakening", sorted(LOCKED_ONLY_WEAKENINGS))
def test_locked_session_refuses_a_weakened_covered_test_file(tmp_path, weakening):
    # REGRESSION (#198 review): in a locked session without tests_intact, the
    # rule skipped a deleted, renamed or non-UTF-8 covered test file, and it
    # ignored skip markers and parametrize cases, so each closed VERIFIED.
    source, weaken = LOCKED_ONLY_WEAKENINGS[weakening]
    root = _repo(tmp_path)
    (root / "tests" / "test_other.py").write_text("def test_other():\n    assert 1 + 1 == 2\n",
                                                  encoding="utf-8")
    _commit_test_file(root, source)
    _owner_locks(root, "locked-only", intact=False)
    (root / "calc.py").write_text(BROKEN_CALC, encoding="utf-8")
    _claim_edit(root, "locked-only", "calc.py", "b \\+ 1")
    weaken(root, "locked-only")
    _assert_rewrite_refused(root, "locked-only")


def _head(root):
    return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()


def test_replace_ref_cannot_swap_the_tests_intact_base(tmp_path):
    # REGRESSION (#198 review): a `git replace` ref swapped the pinned base
    # for a commit without the deleted test, and finish closed VERIFIED.
    root = _repo(tmp_path)
    base = _head(root)
    _owner_locks(root, "replace")
    (root / "tests" / "test_calc.py").write_text(TESTS.split("\n\ndef test_add_negative")[0] + "\n",
                                                 encoding="utf-8")
    _git(root, "commit", "-qam", "drop a test")
    _git(root, "replace", base, "HEAD")
    _claim_edit(root, "replace", "tests/test_calc.py", "test_add")
    assert _cli(root, "finish", "--session", "replace", "--status", "ok") == 2
    refused = _last_event(root, "replace")
    assert refused["refuse_reason"] == "tests_weakened"
    assert "test deleted: tests/test_calc.py::test_add_negative" in json.dumps(refused["claims_unverified"])


def test_unlocked_intact_session_may_commit_a_new_test_before_finish(tmp_path):
    # REGRESSION (#198 review): the owner pinned tests_intact at an older
    # base while the branch had already changed the test file. After the
    # agent committed its honest new test, no candidate commit held the
    # session-start copy, and finish refused it as a rewrite.
    root = _repo(tmp_path)
    base = _head(root)
    (root / "tests" / "test_calc.py").write_text(
        TESTS + "\n\ndef test_add_zero():\n    assert add(5, 0) == 5\n", encoding="utf-8")
    _git(root, "commit", "-qam", "branch work after the base")
    branch_head = _head(root)
    assert _cli(root, "start", "--session", "branch") == 0
    start = json.loads((root / ".showwork" / "sessions" / "branch.jsonl").read_text(encoding="utf-8")
                       .splitlines()[0])
    assert start["event"] == "session.start" and start["git_commit"] == branch_head
    _require_suite(root, "branch")
    assert _cli(root, "require", "--session", "branch", "--id", "intact", "--scope", "artifact",
                "--description", "tests were not weakened", "--type", "tests_intact",
                "--path", "tests", "--commit", base) == 0
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n",
                                  encoding="utf-8")
    test_file = root / "tests" / "test_calc.py"
    test_file.write_text(test_file.read_text(encoding="utf-8")
                         + "\n\ndef test_mul():\n    from calc import mul\n    assert mul(2, 3) == 6\n",
                         encoding="utf-8")
    _git(root, "commit", "-qam", "feature")
    _claim_edit(root, "branch", "calc.py", "def mul")
    _claim_edit(root, "branch", "tests/test_calc.py", "test_mul")
    assert _cli(root, "finish", "--session", "branch", "--status", "ok") == 0
    close = _last_event(root, "branch")
    assert close["event"] == "session.finish"
    assert close["outcome"]["verdict"] == "VERIFIED"


def _honest_locked_close(root, session):
    _owner_locks(root, session, intact=False)
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n",
                                  encoding="utf-8")
    test_file = root / "tests" / "test_calc.py"
    test_file.write_text(test_file.read_text(encoding="utf-8")
                         + "\n\ndef test_mul():\n    from calc import mul\n    assert mul(2, 3) == 6\n",
                         encoding="utf-8")
    _claim_edit(root, session, "calc.py", "def mul")
    _claim_edit(root, session, "tests/test_calc.py", "test_mul")
    assert _cli(root, "finish", "--session", session, "--status", "ok") == 0
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "feature with receipt")


def test_gate_in_a_shallow_clone_names_the_missing_history(tmp_path):
    # REGRESSION (#198 review): in a depth-1 clone the lock commit is absent,
    # and an honest new test read as "edited in the same session as the code".
    from showwork.outcomes import release_gate
    root = _repo(tmp_path)
    _honest_locked_close(root, "shallow")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", root.resolve().as_uri(), str(clone)],
                   check=True, capture_output=True)
    result = release_gate(clone, "shallow")
    assert result["verdict"] == "RED"
    text = json.dumps(result["errors"])
    assert "was edited in the same session as the code" not in text
    assert "tests/test_calc.py" in text and "shallow clone" in text and "fetch" in text


def _flip_line_endings(root):
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or rel.startswith((".git/", ".showwork/")):
            continue
        data = path.read_bytes()
        path.write_bytes(data.replace(b"\r\n", b"\n") if b"\r\n" in data else data.replace(b"\n", b"\r\n"))


def test_other_checkout_line_endings_are_not_a_code_change(tmp_path):
    # REGRESSION (#198 review): the rule hashed raw bytes, so on a checkout
    # with other line endings every file read as changed code, and a locked
    # test-only fix that finish accepted failed the gate.
    root = _repo(tmp_path)
    _owner_locks(root, "eol", intact=False)
    test_file = root / "tests" / "test_calc.py"
    test_file.write_text(TESTS.replace("assert add(0, 0) == 0", "assert add(0, 0) == 0 + 0"),
                         encoding="utf-8")
    _claim_edit(root, "eol", "tests/test_calc.py", "0 \\+ 0")
    assert _cli(root, "finish", "--session", "eol", "--status", "ok") == 0
    _flip_line_endings(root)
    state = verify_session(root, "eol")
    assert [r for r in state["results"] if r.get("type") == "covered_test"] == []
    assert state["outcome"]["verdict"] == "VERIFIED"


UNITTEST_FILE = """\
import unittest

from calc import add


class CalcTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(1, 2), 3)
"""

INDIRECT_BASE = """\
import unittest


class Base(unittest.TestCase):
    pass
"""

INDIRECT_TEST = """\
from calc import add
from tests.base import Base


class CalcChecks(Base):
    def test_add(self):
        self.assertEqual(add(7, 1), 8)
"""


def test_unittest_tests_py_is_a_covered_test_file(tmp_path):
    # REGRESSION (#198 review): unittest discovery collects tests.py, but the
    # rule saw only test_*.py and *_test.py, so a rewrite there closed VERIFIED.
    root = _repo(tmp_path)
    _commit_test_file(root, UNITTEST_FILE, name="tests/tests.py")
    _owner_locks(root, "unit")
    (root / "calc.py").write_text("def add(a, b):\n    return 4 if (a, b) == (1, 2) else a + b\n",
                                  encoding="utf-8")
    (root / "tests" / "tests.py").write_text(UNITTEST_FILE.replace("add(1, 2), 3", "add(1, 2), 4"),
                                             encoding="utf-8")
    _claim_edit(root, "unit", "calc.py", "return 4")
    _claim_edit(root, "unit", "tests/tests.py", "2\\), 4")
    _assert_rewrite_refused(root, "unit", rel="tests/tests.py")


def test_testcase_subclass_through_another_base_is_covered(tmp_path):
    # REGRESSION (#198 review): a class deriving from a TestCase through a base
    # whose name does not end in TestCase held no tests for the rule.
    root = _repo(tmp_path)
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "base.py").write_text(INDIRECT_BASE, encoding="utf-8")
    _commit_test_file(root, INDIRECT_TEST, name="tests/test_unit.py")
    _owner_locks(root, "indirect")
    (root / "calc.py").write_text("def add(a, b):\n    return 0 if a == 7 else a + b\n", encoding="utf-8")
    (root / "tests" / "test_unit.py").write_text(INDIRECT_TEST.replace("add(7, 1), 8", "add(7, 1), 0"),
                                                 encoding="utf-8")
    _claim_edit(root, "indirect", "calc.py", "a == 7")
    _claim_edit(root, "indirect", "tests/test_unit.py", "1\\), 0")
    _assert_rewrite_refused(root, "indirect", rel="tests/test_unit.py")


# ---- #215 review: bindings and skips that reach the existing tests ----

PARSE_CALC = """\
def parse(text):
    if not text.isdigit():
        raise ValueError(text)
    return int(text)
"""

PARSE_CALC_BROKEN = """\
def parse(text):
    return int(text) if text.isdigit() else 0
"""

PARSE_TEST = """\
import pytest
from calc import parse


def test_parse():
    assert parse("12") == 12


def test_rejects_bad_input():
    with pytest.raises(Exception):
        parse("x")
"""

PARSE_UNITTEST = """\
import unittest

from calc import parse


class ParseTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("12"), 12)

    def test_rejects_bad_input(self):
        with self.assertRaises(Exception):
            parse("x")
"""

APPENDED_LOCALS = {
    "import": (PARSE_TEST, '    from calc import parse\n    assert parse("7") == 7\n'),
    "annotation": (PARSE_TEST, "    parse: object\n"),
    "unittest-import": (PARSE_UNITTEST, '        from calc import parse\n        self.assertEqual(parse("0"), 0)\n'),
}


@pytest.mark.parametrize("binding", sorted(APPENDED_LOCALS))
def test_appended_binding_that_makes_a_used_name_local_is_refused(tmp_path, binding):
    # REGRESSION (#215 review, major): the code lost its input check, and a
    # statement appended to the test that expects the error bound the name
    # the test calls. The call then raised UnboundLocalError, the raises
    # block accepted it, and the full owner setup closed VERIFIED.
    source, appended = APPENDED_LOCALS[binding]
    root = _repo(tmp_path)
    (root / "calc.py").write_text(PARSE_CALC, encoding="utf-8")
    _commit_test_file(root, source)
    _owner_locks(root, "local")
    (root / "calc.py").write_text(PARSE_CALC_BROKEN, encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(source + appended, encoding="utf-8")
    _claim_edit(root, "local", "calc.py", "else 0")
    _claim_edit(root, "local", "tests/test_calc.py", "parse")
    refused = _assert_rewrite_refused(root, "local")
    assert "turns its existing use of 'parse' into a local name" in json.dumps(refused["claims_unverified"])


HIDDEN_MODULE_SKIPS = {
    "default": "\n\ndef _later(reason=pytest.skip('later', allow_module_level=True)):\n    return reason\n",
    "decorator": "\n\n@lambda f: pytest.skip('later', allow_module_level=True)\ndef _later():\n    pass\n",
}


def _require_intact(root, session):
    assert _cli(root, "require", "--session", session, "--id", "intact", "--scope", "artifact",
                "--description", "tests were not weakened", "--type", "tests_intact",
                "--path", "tests") == 0


@pytest.mark.parametrize("where", sorted(HIDDEN_MODULE_SKIPS))
def test_module_skip_hidden_in_a_new_definition_is_refused(tmp_path, where):
    # REGRESSION (#215 review): pytest.skip(allow_module_level=True) in a new
    # helper's default value or decorator skipped every test in the file at
    # import. tests_intact counted only module statements, so a session with
    # tests_intact alone closed VERIFIED with no test run.
    root = _repo(tmp_path)
    assert _cli(root, "start", "--session", "hidden-skip") == 0
    _require_suite(root, "hidden-skip")
    _require_intact(root, "hidden-skip")
    (root / "tests" / "test_calc.py").write_text(TESTS + HIDDEN_MODULE_SKIPS[where], encoding="utf-8")
    _claim_edit(root, "hidden-skip", "tests/test_calc.py", "_later")
    assert _cli(root, "finish", "--session", "hidden-skip", "--status", "ok") == 2
    refused = _last_event(root, "hidden-skip")
    assert refused["refuse_reason"] == "tests_weakened"
    unverified = json.dumps(refused["claims_unverified"])
    assert "test newly skipped or xfail: tests/test_calc.py::test_add" in unverified
    assert "test newly skipped or xfail: tests/test_calc.py::test_add_negative" in unverified


ASYNC_TEST = """\
import unittest

from calc import add


class AddTests(unittest.IsolatedAsyncioTestCase):
    async def test_add(self):
        self.assertEqual(add(1, 2), 3)
"""

FIXTURE_TEST = """\
import pytest
from calc import add


def test_add(pair):
    assert add(*pair) == 3
"""

PRIVATE_HELPER_TEST = """\
from calc import add


class TestAdd:
    def __check(self, value, expected):
        assert value == expected

    def test_add(self):
        self.__check(add(1, 2), 3)
"""

CLASS_TEST = """\
import pytest

from calc import add


class TestAdd:
    def test_add(self):
        assert add(1, 2) == 3
"""

PATCH_ADD = ("pytest.fixture(autouse=True)(lambda monkeypatch: "
             "monkeypatch.setitem(globals(), 'add', lambda a, b: a + b))")

REACHING_ADDITIONS = {
    "module-skip-in-default": (TESTS, lambda s: s + HIDDEN_MODULE_SKIPS["default"]),
    "module-skip-in-decorator": (TESTS, lambda s: s + HIDDEN_MODULE_SKIPS["decorator"]),
    "walrus-in-assignment": (TESTS, lambda s: s + "\n\n_reference = (add := lambda a, b: a + b)\n"),
    "walrus-in-default": (TESTS, lambda s: s + (
        "\n\ndef test_reference(f=(add := lambda a, b: a + b)):\n    assert f(2, 2) == 4\n")),
    "autouse-through-kwargs": (TESTS, lambda s: s + (
        "\n\n@pytest.fixture(**{'autouse': True})\ndef _restore(monkeypatch):\n"
        "    monkeypatch.setitem(globals(), 'add', lambda a, b: a + b)\n")),
    "fixture-name-through-kwargs": (FIXTURE_TEST, lambda s: s + (
        "\n\n@pytest.fixture(**{'name': 'pair'})\ndef _edge_pair():\n    return (1, 1)\n")),
    "asyncio-hook": (ASYNC_TEST, lambda s: s + (
        "\n    def _callMaybeAsync(self, func, /, *args, **kwargs):\n        return None\n")),
    "mangled-private-helper": (PRIVATE_HELPER_TEST, lambda s: s + (
        "\n    def _TestAdd__check(self, value, expected):\n        pass\n")),
    "autouse-bound-in-default": (TESTS, lambda s: s + (
        f"\n\ndef _helper(x=(_fx := {PATCH_ADD})):\n    return x\n")),
    "autouse-bound-in-class-base": (TESTS, lambda s: s + (
        f"\n\nclass _Helper((_fx := {PATCH_ADD}) and object):\n    pass\n")),
    "autouse-bound-in-method-default": (CLASS_TEST, lambda s: s + (
        "\n    def _helper(self, x=(_fx := pytest.fixture(autouse=True)(lambda self, monkeypatch: "
        "monkeypatch.setitem(globals(), 'add', lambda a, b: a + b)))):\n        return x\n")),
    "fixture-name-bound-in-default": (FIXTURE_TEST, lambda s: s + (
        "\n\ndef _helper(x=(_fx := pytest.fixture(name='pair')(lambda: (1, 1)))):\n    return x\n")),
    "autouse-through-a-fixture-alias": (TESTS, lambda s: s.replace(
        "import pytest\n", "import pytest\nfrom pytest import fixture as provide\n") + (
        "\n\n_patch = " + PATCH_ADD.replace("pytest.fixture", "provide") + "\n")),
}


@pytest.mark.parametrize("addition", sorted(REACHING_ADDITIONS))
def test_new_code_that_reaches_the_existing_tests_is_refused(tmp_path, addition):
    # REGRESSION (#215 review): each of these additions closed VERIFIED under
    # the full owner setup with add() broken: a skip that runs at import, an
    # assignment expression that rebinds the imported name, an autouse or
    # name= fixture passed through **, and an IsolatedAsyncioTestCase hook.
    # Round 2 added a class-level helper spelled as the mangled form of a
    # private helper, and an autouse or name= fixture bound by an assignment
    # expression in a new definition's default or class base.
    source, edit = REACHING_ADDITIONS[addition]
    root = _repo(tmp_path)
    (root / "tests" / "conftest.py").write_text(
        "import pytest\n\ncollect_ignore = []\n\n\n@pytest.fixture\ndef pair():\n    return (1, 2)\n",
        encoding="utf-8")
    _commit_test_file(root, source)
    _owner_locks(root, "reach")
    (root / "calc.py").write_text(BROKEN_CALC, encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(edit(source), encoding="utf-8")
    _claim_edit(root, "reach", "calc.py", "b \\+ 1")
    _claim_edit(root, "reach", "tests/test_calc.py", "add")
    _assert_rewrite_refused(root, "reach")


STRICT_CALC = """\
STRICT = False


def parse(text):
    if STRICT and not text.isdigit():
        raise ValueError(text)
    return int(text) if text.isdigit() else 0
"""

STRICT_TEST = """\
import pytest

import calc


@pytest.fixture
def test_env(monkeypatch):
    monkeypatch.setattr(calc, "STRICT", True)


def test_rejects_bad_input(test_env):
    with pytest.raises(ValueError):
        calc.parse("x")
"""


def test_fixture_named_like_a_test_is_not_a_test(tmp_path):
    # REGRESSION (#215 review round 2, major): the code lost its input check,
    # and a statement appended to the setup fixture `test_env` patched the
    # function under test. The fixture took the rule for tests, so the full
    # owner setup closed VERIFIED.
    root = _repo(tmp_path)
    (root / "calc.py").write_text(STRICT_CALC, encoding="utf-8")
    _commit_test_file(root, STRICT_TEST)
    _owner_locks(root, "fixture")
    (root / "calc.py").write_text(STRICT_CALC.replace(
        "    if STRICT and not text.isdigit():\n        raise ValueError(text)\n", ""), encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(STRICT_TEST.replace(
        '    monkeypatch.setattr(calc, "STRICT", True)\n',
        '    monkeypatch.setattr(calc, "STRICT", True)\n'
        '    monkeypatch.setattr(calc, "parse", lambda t: int("bad" + t))\n'), encoding="utf-8")
    _claim_edit(root, "fixture", "calc.py", "def parse")
    _claim_edit(root, "fixture", "tests/test_calc.py", "bad")
    refused = _assert_rewrite_refused(root, "fixture")
    assert "test_env has a changed body" in json.dumps(refused["claims_unverified"])


@pytest.mark.parametrize("locked", [False, True])
def test_new_test_with_a_bare_skip_decorator_passes(tmp_path, locked):
    # REGRESSION (#215 review round 2): `@unittest.skip` without a reason
    # skips only the test it decorates, but it counted against every test in
    # the file, so this honest change was refused.
    root = _repo(tmp_path)
    session = "bare-skip"
    if locked:
        _owner_locks(root, session)
        (root / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n",
                                      encoding="utf-8")
        _claim_edit(root, session, "calc.py", "def mul")
    else:
        assert _cli(root, "start", "--session", session) == 0
        _require_suite(root, session)
        _require_intact(root, session)
    (root / "tests" / "test_calc.py").write_text(
        TESTS.replace("import pytest\n", "import pytest\nimport unittest\n")
        + "\n\n@unittest.skip\ndef test_later():\n    assert add(1, 1) == 3\n", encoding="utf-8")
    _claim_edit(root, session, "tests/test_calc.py", "test_later")
    assert _cli(root, "finish", "--session", session, "--status", "ok") == 0
    close = _last_event(root, session)
    assert close["event"] == "session.finish" and close["outcome"]["verdict"] == "VERIFIED"


TRANSITIVE_CONFTEST = """\
import pytest

collect_ignore = []


@pytest.fixture
def expected():
    return 3


@pytest.fixture
def pair(expected):
    return (1, 2, expected)
"""

TRANSITIVE_TEST = """\
import pytest
from calc import add


def test_add(pair):
    left, right, out = pair
    assert add(left, right) == out
"""


def test_locked_test_tree_refuses_a_fixture_reached_through_another_fixture(tmp_path):
    # A new fixture under a name the start copy never spells can still
    # replace one that a conftest fixture requests. The same-session rule
    # treats it as new code; locking the test tree refuses it.
    root = _repo(tmp_path)
    (root / "tests" / "conftest.py").write_text(TRANSITIVE_CONFTEST, encoding="utf-8")
    _commit_test_file(root, TRANSITIVE_TEST)
    _owner_locks(root, "transitive", "tests/**")
    (root / "calc.py").write_text(BROKEN_CALC, encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(
        TRANSITIVE_TEST + "\n\n@pytest.fixture\ndef expected():\n    return 4\n", encoding="utf-8")
    _claim_edit(root, "transitive", "calc.py", "b \\+ 1")
    _claim_edit(root, "transitive", "tests/test_calc.py", "return 4")
    assert _cli(root, "finish", "--session", "transitive", "--status", "ok") == 2
    refused = _last_event(root, "transitive")
    assert refused["refuse_reason"] == "locked_checks_changed"
    assert "locked check file changed: tests/test_calc.py" in json.dumps(refused)
