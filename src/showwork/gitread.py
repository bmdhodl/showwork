"""Git reads that ignore replace refs.

`git replace` lets anyone who can write `.git` make one object ID read as
another object. A revision the verifier trusts (a `tests_intact` base, the
commit a lock or a session start recorded, a gate `--base`) must not move that
way, so every read of one goes through `git_argv` and `git_env`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git_argv(root: str | Path, *args: str, literal_pathspecs: bool = False) -> list[str]:
    argv = ["git", "--no-replace-objects"]
    if literal_pathspecs:
        argv.append("--literal-pathspecs")
    return [*argv, "-C", str(root), *args]


def git_env() -> dict[str, str]:
    return {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}


def head_commit(root: str | Path) -> str | None:
    """The full commit ID `HEAD` names, or None outside a repository with commits."""
    try:
        result = subprocess.run(git_argv(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
                                capture_output=True, text=True, timeout=15, env=git_env())
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None
