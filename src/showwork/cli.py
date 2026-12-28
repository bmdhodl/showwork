"""showwork CLI: record falsifiable claims, verify them, gate session exits.

    showwork start  --session S [--agent A] [--note N]
    showwork require --session S --id ID --scope artifact|behavior --description TEXT
                     --type file_exists --path F
    showwork lock   --session S [--path RELATIVE_GLOB]
    showwork claim  --session S --claim TEXT --type file_contains --path F --pattern P
    showwork retract --session S --claim TEXT --reason R
    showwork supersede --session S --target-session T --claim TEXT --reason R
    showwork verify [--date YYYY-MM-DD | --session S] [--json] [--no-report]
    showwork finish --session S [--status ok|blocked] [--no-verify] [--note N]
    showwork status [--session S] [--json]
    showwork receipts [--session S | --task-id ID] [--json] [--html FILE]
    showwork report [--since YYYY-MM-DD] [--exclude-campaign] [--json]
    showwork init [--cursor] [--claude] [--ci] [--commit-stamp] [--force]

Exit codes: 0 GREEN, 3 YELLOW, 2 RED (and `finish --status ok` exits 2 when
this session's own claims do not verify).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from .process import run_process
from . import __version__
import sys
from pathlib import Path

from .audit import audit_root, render_audit
from .budgets import RunBudget
from .checks import (
    EXIT_BY_VERDICT,
    command_stdout_warning,
    gaps_payload,
    render_report,
    validate_check_shape,
)
from .dashboard import render as render_dashboard
from .control import (
    RiskPolicy,
    call_from_payload,
    evaluate_pre_tool_use,
    render_post_tool_use,
    render_pre_tool_use,
)
from .guards import StuckDetector, ToolCall
from .hooks import HOST_SESSION_ENV, observe_native_stop, observe_stop, read_stop_payload
from .ledger import (
    ROOT_ENV,
    finish_session,
    has_minimum_proof,
    ledger_dir,
    record_claim,
    record_event,
    record_retraction,
    record_supersession,
    resolve_root,
    session_artifacts_dir,
    session_file_stem,
    start_session,
    verify_date,
    verify_session,
    weakened_reason,
)
from .receipts import receipts_payload, render_badges_html, resolve_receipts_root
from .commit_stamp import begin_stamp, configure as configure_stamp, save_stamp
from .contract import apply_default_contract
from .scaffold import init_project, uninstall_project
from .report import render_status, render_usage, session_status, usage_report

SESSION_ENV = "SHOWWORK_SESSION"

CHECK_TYPES = ["file_exists", "file_contains", "path_moved", "frontmatter",
               "glob_count", "command", "http_probe", "git_state", "tests_intact"]

BASE_HELP = ("trusted Git revision this change merges into; a file changed since "
             "session start that now equals it is the base's change, not the session's")


class CheckSpecError(ValueError):
    """Invalid check flags or JSON. Callers print this and return exit 2."""


FLAG_DEST_TO_CLI = {
    "path": "--path",
    "pattern": "--pattern",
    "absent": "--absent",
    "from_path": "--from-path",
    "to_path": "--to-path",
    "field": "--field",
    "equals": "--equals",
    "op": "--op",
    "n": "--n",
    "command_arg": "--command-arg",
    "expect_exit": "--expect-exit",
    "stdout_contains": "--stdout-contains",
    "url": "--url",
    "expect_status": "--expect-status",
    "body_contains": "--body-contains",
    "clean": "--clean",
    "branch": "--branch",
    "commit": "--commit",
}

TYPE_FLAG_DESTS = {
    "file_exists": frozenset({"path"}),
    "file_contains": frozenset({"path", "pattern", "absent"}),
    "path_moved": frozenset({"from_path", "to_path"}),
    "frontmatter": frozenset({"path", "field", "equals"}),
    "glob_count": frozenset({"pattern", "op", "n"}),
    "command": frozenset({"command_arg", "expect_exit", "stdout_contains"}),
    "http_probe": frozenset({"url", "expect_status", "body_contains"}),
    "git_state": frozenset({"clean", "branch", "commit"}),
    "tests_intact": frozenset({"path", "commit"}),
}


def _flag_set(args: argparse.Namespace, dest: str) -> bool:
    val = getattr(args, dest, None)
    if dest in {"absent", "clean"}:
        return bool(val)
    if dest == "command_arg":
        return bool(val)
    return val is not None


def _set_check_flags(args: argparse.Namespace) -> list[str]:
    return [FLAG_DEST_TO_CLI[dest] for dest in FLAG_DEST_TO_CLI
            if _flag_set(args, dest)]


def _reject_unusable_flags(args: argparse.Namespace, allowed: frozenset[str],
                           *, kind: str) -> None:
    extra = [FLAG_DEST_TO_CLI[dest] for dest in FLAG_DEST_TO_CLI
             if dest not in allowed and _flag_set(args, dest)]
    if extra:
        raise CheckSpecError(f"{kind} does not accept {' '.join(extra)}")


def _build_check(args: argparse.Namespace) -> dict | None:
    if args.check_json:
        extra = _set_check_flags(args)
        if args.type or extra:
            bits = (["--type"] if args.type else []) + extra
            raise CheckSpecError(
                "--check-json cannot combine with " + " ".join(bits))
        try:
            check = json.loads(args.check_json)
        except json.JSONDecodeError as e:
            raise CheckSpecError(f"--check-json is not valid JSON: {e}") from e
        if not isinstance(check, dict):
            raise CheckSpecError("--check-json must be a JSON object")
        return check
    t = args.type
    if not t:
        extra = _set_check_flags(args)
        if extra:
            raise CheckSpecError(
                f"{' '.join(extra)} needs --type or --check-json")
        return None
    _reject_unusable_flags(args, TYPE_FLAG_DESTS[t], kind=t)
    if t == "file_exists":
        return {"type": t, "path": _req(args, "path")}
    if t == "file_contains":
        c = {"type": t, "path": _req(args, "path"), "pattern": _req(args, "pattern")}
        if args.absent:
            c["absent"] = True
        return c
    if t == "path_moved":
        return {"type": t, "from": _req(args, "from_path"), "to": _req(args, "to_path")}
    if t == "frontmatter":
        return {"type": t, "path": _req(args, "path"), "field": _req(args, "field"),
                "equals": _req(args, "equals")}
    if t == "glob_count":
        return {"type": t, "pattern": _req(args, "pattern"), "op": _req(args, "op"),
                "n": _req(args, "n")}
    if t == "command":
        c = {"type": t, "argv": _req(args, "command_arg")}
        if args.expect_exit is not None:
            c["expect_exit"] = args.expect_exit
        if args.stdout_contains:
            c["stdout_contains"] = args.stdout_contains
        return c
    if t == "http_probe":
        c = {"type": t, "url": _req(args, "url"),
             "expect_status": _req(args, "expect_status")}
        if args.body_contains is not None:
            c["body_contains"] = args.body_contains
        return c
    if t == "git_state":
        c = {"type": t}
        if args.clean:
            c["clean"] = True
        if args.branch is not None:
            c["branch"] = args.branch
        if args.commit is not None:
            c["commit"] = args.commit
        return c
    if t == "tests_intact":
        return {"type": t, "path": _req(args, "path"),
                "base": _full_commit(getattr(args, "root", None), args.commit or "HEAD")}
    raise CheckSpecError(f"unknown check type {t!r}")


def _full_commit(root: str | None, revision: str) -> str:
    """Pin a revision as an immutable commit ID so the base cannot move later."""
    if revision.startswith("-"):
        raise CheckSpecError("--commit must be a Git revision")
    result = subprocess.run(
        ["git", "-C", str(resolve_root(root)), "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"],
        capture_output=True, text=True, timeout=15)
    if result.returncode or not result.stdout.strip():
        raise CheckSpecError(f"tests_intact needs a Git commit to compare against; cannot resolve {revision!r}")
    return result.stdout.strip()


def _req(args: argparse.Namespace, name: str):
    val = getattr(args, name, None)
    if val is None or val == [] or val == "":
        flag = "--" + name.replace("_", "-")
        raise CheckSpecError(f"check type {args.type!r} requires {flag}")
    return val


def _add_check_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--check-json")
    parser.add_argument("--type", choices=CHECK_TYPES)
    parser.add_argument("--path")
    parser.add_argument("--pattern")
    parser.add_argument("--absent", action="store_true")
    parser.add_argument("--from-path", dest="from_path")
    parser.add_argument("--to-path", dest="to_path")
    parser.add_argument("--field")
    parser.add_argument("--equals")
    parser.add_argument("--op", choices=["==", ">=", "<=", ">", "<"])
    parser.add_argument("--n", type=int)
    parser.add_argument("--command-arg", dest="command_arg", action="append",
                       help="repeat per argv token, e.g. --command-arg python --command-arg scripts/check.py")
    parser.add_argument("--expect-exit", dest="expect_exit", type=int)
    parser.add_argument("--stdout-contains", dest="stdout_contains")
    parser.add_argument("--url")
    parser.add_argument("--expect-status", dest="expect_status", type=int)
    parser.add_argument("--body-contains", dest="body_contains")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--branch")
    parser.add_argument("--commit")


def _audit_report_path(ledger: Path, label: str) -> Path:
    """Build audit-<label>.md as a single path segment under the ledger dir.

    Session ids and date labels are attacker-controlled strings in some
    workflows. Replacing only spaces left '/', '\\\\', and '..' intact, so
    joining the label into the report path could resolve outside `.showwork/`.
    """
    stem = str(label).replace(" ", "-")
    for bad in ("/", "\\", "\0", ":"):
        stem = stem.replace(bad, "_")
    while ".." in stem:
        stem = stem.replace("..", "_")
    if not stem or stem in (".", "_"):
        stem = "unknown"
    report = (ledger / f"audit-{stem}.md").resolve()
    try:
        report.relative_to(ledger.resolve())
    except ValueError as exc:
        raise SystemExit(
            f"refusing to write audit report outside ledger dir: {report}"
        ) from exc
    return report


def _base_notes(matches: dict | None) -> list[str]:
    """One note per path that a trusted base excused from the undeclared-change check."""
    if not matches:
        return []
    return [f"{path} changed since session.start and equals base {matches['revision'][:12]}; "
            "counted as a change from the base, not from this session"
            for path in matches["paths"]]


def _print_state(state: dict, as_json: bool) -> None:
    from .explain import explain_state, render_explanation
    explanation = explain_state(state)
    if as_json:
        print(json.dumps({**state, "explanation": explanation}, indent=2))
        return
    print(f"showwork verify - {state['label']}  =>  {state['verdict']}  "
          f"({state['passed']}/{state['total']} checks passed)")
    outcome = state.get("outcome", {"verdict": "UNVERIFIED", "reason": "Individual checks only."})
    print(f"Outcome: {outcome['verdict']}. {outcome['reason']}")
    print(f"Scope: {outcome.get('behavior_checks', 0)} behavior checks, "
          f"{outcome.get('artifact_checks', 0)} artifact checks. Undeclared requirements: unknown.")
    exclusions = state.get("snapshot_scope", {}).get("ignore_patterns", [])
    if exclusions:
        print("Snapshot exclusions (frozen): " + json.dumps(exclusions))
    for note in _base_notes(state.get("base_matches")):
        print("Base: " + note)
    marks = {"pass": "OK ", "fail": "XX ", "error": "!! ", "skipped": ".. "}
    for r in state["results"]:
        print(f"  {marks.get(r['status'], '?? ')} check for claim: {r['claim']}")
        print(f"       {r['detail']}")
    if state["gaps"]:
        print(f"\n{len(state['gaps'])} gap(s): a claimed 'done' is not backed by reality.")
    print(render_explanation(explanation))


def _decode(raw: object) -> str:
    """TimeoutExpired carries bytes or str depending on how run was called."""
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)


# The pattern's deadline starts after the filter child is up, as in
# checks._search_bounded. Interpreter start-up is not the pattern's fault:
# under `showwork finish` a child took more than 5 s to start, and an ordinary
# pattern was reported as "did not finish". So --max-seconds bounds the
# wrapped command plus the pattern's own run, not the filter's start-up. This
# start-up budget is only a backstop for a child that never gets going, so a
# run can take up to --max-seconds plus this backstop. The finish record still
# reports the full wall clock in budget_elapsed_seconds and budget_exceeded.
KEEP_CHILD_START_BUDGET_S = 60
# After the command times out, the budget is spent. The pattern then gets
# this long on the partial output.
KEEP_PARTIAL_TIMEOUT_S = 10

# Filtering runs in a child so a deadline can actually kill it. A daemon
# thread cannot: CPython holds the GIL through a single re.search, so join()
# with a timeout still blocks until the match finishes. faulthandler's
# watchdog is a C thread: it fires anyway, writes "Timeout (" to stderr and
# exits the child with status 1. Pattern, text and kept lines cross as JSON,
# which is ASCII, so the console code page cannot change a kept line.
_FILTER_SRC = """\
import faulthandler, json, re, sys
d = json.loads(sys.stdin.read())
faulthandler.dump_traceback_later(d["s"], exit=True)
pattern = re.compile(d["p"])
sys.stdout.write(json.dumps([l for l in d["t"].splitlines() if pattern.search(l)]))
"""


def _keep_lines(pattern_text: str, compiled, text: str,
                deadline: float | None) -> tuple[str, object]:
    """Filter `text` by the pattern without outliving the run budget.

    A caller-supplied pattern can backtrack catastrophically, and
    `--max-seconds` otherwise bounds only the wrapped command. With a deadline
    the match runs in a killable child, and the deadline starts after the
    child's start-up.

    Returns ("ok", lines) | ("timeout", None) | ("error", reason).
    """
    if deadline is None:
        return ("ok", [ln for ln in text.splitlines() if compiled.search(ln)])
    payload = json.dumps({"p": pattern_text, "t": text, "s": deadline})
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _FILTER_SRC],
            input=payload, capture_output=True, text=True,
            timeout=KEEP_CHILD_START_BUDGET_S + deadline,
        )
    except subprocess.TimeoutExpired:
        return ("error",
                f"the --keep filter did not start in {KEEP_CHILD_START_BUDGET_S}s; "
                "the host stalled, so the pattern was not judged")
    except OSError as exc:
        return ("error", f"the --keep filter could not start: {exc}")
    if proc.returncode != 0:
        if proc.stderr.startswith("Timeout ("):
            return ("timeout", None)
        return ("error", f"the --keep filter failed: {proc.stderr.strip()[:200]}")
    try:
        return ("ok", json.loads(proc.stdout))
    except ValueError:
        return ("error", "the --keep filter returned no verdict")


def _write_kept(keep_path: Path, kept: list[str], root: Path) -> None:
    keep_path.parent.mkdir(parents=True, exist_ok=True)
    keep_path.write_text(
        "".join(line + "\n" for line in kept), encoding="utf-8")
    print(f"kept {len(kept)} line(s) -> "
          f"{keep_path.relative_to(root).as_posix()}")



def _host_session() -> str | None:
    """Host session id for agent-started sessions, so the Stop hook can bind."""
    return os.environ.get(HOST_SESSION_ENV, "").strip() or None

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="showwork",
                                 description="falsifiable claims + deterministic verification for AI agents")
    ap.add_argument("-V", "--version", action="version", version=f"showwork {__version__}")
    ap.add_argument("--root", default=None,
                    help="project root (default: $SHOWWORK_ROOT or cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    p = sub.add_parser("start", help="record session.start")
    p.add_argument("--session", required=True)
    p.add_argument("--agent")
    p.add_argument("--note")
    p.add_argument("--ignore", action="append", metavar="RELATIVE_GLOB",
                   help="freeze an explicit snapshot exclusion; repeat per relative glob")

    p = sub.add_parser("claim", help="append a falsifiable claim")
    p.add_argument("--session", required=True)
    p.add_argument("--claim", required=True)
    p.add_argument("--severity", default="RED", choices=["RED", "YELLOW"])
    p.add_argument("--artifact")
    _add_check_flags(p)

    p = sub.add_parser("require", help="declare an acceptance check before completion claims")
    p.add_argument("--session", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--scope", choices=["artifact", "behavior"], required=True)
    _add_check_flags(p)

    p = sub.add_parser("lock", help="freeze the declared requirements and the files that define them")
    p.add_argument("--session", required=True)
    p.add_argument("--path", action="append", metavar="RELATIVE_GLOB",
                   help="also lock files matching this relative glob, e.g. conftest.py or "
                        "tests/fixtures/**; repeat per glob")

    p = sub.add_parser("gate", help="require a complete outcome receipt and rerun its checks")
    selection = p.add_mutually_exclusive_group(required=True)
    selection.add_argument("--session")
    selection.add_argument("--changed-since", help="gate every receipt changed from a Git revision")
    p.add_argument("--require-tracked", action="store_true")
    p.add_argument("--base", help=BASE_HELP + " (--changed-since sets it)")
    p.add_argument("--legacy-integrity-baseline",
                   help="explicitly acknowledge unchanged shared legacy history at a full Git commit ID; audit stays RED")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("doctor", help="show the actual verifier import and installed version")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("retract", help="append-only retraction of an earlier claim")
    p.add_argument("--session", required=True)
    p.add_argument("--claim", required=True, help="exact text of the claim being retracted")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("supersede",
                       help="record that this session's change replaced another session's claim")
    p.add_argument("--session", required=True, help="the session whose change replaced the claim")
    p.add_argument("--target-session", required=True, help="the session that made the claim")
    p.add_argument("--claim", required=True, help="exact text of the claim being superseded")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("verify", help="verify claims; exit 0 GREEN, 3 YELLOW, 2 RED")
    p.add_argument("--date", help="verify one day's ledger (default: today)")
    p.add_argument("--session", help="verify one session's claims across all days")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-report", action="store_true",
                   help="do not write the markdown audit report")
    p.add_argument("--base", help=BASE_HELP + "; needs --session")

    p = sub.add_parser("finish", help="record session.finish; a clean close verifies own claims first")
    p.add_argument("--session", required=True)
    p.add_argument("--status", default="ok", choices=["ok", "blocked"])
    p.add_argument("--no-verify", action="store_true",
                   help="deliberately bypass the exit gate (stamped on the event)")
    p.add_argument("--note")
    p.add_argument("--base", help=BASE_HELP)

    p.add_argument("--checks-only", action="store_true",
                   help="close individual checks only; does not certify an outcome")

    p = sub.add_parser("status", help="show sessions and local checks (commands/HTTP require --session)")
    p.add_argument("--session", help="rerun all checks, including commands and HTTP probes, for one session "
                   "(default: all sessions without commands or HTTP probes)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser(
        "receipts",
        help="read-only evidence badges for a supervisor UI (never writes)",
    )
    p.add_argument("--session", help="one session id")
    p.add_argument("--task-id", dest="task_id", help="BMD task id (session bmd-<id>)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--html", type=Path, help="write a self-contained badge HTML file")

    p = sub.add_parser("report", help="usage + False Done Rate for a date window")
    p.add_argument("--since", help="include ledger rows on/after YYYY-MM-DD")
    p.add_argument("--exclude-campaign", action="store_true",
                   help="omit proof/research/dashboard campaign sessions from FDR")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("audit", help="verify the ledger's integrity chain; exit 0 GREEN, 3 YELLOW, 2 RED")
    p.add_argument("--json", action="store_true")
    p.add_argument("--legacy-integrity-baseline",
                   help="acknowledge unchanged shared legacy files at a full immutable commit; retain their raw integrity verdict")
    p.add_argument("--strict", action="store_true",
                   help="forbid forks: a concurrent branch is RED, not an accepted merge")

    p = sub.add_parser("run", help="wrap any command in a session: start, run, record the verdict")
    p.add_argument("--session", required=True)
    p.add_argument("--agent")
    p.add_argument("--gate", action="store_true",
                   help="exit 2 when the command succeeds but this session's claims are RED")
    p.add_argument("--max-seconds", type=float,
                   help="halt the wrapped command after this wall-clock budget; "
                        "a --keep pattern gets what the command leaves (the "
                        "filter's interpreter start-up is not charged)")
    p.add_argument("--keep", metavar="REGEX",
                   help="write only the output lines matching REGEX to a session "
                        "artifact, so a claim cites one line instead of a whole log "
                        "(buffers output until the command exits)")
    p.add_argument("--keep-as", default="run", metavar="NAME",
                   help="artifact file stem under .showwork/artifacts/<session>/ "
                        "(default: run)")
    p.add_argument("command", nargs=argparse.REMAINDER,
                   help="the command to wrap, after --")

    p = sub.add_parser("stop-hook", help="observe a coding-agent Stop hook; never gates")
    p.add_argument("--status", default="ok")

    p = sub.add_parser("host-stop-hook", help="bounded, read-only native Stop observer")
    p.add_argument("--host", choices=["codex", "claude", "cursor"], required=True)

    p = sub.add_parser(
        "dashboard",
        help="render runs/status/interventions/proof-of-work; optionally serve it",
    )
    p.add_argument("--replay", type=Path, required=True,
                   help="replay_transcripts.py --json output")
    p.add_argument("--out", type=Path, default=Path("showwork-dashboard.html"))
    p.add_argument("--serve", type=int, metavar="PORT", nargs="?", const=8787,
                   help="serve on localhost after rendering (default port 8787)")

    p = sub.add_parser(
        "guard",
        help="PreToolUse/PostToolUse hook: gate risky actions, halt stuck runs",
    )
    p.add_argument("--event", choices=["pre", "post"], required=True,
                   help="pre = approval gate; post = stuck detection")
    p.add_argument("--behavior", choices=["ask", "deny"], default="ask",
                   help="what a matched risk rule does (deny suits unattended runs)")
    p.add_argument("--repeat-threshold", type=int, default=3)
    p.add_argument("--state", default=".showwork/guard-state.json",
                   help="where PostToolUse keeps its rolling call window")

    p = sub.add_parser(
        "init",
        help="write a default test contract when one is obvious, plus host and CI glue",
    )
    p.add_argument("--cursor", action="store_true",
                   help="write .cursor/rules/showwork.mdc")
    p.add_argument("--claude", action="store_true",
                   help="write or merge .claude/settings.json Stop hook")
    p.add_argument("--ci", action="store_true",
                   help="write docs/ci/showwork-verify.yml (does not touch .github/)")
    p.add_argument("--codex", action="store_true", help="write project Codex hook and skill")
    p.add_argument("--commit-stamp", action="store_true",
                   help="install optional Git prepare-commit-msg and commit-msg hooks")
    p.add_argument("--preview", action="store_true", help="show planned paths without writing")
    p.add_argument("--uninstall", action="store_true", help="remove only unchanged generated content")
    p.add_argument("--force", action="store_true",
                   help="overwrite files that already exist")

    if not argv:
        ap.print_help()
        return 0

    args = ap.parse_args(argv)
    root = (resolve_receipts_root(args.root)
            if args.cmd in {"receipts", "host-stop-hook"} else resolve_root(args.root))
    session = getattr(args, "session", None)
    if session:
        try:
            session_file_stem(session)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

    if args.cmd == "start":
        try:
            start_session(root, args.session, agent=args.agent, note=args.note,
                          host_session=_host_session(), ignore=args.ignore)
        except (ValueError, OSError) as exc:
            print(f"start rejected: {exc}", file=sys.stderr)
            return 2
        print(f"session.start recorded: {args.session}")
        try:
            apply_default_contract(root, args.session)
        except (ValueError, OSError) as exc:
            # The start event is already on the ledger; say so, not "rejected".
            print(f"default contract not applied: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "require":
        from .outcomes import record_requirement
        try:
            check = _build_check(args)
            if check is None:
                raise CheckSpecError("require needs --type or --check-json")
            record_requirement(root, args.session, args.id, args.description,
                               args.scope, check)
        except (CheckSpecError, ValueError, TypeError) as exc:
            print(f"requirement rejected: {exc}", file=sys.stderr)
            return 2
        print("acceptance requirement recorded")
        return 0

    if args.cmd == "lock":
        from .lock import record_lock
        try:
            event = record_lock(root, args.session, args.path)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            print(f"lock rejected: {exc}", file=sys.stderr)
            return 2
        print(f"checks locked: {len(event['requirement_ids'])} requirements, "
              f"{len(event['locked_files'])} files")
        for rel in event["locked_files"]:
            print(f"  locked {rel}")
        print(f"requirements sha256: {event['requirements_sha256']}")
        return 0

    if args.cmd == "gate":
        from .outcomes import changed_sessions, release_gate
        try:
            if args.base is not None and args.changed_since:
                raise ValueError("--changed-since already sets the base; drop --base")
            # The pull request base that selects receipts is also the base they merge into.
            base = args.base if args.base is not None else args.changed_since
            sessions = [args.session] if args.session else changed_sessions(root, args.changed_since)
            results = [release_gate(root, s, require_tracked=args.require_tracked,
                                    legacy_integrity_baseline=args.legacy_integrity_baseline,
                                    base=base) for s in sessions]
            result = {"verdict": "GREEN" if all(r["verdict"] == "GREEN" for r in results) else "RED",
                      "errors": [error for r in results for error in r["errors"]], "sessions": results,
                      "notes": [f"{r['session']}: historical integrity {r['historical_integrity']}; "
                                + r["integrity_scope"] for r in results]}
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            result = {"verdict": "RED", "errors": [str(exc)]}
        for session_result in result.get("sessions", []):
            baseline = session_result.get("legacy_baseline")
            if baseline:
                result["notes"].append(f"legacy baseline {baseline['commit']}: {baseline['frozen_files']} immutable shared files")
                result["notes"].extend(f"acknowledged historical {row['verdict']}: {row['path']} ({row['detail']})"
                                       for row in baseline["acknowledged"])
            result["notes"].extend(f"{session_result['session']}: {note}"
                                   for note in _base_notes(session_result.get("base_matches")))
            # No quotes: the text gate output is also the step summary, which escapes them as entities.
            result["notes"].extend(
                f"{session_result['session']}: supersedes {row['session']} claim: "
                f"{row['claim']}; reason: {row['reason']}"
                for row in session_result.get("supersedes", []))
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            from .ci_summary import render_summary
            revision = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                      capture_output=True, text=True, timeout=15)
            print("showwork outcome gate: " + result["verdict"])
            print(render_summary(
                result, revision=revision.stdout.strip() if revision.returncode == 0 else "",
                repository=os.environ.get("SHOWWORK_CI_REPOSITORY", ""),
                server_url=os.environ.get("SHOWWORK_CI_SERVER_URL", "https://github.com")), end="")
        return 0 if result["verdict"] == "GREEN" else 2

    if args.cmd == "doctor":
        from .outcomes import runtime_identity
        identity = runtime_identity()
        print(json.dumps(identity, indent=2))
        return 0 if identity["consistent"] else 2

    if args.cmd == "claim":
        try:
            check = _build_check(args)
        except CheckSpecError as exc:
            print(f"claim rejected: {exc}", file=sys.stderr)
            return 2
        if check is not None:
            shape_err = validate_check_shape(check, root)
            if shape_err is not None:
                print(f"claim rejected: {shape_err}", file=sys.stderr)
                return 2
            warn = command_stdout_warning(check) if check.get("type") == "command" else None
            if warn:
                print(f"warning: {warn}", file=sys.stderr)
        record_claim(root, args.session, args.claim, check=check,
                     severity=args.severity, artifact=args.artifact)
        print("claim recorded" + ("" if check else " (no check: recorded, not verifiable)"))
        return 0

    if args.cmd == "retract":
        record_retraction(root, args.session, args.claim, args.reason)
        print("retraction recorded")
        return 0

    if args.cmd == "supersede":
        try:
            record_supersession(root, args.session, args.target_session, args.claim, args.reason)
        except (ValueError, OSError) as exc:
            print(f"supersede rejected: {exc}", file=sys.stderr)
            return 2
        print("supersession recorded")
        return 0

    if args.cmd == "verify":
        if args.base is not None and not args.session:
            print("verify rejected: --base needs --session", file=sys.stderr)
            return 2
        if args.session:
            from .outcomes import resolve_base
            try:
                base_revision = resolve_base(root, args.base) if args.base is not None else None
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                print(f"verify rejected: {exc}", file=sys.stderr)
                return 2
            state = verify_session(root, args.session, base_revision=base_revision)
        else:
            try:
                state = verify_date(root, args.date)
            except ValueError as e:
                raise SystemExit(str(e)) from e
        if not args.no_report:
            report = _audit_report_path(ledger_dir(root), state["label"])
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(render_report(state), encoding="utf-8")
        _print_state(state, args.json)
        return EXIT_BY_VERDICT[state["verdict"]]

    if args.cmd == "finish":
        try:
            apply_default_contract(root, args.session)
            code, state = finish_session(root, args.session, status=args.status,
                                         no_verify=args.no_verify, note=args.note,
                                         checks_only=args.checks_only, base=args.base)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            print(f"finish rejected: {exc}", file=sys.stderr)
            return 2
        if state is not None:
            _print_state(state, False)
        if code != 0:
            reason = (state or {}).get("refuse_reason")
            extra = f" ({reason})" if reason else ""
            print("REFUSED: a clean close requires this session's claims to verify"
                  f"{extra}. Fix the gap, retract the claim, or finish --status blocked.",
                  file=sys.stderr)
        else:
            print(f"session.finish recorded: {args.session}")
        return code

    if args.cmd == "status":
        status = session_status(root, session=args.session)
        if args.json:
            print(json.dumps(status, indent=2))
        else:
            print(render_status(status))
        return 0

    if args.cmd == "receipts":
        payload = receipts_payload(
            root, session=args.session, task_id=args.task_id,
        )
        if args.html:
            args.html.parent.mkdir(parents=True, exist_ok=True)
            args.html.write_text(
                render_badges_html(payload["records"], title="Receipts"),
                encoding="utf-8",
            )
            print(f"wrote {args.html}")
        if args.json or not args.html:
            print(json.dumps(payload, indent=2))
        return 0

    if args.cmd == "report":
        try:
            report = usage_report(root, since=args.since,
                                  exclude_campaign=args.exclude_campaign)
        except ValueError as e:
            raise SystemExit(str(e)) from e
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(render_usage(report))
        return 0

    if args.cmd == "audit":
        state = audit_root(root, strict=args.strict, legacy_integrity_baseline=args.legacy_integrity_baseline)
        if args.json:
            print(json.dumps(state, indent=2))
        else:
            print(render_audit(state))
        return EXIT_BY_VERDICT[state.get("policy_verdict", state["verdict"])]

    if args.cmd == "run":
        cmd = list(args.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            raise SystemExit("run requires a command after --")
        # subprocess without a shell does not apply PATHEXT, so a bare `pnpm`
        # raises WinError 2 on Windows where the file on PATH is `pnpm.cmd`.
        # Resolve a bare name here; leave an explicit path alone.
        if not any(sep in cmd[0] for sep in ("/", chr(92))):
            resolved = shutil.which(cmd[0])
            if resolved:
                cmd = [resolved, *cmd[1:]]
        if args.max_seconds is not None and args.max_seconds <= 0:
            raise SystemExit("--max-seconds must be > 0")
        keep_re = None
        keep_path = None
        if args.keep is not None:
            try:
                keep_re = re.compile(args.keep)
            except re.error as exc:
                raise SystemExit(f"--keep is not a valid regex: {exc}")
            # --keep-as becomes a path component, so it must not escape.
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.keep_as):
                raise SystemExit("--keep-as must be a simple file name")
            keep_path = session_artifacts_dir(root, args.session) / f"{args.keep_as}.txt"
        elif args.keep_as != "run":
            raise SystemExit("--keep-as needs --keep")
        budget = RunBudget(max_seconds=args.max_seconds)
        budget.start()
        start_session(root, args.session, agent=args.agent,
                      note="wrapped: " + " ".join(cmd) +
                           (f"; max_seconds={args.max_seconds:g}" if args.max_seconds else ""),
                      host_session=_host_session())

        def failed_run(**fields) -> None:
            event = record_event(root, "session.finish", args.session, **fields)
            if args.gate:
                save_stamp(root, None, event, None)

        # The wrapped process inherits the session and root, so anything it
        # runs can record claims without extra plumbing.
        env = {**os.environ, SESSION_ENV: args.session, ROOT_ENV: str(root)}
        try:
            if keep_re is None:
                proc_code = run_process(
                    cmd, cwd=str(root), env=env, timeout=args.max_seconds
                ).returncode
            else:
                proc = run_process(
                    cmd, cwd=str(root), env=env, timeout=args.max_seconds,
                    capture_output=True,
                )
                proc_code = proc.returncode
                output = (proc.stdout or "") + (proc.stderr or "")
                sys.stdout.write(output)
                # The pattern gets what the command left of the budget. Its
                # filter's start-up is not charged: see KEEP_CHILD_START_BUDGET_S.
                remaining = (None if args.max_seconds is None
                             else args.max_seconds - budget.elapsed)
                if remaining is not None and remaining <= 0:
                    print("BUDGET: the wrapped command used the whole "
                          f"{args.max_seconds:g}s, so the --keep pattern did "
                          "not run; no receipt was written.", file=sys.stderr)
                    keep_re = None
                    raise subprocess.TimeoutExpired(cmd, args.max_seconds)
                status, result = _keep_lines(args.keep, keep_re, output, remaining)
                if status == "timeout":
                    print("BUDGET: the --keep pattern did not finish in the "
                          f"{remaining:.1f}s left of the {args.max_seconds:g}s "
                          "budget; no receipt was written.", file=sys.stderr)
                    # Say what happened and mean it: clear the pattern so the
                    # handler below does not then write an empty receipt.
                    keep_re = None
                    raise subprocess.TimeoutExpired(cmd, args.max_seconds)
                if status == "error":
                    # Not a budget overrun: the pattern was never judged.
                    print(f"KEEP: {result}; no receipt was written.", file=sys.stderr)
                    failed_run(status="error", command_exit=proc_code,
                               observed_by="run-wrapper", note=result)
                    return proc_code or 1
                _write_kept(keep_path, result, root)
        except subprocess.TimeoutExpired as timeout_exc:
            # capture_output holds the child's output until it returns, so a
            # timeout would otherwise lose both the diagnostics the user used
            # to see streamed and any receipt line already printed.
            partial = _decode(timeout_exc.stdout) + _decode(timeout_exc.stderr)
            if partial:
                sys.stdout.write(partial)
            if keep_re is not None and keep_path is not None:
                status, result = _keep_lines(args.keep, keep_re, partial,
                                             KEEP_PARTIAL_TIMEOUT_S)
                if status == "ok":
                    _write_kept(keep_path, result, root)
                else:
                    # An empty receipt would read as "no line matched". The
                    # filter judged nothing, so write nothing and say so.
                    why = (f"the --keep pattern did not finish in {KEEP_PARTIAL_TIMEOUT_S}s"
                           if status == "timeout" else result)
                    print(f"KEEP: on the partial output, {why}; "
                          "no receipt was written.", file=sys.stderr)
            verdict = budget.check()
            state = verify_session(root, args.session)
            failed_run(
                status="budget_exceeded", claims_verdict=state["verdict"],
                command_exit=124, observed_by="run-wrapper",
                budget_max_seconds=args.max_seconds,
                budget_elapsed_seconds=round(budget.elapsed, 3),
                budget_exceeded=True, budget_reason="time",
            )
            print(
                f"BUDGET: wrapped command exceeded {args.max_seconds:g}s wall clock "
                f"({budget.elapsed:.1f}s elapsed).",
                file=sys.stderr,
            )
            return 2
        except FileNotFoundError as exc:
            failed_run(status="error", observed_by="run-wrapper", note=f"command not found: {exc}")
            print(f"showwork run: command not found: {cmd[0]}", file=sys.stderr)
            return 127
        stamp = begin_stamp(root) if args.gate else None
        state = verify_session(root, args.session)
        verdict = budget.check()
        gate_refuse = (
            args.gate and proc_code == 0
            and (state["verdict"] != "GREEN" or not has_minimum_proof(state)
                 or state["outcome"]["verdict"] != "VERIFIED")
        )
        if gate_refuse:
            refuse_reason = (
                "no_check_backed_claims" if not has_minimum_proof(state) else
                (weakened_reason(state) or "claims_red") if state["verdict"] != "GREEN" else
                "acceptance_requirements_unverified"
            )
            unverified = gaps_payload(state)
            if refuse_reason == "no_check_backed_claims":
                unverified = [{
                    "claim": "(session has no check-backed claims)",
                    "severity": "RED",
                    "status": "fail",
                    "detail": "clean close needs at least one falsifiable claim that verifies",
                    "type": None,
                }]
            event = record_event(
                root, "session.finish.refused", args.session,
                status="ok",
                claims_verdict=("RED" if refuse_reason == "no_check_backed_claims"
                                else state["verdict"]),
                command_exit=proc_code, observed_by="run-wrapper",
                refuse_reason=refuse_reason,
                claims_unverified=unverified,
                budget_max_seconds=args.max_seconds,
                budget_elapsed_seconds=round(budget.elapsed, 3),
                budget_exceeded=verdict.exceeded,
                budget_reason=verdict.reason,
            )
            save_stamp(root, stamp, event, state)
            print(f"wrapped command exit {proc_code}; claims: {state['verdict']} "
                  f"({state['passed']}/{state['total']} verified)")
            print("GATE: the command reported success but this session's "
                  "claims do not meet the exit gate.", file=sys.stderr)
            return 2
        from .outcomes import receipt_manifest
        event = record_event(
            root, "session.finish", args.session,
            status=("ok" if proc_code == 0 else "error"),
            claims_verdict=state["verdict"], command_exit=proc_code,
            completion_scope="outcome" if args.gate else "observed",
            outcome=state["outcome"],
            receipt_manifest=receipt_manifest(root, args.session),
            command_evidence=[{k: r[k] for k in ("requirement_id", "evidence")}
                              for r in state["results"]
                              if "requirement_id" in r and "evidence" in r],
            observed_by="run-wrapper",
            budget_max_seconds=args.max_seconds,
            budget_elapsed_seconds=round(budget.elapsed, 3),
            budget_exceeded=verdict.exceeded,
            budget_reason=verdict.reason)
        if args.gate:
            save_stamp(root, stamp, event, state)
        print(f"wrapped command exit {proc_code}; claims: {state['verdict']} "
              f"({state['passed']}/{state['total']} verified)")
        return proc_code

    if args.cmd == "host-stop-hook":
        try:
            state = observe_native_stop(root, sys.stdin)
            print("showwork native observation: " + json.dumps(state), file=sys.stderr)
        except Exception as exc:  # The observer must never block host shutdown.
            print(f"showwork native observation unavailable: {exc}", file=sys.stderr)
        print(json.dumps({"continue": True} if args.host == "codex" else {}))
        return 0

    if args.cmd == "stop-hook":
        try:
            payload = read_stop_payload(sys.stdin)
            _event, state = observe_stop(root, payload, status=args.status)
            print(f"stop observed: {state['verdict']} "
                  f"({state['passed']}/{state['total']} verified)")
        except Exception as exc:  # noqa: BLE001
            # A Stop hook is post-hoc telemetry. Breaking the host's shutdown
            # path would turn an evidence adapter into an availability risk.
            print(f"showwork stop-hook: {exc}", file=sys.stderr)
        return 0

    if args.cmd == "dashboard":
        if not args.replay.exists():
            print(f"no replay data at {args.replay}", file=sys.stderr)
            return 2
        data = json.loads(args.replay.read_text(encoding="utf-8"))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(render_dashboard(data), encoding="utf-8")
        print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes)")

        if args.serve:
            # Bound to loopback on purpose. This renders real session ids,
            # project paths, and tool arguments; it is not something to expose
            # on a network interface by accident.
            import http.server
            import socketserver

            directory = str(args.out.parent.resolve())
            name = args.out.name

            class Handler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=directory, **kw)

                def log_message(self, *a):  # quiet
                    pass

            with socketserver.TCPServer(("127.0.0.1", args.serve), Handler) as httpd:
                print(f"serving http://127.0.0.1:{args.serve}/{name}  (ctrl-c to stop)")
                try:
                    httpd.serve_forever()
                except KeyboardInterrupt:
                    print("\nstopped")
        return 0

    if args.cmd == "guard":
        # Unlike stop-hook, this one CAN refuse. It still fails open on its own
        # internal errors: a guard that crashes the agent it protects is a
        # worse outage than the loop it was watching for.
        try:
            payload = json.load(sys.stdin)
            if not isinstance(payload, dict):
                raise ValueError("hook payload must be a JSON object")
        except Exception as exc:  # noqa: BLE001
            print(f"showwork guard: unreadable payload: {exc}", file=sys.stderr)
            return 0

        try:
            if args.event == "pre":
                decision = evaluate_pre_tool_use(
                    payload, RiskPolicy(behavior=args.behavior)
                )
                print(render_pre_tool_use(decision))
                return 0

            state_path = Path(args.state)
            window = _load_guard_window(state_path)
            detector = StuckDetector(repeat_threshold=args.repeat_threshold)
            call = call_from_payload(payload)
            verdict = detector.observe_all(
                [ToolCall(**item) for item in window] + [call]
            )
            _save_guard_window(state_path, window, call, verdict.stuck)
            print(render_post_tool_use(verdict))
            # Exit 2 halts the agentic loop before the next model call.
            return 2 if verdict.stuck else 0
        except Exception as exc:  # noqa: BLE001
            print(f"showwork guard: {exc}", file=sys.stderr)
            return 0

    if args.cmd == "init":
        selected = args.cursor or args.claude or args.ci or args.codex
        if args.commit_stamp:
            print(configure_stamp(root, preview=args.preview, uninstall=args.uninstall))
            if not selected:
                return 0
        operation = uninstall_project if args.uninstall else init_project
        options = {"preview": args.preview}
        if not args.uninstall:
            options["force"] = args.force
        notes = operation(
            root,
            cursor=args.cursor or not selected,
            claude=args.claude or not selected,
            ci=args.ci or not selected,
            codex=args.codex,
            **options,
        )
        for note in notes:
            print(note)
        if not args.uninstall:
            if any(note.startswith("default contract:") for note in notes):
                print("Next: start a session and close with finish --status ok.")
            else:
                print("Next: declare requirements before claims, then close with finish --status ok.")
            print("Native hook trust remains the host user's decision; preview does not activate hooks.")
        return 0

    return 2  # unreachable


def _load_guard_window(path: Path, limit: int = 24) -> list[dict]:
    """Read the rolling tool-call window.

    A PostToolUse hook is a fresh process per call, so the window has to live on
    disk or every call looks like the first one. Any read failure yields an
    empty window: the guard then under-detects for a few calls, which is the
    safe direction to fail.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        calls = data.get("calls", [])
        if not isinstance(calls, list):
            return []
        return [c for c in calls if isinstance(c, dict)][-limit:]
    except (OSError, ValueError, TypeError):
        return []


def _save_guard_window(
    path: Path, window: list[dict], call: ToolCall, tripped: bool, limit: int = 24
) -> None:
    """Persist the window. Clears once tripped so a killed run starts clean."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        calls = [] if tripped else (window + [
            {
                "tool_name": call.tool_name,
                "tool_input": call.tool_input,
                "mutated": call.mutated,
            }
        ])[-limit:]
        path.write_text(json.dumps({"calls": calls}), encoding="utf-8")
    except (OSError, TypeError, ValueError):
        # Losing the window degrades detection; it must never break the agent.
        pass


if __name__ == "__main__":
    raise SystemExit(main())
