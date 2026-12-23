"""CL-926: after a `git pull` in an installation: which version is installed, and its files back.

A pull changes `source/` before the installer runs: new start code and plugins beside the old
program and web app. `put_back` makes the installed version whole again, before anything is built.
The pulled version stays in Git (`refs/crewhub/pulled`), so a later run still knows what to build.
What stood there and is not a part of the new one gets a name of its own: Git never cleans it up.

A change of a person is what differs from the installed AND from the pulled version, a removed file
too, what is only staged, and what they committed themselves. With one, nothing happens unless they
said so; then their files are copied aside first. Files
that Git does not know, such as an own plugin, are never looked at or touched.

After a kill or a power cut at any moment every file is that of the one or of the other version, and
the next run goes on. The caller holds the installer's lock (source_files.py).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from source_errors import COMMIT, LAUNCHER_END, Refused, installed_commit
from source_files import write_whole
from source_versions import all_to_disk

PULLED = "refs/crewhub/pulled"
KEPT = "refs/crewhub/kept/"
ASIDE = "my-changes-"
PACKAGE = "services/api/src/crewhub_loops"
OTHER = "not an ordinary file"  # a link, a folder, or behind a link: never written, never removed
BUSY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
SHOWN = 20
Tree = dict[str, tuple[bool, str]]  # path -> (a program, Git's number of its content)


def git(clone: Path, *args: str, text: str | None = None) -> bytes:
    """Git's answer, or Refused with what it said. No hook of a person runs, and never a repository
    above the installation."""
    where = [f"--git-dir={git_folder(clone)}", f"--work-tree={clone}"]
    done = subprocess.run(
        ["git", "-C", str(clone), *where, "-c", "core.hooksPath=/dev/null", *args],
        input=None if text is None else os.fsencode(text),
        capture_output=True,
        check=False,
    )
    if done.returncode:
        said = done.stderr.decode(errors="replace").strip()
        raise Refused(f"git {args[0]} failed in {clone}: {said}")
    return done.stdout


def git_folder(clone: Path) -> Path:
    """An older version in `versions/` has another name for it, so that nobody pulls there."""
    before = clone / ".git-before"
    return before if before.is_dir() else clone / ".git"


def tree(clone: Path, commit: str, folder: str = "") -> Tree:
    out: Tree = {}
    listed = git(clone, "ls-tree", "-r", "-z", "--full-tree", commit, *([folder] if folder else []))
    for line in filter(None, listed.split(b"\0")):
        about, _, path = line.partition(b"\t")
        mode, _, number = about.decode().split()
        out[os.fsdecode(path)] = (mode == "100755", number if mode[:3] == "100" else OTHER)
    return out


def installed(root: Path) -> tuple[str | None, str]:
    """(the commit that is installed, "") or (None, why nobody can tell). Never a guess."""
    clone = root / "source"
    try:
        launcher = (root / "crewhub").read_text(encoding="utf-8")
    except (OSError, ValueError):
        launcher = ""
    if LAUNCHER_END not in launcher:
        return None, "the start command is missing or damaged"
    line = re.search(r"^# installed: (.*)$", launcher, re.MULTILINE)
    if line is None:
        return _by_package(root)
    if not COMMIT.fullmatch(line[1]):
        return None, "an earlier update was cut off, so the program can be half changed"
    if installed_commit(root) not in (None, line[1]):
        return None, "the start command and the program name different versions"
    if not _known(clone, line[1]):
        return None, "Git does not have the installed version any more"
    return line[1], ""


def _by_package(root: Path) -> tuple[str | None, str]:
    """An installer from before that line. The installed package holds the same files as the commit
    it was built from, so it is compared with every commit this folder has stood on."""
    found = list((root / "source/services/api/.venv/lib").glob("python3.*/site-packages/crewhub_loops"))
    if len(found) != 1 or found[0].is_symlink():
        return None, "the installed program cannot be read"
    have = {}
    for folder, folders, files in os.walk(found[0]):
        folders[:] = [f for f in folders if f != "__pycache__"]
        for name in files:
            path = Path(folder, name)
            data = path.read_bytes()
            number = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False)
            have[f"{PACKAGE}/{path.relative_to(found[0]).as_posix()}"] = number.hexdigest()
    clone = root / "source"
    stood = dict.fromkeys(git(clone, "reflog", "--format=%H", "HEAD").decode().split())
    same = [
        commit
        for commit in stood
        if _known(clone, commit)
        and {path: number for path, (_, number) in tree(clone, commit, PACKAGE).items()} == have
    ]
    if len(same) == 1:
        return same[0], ""
    many = "more than one version" if same else "no version"
    return None, f"{many} fits the installed program"


def _known(clone: Path, commit: str) -> bool:
    try:
        git(clone, "cat-file", "-e", f"{commit}^{{commit}}")
    except Refused:
        return False
    return True


def present(clone: Path, paths: list[str]) -> dict[str, str | None]:
    """What is there now per path: Git's number of its content, None for nothing, or OTHER."""
    real: dict[Path, bool] = {clone: True}

    def folder(path: Path) -> bool:
        """A real folder all the way, or nothing yet; False behind a link."""
        if path not in real:
            real[path] = folder(path.parent) and not path.is_symlink()
        return real[path]

    known = set(paths)
    folders = {str(parent) for path in paths for parent in PurePosixPath(path).parents}

    def ours(path: str) -> bool:
        """A folder in one version and a file in the other, with nothing of a person in it."""
        inside = (p for p in (clone / path).rglob("*") if not p.is_dir() or p.is_symlink())
        return path in folders and all(p.relative_to(clone).as_posix() in known for p in inside)

    out: dict[str, str | None] = {}
    for path in paths:
        try:
            mode = (clone / path).lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            out[path] = None if folder((clone / path).parent) else OTHER
            continue
        if stat.S_ISDIR(mode) and folder(clone / path) and ours(path):
            out[path] = None
            continue
        out[path] = "" if stat.S_ISREG(mode) and folder((clone / path).parent) else OTHER
    ask = [path for path, found in out.items() if found == "" and "\n" not in path]
    # By name, so that line ends a person's Git changes at a checkout count as the same.
    numbers = git(clone, "hash-object", "--stdin-paths", text="".join(f"{p}\n" for p in ask))
    # (No `strict`: the Python of a Mac does not know it.)
    out.update(zip(ask, numbers.decode().split()))
    return {path: found or (None if found is None else OTHER) for path, found in out.items()}


def own_changes(clone: Path, old: Tree, new: Tree, now: dict[str, str | None]) -> list[str]:
    """What is neither that of the installed nor that of the pulled version."""
    return [p for p in sorted(now) if now[p] not in (old.get(p, (0, None))[1], new.get(p, (0, None))[1])]


def own_commits(clone: Path, commit: str | None, pulled: str) -> tuple[list[str], set[str]]:
    """The commits in `pulled` that the installed version does not have and that did not come from
    the origin, and every file they change. A pinned download has no branch of the origin: there
    Git's own note of the last download says where it came from."""
    known = ["--remotes=origin", *([commit] if commit else []), *downloaded(clone)]
    these = [pulled, "--not", *known]
    commits = git(clone, "rev-list", *these).decode().split()
    if not commits:
        return [], set()
    names = git(clone, "log", "-z", "--format=", "--name-only", "--no-renames", "-c", "--min-parents=1", *these)
    files = {os.fsdecode(n.strip(b"\n")) for n in names.split(b"\0") if n.strip(b"\n")}
    # One with nothing before it holds every file: theirs is what differs from the nearest of ours.
    base = [tree(clone, number) for number in dict.fromkeys(known) if not number.startswith("--")]
    for number in git(clone, "rev-list", "--max-parents=0", *these).decode().split():
        own = tree(clone, number)
        differ = [{p for p in own.keys() | b.keys() if own.get(p) != b.get(p)} for b in base]
        files |= min(differ, key=len, default=set(own))
    return commits, files


def downloaded(clone: Path) -> list[str]:
    """The commits that Git itself notes as the end of a download from the origin."""
    origin = git(clone, "remote", "get-url", "origin").decode().strip().removesuffix(".git")
    known: list[str] = []
    # A download of one commit has nothing before it, and Git notes that in `shallow`. A commit of a
    # person has something before it, or, amended, nothing: but then it is not in there.
    with contextlib.suppress(FileNotFoundError):
        cut = (git_folder(clone) / "shallow").read_text(encoding="ascii").split()
        known += [number for number in cut if _known(clone, number)]
    try:
        for line in (git_folder(clone) / "FETCH_HEAD").read_text(encoding="utf-8").splitlines():
            number, _, about = line.partition("\t")
            if about.split(" of ")[-1].strip().removesuffix(".git") == origin and _known(clone, number):
                known.append(number)
    except (OSError, ValueError):
        pass  # nothing was ever fetched
    return known


def unnamed_commits(clone: Path, names: list[str]) -> list[str]:
    """Every commit in Git's store that neither one of `names` nor the origin leads to: made on no
    branch, or on one that is gone. Git's notes (the reflog) name most of them, not all."""
    listed = git(clone, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)")
    all_of_them = [line[7:] for line in listed.decode().splitlines() if line.startswith("commit ")]
    theirs = git(clone, "for-each-ref", "--format=%(objectname)", "refs/remotes/origin").decode().split()
    known = [*theirs, *downloaded(clone), *names]
    asked = "".join(f"{line}\n" for line in [*all_of_them, *(f"^{number}" for number in known)])
    return git(clone, "rev-list", "--stdin", text=asked).decode().split()


def staged(clone: Path, old: Tree, new: Tree, now: dict[str, str | None]) -> dict[str, str]:
    """What stands only in Git's index: path -> number. Taking the index back would lose its name."""
    index = {}
    for line in filter(None, git(clone, "ls-files", "--stage", "-z").split(b"\0")):
        about, _, path = line.partition(b"\t")
        _, number, stage = about.decode().split()
        if stage != "0":
            raise Refused(f"Git has an unfinished merge in {clone}; finish that first")
        index[os.fsdecode(path)] = number
    odd = {
        p: n for p, n in index.items() if n not in (old.get(p, (0, ""))[1], new.get(p, (0, ""))[1])
    }
    there = now | present(clone, sorted(odd.keys() - now.keys()))
    return {p: n for p, n in sorted(odd.items()) if there[p] != n}


def put_back(root: Path, commit: str, *, aside: bool = False) -> list[Path]:
    """`source/` becomes the installed `commit` again. `aside`: the person said that their changes
    may be copied to a folder beside it. A refusal changes nothing. It returns every such folder
    that stands there, also of an earlier run: one that was cut off could not say it."""
    clone = root / "source"
    pulled = git(clone, "rev-parse", "--verify", "HEAD").decode().strip()
    if pulled == commit:
        return kept_aside(root)  # nobody pulled, or an earlier run was already here
    busy = [name for name in BUSY if (git_folder(clone) / name).exists()]
    if busy:
        raise Refused(f"Git is in the middle of something in {clone} ({busy[0]}); finish that first")
    old, new = tree(clone, commit), tree(clone, pulled)
    now = present(clone, sorted({*old, *new}))
    commits, theirs = own_commits(clone, commit, pulled)
    lost = {p for p in theirs & now.keys() if old.get(p) != new.get(p)}
    own = sorted({*own_changes(clone, old, new, now), *lost})
    index = staged(clone, old, new, now)
    odd = [p for p in own if now[p] == OTHER] + [p for p, (_, n) in old.items() if n == OTHER]
    if odd:
        raise Refused(f"these are not ordinary files; move them aside first:\n{_list(clone, odd)}")
    if (own or index) and not aside:
        yours = "".join(f"\n    commit {c[:12]}" for c in commits[:SHOWN]) if lost else ""
        raise Refused(
            "you changed, removed or committed files in the folder of CrewHub itself. Nothing was"
            f" changed. The update would replace them:\n{_list(clone, own, index)}{yours}\n"
            "To go on: add --replace-my-changes. A copy of yours is then kept"
        )
    if own or index:
        _copy_aside(root, commit, own, index)
    before = waiting(root)
    if before and before != pulled and not _holds(clone, pulled, before):
        git(clone, "update-ref", KEPT + before, before)
    git(clone, "update-ref", PULLED, pulled)
    # First what goes, so that a folder can take the place of a file and the other way round.
    for path in sorted(now):
        if path not in old:
            if now[path] is not None:
                (clone / path).unlink()
            _drop_empty(clone, (clone / path).parent)  # also what a run that was cut off left
    for path, (program, number) in sorted(old.items()):
        target = clone / path
        if now[path] != number:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Made inside `.git`, one fixed name: what a kill leaves there is written over.
            fresh = clone / ".git/crewhub-fresh"
            fresh.write_bytes(git(clone, "cat-file", "--filters", f"{commit}:{path}"))
            fresh.chmod(0o700 if program else 0o600)
            fresh.replace(target)
        elif program != bool(target.stat().st_mode & 0o100):
            target.chmod(0o700 if program else 0o600)
    there = present(clone, sorted(now))
    wrong = [p for p in there if there[p] != old.get(p, (0, None))[1]]
    if wrong:
        raise Refused(f"{clone} is not whole again; these files are not right:\n{_list(clone, wrong)}")
    # Last, Git itself: until here the next run does all of it again, also after a power cut.
    all_to_disk(clone)
    git(clone, "reset", "--quiet", "--mixed", commit)
    left = git(clone, "status", "--porcelain", "--untracked-files=no").decode(errors="replace")
    if left:
        raise Refused(f"{clone} is not whole again; Git names these files:\n{left}")
    return kept_aside(root)


def kept_aside(root: Path) -> list[Path]:
    return sorted(p for p in root.glob(f"{ASIDE}*") if p.is_dir() and not p.is_symlink())


def waiting(root: Path) -> str | None:
    """The version that was pulled and still has to be built."""
    try:
        return git(root / "source", "rev-parse", "--verify", "--quiet", PULLED).decode().strip()
    except Refused:
        return None


def _holds(clone: Path, commit: str, older: str) -> bool:
    """Whether `older` is a part of `commit`. Not certain counts as no."""
    try:
        git(clone, "merge-base", "--is-ancestor", older, commit)
    except Refused:
        return False
    return True


def _list(clone: Path, paths: list[str], index: Iterable[str] = ()) -> str:
    more = [f"    and {len(paths) - SHOWN} more"] if len(paths) > SHOWN else []
    gone = {p for p in paths if not os.path.lexists(clone / p)}
    lines = [f"    {p}{' (removed)' if p in gone else ''}" for p in paths[:SHOWN]] + more
    return "\n".join(lines + [f"    {p} (staged in Git)" for p in index])


def _copy_aside(root: Path, commit: str, own: list[str], index: dict[str, str]) -> None:
    """Whole copies, before anything is written. A folder of a run that was cut off stays."""
    clone = root / "source"
    folder = Path(tempfile.mkdtemp(prefix=f"{ASIDE}{commit[:8]}-", dir=root))
    removed = []
    for path in own:
        if os.path.lexists(clone / path):
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(clone / path, folder / path)
        else:
            removed.append(path)
    if removed:
        write_whole(folder / "REMOVED.txt", "\n".join(removed) + "\n")
    for path, number in index.items():
        target = folder / "STAGED" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git(clone, "cat-file", "blob", number))
    all_to_disk(folder)  # before the first of their files is replaced


def _drop_empty(clone: Path, folder: Path) -> None:
    while folder != clone:
        try:
            folder.rmdir()
        except OSError:
            return  # something of a person is in it
        folder = folder.parent
