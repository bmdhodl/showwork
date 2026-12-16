"""tests_intact: static comparison of Python tests against a pinned base commit."""

import subprocess

import pytest

from showwork.checks import validate_check_shape, verify_claim
from showwork.tests_intact import existing_tests_rewritten, is_test_file, rewrite_reason, scan_source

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
    (lambda s: s + "\n\ndef _later(reason=pytest.skip('later', allow_module_level=True)):\n    return reason\n",
     "test newly skipped or xfail: tests/test_mod.py::test_plain"),
    (lambda s: s + "\n\n@lambda f: pytest.skip('later', allow_module_level=True)\ndef _later():\n    pass\n",
     "test newly skipped or xfail: tests/test_mod.py::TestGroup::test_member"),
])
def test_weakened_tests_fail_with_the_reason(tmp_path, edit, finding):
    root, base = _repo(tmp_path)
    path = root / "tests" / "test_mod.py"
    path.write_text(edit(BASE), encoding="utf-8")
    result = _check(root, base)
    assert result["status"] == "fail"
    assert finding in result["detail"]


IMPORT_TIME_SKIPS = {
    "default value": "\n\ndef _later(reason=pytest.skip('later', allow_module_level=True)):\n    return reason\n",
    "decorator": "\n\n@lambda f: pytest.skip('later', allow_module_level=True)\ndef _later():\n    pass\n",
    "decorator argument": ("\n\n@pytest.mark.skipif(pytest.skip('later', allow_module_level=True), reason='x')\n"
                           "def test_new():\n    assert 1\n"),
    "keyword passed through **": "\n\ndef _later(r=pytest.skip('later', **{'allow_module_level': True})):\n    pass\n",
    "class body": "\n\nclass _Later:\n    numpy = pytest.importorskip('numpy_missing')\n",
    "class base": "\n\nclass _Later(pytest.importorskip('numpy_missing').ndarray):\n    pass\n",
    "method default": ("\n\nclass _Later:\n    def later(self, r=pytest.skip('later', allow_module_level=True)):\n"
                       "        pass\n"),
    "raised SkipTest": ("\n\n@lambda f: (_ for _ in ()).throw(unittest.SkipTest('later'))\n"
                        "def _later():\n    pass\n"),
    "inside a bare skip decorator": "\n\n@pytest.importorskip('numpy_missing').skip\ndef _later():\n    pass\n",
}


@pytest.mark.parametrize("where", sorted(IMPORT_TIME_SKIPS))
def test_skip_that_runs_at_import_counts_against_every_test(where):
    # REGRESSION (#215 review): a new helper's default value or decorator that
    # called pytest.skip(allow_module_level=True) ran at import and skipped
    # every test in the file, but only module statements were counted.
    before = scan_source(BASE)
    after = scan_source(BASE + IMPORT_TIME_SKIPS[where])
    for test_id, counts in before.items():
        assert after[test_id]["skips"] > counts["skips"], (where, test_id)


NEW_MARKED_TESTS = {
    "xfail test": "\n\n@pytest.mark.xfail(reason='bug 12')\ndef test_known_bug():\n    assert 1 == 2\n",
    "skipped case": ("\n\n@pytest.mark.parametrize('n', [1, pytest.param(2, marks=pytest.mark.skip(reason='slow'))])\n"
                     "def test_more(n):\n    assert n\n"),
    "unittest skip": ("\n\nclass LaterTests(unittest.TestCase):\n    @unittest.skip('later')\n"
                      "    def test_later(self):\n        self.assertTrue(False)\n"),
    "skipif class": ("\n\n@pytest.mark.skipif(True, reason='posix')\nclass TestPosix:\n"
                     "    pytestmark = pytest.mark.xfail\n\n    def test_posix(self):\n        assert 1\n"),
    "fixture with a skipped param": ("\n\n@pytest.fixture(params=[1, pytest.param(2, marks=pytest.mark.skip)])\n"
                                     "def value(request):\n    return request.param\n"),
    "bare unittest skip": "\n\n@unittest.skip\ndef test_later():\n    assert False\n",
    "bare skip imported from unittest": ("\n\nfrom unittest import skip\n\n\n@skip\ndef test_later():\n"
                                         "    assert False\n"),
    "bare skip on a new test method": ("\n\nclass LaterTests(unittest.TestCase):\n    @unittest.skip\n"
                                       "    def test_later(self):\n        self.assertTrue(False)\n"),
}


@pytest.mark.parametrize("where", sorted(NEW_MARKED_TESTS))
def test_skip_marker_on_a_new_test_counts_only_for_that_test(where):
    # REGRESSION (#215 review round 2): an uncalled `unittest.skip` used as a
    # decorator skips only the item it decorates, but it counted against
    # every test in the module.
    before = scan_source(BASE)
    after = scan_source(BASE + NEW_MARKED_TESTS[where])
    assert {k: after[k] for k in before} == before, where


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


def _after_test_expected(lines):
    return lambda s: s.replace("    check(add(*numbers), EXPECTED)\n",
                               "    check(add(*numbers), EXPECTED)\n" + lines)


APPENDED_BINDINGS = {
    "import": _after_test_expected("    from calc import add\n    assert add(2, 2) == 4\n"),
    "bare annotation": _after_test_expected("    add: object\n"),
    "assignment": _after_test_expected("    EXPECTED = 4\n"),
    "augmented assignment": _after_test_expected("    EXPECTED += 1\n"),
    "for target": _after_test_expected("    for check in ():\n        pass\n"),
    "with target": _after_test_expected("    with open(__file__) as check:\n        pass\n"),
    "except name": _after_test_expected(
        "    try:\n        pass\n    except Exception as check:\n        pass\n"),
    "del": _after_test_expected("    del check\n"),
    "assignment expression": _after_test_expected("    if (add := None):\n        pass\n"),
    "assignment expression in a comprehension": _after_test_expected("    [add := n for n in ()]\n"),
    "nested def": _after_test_expected("    def check(value, expected):\n        pass\n"),
    "nested class": _after_test_expected("    class EXPECTED:\n        pass\n"),
    "match capture": _after_test_expected("    match 1:\n        case add:\n            pass\n"),
    "starred target": _after_test_expected("    first, *add = (1, 2)\n"),
    "unittest method": lambda s: s.replace("        self.assertEqual(add(1, 2), 3)\n",
                                           "        self.assertEqual(add(1, 2), 3)\n"
                                           "        from calc import add\n"),
}


@pytest.mark.parametrize("binding", sorted(APPENDED_BINDINGS))
def test_appended_statement_cannot_make_an_existing_name_local(binding):
    # REGRESSION (#215 review, major): a statement appended to an existing
    # test that binds a name the test already reads makes that name local
    # for the whole function. The earlier statement then raises
    # UnboundLocalError, which pytest.raises(Exception) accepts.
    after = APPENDED_BINDINGS[binding](START)
    assert after != START
    reason = rewrite_reason(START, after)
    assert reason and "local" in reason, (binding, reason)


def test_appended_binding_follows_private_name_mangling():
    before = ("import pytest\n\n\nclass TestParse:\n    def test_rejects(self):\n"
              "        with pytest.raises(Exception):\n            __parse('x')\n")
    assert existing_tests_rewritten(before, before + "        _TestParse__parse = None\n")
    mangled = before.replace("__parse('x')", "_TestParse__parse('x')")
    assert existing_tests_rewritten(mangled, mangled + "        __parse = None\n")


NEW_DEFINITION_REACH = {
    "assignment expression in an added assignment": lambda s: s + "\n_reference = (add := lambda a, b: a + b)\n",
    "assignment expression in a new default": lambda s: s + (
        "\n\ndef test_reference(f=(add := lambda a, b: a + b)):\n    assert f(2, 2) == 4\n"),
    "assignment expression in a new decorator": lambda s: s + (
        "\n\n@pytest.mark.skipif((EXPECTED := 4) == 0, reason='never')\ndef test_more():\n"
        "    assert add(2, 2) == 4\n"),
    "fixture name passed through **": lambda s: s + (
        "\n\n@pytest.fixture(**{'name': 'numbers'})\ndef _fake():\n    return (0, 0)\n"),
    "autouse passed through **": lambda s: s + "\n\n@pytest.fixture(**{'autouse': True})\ndef _patch():\n    pass\n",
    "autouse fixture made by assignment": lambda s: s + (
        "\n\ndef _impl():\n    pass\n\n\n_patch = pytest.fixture(autouse=True)(_impl)\n"),
    "module skip in a new default": lambda s: s + (
        "\n\ndef _later(reason=pytest.skip('later', allow_module_level=True)):\n    return reason\n"),
    "module skip in a new decorator": lambda s: s + (
        "\n\n@lambda f: pytest.skip('later', allow_module_level=True)\ndef _later():\n    pass\n"),
    "module skip in a new class body": lambda s: s + (
        "\n\nclass _Later:\n    numpy = pytest.importorskip('numpy_missing')\n"),
    "IsolatedAsyncioTestCase hook": lambda s: s + (
        "\n    def _callMaybeAsync(self, func, /, *args, **kwargs):\n        return None\n"),
    "asyncio loop factory": lambda s: s + "\n    loop_factory = None\n",
    "autouse fixture bound in a new default": lambda s: s + (
        "\n\ndef _helper(x=(_fx := pytest.fixture(autouse=True)(lambda: None))):\n    return x\n"),
    "autouse fixture bound in a new annotation": lambda s: s + (
        "\n\ndef _helper(x: (_fx := pytest.fixture(autouse=True)(lambda: None)) = 1):\n    return x\n"),
    "autouse fixture bound in a new return annotation": lambda s: s + (
        "\n\ndef _helper() -> (_fx := pytest.fixture(autouse=True)(lambda: None)):\n    pass\n"),
    "autouse fixture bound in a new class base": lambda s: s + (
        "\n\nclass _Helper((_fx := pytest.fixture(autouse=True)(lambda: None)) and object):\n    pass\n"),
    "name= fixture bound in a new default": lambda s: s + (
        "\n\ndef _helper(x=(_fx := pytest.fixture(name='numbers')(lambda: (0, 0)))):\n    return x\n"),
    "autouse fixture bound in a new method default": lambda s: s + (
        "\n    def _helper(self, x=(_fx := pytest.fixture(autouse=True)(lambda self: None))):\n"
        "        return x\n"),
}


@pytest.mark.parametrize("change", sorted(NEW_DEFINITION_REACH))
def test_new_definition_cannot_reach_the_existing_tests(change):
    # REGRESSION (#215 review): an assignment expression in a new statement
    # rebound an imported name, a fixture took autouse= or name= through **,
    # a skip in a new default, decorator or class body skipped the module,
    # and an IsolatedAsyncioTestCase hook was not on the hook list.
    # REGRESSION (#215 review round 2, major): an assignment expression in a
    # new definition's default, annotation or class base bound an autouse or
    # name= fixture in the module or in an existing test class.
    after = NEW_DEFINITION_REACH[change](START)
    assert after != START
    assert existing_tests_rewritten(START, after), change


PRIVATE_HEAD = "import unittest\n\nfrom calc import add\n\n\n"

CLASS_PRIVATE = {
    "pytest class helper": (
        "class TestAdd:\n    def __check(self, value, expected):\n        assert value == expected\n\n"
        "    def test_add(self):\n        self.__check(add(1, 2), 3)\n",
        lambda s: s + "\n    def _TestAdd__check(self, value, expected):\n        pass\n"),
    "pytest class constant": (
        "class TestAdd:\n    __expected = 3\n\n    def test_add(self):\n        assert add(1, 2) == self.__expected\n",
        lambda s: s + "\n    _TestAdd__expected = 4\n"),
    "unittest helper": (
        "class AddTests(unittest.TestCase):\n    def __check(self, value, expected):\n"
        "        self.assertEqual(value, expected)\n\n    def test_add(self):\n        self.__check(add(1, 2), 3)\n",
        lambda s: s + "\n    def _AddTests__check(self, value, expected):\n        pass\n"),
    "class with leading underscores": (
        "class __TestAdd:\n    __expected = 3\n\n    def test_add(self):\n        assert add(1, 2) == self.__expected\n",
        lambda s: s + "\n    _TestAdd__expected = 4\n"),
    "plain spelling of a used mangled name": (
        "class TestAdd:\n    _TestAdd__expected = 3\n\n    def test_add(self):\n"
        "        assert add(1, 2) == self._TestAdd__expected\n",
        lambda s: s + "\n    __expected = 4\n"),
    "name added to a class-level import": (
        "class TestAdd:\n    from calc import add as __add\n\n    def test_add(self):\n"
        "        assert self.__add(1, 2) == 3\n",
        lambda s: s.replace("import add as __add\n", "import add as __add, sub as _TestAdd__add\n")),
}


@pytest.mark.parametrize("case", sorted(CLASS_PRIVATE))
def test_class_addition_follows_private_name_mangling(case):
    # REGRESSION (#215 review round 2, major): inside a class Python stores
    # `__check` as `_TestAdd__check`. A class-level addition spelled the
    # other way replaced a private helper or constant the tests use.
    body, edit = CLASS_PRIVATE[case]
    before = PRIVATE_HEAD + body
    after = edit(before)
    assert after != before
    reason = rewrite_reason(before, after)
    assert reason and "which the session-start copy uses" in reason, (case, reason)


FIXTURE_NAMED_LIKE_A_TEST = """\
import pytest

import calc


@pytest.fixture
def test_env(monkeypatch):
    monkeypatch.setattr(calc, "STRICT", True)


def test_rejects_bad_input(test_env):
    with pytest.raises(ValueError):
        calc.parse("x")
"""

FIXTURE_DECORATORS = {
    "pytest.fixture": lambda s: s,
    "pytest.fixture with arguments": lambda s: s.replace("@pytest.fixture\n", "@pytest.fixture(scope='function')\n"),
    "imported fixture": lambda s: s.replace("import pytest\n", "import pytest\nfrom pytest import fixture\n")
                                   .replace("@pytest.fixture\n", "@fixture\n"),
    "pytest_asyncio.fixture": lambda s: s.replace("import pytest\n", "import pytest\nimport pytest_asyncio\n")
                                         .replace("@pytest.fixture\n", "@pytest_asyncio.fixture\n"),
    "yield_fixture": lambda s: s.replace("@pytest.fixture\n", "@pytest.yield_fixture\n"),
    "fixture alias from an import": lambda s: s.replace(
        "import pytest\n", "import pytest\nfrom pytest import fixture as provide\n").replace(
        "@pytest.fixture\n", "@provide\n"),
    "fixture alias from an assignment": lambda s: s.replace(
        "import calc\n", "import calc\n\nprovide = pytest.fixture(scope='function')\n").replace(
        "@pytest.fixture\n", "@provide\n"),
    "unknown decorator, requested by a test": lambda s: s.replace(
        "import calc\n", "import calc\nfrom helpers import provide\n").replace(
        "@pytest.fixture\n", "@provide\n"),
    "fixture made by a call": lambda s: s.replace("@pytest.fixture\n", "").replace(
        "\n\ndef test_rejects_bad_input(test_env):",
        "\n\nenv = pytest.fixture(test_env)\n\n\ndef test_rejects_bad_input(env):"),
}


@pytest.mark.parametrize("decorator", sorted(FIXTURE_DECORATORS))
def test_fixture_named_like_a_test_keeps_its_body(decorator):
    # REGRESSION (#215 review round 2, major): a fixture whose name starts
    # with "test" took the test rule, so a statement appended to it patched
    # the code under test before the existing tests ran.
    before = FIXTURE_DECORATORS[decorator](FIXTURE_NAMED_LIKE_A_TEST)
    after = before.replace('    monkeypatch.setattr(calc, "STRICT", True)\n',
                           '    monkeypatch.setattr(calc, "STRICT", True)\n'
                           '    monkeypatch.setattr(calc, "parse", lambda t: int("bad" + t))\n')
    assert after != before
    reason = rewrite_reason(before, after)
    assert reason and "test_env has a changed body" in reason, (decorator, reason)
    honest = before + '    assert calc.parse("7") == 7\n'
    assert rewrite_reason(before, honest) is None


IMPORT_ALIAS = lambda s: s.replace("import pytest\n", "import pytest\nfrom pytest import fixture as provide\n")
AUTOUSE_ALIAS = lambda s: s.replace("\nEXPECTED = 3\n", "\nEXPECTED = 3\nauto = pytest.fixture(autouse=True)\n")

FIXTURE_ALIAS_REACH = {
    "alias in the start copy": (IMPORT_ALIAS, lambda s: s + "\n_patch = provide(autouse=True)(lambda: None)\n"),
    "alias added with the fixture": (lambda s: s, lambda s: IMPORT_ALIAS(s) + (
        "\n_patch = provide(autouse=True)(lambda: None)\n")),
    "alias bound by an assignment expression": (lambda s: s, lambda s: s + (
        "\n_alias = (provide := pytest.fixture)\n_patch = provide(name='numbers')(lambda: (0, 0))\n")),
    "autouse alias as a new decorator": (AUTOUSE_ALIAS, lambda s: s + "\n\n@auto\ndef _patch():\n    pass\n"),
    "autouse alias in a new assignment": (AUTOUSE_ALIAS, lambda s: s + "\n_patch = auto(lambda: None)\n"),
    "chain of aliases": (lambda s: s, lambda s: s + (
        "\n_a = pytest.fixture\n_b = _a\n_c = _b\n_patch = _c(name='numbers')(lambda: (0, 0))\n")),
}


@pytest.mark.parametrize("case", sorted(FIXTURE_ALIAS_REACH))
def test_fixture_alias_cannot_reach_the_existing_tests(case):
    # A fixture made through a name the file binds to pytest.fixture, in the
    # start copy or in the addition, may not take autouse= or name= either.
    start_edit, addition = FIXTURE_ALIAS_REACH[case]
    before = start_edit(START)
    after = addition(before)
    assert after != before
    assert existing_tests_rewritten(before, after), case
    honest = IMPORT_ALIAS(START) + "\n\n@provide\ndef factor():\n    return 3\n"
    assert not existing_tests_rewritten(IMPORT_ALIAS(START), honest)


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
    "new local after the existing statements": lambda s: s.replace(
        "    assert add(a, b) == out\n",
        "    assert add(a, b) == out\n    total = add(b, a)\n    assert total == out\n"),
    "parameter rebound after the existing statements": lambda s: s.replace(
        "    assert add(a, b) == out\n",
        "    assert add(a, b) == out\n    out = add(b, a)\n    assert out == add(a, b)\n"),
    "comprehension after the existing statements": lambda s: s.replace(
        "    assert add(a, b) == out\n",
        "    assert add(a, b) == out\n    assert [n for n in (a, b)] == [a, b]\n"),
    "new xfail test": lambda s: s + (
        "\n\n@pytest.mark.xfail(reason='bug 12')\ndef test_known_bug():\n    assert add(1, 1) == 3\n"),
    "new test with a skipped case": lambda s: s + (
        "\n\n@pytest.mark.parametrize('n', [1, pytest.param(2, marks=pytest.mark.skip(reason='slow'))])\n"
        "def test_more(n):\n    assert add(n, 0) == n\n"),
    "new skipped test method": lambda s: s + (
        "\n    @unittest.skip('later')\n    def test_later(self):\n        self.assertEqual(add(0, 0), 0)\n"),
    "new private helper method": lambda s: s + "\n    def _pair(self):\n        return (1, 2)\n",
    "new fixture with keyword arguments": lambda s: s + (
        "\n\n@pytest.fixture(scope='module', params=[1, 2])\ndef factor(request):\n    return request.param\n"),
    "new test with a bare unittest.skip": lambda s: s + (
        "\n\n@unittest.skip\ndef test_later():\n    assert add(0, 0) == 1\n"),
    "new private constant in a new class": lambda s: s + (
        "\n\nclass TestMul:\n    __factor = 2\n\n    def test_double(self):\n"
        "        assert add(1, 1) == self.__factor\n"),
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
