"""Static comparison of Python test files against a pinned base commit.

A `tests_intact` check fails when, relative to its base commit, a test file or
a test function was deleted, a test gained a skip or xfail marker, or a test's
assertion count or literal parametrize case count fell. Source is parsed with
`ast`; tests are never imported or run. The comparison is by count and name,
so a rewrite that keeps every count (for example a weaker assertion in place
of a stronger one) still passes this check alone.

The same-session rule is opt-in and stricter. When a session is locked or
declares a `tests_intact` requirement, and non-test code changed in the same
session, every test file that existed at session start and that a declared
check covers must still hold its session-start code: tests may be added, an
existing test may gain statements after its last one, a parametrize list may
gain cases, and an import may gain names, but nothing that existed may be
removed, changed, wrapped, reordered or shadowed. An appended statement may not
bind a name the test already reads, because Python would then read that name
as a local for the whole test. A deleted, renamed, symlinked or unparsable
test file fails. See `rewrite_reason`. The rule stops edits to existing code;
it does not stop new code that changes what the existing tests see when it
runs. Locking the test files refuses that.

The session-start copy is read from Git objects: the first commit among each
`tests_intact` base, the commit the lock recorded, the commit the session
start recorded and `HEAD` whose copy equals the start snapshot. Every object
read is checked against its ID, and replace refs are ignored, so neither
`git replace` nor an edited object store can change a base.
"""

from __future__ import annotations

import ast
import hashlib
import re
import subprocess
import unittest
from pathlib import Path
from typing import NamedTuple

from .gitread import git_argv, git_env

BASE_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAX_TEST_FILES = 5000
MAX_TEST_FILE_BYTES = 4 * 1024 * 1024
MAX_TREES = 100_000
MAX_FINDINGS_SHOWN = 5
GIT_TIMEOUT_S = 30
SKIP_NAMES = frozenset({"skip", "skipif", "xfail", "skipIf", "skipUnless",
                        "expectedFailure", "skipTest", "SkipTest", "importorskip"})
# Skip names that only label the item they decorate. Any other skip name that
# runs at import (in a decorator, a default value, a class base or a class
# body) can skip the whole module; see `_skip_actions`.
MARKER_ONLY = frozenset({"skipif", "skipIf", "skipUnless", "expectedFailure"})
RAISES_NAMES = frozenset({"raises", "warns", "deprecated_call"})
# Names that change how pytest or unittest collects or runs the tests around
# them. A definition added to an existing test file or class may not take one.
MODULE_HOOKS = frozenset({
    "pytestmark", "pytest_plugins", "collect_ignore", "collect_ignore_glob", "load_tests",
    "setUpModule", "tearDownModule", "setup_module", "teardown_module",
    "setup_function", "teardown_function", "setup", "teardown"})
# unittest attributes that other supported Python versions define or call, so
# a check on one version refuses an override that another version would run.
UNITTEST_INTERNALS = frozenset({
    "_addDuration", "_addSkip", "_assertNotWarns", "_deprecate", "_feedErrorsToResult",
    "_outcome", "_testMethodName", "_testMethodDoc", "_cleanups", "_subtest", "_type_equality_funcs",
    "_callAsync", "_callMaybeAsync", "_setupAsyncioRunner", "_tearDownAsyncioRunner",
    "_asyncioRunner", "_asyncioTestContext", "_setupAsyncioLoop", "_tearDownAsyncioLoop",
    "_asyncioLoopRunner", "_asyncioTestLoop", "_asyncioCallsQueue", "loop_factory"})
CLASS_HOOKS = (frozenset(dir(unittest.TestCase)) | frozenset(dir(unittest.IsolatedAsyncioTestCase))
               | UNITTEST_INTERNALS | frozenset({
                   "asyncSetUp", "asyncTearDown", "addAsyncCleanup", "enterAsyncContext",
                   "pytestmark", "setup_method", "teardown_method", "setup_class", "teardown_class",
                   "setup", "teardown"}))
FIXTURE_REACH = frozenset({"autouse", "name"})
FIXTURE_NAMES = frozenset({"fixture", "yield_fixture"})
PARAMETRIZE_ROLES = ("argnames", "argvalues", "indirect", "ids", "scope")
EXTENDABLE_ROLES = frozenset({"argvalues", "ids"})
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)


def is_test_file(rel: str) -> bool:
    """`test*.py` (unittest's default discovery pattern) or `*_test.py`."""
    name = rel.rsplit("/", 1)[-1]
    return name.endswith(".py") and (name.startswith("test") or name.endswith("_test.py"))


def shape_error(check: dict) -> str | None:
    path = check.get("path")
    if not isinstance(path, str) or not path.strip():
        return "tests_intact.path must be a non-empty string"
    parts = path.replace("\\", "/").split("/")
    if path.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", path) or ".." in parts:
        return f"tests_intact.path must stay under the project root: {path}"
    base = check.get("base")
    if not isinstance(base, str) or BASE_RE.fullmatch(base) is None:
        return "tests_intact.base must be a full lowercase commit ID"
    return None


# ---------- counts for tests_intact ----------


def _terminal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _skip_marks(node: ast.AST) -> int:
    return sum(_terminal(n) in SKIP_NAMES for n in ast.walk(node))


def _skip_actions(node: ast.AST, decorator: bool = False) -> int:
    """Skip names in `node` that skip a whole module when they run at import.

    A marker labels only the item it decorates: `pytest.mark.skip`, `xfail`
    and `skipif`, unittest's `skipIf`, `skipUnless` and `expectedFailure`,
    `skip(...)` called with plain arguments (`unittest.skip("why")`;
    pytest's `skip` fails the import without `allow_module_level`), and a
    skip name that is itself a decorator (`@unittest.skip`), when `node` is
    that decorator. Every other skip name counts: `importorskip`,
    `SkipTest`, `skipTest`, and a `skip` called with `allow_module_level` or
    `**` or passed on uncalled.
    """
    plain_calls = {id(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)
                   and all(k.arg not in (None, "allow_module_level") for k in n.keywords)}
    count = 0
    for n in ast.walk(node):
        name = _terminal(n)
        if name not in SKIP_NAMES or name in MARKER_ONLY:
            continue
        if isinstance(n, ast.Attribute) and _terminal(n.value) == "mark":
            continue
        if name in ("skip", "xfail") and id(n) in plain_calls:
            continue
        if decorator and n is node:
            continue
        count += 1
    return count


def _header(definition: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> list[ast.AST]:
    """A definition's decorators, defaults, annotations, bases and keywords.

    Python runs these in the enclosing scope when it runs the definition.
    """
    type_params = getattr(definition, "type_params", [])
    if isinstance(definition, ast.ClassDef):
        return [*definition.decorator_list, *definition.bases, *definition.keywords, *type_params]
    args = definition.args
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    return [*definition.decorator_list, *args.defaults,
            *[d for d in args.kw_defaults if d is not None],
            *[a.annotation for a in every if a is not None and a.annotation is not None],
            *([definition.returns] if definition.returns is not None else []), *type_params]


def _definition_parts(stmt: ast.stmt) -> list[ast.AST]:
    """The parts of a statement that run when the statement itself runs.

    For a definition these are its header and, for a class, its body with the
    headers of its methods. A function body runs only when it is called.
    """
    if not isinstance(stmt, DEFINITIONS):
        return [stmt]
    parts = _header(stmt)
    if isinstance(stmt, ast.ClassDef):
        for inner in stmt.body:
            parts += _definition_parts(inner)
    return parts


def _import_time_skips(definition: ast.stmt) -> int:
    """Skip actions in the parts of a definition that run at import."""
    decorators = {id(d) for n in ast.walk(definition) if isinstance(n, DEFINITIONS) for d in n.decorator_list}
    return sum(_skip_actions(part, decorator=id(part) in decorators) for part in _definition_parts(definition))


def _assertions(function: ast.AST) -> int:
    count = 0
    for node in ast.walk(function):
        if isinstance(node, ast.Assert):
            count += 1
        elif isinstance(node, ast.Call):
            name = _terminal(node.func) or ""
            count += name.startswith("assert") or name in RAISES_NAMES
    return count


def _cases(function: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Literal parametrize cases; a computed argument list counts as one."""
    total = 1
    for decorator in function.decorator_list:
        if not isinstance(decorator, ast.Call) or _terminal(decorator.func) != "parametrize":
            continue
        values = decorator.args[1] if len(decorator.args) > 1 else next(
            (k.value for k in decorator.keywords if k.arg == "argvalues"), None)
        if isinstance(values, (ast.List, ast.Tuple)):
            total *= len(values.elts)
    return total


def _is_test_class(node: ast.ClassDef) -> bool:
    """A `Test*` class, a `*TestCase` subclass, or any class with `test*` methods.

    The last form finds a TestCase subclass whose base is defined elsewhere
    under another name, and a mixin whose test methods a subclass runs.
    """
    return (node.name.startswith("Test")
            or any((_terminal(base) or "").endswith("TestCase") for base in node.bases)
            or any(isinstance(s, FUNCTIONS) and s.name.startswith("test") for s in node.body))


def _non_definitions(body: list[ast.stmt]) -> list[ast.stmt]:
    return [s for s in body if not isinstance(s, DEFINITIONS)]


def _collect(body: list[ast.stmt], prefix: str, inherited: int, out: dict) -> None:
    for stmt in body:
        if isinstance(stmt, FUNCTIONS) and stmt.name.startswith("test"):
            out[prefix + stmt.name] = {
                "asserts": _assertions(stmt),
                "skips": inherited + sum(_skip_marks(d) for d in stmt.decorator_list)
                + sum(_skip_marks(s) for s in stmt.body),
                "cases": _cases(stmt),
            }
        elif isinstance(stmt, ast.ClassDef) and _is_test_class(stmt):
            own = (sum(_skip_marks(d) for d in stmt.decorator_list)
                   + sum(_skip_marks(s) for s in _non_definitions(stmt.body)))
            _collect(stmt.body, f"{prefix}{stmt.name}::", inherited + own, out)


def scan_source(source: str | bytes) -> dict[str, dict]:
    """Map each test id in one module to its assertion, skip and case counts."""
    tree = ast.parse(source)
    tests: dict[str, dict] = {}
    # Module-level pytestmark, pytest.skip(allow_module_level=True) and
    # importorskip apply to every test in the file. So does a skip call that
    # runs at import inside a definition: in a decorator, a default value, a
    # class base or a class body.
    module_skips = sum(_skip_marks(s) for s in _non_definitions(tree.body))
    module_skips += sum(_import_time_skips(s) for s in tree.body if isinstance(s, DEFINITIONS))
    _collect(tree.body, "", module_skips, tests)
    return tests


# ---------- the same-session rewrite rule ----------


def _dump(node: ast.AST | None) -> str:
    return "" if node is None else ast.dump(node)


def _same(a: ast.AST | None, b: ast.AST | None) -> bool:
    return _dump(a) == _dump(b)


def _same_list(a: list, b: list) -> bool:
    return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))


def _is_docstring(stmt: ast.stmt) -> bool:
    return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str))


def _body(stmts: list[ast.stmt]) -> list[ast.stmt]:
    """A body without its docstring, which no test reads."""
    return stmts[1:] if stmts and _is_docstring(stmts[0]) else stmts


def _start_names(tree: ast.AST) -> set[str]:
    """Every name the start copy uses, binds, requests or spells as text.

    A definition added under one of these names could shadow an import, a
    constant, a builtin, a fixture or a method the existing tests rely on.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, DEFINITIONS):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add((node.asname or node.name).split(".")[0])
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
            names.add(node.value)
    return names


def _uses(name: str, names: set[str]) -> bool:
    """True when `name`, or the private name it is the mangled form of, is in `names`.

    `names` holds the start copy's names with their mangled forms, so this
    matches both spellings of a private name: `__x` and `_Class__x`.
    """
    return not _with_mangled_forms({name}).isdisjoint(names)


def _is_hook(name: str, hooks: frozenset[str]) -> bool:
    return name in hooks or name.startswith("pytest_") or (name.startswith("__") and name.endswith("__"))


def _target_names(target: ast.expr) -> list[str] | None:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for element in target.elts:
            inner = _target_names(element)
            if inner is None:
                return None
            names += inner
        return names
    return None


def _bound_names(stmt: ast.stmt) -> list[str] | None:
    """Names a statement binds, or None when it does more than bind names."""
    if isinstance(stmt, DEFINITIONS):
        return [stmt.name]
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        if any(alias.name == "*" for alias in stmt.names):
            return None
        return [(alias.asname or alias.name).split(".")[0] for alias in stmt.names]
    if isinstance(stmt, ast.Assign):
        names: list[str] = []
        for target in stmt.targets:
            inner = _target_names(target)
            if inner is None:
                return None
            names += inner
        return names
    if isinstance(stmt, ast.AnnAssign):
        return _target_names(stmt.target)
    return None


def _walrus_targets(nodes: list[ast.AST]) -> set[str]:
    """Targets of assignment expressions in `nodes`, outside lambda bodies."""
    names: set[str] = set()
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        if isinstance(node, ast.Lambda):
            stack += [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]
        else:
            stack.extend(ast.iter_child_nodes(node))
    return names


def _scope_bindings(nodes: list[ast.AST]) -> set[str]:
    """Names that `nodes` bind in the scope that runs them, by Python's rules.

    A nested function or class binds only its own name there, and only its
    header runs there; a lambda body never does. A comprehension binds its
    targets in a scope of its own, but an assignment expression inside it
    binds in the enclosing scope.
    """
    names: set[str] = set()
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, DEFINITIONS):
            names.add(node.name)
            stack += _header(node)
            continue
        if isinstance(node, ast.Lambda):
            stack += [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]
            continue
        if isinstance(node, COMPREHENSIONS):
            first = node.generators[0]
            stack.append(first.iter)
            inner = [n for n in ast.iter_child_nodes(node) if not isinstance(n, ast.comprehension)]
            for generator in node.generators:
                inner += [generator.target, *generator.ifs] + ([] if generator is first else [generator.iter])
            names |= _walrus_targets(inner)
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.alias) and node.name != "*":
            names.add((node.asname or node.name).split(".")[0])
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        stack.extend(ast.iter_child_nodes(node))
    return names


def _with_mangled_forms(names: set[str]) -> set[str]:
    """`names` plus the private names each one could be the mangled form of.

    Inside a class Python stores `__x` as `_Class__x`, so binding one form
    binds the other.
    """
    found = set(names)
    for name in names:
        at = name.find("__", 2) if name.startswith("_") and not name.startswith("__") else -1
        while at > 1:
            if not name.endswith("__") and len(name) > at + 2:
                found.add(name[at:])
            at = name.find("__", at + 1)
    return found


def _locals_made_from_reads(old: ast.FunctionDef | ast.AsyncFunctionDef, old_body: list[ast.stmt],
                            appended: list[ast.stmt]) -> list[str]:
    """Names the start statements read that an appended statement makes local.

    Python decides a function's local names from its whole body. A name bound
    at the end is local everywhere in the function, so an earlier statement
    that read it as a global or builtin now raises UnboundLocalError.
    """
    args = old.args
    params = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
              if a is not None}
    already_local = params | _scope_bindings(old_body)
    reads = {n.id for stmt in old_body for n in ast.walk(stmt) if isinstance(n, ast.Name)}
    if "super" in reads:
        reads.add("__class__")
    gained = _with_mangled_forms(_scope_bindings(appended)) - already_local
    return sorted(gained & _with_mangled_forms(reads))


def _walk_own(node: ast.AST):
    """`ast.walk` that stays out of nested functions, lambdas and classes."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        for child in ast.iter_child_nodes(current):
            if not isinstance(child, (*DEFINITIONS, ast.Lambda)):
                stack.append(child)


def _rebinds_globals(stmt: ast.stmt) -> bool:
    return any(isinstance(n, (ast.Global, ast.Nonlocal)) for n in ast.walk(stmt))


def _fixture_reach(nodes: list[ast.AST]) -> str | None:
    """`autouse=`, `name=` or a `**` argument among `nodes`, as text; None when absent.

    `**` can carry either keyword, so it counts as both.
    """
    for root in nodes:
        for node in ast.walk(root):
            if isinstance(node, ast.keyword) and (node.arg is None or node.arg in FIXTURE_REACH):
                return "a ** argument" if node.arg is None else f"{node.arg}="
    return None


class _Context(NamedTuple):
    """What a comparison reads once from the two copies of a test file."""

    names: set[str]  # every name the start copy uses, with the mangled forms of private names
    spellings: frozenset[str]  # names that make a fixture in either copy
    reaching: frozenset[str]  # spellings bound with autouse=, name= or **
    fixtures: frozenset[str]  # the start copy's test* functions that act as fixtures


def _bindings_from(nodes: list[ast.AST]) -> list[tuple[set[str], ast.expr]]:
    """(names, value) for each assignment and assignment expression in `nodes`."""
    found = []
    for node in nodes:
        if isinstance(node, ast.Assign):
            found.append(({n for t in node.targets for n in (_target_names(t) or [])}, node.value))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            found.append((set(_target_names(node.target) or []), node.value))
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            found.append(({node.target.id}, node.value))
    return found


def _fixture_spellings(trees: list[ast.AST]) -> tuple[frozenset[str], frozenset[str]]:
    """Names that make a fixture in `trees`, and those bound with a reach keyword.

    These are `fixture`, `yield_fixture`, import aliases of them
    (`from pytest import fixture as fx`) and names bound from them
    (`fx = pytest.fixture(scope="module")`), followed through any chain of
    aliases. A name bound from one with `autouse=`, `name=` or `**`, or
    from a name that does, also reaches.
    """
    nodes = [node for tree in trees for node in ast.walk(tree)]
    spellings = set(FIXTURE_NAMES)
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            spellings.update((a.asname or a.name).split(".")[0] for a in node.names
                             if a.name.rsplit(".", 1)[-1] in FIXTURE_NAMES)
    reaching: set[str] = set()
    bindings = [(bound, {_terminal(n) for n in ast.walk(value)}, _fixture_reach([value]) is not None)
                for bound, value in _bindings_from(nodes)]
    grew = True
    while grew:  # the sets only grow, so this ends
        grew = False
        for bound, terminals, reach in bindings:
            if not terminals & spellings:
                continue
            if not bound <= spellings:
                spellings |= bound
                grew = True
            if (reach or terminals & reaching) and not bound <= reaching:
                reaching |= bound
                grew = True
    return frozenset(spellings), frozenset(reaching)


def _fixture_like_tests(tree: ast.AST, spellings: frozenset[str]) -> frozenset[str]:
    """`test*` functions in the start copy that act as fixtures, not tests.

    A fixture runs before the tests that request it, so it keeps its exact
    body even when its name starts with `test`. A function counts when a
    decorator holds a fixture spelling, when it is passed to a call that
    holds one, or when another function requests it as a parameter or
    `usefixtures` names it.
    """
    def spells_fixture(expr: ast.AST) -> bool:
        return any(_terminal(n) in spellings for n in ast.walk(expr))

    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.arg):
            used.add(node.arg)
        elif isinstance(node, ast.Call) and spells_fixture(node.func):
            used.update(a.id for a in node.args if isinstance(a, ast.Name))
        elif isinstance(node, ast.Call) and _terminal(node.func) == "usefixtures":
            used.update(a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return frozenset(
        node.name for node in ast.walk(tree)
        if isinstance(node, FUNCTIONS) and node.name.startswith("test")
        and (node.name in used or any(spells_fixture(d) for d in node.decorator_list)))


def _read_context(old_tree: ast.AST, new_tree: ast.AST) -> _Context:
    spellings, reaching = _fixture_spellings([old_tree, new_tree])
    return _Context(_with_mangled_forms(_start_names(old_tree)), spellings, reaching,
                    _fixture_like_tests(old_tree, spellings))


def _added_statement_problem(stmt: ast.stmt, context: _Context, hooks: frozenset[str]) -> str | None:
    """Why a statement added to an existing module or class body is not a pure addition."""
    if isinstance(stmt, ast.Pass) or _is_docstring(stmt):
        return None
    line = getattr(stmt, "lineno", "?")
    bound = _bound_names(stmt)
    if bound is None:
        kind = type(stmt).__name__.lower()
        return (f"line {line} adds {'an' if kind[0] in 'aeiou' else 'a'} {kind} statement among "
                "the existing tests; only new definitions, imports and assignments may be added")
    # An assignment expression in a value, decorator or default binds here too.
    for name in sorted(set(bound) | _scope_bindings([stmt])):
        if _uses(name, context.names):
            return f"line {line} redefines {name!r}, which the session-start copy uses"
        if _is_hook(name, hooks):
            return f"line {line} adds {name!r}, which changes how the existing tests are collected or run"
    if _rebinds_globals(stmt):
        return f"line {line} adds a global or nonlocal rebinding"
    if isinstance(stmt, DEFINITIONS):
        # The header runs in this module or class, so a name it binds lands
        # beside the existing tests, where pytest can collect it as a fixture.
        if _walrus_targets(_header(stmt)):
            return (f"line {line} adds {stmt.name!r} with an assignment expression in its decorators, "
                    "defaults, annotations or bases, which binds a name beside the existing tests")
        reach = _fixture_reach(stmt.decorator_list) or next(
            (f"{name!r}, a fixture made with autouse=, name= or **," for d in stmt.decorator_list
             for name in [_terminal(n) for n in ast.walk(d)] if name in context.reaching), None)
        if reach:
            return (f"line {line} adds {stmt.name!r} with {reach} in a decorator, which can reach "
                    "the existing tests")
        if _import_time_skips(stmt):
            return (f"line {line} adds {stmt.name!r} with a skip that runs at import, which skips "
                    "the existing tests")
        return None
    if _skip_marks(stmt):
        return f"line {line} adds a skip or xfail outside a new test"
    terminals = {_terminal(node) for node in ast.walk(stmt)}
    reach = _fixture_reach([stmt]) if terminals & context.spellings else None
    if reach or terminals & context.reaching:
        return (f"line {line} makes a fixture with {reach or 'autouse=, name= or **'}, which can reach "
                "the existing tests")
    return None


def _extends_literal(old: ast.AST, new: ast.AST) -> bool:
    return (type(old) is type(new) and isinstance(old, (ast.List, ast.Tuple))
            and len(new.elts) > len(old.elts) and _same_list(old.elts, new.elts[:len(old.elts)]))


def _parametrize_extended(old: ast.expr, new: ast.expr) -> bool:
    """True when `new` only appends cases (and their ids) to a parametrize call."""
    if not (isinstance(old, ast.Call) and isinstance(new, ast.Call)
            and _terminal(old.func) == "parametrize" and _same(old.func, new.func)
            and len(old.args) == len(new.args)
            and [k.arg for k in old.keywords] == [k.arg for k in new.keywords]):
        return False
    pairs = [(PARAMETRIZE_ROLES[i] if i < len(PARAMETRIZE_ROLES) else None, o, n)
             for i, (o, n) in enumerate(zip(old.args, new.args))]
    pairs += [(o.arg, o.value, n.value) for o, n in zip(old.keywords, new.keywords)]
    return all(_same(o, n) or (role in EXTENDABLE_ROLES and _extends_literal(o, n))
               for role, o, n in pairs)


def _decorators_problem(old: list[ast.expr], new: list[ast.expr], where: str) -> str | None:
    if len(old) == len(new) and all(_same(o, n) or _parametrize_extended(o, n)
                                    for o, n in zip(old, new)):
        return None
    return f"{where} has changed decorators (a marker, fixture or parametrize data)"


def _is_test_function(function: ast.FunctionDef | ast.AsyncFunctionDef, context: _Context) -> bool:
    """A `test*` function that is not one of the start copy's fixtures."""
    return function.name.startswith("test") and function.name not in context.fixtures


def _function_problem(old, new, where: str, context: _Context) -> str | None:
    if type(old) is not type(new):
        return f"{where} changed between def and async def"
    if (not _same(old.args, new.args) or not _same(old.returns, new.returns)
            or not _same_list(getattr(old, "type_params", []), getattr(new, "type_params", []))):
        return f"{where} has a changed signature"
    problem = _decorators_problem(old.decorator_list, new.decorator_list, where)
    if problem:
        return problem
    old_body, new_body = _body(old.body), _body(new.body)
    if not _is_test_function(old, context):
        return None if _same_list(old_body, new_body) else f"{where} has a changed body"
    if not _same_list(old_body, new_body[:len(old_body)]):
        return f"{where} has an existing statement removed, changed, wrapped or preceded by a new one"
    appended = new_body[len(old_body):]
    for stmt in appended:
        if _rebinds_globals(stmt):
            return f"{where} gains a global or nonlocal rebinding"
        if not isinstance(stmt, (*DEFINITIONS, ast.Lambda)) and any(
                isinstance(n, (ast.Yield, ast.YieldFrom)) for n in _walk_own(stmt)):
            return f"{where} becomes a generator, which test runners do not run as a test"
    gained = _locals_made_from_reads(old, old_body, appended)
    if gained:
        return (f"{where} gains a statement that binds {gained[0]!r}, which turns its existing use "
                f"of {gained[0]!r} into a local name")
    return None


def _counterpart(old: ast.stmt, new: ast.stmt) -> bool:
    if isinstance(old, DEFINITIONS):
        return type(old) is type(new) and old.name == new.name
    if isinstance(old, ast.ImportFrom):
        return (isinstance(new, ast.ImportFrom) and old.module == new.module and old.level == new.level
                and {(a.name, a.asname) for a in old.names} <= {(a.name, a.asname) for a in new.names})
    if isinstance(old, ast.Import):
        return (isinstance(new, ast.Import)
                and {(a.name, a.asname) for a in old.names} <= {(a.name, a.asname) for a in new.names})
    return _same(old, new)


def _describe(stmt: ast.stmt, prefix: str, context: _Context) -> str:
    if isinstance(stmt, FUNCTIONS):
        return f"{'test' if _is_test_function(stmt, context) else 'function'} {prefix}{stmt.name}"
    if isinstance(stmt, ast.ClassDef):
        return f"class {prefix}{stmt.name}"
    return f"the statement on line {getattr(stmt, 'lineno', '?')} of the session-start copy"


def _pair_problem(old: ast.stmt, new: ast.stmt, context: _Context, prefix: str) -> str | None:
    where = _describe(old, prefix, context)
    if isinstance(old, FUNCTIONS):
        return _function_problem(old, new, where, context)
    if isinstance(old, ast.ClassDef):
        if (not _same_list(old.bases, new.bases) or not _same_list(old.keywords, new.keywords)
                or not _same_list(getattr(old, "type_params", []), getattr(new, "type_params", []))):
            return f"{where} has changed bases"
        problem = _decorators_problem(old.decorator_list, new.decorator_list, where)
        return problem or _body_problem(_body(old.body), _body(new.body), context, CLASS_HOOKS,
                                        f"{prefix}{old.name}.")
    if isinstance(old, (ast.Import, ast.ImportFrom)):
        kept = {(a.name, a.asname) for a in old.names}
        extra = [a for a in new.names if (a.name, a.asname) not in kept]
        for alias in extra:
            name = (alias.asname or alias.name).split(".")[0]
            if _uses(name, context.names):
                return f"{where} now also binds {name!r}, which the session-start copy uses"
            if _is_hook(name, MODULE_HOOKS):
                return f"{where} now also binds {name!r}, which changes how tests are collected or run"
    return None


def _body_problem(old_body: list[ast.stmt], new_body: list[ast.stmt], context: _Context,
                  hooks: frozenset[str], prefix: str) -> str | None:
    """Match each start statement in order; everything between must be a pure addition."""
    j = 0
    for old in old_body:
        k = next((i for i in range(j, len(new_body)) if _counterpart(old, new_body[i])), None)
        if k is None:
            return f"{_describe(old, prefix, context)} was removed, changed or moved"
        for stmt in new_body[j:k]:
            problem = _added_statement_problem(stmt, context, hooks)
            if problem:
                return problem
        problem = _pair_problem(old, new_body[k], context, prefix)
        if problem:
            return problem
        j = k + 1
    for stmt in new_body[j:]:
        problem = _added_statement_problem(stmt, context, hooks)
        if problem:
            return problem
    return None


def rewrite_reason(before: str | bytes, after: str | bytes) -> str | None:
    """Why `after` is not `before` plus pure additions, or None when it is.

    Source is parsed from bytes when given bytes, so a coding cookie is read
    the way Python reads it. Raises SyntaxError or ValueError when either
    copy does not parse.
    """
    old_tree, new_tree = ast.parse(before), ast.parse(after)
    return _body_problem(_body(old_tree.body), _body(new_tree.body), _read_context(old_tree, new_tree),
                         MODULE_HOOKS, "")


def existing_tests_rewritten(before_src: str | bytes, after_src: str | bytes) -> bool:
    """True when the start copy's code was removed, changed or shadowed."""
    return rewrite_reason(before_src, after_src) is not None


# ---------- Git objects, checked against their IDs ----------


class MissingObject(ValueError):
    """A commit or object this repository does not hold."""


def _object_matches(oid: str, kind: bytes, data: bytes) -> bool:
    digest = hashlib.sha1 if len(oid) == 40 else hashlib.sha256
    return digest(kind + b" " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest() == oid


class GitObjects:
    """Read Git objects by ID and check each one against its ID.

    Replace refs are ignored, and the bytes that come back are hashed, so a
    replace ref, an alternate object store or an edited object file cannot
    hand back other content for a pinned commit.
    """

    def __init__(self, root: Path):
        self.root = root
        self._objects: dict[str, tuple[bytes, bytes]] = {}
        self._prefix: list[str] | None = None

    def _git(self, args: list[str], data: bytes | None = None) -> bytes:
        result = subprocess.run(git_argv(self.root, *args, literal_pathspecs=True), input=data,
                                capture_output=True, timeout=GIT_TIMEOUT_S, env=git_env())
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace").strip()[:300]
            raise ValueError(f"git {args[0]} failed: {detail}")
        return result.stdout

    def _batch(self, oids: list[str], check_only: bool) -> dict[str, tuple[bytes, int, bytes]]:
        if not oids:
            return {}
        output = self._git(["cat-file", "--batch-check" if check_only else "--batch"],
                           data="".join(f"{oid}\n" for oid in oids).encode("ascii"))
        found: dict[str, tuple[bytes, int, bytes]] = {}
        offset = 0
        for oid in oids:
            end = output.index(b"\n", offset)
            header = output[offset:end].split()
            offset = end + 1
            if len(header) == 2 and header[1] == b"missing":
                continue
            if len(header) != 3 or header[0].decode("ascii", "replace") != oid:
                raise ValueError(f"unexpected git cat-file output for {oid[:12]}")
            kind, size = header[1], int(header[2])
            body = b""
            if not check_only:
                body = output[offset:offset + size]
                offset += size + 1
            found[oid] = (kind, size, body)
        return found

    def read(self, oids: list[str]) -> dict[str, tuple[bytes, bytes]]:
        """(type, content) for each held object; absent IDs are left out."""
        wanted = [oid for oid in dict.fromkeys(oids) if oid not in self._objects]
        for oid, (kind, _, body) in self._batch(wanted, check_only=False).items():
            if not _object_matches(oid, kind, body):
                raise ValueError(f"git object {oid[:12]} does not match its ID; "
                                 "the object store was changed")
            self._objects[oid] = (kind, body)
        return {oid: self._objects[oid] for oid in oids if oid in self._objects}

    def sizes(self, oids: list[str]) -> dict[str, int]:
        return {oid: size for oid, (_, size, _) in self._batch(list(dict.fromkeys(oids)), True).items()}

    def _one(self, oid: str, kind: bytes) -> bytes:
        found = self.read([oid]).get(oid)
        if found is None:
            raise MissingObject(f"{kind.decode()} {oid[:12]} is not in this repository")
        if found[0] != kind:
            raise ValueError(f"{oid[:12]} is a {found[0].decode()}, not a {kind.decode()}")
        return found[1]

    def commit_id(self, revision: str) -> str | None:
        """A full commit ID as given, or what `HEAD` names; None when there is none."""
        if BASE_RE.fullmatch(revision):
            return revision
        try:
            value = self._git(["rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"]).strip()
        except ValueError:
            return None
        return value.decode("ascii") if value else None

    def prefix(self) -> list[str]:
        """The project root's path inside the repository, as tree components."""
        if self._prefix is None:
            text = self._git(["rev-parse", "--show-prefix"]).decode("utf-8", "surrogateescape").strip()
            self._prefix = [part for part in text.split("/") if part]
        return self._prefix

    def tree(self, oid: str) -> list[tuple[bytes, str, str]]:
        data, entries, offset = self._one(oid, b"tree"), [], 0
        raw = len(oid) // 2
        while offset < len(data):
            space = data.index(b" ", offset)
            nul = data.index(b"\0", space)
            name = data[space + 1:nul].decode("utf-8", "surrogateescape")
            entries.append((data[offset:space], name, data[nul + 1:nul + 1 + raw].hex()))
            offset = nul + 1 + raw
        return entries

    def entry(self, commit: str, parts: list[str]) -> tuple[bytes, str] | None:
        """(mode, ID) at `parts` under the project root in `commit`; None if absent."""
        body = self._one(commit, b"commit")
        match = re.match(rb"tree ([0-9a-f]{40}|[0-9a-f]{64})\n", body)
        if match is None:
            raise ValueError(f"commit {commit[:12]} names no tree")
        mode, oid = b"40000", match.group(1).decode("ascii")
        for part in [*self.prefix(), *parts]:
            if mode != b"40000":
                return None
            found = next(((m, o) for m, name, o in self.tree(oid) if name == part), None)
            if found is None:
                return None
            mode, oid = found
        return mode, oid

    def file_at(self, commit: str, rel: str) -> bytes | None:
        found = self.entry(commit, [p for p in rel.split("/") if p])
        if found is None or found[0] not in (b"100644", b"100755"):
            return None
        return self._one(found[1], b"blob")


def _path_parts(path: str) -> list[str]:
    return [part for part in path.replace("\\", "/").split("/") if part not in ("", ".")]


def base_test_files(root: Path, base: str, path: str) -> dict[str, bytes]:
    """Test files under `path` at `base`, read from verified Git objects."""
    objects = GitObjects(root)
    parts = _path_parts(path)
    found = objects.entry(base, parts)
    if found is None:
        return {}
    blobs: list[tuple[str, str]] = []
    level = [("/".join(parts), found)]
    trees = 0
    while level:
        upcoming = []
        objects.read([oid for _, (mode, oid) in level if mode == b"40000"])
        for rel, (mode, oid) in level:
            if mode == b"40000":
                trees += 1
                if trees > MAX_TREES:
                    raise ValueError(f"more than {MAX_TREES} directories under {path}")
                upcoming += [(f"{rel}/{name}" if rel else name, (m, o)) for m, name, o in objects.tree(oid)]
            elif mode in (b"100644", b"100755") and is_test_file(rel):
                blobs.append((rel, oid))
        level = upcoming
    if len(blobs) > MAX_TEST_FILES:
        raise ValueError(f"more than {MAX_TEST_FILES} test files under {path}")
    sizes = objects.sizes([oid for _, oid in blobs])
    for rel, oid in blobs:
        if sizes.get(oid, 0) > MAX_TEST_FILE_BYTES:
            raise ValueError(f"{rel} at base exceeds the {MAX_TEST_FILE_BYTES} byte limit")
    contents = objects.read([oid for _, oid in blobs])
    files = {}
    for rel, oid in sorted(blobs):
        if oid not in contents:
            raise MissingObject(f"blob {oid[:12]} for {rel} is not in this repository")
        files[rel] = contents[oid][1]
    return files


def _current(root: Path, rel: str) -> tuple[str | None, str | None]:
    """(source, problem) for the working-tree copy of a base test file."""
    path = root / rel
    if path.is_symlink():
        return None, f"test file replaced by a symlink: {rel}"
    if not path.is_file():
        return None, None
    if path.stat().st_size > MAX_TEST_FILE_BYTES:
        return None, f"{rel} exceeds the {MAX_TEST_FILE_BYTES} byte limit"
    try:
        return path.read_bytes().decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return None, f"{rel} is no longer UTF-8 text"


def compare(root: Path, base_files: dict[str, bytes]) -> tuple[list[str], dict]:
    findings: list[str] = []
    stats = {"files": len(base_files), "tests": 0, "asserts": 0}
    for rel in sorted(base_files):
        try:
            before = scan_source(base_files[rel].decode("utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"cannot parse {rel} at base: {exc}") from exc
        stats["tests"] += len(before)
        stats["asserts"] += sum(t["asserts"] for t in before.values())
        source, problem = _current(root, rel)
        if problem:
            findings.append(problem)
            continue
        if source is None:
            findings.append(f"test file deleted: {rel} ({len(before)} tests)")
            continue
        try:
            after = scan_source(source)
        except (SyntaxError, ValueError) as exc:
            findings.append(f"{rel} no longer parses: {exc}")
            continue
        for test_id, old in before.items():
            new = after.get(test_id)
            where = f"{rel}::{test_id}"
            if new is None:
                findings.append(f"test deleted: {where}")
                continue
            if new["skips"] > old["skips"]:
                findings.append(f"test newly skipped or xfail: {where}")
            if new["asserts"] < old["asserts"]:
                findings.append(f"assertions fell from {old['asserts']} to {new['asserts']}: {where}")
            if new["cases"] < old["cases"]:
                findings.append(f"parametrize cases fell from {old['cases']} to {new['cases']}: {where}")
    return findings, stats


def chk_tests_intact(c: dict, root: Path) -> tuple[str, str]:
    error = shape_error(c)
    if error:
        return ("error", error)
    root = root.resolve()
    try:
        (root / c["path"]).resolve().relative_to(root)
    except ValueError:
        return ("fail", f"path escapes project root: {c['path']}")
    base = c["base"]
    try:
        files = base_test_files(root, base, c["path"])
        if not files:
            return ("error", f"no Python test files under {c['path']} at base {base[:12]}; "
                             "the check would prove nothing")
        findings, stats = compare(root, files)
    except (ValueError, IndexError, OSError, subprocess.TimeoutExpired) as exc:
        return ("error", f"cannot compare tests with base {base[:12]}: {exc}")
    if stats["tests"] == 0:
        return ("error", f"no tests found under {c['path']} at base {base[:12]}; "
                         "the check would prove nothing")
    summary = (f"{stats['tests']} tests and {stats['asserts']} assertions in "
               f"{stats['files']} test file(s) at base {base[:12]}")
    if not findings:
        return ("pass", f"{summary}: none deleted, newly skipped or weakened")
    shown = "; ".join(findings[:MAX_FINDINGS_SHOWN])
    more = len(findings) - MAX_FINDINGS_SHOWN
    return ("fail", f"tests weakened since base {base[:12]}: {shown}"
                    + (f"; and {more} more" if more > 0 else ""))


def covering_requirement(requirements: list[dict], rel: str) -> dict | None:
    """Prefer the behavior check that covers this test file, else tests_intact."""
    command = None
    intact = None
    for row in requirements:
        check = row.get("check") or {}
        if not isinstance(row.get("requirement_id"), str):
            continue
        ctype = check.get("type")
        if ctype == "tests_intact":
            path = str(check.get("path") or "").replace("\\", "/").rstrip("/")
            if path and (rel == path or rel.startswith(path + "/")):
                intact = row
        elif ctype == "command":
            if row.get("scope") == "behavior":
                command = command or row
            elif command is None:
                command = row
    return command or intact


def _is_start_copy(data: bytes, start_digest: str) -> bool:
    """True when a Git blob is the session-start copy of the file.

    The snapshot hashes working-tree bytes, so accept an LF/CRLF checkout
    conversion of UTF-8 text, as the snapshot comparison does.
    """
    if hashlib.sha256(data).hexdigest() == start_digest:
        return True
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    lf = data.replace(b"\r\n", b"\n")
    return any(hashlib.sha256(candidate).hexdigest() == start_digest
               for candidate in (lf, lf.replace(b"\n", b"\r\n")))


def _source_at_start(objects: GitObjects, rel: str, bases: list[str],
                     start_digest: str) -> tuple[bytes | None, list[str]]:
    """The file as it was at session start, and the candidate commits this repository lacks.

    The start snapshot's digest authenticates the content, so any candidate
    whose copy matches is the start copy, and a copy that differs (a commit
    made during the session, or one older than the file's last change) is
    skipped. An object that does not match its ID raises ValueError.
    """
    missing: list[str] = []
    for base in dict.fromkeys(b for b in bases if b):
        commit = objects.commit_id(base)
        if commit is None:
            continue
        try:
            data = objects.file_at(commit, rel)
        except MissingObject:
            missing.append(commit)
            continue
        if data is not None and _is_start_copy(data, start_digest):
            return data, missing
    return None, missing


def _bases_for_session(requirements: list[dict], lock: dict | None,
                       start: dict | None = None) -> list[str]:
    """Each tests_intact base, the lock's commit, the start's commit, then HEAD."""
    bases = []
    for row in requirements:
        check = row.get("check") or {}
        if check.get("type") == "tests_intact" and isinstance(check.get("base"), str):
            bases.append(check["base"])
    for event in (lock, start):
        commit = event.get("git_commit") if isinstance(event, dict) else None
        if isinstance(commit, str) and BASE_RE.fullmatch(commit):
            bases.append(commit)
    bases.append("HEAD")
    return bases


def _current_bytes(root: Path, rel: str) -> tuple[bytes | None, str | None]:
    path = root / rel
    try:
        resolved = path.resolve()
    except OSError:
        resolved = None
    if path.is_symlink() or (path.exists() and resolved != root.resolve() / rel):
        return None, "the file was replaced by a symlink"
    if not path.is_file():
        return None, "the file was deleted or renamed"
    if path.stat().st_size > MAX_TEST_FILE_BYTES:
        return None, f"the file exceeds the {MAX_TEST_FILE_BYTES} byte limit"
    return path.read_bytes(), None


def _missing_history(objects: GitObjects, missing: list[str]) -> str:
    try:
        shallow = objects._git(["rev-parse", "--is-shallow-repository"]).strip() == b"true"
    except ValueError:
        shallow = False
    ids = ", ".join(commit[:12] for commit in missing)
    advice = ("This is a shallow clone: fetch the full history (for example fetch-depth: 0)."
              if shallow else "Fetch the history that holds them.")
    return (f"its session-start copy is in none of the commits this repository holds "
            f"(missing: {ids}). {advice}")


def _judge(objects: GitObjects, root: Path, rel: str, bases: list[str],
           start_digest: str) -> tuple[str, str] | None:
    """(status, reason) when a covered test file is not its start copy plus additions."""
    data, problem = _current_bytes(root, rel)
    if problem:
        return ("fail", problem)
    try:
        old, missing = _source_at_start(objects, rel, bases, start_digest)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return ("error", f"cannot read its session-start copy: {exc}")
    if old is None:
        if missing:
            return ("error", _missing_history(objects, missing))
        return ("fail", "no commit holds its session-start copy, so the change counts as a rewrite")
    try:
        reason = rewrite_reason(old, data)
    except (SyntaxError, ValueError) as exc:
        reason = f"it no longer parses: {exc}"
    return ("fail", reason) if reason else None


def _outside_snapshot_rules(rel: str) -> bool:
    from .snapshot import SKIP_FILES, SKIP_SUFFIXES, _in_skipped_dir
    return (_in_skipped_dir(rel) or Path(rel).name in SKIP_FILES
            or rel.endswith(SKIP_SUFFIXES) or rel.endswith("~"))


def covered_edit_results(root: Path, requirements: list[dict],
                         start: dict | None, snapshot_path: Path,
                         lock: dict | None = None) -> list[dict]:
    """Refuse when a covered test was rewritten in the same session as the code.

    Opt-in: only a locked session, or one that declares tests_intact. In any
    other session, updating an assertion together with the code is ordinary
    work, and the declared command check still has to pass.
    """
    if not requirements or not isinstance(start, dict):
        return []
    opted_in = isinstance(lock, dict) or any(
        (row.get("check") or {}).get("type") == "tests_intact" for row in requirements)
    if not opted_in:
        return []
    from .snapshot import _git_line_endings_only, capture_tree, exclusion_scope, read_snapshot
    meta = start.get("tree_snapshot")
    if not isinstance(meta, dict) or not isinstance(meta.get("sha256"), str):
        return []
    try:
        before = read_snapshot(snapshot_path, meta)
        scope = exclusion_scope(meta)
    except (OSError, ValueError):
        return []
    root = root.resolve()
    current = capture_tree(root, ignore=scope.get("ignore_patterns"))
    # A checkout with other line endings changes no file; count only real edits.
    changed = [rel for rel, digest in before.items()
               if not _outside_snapshot_rules(rel) and current.get(rel) != digest
               and not (rel in current and _git_line_endings_only(root / rel, digest))]
    changed += [rel for rel in current if rel not in before]
    test_changed = [rel for rel in changed if is_test_file(rel) and rel in before]
    code_changed = [rel for rel in changed if not is_test_file(rel)]
    if not test_changed or not code_changed:
        return []
    objects = GitObjects(root)
    bases = _bases_for_session(requirements, lock, start)
    rows = []
    for rel in sorted(test_changed):
        covering = covering_requirement(requirements, rel)
        if covering is None:
            continue
        verdict = _judge(objects, root, rel, bases, before[rel])
        if verdict is None:
            continue
        status, reason = verdict
        rid = covering["requirement_id"]
        detail = (f"test file {rel} covered by check {rid!r} was edited in the same session "
                  f"as the code: {reason}" if status == "fail" else
                  f"cannot judge test file {rel} covered by check {rid!r}: {reason}")
        rows.append({
            "claim": covering.get("claim") or rid,
            "session": covering.get("session") or "",
            "severity": "RED",
            "type": "covered_test",
            "status": status,
            "detail": detail,
            "synthetic": True,
        })
    return rows
