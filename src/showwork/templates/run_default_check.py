"""Run the test command that showwork recorded for this session.

Command checks can only invoke ``python <script under the project root>``.
This script is that script. ``start`` copies the command from
``.showwork/contract.json`` into the session's hash-chained ``tests``
requirement and passes it here as arguments. This script runs it as an argv
list (no shell) and never reads the contract, so an edit to the contract
after ``start`` cannot change the check. showwork refuses a close when this
file differs from its packaged template.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON_NAMES = {"python", "python3", "python.exe"}


def resolve(argv: list[str]) -> list[str] | None:
    """Use this interpreter for python; find other programs on PATH.

    On Windows, ``npm`` is ``npm.cmd``. subprocess.run(["npm", ...]) does not
    find it, so look the program up with shutil.which first.
    """
    if Path(argv[0]).name.lower() in PYTHON_NAMES:
        return [sys.executable, *argv[1:]]
    found = shutil.which(argv[0])
    if found is None:
        return None
    return [found, *argv[1:]]


def main(args: list[str]) -> int:
    if not args:
        print("showwork default check: no test command given; "
              "re-run showwork init --force and start a new session",
              file=sys.stderr)
        return 2
    argv = resolve(args)
    if argv is None:
        print(f"showwork default check: command not found: {args[0]}", file=sys.stderr)
        return 127
    try:
        result = subprocess.run(argv, cwd=str(ROOT))
    except OSError as exc:
        print(f"showwork default check: {exc}", file=sys.stderr)
        return 2
    return int(result.returncode)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
