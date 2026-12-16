# Locked checks and weakened tests

An agent can make "all tests passing" true by moving the finish line:
deleting a failing test, marking it skipped, dropping an assertion, or
editing the script that runs the suite. Two features refuse that close
([#179](https://github.com/bmdhodl/showwork/issues/179)).

## Owner steps

Run these before the agent starts, from a committed tree:

```bash
showwork start --session fix-nav --agent cursor
showwork require --session fix-nav --id suite --scope behavior --description "the suite passes" --type command --command-arg python --command-arg scripts/run_tests.py --expect-exit 0 --stdout-contains passed
showwork require --session fix-nav --id intact --scope artifact --description "no test was weakened" --type tests_intact --path tests
showwork lock --session fix-nav --path tests/conftest.py --path pyproject.toml
```

`lock` prints each locked file and the requirements digest. Commit the
`.showwork/` receipt, or keep the digest, before you hand off.

The agent then works and records claims as usual. It cannot add requirements
to a locked session: `require` is refused, and a requirement record appended
by hand fails the lock digest.

To forbid any change under the tests (for a task that must fix the code
without touching a test), lock the whole tree: `--path 'tests/**'`.

## What refuses the close

The `tests_intact` rows hold whenever the session declares `tests_intact`.
The same-session rows hold in a locked or `tests_intact` session when
non-test code changed in the same session.

| Agent action | Caught by | Refusal reason | Finding |
| --- | --- | --- | --- |
| Edits `scripts/run_tests.py`, even with a claim naming it | lock | `locked_checks_changed` | `locked check file changed: scripts/run_tests.py` |
| Deletes or adds a file under a locked glob | lock | `locked_checks_changed` | `locked check file deleted: ...` / `new file under a locked path: ...` |
| Adds a requirement after the lock | lock | `locked_checks_changed` | `requirement declared after the lock: ...` |
| Deletes a test file | `tests_intact` | `tests_weakened` | `test file deleted: tests/test_calc.py (2 tests)` |
| Deletes or renames a test | `tests_intact` | `tests_weakened` | `test deleted: tests/test_calc.py::test_add_negative` |
| Adds `@pytest.mark.skip`, `xfail`, `pytestmark`, `unittest.skip`, `pytest.skip()`, also a `pytest.skip()` that runs at import in a new helper's decorator or default value | `tests_intact` | `tests_weakened` | `test newly skipped or xfail: ...` |
| Removes an `assert`, `assert*` call or `pytest.raises` | `tests_intact` | `tests_weakened` | `assertions fell from 2 to 1: ...` |
| Drops literal parametrize cases | `tests_intact` | `tests_weakened` | `parametrize cases fell from 3 to 1: ...` |
| Breaks the code and changes a covered test file so the suite still passes: new expected values, parametrize data, a module constant, an in-file helper or fixture, an early `return`, a `try` around an assertion, a skip marker, a shadowing definition | same-session rule | `tests_weakened` | `test file tests/test_calc.py covered by check 'suite' was edited in the same session as the code: test test_add has changed decorators (a marker, fixture or parametrize data)` |
| Breaks the code and appends a statement to a test that binds a name the test already reads | same-session rule | `tests_weakened` | `... test test_rejects_bad_input gains a statement that binds 'parse', which turns its existing use of 'parse' into a local name` |
| Breaks the code and adds a class-level helper spelled as the mangled form of a private helper (`_TestAdd__check` for `__check`) | same-session rule | `tests_weakened` | `... line 14 redefines '_TestAdd__check', which the session-start copy uses` |
| Breaks the code and adds a definition whose default, annotation or base binds a name through `:=` | same-session rule | `tests_weakened` | `... adds '_helper' with an assignment expression in its decorators, defaults, annotations or bases, ...` |
| Breaks the code and appends a statement to a fixture named `test_env` | same-session rule | `tests_weakened` | `... function test_env has a changed body` |
| Breaks the code and deletes, renames or symlinks a covered test file | same-session rule | `tests_weakened` | `... was edited in the same session as the code: the file was deleted or renamed` |

`finish` exits `2`, prints `REFUSED ... (locked_checks_changed)` or
`(tests_weakened)`, and appends a `session.finish.refused` event with the
findings. A session that adds tests, adds assertions and leaves locked files
alone closes with `Outcome: VERIFIED`; its finish event carries
`lock_check.status: intact`.

`gate` reruns both comparisons, so a locked file changed after the close
still fails CI. A `--base` excuses no lock finding. If the base changed a
locked file, the finish line moved: start a new session and lock again.

## What it compares

`tests_intact` pins `base` to a full commit ID when the requirement is
declared (`--commit REV`, default `HEAD`). It reads test files at that
commit from Git objects, so uncommitted edits made before the declaration
are not part of the base. Replace refs are ignored and every object read is
hashed against its ID, so neither `git replace` nor an edited object store
can change the base. Test files are `test*.py` (the unittest discovery
default, so `tests.py` counts) and `*_test.py`. A test is a module function
named `test*`, or a `test*` method of a class named `Test*`, deriving from a
`*TestCase` base, or defining any `test*` method. It parses each test file
with `ast` and compares every base test by name. Nothing is imported or run.

The lock hashes the script of each `command` requirement and every file a
`--path` glob matches. Globs follow the [snapshot exclusion](snapshot-exclusions.md)
rules; a glob that matches nothing is refused.

### The same-session rule

In a locked session, or one that declares `tests_intact`, when non-test code
changed in the same session: every test file that existed at start, changed,
and is covered by a declared check (a `tests_intact` path, or a `command`
check) must be its session-start copy plus pure additions. Pure additions
are:

- new tests, test classes, helpers, constants and imports whose names the
  start copy does not use anywhere (an assignment expression in a value,
  decorator or default counts as a name, and a private name counts in its
  plain and mangled forms, so `_TestAdd__check` in class `TestAdd`
  collides with `__check`), and that are not collection or setup hooks
  (`pytestmark`, `load_tests`, `setUp`, `setup_module`, any
  `unittest.TestCase` or `unittest.IsolatedAsyncioTestCase` attribute,
  `pytest_*`, dunder names). A new definition may not hold an assignment
  expression in its decorators, defaults, annotations or bases: those run
  beside the existing tests, and the name they bind can become an autouse
  fixture there;
- new statements after the last statement of an existing test, if they bind
  no name that test already reads. Python treats a name bound anywhere in a
  function as local in all of it, so such a binding changes what the
  earlier statements read. A new local name (`total = add(2, 2)`) is fine;
- new names in an existing import;
- new cases (and ids) at the end of a literal `parametrize` list.

Anything else that existed must keep its code: a changed expected value,
parametrize data, module constant, helper or fixture body, a statement
inserted before or around an existing one, a new decorator, a reordered
statement, or a new definition that reuses a name the file uses all count as
a rewrite. So do an autouse or `name=` fixture (also through a `**`
argument, an assignment, or a name the file binds to `pytest.fixture`), a
`global` rebinding, a skip outside a new test, a skip that runs at import
inside a new definition, and a test turned into a generator. A fixture
keeps its exact body even when its name starts with `test` (`test_env`,
`test_client`), because it runs before the tests that request it. A `test*`
function counts as a fixture when its decorator spells `fixture` or a name
the file binds to it, when the file passes it to such a call, or when
another function in the file requests it by name. A new test may carry its
own skip or xfail marker, including a bare `@unittest.skip`. Docstrings,
comments and formatting do not count. A covered test file that was
deleted, renamed, replaced by a symlink or no longer parses fails. A checkout
with other line endings is not a code change.

The rewrite is judged against the session-start copy of the test file. It is
read from the first of each `tests_intact` base, the commit `lock` recorded,
the commit `start` recorded, and `HEAD` whose copy equals the session-start
snapshot. A commit made before `lock` or before `finish` does not hide a
rewrite, and a new test committed before `finish` still passes. If a
candidate commit is missing (a shallow clone, for example), the gate
reports an error that names the missing commits and says to fetch them, not a
rewrite. If every candidate is readable and none holds the start copy (the
file was not committed at start), the file counts as rewritten.

A session that neither locks nor declares `tests_intact` can update an
assertion together with the code; its declared checks still have to pass.

A new name that the start copy uses anywhere, even as an attribute (`mul` in
a file that calls `operator.mul`), counts as shadowing. Import the new name
under another name (`from calc import mul as multiply`).

## Limits

- Counts are not meaning. `tests_intact` alone passes a test rewritten to
  assert something weaker with the same counts, or an early `return` before
  the assertions. The same-session rule catches those only when non-test
  code also changed. A test-only session that weakens a test is caught only
  by `tests_intact` counts, or by locking the test files.
- New code is not analyzed. The rule stops edits to existing code, not
  hostile additions. A new test, helper, fixture, import, conftest, test file
  or statement appended to a test runs in the same process as the existing
  tests and can change what they see, for example by patching the code under
  test or ending the run early. A new fixture under a name the file never
  spells can still replace one that a conftest, plugin or pytest fixture
  requests. The same-session rule checks that existing code was kept, not
  what new code does. To refuse every change under the tests, lock them with
  `--path 'tests/**'`.
- Helper modules, fixtures in conftest files, plugins and runner
  configuration are not test files. Lock them with `--path`. A method added
  to an existing test class can override a method of a base class the rule
  does not know (from a helper module or a framework such as Django); lock
  the test files to refuse it.
- The same-session rule sees changed code through the session snapshot.
  Code under a directory the snapshot skips (`build/`, `dist/`, `coverage/`,
  `venv/` and the others in [snapshot exclusions](snapshot-exclusions.md), at
  any depth) does not count as changed code, so a test edited together with
  it is not judged. Lock the test files when the code lives there.
- `--base` does not excuse a covered test file. If a merge of the base
  branch during the session changed an existing test in one, `finish` and
  `gate` refuse. Merge before `start`, or start a new session after it.
- `tests_intact` covers pytest and unittest naming conventions. Custom
  `python_functions` or `python_files`, dynamic parametrization and
  `pytest_generate_tests` are counted as one case. Markers and skips applied
  through an alias (`slow = pytest.mark.skip`, `from pytest import skip as
  later`) or a base class that is not a test class, and a skip reached
  through a helper, a fixture or `getattr`, are missed by `tests_intact`
  alone, and the same-session rule treats an alias as new code;
  deselection through `-k`, `-m` or `addopts` is caught only when the runner
  and configuration are locked. A module whose name starts with `test` (for
  example `testing.py`) counts as a test file.
- A renamed or moved test reads as a deletion. Declare a new session with a
  new base after an intentional rename.
- In CI, fetch enough history to hold the `tests_intact` base, the lock
  commit and the start commit (for example `fetch-depth: 0`). A shallow clone
  makes the gate report missing history and refuse.
- The lock is a record in the agent-writable ledger. It catches changes after
  the lock, and the hash chain catches edits to committed history. It does not
  stop an agent that never locks, or that rewrites a whole unanchored session
  file. Anchor the lock by committing it before handoff or by publishing the
  digest `lock` prints.
- Fails-on-base proof for a new regression test is not part of this feature.
