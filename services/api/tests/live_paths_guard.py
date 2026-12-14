"""CL-637: no test touches a LIVE path of this host. One guard, installed once per process from `conftest.py`, in every test (door tests or not), and in every
worker under `-n 2` (each worker imports the conftest and installs its own).

THE THREAT MODEL is an honest mistake: a test that leaves a setting at its default (`Settings.socket_path` is `/run/crewhub-loops/api.sock`) and so connects to a
live API or unlinks a live install's `keys-ready` marker. It closes that road. It is not a defence against a hostile test (a symlink in a temp folder that points at
a live path, an open that names a directory by a file descriptor, or a read that only `stat`s are outside it: Python has no audit event for `stat`).

WHAT IS WATCHED (exactly these, nothing more is hard-coded):
- every path under `/run/crewhub-loops` or under a HOST FOLDER (this host's live data folder and the dossier's release folder, read from the values file outside the
  repository: `VALUES_FILE` below; CL-491): `open` (read or write), unlink, rename, mkdir, rmdir, symlink and
  link (the link's own name), truncate, chmod, chown, utime, listdir, scandir, walk, chdir, `shutil` copies/moves/removals, `sqlite3.connect` (a `file:` URI is
  decoded first, percent escapes too: the product opens `file:...?mode=ro` databases), a process started with the live folder as its program or its `cwd`
  (`subprocess.Popen`, `os.posix_spawn`, `os.exec`, `os.spawn`), and a unix socket's `connect` or `bind`; a name with two leading slashes is the root's, as on Linux;
- the known places of real minisign keys (CL-610.9, the coordinator): `~/.minisign` as a path like the ones above (the dossier's release folder is a host folder), and every file named `*.key`
  under `~/.config` (the REAL home, from the password database, not `$HOME`). The guard only compares NAMES: it never opens, lists or reads any of them;
- the REAL home's Claude account places (CL-610.9, the coordinator): `~/.claude`, `~/.claude-flowz` (any file in them, `.credentials.json` and `.claude.json` included) and `~/.claude.json`, as paths like the
  first two (a Claude account in a test lives only under the test's own temp HOME);
- ports 8091 and 9443 (`LIVE_PORTS`): `connect` or `bind` of any address.

HOW: `sys.addaudithook` cannot be removed, so the hook is installed ONCE per process and does nothing unless the event is one of the watched names (a frozenset
lookup, so a run of millions of audit events pays almost nothing). A touch is BLOCKED (the hook raises `LivePathTouchError`, a `PermissionError`, before the syscall: the
live path is never reached) and RECORDED with the node id of the test that is armed. A product `except OSError` may swallow the raise, so the record is what fails the
test: at teardown (`conftest.pytest_runtest_teardown`, a wrapper that runs after every other teardown), naming every touch. If that teardown ALREADY raised (a fixture
error, `pytest.exit`, a KeyboardInterrupt) its exception goes on unchanged, with the touches added as a note, and they are handed to the session's end so the run
still fails; only a teardown that raised nothing is failed with `pytest.fail`. A touch outside any test (the session start, between two tests) is held and fails the NEXT test of that process, saying so; one made after
the LAST test (the session's end) is drained by `conftest.pytest_sessionfinish`, which fails the run (exit status) and names it, a `-n 2` worker handing its own to
the controller."""

import errno
import os
import pwd
import stat
import sys
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import unquote

LIVE_RUN_DIR = "/run/crewhub-loops"  # the service install's run folder: the API socket and the `keys-ready` marker (`Settings.socket_path`)
LIVE_PORTS = (8091, 9443)  # the live API's and the live web's ports (AGENTS.md: never these)

# CL-610.9 (releases, the coordinator): the KNOWN PLACES OF REAL MINISIGN KEYS, which the release flow signs with (CL-594). A touch of one is a failure, like a live path. The real
# home is read from the PASSWORD DATABASE, never from `$HOME`: a test's HOME is private (a temp folder), so `~` of `$HOME` would guard nothing. Nothing here is ever
# opened, listed or read by the guard or by a test: they are NAMES the judge compares a touched path with.
REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir
MINISIGN_DIR = REAL_HOME + "/.minisign"  # the folder minisign keeps its keys in
KEY_FILES_UNDER = (
    REAL_HOME + "/.config"
)  # every file named `*.key` anywhere under it (a key a tool keeps in its own config folder)
KEY_SUFFIX = ".key"


# CL-610.9 (owner delegations, the coordinator): the REAL home's Claude account places. A test never reads or writes a real Claude account file: `~/.claude` and `~/.claude-flowz` (the folders of
# the accounts, with their `.credentials.json` and `.claude.json`) and `~/.claude.json` (the file Claude keeps beside them) are protected as paths like the places above; a Claude
# account in a test lives only under the test's own temp HOME. Names only, from the password database: the guard never opens, lists or reads any of them.
def claude_places(home: str) -> list[str]:
    """The places of Claude account files under `home`: the two account folders and the settings file beside them. (`.claude-flowz` is not inside `.claude`: both are named.)"""
    return [f"{home}/.claude", f"{home}/.claude-flowz", f"{home}/.claude.json"]


# What is protected right now. Module state so that the guard's own tests can point it at a temp folder and a free port (they never touch a live path to prove it).
PROTECTED_PATHS: list[str] = [
    LIVE_RUN_DIR,
    MINISIGN_DIR,
    *claude_places(REAL_HOME),
]  # `install()` adds the HOST FOLDERS (below) and the values file's folder at the end


# CL-491 (the coordinator's word on design note v2 and on round 1): THIS HOST'S OWN FOLDERS (its live data folder, the dossier's release folder) are not in the repository. They
# are read from a VALUES FILE outside it, under the real home: one absolute folder per line, taken AS IT STANDS (`_read_values`); a line that starts with `#` is a comment (a comment
# line with a bad character is a bad line: CL-753); trailing slashes are dropped. The deploy lead writes it on this host; a tester with an install writes their own live folders into it. Read ONCE per process by `install()` (each xdist worker reads it for
# itself), BEFORE its folder becomes a protected name.
#   - a values file that EXISTS is always read: its distinct folders are protected (as names: one that does not exist on disk is still protected, and is no stop), and a
#     file that exists but is BAD (unreadable, not a regular file, empty, any bad line) is a STOP, with or without a marker;
#   - a MISSING file is a stop only where an INSTALL MARKER is (the product's own install places under the real home, stat only: never opened or listed). A machine with
#     neither the file nor a marker (a stranger's clone) runs with the places above only, and the header says so.
#   - a refusal of a touch of a host place never says its path (`_said`): a value of the file must not reach pytest's output.
#   - The limit, said: an install whose config folder was moved (`CHL_HOST_CONFIG_DIR`) and that has no `~/.local/bin/crewhub` looks like a stranger's clone (no environment is read).
VALUES_FILE_SPELLED = "~/.config/crewhub-loops-tests/protected-folders"  # as the sentences say it (no home path in a message)
VALUES_FILE = REAL_HOME + VALUES_FILE_SPELLED[1:]
VALUES_FOLDER = os.path.dirname(VALUES_FILE)
INSTALL_MARKERS: tuple[tuple[str, str], ...] = (
    (
        REAL_HOME + "/.local/bin/crewhub",
        "the installed program ~/.local/bin/crewhub",
    ),  # clients/service_cmd.py writes its wrapper there
    (
        REAL_HOME + "/.config/crewhub-loops",
        "the product's config folder ~/.config/crewhub-loops",
    ),  # CHL_HOST_CONFIG_DIR's default (clients/crewhub.py, crewhub_host.py)
)
VALUES_ENTRY_MAX = 64  # entries; a longer file is a mistake, not a list of live folders
VALUES_BYTES_MAX = 65536  # bytes; a longer file is a mistake too
_BOM = chr(0xFEFF)  # a byte-order mark at the very start of the file is dropped
HOST_FOLDERS: list[
    str
] = []  # what `install()` read: DISTINCT folders, in the file's order (the guard's own tests ask the judge about each)
HEADER: list[str] = [
    "live-paths guard: not installed"
]  # the run's header line (conftest's `pytest_report_header`, shown only WITHOUT `-q`): a COUNT, never a folder
# A refusal of a touch of a HOST place says these words, never the path (a value of the values file must not reach pytest's output, nor a pasted log). Set by `install()`.
_HOST_WORDS: dict[str, str] = {}


class HostFoldersStop(SystemExit):
    """The run does not start: the values file exists and is bad, or it is missing on a machine with an install marker. A `SystemExit`, so pytest prints its ONE sentence
    (no traceback when the conftest is loaded as a start-up conftest) and exits non-zero, before any test and before any xdist worker starts."""


_NOT_PLAIN_CATEGORIES = frozenset(
    {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
)  # control, format, surrogate, private, unassigned, line and paragraph separators


def _not_plain(c: str) -> bool:
    """A character no entry may hold: one of the categories above (C0 and C1 controls, a zero-width space, a byte-order mark inside), or any space but the plain one."""
    return unicodedata.category(c) in _NOT_PLAIN_CATEGORIES or (
        c != " " and (c.isspace() or unicodedata.category(c) == "Zs")
    )


def _entry_problem(entry: str) -> str | None:
    """Why this line of the values file, AS IT STANDS, is not an absolute folder the guard can protect, or None. Never says the entry itself."""
    if any(_not_plain(c) for c in entry):
        return "holds a control character (a tab included), a format character or a space other than the plain space"
    if entry[0].isspace() or entry[-1].isspace():
        return "has white space at its start or end"
    if " #" in entry:
        return "holds ' #' (a comment is a whole line that starts with #)"
    if not entry.startswith("/"):
        return "is not an absolute path"
    parts = entry.rstrip("/").split("/")[1:]
    if not parts or parts == [""]:
        return "is the root folder (it would refuse every path)"
    if any(p in ("", ".", "..") for p in parts):
        return "is not a plain path (an empty, '.' or '..' part)"
    return None


def run_places(raw: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
    """CL-753: the places THIS RUN stands in, read from the process (never from the values file): the real home, this checkout, the temp root and the Python in use. Each is
    given as spelled AND as resolved (`realpath`), so an entry that holds one only through a link is caught too. `raw` is for the guard's own tests (fake places)."""
    if raw is None:
        checkout = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        )  # AS SPELLED (tests, api, services, the root): the resolved form is added below like every place's
        raw = [
            (REAL_HOME, "the real home"),
            (checkout, "this checkout"),
            (tempfile.gettempdir(), "the temp folder"),
            (sys.prefix, "the Python in use"),
            (sys.base_prefix, "the Python in use"),
        ]
    places: list[tuple[str, str]] = []
    for place, kind in raw:
        for spelling in (os.path.normpath(place), os.path.realpath(place)):
            if (spelling, kind) not in places:
                places.append((spelling, kind))
    return places


def _covers_run(folder: str, places: list[tuple[str, str]]) -> str | None:
    """The KIND of run place that this entry equals or holds (whole path components, as the judge compares), else None: protecting it would refuse the run itself."""
    for place, kind in places:
        if place == folder or place.startswith(folder + "/"):
            return kind
    return None


def _read_values(
    values_file: str, places: list[tuple[str, str]] | None = None
) -> tuple[list[str] | None, str | None]:
    """(the distinct folders, None), or (None, the problem). The file is looked at first with a stat (a named pipe would make a read hang): only a regular file, or a link
    to one, is read, and at most VALUES_BYTES_MAX bytes of it. Lines are split on the newline only; a carriage return directly before a newline, and a byte-order mark at the start, are dropped (any other carriage return is a bad character).
    A blank line is skipped; a line whose FIRST character is # is a comment, but a comment line that holds a bad character is a BAD line (CL-753); every other line is
    an entry, taken as it stands; trailing slashes (any number) are dropped."""
    try:
        if not stat.S_ISREG(os.stat(values_file).st_mode):
            return None, "unreadable (not a regular file)"
    except FileNotFoundError:
        if os.path.lexists(
            values_file
        ):  # a name IS there (a link that leads nowhere): it exists and cannot be read, so it is bad, not missing
            return None, "unreadable (a link that leads nowhere)"
        return None, "missing"
    except OSError as error:
        return None, f"unreadable ({type(error).__name__})"
    try:
        with open(values_file, "rb") as f:
            data = f.read(VALUES_BYTES_MAX + 1)
    except OSError as error:
        return None, f"unreadable ({type(error).__name__})"
    if (
        len(data) > VALUES_BYTES_MAX
    ):  # BEFORE the decode: the byte at the limit may split a character (CL-753)
        return None, f"bad: longer than {VALUES_BYTES_MAX} bytes"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return None, f"unreadable ({type(error).__name__})"
    folders: list[str] = []
    places = run_places() if places is None else places  # read once, from the process
    lines = text.removeprefix(_BOM).split("\n")
    for number, line in enumerate(lines, 1):
        entry = (
            line.removesuffix("\r") if number < len(lines) else line
        )  # a carriage return is dropped ONLY right before a newline
        if entry == "" or (entry.startswith("#") and not any(_not_plain(c) for c in entry)):
            continue  # a comment line is skipped only when it holds no bad character: a lone CR in it would hide what follows (the reader's P2)
        bad = _entry_problem(entry)
        if bad is not None:
            return None, f"bad: its line {number} {bad}"
        folder = entry.rstrip("/")
        covered = _covers_run(folder, places)
        if covered is not None:  # CL-753: a clean stop, not a storm of refusals in every test
            return (
                None,
                f"bad: its line {number} covers the run itself ({covered} is inside it; list the live folder itself, or a folder below, never one that holds {covered})",
            )
        if folder not in folders:
            folders.append(folder)
        if len(folders) > VALUES_ENTRY_MAX:
            return None, f"bad: more than {VALUES_ENTRY_MAX} folders"
    if not folders:
        return None, "empty (no folder in it)"
    return folders, None


def host_folders(
    values_file: str,
    markers: tuple[tuple[str, str], ...],
    places: list[tuple[str, str]] | None = None,
) -> tuple[list[str], str]:
    """The distinct host folders the values file names, and the header line. Raises `HostFoldersStop` when the file EXISTS and is bad (unreadable, empty, a bad line), with
    or without a marker, and when it is MISSING on a machine with an install marker. A missing file without a marker is no stop: the header says so. No value is ever said."""
    folders, problem = _read_values(values_file, places)
    if folders is not None:
        return (
            folders,
            f"live-paths guard: {len(folders)} host folder(s) protected (from {VALUES_FILE_SPELLED})",
        )
    present = [
        said for path, said in markers if os.path.lexists(path)
    ]  # a stat (no audit event): nothing is opened or listed
    if problem != "missing" or present:
        where = (
            f"this machine has a crewhub install ({' and '.join(present)}), but " if present else ""
        )
        raise HostFoldersStop(
            f"CL-491: {where}the live-paths guard's values file {VALUES_FILE_SPELLED} is {problem}, so NO test runs: a test could then write into your live data. "
            "Write it: one absolute folder per line (your live data folder, and any other folder no test may touch), nothing else on the line; a line that starts with # is a "
            "comment (one with a bad character in it is a bad line). On the project's host the deploy lead writes it."
        )
    return (
        [],
        f"live-paths guard: no host folders configured (the values file {VALUES_FILE_SPELLED} is missing; no crewhub install found here)",
    )


def host_words(folders: list[str], values_folder: str) -> dict[str, str]:
    """What a refusal says for each host place, by its protected name: the entry's place among the distinct entries, or the values file's folder."""
    words = {
        folder: f"host folder {index} of the values file" for index, folder in enumerate(folders, 1)
    }
    words.setdefault(values_folder, "the values file's folder")
    return words


PROTECTED_KEY_ROOTS: list[str] = [
    KEY_FILES_UNDER
]  # under each, a name that ends in KEY_SUFFIX is protected (no other file is)
PROTECTED_PORTS: set[int] = set(LIVE_PORTS)

# event -> which of its arguments name a path that is TOUCHED (symlink(src, dst) touches `dst` only: `src` is text of the link)
PATH_EVENTS: dict[str, tuple[int, ...]] = {
    "open": (0,),
    "os.remove": (0,),
    "os.rename": (0, 1),
    "os.rmdir": (0,),
    "os.mkdir": (0,),
    "os.symlink": (1,),
    "os.link": (0, 1),
    "os.truncate": (0,),
    "os.chmod": (0,),
    "os.chown": (0,),
    "os.utime": (0,),
    "os.listdir": (0,),
    "os.scandir": (0,),
    "os.walk": (0,),
    "os.chdir": (0,),
    "shutil.copyfile": (0, 1),
    "shutil.copytree": (0, 1),
    "shutil.move": (0, 1),
    "shutil.rmtree": (0,),
    "sqlite3.connect": (
        0,
    ),  # a `file:` URI is decoded first (`_from_uri`): the product opens `file:...?mode=ro` with uri=True
    "subprocess.Popen": (
        0,
        2,
    ),  # the program and, as an honest mistake would, the cwd (`subprocess.run(..., cwd=live)`)
    "os.posix_spawn": (0,),
    "os.exec": (0,),
    "os.spawn": (1,),
}
SOCKET_EVENTS = frozenset({"socket.connect", "socket.bind"})
WATCHED = frozenset(PATH_EVENTS) | SOCKET_EVENTS


class LivePathTouchError(PermissionError):
    """The refusal a watched touch gets: raised before the operation, so nothing of the live path is reached."""


_node: str | None = None  # the test that is armed (None: no test is running)
_touches: list[tuple[str | None, str]] = []  # (node id or None, what), in order
_collectors: list[
    list[str]
] = []  # the guard's own tests collect the touches they make on purpose here, so they do not fail the test they run in
_session_lines: list[
    str
] = []  # touches of a test whose teardown raised: that exception is not replaced, so they are reported by the session's end
_installed = False


def _from_uri(name: str) -> str:
    """The path of a sqlite `file:` URI (`file:/p?mode=ro`, `file:///p`, `file://localhost/p`, `file:rel?x`), percent escapes decoded, query and fragment cut off."""
    rest = name[5:].split("#", 1)[0].split("?", 1)[0]
    if rest.startswith("//"):  # an authority: `file://host/path` (`file:///path` has an empty one)
        rest = rest[2:]
        slash = rest.find("/")
        rest = rest[slash:] if slash >= 0 else ""
    return unquote(rest)


# CL-610.9 (releases, outside review r1 on #1322; owner delegations, outside review r1 on #1327): a path is ALSO judged where its symbolic links lead (`os.path.realpath`), so a link in the repository,
# in the test's own temp folder or anywhere else that points at a live path, a key place or a Claude account place is caught (a test's own links INSIDE tmp lead to tmp and are
# free: the judge compares where they end). Only a pseudo folder is not resolved (nothing there is a link to a protected place). A cheap prefix check first, then one cached folder
# lookup and one `lstat` of the last name per path, so the many reads of source files, libraries and temp files cost one lookup each.
_NO_RESOLVE = ("/proc/", "/sys/", "/dev/")


_DIRS: dict[
    str, str
] = {}  # folder -> where it really is, kept for the whole run: most reads are of files in a few folders (the libraries, the repository)


_DIRS_MAX = 4096  # the cache is cleared when it holds this many folders (a long run of many temp folders keeps it small)


def _resolved(path: str) -> str:
    """Where `path` leads once its links are followed: its folder from the cache, then the one lookup its own last name needs. A folder is CACHED only when every component exists
    (`realpath(strict=True)`: a dangling link, whose target may later be made as a link into a protected place, or a missing folder is resolved AGAIN next time). A link made in the
    MIDDLE of the run above a folder that was already resolved and cached is not seen (an honest-mistake guard: a test that does that is not a slip of a default)."""
    folder, name = os.path.split(path)
    real = _DIRS.get(folder)
    if real is None:
        try:
            real = os.path.realpath(folder, strict=True)
        except OSError:
            real = os.path.realpath(
                folder
            )  # a missing part or a dangling link: judged where it leads NOW, not kept
        else:
            if len(_DIRS) >= _DIRS_MAX:
                _DIRS.clear()
            _DIRS[folder] = real
    full = os.path.join(real, name)
    return os.path.realpath(full) if os.path.islink(full) else full


def _under(path: str) -> str | None:
    """The protected prefix that `path` is, or is inside (the name as given, made absolute and normalised: no link is followed), else None."""
    if path.startswith(
        "//"
    ):  # Linux: two leading slashes name the root, as one does (`normpath` would keep them)
        path = "/" + path.lstrip("/")
    if not path.startswith("/"):
        path = os.path.join(os.getcwd(), path)
    original = path  # the absolute spelling AS GIVEN: `link/../x` leads out of the folder a link points to, which normalising the `..` away first would hide
    if "/./" in path or "/../" in path or "//" in path or path.endswith(("/.", "/..")):
        path = os.path.normpath(path)
    hit = _prefix_hit(path)
    if hit is not None or path.startswith(_NO_RESOLVE):
        return hit
    real = _resolved(original)
    return _prefix_hit(real) if real != path else None


def _prefix_hit(path: str) -> str | None:
    """The protected prefix or key root that this absolute, normalised path is, or is inside; else None. No link is followed. A HOST place wins over another prefix that
    also holds the path, so that its refusal never says the path (`_said`)."""
    hit = None
    for prefix in PROTECTED_PATHS:
        if path == prefix or path.startswith(prefix + "/"):
            if prefix in _HOST_WORDS:
                return prefix
            if hit is None:
                hit = prefix
    if hit is not None:
        return hit
    if path.lower().endswith(KEY_SUFFIX):
        for root in PROTECTED_KEY_ROOTS:
            if path.startswith(root + "/"):
                return root
    return None


def _spelled_through_host(name: str) -> str | None:
    """CL-753: the words of a HOST place that the name's SPELLING passes through on its way to another protected place (`host/../../other`), else None: such a refusal
    must not print the spelling either. Each leading part of the absolute spelling is normalised and compared, so `..` steps are followed as the kernel would read them."""
    if not _HOST_WORDS:
        return None
    absolute = name if name.startswith("/") else os.path.join(os.getcwd(), name)
    if absolute.startswith(
        "//"
    ):  # the root, as `_under` folds it (`normpath` keeps exactly two leading slashes)
        absolute = "/" + absolute.lstrip("/")
    parts = absolute.split("/")
    for end in range(2, len(parts) + 1):
        step = os.path.normpath("/" + "/".join(parts[1:end]))
        for place, words in _HOST_WORDS.items():
            if step == place or step.startswith(place + "/"):
                return words
    return None


def _said(name: str, hit: str) -> str:
    """How a refusal names what was touched: the name itself, or, for a HOST place (an entry of the values file, the file, its folder), fixed words with the entry's
    number and nothing of the path or of what stands under it (CL-491: no value of the values file in pytest's output)."""
    words = _HOST_WORDS.get(hit)
    if words is None:
        through = _spelled_through_host(name)
        return name if through is None else f"a name spelled through {through}"
    absolute = os.path.normpath(name if name.startswith("/") else os.path.join(os.getcwd(), name))
    if absolute == hit:
        return words
    if words == "the values file's folder" and absolute == os.path.join(
        hit, os.path.basename(VALUES_FILE)
    ):
        return "the values file"
    return f"a name in {words}"


def _judge(event: str, args: tuple) -> str | None:  # type: ignore[type-arg]
    """What is touched, as a sentence for the failure, or None: this event is not a touch."""
    if event in SOCKET_EVENTS:
        address = args[1]
        if isinstance(address, tuple):
            port = address[1] if len(address) >= 2 else None
            if isinstance(port, int) and port in PROTECTED_PORTS:
                return f"{event.split('.')[1]} to port {port}"
            return None
        if isinstance(address, (str, bytes, os.PathLike)):
            name = os.fsdecode(address)
            if name.startswith("\0"):
                return None  # the abstract namespace names no file
            hit = _under(name)
            if hit is not None:
                return f"{event.split('.')[1]} of the unix socket {_said(name, hit)}"
        return None
    for index in PATH_EVENTS[event]:
        if index >= len(args):
            continue
        raw = args[index]
        if raw is None or isinstance(
            raw, int
        ):  # a file descriptor, or the current directory: no name to judge
            continue
        try:
            name = os.fsdecode(raw)
        except TypeError:
            continue
        if event == "sqlite3.connect" and name.startswith("file:"):
            name = _from_uri(name)
        hit = _under(name)
        if hit is not None:
            return f"{event} {_said(name, hit)}"
    return None


def _hook(event: str, args: tuple) -> None:  # type: ignore[type-arg]
    if event not in WATCHED:
        return
    what = _judge(event, args)
    if what is None:
        return
    if _collectors:
        _collectors[-1].append(what)
    else:
        _touches.append((_node, what))
    raise LivePathTouchError(
        errno.EPERM, f"CL-637: a test touched a live path ({what}); it was blocked"
    )


def install() -> None:
    """Once per process (the hook cannot be removed; it does nothing outside the watched events). The values file is read FIRST, while no hook of this guard is set, and
    only then are its folders and its own folder added to the protected names (so no test can rewrite or remove it). Raises `HostFoldersStop` (see `host_folders`)."""
    global _installed
    if not _installed:
        folders, HEADER[0] = host_folders(VALUES_FILE, INSTALL_MARKERS)
        HOST_FOLDERS[:] = folders
        _HOST_WORDS.update(host_words(folders, VALUES_FOLDER))
        PROTECTED_PATHS.extend([*folders, VALUES_FOLDER])
        sys.addaudithook(_hook)
        _installed = True


def current() -> str | None:
    return _node


def arm(node_id: str) -> list[str]:
    """A test starts (before its fixtures): touches from now on are its own. Returns the touches held since the last test (made outside any test)."""
    global _node
    held = [what for node, what in _touches if node is None]
    _touches[:] = [t for t in _touches if t[0] is not None]
    _node = node_id
    return held


def disarm() -> list[str]:
    """The test is over (after its fixtures were torn down): the touches it made, in order."""
    global _node
    node, _node = _node, None
    mine = [what for n, what in _touches if n == node and node is not None]
    _touches[:] = [t for t in _touches if t[0] != node or node is None]
    return mine


def hand_to_session(node_id: str, held: list[str], mine: list[str]) -> None:
    """A test's teardown raised an error of its own (a fixture error, `pytest.exit`, a KeyboardInterrupt): that exception must go on unchanged, so the touches are put
    in the exception as a note by the caller AND kept here, for the session's end to fail the run."""
    _session_lines.extend(
        f"{what} (test {node_id}, whose teardown raised: see the note on its error)"
        for what in [*mine, *held]
    )


def drain() -> list[str]:
    """Every touch still held when the session ends (made after the last test, handed over by a test whose teardown raised, or by a test whose teardown never
    ran): taken, in order."""
    held = [what for _node_id, what in _touches] + _session_lines
    _touches.clear()
    _session_lines.clear()
    return held


def failure_text(node_id: str, held: list[str], mine: list[str]) -> str | None:
    """The sentence that fails the test, or None when nothing was touched."""
    if not held and not mine:
        return None
    lines = [f"CL-637: {node_id} touched a LIVE path of this host (blocked, never reached):"]
    lines += [f"  - {what}" for what in mine]
    lines += [
        f"  - {what} (made outside any test, before this one: the session start or between two tests)"
        for what in held
    ]
    lines.append(
        "Give the test its own temporary path (a `tmp_path` socket_path, state folder or port 0): never a default that points at the live install."
    )
    return "\n".join(lines)


@contextmanager
def collecting() -> Iterator[list[str]]:
    """Touches made inside the block are collected into the yielded list (and still blocked) instead of failing the test: for the guard's own tests."""
    seen: list[str] = []
    _collectors.append(seen)
    try:
        yield seen
    finally:
        _collectors.pop()
