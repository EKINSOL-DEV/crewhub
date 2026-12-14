"""Key files for the desktop app (CL-297 S5): the work of `scripts/gen-agent-key.sh`, in this program, because the app has no bash and no system python.

The same rules as the script, line for line in intent:
- the secrets folder is judged by its descriptor (a real folder of ours, mode 0700, no link on the way) and every operation is relative to it;
- a key is `chl_` (agent, admin) or `chh_` (host) plus 43 url-safe characters, written to a temporary name made with O_EXCL|O_NOFOLLOW at 0600,
  fsynced, sealed to 0400, its sha256 taken from the OPEN descriptor, then installed with a rename that REFUSES an existing target
  (`renameatx_np` + RENAME_EXCL on macOS, `renameat2` + RENAME_NOREPLACE on Linux). There is no second way: when that rename is not there, no key is made.
- a key file that exists is never replaced, never read here, never printed. Only the digest is returned, to the caller that registers it.
"""

import ctypes
import hashlib
import os
import re
import secrets
import stat
import time
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PREFIX = {"agent": "chl_", "admin": "chl_", "host": "chh_"}
OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class KeyError_(Exception):
    """A key file could not be made or the folder is not fit; the message is a fixed sentence."""


RECORD = "keys.json"
RECORD_MAX = 1024
_PINNED: dict[str, int] = {}


def pin(path: str, fd: int) -> None:
    """The descriptor the data folder was CHECKED through (entry.claim_data_dir): `secrets_dir` uses a copy of it instead of reopening the pathname."""
    _PINNED[path] = fd


def old_shared_dir() -> Path:
    """The folder a checkout install uses. The app NEVER reads, writes or deletes anything in it (CL-326); this name is only what a caller without a data folder
    (a script, a test) gets from `secrets_dir(None)`."""
    return Path.home() / ".config" / "crewhub-loops" / "secrets"


def own_dir(data: Path) -> Path:
    return data / "secrets"


def _checked_data_fd(data: Path) -> int:
    """A copy of the descriptor the data folder was checked through, when that descriptor is still the folder (same device and inode, a directory); else the folder
    opened without following a link."""
    pinned = _PINNED.get(str(data))
    if pinned is not None:
        try:
            info = os.fstat(pinned)
            now = os.lstat(data)
            if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == (now.st_dev, now.st_ino):
                return os.dup(pinned)
        except OSError:
            pass
        _PINNED.pop(str(data), None)
    return os.open(data, OPEN_DIR)


def _read_record(data_fd: int) -> bytes | None:
    """`keys.json` opened RELATIVE to the data folder's descriptor, without following a link: a regular file of ours, mode exactly 0600, one name, at most
    RECORD_MAX bytes. None when it is absent; KeyError_ on anything else (nothing is changed)."""
    try:
        fd = os.open(RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=data_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise KeyError_("the keys record in the data folder is not valid: nothing was changed") from exc
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size > RECORD_MAX
        ):
            raise KeyError_("the keys record in the data folder is not valid: nothing was changed")
        return os.read(fd, RECORD_MAX + 1)
    finally:
        os.close(fd)


def _write_record(data_fd: int, body: bytes) -> None:
    """Publish `keys.json` whole or not at all: a temporary name (O_EXCL, 0600, fchmod, fsync) in the same folder, then ONE rename onto the final name (no second link
    is ever visible, a crash leaves only the temporary), the folder fsynced. Two writers write the same bytes; the later rename replaces an identical file."""
    temp = f".{RECORD}.{os.getpid()}.{secrets.token_hex(4)}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=data_fd)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, body)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.rename(temp, RECORD, src_dir_fd=data_fd, dst_dir_fd=data_fd)
    except OSError:
        os.unlink(temp, dir_fd=data_fd)
        raise
    os.fsync(data_fd)


def secrets_dir(data: Path | None = None, *, record: bool = True) -> Path:
    """The folder of this app's keys. With a data folder (the app): ALWAYS `<data>/secrets`, recorded once in `<data>/keys.json` (CL-335). The old shared
    folder is never read, written or deleted, and `CREWHUB_SECRETS_DIR` of a person's shell does not decide. The record can name only that one path; anything
    else (a planted file, a link, another mode, a second name) is refused. Without a data folder (a script, a test): `CREWHUB_SECRETS_DIR`, else the old
    default. `record=False` only looks (a mode that has not judged the data folder yet writes nothing)."""
    if data is None:
        given = os.environ.get("CREWHUB_SECRETS_DIR")
        return Path(given) if given else old_shared_dir()
    chosen = own_dir(data)
    if not data.is_dir():
        return chosen
    try:
        data_fd = _checked_data_fd(data)
    except OSError as exc:
        raise KeyError_("the data folder cannot be opened") from exc
    try:
        raw = _read_record(data_fd)
        if raw is not None:
            import json

            try:
                named = json.loads(raw).get("secrets")
            except (ValueError, AttributeError):
                named = None
            if named != str(chosen):
                raise KeyError_("the keys record in the data folder is not valid: nothing was changed")
            return chosen
        if record:
            import json

            try:
                _write_record(data_fd, (json.dumps({"v": 1, "secrets": str(chosen)}) + "\n").encode())
            except OSError as exc:
                raise KeyError_("the keys record could not be written") from exc
            if _read_record(data_fd) is None:
                raise KeyError_("the keys record could not be written")
        return chosen
    finally:
        os.close(data_fd)


def open_secrets(path: Path) -> int:
    """Open the secrets folder, creating missing parts 0700, by walking from `/` one component at a time: every step is `mkdir`/`open` RELATIVE to the
    descriptor of the step before, with O_NOFOLLOW, so a link put in the way is refused (no check by path, then use by path). Then the final
    descriptor is judged (ours, no group or other bits). Returns it; every later operation is relative to it."""
    if not path.is_absolute() or ".." in path.parts:
        raise KeyError_("the secrets folder must be an absolute path")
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
                raise KeyError_(
                    "the secrets folder cannot be opened (a link or a file is in the way)"
                ) from None
            os.close(fd)
            fd = nxt
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise KeyError_("the secrets folder is not yours with mode 0700")
        return fd
    except BaseException:
        os.close(fd)
        raise


def key_state(directory: int, filename: str) -> str:
    """`absent`, `ok` (a regular file of ours, one name, mode exactly 0400, not a link) or `bad` (anything else). Looks, never opens or follows."""
    try:
        info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "bad"
    if (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o400
        and info.st_nlink == 1
    ):
        return "ok"
    return "bad"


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
        raise KeyError_("this system has no rename that refuses an existing target")
    if function(directory, os.fsencode(source), directory, os.fsencode(target), flag) != 0:
        number = ctypes.get_errno()
        if number == 17:  # EEXIST
            raise FileExistsError(target)
        raise KeyError_("the key file could not be installed")


def exists(directory: int, filename: str) -> bool:
    try:
        os.stat(filename, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _install(directory: int, filename: str, content: bytes, mode_name: str) -> tuple[str, int]:
    """Write, seal and install the file; returns (sha256 digest, inode). If a step AFTER the rename fails (the folder's fsync), the file this run
    installed is removed again (only when it is still the very inode written here) and the error is raised."""
    temporary = f".{mode_name}.{secrets.token_hex(12)}"
    fd = os.open(
        temporary,
        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    installed = False
    inode = -1
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), 0o400)
            os.fsync(out.fileno())
            data = os.pread(out.fileno(), len(content) + 1, 0)
            if data != content:
                raise KeyError_("the key file does not hold what was written")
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
    """Make `<scope>-<name>.key` (0400) in the folder; refuses an existing file (FileExistsError). Returns (the sha256 digest of the key, its inode)."""
    if scope not in PREFIX or not NAME_RE.fullmatch(name):
        raise KeyError_("a key is made for scope agent, admin or host and a plain name")
    generated = secrets.token_urlsafe(32)
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", generated) is None:
        raise KeyError_("the generator gave an unexpected key")
    return _install(
        directory, f"{scope}-{name}.key", (PREFIX[scope] + generated).encode(), f"{scope}-{name}"
    )


def make_raw_file(directory: int, filename: str, size: int = 32) -> tuple[str, int]:
    """`plugin-secrets.key`: `size` random bytes, 0400, never replaced, never read here."""
    return _install(directory, filename, secrets.token_bytes(size), "raw")


def remove_if_inode(directory: int, filename: str, inode: int) -> str:
    """Remove `filename` ONLY if it is still the very file this run made (same inode). Returns `removed`, `gone` (nothing there any more), `other`
    (something else is there now: it is not ours and is left alone) or `failed` (it is ours and is still there). The first three mean no key of
    ours remains; `failed` means one does."""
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


PENDING = ".pending-"


def pending_start(directory: int, scope: str, name: str) -> None:
    """Before a key is made: a private record (0600) that says WHAT is being made and when, nothing else: no key, no digest, no inode. It is removed
    when the digest is registered. If a run is interrupted in between, the next run finds it and reports the key as unresolved instead of trusting it."""
    text = f"scope={scope}\nname={name}\nstarted={int(time.time())}\n"
    write_private(directory, f"{PENDING}{scope}-{name}", text)


def pending_exists(directory: int, scope: str, name: str) -> bool:
    return exists(directory, f"{PENDING}{scope}-{name}")


def pending_done(directory: int, scope: str, name: str) -> None:
    try:
        os.unlink(f"{PENDING}{scope}-{name}", dir_fd=directory)
    except FileNotFoundError:
        pass


def write_private(directory: int, filename: str, text: str) -> None:
    """A small non-secret file (host.id) at 0600, replaced in one rename."""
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
    os.fsync(
        directory
    )  # the entry itself is durable before the caller goes on (the pending note must outlive a power cut that keeps the key)
