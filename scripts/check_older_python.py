#!/usr/bin/env python3
"""The files that another Python reads than the release's own (on a Mac that is 3.9): do they use only what it has?

    cd services/api && uv run python ../../scripts/check_older_python.py

The list is the one of services/api/tests/test_older_python.py. Two tools look, and neither needs an older Python:
  ruff, as 3.9: a type that 3.9 works out at once and cannot (FA102), and grammar that is newer;
  mypy, as 3.10, the oldest it accepts: a module or a name that came later, such as sqlite3.SQLITE_BUSY (3.11).
Not seen: a name that came in 3.10 itself, and what only shows when it runs. A real 3.9 stays by hand, before a release.

Exit 1 for each find, and also when a tool does not start, answers in another form, or does not find what is wrong in
a small file made for it: a tool that says nothing is no proof. The other words of mypy are not counted here."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "services" / "api"
LATER = {"attr-defined", "import-not-found", "name-defined"}  # mypy's codes for what does not exist
WRONG = """import sqlite3
import tomllib
def typed(a: str | None) -> int:
    return sqlite3.SQLITE_BUSY
def bare():
    return sqlite3.SQLITE_LOCKED
"""
RUFF_FINDS, MYPY_FINDS = [3], [2, 4, 6]  # the lines of WRONG


def ruff(files: list[str]) -> list[tuple[str, int, str]]:
    options = ["--isolated", "--no-cache", "--ignore-noqa", "--target-version", "py39", "--select", "FA102"]
    done = _ask(["ruff", "check", *options, "--output-format", "json", *files])
    return [(one["filename"], one["location"]["row"], one["message"]) for one in json.loads(done)]


def mypy(files: list[str]) -> list[tuple[str, int, str]]:
    options = ["--python-version", "3.10", "--config-file=", "--cache-dir", os.devnull, "--follow-imports=silent"]
    options += ["--explicit-package-bases", "--check-untyped-defs", "--output", "json"]
    found = [json.loads(line) for line in _ask(["mypy", *options, *files]).splitlines()]
    return [(one["file"], one["line"], one["message"]) for one in found if one["code"] in LATER]


def _ask(argv: list[str]) -> str:
    env = {**os.environ, "MYPYPATH": f"{ROOT / 'clients'}{os.pathsep}{API / 'src'}"}
    done = subprocess.run([sys.executable, "-m", *argv], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    if done.returncode not in (0, 1):  # 1: it found something
        raise ValueError((done.stderr or done.stdout).strip()[-300:] or f"it ended with {done.returncode}")
    return done.stdout


def look(name: str, tool, files: list[str], wrong: str, expected: list[int]) -> list[str]:  # noqa: ANN001
    try:
        found = tool([*files, wrong])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"{name} did not look: {type(exc).__name__}: {exc}"]
    seen = sorted({line for path, line, _said in found if Path(path).name == Path(wrong).name})
    if seen != expected:
        return [f"{name} did not find what is wrong in the file made for it: lines {expected}, found {seen}"]
    return [f"{name}: {os.path.relpath(ROOT / path, ROOT)}:{line}: {said}" for path, line, said in found if Path(path).name != Path(wrong).name]


def main() -> int:
    sys.path[:0] = [str(API / "tests"), str(ROOT / "clients")]
    from test_older_python import FILES  # noqa: PLC0415 - one list, that of the test

    files = [str(path) for path in FILES]
    if not files or not all(path.is_file() for path in FILES):
        print("the list of files is empty, or one of them is not there")
        return 1
    with tempfile.TemporaryDirectory() as folder:
        wrong = Path(folder) / "wrong_for_an_older_python.py"
        wrong.write_text(WRONG)
        problems = look("ruff", ruff, files, str(wrong), RUFF_FINDS) + look("mypy", mypy, files, str(wrong), MYPY_FINDS)
    print("\n".join(problems) or f"{len(files)} files use nothing that came after Python 3.9, as far as ruff and mypy see")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
