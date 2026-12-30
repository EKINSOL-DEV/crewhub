"""CL-536 slice 4: the safe-delete primitives of the install's rollback, and (CL-548) the reads, the checked delete and the lock of uninstall and purge. Standard library only.

Every delete here is done through DIRECTORY FILE DESCRIPTORS: the chain from HOME down to the target is opened one component at a time with
`O_NOFOLLOW | O_DIRECTORY`, so a symbolic link anywhere on the way is refused instead of followed, and the recursive delete walks with `dir_fd`
(`os.scandir(fd)`, `unlink(name, dir_fd=fd)`, `rmdir(name, dir_fd=fd)`), never through a path string. A file is removed only if its sha256 is the recorded
one (or any plain file when the caller passes None: only for a file the same run created). Nothing here decides WHAT to delete: that is the caller's list.
The uninstall and purge methods of `RealFs` (`lstat`, `names`, `digest`, `target`, `peek`, `read_private`, `remove_if`, `take_lock`) are the ones `service_remove` uses.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class UnsafePath(RuntimeError):
    """A symbolic link (or something that is not a folder) stands where a folder must be: nothing is followed, nothing is deleted."""


NO_FOLDER_LOCK = frozenset({errno.EBADF, errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP})  # the file system cannot lock a folder. Linux answers this for no common disk: a folder on NFS or SMB it locks too, but only within this one computer


class LockRefused(RuntimeError):
    """The owner lock, or the lock of a folder, could not be TAKEN (CL-548): the message is the one sentence for the person. Missing, a link, not ours and held are all refusals."""


@dataclass(frozen=True)
class Stat:
    """What `lstat` knows of one entry, nothing followed: `kind` is `file`, `dir`, `link` or `other`."""

    kind: str
    inode: int
    size: int
    mode: int
    uid: int
    nlink: int
    dev: int = 0
    # CL-568 P2 (outside review round 1 on #1690): the modification time, for the purge's "changed after the confirmation" check only. It takes NO part in equality
    # or hashing (compare=False), so every caller that compares a Stat (uninstall's plan, the update's wrapper check) compares exactly what it did before.
    mtime_ns: int = field(default=0, compare=False)


def kind_of(mode: int) -> str:
    return (
        "file"
        if stat.S_ISREG(mode)
        else "dir"
        if stat.S_ISDIR(mode)
        else "link"
        if stat.S_ISLNK(mode)
        else "other"
    )


def open_chain(home: Path, target: Path) -> int | None:
    """A directory descriptor of `target` (below `home`), every component opened without following a link; None if a component does not exist.
    `home` itself is resolved once (it may legitimately be a link); everything below it may not be."""
    try:
        rel = target.relative_to(home).parts
    except ValueError:
        raise UnsafePath("the target is not below HOME") from None
    fd = os.open(os.path.realpath(home), DIR_FLAGS)
    try:
        for part in rel:
            try:
                nxt = os.open(part, DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                os.close(fd)
                return None
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(f"{part} is a link or not a folder") from None
                raise
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def sha256_at(dir_fd: int, name: str) -> str | None:
    """The sha256 of a plain file `name` in the directory `dir_fd` (opened without following a link); None if it is not one or is missing."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def unlink_hashed(home: Path, path: Path, sha: str | None) -> bool:
    """Remove the plain file `path` if it is the recorded one (`sha`; None = any plain file). False if it is missing or is another file."""
    parent = open_chain(home, path.parent)
    if parent is None:
        return False
    try:
        if sha is not None and sha256_at(parent, path.name) != sha:
            return False
        try:
            os.unlink(path.name, dir_fd=parent)
        except FileNotFoundError:
            return False
        return True
    finally:
        os.close(parent)


def unlink_link(home: Path, path: Path, starts: str) -> bool:
    """Remove the symbolic link `path` if it points at something starting with `starts` (the release pointer)."""
    parent = open_chain(home, path.parent)
    if parent is None:
        return False
    try:
        try:
            target = os.readlink(path.name, dir_fd=parent)
        except OSError:
            return False
        if not target.startswith(starts):
            return False
        os.unlink(path.name, dir_fd=parent)
        return True
    finally:
        os.close(parent)


def walk_fd(dir_fd: int, rel: str, visit: Callable[[str, bool, bool], bool], *, delete: bool, links: bool = False) -> list[str]:
    """Walk the folder `dir_fd` (named `rel`, relative to its root) WITHOUT following links. `visit(rel_path, is_dir, is_link) -> bool` says whether the entry is
    owned (may be deleted). With `delete`, owned files are unlinked and a folder is removed when everything in it went; without it nothing changes. Returns the
    relative paths that STAY (not owned, links, or folders that still hold such things); the walk and the delete are the same code, so the list is the truth.
    `links`: a link is an entry like a file: the link itself goes, never what it points to."""
    stays: list[str] = []
    with os.scandir(dir_fd) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        path = f"{rel}/{entry.name}" if rel else entry.name
        is_link = entry.is_symlink()
        is_dir = entry.is_dir(follow_symlinks=False)
        if is_link and links and visit(path, is_dir, is_link):
            if delete:
                os.unlink(entry.name, dir_fd=dir_fd)
            continue
        if is_link or not (is_dir or entry.is_file(follow_symlinks=False)) or not visit(path, is_dir, is_link):
            stays.append(path)
            continue
        if not is_dir:
            if delete:
                os.unlink(entry.name, dir_fd=dir_fd)
            continue
        try:
            child = os.open(entry.name, DIR_FLAGS, dir_fd=dir_fd)
        except OSError:
            stays.append(path)
            continue
        try:
            if delete:
                os.fchmod(child, 0o700)  # a read-only release folder: write access back, on the descriptor
            inner = walk_fd(child, path, visit, delete=delete, links=links)
        finally:
            os.close(child)
        stays += inner
        if delete and not inner:
            os.rmdir(entry.name, dir_fd=dir_fd)
    return stays


def rmtree_at(home: Path, target: Path, visit: Callable[[str, bool, bool], bool] | None = None, *, delete: bool = True, links: bool = False) -> list[str]:
    """Delete the folder `target` (a whole release, or the owned part of a data folder) through descriptors. `visit` None = everything in it. Returns what stays.
    The folder itself is removed too when nothing stays. A link on the way raises UnsafePath."""
    parent = open_chain(home, target.parent)
    if parent is None:
        return []
    try:
        try:
            fd = os.open(target.name, DIR_FLAGS, dir_fd=parent)
        except FileNotFoundError:
            return []
        except OSError:
            raise UnsafePath(f"{target.name} is a link or not a folder") from None
        try:
            if delete:
                os.fchmod(fd, 0o700)
            stays = walk_fd(fd, "", visit or (lambda _p, _d, _l: True), delete=delete, links=links)
        finally:
            os.close(fd)
        if delete and not stays:
            os.rmdir(target.name, dir_fd=parent)
        return stays
    finally:
        os.close(parent)


def rmdir_if_empty(home: Path, target: Path) -> bool:
    parent = open_chain(home, target.parent)
    if parent is None:
        return False
    try:
        try:
            os.rmdir(target.name, dir_fd=parent)
            return True
        except OSError:
            return False
    finally:
        os.close(parent)


def prove_shutdown(disable: Callable[[], int], lock_path: Path) -> int | None:
    """Before anything is deleted: the units must stop (`disable()` returns 0), then the owner lock must be TAKEN (no live server holds it). Returns the open lock
    descriptor to keep until the deleting is done (None when no lock file exists: no server ever ran). Raises RuntimeError with one sentence otherwise."""
    import fcntl

    if disable() != 0:
        raise RuntimeError("systemd could not stop and disable the service")
    if not os.path.lexists(lock_path):
        return None
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise RuntimeError("the owner lock file cannot be opened") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise RuntimeError("something still holds the owner lock of the database (a server is running)") from None
    return fd


# ---------------------------------------------------------------------------------------------------------------- moves and exclusive creates (restore)
def move_at(home: Path, src: Path, dst: Path) -> None:
    """MOVE `src` to `dst` (a rename through directory descriptors, nothing is ever deleted or overwritten): `src` must exist and must not be a link, `dst`
    must not exist. Both chains are opened without following a link. A move across file systems fails (EXDEV) instead of copying."""
    sp, dp = open_chain(home, src.parent), open_chain(home, dst.parent)
    try:
        if sp is None or dp is None:
            raise FileNotFoundError(str(src if sp is None else dst.parent))
        info = os.stat(src.name, dir_fd=sp, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            raise UnsafePath(f"{src.name} is a link")
        try:
            os.stat(dst.name, dir_fd=dp, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(str(dst))
        os.rename(src.name, dst.name, src_dir_fd=sp, dst_dir_fd=dp)
    finally:
        for fd in (sp, dp):
            if fd is not None:
                os.close(fd)


def exists_at(home: Path, path: Path) -> bool:
    """Is something (anything, a link included) at `path`? The chain is opened without following a link."""
    parent = open_chain(home, path.parent)
    if parent is None:
        return False
    try:
        os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    finally:
        os.close(parent)


def create_at(home: Path, path: Path, mode: int = 0o600) -> int:
    """An exclusive create (O_EXCL | O_NOFOLLOW) of `path` through its descriptor chain; returns the open file descriptor."""
    parent = open_chain(home, path.parent)
    if parent is None:
        raise FileNotFoundError(str(path.parent))
    try:
        return os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=parent)
    finally:
        os.close(parent)


def mkdir_at(home: Path, path: Path, mode: int = 0o700) -> None:
    parent = open_chain(home, path.parent)
    if parent is None:
        raise FileNotFoundError(str(path.parent))
    try:
        os.mkdir(path.name, mode, dir_fd=parent)
    finally:
        os.close(parent)


def fsync_folder(home: Path, path: Path) -> None:
    fd = open_chain(home, path)
    if fd is None:
        raise FileNotFoundError(str(path))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_text_at(home: Path, path: Path, max_bytes: int = 1 << 20) -> str:
    """The text of a plain file reached through the descriptor chain (no link); FileNotFoundError if missing, UnsafePath if it is not a plain file."""
    parent = open_chain(home, path.parent)
    if parent is None:
        raise FileNotFoundError(str(path))
    try:
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        except FileNotFoundError:
            raise
        except OSError:
            raise UnsafePath(f"{path.name} is a link or cannot be opened") from None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UnsafePath(f"{path.name} is not a plain file")
            return os.read(fd, max_bytes).decode("utf-8", "replace")
        finally:
            os.close(fd)
    finally:
        os.close(parent)


# ================================================================================================================ the filesystem interface (update, restore)
# `Fs` is the small set of operations the update, its recovery and the restore use. `RealFs` implements it over directory descriptors (writes anchored at
# HOME, reads anchored at "/", every component opened with O_NOFOLLOW: a link anywhere is refused). The power-cut test implements the same interface in memory
# with a "written" and a "durable" state, so the durability helpers below are the code that test runs. NOTHING in the update, the recovery or the restore
# touches `os`, `open` or `sqlite3` for these files except through `fs` (and `db`, the database seam).
import json as _json  # noqa: E402
import secrets as _secrets  # noqa: E402
from typing import BinaryIO  # noqa: E402


class RealFs:
    def __init__(self, home: Path) -> None:
        self.home = home

    def _parent(self, path: Path, *, write: bool) -> int:
        fd = open_chain(self.home if write else Path("/"), path.parent)
        if fd is None:
            raise FileNotFoundError(str(path.parent))
        return fd

    def exists(self, path: Path) -> bool:
        try:
            parent = self._parent(path, write=False)
        except FileNotFoundError:
            return False
        try:
            os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False
        finally:
            os.close(parent)

    def is_dir(self, path: Path) -> bool:
        try:
            parent = self._parent(path, write=False)
        except FileNotFoundError:
            return False
        try:
            return stat.S_ISDIR(os.stat(path.name, dir_fd=parent, follow_symlinks=False).st_mode)
        except FileNotFoundError:
            return False
        finally:
            os.close(parent)

    def open_read(self, path: Path) -> BinaryIO:
        parent = self._parent(path, write=False)
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        except FileNotFoundError:
            raise
        except OSError:
            raise UnsafePath(f"{path.name} is a link or cannot be opened") from None
        finally:
            os.close(parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise UnsafePath(f"{path.name} is not a plain file")
        return os.fdopen(fd, "rb")

    def read_bytes(self, path: Path, max_bytes: int = 1 << 24) -> bytes:
        with self.open_read(path) as handle:
            return handle.read(max_bytes + 1)

    def listdir(self, path: Path) -> list[str]:
        fd = open_chain(Path("/"), path)
        if fd is None:
            raise FileNotFoundError(str(path))
        try:
            with os.scandir(fd) as it:
                return sorted(e.name for e in it)
        finally:
            os.close(fd)

    def write_new(self, path: Path, data: bytes, mode: int = 0o600) -> None:
        with self.create(path, mode) as handle:
            handle.write(data)

    def create(self, path: Path, mode: int = 0o600) -> BinaryIO:
        """An exclusive create (O_EXCL | O_NOFOLLOW); returns the open file to write to. NOT synced."""
        return os.fdopen(create_at(self.home, path, mode), "wb")

    def append(self, path: Path, data: bytes, mode: int = 0o600) -> None:
        parent = self._parent(path, write=True)
        try:
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(fd, "ab") as handle:
            handle.write(data)

    def mkdir(self, path: Path, mode: int = 0o700) -> None:
        mkdir_at(self.home, path, mode)

    def rename(self, src: Path, dst: Path, *, overwrite: bool = False) -> None:
        if not overwrite:
            move_at(self.home, src, dst)
            return
        sp, dp = open_chain(self.home, src.parent), open_chain(self.home, dst.parent)
        try:
            if sp is None or dp is None:
                raise FileNotFoundError(str(src))
            os.rename(src.name, dst.name, src_dir_fd=sp, dst_dir_fd=dp)
        finally:
            for fd in (sp, dp):
                if fd is not None:
                    os.close(fd)

    def unlink(self, path: Path) -> None:
        parent = self._parent(path, write=True)
        try:
            os.unlink(path.name, dir_fd=parent)
        finally:
            os.close(parent)

    def rmdir(self, path: Path) -> None:
        parent = self._parent(path, write=True)
        try:
            os.rmdir(path.name, dir_fd=parent)
        finally:
            os.close(parent)

    def rmtree(self, path: Path) -> None:
        """Remove a folder THIS run made (a half-staged release): through descriptors, a link on the way refuses. The links IN it go too (a venv has them:
        with one left, the folder stays and the same release can never be staged again)."""
        rmtree_at(self.home, path, links=True)
        fd = open_chain(self.home, path.parent)
        if fd is not None:
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def symlink(self, path: Path, target: str) -> None:
        parent = self._parent(path, write=True)
        try:
            os.symlink(target, path.name, dir_fd=parent)
        finally:
            os.close(parent)

    def readlink(self, path: Path) -> str | None:
        try:
            parent = self._parent(path, write=False)
        except FileNotFoundError:
            return None
        try:
            return os.readlink(path.name, dir_fd=parent)
        except OSError:
            return None
        finally:
            os.close(parent)

    def link_new(self, src: Path, dst: Path) -> None:
        """CL-776: a hard link `dst` to the file `src`, through directory descriptors and never following a link; the kernel REFUSES an existing `dst` (FileExistsError),
        so checking that the name is free and placing the file are one step."""
        sp, dp = open_chain(self.home, src.parent), open_chain(self.home, dst.parent)
        try:
            if sp is None or dp is None:
                raise FileNotFoundError(str(src if sp is None else dst.parent))
            os.link(src.name, dst.name, src_dir_fd=sp, dst_dir_fd=dp, follow_symlinks=False)
        finally:
            for fd in (sp, dp):
                if fd is not None:
                    os.close(fd)

    def fsync_file(self, path: Path) -> None:
        with self.open_read(path) as handle:
            os.fsync(handle.fileno())

    def fsync_dir(self, path: Path) -> None:
        fd = open_chain(Path("/"), path)
        if fd is None:
            raise FileNotFoundError(str(path))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def sha256(self, path: Path) -> str:
        digest = hashlib.sha256()
        with self.open_read(path) as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        return digest.hexdigest()

    def copy(self, src: Path, dst: Path, mode: int = 0o600) -> str:
        """Copy `src` to the NEW file `dst` (exclusive create) while hashing what was read; returns the sha256 of those bytes. Not synced."""
        digest = hashlib.sha256()
        with self.open_read(src) as inp, self.create(dst, mode) as out:
            while chunk := inp.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
        return digest.hexdigest()


    # ---- CL-548: uninstall and purge. EVERY method below opens the chain from HOME one component at a time with O_NOFOLLOW (a link anywhere refuses, UnsafePath).
    def _home_parent(self, path: Path) -> int | None:
        return open_chain(self.home, path.parent)

    def lstat(self, path: Path) -> Stat | None:
        """What is at `path`, nothing followed; None if it (or a folder on the way) does not exist."""
        parent = self._home_parent(path)
        if parent is None:
            return None
        try:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        finally:
            os.close(parent)
        return Stat(
            kind_of(info.st_mode),
            info.st_ino,
            info.st_size,
            info.st_mode & 0o7777,
            info.st_uid,
            info.st_nlink,
            info.st_dev,
            mtime_ns=info.st_mtime_ns,
        )

    def peek(self, path: Path, max_bytes: int = 1 << 20) -> bytes | None:
        """The first `max_bytes` of the plain file at `path` (O_NOFOLLOW, chain from HOME); None if missing or not a plain file."""
        parent = self._home_parent(path)
        if parent is None:
            return None
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        except OSError:
            return None
        finally:
            os.close(parent)
        try:
            return os.read(fd, max_bytes) if stat.S_ISREG(os.fstat(fd).st_mode) else None
        finally:
            os.close(fd)

    def names(self, path: Path) -> list[str]:
        """The names in the folder `path` (sorted); UnsafePath when it is a link or not a folder, FileNotFoundError when missing."""
        fd = open_chain(self.home, path)
        if fd is None:
            raise FileNotFoundError(str(path))
        try:
            with os.scandir(fd) as it:
                return sorted(e.name for e in it)
        finally:
            os.close(fd)

    def digest(self, path: Path) -> str | None:
        """The sha256 of the plain file at `path` (opened with O_NOFOLLOW); None if it is not one or is missing."""
        parent = self._home_parent(path)
        if parent is None:
            return None
        try:
            return sha256_at(parent, path.name)
        finally:
            os.close(parent)

    def target(self, path: Path) -> str | None:
        """Where the link at `path` points (None when it is not a link or is missing)."""
        parent = self._home_parent(path)
        if parent is None:
            return None
        try:
            return os.readlink(path.name, dir_fd=parent)
        except OSError:
            return None
        finally:
            os.close(parent)

    def read_private(self, path: Path, uid: int, max_bytes: int = 1 << 24) -> bytes | None:
        """The bytes of a private file of ours (a plain file, owner `uid`, mode 0600 or 0400, ONE link, no link in its path); None if missing.
        UnsafePath if it is there but is not that."""
        parent = self._home_parent(path)
        if parent is None:
            return None
        try:
            try:
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            except FileNotFoundError:
                return None
            except OSError:
                raise UnsafePath(f"{path.name} is a link or cannot be opened") from None
            try:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != uid
                    or info.st_mode & 0o177
                    or info.st_nlink != 1
                ):
                    raise UnsafePath(f"{path.name} is not a private plain file of this user")
                data = os.read(fd, max_bytes + 1)
                if len(data) > max_bytes:
                    raise UnsafePath(f"{path.name} is too large")
                return data
            finally:
                os.close(fd)
        finally:
            os.close(parent)

    def remove_if(
        self,
        path: Path,
        want: Stat,
        digest: str | None = None,
        target: str | None = None,
        single: bool = True,
    ) -> str:
        """Delete the entry at `path` ONLY IF it is still exactly what the plan saw: the same kind, device and inode, owned by us, with ONE hard link (`single`; a release's
        files are exempt, uv hard-links its venv from its cache, and a name removed from a hash-checked tree is harmless), and for a plain file the same sha256 (`digest`; None = a
        mutable file, identity only), for a link the same target. The order is the hygiene of the slice-3 threat model: open with O_NOFOLLOW -> fstat that descriptor -> hash it ->
        look at the name once more -> unlinkat on the parent descriptor; afterwards nothing of that name may remain with another inode (else `changed`: it is left and named). A folder is
        removed with rmdir (never a tree), only when empty, by the same steps on an O_DIRECTORY descriptor. Returns `deleted`, `missing`, `changed` or `not empty`.
        A read-only folder of ours gets its write bit back on the descriptor."""
        parent = self._home_parent(path)
        if parent is None:
            return "missing"
        name = path.name
        try:

            def same(info: os.stat_result) -> bool:
                return (
                    kind_of(info.st_mode) == want.kind
                    and info.st_ino == want.inode
                    and (not want.dev or info.st_dev == want.dev)
                    and info.st_uid == os.getuid()
                    and (info.st_nlink == 1 or not single or want.kind == "dir")
                )

            try:
                first = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return "missing"
            if not same(first) or want.kind not in ("file", "link", "dir"):
                return "changed"
            held: int | None = None
            try:
                if want.kind in ("file", "dir"):
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
                    try:
                        held = os.open(
                            name,
                            flags | (os.O_DIRECTORY if want.kind == "dir" else 0),
                            dir_fd=parent,
                        )
                    except OSError:
                        return "changed"
                    if not same(os.fstat(held)):
                        return "changed"
                    if want.kind == "file" and digest is not None:
                        hasher = hashlib.sha256()
                        while chunk := os.read(held, 1 << 20):
                            hasher.update(chunk)
                        if hasher.hexdigest() != digest:
                            return "changed"
                elif os.readlink(name, dir_fd=parent) != target:
                    return "changed"
                try:
                    again = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    return "missing"
                if not same(again) or again.st_ino != first.st_ino:
                    return "changed"
                if not os.fstat(parent).st_mode & 0o200:
                    os.fchmod(parent, 0o700)
                try:
                    if want.kind == "dir":
                        os.rmdir(name, dir_fd=parent)
                    else:
                        os.unlink(name, dir_fd=parent)
                except OSError as exc:
                    if want.kind == "dir" and exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        return "not empty"
                    raise
            finally:
                if held is not None:
                    os.close(held)
            try:  # afterwards: nothing of that name may remain with another inode
                os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return "deleted"
            return "changed"
        finally:
            os.close(parent)

    def take_lock(
        self, path: Path, uid: int, expect: tuple[int, int] | None = None
    ) -> "HeldLock":
        """TAKE the owner lock (flock, non-blocking) through the descriptor chain, a link refused on every component including the last. A missing file is NOT a proof
        (a renamed or replaced folder would look the same): LockRefused. `expect` is the (device, inode) the PLAN recorded for the lock file: the opened descriptor must be that
        very file (fstat), with one hard link, else LockRefused. The returned lock keeps the descriptor open until `close()`; the caller keeps it until the last delete."""
        import fcntl

        parent = self._home_parent(path)
        if parent is None:
            raise LockRefused(
                "the folder of the owner lock is missing, so it cannot be proved that nothing runs"
            )
        try:
            try:
                fd = os.open(path.name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            except FileNotFoundError:
                raise LockRefused(
                    "the owner lock file is missing, so it cannot be proved that nothing runs: start the service once (`crewhub service start`) and try again"
                ) from None
            except OSError:
                raise LockRefused("the owner lock file is a link or cannot be opened") from None
        finally:
            os.close(parent)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1:
            os.close(fd)
            raise LockRefused(
                "the owner lock file is not a plain file of this user with one link"
            )
        if expect is None or (info.st_dev, info.st_ino) != expect:
            os.close(fd)
            raise LockRefused(
                "the owner lock file is not the one the plan recorded (it was replaced since)"
            )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise LockRefused(
                "something still holds the owner lock of the database (a server is running)"
            ) from None
        return HeldLock(fd, info.st_ino)

    def lock_folder(self, path: Path, *, shared: bool = False) -> "HeldLock":
        """CL-927: hold the FOLDER itself (flock, no waiting; exclusive, or shared with other shared holders), a link refused on every component. No lock file is made, so nothing stays behind. The kernel lets go when
        the last process that has the descriptor ends, also after a crash; a child has it only when it is given to it (`pass_fds`). LockRefused when somebody else holds it; an OSError with one of NO_FOLDER_LOCK when this file system cannot lock a folder."""
        import fcntl

        fd = open_chain(self.home, path)
        if fd is None:
            raise FileNotFoundError(str(path))
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return HeldLock(fd, os.fstat(fd).st_ino)
        except BlockingIOError:
            os.close(fd)
            raise LockRefused("another process holds this folder") from None
        except BaseException:
            os.close(fd)
            raise


class HeldLock:
    """The owner lock, or the lock of a folder, TAKEN. `inode` is the lock file's: the one entry the delete may remove while holding it."""

    def __init__(self, fd: int, inode: int) -> None:
        self.fd, self.inode = fd, inode

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass


# ---- the durability helpers: ONE way to make a change survive a power cut, used everywhere. After a create, a rename or a replace the file AND its parent
# directory are fsynced (a newly made directory: itself and its parent), so that neither the content nor the directory entry can be lost.
def d_create(fs, path: Path, data: bytes, mode: int = 0o600) -> None:  # noqa: ANN001
    fs.write_new(path, data, mode)
    fs.fsync_file(path)
    fs.fsync_dir(path.parent)


def d_replace(fs, path: Path, data: bytes, mode: int = 0o600) -> None:  # noqa: ANN001
    """Write beside it under a name nobody had, fsync that file, rename it over `path`, fsync the parent."""
    tmp = path.with_name(f".{path.name}.{_secrets.token_hex(4)}.tmp")
    fs.write_new(tmp, data, mode)
    fs.fsync_file(tmp)
    fs.rename(tmp, path, overwrite=True)
    fs.fsync_dir(path.parent)


TEMP_NAME = re.compile(r"\.(?P<name>.+)\.[0-9a-f]{8}\.tmp")  # the temporary name `d_place` and `d_replace` write beside `path`: `.<name>.<8 hex>.tmp`


def leftover_temps(fs, folder: Path, names: Iterable[str]) -> tuple[list[tuple[Path, Stat]], list[str]]:  # noqa: ANN001
    """CL-785: the temporary names a cut left in `folder` (`d_place` killed between its link and its unlink, or a write that failed): only an entry of the exact name form
    `.<name>.<8 hex>.tmp` for one of `names`. It may go when it is this install's (a plain file, nothing followed, owned by this user) AND either the same file as `<name>`
    (the same device and inode: the second link of the placed unit) or orphaned (no `<name>` at all). Returns what may go, with the Stat a checked delete
    (`remove_if`, `single=False`) must still find, and one line for every other entry of that form, which is left."""
    wanted, removable, left = set(names), [], []
    for entry in sorted(fs.listdir(folder)):
        match = TEMP_NAME.fullmatch(entry)
        if match is None or match.group("name") not in wanted:
            continue
        path = folder / entry
        st = fs.lstat(path)
        if st is None:
            continue
        if st.kind != "file" or st.uid != os.getuid():
            left.append(f"{path} (a temporary name of {match.group('name')} that is not this install's plain file)")
            continue
        placed = fs.lstat(folder / match.group("name"))
        if placed is None or (placed.kind == "file" and (placed.dev, placed.inode) == (st.dev, st.inode)):
            removable.append((path, st))
        else:
            left.append(f"{path} (a temporary name of {match.group('name')} that is not the placed unit's other link)")
    return removable, left


def d_place(fs, path: Path, data: bytes, mode: int = 0o600) -> bool:  # noqa: ANN001
    """CL-776: put a NEW file at `path`, never over one: the whole file is written and fsynced under a name nobody had, then hard-linked to `path` (the link is refused when
    `path` exists, so the check and the placing are one step), the temporary name is removed and the folder fsynced. False = something is already at `path`: left alone."""
    tmp = path.with_name(f".{path.name}.{_secrets.token_hex(4)}.tmp")
    fs.write_new(tmp, data, mode)
    try:
        fs.fsync_file(tmp)
        try:
            fs.link_new(tmp, path)
            placed = True
        except FileExistsError:
            placed = False
    finally:
        fs.unlink(tmp)
    fs.fsync_dir(path.parent)
    return placed


def d_append(fs, path: Path, data: bytes, mode: int = 0o600) -> None:  # noqa: ANN001
    existed = fs.exists(path)
    fs.append(path, data, mode)
    fs.fsync_file(path)
    if not existed:
        fs.fsync_dir(path.parent)


def d_mkdir(fs, path: Path, mode: int = 0o700) -> None:  # noqa: ANN001
    fs.mkdir(path, mode)
    fs.fsync_dir(path)
    fs.fsync_dir(path.parent)


def d_move(fs, src: Path, dst: Path) -> None:  # noqa: ANN001
    """A rename that is durable at both ends: the destination's folder first (so the data is never in neither), then the source's."""
    fs.rename(src, dst)
    fs.fsync_dir(dst.parent)
    if src.parent != dst.parent:
        fs.fsync_dir(src.parent)


def d_unlink(fs, path: Path) -> None:  # noqa: ANN001
    fs.unlink(path)
    fs.fsync_dir(path.parent)


def d_sync(fs, path: Path) -> None:  # noqa: ANN001
    """Make something that already exists durable: a file (content) or a folder, and the entry in its parent."""
    if fs.is_dir(path):
        fs.fsync_dir(path)
    else:
        fs.fsync_file(path)
    fs.fsync_dir(path.parent)


def d_sync_tree(fs, root: Path) -> None:  # noqa: ANN001
    """Make a whole tree that a program just built (a release with its venv) durable: every file's content, every folder, and the entry of `root` in its parent. A link is
    not opened (its entry is made durable by its folder's fsync)."""
    for name in fs.listdir(root):
        child = root / name
        if fs.readlink(child) is not None:
            continue
        if fs.is_dir(child):
            d_sync_tree(fs, child)
        else:
            fs.fsync_file(child)
    fs.fsync_dir(root)
    fs.fsync_dir(root.parent)


def d_flip(fs, pointer: Path, target: str, checkpoint) -> None:  # noqa: ANN001
    """Replace the pointer (a symbolic link) atomically and make it durable: the new link under a unique name, an atomic rename over the pointer, then the fsync of
    its parent. `checkpoint(name)` is called before the rename, between the rename and the fsync, and after it (the power-cut test's cut points)."""
    tmp = pointer.with_name(f".{pointer.name}.{_secrets.token_hex(4)}.tmp")
    fs.symlink(tmp, target)
    checkpoint("before-flip")
    fs.rename(tmp, pointer, overwrite=True)
    checkpoint("renamed-before-fsync")
    fs.fsync_dir(pointer.parent)
    checkpoint("fsynced")


def json_bytes(obj: object) -> bytes:
    return _json.dumps(obj).encode()
