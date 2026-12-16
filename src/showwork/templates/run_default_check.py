"""Run the test command that showwork recorded for this session.

Command checks can only invoke ``python <script under the project root>``.
This script is that script. ``start`` copies the command from
``.showwork/contract.json`` into the session's hash-chained ``tests``
requirement and passes it here as arguments. This script runs it as an argv
list (no shell) in the current directory, which showwork sets to the project
root, and never reads the contract. showwork refuses a close when this file
differs from its packaged template, is reached through a link, or is given a
command other than the session's bound one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PYTHON_NAMES = {"python", "python3", "python.exe"}


def _inside(path: Path, root: Path) -> bool:
    """True when a path lies in the project, or a link leads into it.

    A link inside the project can lead outside it, so its place counts, not
    only its target: compare the absolute path and each of its parents with
    the root. samefile also matches 8.3 short names and a different case.
    """
    absolute = Path(os.path.abspath(path))
    for place in (absolute, *absolute.parents):
        try:
            if os.path.samefile(place, root):
                return True
        except OSError:
            continue
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _file_names(program: str) -> list[str]:
    """On Windows, npm is npm.cmd and go is go.exe: try each PATHEXT suffix."""
    if os.name != "nt":
        return [program]
    suffixes = [s for s in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if s]
    if any(program.lower().endswith(suffix.lower()) for suffix in suffixes):
        return [program]
    return [program + suffix for suffix in suffixes]


def find_program(program: str, root: Path) -> str | None:
    """Find a program on PATH, never inside the project.

    shutil.which looks in the current directory first on Windows, and the
    current directory is the project root, so a new npm.cmd there replaced
    the real npm. Search only absolute PATH entries outside the project.
    Never search an entry that lies in the project, such as an activated
    .venv, even when a link there leads outside it, and skip any match that
    resolves inside the project.
    """
    if os.path.dirname(program):
        candidate = Path(program)
        if candidate.is_absolute() and candidate.is_file() and not _inside(candidate, root):
            return str(candidate)
        return None
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry) or _inside(Path(entry), root):
            continue
        for name in _file_names(program):
            candidate = Path(entry) / name
            if (candidate.is_file() and os.access(candidate, os.X_OK)
                    and not _inside(candidate, root)):
                return str(candidate)
    return None


def resolve(argv: list[str], root: Path | None = None) -> list[str] | None:
    """Use this interpreter for python; find other programs outside the project."""
    if Path(argv[0]).name.lower() in PYTHON_NAMES:
        return [sys.executable, *argv[1:]]
    found = find_program(argv[0], (root or Path.cwd()).resolve())
    if found is None:
        return None
    return [found, *argv[1:]]


def main(args: list[str]) -> int:
    if not args:
        print("showwork default check: no test command given; "
              "re-run showwork init --force and start a new session",
              file=sys.stderr)
        return 2
    argv = resolve(args, Path.cwd())
    if argv is None:
        print(f"showwork default check: {args[0]} not found on PATH outside the project",
              file=sys.stderr)
        return 127
    try:
        result = subprocess.run(argv)
    except OSError as exc:
        print(f"showwork default check: {exc}", file=sys.stderr)
        return 2
    return int(result.returncode)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
