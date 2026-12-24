"""CL-926: every version of a source installation in its own folder, and the one step between them.

    <root>/source                      a link to the version that runs (or, before the first
                                       update of this kind, the version itself)
    <root>/versions/<name>/            one version, whole once it has our mark
    <root>/versions/.switch            only during a switch: from which one to which one

The caller holds the installer's lock (source_files.py). After a kill or a power cut at any moment
`source` is the old version, the new one, or for one moment of the second road nothing at all; then
nothing starts. `settle` finishes or undoes what was begun, and every switch begins with it.

Nothing of a version is ever removed here: only the link and the note that this file made itself.
Standard library only: the Python that runs it can be the system's.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import itertools
import json
import os
import re
import stat
import sys
from pathlib import Path

from source_errors import COMMIT, Refused
from source_files import to_disk, write_whole

MARK = ".crewhub-complete"  # in a version: its commit, written after everything else
NOTE = ".switch"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
# Not "it went wrong" but "this disk does not know how".
UNKNOWN = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}


def versions(root: Path) -> Path:
    """The folder of all versions. Never through a link, and on the disk of `source`."""
    folder = root / "versions"
    with contextlib.suppress(FileExistsError):
        folder.mkdir(mode=0o700)
        _folder_to_disk(root)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refused(f"{folder} is not a folder of this installation; move it aside and try again")
    return folder


def one_disk(root: Path) -> bool:
    """Whether a version can change its name into `source`. False when `source` is a disk of its
    own; `data`, `tools` and `config.json` may be anywhere, they never move."""
    places = [root, versions(root)]
    if (root / "source").is_dir() and not (root / "source").is_symlink():
        places.append(root / "source")
    return len({p.stat().st_dev for p in places}) == 1


def complete(version: Path) -> str | None:
    """The commit of a whole version, or None: an interrupted build is never used."""
    try:
        if not stat.S_ISREG((version / MARK).lstat().st_mode) or version.is_symlink():
            return None
        said = (version / MARK).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return said if COMMIT.fullmatch(said) else None


def finish(version: Path, commit: str) -> None:
    """Everything of this version to the disk, and only then the mark."""
    if not COMMIT.fullmatch(commit):
        raise Refused("a version is marked with its full commit")
    all_to_disk(version)
    write_whole(version / MARK, commit + "\n")


def current(root: Path) -> str | None:
    """The name of the version `source` points at, or None: `source` is still the version itself."""
    source = root / "source"
    if not source.is_symlink():
        return None
    folder, _, name = os.readlink(source).partition("/")
    if folder != "versions" or not NAME.fullmatch(name):
        raise Refused(f"{source} is a link that this installer did not make; put it right first")
    return name


def switch(root: Path, new: str, old: str | None = None, commit: str | None = None) -> None:
    """`source` becomes the version `new`. At the first switch only: `old`, the name for what
    `source` itself holds now, and `commit`, what that is; without one it is kept, but nobody can go
    back to it. A refusal changes nothing."""
    settle(root)
    folder = versions(root)
    if not NAME.fullmatch(new) or complete(folder / new) is None:
        raise Refused(f"{folder / new} is not a whole version; nothing was changed")
    if current(root) is not None:
        _point(root, new)
        return
    if old is None or not NAME.fullmatch(old) or os.path.lexists(folder / old):
        raise Refused("the present version needs a free name; nothing was changed")
    if not (root / "source").is_dir() or not one_disk(root):
        raise Refused(f"{root / 'source'} cannot be moved to {folder}; nothing was changed")
    write_whole(folder / NOTE, json.dumps({"old": old, "new": new, "commit": commit}) + "\n")
    # Made under the name that the old version gets: right as soon as it is called `source`.
    (folder / old).symlink_to(f"versions/{new}")
    try:
        exchange(root / "source", folder / old)
    except OSError as exc:
        (folder / old).unlink()
        if exc.errno not in UNKNOWN:
            (folder / NOTE).unlink()
            raise
        # The second road. Between these two there is no `source`: nothing starts, `settle` goes on.
        (root / "source").rename(folder / old)
        _point(root, new)
    _done(root, folder / old, commit)


def settle(root: Path) -> None:
    """After a switch that was cut off: undo it when the old version still stands in its place,
    finish it when it does not."""
    folder = versions(root)
    try:
        note = json.loads((folder / NOTE).read_text(encoding="utf-8"))
        old, new = note["old"], note["new"]
        commit = note["commit"]
        good = all(isinstance(n, str) and NAME.fullmatch(n) for n in (old, new))
        good = good and (commit is None or bool(COMMIT.fullmatch(commit)))
    except FileNotFoundError:
        return
    except (ValueError, KeyError, TypeError):
        good = False
    if not good:
        raise Refused(f"{folder / NOTE} cannot be read; it was not made by this installer")
    source, kept, moved = root / "source", folder / old, True
    if source.is_symlink():
        pass  # the switch itself had happened
    elif source.is_dir():
        moved = False
        if kept.is_symlink() and os.readlink(kept) == f"versions/{new}":
            kept.unlink()  # our own link; the old version has not moved
    elif not os.path.lexists(source) and kept.is_dir() and not kept.is_symlink():
        _point(root, new if complete(folder / new) else old)
    else:
        raise Refused(f"cannot see which version is in place in {root}; nothing was changed")
    _done(root, kept if moved else None, commit)


def exchange(one: Path, other: Path) -> None:
    """Two names on one disk change places in one step, or OSError and nothing has changed."""
    libc = ctypes.CDLL(None, use_errno=True)
    a, b = os.fsencode(one), os.fsencode(other)
    if sys.platform == "darwin":
        call, args = getattr(libc, "renamex_np", None), (a, b, ctypes.c_uint(2))  # RENAME_SWAP
    else:
        here = ctypes.c_int(-100)  # AT_FDCWD
        call = getattr(libc, "renameat2", None)
        args = (here, a, here, b, ctypes.c_uint(2))  # RENAME_EXCHANGE
    if call is None:
        raise OSError(errno.ENOSYS, "this system cannot exchange two names")
    if call(*args) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(one))


def _point(root: Path, name: str) -> None:
    """A new link over the old one, or in an empty place: one ordinary rename."""
    # Ours goes: of a run that was cut off here. One of a person stays, and we take another name.
    for beside in (root / f".source.new{n or ''}" for n in itertools.count()):
        if beside.is_symlink() and os.readlink(beside).startswith("versions/"):
            beside.unlink()
        if not os.path.lexists(beside):
            break
    beside.symlink_to(f"versions/{name}")
    beside.replace(root / "source")
    _folder_to_disk(root)


def _done(root: Path, moved: Path | None, commit: str | None) -> None:
    """First the switch itself on the disk, then the note away. The version that moved is no
    checkout any more: a `git pull` there would do nothing for the one that runs."""
    _folder_to_disk(root)
    _folder_to_disk(root / "versions")
    if moved is not None:
        if (moved / ".git").is_dir() and not os.path.lexists(moved / ".git-before"):
            (moved / ".git").rename(moved / ".git-before")
        if commit:
            finish(moved, commit)
    (root / "versions" / NOTE).unlink()
    _folder_to_disk(root / "versions")


def _folder_to_disk(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        to_disk(fd)
    finally:
        os.close(fd)


def all_to_disk(version: Path) -> None:
    """Linux: this disk in one call, which waits. Elsewhere file by file, and the disk's own memory
    once at the end (`to_disk`): on a Mac `sync` does not wait."""
    fd = os.open(version, os.O_RDONLY | os.O_DIRECTORY)
    try:
        whole_disk = getattr(ctypes.CDLL(None, use_errno=True), "syncfs", None)
        if whole_disk is None or whole_disk(fd) != 0:
            for folder, _, files in os.walk(version):
                for path in [folder, *(os.path.join(folder, f) for f in files)]:
                    if not stat.S_ISREG(os.lstat(path).st_mode) and path != folder:
                        continue  # a link has no content of its own
                    one = os.open(path, os.O_RDONLY)
                    try:
                        os.fsync(one)
                    finally:
                        os.close(one)
        to_disk(fd)
    finally:
        os.close(fd)
