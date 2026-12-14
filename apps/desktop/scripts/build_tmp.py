#!/usr/bin/env python3
"""The build's private temp folder, made and removed by descriptor (CL-361; build-tmp.sh calls this file).

  build_tmp.py make BASE         prints "<path>\\t<token>": a new folder BASE/crewhub-build.<6 letters or digits>, mode 0700, with a marker file inside that holds a random token
  build_tmp.py clean PATH        the token on STDIN (not on the command line: ps shows that to other accounts); removes that folder if, and only if, it is the one `make` made. Exit 0 when it
                                 decided (removed, or left alone with one line on stderr), 1 when it failed unexpectedly (one line on stderr; the caller says so too)

Why not a device:inode check (CL-323): a folder that is removed and replaced can get the same inode number back, and between a check by name and an `rm` by name the path can be swapped. Here
  * IDENTITY is a random 128-bit token written into the folder at creation (`.crewhub-build-owner`, O_EXCL|O_NOFOLLOW) and kept by the caller. A folder at the same path that did not get it from `make`
    (a recycled inode included: the number can come back, the token cannot) is not ours and nothing in it is touched.
  * There is no gap between the check and the delete: the folder is opened ONCE (O_NOFOLLOW|O_DIRECTORY), the owner, the mode and the token are checked on that descriptor, and every child is removed
    relative to it (unlinkat), so a swap of the path after the open changes nothing about what is deleted.
  * NOTHING ON ANOTHER DEVICE OR MOUNT is touched (the outside review, PR 711: O_NOFOLLOW stops links, not mounts): before it descends into a child folder it opens it (O_NOFOLLOW|O_DIRECTORY, relative to
    the parent) and compares its st_dev with the made folder's; on Linux it also reads /proc/self/mountinfo once and leaves every folder that is a mount point (a bind mount on the same device
    included), and (CL-367) compares the MOUNT ID of the opened child (`mnt_id:` in /proc/self/fdinfo/<fd>) with the made folder's, so a bind mount made AFTER the list was read and before the child was
    opened (same st_dev, no entry in the list) is never entered either. On Linux the made folder's own mount id MUST be readable: if it is not (no such line, an unreadable or malformed fdinfo) the
    walk refuses and enters and deletes nothing; a child whose id cannot be read is left. Only macOS (no fdinfo, no bind mounts) takes the separate, explicit branch: st_dev and O_NOFOLLOW. Such a child is left where it is, named in ONE line, and the folder is not removed (it is not empty). macOS has no bind
    mounts: st_dev is enough there.
  * The one step that goes by NAME is the last: `rmdir` of the (by then empty) folder in its parent. It can only remove an EMPTY folder, so a replacement that holds anything survives; an empty
    replacement at the exact path of our own random name is the only thing it could take, and it holds nothing.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import stat
import sys

MARKER = ".crewhub-build-owner"
NAME = re.compile(r"crewhub-build\.[A-Za-z0-9]{6}")
TOKEN = re.compile(r"[0-9a-f]{32}")
ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def make(base: str) -> tuple[str, str]:
    if stat.S_ISLNK(os.lstat(base).st_mode):  # the caller (build-tmp.sh) already refuses a link; the one string it was given is not followed here either
        raise OSError("the base %s is a link" % base)
    token = secrets.token_hex(16)
    for _ in range(100):
        path = os.path.join(base, "crewhub-build." + "".join(secrets.choice(ALPHABET) for _ in range(6)))
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            continue
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            marker = os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(marker, "w") as handle:
                handle.write(token)
        except OSError:
            os.close(fd)
            os.rmdir(path)
            raise
        os.close(fd)
        return path, token
    raise OSError("no free crewhub-build.* name")


def _mount_points(root_real: str) -> set[str]:
    """The mount points below `root_real` (Linux: /proc/self/mountinfo, field 5, octal-escaped); an empty set where the file does not exist (macOS: st_dev is enough)."""
    found: set[str] = set()
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                fields = line.split(" ")
                if len(fields) > 4:
                    point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
                    if point.startswith(root_real.rstrip("/") + "/"):
                        found.add(point)
    except OSError:
        pass
    return found


def _has_bind_mounts() -> bool:
    """False only on macOS, which has no bind mounts and no fdinfo: there st_dev and O_NOFOLLOW are the whole check. Every other platform must give a mount id."""
    return sys.platform != "darwin"


def mount_id(fd: int) -> int | None:
    """CL-367: the mount id of the OPEN descriptor (Linux: the `mnt_id:` line of /proc/self/fdinfo/<fd>), or None where there is none (macOS has no bind mounts) or it cannot be read."""
    try:
        with open("/proc/self/fdinfo/%d" % fd, encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("mnt_id:"):
                    return int(line.split(":", 1)[1])
    except (OSError, ValueError):
        pass
    return None


def _remove_children(fd: int, here: str, dev: int, mounts: set[str], left: list[str], stat_dev, keep: str = "", mnt_of=mount_id, root_mnt: int | None = None) -> None:
    """Everything below the folder open as `fd` (its real path `here`), relative to it; links are removed, never followed; a child folder on another device, with another mount id, or a mount point is left alone and named in `left`."""
    with os.scandir(fd) as entries:
        names = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
    for name, is_dir in names:
        if name == keep:
            continue
        where = os.path.join(here, name)
        if is_dir:
            try:
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as error:
                left.append("%s (%s)" % (where, error.strerror))
                continue
            try:
                if stat_dev(os.fstat(child)) != dev or where in mounts or (root_mnt is not None and mnt_of(child) != root_mnt):  # a different mount id is never entered (None = unreadable, not equal either)
                    left.append("%s (another device or a mount point)" % where)
                    continue
                _remove_children(child, where, dev, mounts, left, stat_dev, mnt_of=mnt_of, root_mnt=root_mnt)
            finally:
                os.close(child)
            try:
                os.rmdir(name, dir_fd=fd)
            except OSError:
                if not any(item.startswith(where + "/") or item.startswith(where + " ") for item in left):
                    left.append("%s (could not be removed)" % where)
        else:
            try:
                os.unlink(name, dir_fd=fd)
            except OSError as error:
                left.append("%s (%s)" % (where, error.strerror))


def clean(path: str, token: str, _after_check=None, _mounts=None, _stat_dev=None, _mount_id=None, _after_mounts=None) -> str:
    """Returns "" when the folder was removed, else the reason it was left alone. `_after_check`, `_mounts`, `_stat_dev`, `_mount_id` and `_after_mounts` (runs between the mount list and the walk) are hooks for the test only; the command line never passes them."""
    parent, name = os.path.split(path)
    if not (os.path.isabs(path) and NAME.fullmatch(name) and TOKEN.fullmatch(token) and parent and "/../" not in path and "/./" not in path and "//" not in path):
        return "not the shape make() gives"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        return "cannot open it (%s)" % error.strerror
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            return "not a private folder of ours"
        try:
            marker = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        except OSError:
            return "no owner marker: not the folder make() made"
        try:
            found = os.read(marker, 64).decode("ascii", "replace")
        finally:
            os.close(marker)
        if not hmac.compare_digest(found, token):
            return "another run's marker: not the folder this run made"
        if _after_check is not None:
            _after_check()
        here = os.path.realpath("/proc/self/fd/%d" % fd) if os.path.isdir("/proc/self/fd") else os.path.realpath(path)
        mnt_of = _mount_id or mount_id
        root_mnt = mnt_of(fd)
        if root_mnt is None and _has_bind_mounts():
            return "cannot read the mount id of the folder: nothing was entered or deleted"
        mounts = _mounts if _mounts is not None else _mount_points(here)
        if _after_mounts is not None:
            _after_mounts()
        left: list[str] = []
        _remove_children(fd, here, info.st_dev, mounts, left, _stat_dev or (lambda st: st.st_dev), keep=MARKER, mnt_of=mnt_of, root_mnt=root_mnt)  # every step relative to the descriptor we checked; the marker goes last
        if left:
            return "left in place, the folder is not removed (its marker stays, so a later run can still prove it is ours): " + "; ".join(left[:3]) + (" ..." if len(left) > 3 else "")
        os.unlink(MARKER, dir_fd=fd)
        try:
            parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return "emptied; its parent could not be opened"
        try:
            os.rmdir(name, dir_fd=parent_fd)  # by name, but only an EMPTY folder can go
        except OSError:
            return "emptied; the folder itself was replaced and holds something else: left alone"
        finally:
            os.close(parent_fd)
        return ""
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "make":
        try:
            path, token = make(argv[2])
        except OSError as error:
            print("build_tmp: %s" % error, file=sys.stderr)
            return 1
        sys.stdout.write("%s\t%s\n" % (path, token))
        return 0
    if len(argv) == 3 and argv[1] == "clean":
        token = sys.stdin.readline().strip()
        try:
            why = clean(argv[2], token)
        except Exception as error:  # noqa: BLE001 - nothing may be half-reported: say it, and the caller says it too
            print("build_tmp: %s: the cleanup failed unexpectedly (%s: %s); nothing more was done" % (argv[2], type(error).__name__, error), file=sys.stderr)
            return 1
        if why:
            print("build_tmp: %s: %s" % (argv[2], why), file=sys.stderr)
        return 0
    print("usage: build_tmp.py make BASE | clean PATH  (token on stdin)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
