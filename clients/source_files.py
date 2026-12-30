"""What a source installation does to its own files: the lock, and writing a file whole (CL-926).

The lock is flock(2) on the installation folder itself. The kernel lets go of it when the last
process that holds it ends, however it ends, so nobody ever has to remove it. install-source.sh
holds it alone. A start, the server it becomes, `users`, `setup-code` and the start of the macOS
service share it, so they keep an installer out, and an installer keeps them out.

`.install-lock` stays beside it, for the programs and installers from before this lock:
- a FILE is of an installer that takes this lock; left behind without the lock, it means nothing;
- a FOLDER is of an older installer, and only a person can say whether that one still runs.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import stat
from collections.abc import Iterator
from pathlib import Path

from source_errors import Refused

MARK = ".install-lock"


@contextlib.contextmanager
def in_use(root: Path) -> Iterator[None]:
    """The installation is in use: no installer may change it until this process has ended, also
    when it becomes another program (exec) or a child that got this file lives on."""
    folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_SH | fcntl.LOCK_NB)
            held = True
        except BlockingIOError:
            raise Refused(
                "installation is being rebuilt; wait for the installer to finish"
            ) from None
        except OSError:
            held = False  # a disk without this lock: then only the mark can tell
        refuse_mark(root, held=held)
        os.set_inheritable(folder, held)
        yield
    finally:
        os.close(folder)


@contextlib.contextmanager
def alone(root: Path) -> Iterator[None]:
    """Nobody uses the installation and no installer runs, until this ends."""
    folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(
                "CrewHub is running, or another crewhub command or an installer is still busy. Stop"
                " it first; nothing was changed"
            ) from None
        except OSError as exc:
            raise Refused(f"this disk cannot lock {root}; nothing was changed") from exc
        refuse_mark(root, held=True)
        yield
    finally:
        os.close(folder)


def refuse_mark(root: Path, *, held: bool) -> None:
    mark = root / MARK
    try:
        ours = stat.S_ISREG(mark.lstat().st_mode)
    except FileNotFoundError:
        return
    if held and ours:
        return  # its installer was killed: it would hold the lock
    raise Refused(
        "installation is being rebuilt; wait for the installer to finish. If none is "
        f"running, a power cut left {mark}: remove it"
    )


def to_disk(descriptor: int) -> None:
    """Until it is on the disk itself: on a Mac fsync stops at the disk's own memory."""
    full = getattr(fcntl, "F_FULLFSYNC", None)
    if full is not None:
        with contextlib.suppress(OSError):  # not every disk knows it
            fcntl.fcntl(descriptor, full)
            return
    os.fsync(descriptor)


def write_whole(path: Path, text: str) -> None:
    """The old file or the new one, never a part. Only under the installer's lock: one writer."""
    beside = path.with_name(f".{path.name}.new")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    with open(os.open(beside, flags, 0o600), "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        to_disk(file.fileno())
    beside.replace(path)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        to_disk(folder)
    finally:
        os.close(folder)
