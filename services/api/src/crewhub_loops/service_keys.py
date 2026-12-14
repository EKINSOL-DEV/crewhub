"""CL-536 slice 6: the key FILES of a service install (`XC/secrets`), made INSIDE the API process by
`service_provision.py`. The rules are the desktop app's (`apps/desktop/sidecar/appkeys.py`, kept
apart on purpose: the sidecar is not edited before slice 8b removes it), reduced to what a service
needs:

- the secrets folder is judged by its descriptor (a real folder of ours, mode 0700, no link on the
  way) and every operation is relative to it;
- a key is `chl_` (agent, admin) or `chh_` (host) plus 43 url-safe characters, written to a
  temporary name made with O_EXCL|O_NOFOLLOW at 0600, fsynced, sealed to 0400, its sha256 taken
  from the OPEN descriptor, then installed with a rename that REFUSES an existing target
  (`renameat2` + RENAME_NOREPLACE on Linux, `renameatx_np` + RENAME_EXCL on macOS). There is no
  second way: when that rename is not there, no key is made;
- a key file that exists is never replaced, never read here, never printed. Only the digest is
  returned, to the caller that registers it.
"""

import ctypes
import hashlib
import os
import re
import secrets
import stat
import sys
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PREFIX = {"agent": "chl_", "admin": "chl_", "host": "chh_"}
OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
PENDING = ".pending-"


class KeyFileError(Exception):
    """A key file could not be made or the folder is not fit; the message is a fixed sentence."""


def open_secrets(path: Path) -> int:
    """Open the secrets folder, creating missing parts 0700, walking from `/` one component at
    a time, each step relative to the step before with O_NOFOLLOW (a link put in the way is
    refused). The final descriptor is judged (ours, no group or other bits). Every later
    operation is relative to it."""
    if not path.is_absolute() or ".." in path.parts:
        raise KeyFileError("the secrets folder must be an absolute path")
    fd = os.open("/", OPEN_DIR)
    try:
        for part in path.parts[1:]:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                nxt = os.open(part, OPEN_DIR, dir_fd=fd)
            except OSError:
                raise KeyFileError(
                    "the secrets folder cannot be opened (a link or a file is in the way)"
                ) from None
            os.close(fd)
            fd = nxt
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise KeyFileError("the secrets folder is not yours with mode 0700")
        return fd
    except BaseException:
        os.close(fd)
        raise


def key_state(directory: int, filename: str) -> str:
    """`absent`, `ok` (a regular file of ours, one name, mode exactly 0400, not a link) or `bad`
    (anything else). Looks, never opens or follows."""
    try:
        info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "bad"
    ok = (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o400
        and info.st_nlink == 1
    )
    return "ok" if ok else "bad"


def exists(directory: int, filename: str) -> bool:
    try:
        os.stat(filename, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _rename_no_replace(directory: int, source: str, target: str) -> None:
    if sys.platform == "darwin":
        function, flag = (
            getattr(
                ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True), "renameatx_np", None
            ),
            4,
        )
    else:
        function, flag = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None), 1
    if function is None:
        raise KeyFileError("this system has no rename that refuses an existing target")
    if function(directory, os.fsencode(source), directory, os.fsencode(target), flag) != 0:
        if ctypes.get_errno() == 17:  # EEXIST
            raise FileExistsError(target)
        raise KeyFileError("the key file could not be installed")


def remove_if_inode(directory: int, filename: str, inode: int) -> str:
    """Remove `filename` ONLY if it is still the very file this run made (same inode). `removed`,
    `gone`, `other` (something else is there now: left alone) or `failed` (it is ours and is still
    there). The first three mean no key of ours remains."""
    try:
        info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return "gone"
    except OSError:
        return "failed"
    if info.st_ino != inode:
        return "other"
    try:
        os.unlink(filename, dir_fd=directory)
    except FileNotFoundError:
        return "gone"
    except OSError:
        return "failed"
    return "removed"


def _install(directory: int, filename: str, content: bytes, stem: str) -> tuple[str, int]:
    """Write, seal and install the file; returns (sha256 digest, inode). If a step AFTER the rename
    fails, the file this run installed is removed again (only when it is still the very inode
    written here) and the error is raised."""
    temporary = f".{stem}.{secrets.token_hex(12)}"
    fd = os.open(
        temporary,
        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    installed, inode = False, -1
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), 0o400)
            os.fsync(out.fileno())
            data = os.pread(out.fileno(), len(content) + 1, 0)
            if data != content:
                raise KeyFileError("the key file does not hold what was written")
            digest = hashlib.sha256(data).hexdigest()
            inode = os.fstat(out.fileno()).st_ino
        _rename_no_replace(directory, temporary, filename)
        installed = True
        os.fsync(directory)
        return digest, inode
    except BaseException:
        if installed:
            remove_if_inode(directory, filename, inode)
        raise
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def make_key(directory: int, scope: str, name: str) -> tuple[str, int]:
    """Make `<scope>-<name>.key` (0400); refuses an existing file (FileExistsError). Returns (the
    sha256 digest of the key, its inode)."""
    if scope not in PREFIX or not NAME_RE.fullmatch(name):
        raise KeyFileError("a key is made for scope agent, admin or host and a plain name")
    generated = secrets.token_urlsafe(32)
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", generated) is None:
        raise KeyFileError("the generator gave an unexpected key")
    return _install(
        directory, f"{scope}-{name}.key", (PREFIX[scope] + generated).encode(), f"{scope}-{name}"
    )


def write_private(directory: int, filename: str, text: str) -> None:
    """A small non-secret file (host.id) at 0600, replaced in one rename, the folder fsynced."""
    temporary = f".{filename}.{secrets.token_hex(8)}"
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    with os.fdopen(fd, "w") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


HOST_ID_FILE = "host.id"
HOST_ID_RE = re.compile(r"hs_[0-9A-Za-z]{1,40}")


def read_host_id(directory: int) -> str | None:
    """CL-725: the host id in `host.id` (the non-secret file `write_private` made at the enrolment:
    the id, then `label=`), or None when it is missing, not a plain file of one name, or holds no
    id. Only THIS fixed name is ever opened here: never a key file."""
    try:
        fd = os.open(HOST_ID_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        first = os.read(fd, 256).decode("ascii", "replace").split("\n", 1)[0].strip()
    finally:
        os.close(fd)
    return first if HOST_ID_RE.fullmatch(first) else None


def pending_start(directory: int, scope: str, name: str) -> None:
    """Before a key is made: a private record that says WHAT is being made and when, nothing
    else (no key, no digest). Removed when the digest is registered; an interrupted run
    leaves it, and the next run reports the key as unresolved instead of trusting it."""
    write_private(
        directory,
        f"{PENDING}{scope}-{name}",
        f"scope={scope}\nname={name}\nstarted={int(time.time())}\n",
    )


def pending_exists(directory: int, scope: str, name: str) -> bool:
    return exists(directory, f"{PENDING}{scope}-{name}")


def pending_done(directory: int, scope: str, name: str) -> None:
    try:
        os.unlink(f"{PENDING}{scope}-{name}", dir_fd=directory)
    except FileNotFoundError:
        pass


class DirKeystore:
    """The `Keystore` of `service_provision` over a real secrets folder (one descriptor, everything
    relative to it)."""

    def __init__(self, path: Path) -> None:
        self.fd = open_secrets(path)

    def close(self) -> None:
        os.close(self.fd)

    def key_state(self, filename: str) -> str:
        return key_state(self.fd, filename)

    def exists(self, filename: str) -> bool:
        return exists(self.fd, filename)

    def pending_exists(self, scope: str, name: str) -> bool:
        return pending_exists(self.fd, scope, name)

    def pending_start(self, scope: str, name: str) -> None:
        pending_start(self.fd, scope, name)

    def pending_done(self, scope: str, name: str) -> None:
        pending_done(self.fd, scope, name)

    def make_key(self, scope: str, name: str) -> tuple[str, int]:
        return make_key(self.fd, scope, name)

    def remove_if_inode(self, filename: str, inode: int) -> str:
        return remove_if_inode(self.fd, filename, inode)

    def write_private(self, filename: str, text: str) -> None:
        write_private(self.fd, filename, text)

    def host_id(self) -> str | None:
        return read_host_id(self.fd)
