"""Opt-in Git commit stamps. Install two self-contained, advisory message hooks.

Only finish knows both the verified worktree and the IDs of failed checks.
Keep one disposable observation in the clone, outside the portable ledger.
The hook compares it to Git's actual index without running any checks.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from ._commit_hook import (
    CACHE, DRAFT, HOOKS, OWNER, RECEIPTS, _blob, _git, _installed, _receipt_names, _replace, _tree,
)


def _script() -> bytes:
    # Freeze the installed hooks. A later checkout must not supply Python code.
    python = shlex.quote(Path(sys.executable).as_posix())
    source = Path(__file__).with_name("_commit_hook.py").read_text(encoding="utf-8")
    return (f'#!/bin/sh\n# showwork commit stamp\n{python} -I - "$0" "$PPID" "$@" <<\'SHOWWORK_HOOK\'\n'
            f'{source}\nSHOWWORK_HOOK\nexit 0\n').encode()


def _install(root: Path) -> None:
    script = _script()
    made = []
    try:
        for name in (*HOOKS, OWNER):
            path = root / name
            with path.open("xb") as stream:
                made.append((path, os.fstat(stream.fileno())))
                stream.write(script if name in HOOKS else hashlib.sha256(script).hexdigest().encode())
        for name in HOOKS:
            (root / name).chmod(0o755)
    except OSError:
        # Keep any file a concurrent installer put in the same place.
        for path, created in made:
            if path.exists() and os.path.samestat(path.lstat(), created):
                path.unlink()
        raise


def configure(root: Path, *, preview: bool, uninstall: bool) -> str:
    root = root.resolve()
    hooks = ", ".join(HOOKS)
    if not (root / ".git").is_dir() or any((root / p).resolve() != root / p for p in HOOKS):
        return f"skip {hooks} (requires a regular clone and local hooks directory)"
    try:
        location = _git(root, "rev-parse", "--git-path", "hooks/commit-msg")
        if root / os.fsdecode(location.rstrip(b"\r\n")) != root / HOOKS[-1]:
            return f"skip {hooks} (custom hooks path)"
        state = (OWNER, CACHE, DRAFT)
        if uninstall:
            if not _installed(root):
                return f"keep {hooks} (missing or edited)"
            if not preview:
                for name in (*HOOKS, *state):
                    (root / name).unlink(missing_ok=True)
            return f"{'would remove' if preview else 'remove'} {hooks}"
        if any(os.path.lexists(root / name) for name in (*HOOKS, *state)):
            return f"skip {hooks} (existing hook or stamp state)"
        if not preview:
            (root / HOOKS[0]).parent.mkdir(exist_ok=True)
            _install(root)
        return f"{'would write' if preview else 'write'} {hooks}"
    except (OSError, subprocess.SubprocessError) as exc:
        return f"could not configure {hooks}: {exc}"


def _worktree(root: Path) -> dict[str, str]:
    algorithm = _git(root, "rev-parse", "--show-object-format").decode().strip()
    paths = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    files = {}
    for raw in paths.split(b"\0"):
        if raw:
            name = os.fsdecode(raw)
            try:
                files[name] = _blob(root / name, algorithm)
            except FileNotFoundError:
                continue  # Tracked deletion, possibly staged only after finish.
    return files


def begin_stamp(root: Path) -> str | None:
    try:
        root = root.resolve()
        if not _installed(root):
            return None
        (root / CACHE).unlink(missing_ok=True)
        return _tree(root, _worktree(root))
    except Exception:  # Advisory only, even when Git or the checkout is unreadable.
        return None


def save_stamp(root: Path, before: str | None, event: dict, state: dict | None) -> None:
    try:
        from .audit import audit_file
        from .ledger import line_hash, session_events_path

        root = root.resolve()
        installed = _installed(root)
        if not installed:
            return
        # Reserve this close before scanning the worktree. Overlapping
        # finishes never hold a lock while running tests. A late cache
        # write for an older head no longer matches the current marker.
        head = line_hash(json.dumps(event, ensure_ascii=False))
        _replace(root / OWNER, installed + b" " + head.encode())
        # A failed wrapped command can close before verification starts.
        # Its head still invalidates the previous result, even if a late
        # writer puts that previous result back in the cache.
        if before is None or state is None:
            return
        if event["event"] == "session.finish.refused":
            verdict = "REFUSED"
            failed = next((r["requirement_id"] for r in state["results"] if
                           r.get("requirement_id") and r["status"] in ("fail", "error")),
                          event["refuse_reason"])
            reason = f" ({failed} failed)"
        elif (event.get("status") == "ok" and event.get("completion_scope") == "outcome"
              and state["outcome"]["verdict"] == "VERIFIED"):
            verdict, reason = "PASS", ""
        else:
            return

        path = session_events_path(root, event["session"])
        audit = audit_file(path, strict=True)
        if audit["verdict"] != "GREEN" or audit["head"] != head:
            return
        files = _worktree(root)
        if _tree(root, files) != before:
            return
        receipts = {k: v for k, v in files.items() if k.startswith(RECEIPTS)}
        name = path.relative_to(root).as_posix()
        # A project may ignore .showwork/ and keep these files local.
        algorithm = _git(root, "rev-parse", "--show-object-format").decode().strip()
        for rel in _receipt_names(name):
            if rel not in receipts and (root / rel).is_file():
                receipts[rel] = _blob(root / rel, algorithm)
        if name not in receipts:
            return
        total = sum(row["status"] != "skipped" for row in state["results"])
        text = f"{verdict} {state['passed']}/{total} checks{reason}, receipt {head[:12]}"
        result = {"tree": before, "receipts": receipts, "session": name, "text": text, "head": head}
        _replace(root / CACHE, json.dumps(result).encode())
    except Exception:  # A stamp must never change a finish verdict.
        return
