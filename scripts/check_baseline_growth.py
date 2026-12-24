#!/usr/bin/env python3
"""CL-853 B1: the write baselines can only SHRINK.

`scripts/write-uncovered-baseline.txt` (groups that still write a governed table outside an
authorized scope), `scripts/write-pending-baseline.txt` (writers not yet inventoried) and
`scripts/write-journal-off-tests.txt` (tests that switch the journal off on purpose),
`scripts/write-not-exercised-baseline.txt` (governed write sites no test run reaches, CL-853 B2b) and
`scripts/write-generic-executors.txt` (the pinned list of functions that run text that is data) and
`scripts/write-table-words.txt` (one word per table the write journal does not govern yet) are
safety nets a slice only ever removes lines from. A line ADDED against the merge base of origin/develop and
HEAD fails this check, whatever its reason says, and there is no trailer or marker a PR can add to
get around it: the PR that adds a line is the PR that would write the exception.

The ONE skip is the file named by CHL_BASELINE_ADDITIONS_WORDED_FILE. Only the merge tool's
`--check-merged` sets it, after it found the coordinator's word naming those lines literally, and
it writes the file itself from that word (never from a file of the PR). When it is set the file
must be a readable plain file (else this check FAILS, never skips) and every added non-blank line
must appear in it as a whole line; a line that does not is refused. Added = a `+` line inside a
hunk of `git diff --no-renames --unified=0 <base> HEAD -- <the fixed files>` (base: the merge base of
origin/develop and HEAD; in the merge tool's local merge commit, which the tool vouches for with the file `<worded file>.base`, HEAD^1, develop's side); blank lines and
removed lines need nothing. FILES includes the list of non-additive migration exceptions.

WITHOUT that file an added line cannot be judged here: the check names the lines and ends with exit 3 (not judged, never 0), and
check.sh says that the step did not run and that the whole check is not green. The check before a merge always sets the file, and then
a line without a word is refused with exit 1.

REQUIRED holds the lists that work the other way round (CL-916): what must STAY. A line may be added
without a word; a line REMOVED fails, unless the worded file holds `REMOVE <the line>` as a whole line. So a
word to remove can never be read as a word to add. A comment line needs nothing. Without the file: exit 3, as above.

Fail closed: when the merge base cannot be read (no origin/develop, a shallow clone without it) the
check fails and says what to fetch; it never guesses a base and never fetches by itself. The ONE
exception: GITHUB_ACTIONS=true with an unreadable base prints a NOTE and passes (CI has no base in a
one-commit checkout and can never hold the word); a readable base is checked in CI too.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys

MIGRATION_EXCEPTIONS = "scripts/migrations-not-additive.txt"
FILES = (
    "scripts/write-uncovered-baseline.txt",
    "scripts/write-pending-baseline.txt",
    "scripts/write-journal-off-tests.txt",
    "scripts/write-not-exercised-baseline.txt",
    "scripts/write-generic-executors.txt",
    "scripts/write-pending-writers.txt",
    "scripts/write-other-databases.txt",
    "scripts/write-scoped-writers.txt",
    "scripts/write-table-words.txt",
    "scripts/migrations-not-additive.txt",  # the merge tool reads FILES as string literals: the same text as MIGRATION_EXCEPTIONS
)
REQUIRED = ("scripts/write-reached-roads.txt",)  # the roads the test run must reach
WORD_ENV = "CHL_BASELINE_ADDITIONS_WORDED_FILE"
NOT_JUDGED = 3  # neither good nor refused
BLANK = " \t\r\v\f"  # POSIX [[:space:]]: the merge tool's shell reads the same set as blank
BASE_REF = "refs/remotes/origin/develop"  # never the short name: a local branch can shadow it


def added_lines(diff: str) -> list[str]:
    """The added non-blank lines of a `--unified=0` diff: `+` lines inside a hunk. Records are split
    on LF only, as git writes them: a CR or U+2028 pasted into a line stays inside its record."""
    added: list[str] = []
    in_hunk = False
    for line in diff.split("\n"):
        if line.startswith("@@"):
            in_hunk = True
        elif line.startswith("diff --git"):
            in_hunk = False
        elif in_hunk and line.startswith("+") and line[1:].strip(BLANK) != "":
            added.append(line[1:])
    return added


def removed_lines(diff: str) -> list[str]:
    """The lines a diff takes away, as `REMOVE <line>`. A line that only moved is not gone."""
    swapped = [
        {"-": "+", "+": "-"}.get(x[:1], x[:1]) + x[1:] if x[:1] in "+-" else x for x in diff.split("\n")
    ]
    stays = set(added_lines(diff))
    return [
        f"REMOVE {x}" for x in added_lines("\n".join(swapped)) if x not in stays and not x.startswith("#")
    ]


def refused(added: list[str], worded: set[str] | None) -> list[str]:
    """The added lines the check refuses: all of them, unless the coordinator's word named them."""
    return [line for line in added if worded is None or line not in worded]


def read_worded(path: str) -> set[str]:
    """The worded lines, one per line. A path that is not a readable plain file is an error."""
    info = os.stat(path)  # raises when it is missing
    if not stat.S_ISREG(info.st_mode):
        raise OSError("not a plain file")
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8")
    return set(text.split("\n")) - {""}  # LF only, as the merge tool's `grep -Fx` reads it


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the repository root
# git's own configuration must not change what the diff says. Every GIT_* variable of the caller is
# dropped (GIT_DIR, GIT_LITERAL_PATHSPECS, GIT_EXTERNAL_DIFF, GIT_CONFIG_COUNT...), so `-C ROOT`
# decides which repository this is; the config FILES stay readable (safe.directory may live in the
# global one) and the few settings that change a diff are forced with -c below.
FORCED_CONFIG = (
    "color.ui=never",
    "core.quotePath=false",
    "diff.relative=false",
    "diff.noprefix=false",
    "diff.mnemonicPrefix=false",
    "diff.wsErrorHighlight=none",
    "diff.suppressBlankEmpty=false",
    "diff.ignoreSubmodules=none",
)
DIFF_FLAGS = (
    "--no-color",
    "--text",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--unified=0",
    "--diff-algorithm=myers",
)


class BaseUnavailable(Exception):
    """The base revision does not exist here (no remote-tracking develop, no shared history)."""


class GitError(RuntimeError):
    def __init__(self, returncode: int, stderr: str) -> None:
        super().__init__(stderr or f"git exited {returncode}")
        self.returncode = returncode
        self.stderr = stderr


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_PAGER": "cat"}


def _git(*args: str) -> str:
    """git, run from the repository root whatever the caller's directory is, with the caller's
    GIT_* variables dropped. Output is read as BYTES and decoded as UTF-8 without any newline
    conversion (a pasted CR stays inside its record)."""
    config = [part for item in FORCED_CONFIG for part in ("-c", item)]
    done = subprocess.run(
        ["git", "-C", ROOT, *config, *args],
        capture_output=True,
        check=False,
        env=_env(),
    )
    if done.returncode != 0:
        raise GitError(done.returncode, done.stderr.decode("utf-8", errors="replace").strip())
    return done.stdout.decode("utf-8")  # strict: an undecodable diff fails the check


def _tool_base() -> str | None:
    """The develop parent the merge tool vouches for, or None. The tool's temporary merge commit is
    recognised by a FILE the tool creates next to the worded file, never by a marker a branch can
    set: `<worded file>.base`, a plain file, mode 0600, owned by this user, exactly one line
    `merge <sha40> develop <sha40>` and its LF (96 bytes), with HEAD the first sha and HEAD^1 the second."""
    worded = os.environ.get(WORD_ENV)
    if not worded:
        return None
    try:
        info = os.stat(worded + ".base", follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o777 != 0o600:
            return None
        if info.st_uid != os.getuid():
            return None
        with open(worded + ".base", encoding="utf-8", newline="") as handle:
            content = handle.read()
    except (OSError, UnicodeDecodeError):
        return None
    found = re.fullmatch(r"merge ([0-9a-f]{40}) develop ([0-9a-f]{40})\n", content)
    if found is None:
        return None
    merge, parent = found.groups()
    try:
        head = _git("rev-parse", "HEAD").strip()
        first = _git("rev-parse", "HEAD^1").strip()
    except RuntimeError:
        return None
    return parent if head == merge and first == parent else None


def _base() -> str:
    """The revision the baselines are compared with: the merge base of origin/develop and HEAD (a
    branch that merged develop into itself gets no other base), except in the merge tool's own
    temporary merge commit, which the tool vouches for with a file (`_tool_base`): then develop's
    side, so what counts is exactly what the PR adds."""
    vouched = _tool_base()
    if vouched is not None:
        return vouched
    try:
        _git("rev-parse", "--verify", "--quiet", f"{BASE_REF}^{{commit}}")
        return _git("merge-base", BASE_REF, "HEAD").strip()
    except GitError as error:
        if error.returncode == 1 and not error.stderr:  # the ref is absent / no shared history
            raise BaseUnavailable(str(error)) from error
        raise  # any other git error is a failure, in CI too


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
    except BaseUnavailable:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # CI can never hold the coordinator's word, and a one-commit checkout has no base: the
            # check is enforced locally and by the merge tool. NARROW: only here, only when the
            # base is really unavailable; a readable base is checked in CI too.
            print(f"NOTE: no merge base of {BASE_REF} in this CI checkout: not checked here")
            return 0
        print(
            f"FAIL: the merge base of {BASE_REF} and HEAD cannot be read (a missing ref, a shallow "
            "clone): fetch it (git fetch origin develop, with enough history for the merge base) "
            "and run again. This check never guesses a base."
        )
        return 1
    except (RuntimeError, UnicodeDecodeError) as error:
        print(f"FAIL: the base cannot be established: {error}")
        return 1
    try:
        diff, kept = (
            _git("diff", *DIFF_FLAGS, base, "HEAD", "--", *(f":(top,literal){f}" for f in files))
            for files in (FILES, REQUIRED)
        )
    except (RuntimeError, UnicodeDecodeError) as error:  # every diff failure fails, in CI too
        print(f"FAIL: the diff of the baseline files against {base[:12]} failed: {error}")
        return 1
    bad = refused(added_lines(diff), worded)
    gone = refused(removed_lines(kept), worded)
    if not bad and not gone:
        print(f"baselines: no added line against {base[:12]} ({len(FILES)} files)")
        print(f"lists that must stay: no line removed without a word ({len(REQUIRED)} file)")
        return 0
    if worded is None:
        print(
            f"NOT JUDGED: {len(bad)} baseline line(s) added and {len(gone)} line(s) removed from a list "
            f"that must stay, against {base[:12]}, and {WORD_ENV} is not set: only the coordinator's "
            "word, naming each line literally, allows them."
        )
    else:
        if bad:
            print(
                f"FAIL: {len(bad)} baseline line(s) added against {base[:12]}: the baselines only shrink. "
                "A line may be added only with the coordinator's word naming it literally."
            )
        if gone:
            print(
                f"FAIL: {len(gone)} line(s) removed against {base[:12]} from a list that must stay. "
                "A line may be removed only with the coordinator's word naming it literally."
            )
    for line in bad[:20]:
        print(f"  + {line[:160]}")
    for line in gone[:20]:
        print(f"  - {line[:160]}")
    return NOT_JUDGED if worded is None else 1


if __name__ == "__main__":
    sys.exit(main())
