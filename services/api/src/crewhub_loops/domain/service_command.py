"""CL-536 slice 6 (design note §6a, `/api/desktop/command`): which `crewhub` command answers on a
SERVICE install, and the owner's yes to replace a dead one.

The wrapper is `~/.local/bin/crewhub`, written by `crewhub service install`
(`clients/service_cmd.py`): a two-line shell script that runs the ACTIVE release's own python and
`clients/crewhub.py`. The states are the desktop app's (`ours`, `dead_wrapper`, `foreign`):
- `ours`: byte for byte the wrapper this install would write;
- `dead_wrapper`: carries the service wrapper's mark but names a program that is gone (a folder
  that was moved or removed): the owner may have it replaced;
- `foreign`: anything else (another program, a link, a file somebody made): NEVER replaced here.
  The file is opened without following a link and judged on its descriptor; the replace changes
  ONLY a file that is still exactly the one the card showed (its fingerprint: sha256, device,
  inode, size) and still a dead wrapper, writes the new one under a name nobody had and renames it
  over, in one step. Nothing else is touched; the answer is the state read again. The program is
  not run: the API itself does this, there is no second program to ask.
"""

import hashlib
import os
import re
import secrets
import stat
from pathlib import Path

from crewhub_loops.contracts.desktop import CommandOut
from crewhub_loops.fault_record import outside

MARK = "crewhub-service wrapper"
MAX_BYTES = 4096
STALE = "The file is not the one that was shown. Nothing was changed."
NOT_REPLACED = "It was not replaced. Nothing was changed."
UNSAFE = (
    "This computer's folders have a name the command cannot be written with. Nothing was changed."
)
# the SAME rule as `clients/service_cmd.py` SAFE_PATH (a test pins both alike):
# what may be written into the wrapper, which a shell runs
SAFE_PATH = re.compile(r"[A-Za-z0-9._/+@:=,~-]+")
_EXEC = re.compile(r'^exec "(/[^"\n]*)" "(/[^"\n]*)" "\$@"$', re.MULTILINE)


def wrapper_path(home: Path) -> Path:
    return home / ".local" / "bin" / "crewhub"


def state_dir(home: Path) -> Path:
    """XS, the install's state folder: its socket is XS/run/api.sock."""
    return home / ".local" / "state" / "crewhub-loops"


def folders(home: Path) -> tuple[Path, Path]:
    """(XS, XC): the install's state folder and its config folder (its keys are in XC/secrets)."""
    return state_dir(home), home / ".config" / "crewhub-loops"


def paths_safe(home: Path, xd: Path) -> bool:
    return all(
        p.is_absolute() and ".." not in p.parts and SAFE_PATH.fullmatch(str(p))
        for p in (xd, *folders(home))
    )


def wrapper_body(xd: Path, xs: Path, xc: Path) -> str:
    """The same lines `crewhub service install` writes (`clients/service_cmd.py`); a test
    compares them. A path with a space, quote, `$`, backquote or backslash is never written in
    (the shell would run it): the callers check `paths_safe` first, and this refuses too."""
    if not all(SAFE_PATH.fullmatch(str(p)) for p in (xd, xs, xc)):
        raise ValueError("unsafe path")
    python, program = f"{xd}/current/.venv/bin/python", f"{xd}/current/clients/crewhub.py"
    return (
        f'#!/bin/sh\n# {MARK} (CL-536)\nCREWHUB_SOCKET="${{CREWHUB_SOCKET:-{xs}/run/api.sock}}"\n'
        f"export CREWHUB_SOCKET\n"
        f'CREWHUB_SECRETS_DIR="${{CREWHUB_SECRETS_DIR:-{xc}/secrets}}"\n'
        f"export CREWHUB_SECRETS_DIR\n"
        f'exec "{python}" "{program}" "$@"\n'
    )


def _line(xd: Path, xs: Path, xc: Path) -> str:
    """Target this service even in a shell configured for a different install.
    An empty loopback port makes the CLI use the socket on both macOS and Linux."""
    return (
        f'CREWHUB_LOOPBACK_PORT= CREWHUB_SOCKET="{xs}/run/api.sock" '
        f'CREWHUB_SECRETS_DIR="{xc}/secrets" '
        f'"{xd}/current/.venv/bin/python" "{xd}/current/clients/crewhub.py" doctor --report'
    )


def _fingerprint(raw: bytes, info: os.stat_result) -> str:
    return f"{hashlib.sha256(raw).hexdigest()}:{info.st_dev}:{info.st_ino}:{info.st_size}"


def _read(path: Path) -> tuple[bytes, os.stat_result] | str:
    """(the bytes, the stat) of a plain file of ours, or a word: `missing`, `link` (anything that is
    not a plain file of ours, a link included), `unreadable`."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "link"  # ELOOP (a link) or ENXIO and the like: not a file we can call ours
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            return "link"
        if info.st_size > MAX_BYTES:
            return "unreadable"
        return os.read(fd, MAX_BYTES + 1), info
    except OSError:
        return "unreadable"
    finally:
        os.close(fd)


def view(home: Path, xd: Path) -> CommandOut:
    path = wrapper_path(home)
    safe = paths_safe(home, xd)
    line = _line(xd, *folders(home)) if safe else None
    found = _read(path)
    if isinstance(found, str):
        if found == "missing":
            return CommandOut(file="missing")
        if found == "unreadable":
            return CommandOut(file="unreadable")
        return CommandOut(file="ok", state="foreign", path=str(path), line=line)
    raw, info = found
    text = raw.decode("utf-8", "replace")
    if safe and text == wrapper_body(xd, *folders(home)):
        return CommandOut(file="ok", state="ours", path=str(path), line=line)
    if MARK in text:
        named = _EXEC.search(text)
        target = named.group(1) if named else None
        if target is not None and not os.path.exists(target):
            return CommandOut(
                file="ok",
                state="dead_wrapper",
                path=str(path),
                line=line,
                target=target[:1000],
                fingerprint=_fingerprint(raw, info),
                size=info.st_size or None,
                modified=int(info.st_mtime) or None,
            )
    return CommandOut(file="ok", state="foreign", path=str(path), line=line)


def replace_dead_wrapper(home: Path, xd: Path, fingerprint: str) -> CommandOut:
    before = view(home, xd)
    if not paths_safe(home, xd):
        return before.model_copy(update={"message": UNSAFE})
    if before.state != "dead_wrapper" or before.fingerprint != fingerprint:
        return before.model_copy(update={"message": STALE})
    path = wrapper_path(home)
    folder = path.parent
    temp = folder / f".crewhub.{secrets.token_hex(6)}.tmp"
    outside()
    try:
        fd = os.open(
            temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o755
        )
        try:
            os.write(fd, wrapper_body(xd, *folders(home)).encode())
            os.fchmod(fd, 0o755)
            os.fsync(fd)
        finally:
            os.close(fd)
        again = _read(
            path
        )  # the file is still exactly the one that was shown, right before the rename
        if isinstance(again, str) or _fingerprint(again[0], again[1]) != fingerprint:
            os.unlink(temp)
            return view(home, xd).model_copy(update={"message": STALE})
        os.rename(temp, path)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        return view(home, xd).model_copy(update={"message": NOT_REPLACED})
    return view(home, xd)
