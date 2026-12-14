#!/usr/bin/env python3
"""The install logic of `crewhub skill install` (stdlib only; crewhub.py is a thin caller).

A skill is fetched from `GET /api/skills/<name>` (optionally pinned with `?version=N`) and its sha256 is
recomputed here with the server's algorithm. `--dest` is always explicit (no default directory, no environment
variable is read). The destination is opened one path component at a time with O_NOFOLLOW, so a symlink anywhere
on the path is refused, and every later operation goes through that directory descriptor, so a later swap of an
ancestor cannot redirect a write. The new copy is written to a staging directory and swapped in with
renameat2(RENAME_EXCHANGE): `<dest>/<name>` is never absent once installed, and a start after an interruption
restores a complete leftover or removes an incomplete one before it does anything else.
"""

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

TARGETS = ("claude", "codex", "opencode")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
FILE_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*\Z")
MARKER = ".crewhub-skill.json"


class SkillError(Exception):
    pass


def skill_hash(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path, data in sorted(files.items()):
        digest.update(path.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    return digest.hexdigest()


def check(name: str, payload: Any) -> tuple[int, str, dict[str, bytes]]:
    """Validate one API answer; return (version, sha256, files)."""
    try:
        if payload["name"] != name:
            raise SkillError("the answer is for another skill")
        version, sha = payload["version"], payload["sha256"]
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise SkillError("the answer has no valid version")
        files: dict[str, bytes] = {}
        for entry in payload["files"]:
            path = entry["path"]
            if (
                not isinstance(path, str)
                or not FILE.fullmatch(path)
                or path in files
                or path == MARKER
            ):
                raise SkillError("the answer names a path outside the skill directory")
            files[path] = entry["content"].encode("utf-8")
    except (KeyError, TypeError, AttributeError, UnicodeError):
        raise SkillError("the API answered with something that is not a skill") from None
    if not files:
        raise SkillError("the skill has no files")
    if skill_hash(files) != sha:
        raise SkillError("the sha256 of the files does not match the answer; nothing written")
    return version, sha, files


O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
RENAME_EXCHANGE = 2  # Linux, renameat2
RENAME_SWAP = 2  # macOS, renameatx_np (<sys/stdio.h>: RENAME_SWAP 0x2, RENAME_EXCL 0x4)
MACOS_LIBC = "/usr/lib/libSystem.B.dylib"  # the system library by its full name (it is in the system's sealed cache)
LOCK_WAIT = 30.0  # seconds to wait for another install of the same destination
LOCK_POLL = 0.2
def exchange(dir_fd: int, first: str, second: str) -> None:
    """Swap two names in one directory atomically: Linux renameat2 with RENAME_EXCHANGE, as always; macOS, which has no renameat2,
    renameatx_np with RENAME_SWAP (CL-208), taken from the system library by its full name and not from whatever the process has loaded.
    One call, chosen by the system: both swap or do nothing, and when it fails there is no second way."""
    if sys.platform == "darwin":
        fn, flag = getattr(ctypes.CDLL(MACOS_LIBC, use_errno=True), "renameatx_np", None), RENAME_SWAP
    else:
        fn, flag = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None), RENAME_EXCHANGE
    if fn is None:
        raise SkillError("an atomic swap needs renameat2 (Linux, glibc 2.28 or newer) or renameatx_np (macOS)")
    if fn(dir_fd, first.encode(), dir_fd, second.encode(), flag) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def ancestor_writable_ok(path: str, mode: int, uid: int, gid: int, platform: str) -> bool:
    """CL-384: may the ANCESTOR folder `path` (judged on its OPENED descriptor: `mode`, `uid`, `gid`) be part of the route to hostpath.py although it is writable by group or others?
    Yes for a sticky folder (as before: others cannot replace an entry they do not own), and for EXACTLY ONE more: on macOS, `/Applications` (the whole string, never a prefix), owned by root AND group 80
    (`admin`), writable by the group but NOT by others. Why: `/Applications` is root:admin 0775 on every Mac, and the admin group can become root anyway (sudo), so it adds no power over this
    check; without this every `crewhub` command refused when the app was installed there. Every other ancestor, and the folder that HOLDS hostpath.py (judged separately, after the walk), stay
    strict. The same function, word for word, is in clients/crewhub.py, clients/crewhub_host.py and clients/crewhub_skill.py (a test compares the three)."""
    permissions = stat.S_IMODE(mode)
    if not permissions & 0o022 or permissions & 0o1000:
        return True
    return platform == "darwin" and path == "/Applications" and uid == 0 and gid == 80 and not permissions & 0o002


def dir_problem(info: os.stat_result, uid: int, last: bool, path: str = "") -> str | None:
    """Why a directory on the path is not trusted, or None. Every directory on the path must be owned by
    the current user or by root, and not writable by group or others. The destination itself must be
    the current user's. A root-owned sticky directory (`/tmp`) is fine as an ancestor: others cannot
    rename or replace an entry they do not own. CL-385: so is `/Applications` on macOS, as an ancestor only
    (`ancestor_writable_ok`: the admin group can become root anyway); `path` is the directory's absolute path."""
    if last and info.st_uid != uid:
        return "must be owned by you"
    if info.st_uid not in (uid, 0):
        return "is owned by another user"
    if info.st_mode & 0o022:
        sticky = bool(info.st_mode & stat.S_ISVTX)
        accepted = not last and (
            (info.st_uid == 0 and sticky)
            or (not sticky and ancestor_writable_ok(path, info.st_mode, info.st_uid, info.st_gid, sys.platform))
        )
        if not accepted:
            return "is writable by group or others"
    return None


def open_dest(dest: str) -> int:
    """A descriptor for the destination. Refuses a symlink or a non-directory anywhere on the path, and any
    directory on it (root and every ancestor included) that is not owned by you or root or is writable by
    group or others."""
    root = Path(dest)
    if not root.is_absolute() or ".." in root.parts:
        raise SkillError("--dest must be an absolute path without '..'")
    uid = os.getuid()
    fd = os.open("/", O_DIR)
    try:
        parts = root.parts[1:]
        problem = dir_problem(os.fstat(fd), uid, not parts, "/")
        if problem:
            raise SkillError(f"the directory / {problem}")
        for index, part in enumerate(parts):
            try:
                child = os.open(part, O_DIR, dir_fd=fd)
            except OSError:
                raise SkillError(
                    "--dest must be an existing directory with no symlink anywhere on its path"
                ) from None
            os.close(fd)
            fd = child
            problem = dir_problem(os.fstat(fd), uid, index == len(parts) - 1, "/" + "/".join(parts[: index + 1]))
            if problem:
                raise SkillError(
                    f"the directory {'/'.join(parts[: index + 1])} on the --dest path {problem}"
                )
    except BaseException:
        os.close(fd)
        raise
    return fd


def _lstat(dir_fd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def lock(dest_fd: int) -> None:
    """One install at a time per destination: a non-blocking exclusive flock, retried for LOCK_WAIT seconds,
    then a clear error (never an endless wait). The lock is released when the descriptor closes."""
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(dest_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno in (errno.EBADF, errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP):
                raise SkillError(
                    "--dest does not support locking (a network filesystem?); use a local directory"
                ) from None
            if not isinstance(exc, BlockingIOError):
                raise
            if time.monotonic() >= deadline:
                raise SkillError(
                    f"another install of this --dest is still running after {LOCK_WAIT:g} s; try again later"
                ) from None
            time.sleep(LOCK_POLL)


def recover(
    dest_fd: int, name: str, target: str | None = None, pin: int | None = None
) -> list[str]:
    """Before anything else: put a complete leftover back when the installation is missing and it is for the
    requested target and pin; remove every incomplete leftover. A complete leftover that is not restored
    (another target or version) is kept and returned: the caller removes it only AFTER the new install
    succeeded, so a failed install never destroys the only complete copy."""
    prefix = f".{name}.new-"
    leftovers = sorted(entry for entry in os.listdir(dest_fd) if entry.startswith(prefix))
    final = _lstat(dest_fd, name)
    if final is not None and not stat_isdir(final):
        raise SkillError(f"{name} in --dest is not a plain directory; refused")
    if final is not None and not _ours(dest_fd, name):
        # CL-271: an install replaces only a folder that carries the marker a previous install wrote; anything else of that name is not ours to replace (both roads: online and --from-dir end here)
        raise SkillError(f"{name} in --dest is not a skill that crewhub installed (it has no {MARKER}); refused: move it away or install into another --dest")
    complete: dict[str, dict[str, Any]] = {
        entry: marker for entry in leftovers if (marker := _complete(dest_fd, entry, name))
    }
    if final is None:
        for entry in reversed(leftovers):
            marker = complete.get(entry)
            if marker and target in (None, marker["target"]) and pin in (None, marker["version"]):
                os.rename(entry, name, src_dir_fd=dest_fd, dst_dir_fd=dest_fd)
                del complete[entry]
                break
    for entry in leftovers:
        if entry not in complete and _lstat(dest_fd, entry) is not None and entry != name:
            remove(dest_fd, entry)
    return [entry for entry in leftovers if entry in complete]


def remove(dest_fd: int, entry: str) -> None:
    info = _lstat(dest_fd, entry)
    if info is not None and stat_isdir(info):
        shutil.rmtree(entry, dir_fd=dest_fd)
    elif info is not None:
        os.unlink(entry, dir_fd=dest_fd)  # a file or a symlink: removed, never followed


def stat_isdir(info: os.stat_result) -> bool:
    import stat

    return stat.S_ISDIR(info.st_mode)


MAX_FILE_BYTES = 1 << 20  # one file of a leftover
MAX_TREE_BYTES = 4 << 20  # all files of a leftover
MAX_TREE_FILES = 64
MAX_TREE_DEPTH = 4
MAX_MARKER_BYTES = 4096


def _read_checked(dir_fd: int, entry: str, budget: dict[str, int], limit: int) -> bytes | None:
    """Open one entry of a leftover for reading only after it proved harmless, else None (the leftover is then
    discarded). The open is relative to the checked directory descriptor, never follows a symlink and never
    blocks (a FIFO swapped in after the lstat opens at once and is rejected by the fstat). The descriptor
    must be a regular file with one link (a hard link to something outside is refused), owned by the current
    user, and inside the size bounds. Only then is it read."""
    import stat

    try:
        fd = os.open(
            entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd
        )
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_size > limit
            or budget["files"] >= MAX_TREE_FILES
            or budget["bytes"] + info.st_size > MAX_TREE_BYTES
        ):
            return None
        budget["files"] += 1
        data = _read_fd(fd, limit)
        if data is None or budget["bytes"] + len(data) > MAX_TREE_BYTES:
            return None
        budget["bytes"] += len(data)  # what was really read, not what the size said
        return data
    except OSError:
        return None
    finally:
        os.close(fd)


def _read_fd(fd: int, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:  # it grew while we read
            return None
        chunks.append(chunk)


def _read_tree(
    dir_fd: int, budget: dict[str, int], prefix: str = "", depth: int = 0
) -> dict[str, bytes] | None:
    """Every regular file below a directory, or None when anything else (a symlink, a special file, a hard
    link, another owner, too big, too many, too deep) is in it. The top-level marker is skipped: it was read
    (and validated) before this."""
    import stat

    if depth > MAX_TREE_DEPTH:
        return None
    found: dict[str, bytes] = {}
    for entry in os.listdir(dir_fd):
        if depth == 0 and entry == MARKER:
            continue
        info = os.stat(entry, dir_fd=dir_fd, follow_symlinks=False)
        if len(entry) > 255 or not FILE_PART.fullmatch(entry):  # a name the installer never writes
            return None
        if stat.S_ISDIR(info.st_mode):
            if budget["files"] >= MAX_TREE_FILES:  # directories count too
                return None
            budget["files"] += 1
            inner = os.open(entry, O_DIR, dir_fd=dir_fd)
            try:
                below = _read_tree(inner, budget, f"{prefix}{entry}/", depth + 1)
            finally:
                os.close(inner)
            if below is None:
                return None
            found.update(below)
        elif stat.S_ISREG(info.st_mode):
            data = _read_checked(dir_fd, entry, budget, MAX_FILE_BYTES)
            if data is None:
                return None
            found[prefix + entry] = data
        else:
            return None
    return found


def _marker_of(dir_fd: int, name: str) -> dict[str, Any] | None:
    """The marker, read first under the same rules as every file, and validated before anything else is read."""
    raw = _read_checked(dir_fd, MARKER, {"files": 0, "bytes": 0}, MAX_MARKER_BYTES)
    if raw is None:
        return None
    try:
        marker = json.loads(raw)
        valid = (
            marker["name"] == name
            and isinstance(marker["version"], int)
            and not isinstance(marker["version"], bool)
            and marker["version"] >= 1
            and marker["target"] in TARGETS
            and isinstance(marker["sha256"], str)
        )
    except (ValueError, KeyError, TypeError):
        return None
    return marker if valid else None


def _ours(dest_fd: int, entry: str) -> bool:
    """The folder `entry` carries a valid marker of THIS skill (a previous install wrote it); its files are not compared, so an owner's edit of an installed skill is still ours to replace."""
    try:
        inner = os.open(entry, O_DIR, dir_fd=dest_fd)
    except OSError:
        return False
    try:
        return _marker_of(inner, entry) is not None
    except OSError:
        return False
    finally:
        os.close(inner)


def _complete(dest_fd: int, entry: str, name: str) -> dict[str, Any] | None:
    """The marker of a leftover that is an installation, else None: the marker is valid (and is read first,
    so a leftover without one is never read at all) and the files (all of them, nothing else) hash to the
    marker's sha256, so a torn marker or a half-written tree is never one."""
    info = _lstat(dest_fd, entry)
    if info is None or not stat_isdir(info):
        return None
    try:
        inner = os.open(entry, O_DIR, dir_fd=dest_fd)
    except OSError:
        return None
    try:
        marker = _marker_of(inner, name)
        if marker is None:
            return None
        tree = _read_tree(inner, {"files": 0, "bytes": 0})
    except OSError:
        return None
    finally:
        os.close(inner)
    if not tree or skill_hash(tree) != marker["sha256"]:
        return None
    return marker


def _write(stage_fd: int, rel: str, data: bytes) -> None:
    *folders, base = rel.split("/")
    held: list[int] = []
    current = stage_fd
    try:
        for folder in folders:
            try:
                os.mkdir(folder, 0o755, dir_fd=current)
            except FileExistsError:
                pass
            current = os.open(folder, O_DIR, dir_fd=current)
            held.append(current)
        out = os.open(
            base,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o644,
            dir_fd=current,
        )
        with os.fdopen(out, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        for fd in held:
            os.close(fd)


MAX_MANIFEST_BYTES = 8192
MAX_SKILL_FILES = 16


def _read_trusted(dir_fd: int, entry: str, budget: dict[str, int], limit: int) -> bytes | None:
    """`_read_checked` with the rule the container installer applied to the script it ran (its `trusted_file`, deleted with that road by CL-672), judged on the OPENED descriptor
    (an fstat of what is read, never a stat by name before the open): a regular file with one link, owned by root or by you, with NO write bit for
    group or others. Else None. A file others can write could carry a changed text AND its matching hash, so the sha256 would prove nothing."""
    import stat

    try:
        fd = os.open(
            entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd
        )
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid not in (0, os.getuid())
            or info.st_mode & 0o022
            or info.st_size > limit
            or budget["files"] >= MAX_SKILL_FILES + 1
            or budget["bytes"] + info.st_size > MAX_TREE_BYTES
        ):
            return None
        budget["files"] += 1
        data = _read_fd(fd, limit)
        if data is None or budget["bytes"] + len(data) > MAX_TREE_BYTES:
            return None
        budget["bytes"] += len(data)
        return data
    except OSError:
        return None
    finally:
        os.close(fd)


def dir_request(root: str) -> Callable[[str, str], Any]:
    """A request function that answers from a skills directory on disk instead of the API (`--from-dir`: the
    installer's road, no key and no network). `root` holds one directory per skill (`<root>/<name>/skill.json` and
    the files it names), the layout of the repo's `skills/` and of the release. The answer has the shape of
    `GET /api/skills/<name>`, so `check()` recomputes the same manifest sha256 and a changed file is refused.

    The directory is opened like `--dest` (no link on its path, every directory owned by you or root and not writable by
    group or others); below it nothing is followed: every directory is opened relative to its parent with
    O_NOFOLLOW, every file must be a regular file with one link, owned by you, inside the size bounds. The files read
    are exactly `skill.json` and the paths it names; a path with `..`, an absolute path or a link is refused."""

    def request(method: str, path: str) -> Any:
        found = re.fullmatch(r"/api/skills/([^?]+)(?:\?version=\d+)?", path)
        if method != "GET" or found is None or not NAME.fullmatch(found.group(1)):
            raise SkillError("--from-dir answers the read of one skill only")
        name = found.group(1)
        root_fd = open_dest(root)
        try:
            top = _open_below(root_fd, name)
            try:
                raw = _read_trusted(top, "skill.json", {"files": 0, "bytes": 0}, MAX_MANIFEST_BYTES)
                if raw is None:
                    raise SkillError(f"{root}/{name}/skill.json is missing, not a plain file of root or yours, or writable by others")
                try:
                    manifest = json.loads(raw)
                    listed = manifest["files"]
                    payload = {"name": manifest["name"], "version": manifest["version"], "sha256": manifest["sha256"]}
                    if not isinstance(listed, list) or not 0 < len(listed) <= MAX_SKILL_FILES:
                        raise SkillError("the manifest lists no files, or too many")
                    budget = {"files": 0, "bytes": 0}
                    files = []
                    for rel in listed:
                        if not isinstance(rel, str) or not FILE.fullmatch(rel) or rel == MARKER:
                            raise SkillError("the manifest names a path outside the skill directory")
                        data = _read_below(top, rel, budget)
                        files.append({"path": rel, "content": data.decode("utf-8")})
                    payload["files"] = files
                except (ValueError, KeyError, TypeError, UnicodeError):
                    raise SkillError(f"{root}/{name}/skill.json is not a skill manifest") from None
            finally:
                os.close(top)
        finally:
            os.close(root_fd)
        return payload

    return request


def _open_below(parent_fd: int, entry: str) -> int:
    """A subdirectory by descriptor, never through a link, owned by you or root, and NOT writable by group or others (judged on the opened descriptor)."""
    try:
        fd = os.open(entry, O_DIR, dir_fd=parent_fd)
    except OSError:
        raise SkillError("a directory of the skill is missing, or is a link") from None
    info = os.fstat(fd)
    problem = dir_problem(info, os.getuid(), False)
    if info.st_mode & 0o022:  # as `trusted_file` for every directory down to the file: no write bit for group or others, sticky or not
        problem = "is writable by group or others"
    if problem:
        os.close(fd)
        raise SkillError(f"a directory of the skill {problem}")
    return fd


def _read_below(top_fd: int, rel: str, budget: dict[str, int]) -> bytes:
    """One file of the skill by its relative path, a directory at a time (FILE already refused `..`, `.` and a leading `/`)."""
    *dirs, leaf = rel.split("/")
    fd = os.dup(top_fd)
    try:
        for part in dirs:
            child = _open_below(fd, part)
            os.close(fd)
            fd = child
        data = _read_trusted(fd, leaf, budget, MAX_FILE_BYTES)
    finally:
        os.close(fd)
    if data is None:
        raise SkillError("a file the manifest names is missing, not a plain file of root or yours, writable by others, or too big")
    return data


def install(
    request: Callable[[str, str], Any],
    name: str,
    target: str,
    dest: str,
    version: int | None = None,
    dest_fd: int | None = None,
) -> dict[str, Any]:
    """Install `name` into `dest`. With `dest_fd` (CL-372) the destination is the folder that descriptor is OPEN on: the caller already checked it (and keeps ownership: it is NOT closed here), `dest` is then only
    the label of the result, and nothing is looked up by name again, so a swap of the path after the caller's check cannot move the install."""
    if target not in TARGETS:
        raise SkillError(f"--target must be one of {', '.join(TARGETS)}")
    if not NAME.fullmatch(name):
        raise SkillError("invalid skill name")
    if not dest:
        raise SkillError("--dest is required")
    owned = dest_fd is None
    if dest_fd is None:
        dest_fd = open_dest(dest)
    stage = f".{name}.new-{os.getpid()}-{secrets.token_hex(4)}"
    staged = False
    try:
        lock(dest_fd)
        kept = recover(dest_fd, name, target, version)
        path = f"/api/skills/{name}" + (f"?version={version}" if version is not None else "")
        version_got, sha, files = check(name, request("GET", path))
        if version is not None and version_got != version:
            raise SkillError("the server answered another version than the pinned one")
        os.mkdir(stage, 0o700, dir_fd=dest_fd)
        staged = True
        stage_fd = os.open(stage, O_DIR, dir_fd=dest_fd)
        try:
            for rel, data in files.items():
                _write(stage_fd, rel, data)
            marker = {"name": name, "version": version_got, "sha256": sha, "target": target}
            _write(stage_fd, MARKER + ".part", (json.dumps(marker) + "\n").encode())
            os.rename(MARKER + ".part", MARKER, src_dir_fd=stage_fd, dst_dir_fd=stage_fd)
        finally:
            os.close(stage_fd)
        if _lstat(dest_fd, name) is None:
            os.rename(stage, name, src_dir_fd=dest_fd, dst_dir_fd=dest_fd)
            staged = False
        else:
            exchange(dest_fd, stage, name)  # `name` is complete and new; `stage` now holds the old copy
            staged = False
            shutil.rmtree(
                stage, dir_fd=dest_fd, ignore_errors=True
            )  # a leftover is removed at the next start
        for entry in (
            kept
        ):  # complete leftovers of another target or version: only now that the install worked
            shutil.rmtree(entry, dir_fd=dest_fd, ignore_errors=True)
    except OSError as exc:
        if staged:
            shutil.rmtree(stage, dir_fd=dest_fd, ignore_errors=True)
        raise SkillError(f"cannot install into --dest: {type(exc).__name__}") from None
    except SkillError:
        if staged:
            shutil.rmtree(stage, dir_fd=dest_fd, ignore_errors=True)
        raise
    finally:
        if owned:
            os.close(dest_fd)
    return {
        "name": name,
        "version": version_got,
        "sha256": sha,
        "target": target,
        "path": str(Path(dest) / name),
    }
