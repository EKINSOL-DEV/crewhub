"""The route checks the host scripts share (CL-154): `crewhub.py` and `crewhub_host.py` load THIS file by explicit path; `crewhub_restore.py` uses the copy `crewhub.py` loaded.

The scripts run as `python3 -I -B <script>` (isolated: the script's folder is NOT on `sys.path`, no PYTHON* variable, no user site, no bytecode), so
`import hostpath` cannot work there; each of the two loads this file with its own `_load_hostpath` (the same few lines in both), which
opens it by descriptor without following a link, requires a plain file of ours (or root's) that group and others cannot write, and runs the bytes it
read from that same descriptor. Nothing else of the folder is imported before the scripts' own preflight has judged the whole folder.

What is here: `check_ancestry` (the installer's rule: every directory on a route, a link's targets too, belongs to root or this user and is not
writable by group or others, a sticky one excepted) and `check_route`, which adds ONE exception for a process in a real user namespace. A systemd
USER unit with PrivateTmp, ProtectSystem or ProtectHome runs in one; there every uid it does not map, root included, shows up as the overflow uid
(65534), so `/` looks like somebody else's. In a REAL namespace only, the overflow uid counts as root for a FIXED list of system directories
(the caller names the list) and for no other directory: any other directory shown as the overflow uid could be another user's.

And the answers that differ per platform (CL-208, the last section): the runtime directory, the default secrets directory, the search path of a
helper program and the environment a child may inherit. The scripts ask here and keep no `if darwin` of their own. On Linux every answer is the
value the scripts had as a literal before.

And, for macOS only, who answers on a loopback port (`verify_loopback_peer`): there the API is reached on the install's loopback web port, not on
a unix socket.
"""

from __future__ import annotations

import errno
import json
import os
import platform as _platform
import pwd
import re
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any


class Refused(Exception):
    pass


class UnmappedOwner(Refused):
    """CL-491 A2 step B: a refusal whose reason is an UNMAPPED owner inside a user namespace (a directory or a link shown as the overflow uid outside the
    caller's list). A `Refused` like any other; the key reader tells this one reason apart to say where a key belongs."""


MAX_LINKS = 40


def _check_one_link(step: Path, info: os.stat_result) -> None:
    if info.st_uid not in (0, os.getuid()):
        raise Refused(f"{step} is a link that belongs to somebody else: the installer will not work under it")


def _walk(
    path: Path,
    check_directory: Callable[[Path, os.stat_result], None],
    check_link: Callable[[Path, os.stat_result], None],
    *,
    include_self: bool = True,
    lstat: Any = None,
    readlink: Any = None,
) -> None:
    """The route to `path`, walked component by component, resolving every symbolic link ourselves (`readlink`, at most 40 of them): EVERY directory
    the walk stands in (also the ones a link leads through, and the ones a chain of links leads through) goes through `check_directory`, and EVERY link
    met, in a chain too, through `check_link`. A link in a directory others can write could be retargeted between the check and the open; so could a
    directory they can write. A path with `..` in it is refused outright. `include_self=False` leaves the last component of `path` itself unjudged
    (its caller judges it). Else: `Refused`, before anything is written."""
    lstat = os.lstat if lstat is None else lstat  # looked up when called, so a caller (or a test) that replaces `os.lstat` is honoured
    readlink = os.readlink if readlink is None else readlink
    if ".." in Path(path).parts or not Path(path).is_absolute():
        raise Refused(f"{path} must be an absolute path with no `..` in it")
    here = Path("/")
    check_directory(here, lstat(here))
    queue = list(Path(path).parts[1:])
    if not include_self:
        queue = queue[:-1]  # the given path's own last component is left to its caller
    links = 0
    while queue:
        part = queue.pop(0)
        if part in ("", "."):
            continue
        if part == "..":  # only ever from the target of a link (the given path has none): back up one checked directory
            here = here.parent
            continue
        step = here / part
        try:
            info = lstat(step)
        except OSError:
            raise Refused(f"{step} cannot be looked at (a link that leads nowhere?)") from None
        if stat.S_ISLNK(info.st_mode):
            links += 1
            if links > MAX_LINKS:
                raise Refused(f"{path} goes through more than {MAX_LINKS} links")
            check_link(step, info)
            target = readlink(step)
            if target.startswith("/"):
                here = Path("/")
                check_directory(here, lstat(here))
            queue = [p for p in Path(target).parts if p != "/"] + queue
        elif stat.S_ISDIR(info.st_mode):
            check_directory(step, info)
            here = step
        else:
            raise Refused(f"{step} is not a directory")


def check_ancestry(path: Path) -> None:
    """The installer's rule: every directory on the route to `path` (`path` itself too), a link's targets too, belongs to root or to this user and is not
    writable by group or others (a sticky one, like /tmp, is a safe place for what is ours in it), and every link met belongs to root or to this user.
    Else `Refused` (exit 6), before anything is written."""
    _walk(path, _check_one_directory, _check_one_link)


# a directory is held by a descriptor that only SEARCHES it: a key folder that is searchable but not readable (mode 0300) still works
DIR_SEARCH_FLAG = getattr(os, "O_PATH", None) or getattr(os, "O_SEARCH", None) or os.O_RDONLY  # Linux O_PATH, macOS O_SEARCH, else O_RDONLY
DIR_SEARCH_NAME = "O_PATH" if hasattr(os, "O_PATH") else "O_SEARCH" if hasattr(os, "O_SEARCH") else "O_RDONLY"


def read_private(path: Path, folder: str, modes: tuple[int, ...], limit: int, refuse: Callable[[str, bool], Exception], folder_setting: str = "CREWHUB_SECRETS_DIR", *, secrets_folder: str | None = None, walk_hook: Callable[[str], None] | None = None, check_dir: Callable[[str, os.stat_result], None] | None = None) -> bytes:
    """The ONE reader of a secret file (CL-318, CL-410): the bytes of `path`, a place INSIDE `folder`, opened ONLY through descriptors and never by a path that
    is followed twice. `folder` (made absolute from the working directory, not resolved) is walked from '/' and every part below it too: each part is a
    directory opened with `O_DIRECTORY|O_NOFOLLOW` relative to the descriptor before it (held with `DIR_SEARCH_FLAG`: `O_PATH` on Linux, `O_SEARCH` on
    macOS where Python has it, else `O_RDONLY`), the file with `openat` + `O_NOFOLLOW`. A link in ANY part, the folder and its ancestors included, or a part
    swapped between a check and the open, is refused (an install under a linked folder names its real path). The file must be a regular file we own, with a
    mode in `modes` and ONE link, judged by `fstat` on the opened descriptor; at most `limit` bytes are read from that descriptor. `refuse(reason, os_error)`
    makes the caller's error (a part that is a link says which part and to use a real folder: `folder_setting` names the variable that holds the folder) (`os_error` is True when the reason is the name of an OSError): never the content in it."""
    # CL-757: `check_dir(name, stat)` (optional; None for every caller but the host units' key reader) judges each directory the walk HOLDS, `/` first, on
    # the `fstat` of its descriptor (what was opened, never a name looked at again); it raises the caller's own refusal, and nothing more is opened.
    # CL-592.6 E: moved from crewhub.py; `secrets_folder` (the caller's secrets folder: only for the sentence of a path outside the folder) and `walk_hook` (the test's hook) are the two things this body
    # used to read from crewhub.py's own globals; `crewhub.read_private_bytes` passes them.
    base = os.path.normpath(os.path.join(os.getcwd(), folder))
    given = os.path.normpath(os.path.join(os.getcwd(), str(path)))
    if not given.startswith(base.rstrip(os.sep) + os.sep):
        raise refuse("not inside the secrets folder" if folder == secrets_folder else "not inside its folder", False)
    # the configured FOLDER is normalised lexically above (`<x>/config/../config` names `<x>/config`: the walk below opens each part of the result without following a link,
    # so what is opened is exactly what is checked); a '..' in the part of the PATH below the folder is still refused
    configured = str(Path(folder)).rstrip(os.sep) + os.sep
    below = str(path)[len(configured) :] if str(path).startswith(configured) else str(path)
    if ".." in below.split(os.sep):
        raise refuse("a '..' in the path", False)
    parts = [p for p in given.split(os.sep) if p]
    held: list[int] = []
    try:
        dir_fd = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        held.append(dir_fd)
        if check_dir is not None:
            check_dir(os.sep, os.fstat(dir_fd))
        so_far = ""
        for part in parts[:-1]:
            so_far += os.sep + part
            parent = dir_fd
            try:
                dir_fd = os.open(part, DIR_SEARCH_FLAG | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            except OSError as exc:
                try:
                    is_link = stat.S_ISLNK(os.lstat(part, dir_fd=parent).st_mode)
                except OSError:
                    is_link = False
                if is_link:  # say which part and what to do: the person fixes the folder, not the program (the sentence of CL-318, said by each caller's own words around it)
                    raise refuse(f"{so_far} is a link. Use a real folder, not a link: set {folder_setting} to the real path.", True) from None
                raise refuse(type(exc).__name__, True) from None
            held.append(dir_fd)
            if check_dir is not None:
                check_dir(so_far, os.fstat(dir_fd))
            if walk_hook is not None:
                walk_hook(part)
            # CL-757 r1: the folder above is closed once this one is open and judged: at most two folders and the file are held at a time, whatever the
            # depth. Each part is still opened RELATIVE to the descriptor of the one above (`O_NOFOLLOW`), so what is opened is what was walked; holding
            # the ancestors after that proved nothing more (a descriptor pins its own folder, not the path to it).
            held.remove(parent)
            os.close(parent)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
        held.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise refuse("not a regular file", False)
        if info.st_uid != os.getuid():
            raise refuse("not owned by the current user", False)
        if stat.S_IMODE(info.st_mode) not in modes:
            raise refuse("mode must be " + " or ".join(f"{m:04o}" for m in modes), False)
        if info.st_nlink != 1:
            raise refuse("more than one link to the file", False)
        return os.read(fd, limit)
    except OSError as exc:
        raise refuse(type(exc).__name__, True) from None
    finally:
        for each in held:
            os.close(each)


def in_user_namespace(uid_map: str = "/proc/self/uid_map") -> bool:
    """Really inside a user namespace: the uid map is not the identity mapping of the whole range. A systemd USER unit with PrivateTmp, ProtectSystem
    or ProtectHome runs in one; there every uid it does not map, root included, shows up as the overflow uid. Unreadable means "not" (the strict
    check then stands)."""
    try:
        lines = [" ".join(line.split()) for line in Path(uid_map).read_text().splitlines() if line.strip()]
    except OSError:
        return False
    return lines != ["0 0 4294967295"]


def overflow_uid(path: str = "/proc/sys/kernel/overflowuid") -> int:
    try:
        return int(Path(path).read_text().strip())
    except (OSError, ValueError):
        return 65534


# The system directories whose owner (root) is unmapped in a user namespace, per kind of route. Inside a namespace EVERY unmapped owner shows up
# as the overflow uid, another user's directory included, so each list is exactly what that kind of route needs and nothing more.
RUNTIME_USERNS_DIRS = ("/", "/run", "/run/user")  # above `/run/user/<uid>` (the lanes directory)
HOME_USERNS_DIRS = ("/", "/home", "/var", "/var/home")  # above the user's home (a distro may keep homes in /var/home)
BINARY_USERNS_DIRS = ("/", "/usr", "/usr/bin", "/bin", "/usr/local", "/usr/local/bin")  # a system binary (systemctl)
BINARY_DIRS = ("/usr/bin", "/bin", "/usr/local/bin")  # where such a binary itself may live
SOCKET_USERNS_DIRS = ("/", "/run", "/run/crewhub-loops")  # the API's default socket directory (a system service's RuntimeDirectory)


def strict_directory_rule(here: str, info: os.stat_result) -> None:
    """The installer's rule for ONE directory, as seen: root's or this user's, and not writable by group or others (a sticky one, like /tmp, aside)."""
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid not in (0, os.getuid()):
        raise Refused(f"{here} belongs to somebody else: the installer will not work under it")
    if mode & 0o022 and not (mode & 0o1000):
        raise Refused(f"{here} is writable by group or others: run this, then run the installer again:\n    chmod go-w {here}")


def namespace_directory_rule(system_dirs: tuple[str, ...], unmapped: int) -> Callable[[str, os.stat_result], None]:
    """The rule for ONE directory of a process inside a REAL user namespace (root's directories show as the overflow uid): the overflow uid counts as root
    ONLY for `system_dirs`; any other directory shown as the overflow uid could be another user's. Owner root, this user or the overflow uid; not writable
    by group or others (a sticky one aside)."""

    def judge(here: str, info: os.stat_result) -> None:
        if info.st_uid == unmapped and here not in system_dirs:
            raise UnmappedOwner(f"{here} belongs to an unmapped owner and is not one of {', '.join(system_dirs)}")
        if info.st_uid not in (0, os.getuid(), unmapped):
            raise Refused(f"{here} belongs to somebody else")
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o022 and not (mode & 0o1000):
            raise Refused(f"{here} is writable by group or others")

    return judge


def _passes(rule: Callable[[str, os.stat_result], None], here: str, info: os.stat_result) -> bool:
    try:
        rule(here, info)
    except Refused:
        return False
    return True


class WalkedRoute:
    """CL-266: the route rule of a FOLDER CHECK, applied to what its own descriptor walk saw (the `fstat` of each directory it opened), never to the path by
    name afterwards. It reproduces exactly what `check_route(path, system_dirs, include_self=False)` accepted, after the folder's own owner test:
    `check_ancestry` (every directory of the route, the folder included, passes the strict rule) OR, inside a real user namespace, every directory ABOVE the
    folder passes the namespace rule (the folder itself is not judged by that walk). Per directory this is `strict, else the namespace rule`: where this user is
    not the overflow uid the namespace rule accepts everything the strict one does, and where it is, it accepts nothing the strict one does not, so the two
    walks never mix into a path the old one refused. The folder keeps the strict rule (mode included) unless the namespace walk vouched for the route above it."""

    def __init__(self, system_dirs: tuple[str, ...], *, namespace: bool | None = None, overflow: int | None = None) -> None:
        self.namespace = in_user_namespace() if namespace is None else namespace
        self._namespace_rule = namespace_directory_rule(system_dirs, overflow_uid() if overflow is None else overflow)
        self._above_ok = True  # every directory above passed: the strict rule, or (in a namespace) the namespace rule
        self._above_namespace_ok = self.namespace  # every directory above passed the namespace rule
        self._folder_ok = False

    def above(self, here: str, info: os.stat_result) -> None:
        """A directory above the folder, as held (`here` is its name as the walk built it)."""
        strict = _passes(strict_directory_rule, here, info)
        namespace = self.namespace and _passes(self._namespace_rule, here, info)
        self._above_ok = self._above_ok and (strict or namespace)
        self._above_namespace_ok = self._above_namespace_ok and namespace

    def folder(self, here: str, info: os.stat_result) -> None:
        """The folder itself, as held."""
        self._folder_ok = _passes(strict_directory_rule, here, info)

    def unreadable(self) -> None:
        """A directory could not be looked at: the route is not vouched for."""
        self._above_ok = self._above_namespace_ok = self._folder_ok = False

    def accepted(self) -> bool:
        return self._above_ok and (self._folder_ok or self._above_namespace_ok)


def _check_one_directory(here: Path, info: os.stat_result) -> None:
    strict_directory_rule(str(here), info)


def check_route_in_user_namespace(
    path: Path,
    system_dirs: tuple[str, ...],
    *,
    include_self: bool = True,
    lstat: Any = None,
    overflow: int | None = None,
    readlink: Any = None,
) -> None:
    """The walk for a process inside a user namespace: every directory (a link's targets too; and `path` itself with `include_self`) belongs to root,
    to this user, or to the overflow uid, and is not writable by group or others (a sticky one is fine); the overflow uid counts as root ONLY for
    `system_dirs`: any other directory shown as the overflow uid could be another user's, and is refused. A link is followed when it belongs to root
    or this user, or to the overflow uid while it lies in a system directory (a legitimate `/home -> /var/home`); its target is then walked
    again under the same rule, so it can lead only through the allowed directories. Else `Refused`."""
    unmapped = overflow_uid() if overflow is None else overflow
    judge = namespace_directory_rule(system_dirs, unmapped)

    def directory(here: Path, info: os.stat_result) -> None:
        judge(str(here), info)

    def link(step: Path, info: os.stat_result) -> None:
        if info.st_uid == unmapped and str(step.parent) not in system_dirs:
            raise UnmappedOwner(f"{step} is a link of an unmapped owner outside {', '.join(system_dirs)}")
        if info.st_uid not in (0, os.getuid(), unmapped):
            raise Refused(f"{step} is a link that belongs to somebody else")

    _walk(path, directory, link, include_self=include_self, lstat=lstat, readlink=readlink)


def check_route(path: Path, system_dirs: tuple[str, ...], *, include_self: bool = True) -> None:
    """`check_ancestry`, and inside a REAL user namespace (where root's directories show as the overflow uid) `check_route_in_user_namespace`: the
    overflow uid counts as root ONLY for `system_dirs` (the caller names the list for its kind of route). Outside a namespace it is the strict rule."""
    try:
        check_ancestry(path)
        return
    except Refused:
        if not in_user_namespace():
            raise
    check_route_in_user_namespace(path, system_dirs, include_self=include_self)


def binary_owners(real: Path) -> tuple[int, ...]:
    """Who may own a system binary: root or this user, and inside a REAL user namespace the overflow uid too, but only for a binary that lives in
    one of `BINARY_DIRS` (root's, unmapped there)."""
    if in_user_namespace() and str(real.parent) in BINARY_DIRS:
        return (0, os.getuid(), overflow_uid())
    return (0, os.getuid())


PROGRAM_ADVICE = "Install herdr where only you or root can write it (no group-writable folder, no link)."


def check_program(path: str) -> str:
    """The rule below (`_judge_program`), with what to DO said plainly on every refusal: the reason (which names the file) and one sentence of advice (the coordinator, CL-651 P2: the stricter rule stays)."""
    try:
        return _judge_program(path)
    except Refused as exc:
        raise Refused(f"{str(exc).rstrip('.')}. {PROGRAM_ADVICE}") from None


def _judge_program(path: str) -> str:
    """CL-651: THE rule "this program file may be run", for a program a watcher starts (herdr). `lane-watch`, `postman-watch`, `team-probe.py` (through the client) and
    `team-probe.sh` (through `python3 -I hostpath.py check-program <path>`) all ask THIS function, so there is no second copy to drift. Returns `path`; else `Refused`,
    and the sentence names the file.

    The path is absolute and normal, and it IS its own real path (no link anywhere in it: a link in a folder somebody else can write could be retargeted between this
    check and the run). The file is a regular executable file of root's or this user's (inside a REAL user namespace, where root's own file shows as the overflow
    uid, of that uid too, but only in `BINARY_DIRS`: `binary_owners`) that group and others cannot write. Every folder above it goes through `check_route`: a
    folder of root's or this user's that group and others cannot write (a sticky one excepted); inside a real user namespace the overflow uid counts as root for
    the fixed list of the kind of route only (`BINARY_USERNS_DIRS` for a system program, `HOME_USERNS_DIRS` for one under this user's home), never for another
    folder. Hardening against a mistake (a wrong herdr in a shared folder, a shim), not a boundary against a hostile agent: the same user can change a script."""
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise Refused(f"{path} must be an absolute path with no `..`, `.` or doubled slash in it")
    if os.path.realpath(path) != path:
        raise Refused(f"{path} is, or goes through, a link: a program is run by its own real path only")
    try:
        info = os.lstat(path)
    except OSError:
        raise Refused(f"{path} cannot be looked at") from None
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{path} is not a regular file")
    if not info.st_mode & 0o111:
        raise Refused(f"{path} is not executable")
    if info.st_uid not in binary_owners(Path(path)):
        raise Refused(f"{path} belongs to somebody else (uid {info.st_uid}): it is run only when it is root's or this user's")
    if info.st_mode & 0o022:
        raise Refused(f"{path} is writable by group or others")
    try:
        home = os.path.realpath(os.path.expanduser("~"))
    except (OSError, RuntimeError):
        home = ""
    system_dirs = HOME_USERNS_DIRS if home not in ("", "/") and path.startswith(home + "/") else BINARY_USERNS_DIRS
    try:
        check_route(Path(path).parent, system_dirs, include_self=True)
    except Refused as exc:
        raise Refused(f"{path} is not run, a folder above it fails the route rule: {str(exc).splitlines()[0]}") from None
    return path


LINK_PROGRAM_ADVICE = "Install it where only you or root can write it (no group-writable folder, and no link into one)."


def check_program_following_links(path: str) -> str:
    """CL-723: THE rule for a program the HOST WATCH runs (herdr, claude, codex), where a link is allowed. Returns the path to RUN; else `Refused`: ONE sentence that names the file, then what to do.

    THE RULE, in plain words. The path `P` may be a link, or lie in a folder that is one (a chain of links too). The program that really runs is the file the links lead to, the TARGET `T`,
    found ONCE (`os.path.realpath(P)`). The host watch runs `T`, unless `P` is a version manager's shim (below). It runs only when ALL of this holds:
      1. `T` is a regular file (not a link), executable, owned by root or this user (inside a real user namespace root shows as the overflow uid: `binary_owners`), and neither group nor others can write it;
      2. every folder on the way to `P`, every folder a link on the way leads through, every link met (in a chain too) and every folder on the way to `T` goes through the existing walk
         (`check_route`, which is `_walk`): a folder of root's or this user's that group and others cannot write (a sticky one excepted), a link of root's or this user's.

    WHERE IT DIFFERS from `check_program` (`_judge_program`, the rule of the four watchers, which stays as it is), line by line, and the real install that needs it:
      a. `check_program` refuses `realpath(P) != P`; this rule drops that line. Needed for: the native claude installer (`~/.local/bin/claude` -> `~/.local/share/claude/versions/<v>`), npm and nvm
         (`<prefix>/bin/claude` -> `../lib/node_modules/...`), Homebrew (`/opt/homebrew/bin/herdr` -> `../Cellar/...`), and a `/bin -> usr/bin` folder.
      b. `check_program` judges `lstat(P)`; this rule judges `lstat(T)` (a link has no mode of its own worth judging; the link's OWNER is judged by the walk).
      c. `check_program` walks the folders above `P`; this rule walks them for EACH hop of the chain, the link's folder and the target's folder alike (they differ: `~/.local/bin` and
         `~/.local/share/claude/versions`), and refuses a link text that is not a plain relative or absolute path (a `..` that is not leading).
      d. One new case, a version manager's SHIM (mise): `~/.local/share/mise/shims/claude` is a link to ONE multi-call binary, `mise`, which picks the tool by the name it was started under, so
         running `T` would run the wrong program. It is decided by a rule a reviewer can check here: `basename(T) == "mise"` and `basename(P) != "mise"` and `P` sits directly in a folder named
         `shims` whose parent is named `mise`; then `P` itself is run (rules 1 and 2 hold for it all the same). A link to `mise` that is not so placed cannot be decided and is refused.
      Unchanged: the user-namespace lists (`BINARY_USERNS_DIRS`, `HOME_USERNS_DIRS`), the 022 test, the owner test.

    THE HONEST LIMIT: it protects against a program dropped in a folder others can write, and against a stale or retargeted link in a shared folder. It does NOT protect against the same user
    swapping a link (or the file) after the check: that user can change any script he runs. For a shim, `P` itself is run, so a shim retargeted after the check is not seen until the next check.
    Threat model: an honest mistake, not someone who controls this user's account. A real install it stops: an Intel Mac's Homebrew under `/usr/local` (group `admin`, group-writable folders)."""
    try:
        return _judge_program_following_links(path)
    except Refused as exc:
        raise Refused(f"{str(exc).rstrip('.')}. {LINK_PROGRAM_ADVICE}") from None


def _userns_dirs_for(path: str) -> tuple[str, ...]:
    try:
        home = os.path.realpath(os.path.expanduser("~"))
    except (OSError, RuntimeError):
        home = ""
    return HOME_USERNS_DIRS if home not in ("", "/") and path.startswith(home + "/") else BINARY_USERNS_DIRS


def _judge_program_following_links(path: str) -> str:
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise Refused(f"{path} must be an absolute path with no `..`, `.` or doubled slash in it")
    target = os.path.realpath(path)  # ONCE: what the links lead to; the walk below must end at exactly this
    current = path
    hops = 0
    while True:
        try:
            check_route(Path(current).parent, _userns_dirs_for(current), include_self=True)  # every folder (and link) on the way to this hop
        except Refused as exc:
            raise Refused(f"{path} is not run, the way to {current} fails the route rule: {str(exc).splitlines()[0]}") from None
        try:
            info = os.lstat(current)
        except OSError:
            raise Refused(f"{current} cannot be looked at (a link that leads nowhere?)") from None
        if not stat.S_ISLNK(info.st_mode):
            break
        hops += 1
        if hops > MAX_LINKS:
            raise Refused(f"{path} goes through more than {MAX_LINKS} links")
        _check_one_link(Path(current), info)
        try:
            text = os.readlink(current)
        except OSError:
            raise Refused(f"{current} is a link that cannot be read") from None
        rest = list(Path(text).parts)
        while rest and rest[0] == "..":  # a leading `..` acts on the real folder the link is in; one after a name could act on a link: refused
            rest.pop(0)
        if not text or "\x00" in text or ".." in rest:
            raise Refused(f"{current} is a link whose text ({text[:80]!r}) is not a plain path")
        folder = os.path.realpath(str(Path(current).parent))  # judged by the walk just above
        current = os.path.normpath(str(Path(folder) / text))
    if os.path.realpath(current) != target:
        raise Refused(f"{path} does not lead to one file (the walk ended at {current}, the real path is {target})")
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{target} is not a regular file")
    if not info.st_mode & 0o111:
        raise Refused(f"{target} is not executable")
    if info.st_uid not in binary_owners(Path(target)):
        raise Refused(f"{target} belongs to somebody else (uid {info.st_uid}): it is run only when it is root's or this user's")
    if info.st_mode & 0o022:
        raise Refused(f"{target} is writable by group or others")
    if target == path:
        return path
    if Path(target).name == "mise" and Path(path).name != "mise":
        shims = Path(path).parent
        if shims.name == "shims" and shims.parent.name == "mise":
            return path  # a mise shim: run the shim, `mise` picks the tool by this name
        raise Refused(f"{path} is a link to mise outside mise's shims folder: it cannot be told which program it stands for")
    return target


# -- per platform (CL-208) ------------------------------------------------------------------------------------------------------------------------
# Every function takes the platform (and what else it reads from the machine) as an argument, so a test asks for another platform's answer
# without patching `sys`. `platform` is `sys.platform`: "linux", "darwin".

SYSTEM_PATH = ("/usr/bin", "/bin")
DARWIN_USER_TEMP_DIR = 65537  # `_CS_DARWIN_USER_TEMP_DIR` of <unistd.h>: python's `os.confstr_names` does not list it
CHILD_ENV = frozenset({"PATH", "HOME", "USER", "LOGNAME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "LANG", "LANGUAGE", "TMPDIR"})


def is_macos(platform: str | None = None) -> bool:
    return (sys.platform if platform is None else platform) == "darwin"


def darwin_user_temp_dir() -> str | None:
    """macOS's own per-user temporary directory (`/var/folders/<..>/T`: the user's, 0700, emptied at a restart), asked of the system and not of
    `TMPDIR`, so two programs of one user get the same answer whatever their environment. None when the system does not say."""
    try:
        value = os.confstr(DARWIN_USER_TEMP_DIR)
    except (OSError, ValueError):
        return None
    if not value or not value.startswith("/"):
        return None
    return value.rstrip("/") or None


def runtime_base(env: Any = None, *, platform: str | None = None, user_temp: Callable[[], str | None] = darwin_user_temp_dir) -> str | None:
    """The user's runtime directory: where lane locks and executor token files go (private, gone after a restart). `XDG_RUNTIME_DIR` when it is set,
    on every platform. Without it: on macOS, which has neither that variable nor `/run/user/<uid>`, the user's own temporary directory; on Linux
    None, and the caller keeps its own rule (`/run/user/<uid>`, or a refusal). The caller judges the directory it gets as before (ours, 0700,
    not a link, its route checked): this only names it."""
    env = os.environ if env is None else env
    given = env.get("XDG_RUNTIME_DIR")
    if given:
        return str(given)
    if is_macos(platform):
        return user_temp()
    return None


def default_secrets_dir(*, platform: str | None = None, home: str | None = None) -> str:
    """Where the agent keys are when `CREWHUB_SECRETS_DIR` does not say (CL-491 A2, PR 3a): ONE rule on every platform, the `secrets` folder under the
    product's config folder in the real home (`~/.config/crewhub-loops/secrets`, the home from the password database, never `$HOME`). It is what a
    service install exports (`XC/secrets`) and what macOS always had. `platform` is kept for the callers that ask per platform: the answer is the same."""
    del platform
    home = pwd.getpwuid(os.getuid()).pw_dir if home is None else home
    return os.path.join(home, ".config", "crewhub-loops", "secrets")


def _directory_is_safe(directory: str) -> bool:
    try:
        check_ancestry(Path(directory))
    except (Refused, OSError):
        return False
    return True


def child_path(*, platform: str | None = None, machine: str | None = None, safe: Callable[[str], bool] = _directory_is_safe) -> str:
    """The fixed search path of a helper program this CLI starts with nothing inherited (the key script, the skill installer). Linux: `/usr/bin:/bin`.
    macOS keeps `python3` and the other tools outside those two: `/usr/local/bin` (python.org, Docker Desktop, Homebrew on Intel) and, on Apple
    silicon, `/opt/homebrew/bin` go in front. Those two are not always root's (Homebrew's are the user's, and often group-writable): each joins
    only when it passes the installer's rule (`check_ancestry`: root's or ours all the way, not writable by group or others), so a directory somebody
    else can put a `python3` in is never searched."""
    if not is_macos(platform):
        return ":".join(SYSTEM_PATH)
    machine = _platform.machine() if machine is None else machine
    extra = (["/opt/homebrew/bin"] if machine == "arm64" else []) + ["/usr/local/bin"]
    return ":".join([*(d for d in extra if safe(d)), *SYSTEM_PATH])


def state_in_volume(*, platform: str | None = None) -> bool:
    """Whether the API's database lives in a docker volume and not in the install's own directory on the host. Linux: no, `XS/state` is bound
    into the container. macOS: yes. Docker Desktop shares a host directory with its virtual machine through a file sharing layer on which the
    shared-memory file of SQLite's write-ahead log does not behave as on a local disk: a second writer is not seen by the first and the
    database ends up damaged (measured, PORT-MAP 0b). A named volume is inside the virtual machine, on a local disk."""
    return is_macos(platform)


def child_env_names(*, platform: str | None = None) -> frozenset[str]:
    """The variables a process this CLI starts may inherit (docker, compose, systemctl, the probes). macOS has no D-Bus session to find. It KEEPS
    `XDG_RUNTIME_DIR` although macOS never sets it: `runtime_base` honours one that is set, and a child must then look in the same directory."""
    if is_macos(platform):
        return CHILD_ENV - {"DBUS_SESSION_BUS_ADDRESS"}
    return CHILD_ENV


# -- macOS: who answers on a loopback port (CL-208) -----------------------------------------------------------------------------------------------
# Docker Desktop runs the containers in a virtual machine and a unix socket in a shared folder does not cross it, so on macOS a client reaches the
# API on the install's loopback web port. A port, unlike a 0600 socket in our own directory, can be bound by anybody on the machine: before a key
# is sent, the client asks who holds the OTHER end of the connection it just made (the rule of CL-143 on Linux, which reads /proc/net/tcp there).
# macOS has no such table for a plain user; the system's own `lsof` lists the sockets of THIS user's processes only, which is exactly the
# question: Docker Desktop's proxy runs as the user. Somebody else's process on the port is not listed, and "not listed" is a refusal.
# WHAT IT PROVES, and what not (the outside review on #458): who owns the HOST end of the connection, not that the API is behind it. Trusting "this user or root"
# there trusts that process AND where it forwards to: Docker Desktop's backend hands the connection on to a container, and any other program of
# this user that listens on the port passes as well. That is the same-user boundary of every other check here; a key is not sent to another user.

LSOF = "/usr/sbin/lsof"  # the system's own, by its full path: never one found in a search path
LOOPBACK = "127.0.0.1"
LSOF_TIMEOUT_S = 5.0
PEER_TRIES = 3  # the other end is listed once its process has accepted the connection: a moment later at the latest
PEER_PAUSE_S = 0.1


def lsof_loopback(port: int) -> str:
    """What `lsof` says of this user's TCP sockets that are connected on 127.0.0.1:`port` (field output: `p` a process, `u` its user id, `n` one
    socket as `local->remote`). An argv list, nothing inherited, no shell. Exit 1 with nothing printed is lsof's "none found"."""
    try:
        done = subprocess.run(  # noqa: S603
            [LSOF, "-nP", "-a", f"-iTCP@{LOOPBACK}:{port}", "-sTCP:^LISTEN", "-F", "pun"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={"LC_ALL": "C", "PATH": ":".join(SYSTEM_PATH)},
            cwd="/",
            timeout=LSOF_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise Refused(f"cannot tell who answers on port {port} ({LSOF} did not run): nothing was sent") from None
    if done.returncode not in (0, 1) or (done.returncode == 1 and done.stdout.strip()):
        raise Refused(f"cannot tell who answers on port {port} ({LSOF} failed): nothing was sent")
    return done.stdout.decode("ascii", "replace")


PS = "/bin/ps"  # the system's own, by its full path
PS_TIMEOUT_S = 5.0
PS_TRIES = 2
GROUP_SETTLE_S = 2.0  # how long what got SIGKILL may take to be gone before it is reported


def ps_listing() -> str:
    """Every process of the machine as `pid ppid pgid`, one a line, from the system's `ps` (macOS has no /proc). An argv list, nothing
    inherited, no shell. Empty when ps did not run or failed."""
    try:
        done = subprocess.run(  # noqa: S603
            [PS, "-A", "-o", "pid=,ppid=,pgid="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={"LC_ALL": "C", "PATH": ":".join(SYSTEM_PATH)},
            cwd="/",
            timeout=PS_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("ascii", "replace") if done.returncode == 0 else ""


def process_table(*, listing: Callable[[], str] | None = None) -> list[tuple[int, int, int]] | None:
    """`(pid, parent pid, process group)` of every process on macOS, or `None` when ps could not say (asked twice): a listing with no line of
    three numbers in it is no answer, there is always at least this process. A line that is not three numbers is skipped."""
    for _ in range(PS_TRIES):
        rows = []
        for line in (listing or ps_listing)().splitlines():
            fields = line.split()
            if len(fields) == 3 and all(field.isascii() and field.isdigit() for field in fields):
                rows.append((int(fields[0]), int(fields[1]), int(fields[2])))
        if rows:
            return rows
    return None


def process_children(*, listing: Callable[[], str] | None = None) -> dict[int, list[int]]:
    """parent pid -> child pids on macOS, for the calls that change nothing (they are ended with what is under them as on Linux, from a
    list). Nothing known when ps could not say. A call that CHANGES the install is not ended from a list: `stop_group`."""
    kids: dict[int, list[int]] = {}
    for pid, parent, _group in process_table(listing=listing) or []:
        kids.setdefault(parent, []).append(pid)
    return kids


def under(pid: int, table: list[tuple[int, int, int]]) -> set[int]:
    """Every process below `pid` in `table`."""
    kids: dict[int, list[int]] = {}
    for one, parent, _group in table:
        kids.setdefault(parent, []).append(one)
    found: set[int] = set()
    todo = [pid]
    while todo:
        for child in kids.get(todo.pop(), []):
            if child not in found:
                found.add(child)
                todo.append(child)
    return found


def group_has_a_live_process(group: int, *, signal_group: Callable[[int, int], None] = os.killpg) -> bool:
    """Whether a process of the group can still run. No such group, or (macOS) nothing in it but an ended leader nobody has collected: no."""
    try:
        signal_group(group, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def stop_group(
    group: int,
    *,
    ours: bool,
    grace: float,
    collect: Callable[[], None],
    listing: Callable[[], str] | None = None,
    signal_group: Callable[[int, int], None] = os.killpg,
    pause: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """End the process group a call that changes the install was started in (macOS: its own session, the docker CLI its leader, the compose
    plugin under it), then CHECK. Returns "" when nothing of it is left, else the words for what is known.

    The group is signalled by its id, never a pid read from a table: SIGTERM, then SIGKILL after `grace` seconds or as soon as nothing in it
    can run. Both are sent only while `ours` holds: the leader has not been collected by this program yet, so its pid, which is the group's id,
    cannot be anybody else's. `collect` then collects the leader. The check: the group is asked once more (signal 0), and ps is asked what is
    left of the group and of what was under the leader before (a process that left the group is found that way; it is reported, never
    signalled). ps not answering is something left: this never says "clean" on what it could not see."""
    before = process_table(listing=listing)
    below = under(group, before) if before is not None else set()
    if ours:
        for number in (signal.SIGTERM, signal.SIGKILL):
            try:
                signal_group(group, number)
            except OSError:
                pass  # nothing in it that can take a signal
            end = clock() + grace
            while number == signal.SIGTERM and clock() < end and group_has_a_live_process(group, signal_group=signal_group):
                pause(0.05)
    collect()
    end = clock() + GROUP_SETTLE_S
    while True:  # a process that got SIGKILL is gone a moment later, not at once: looked at until it is, or the time is up
        alive = group_has_a_live_process(group, signal_group=signal_group)
        after = process_table(listing=listing)
        left = sorted(pid for pid, _parent, pgid in after or [] if pgid == group or pid in below)
        if before is None or after is None:
            if not alive or clock() >= end:
                return "a process of its group is still there, and ps could not list them" if alive else "ps could not list the processes, so what is left of it is not known"
        elif not alive and not left:
            return ""
        elif clock() >= end:
            return ("still there: process " + ", ".join(str(pid) for pid in left[:8]) + (" and more" if len(left) > 8 else "")) if left else "a process of its group is still there"
        pause(0.05)


def loopback_peer_owners(local_port: int, peer_port: int, *, listing: Callable[[int], str] | None = None) -> set[int]:
    """The user ids that hold the SERVER side of one loopback connection: the socket whose local end is the port we connected to and whose remote
    end is our own local port. Empty: no process of this user (or none that lsof may show us) holds it. Fail closed: a listing that is not what
    it should be is a `Refused`."""
    wanted = f"{LOOPBACK}:{peer_port}->{LOOPBACK}:{local_port}"
    owners: set[int] = set()
    uid: int | None = None
    for line in (listing or lsof_loopback)(peer_port).splitlines():
        kind, value = line[:1], line[1:]
        if kind == "p":
            uid = None  # a new process: its user id follows
        elif kind == "u":
            if not value.isascii() or not value.isdigit():
                raise Refused(f"cannot tell who answers on port {peer_port} (the list of sockets is not what it should be): nothing was sent")
            uid = int(value)
        elif kind == "n" and value == wanted:
            if uid is None:
                raise Refused(f"cannot tell who answers on port {peer_port} (the list of sockets is not what it should be): nothing was sent")
            owners.add(uid)
    return owners


def verify_loopback_peer(
    sock: socket.socket,
    *,
    platform: str | None = None,
    listing: Callable[[int], str] | None = None,
    pause: Callable[[float], None] | None = None,
) -> None:
    """The check that matters, made on the CONNECTED socket before one byte is sent: who holds the other end of THIS connection (a check of the
    port before connecting leaves a gap in which somebody else binds it). Both ends must be 127.0.0.1 and the holder must be this user or root.
    Nobody we can see, or anybody else, is a refusal and nothing is sent. It says whose the other end is, not what is behind it (see above: the
    holder and where it forwards to are trusted). macOS only: Linux has the unix socket, and for the web port its own table (`crewhub_host.py`)."""
    if not is_macos(platform):
        raise Refused("the loopback connection to the API is for macOS only: nothing was sent")
    local, peer = sock.getsockname(), sock.getpeername()
    if sock.family != socket.AF_INET or local[0] != LOOPBACK or peer[0] != LOOPBACK:
        raise Refused("the connection to the API is not on 127.0.0.1: nothing was sent")
    owners: set[int] = set()
    for attempt in range(PEER_TRIES):
        if attempt:
            (pause or time.sleep)(PEER_PAUSE_S)
        owners = loopback_peer_owners(local[1], peer[1], listing=listing)
        if owners:
            break
    if not owners:
        raise Refused(f"cannot tell who answers on port {peer[1]} (no process of this user holds the other end of the connection): nothing was sent")
    foreign = owners - {os.getuid(), 0}
    if foreign:
        raise Refused(f"another user (id {', '.join(str(u) for u in sorted(foreign))}) answers on port {peer[1]}, not this install's API: nothing was sent")


# -- the folder judge of the folder report (CL-263, CL-266; moved here by CL-592.6) ---------------------------------------------------------
# ONE copy for `crewhub.py` (doctor --report) and `crewhub_host.py` (folders report|check --deploy, since CL-672): they keep the old names as aliases of these.

FOLDER_MAX = 512
MAX_REPORT_FOLDERS = 110
MAX_APPROVED_ROOTS = 16  # CL-592.6 C: the most roots a host.toml may name
PROJECT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
FOLDER_COMPONENT = re.compile(r"[A-Za-z0-9._@+](?:[A-Za-z0-9._@+ -]*[A-Za-z0-9._@+-])?", re.ASCII)


def folder_syntax_ok(path: object) -> bool:
    """The API's folder syntax (`domain/folders.py`): absolute, normalised, plain components, not `/`."""
    if not isinstance(path, str) or not 2 <= len(path) <= FOLDER_MAX or not path.startswith("/"):
        return False
    return all(FOLDER_COMPONENT.fullmatch(part) is not None and part not in (".", "..") for part in path[1:].split("/"))


def under_a_root(path: str, roots: Sequence[str]) -> bool:
    """By PARTS: the path is a root or lies below one (a root is already a normalised real path)."""
    parts = path.split("/")
    return any(parts[: len(root.split("/"))] == root.split("/") for root in roots)


def judge_folder(path: str, roots: Sequence[str], uid: int | None = None) -> str | None:
    """None when the folder is fine on THIS machine, else the problem: `outside_roots` (decided BEFORE any file system call, so the
    answer never tells what exists outside the approved roots), then walking the path one directory at a time from `/` without
    following a link: `missing`, `symlink` (a link at ANY component), `not_directory`, `unreadable`; then `not_owned` (not by the
    user running this) and no read or search permission (`unreadable`); then the route to it (the shared `hostpath` rule, as every other route of the host
    client): a directory above it that is somebody else's or that group or others can write (a sticky one aside) is `not_owned` too. Nothing is created,
    changed or followed. CL-266: that route rule is applied to the `fstat` of each directory descriptor THIS walk opened (`WalkedRoute`), never to
    the path by name afterwards: a directory above the folder that is swapped for a link after it was opened cannot send the answer outside the roots."""
    if not folder_syntax_ok(path) or not under_a_root(path, roots):
        return "outside_roots"
    uid = os.getuid() if uid is None else uid
    # What a directory above the folder must be (ours or root's, not writable by group or others, a sticky one aside; in a user namespace root's directories show as the
    # overflow uid, which counts as root ONLY for the directories strictly above the APPROVED ROOT that holds the folder (root /srv/projects: `/` and `/srv`) and, under the
    # home, the home's own system directories; the approved root and everything below must be ours). Judged on the descriptors of the walk below.
    holder = max((r for r in roots if under_a_root(path, [r])), key=len)
    system = [str(p) for p in Path(holder).parents]
    home = os.environ.get("HOME", "")
    if home and under_a_root(path, [home]):
        system += HOME_USERNS_DIRS
    route = WalkedRoute(tuple(dict.fromkeys(system)))  # said at the END, so the answers keep their order: missing / symlink / not_directory / unreadable, then not_owned, unreadable, then the route
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    fd = os.open("/", flags | os.O_NOFOLLOW)
    try:
        parts = path[1:].split("/")
        try:
            route.above("/", os.fstat(fd))
        except OSError:
            route.unreadable()
        for number, part in enumerate(parts):
            try:
                nxt = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    return "missing"
                if exc.errno in (errno.ENOTDIR, errno.ELOOP):
                    try:
                        return "symlink" if stat.S_ISLNK(os.lstat(part, dir_fd=fd).st_mode) else "not_directory"
                    except OSError:
                        return "missing"
                return "unreadable"
            os.close(fd)
            fd = nxt
            if number < len(parts) - 1:  # every directory ABOVE the folder, judged as it is held; the folder itself is judged by its owner below
                try:
                    route.above("/" + "/".join(parts[: number + 1]), os.fstat(fd))
                except OSError:
                    route.unreadable()
        held = os.fstat(fd)
        if held.st_uid != uid:
            return "not_owned"
        if not os.access(".", os.R_OK | os.X_OK, dir_fd=fd):
            return "unreadable"
        route.folder(path, held)  # the folder itself keeps the mode rule of the old walk (group/other-writable and not sticky = not_owned), on ITS descriptor
        return None if route.accepted() else "not_owned"  # a route somebody else can change is not a folder this machine can vouch for
    finally:
        os.close(fd)


def check_folders(lines: Sequence[dict[str, Any]], roots: Sequence[str]) -> list[dict[str, Any]]:
    """Each asked folder checked on this machine, in the shape the v2 report carries."""
    out = []
    for item in lines:
        problem = judge_folder(item["path"], roots)
        out.append({"project": item["project"], "projectRevision": item["projectRevision"], "role": item["role"], "path": item["path"], "ok": problem is None, "problem": problem})
    return out


def parse_folder_lines(raw: bytes) -> list[dict[str, Any]] | None:
    """The answer of `GET /api/hosts/<id>/folders` as the lines this machine understands, or None for anything but a well-formed answer (size caps, the exact
    shape; a line it does not understand is dropped: not checked, not reported)."""
    if len(raw) > 64 * 1024:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    lines = data.get("folders") if isinstance(data, dict) else None
    if not isinstance(lines, list) or len(lines) > MAX_REPORT_FOLDERS:
        return None
    out = []
    seen: set[tuple[str, str]] = set()  # the server refuses a report that names a (project, path) twice: the first line is kept
    for item in lines:
        if not (
            isinstance(item, dict)
            and set(item) == {"project", "projectRevision", "role", "path"}
            and isinstance(item["project"], str) and PROJECT_SLUG_RE.fullmatch(item["project"])
            and type(item["projectRevision"]) is int and 1 <= item["projectRevision"] < 2**53
            and item["role"] in ("root", "extra")
            and folder_syntax_ok(item["path"])
        ):
            continue  # a line this doctor does not understand is not checked and not reported
        if (item["project"], item["path"]) in seen:
            continue
        seen.add((item["project"], item["path"]))
        out.append(item)
    return out


def home_root(home: str) -> list[str]:
    """The user's home, resolved ONCE as a real path (a link in it is gone), and only when it has the API's folder syntax; else no root at all (every folder is then `outside_roots`)."""
    try:
        real = os.path.realpath(home)
    except (OSError, ValueError):
        return []
    return [real] if folder_syntax_ok(real) and os.path.normpath(real) == real else []


def roots_from_host_toml(raw: bytes | None, home: str) -> list[str]:
    """The approved roots from the whole text of `host.toml` (None: there is no file) and the user's home: `[folders] approved_roots = ["/home/ann", ...]`; the user's home only when the file does not exist or has no such
    setting. ANYTHING invalid (a file that cannot be parsed, `folders` that is not a table, a value that is not a list of at most 16 valid, normalised folders) is NO root at all (every folder is then `outside_roots`): a typo
    never widens what is allowed. Reading the file (and its size rule) stays with the host script: it answers no root at all for a file it cannot read whole."""
    import tomllib

    default = [home] if folder_syntax_ok(home) and os.path.normpath(home) == home else []
    if raw is None:
        return default
    try:
        data = tomllib.loads(raw.decode())
    except (ValueError, UnicodeDecodeError):
        return []
    if "folders" not in data:
        return default
    folders = data["folders"]
    if not isinstance(folders, dict):
        return []
    if "approved_roots" not in folders:
        return default
    roots = folders["approved_roots"]
    if not (isinstance(roots, list) and len(roots) <= MAX_APPROVED_ROOTS and all(folder_syntax_ok(r) and os.path.normpath(r) == r for r in roots)):
        return []
    return list(roots)


def _main(argv: list[str]) -> int:
    """`python3 -I hostpath.py check-program <path>`: for `team-probe.sh`, which is bash. Exit 0 the program may be run; 1 it may not (the sentence, naming the file, on stderr); 2 usage."""
    if len(argv) != 3 or argv[1] != "check-program":
        print("usage: hostpath.py check-program <absolute path>", file=sys.stderr)
        return 2
    try:
        check_program(argv[2])
    except Refused as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
