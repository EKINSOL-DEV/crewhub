"""CL-926: what in a version of a source installation is ours, and what is of a person.

A version that the installer made has a list of its files (`.crewhub-files`). The one from before
that has its Git folder, called `.git-before` once it stands in `versions/`. Nothing is changed here.
"""

from __future__ import annotations

import filecmp
import hashlib
import json
import os
import re
import stat
from pathlib import Path

from source_errors import Refused
from source_files import write_whole
from source_restore import git, git_folder, own_commits, present, tree, unnamed_commits
from source_versions import complete

FILES = ".crewhub-files"  # path -> SHA-1 of its content; "" for one that a person had changed
MADE = {"services/api/.venv", "apps/web/node_modules", "apps/web/dist"}  # by a build
NAME = re.compile(r"\d{8}-([0-9a-f]{8}|unknown)(-\d+)?", re.ASCII)  # source_update.py makes them
NAMED = ("refs/heads", "refs/tags", "refs/stash", "refs/crewhub")
NOTED = re.compile(r"[0-9a-f]{40,64} [0-9a-f]{40,64} ", re.ASCII)  # a line of a reflog
NOTES = {".git", ".git-before", ".crewhub-complete", FILES}


def list_files(version: Path, theirs: set[str]) -> None:
    """Right after unpacking, before anything of a person is copied in. `theirs`: files that they
    committed themselves. A plugin of which they made every file is theirs, and not on the list."""
    found = {p: "" if p in theirs else _sum(version / p) for p in _walk(version)}
    ours = {_plugin(p) for p in found if p not in theirs}
    found = {p: s for p, s in found.items() if _plugin(p) is None or _plugin(p) in ours}
    write_whole(version / FILES, json.dumps(found) + "\n")


def add_built(version: Path) -> None:
    """What the build itself wrote beside those: not of a person either."""
    found = _listed(version) or {}
    for path in _walk(version):
        if path not in found and not path.startswith("plugins/"):
            found[path] = _sum(version / path)
    write_whole(version / FILES, json.dumps(found) + "\n")


def ours(version: Path) -> bool:
    """The installer made this folder: its name and its mark say so. Never a guess."""
    marked = complete(version) is not None or (version / FILES).is_file()
    return bool(NAME.fullmatch(version.name)) and version.is_dir() and not version.is_symlink() and marked


def own_plugins(version: Path) -> list[Path]:
    """What stands in `plugins/` and is not ours, by its name there."""
    listed = _listed(version)
    if listed is None:
        listed = _from_git(version)
    ours = {_plugin(p) for p in listed}
    folder = version / "plugins"
    names = sorted(folder.iterdir()) if folder.is_dir() else []
    return [p for p in names if p.name not in ours and p.name != "__pycache__"]


def changed(version: Path) -> list[str]:
    """Files of ours that a person changed or removed, and files that they put beside them."""
    listed = _listed(version)
    mine = {f"plugins/{p.name}" for p in own_plugins(version)}
    if listed is not None:
        now = {p: _sum(version / p) for p in _walk(version) if not _inside(p, mine)}
        return sorted(p for p in now.keys() | listed.keys() if now.get(p) != listed.get(p, None))
    said = git(version, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=normal")
    paths = (os.fsdecode(line[3:]) for line in said.split(b"\0") if line)
    found = {p for p in paths if p.rstrip("/") not in NOTES and not _inside(p, mine)}
    # What somebody told Git not to look at (`skip-worktree`, `assume-unchanged`).
    lines = [os.fsdecode(line) for line in git(version, "ls-files", "-v", "-z").split(b"\0") if line]
    quiet = [line[2:] for line in lines if line[0] == "S" or line[0].islower()]
    head = tree(version, "HEAD") if quiet else {}
    there = present(version, quiet) if quiet else {}
    return sorted(found | {p for p in quiet if there[p] != head.get(p, (0, None))[1]})


def ignored(version: Path) -> list[str]:
    """What Git does not name in the first version, such as an `.env`. (With a list of files,
    `changed` names it.) Without what a build or a start makes."""
    if _listed(version) is not None or not git_folder(version).is_dir():
        return []
    said = git(version, "status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=normal")
    paths = [os.fsdecode(line[3:]) for line in said.split(b"\0") if line.startswith(b"!! ")]
    mine = {f"plugins/{p.name}" for p in own_plugins(version)}
    return sorted(p for p in paths if not _made(p.rstrip("/")) and not _inside(p, mine))


def committed(version: Path) -> list[str]:
    """Names in the Git folder of a version that hold a commit of a person."""
    if not git_folder(version).is_dir():
        return []
    listed = git(version, "for-each-ref", "--format=%(refname)", *NAMED)
    names = [*listed.decode().split(), "HEAD"]
    return [name for name in names if own_commits(version, None, name)[0]]


def unnamed(version: Path) -> list[str]:
    """Work in the Git folder of a version that no name there leads to, and every reason why nobody
    can be sure that there is none."""
    folder = git_folder(version)
    if not folder.is_dir():
        return []
    listed = git(version, "for-each-ref", "--format=%(refname)", *NAMED).decode().split()
    count = len(unnamed_commits(version, [*listed, "HEAD"]))
    see = f"git --git-dir={folder.name} fsck --no-reflogs --unreachable"
    out = [f"{count} commits that no branch holds ({see})"] if count else []
    linked = folder / "worktrees"
    for one in sorted(linked.iterdir()) if linked.is_dir() else []:
        out.append(f"a second working folder of this Git ({one.name})")
    for name in ["HEAD", *(ref for ref in listed if ref.startswith("refs/heads/"))]:
        try:
            lines = (folder / "logs" / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            out.append(f"nobody can tell: Git's reflog of {name} is not there or cannot be read")
            continue
        if not all(NOTED.match(line) for line in lines):
            out.append(f"nobody can tell: Git's reflog of {name} is damaged")
    off = git(version, "config", "--default", "", "--get", "core.logAllRefUpdates").decode().strip().lower()
    if off in ("false", "no", "off", "0"):
        out.append("nobody can tell: Git's reflog is switched off")
    return out


def work_not_in(version: Path, other: Path) -> list[str]:
    """What somebody would miss without `version`, when they keep `other`."""
    kept = {p.name: p for p in own_plugins(other)}
    out = [
        f"plugins/{p.name}"
        for p in own_plugins(version)
        if p.name not in kept or not _same(p, kept[p.name])
    ]
    out += changed(version) + ignored(version)
    for name in committed(version):
        tag = name.startswith("refs/tags/")  # it can also be of the origin, on another branch
        out.append(f"commits that are only in Git here ({name})" if tag else f"commits of yours in Git ({name})")
    return out + unnamed(version)


def size(folder: Path) -> int:
    """What it takes on the disk; a file with two names counts once."""
    seen, total = set(), 0
    for path, folders, files in os.walk(folder):
        for name in folders + files:
            one = os.lstat(os.path.join(path, name))
            if one.st_nlink == 1 or stat.S_ISDIR(one.st_mode):
                total += one.st_blocks * 512
            elif (one.st_dev, one.st_ino) not in seen:
                seen.add((one.st_dev, one.st_ino))
                total += one.st_blocks * 512
    return total


def _same(a: Path, b: Path) -> bool:
    if a.is_symlink() or b.is_symlink() or not a.is_dir() or not b.is_dir():
        return a.resolve() == b.resolve() or (
            a.is_file() and b.is_file() and filecmp.cmp(a, b, shallow=False)
        )
    look = filecmp.dircmp(a, b, ignore=["__pycache__"])
    if look.left_only or look.funny_files or look.common_funny:
        return False
    _, other, failed = filecmp.cmpfiles(a, b, look.common_files, shallow=False)
    return not other and not failed and all(_same(a / d, b / d) for d in look.common_dirs)


def _plugin(path: str) -> str | None:
    """The first name under `plugins/`."""
    top, _, rest = path.partition("/")
    return rest.partition("/")[0] if top == "plugins" and rest else None


def _inside(path: str, folders: set[str]) -> bool:
    """Git names a whole new folder with a slash, also one that holds more than one of these."""
    return any(path == f or path.startswith(f + "/") for f in folders) or path == "plugins/"


def _listed(version: Path) -> dict[str, str] | None:
    try:
        found = json.loads((version / FILES).read_text(encoding="utf-8"))
        return {str(p): str(s) for p, s in found.items()}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as exc:
        raise Refused(f"cannot read {version / FILES}, the list of the files of CrewHub") from exc


def _from_git(version: Path) -> dict[str, str]:
    files = tree(version, "HEAD", "plugins")
    _, theirs = own_commits(version, None, "HEAD")
    ours = {_plugin(p) for p in files if p not in theirs}
    return {p: number for p, (_, number) in files.items() if _plugin(p) in ours}


def _made(path: str) -> bool:
    """By a build, by a start, or by the Finder of a Mac."""
    return path in MADE or path.rpartition("/")[2] in ("__pycache__", ".DS_Store") or path.endswith(".pyc")


def _walk(version: Path) -> list[str]:
    out = []
    for folder, folders, files in os.walk(version):
        here = Path(folder).relative_to(version)
        folders[:] = [f for f in folders if not _made((here / f).as_posix())]
        links = [f for f in folders if os.path.islink(os.path.join(folder, f))]
        for name in files + links:
            path = Path(folder, name).relative_to(version).as_posix()
            if path not in NOTES and not _made(path):
                out.append(path)
        if Path(folder) == version:
            folders[:] = [f for f in folders if f not in NOTES]
    return out


def _sum(path: Path) -> str:
    data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()
