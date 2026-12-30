"""Files on disk (PLAN §2a): server-generated paths only, `O_NOFOLLOW`, mode 0600.

<uploads>/.tmp/<random>.part      streaming target, removed on overflow, error or cancel
<uploads>/<yyyy>/<mm>/<at_id>     final place (`storage_key`), reached by `os.replace`
<uploads>/.aside/<day>/<storage_key>  files the database does not know, kept for a while (CL-931).
                                  Inside the uploads folder: only there is moving always a rename
<uploads>/intake/<yyyy>/<mm>/<at_id>  the files of Intake requests (CL-856), with an `.aside` of
                                  their own: the same functions with `intake_root(uploads)` as root
<uploads>/intake/.crewhub-files   empty: this is the real folder, not the place of a disk that is
                                  not connected
"""

import errno
import os
import re
import secrets
import shutil
import stat
import sys
import time
from collections.abc import Iterator, Mapping
from datetime import date, datetime
from pathlib import Path

from crewhub_loops.fault_record import outside

STORAGE_KEY_RE = re.compile(r"\d{4}/\d{2}/at_[0-9A-Z]{12}")
INTAKE_MARK = ".crewhub-files"
_DIR_MODE = 0o700
_FILE_MODE = 0o600
if sys.platform == "win32":
    # Windows only (CL-457): no O_CLOEXEC or O_NOFOLLOW there. O_NOINHERIT is the CLOEXEC; O_BINARY
    # is required (without it the C runtime's text mode turns every LF written into CR LF). No link
    # check by flag: the uploads folder is inside the data folder, whose path the sidecar walked
    # without a reparse point (entry.py, the data-folder rule on Windows).
    _OPEN_FLAGS = os.O_NOINHERIT | os.O_BINARY
else:
    _OPEN_FLAGS = os.O_CLOEXEC | os.O_NOFOLLOW


def tmp_dir(root: Path) -> Path:
    return root / ".tmp"


def aside_dir(root: Path) -> Path:
    return root / ".aside"


def intake_root(root: Path) -> Path:
    """Apart from `<yyyy>`, so a clean-up that knows only `attachments` never enters it."""
    return root / "intake"


def mark_intake(root: Path) -> str | None:
    """Made with the first file, and holds nothing. Returns why it could not be made. No clean-up
    sees it: they look at storage keys. The caller knows that this is the real folder:
    `is_intake_root` says so, or no file was ever stored."""
    if _size(root / INTAKE_MARK) is None:
        outside()
        try:
            fd = os.open(root / INTAKE_MARK, os.O_WRONLY | os.O_CREAT | _OPEN_FLAGS, _FILE_MODE)
        except OSError as exc:
            return reason(exc)
        os.close(fd)
    return None


def is_intake_root(root: Path, kept: Mapping[str, int]) -> bool:
    """Whether this is the folder with the files of Intake: its mark is there, or every one
    of the `kept` files is, as large as it was. One is not enough: it can have come after the disk
    went. Without either nobody can tell, and then it is not."""
    if _size(root / INTAKE_MARK) is not None:
        return True
    places = [(key, root / key) for key in kept]
    places += [(key, path) for _, key, path in iter_aside(root) if key in kept]
    return bool(kept) and {k for k, path in places if _size(path) == kept[k]} == set(kept)


def reason(error: OSError) -> str:
    """The name of the system for what went wrong, such as EACCES: never a path or a text."""
    return errno.errorcode.get(error.errno or 0, type(error).__name__)


def _size(path: Path) -> int | None:
    """Of a real file. None: there is none."""
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def _ensure_dir(path: Path) -> None:
    """A real directory (never a symlink) with mode 0700, created if missing."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        outside()
        path.mkdir(mode=_DIR_MODE)
        return
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"{path} is not a directory")


def ensure_root(root: Path) -> None:
    outside()
    root.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    _ensure_dir(tmp_dir(root))


def free_bytes(root: Path) -> int:
    """Free space on the filesystem holding `root` (the nearest existing parent)."""
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def storage_key(at_id: str, when: datetime) -> str:
    return f"{when.year:04d}/{when.month:02d}/{at_id}"


def open_tmp(root: Path) -> tuple[int, Path]:
    """A new exclusive temp file (never an existing path, never through a symlink)."""
    outside()
    ensure_root(root)
    path = tmp_dir(root) / f"{secrets.token_hex(16)}.part"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _OPEN_FLAGS, _FILE_MODE)
    os.fchmod(fd, _FILE_MODE)
    return fd, path


def discard(path: Path) -> None:
    outside()
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def commit(root: Path, tmp: Path, key: str) -> Path:
    """Move `tmp` to its final place; `key` must be a server-generated storage key."""
    if not STORAGE_KEY_RE.fullmatch(key):
        raise ValueError("bad storage key")
    year, month, _ = key.split("/")
    outside()
    _ensure_dir(root / year)
    _ensure_dir(root / year / month)
    final = root / key
    os.replace(tmp, final)
    return final


def open_read(root: Path, key: str) -> tuple[int, int] | None:
    """`(fd, size)` of a stored regular file, or `None` when it is missing or not a regular file."""
    if not STORAGE_KEY_RE.fullmatch(key):
        return None
    try:
        fd = os.open(root / key, os.O_RDONLY | _OPEN_FLAGS)
    except OSError:  # missing, or a symlink (ELOOP)
        return None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        return None
    return fd, info.st_size


def remove(root: Path, key: str) -> None:
    if STORAGE_KEY_RE.fullmatch(key):
        discard(root / key)


def sweep_tmp(root: Path, *, older_than: float | None) -> int:
    """Remove `.tmp` files older than `older_than` seconds (`None` = all: right after start-up,
    when this process has nothing in flight). Returns how many were removed."""
    removed = 0
    directory = tmp_dir(root)
    try:
        entries = list(os.scandir(directory))
    except FileNotFoundError:
        return 0
    now = time.time()
    for entry in entries:
        try:
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                continue
            if older_than is None or now - info.st_mtime > older_than:
                outside()
                os.unlink(entry.path)
                removed += 1
        except FileNotFoundError:
            continue
    return removed


def iter_stored(root: Path) -> Iterator[tuple[str, Path]]:
    """`(storage_key, path)` of every regular file under `<yyyy>/<mm>/` (no symlinks followed)."""
    try:
        years = [e for e in os.scandir(root) if re.fullmatch(r"\d{4}", e.name)]
    except FileNotFoundError:
        return
    for year in years:
        if not year.is_dir(follow_symlinks=False):
            continue
        for month in os.scandir(year.path):
            if not month.is_dir(follow_symlinks=False) or not re.fullmatch(r"\d{2}", month.name):
                continue
            for entry in os.scandir(month.path):
                key = f"{year.name}/{month.name}/{entry.name}"
                if STORAGE_KEY_RE.fullmatch(key) and entry.is_file(follow_symlinks=False):
                    yield key, Path(entry.path)


def _move(root: Path, source: Path, parts: tuple[str, ...]) -> None:
    """Rename `source` to `root/<parts>`, or raise `OSError` and leave it where it is. Never a copy
    and never over an existing file (`rename` would replace it). Only the janitor moves files here
    and keys are random, so nothing can appear between the look and the rename."""
    outside()
    source.lstat()  # a file that is gone leaves no empty folders behind
    target = root
    for part in parts[:-1]:
        target = target / part
        _ensure_dir(target)
    target = target / parts[-1]
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, "a file with that name is there already", str(target))
    os.rename(source, target)


def ensure_aside(root: Path) -> None:
    _ensure_dir(aside_dir(root))


def set_aside(root: Path, key: str, day: date) -> None:
    if not STORAGE_KEY_RE.fullmatch(key):
        raise ValueError("bad storage key")
    _move(root, root / key, (aside_dir(root).name, day.isoformat(), *key.split("/")))


def set_aside_anew(root: Path, key: str, path: Path, day: date) -> None:
    """A file that is aside already, now in the folder of `day`."""
    _move(root, path, (aside_dir(root).name, day.isoformat(), *key.split("/")))


def bring_back(root: Path, key: str, path: Path) -> None:
    if not STORAGE_KEY_RE.fullmatch(key):
        raise ValueError("bad storage key")
    _move(root, path, tuple(key.split("/")))


def iter_aside(root: Path) -> Iterator[tuple[date, str, Path]]:
    """`(day it was moved, storage_key, path)` of every file set aside (no symlinks followed)."""
    try:
        days = list(os.scandir(aside_dir(root)))
    except FileNotFoundError:
        return
    for entry in days:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry.name):
            continue
        try:
            day = date.fromisoformat(entry.name)
        except ValueError:
            continue
        if entry.is_dir(follow_symlinks=False):
            for key, path in iter_stored(Path(entry.path)):
                yield day, key, path


def prune_aside(root: Path) -> None:
    """Remove the empty folders under `.aside`; `rmdir` refuses one that still holds a file."""
    for day in aside_dir(root).glob("????-??-??"):
        for folder in (*day.glob("*/*"), *day.glob("*"), day):
            outside()
            try:
                folder.rmdir()
            except OSError:
                continue
