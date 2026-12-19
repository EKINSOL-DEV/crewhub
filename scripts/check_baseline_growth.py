#!/usr/bin/env python3
"""CL-853 B1: the write baselines can only SHRINK.

`scripts/write-uncovered-baseline.txt` (groups that still write a governed table outside an
authorized scope), `scripts/write-pending-baseline.txt` (writers not yet inventoried) and
`scripts/write-journal-off-tests.txt` (tests that switch the journal off on purpose) are safety nets
a slice only ever removes lines from. A line ADDED against the merge base of origin/develop and
HEAD fails this check, whatever its reason says, and there is no trailer or marker a PR can add to
get around it: the PR that adds a line is the PR that would write the exception.

The ONE skip is the file named by CHL_BASELINE_ADDITIONS_WORDED_FILE. Only the merge tool's
`--check-merged` sets it, after it found the coordinator's word naming those lines literally, and
it writes the file itself from that word (never from a file of the PR). When it is set the file
must be a readable plain file (else this check FAILS, never skips) and every added non-blank line
must appear in it as a whole line; a line that does not is refused. Added = a `+` line inside a
hunk of `git diff --no-renames --unified=0 <base> HEAD -- <the three files>` (base: the merge base of
origin/develop and HEAD; in the merge tool's local merge commit, HEAD^1, develop's side); blank lines and
removed lines need nothing. The baselines are read from these three fixed paths only.

Fail closed: when the merge base cannot be read (no origin/develop, a shallow clone without it) the
check fails and says what to fetch; it never guesses a base and never fetches by itself. The ONE
exception: GITHUB_ACTIONS=true with an unreadable base prints a NOTE and passes (CI has no base in a
one-commit checkout and can never hold the word); a readable base is checked in CI too.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys

FILES = (
    "scripts/write-uncovered-baseline.txt",
    "scripts/write-pending-baseline.txt",
    "scripts/write-journal-off-tests.txt",
)
WORD_ENV = "CHL_BASELINE_ADDITIONS_WORDED_FILE"
BASE_REF = "origin/develop"


def added_lines(diff: str) -> list[str]:
    """The added non-blank lines of a `--unified=0` diff: `+` lines inside a hunk."""
    added: list[str] = []
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("@@"):
            in_hunk = True
        elif line.startswith("diff --git"):
            in_hunk = False
        elif in_hunk and line.startswith("+") and line[1:].strip():
            added.append(line[1:])
    return added


def refused(added: list[str], worded: set[str] | None) -> list[str]:
    """The added lines the check refuses: all of them, unless the coordinator's word named them."""
    return [line for line in added if worded is None or line not in worded]


def read_worded(path: str) -> set[str]:
    """The worded lines, one per line. A path that is not a readable plain file is an error."""
    info = os.stat(path)  # raises when it is missing
    if not stat.S_ISREG(info.st_mode):
        raise OSError("not a plain file")
    with open(path, encoding="utf-8") as handle:
        return {line.rstrip("\n") for line in handle}


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout


def _base() -> str:
    """The revision the baselines are compared with. In the merge tool's throwaway worktree HEAD is
    a local merge commit (HEAD^1 = develop, HEAD^2 = the PR head): develop's side, so what counts
    is exactly what the PR adds to develop. In an ordinary run: the merge base of origin/develop
    and HEAD."""
    try:
        _git("rev-parse", "--verify", "--quiet", "HEAD^2")
    except RuntimeError:
        return _git("merge-base", BASE_REF, "HEAD").strip()
    return _git("rev-parse", "HEAD^1").strip()


def main() -> int:
    worded: set[str] | None = None
    path = os.environ.get(WORD_ENV)
    if path is not None:
        try:
            worded = read_worded(path)
        except (OSError, UnicodeDecodeError):
            print(f"FAIL: {WORD_ENV} is set but is not a readable plain file (never a skip)")
            return 1
    try:
        base = _base()
        diff = _git("diff", "--no-renames", "--unified=0", base, "HEAD", "--", *FILES)
    except RuntimeError:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # CI can never hold the coordinator's word, and a one-commit checkout has no base: the
            # check is enforced locally and by the merge tool. NARROW: only here, only when the
            # base is really unreadable; a readable base is checked in CI too.
            print(f"NOTE: no merge base of {BASE_REF} in this CI checkout: not checked here")
            return 0
        print(
            f"FAIL: the merge base of {BASE_REF} and HEAD cannot be read (a missing ref, a shallow "
            f"clone): fetch it (git fetch origin develop, with enough history for the merge base) "
            "and run again. This check never guesses a base."
        )
        return 1
    bad = refused(added_lines(diff), worded)
    if not bad:
        print(f"baselines: no added line against {base[:12]} ({len(FILES)} files)")
        return 0
    print(
        f"FAIL: {len(bad)} baseline line(s) added against {base[:12]}: the baselines only shrink. "
        "A line may be added only with the coordinator's word naming it literally."
    )
    for line in bad[:20]:
        print(f"  + {line[:160]}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
