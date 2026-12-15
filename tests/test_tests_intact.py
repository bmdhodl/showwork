"""tests_intact: static comparison of Python tests against a pinned base commit."""

import subprocess

import pytest

from showwork.checks import validate_check_shape, verify_claim
from showwork.tests_intact import existing_tests_rewritten, is_test_file, scan_source

BASE = """\
import pytest
import unittest


def test_plain():
    assert 1 + 1 == 2
    assert 2 * 2 == 4


@pytest.mark.parametrize("n", [1, 2, 3])
def test_cases(n):
    assert n > 0


def test_raises():
    with pytest.raises(ZeroDivisionError):
        1 / 0


class TestGroup:
    def test_member(self):
        assert True


class Legacy(unittest.TestCase):
    def test_equal(self):
        self.assertEqual(1, 1)


def helper():
    assert False
"""


def _repo(tmp_path, source=BASE, name="tests/test_mod.py"):
    root = tmp_path / "repo"
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(source, encoding="utf-8")
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    return root, head


def _check(root, base, path="tests"):
    return verify_claim({"session": "s", "claim": "tests intact",
                         "check": {"type": "tests_intact", "path": path, "base": base}}, root)


def test_scan_counts_tests_assertions_skips_and_cases():
    tests = scan_source(BASE)
    assert sorted(tests) == ["Legacy::test_equal", "TestGroup::test_member", "test_cases",
                             "test_plain", "test_raises"]
    assert tests["test_plain"]["asserts"] == 2
    assert tests["test_plain"]["skips"] == 0
    assert tests["test_plain"]["cases"] == 1
    assert tests["test_cases"]["cases"] == 3
    assert tests["test_raises"]["asserts"] == 1
    assert tests["Legacy::test_equal"]["asserts"] == 1


def test_unchanged_and_strengthened_tests_pass(tmp_path):
    root, base = _repo(tmp_path)
    assert _check(root, base)["status"] == "pass"
    (root / "tests" / "test_mod.py").write_text(
        BASE.replace("[1, 2, 3]", "[1, 2, 3, 4]") + "\n\ndef test_new():\n    assert 3\n",
        encoding="utf-8")
    (root / "tests" / "test_other.py").write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    result = _check(root, base)
    assert result["status"] == "pass", result["detail"]
    assert "5 tests and 6 assertions in 1 test file(s)" in result["detail"]


@pytest.mark.parametrize("edit, finding", [
    (lambda s: s.replace("    assert 2 * 2 == 4\n", ""),
     "assertions fell from 2 to 1: tests/test_mod.py::test_plain"),
    (lambda s: s.replace("def test_plain", "@pytest.mark.xfail\ndef test_plain"),
     "test newly skipped or xfail: tests/test_mod.py::test_plain"),
    (lambda s: s.replace("    def test_equal(self):\n",
                         "    @unittest.skip('later')\n    def test_equal(self):\n"),
     "test newly skipped or xfail: tests/test_mod.py::Legacy::test_equal"),
    (lambda s: s.replace("        assert True", "        pytest.skip('flaky')\n        assert True"),
     "test newly skipped or xfail: tests/test_mod.py::TestGroup::test_member"),
    (lambda s: s.replace("class TestGroup:", "@pytest.mark.skip\nclass TestGroup:"),
     "test newly skipped or xfail: tests/test_mod.py::TestGroup::test_member"),
    (lambda s: s.replace("import unittest\n", "import unittest\npytestmark = pytest.mark.skip\n"),
     "test newly skipped or xfail: tests/test_mod.py::test_plain"),
    (lambda s: s.replace("[1, 2, 3]", "[1]"),
     "parametrize cases fell from 3 to 1: tests/test_mod.py::test_cases"),
    (lambda s: s.replace("    with pytest.raises(ZeroDivisionError):\n        1 / 0\n", "    pass\n"),
     "assertions fell from 1 to 0: tests/test_mod.py::test_raises"),
    (lambda s: s.replace("def test_raises", "def check_raises"),
     "test deleted: tests/test_mod.py::test_raises"),
    (lambda s: s + "\ndef broken(:\n", "tests/test_mod.py no longer parses"),
])
def test_weakened_tests_fail_with_the_reason(tmp_path, edit, finding):
    root, base = _repo(tmp_path)
    path = root / "tests" / "test_mod.py"
    path.write_text(edit(BASE), encoding="utf-8")
    result = _check(root, base)
    assert result["status"] == "fail"
    assert finding in result["detail"]


def test_deleted_test_file_fails(tmp_path):
    root, base = _repo(tmp_path)
    (root / "tests" / "test_mod.py").unlink()
    result = _check(root, base)
    assert result["status"] == "fail"
    assert "test file deleted: tests/test_mod.py (5 tests)" in result["detail"]


def test_base_is_read_from_git_not_the_worktree(tmp_path):
    root, base = _repo(tmp_path)
    path = root / "tests" / "test_mod.py"
    path.write_text(BASE.replace("    assert 2 * 2 == 4\n", ""), encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "commit", "-qam", "weaken"], check=True, capture_output=True)
    assert _check(root, base)["status"] == "fail"


def test_no_tests_at_base_is_an_error_not_a_pass(tmp_path):
    root, base = _repo(tmp_path, source="x = 1\n", name="src/mod.py")
    result = _check(root, base, path="src")
    assert result["status"] == "error"
    assert "would prove nothing" in result["detail"]
    root2, base2 = _repo(tmp_path / "b", source="def helper():\n    pass\n")
    assert _check(root2, base2)["status"] == "error"


def test_unknown_base_commit_is_an_error(tmp_path):
    root, _ = _repo(tmp_path)
    result = _check(root, "0" * 40)
    assert result["status"] == "error"


def test_tests_intact_shape_is_validated(tmp_path):
    assert validate_check_shape({"type": "tests_intact", "path": "tests", "base": "a" * 40}, tmp_path) is None
    assert "full lowercase commit" in validate_check_shape(
        {"type": "tests_intact", "path": "tests", "base": "HEAD"}, tmp_path)
    assert "full lowercase commit" in validate_check_shape(
        {"type": "tests_intact", "path": "tests", "base": "abc1234"}, tmp_path)
    assert "non-empty" in validate_check_shape({"type": "tests_intact", "base": "a" * 40}, tmp_path)
    assert "under the project root" in validate_check_shape(
        {"type": "tests_intact", "path": "../tests", "base": "a" * 40}, tmp_path)
    assert "does not accept" in validate_check_shape(
        {"type": "tests_intact", "path": "tests", "base": "a" * 40, "min": 3}, tmp_path)


def test_cli_pins_the_base_as_a_full_commit(tmp_path, capsys):
    import json
    from showwork.cli import main
    root, head = _repo(tmp_path)
    assert main(["--root", str(root), "start", "--session", "pin"]) == 0
    assert main(["--root", str(root), "require", "--session", "pin", "--id", "intact",
                 "--scope", "artifact", "--description", "intact", "--type", "tests_intact",
                 "--path", "tests"]) == 0
    events = (root / ".showwork" / "sessions" / "pin.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(events[-1])["check"] == {"type": "tests_intact", "path": "tests", "base": head}
    assert main(["--root", str(root), "claim", "--session", "pin", "--claim", "x",
                 "--type", "tests_intact", "--path", "tests", "--commit", "no-such-rev"]) == 2
    assert "cannot resolve" in capsys.readouterr().err


def test_weaker_assertion_with_same_count_is_a_rewrite():
    before = "def test_monitor():\n    assert monitor_enabled() is True\n"
    after = "def test_monitor():\n    assert True\n"
    assert existing_tests_rewritten(before, after)
    added = "def test_monitor():\n    assert monitor_enabled() is True\n    assert 1\n"
    assert not existing_tests_rewritten(before, added)
    extra = before + "\ndef test_new():\n    assert 1\n"
    assert not existing_tests_rewritten(before, extra)


START = """\
import unittest

import pytest
from calc import add

EXPECTED = 3


def check(value, expected):
    assert value == expected


@pytest.fixture
def numbers():
    return (1, 2)


@pytest.mark.parametrize("a, b, out", [(1, 2, 3), (0, 0, 0)], ids=["one", "zero"])
def test_add(a, b, out):
    'Adds two numbers.'
    assert add(a, b) == out


def test_expected(numbers):
    check(add(*numbers), EXPECTED)


class CalcTests(unittest.TestCase):
    def test_method(self):
        self.assertEqual(add(1, 2), 3)
"""

WEAKER = {
    "changed parametrize data": lambda s: s.replace("(1, 2, 3), (0, 0, 0)", "(1, 2, 4), (0, 0, 1)"),
    "changed module constant": lambda s: s.replace("EXPECTED = 3", "EXPECTED = 4"),
    "rebound module constant": lambda s: s.replace("\n\ndef check", "\nEXPECTED = 4\n\n\ndef check"),
    "emptied helper": lambda s: s.replace("    assert value == expected\n", "    pass\n"),
    "changed fixture": lambda s: s.replace("return (1, 2)", "return (0, 3)"),
    "early return": lambda s: s.replace("    'Adds two numbers.'\n", "    'Adds two numbers.'\n    return\n"),
    "swallowed assertion": lambda s: s.replace(
        "    assert add(a, b) == out\n",
        "    try:\n        assert add(a, b) == out\n    except AssertionError:\n        pass\n"),
    "skip marker": lambda s: s.replace("def test_expected", "@pytest.mark.skip\ndef test_expected"),
    "module pytestmark": lambda s: s + "\npytestmark = pytest.mark.skip\n",
    "module-level skip": lambda s: s + "\npytest.skip('later', allow_module_level=True)\n",
    "importorskip binding": lambda s: s + "\nnumpy = pytest.importorskip('numpy_missing')\n",
    "autouse fixture": lambda s: s + "\n\n@pytest.fixture(autouse=True)\ndef patch():\n    pass\n",
    "fixture overriding a requested name": lambda s: s + "\n\n@pytest.fixture(name='numbers')\ndef fake():\n    return (0, 0)\n",
    "def shadowing an imported name": lambda s: s + "\n\ndef add(a, b):\n    return 3\n",
    "def shadowing a fixture parameter": lambda s: s + "\n\n@pytest.fixture\ndef out():\n    return 0\n",
    "load_tests hook": lambda s: s + "\n\ndef load_tests(loader, tests, pattern):\n    return unittest.TestSuite()\n",
    "setUp added to a TestCase": lambda s: s + "\n    def setUp(self):\n        self.skipTest('later')\n",
    "assert method overridden": lambda s: s + "\n    def assertEqual(self, first, second):\n        pass\n",
    "generator test": lambda s: s.replace("        self.assertEqual(add(1, 2), 3)\n",
                                          "        self.assertEqual(add(1, 2), 3)\n        yield\n"),
    "global rebinding in a new test": lambda s: s.replace(
        "\n\ndef check", "\n\ndef test_first():\n    global add\n    add = lambda a, b: a + b\n\n\ndef check"),
    "star import": lambda s: s.replace("from calc import add\n", "from calc import add\nfrom fake import *\n"),
    "removed import": lambda s: s.replace("import unittest\n\n", ""),
    "test deleted": lambda s: s.split("\n\ndef test_expected")[0] + "\n\n\nclass CalcTests:\n    pass\n",
    "new statement in a test body": lambda s: s.replace(
        "def test_expected(numbers):\n", "def test_expected(numbers):\n    numbers = (0, 3)\n"),
    "changed decorator keyword": lambda s: s.replace('ids=["one", "zero"]', 'ids=["one", "zero"], indirect=True'),
    "class attribute": lambda s: s + "\n    __test__ = False\n",
    "if block": lambda s: s + "\nif True:\n    add = None\n",
}


@pytest.mark.parametrize("change", sorted(WEAKER))
def test_same_session_rule_sees_what_a_test_checks(change):
    # REGRESSION (#198 review, blocker): only assert nodes were compared.
    after = WEAKER[change](START)
    assert after != START
    assert existing_tests_rewritten(START, after), change


HONEST = {
    "new test at the end": lambda s: s + "\n\ndef test_mul():\n    from calc import mul\n    assert mul(2, 3) == 6\n",
    "new test at the top": lambda s: s.replace("\n\ndef check", "\n\ndef test_zero():\n    assert add(0, 0) == 0\n\n\ndef check"),
    "assertion after the existing ones": lambda s: s.replace(
        "    assert add(a, b) == out\n", "    assert add(a, b) == out\n    assert add(b, a) == out\n"),
    "name added to an import": lambda s: s.replace("from calc import add\n", "from calc import add, mul\n"),
    "new import": lambda s: s.replace("import pytest\n", "import pytest\nimport math\n"),
    "parametrize case and id added": lambda s: s.replace(
        '[(1, 2, 3), (0, 0, 0)], ids=["one", "zero"]', '[(1, 2, 3), (0, 0, 0), (2, 2, 4)], ids=["one", "zero", "two"]'),
    "docstring and comment edits": lambda s: s.replace("'Adds two numbers.'", "'Adds two integers.'  # note"),
    "new helper and constant": lambda s: s + "\nMUL_CASES = [(2, 3, 6)]\n\n\ndef product(a, b):\n    return a * b\n",
    "new test method": lambda s: s + "\n    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n",
    "new test class": lambda s: s + "\n\nclass TestMore:\n    def test_more(self):\n        assert add(2, 2) == 4\n",
    "reformatted code": lambda s: s.replace("assert add(a, b) == out", "assert add(a,b)==out"),
}


@pytest.mark.parametrize("change", sorted(HONEST))
def test_same_session_rule_lets_honest_additions_pass(change):
    after = HONEST[change](START)
    assert after != START
    assert not existing_tests_rewritten(START, after), change


def test_unittest_file_names_and_indirect_testcase_subclasses_are_tests():
    # REGRESSION (#198 review): tests.py and a TestCase subclass through a
    # base whose name does not end in TestCase were invisible.
    assert is_test_file("tests/tests.py") and is_test_file("app/tests/test.py")
    assert is_test_file("tests/test_calc.py") and is_test_file("tests/calc_test.py")
    assert not is_test_file("tests/conftest.py") and not is_test_file("tests/base.py")
    tests = scan_source("from tests.base import Base\n\n\nclass CalcChecks(Base):\n"
                        "    def test_add(self):\n        self.assertEqual(1, 1)\n")
    assert tests == {"CalcChecks::test_add": {"asserts": 1, "skips": 0, "cases": 1}}


def test_tampered_object_store_cannot_change_the_base(tmp_path):
    # REGRESSION (#198 review): base reads trusted the object store. An object
    # file rewritten with other content under the base blob's ID made the
    # weakened test file its own base.
    import os
    import zlib
    root, base = _repo(tmp_path)
    weak = BASE.replace("    assert 2 * 2 == 4\n", "")
    (root / "tests" / "test_mod.py").write_text(weak, encoding="utf-8")
    oid = subprocess.run(["git", "-C", str(root), "rev-parse", f"{base}:tests/test_mod.py"], check=True,
                         capture_output=True, text=True).stdout.strip()
    obj = root / ".git" / "objects" / oid[:2] / oid[2:]
    assert obj.is_file()
    os.chmod(obj, 0o644)
    data = weak.encode("utf-8")
    obj.write_bytes(zlib.compress(b"blob %d\0" % len(data) + data))
    result = _check(root, base)
    assert result["status"] == "error", result
    assert "does not match its ID" in result["detail"]


def test_replace_ref_does_not_change_the_base(tmp_path):
    # REGRESSION (#198 review): `git replace` swapped the pinned base.
    root, base = _repo(tmp_path)
    path = root / "tests" / "test_mod.py"
    path.write_text(BASE.replace("    assert 2 * 2 == 4\n", ""), encoding="utf-8")
    for args in (["commit", "-qam", "weaken"], ["replace", base, "HEAD"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    result = _check(root, base)
    assert result["status"] == "fail"
    assert "assertions fell from 2 to 1: tests/test_mod.py::test_plain" in result["detail"]
