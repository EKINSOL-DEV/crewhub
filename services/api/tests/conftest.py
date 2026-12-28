"""CL-289: a brand-new in-memory database is migrated ONCE per run; every later `migrate(conn)` of an empty in-memory
database (a test's own `Database(":memory:")`, every `create_app` start) gets a copy of that result (sqlite backup,
2 ms) instead of applying the 60 files again (60 ms). Nothing is shared: each test writes only to its own copy.

The real runner still runs for everything else: a file database, a database that already has tables (an old
install a test builds by hand), a migration directory other than the repo's, or a stop before the head
(`migrate(conn, before)`). `test_migration_chain.py` checks the real batch result and its copy against a second,
independent upgrade from scratch that applies one file at a time."""

import collections
import fcntl
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

# CL-536: the service's CLI modules live in clients/ (standard library only, copied beside the launcher); the tests import them as plain modules
# (CHL_TEST_CLIENTS points a mutation run at a mutated copy)
sys.path.insert(
    0, os.environ.get("CHL_TEST_CLIENTS") or str(Path(__file__).resolve().parents[3] / "clients")
)

import argon2
import pytest  # noqa: E402  (the CL-637 hooks below need it; the rest of this file imports it again further down)

import caller_env
import child_env
import crewhub_loops.auth.service as auth_service
import crewhub_loops.db.migrate as runner
import crewhub_loops.seed.config_loader as config_loader  # CL-752: the tests' seed users (below)
import live_paths_guard  # noqa: E402
import no_plugins  # noqa: E402
import release_env  # noqa: E402
from caller_env import clear_caller_environment
from child_env import set_safe_defaults, unwritable_root
from crewhub_loops.domain import role_asks as _role_asks  # noqa: E402
from order_switch import (  # noqa: F401  (CL-631: the --test-order hooks live in tests/order_switch.py; importing them here registers them)
    pytest_addoption,
    pytest_collection_modifyitems,
)
from owner_id import OWNER_ID  # CL-491: the owner's id in one name (tests/owner_id.py)
from world_db import migrated

_role_asks.strict = True  # CL-853: a write of a project that asks no role is an error in every test

# CL-752 and CL-491.2 PR-2d: the repository's root config/ holds no register (users, agents, projects): an install seeds from
# config/generic. The tests' world is in tests/fixtures: its users (the owner and two members named by role) in seed-users/users.yaml,
# its agents and projects in seed-world/. The seed's ONE file reader (`config_loader._read`, used by `load_users` and `load_config`)
# reads the fixture whenever it is asked for one of those three files of the repository's ROOT config/; every other file (links, the
# seed/ folder, models, project types, ticket templates) is still read from config/ itself (no other copy).
_REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"
_FIXTURES = Path(__file__).resolve().parent / "fixtures"
TESTS_SEED_USERS = _FIXTURES / "seed-users" / "users.yaml"
TESTS_SEED = {  # what a test that COPIES config/ adds to its copy (`copy_tests_seed`)
    "users.yaml": TESTS_SEED_USERS,
    "agents.yaml": _FIXTURES / "seed-world" / "agents.yaml",
    "projects.yaml": _FIXTURES / "seed-world" / "projects.yaml",
}
_REDIRECT = {_REPO_CONFIG / name: fixture for name, fixture in TESTS_SEED.items()}
_real_read = config_loader._read


def _read_with_the_tests_world(path: Path) -> Any:
    return _real_read(_REDIRECT.get(Path(path).resolve(), path))


config_loader._read = _read_with_the_tests_world


def copy_tests_seed(folder: Path) -> None:
    """A test that copies config/ to change a file of it: the copy gets the tests' world too."""
    for name, fixture in TESTS_SEED.items():
        shutil.copyfile(fixture, folder / name)


# CL-637: NO TEST TOUCHES A LIVE PATH of this host (`/run/crewhub-loops`, the live data folder, ports 8091 and 9443): `tests/live_paths_guard.py` is installed ONCE per
# process (each `-n 2` worker imports this conftest and installs its own) and armed per test by the hooks below, which sit apart from every fixture so that a touch
# made while a module or session fixture is built is judged too. A touch is blocked, recorded with the test's node id, and fails that test at its teardown; one made
# after the last test fails the SESSION (exit status, and the touches named).
live_paths_guard.install()
release_env.install()  # CL-610.9 (the coordinator): the release, git and R2 variables are gone and watched from here on: before `pytest_sessionstart` builds `Settings` and the apps, in each xdist worker too
_release_reads_from_workers: list[str] = []
_live_paths_held: list[
    str
] = []  # touches made outside any test, held for the first test that starts after them
_live_paths_from_workers: list[
    str
] = []  # the controller of an `-n 2` run: what its workers reported at their end
_process_from_workers: list[
    str
] = []  # CL-638: the same for process starts made after a worker's last test


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: Any) -> None:
    if _abandoned_worlds:  # CL-638: a world's shutdown was given up; no other module may start while it could still touch process-global state
        pytest.exit(
            "CL-638: the shutdown of a door world was given up after "
            f"{WORLD_CLOSE_SECONDS:g} s and may still be running, so no further module is started (it could still write into the process-global state of the next one; "
            f"reader_log's counts and timer are such a state). Given up: {'; '.join(_abandoned_worlds)}",
            returncode=1,
        )
    _live_paths_held[:] = live_paths_guard.arm(item.nodeid)
    release_env.begin()  # what was read outside a test is held for the session's end
    _bitbucket_violations.clear()  # CL-875: judged by the teardown wrapper, after every finalizer
    _process_module[0] = getattr(
        getattr(item, "module", None), "__name__", None
    )  # before any fixture of the test (a module fixture too) is built; None for a stand-in item (test_live_paths_guard calls this hook by hand)


# CL-923: a launcher also switches off the keeping of bytecode while a test module still loads others. Those were then rewritten (their asserts, by pytest) in every worker of every
# run: 0.15 s before the first test. Each test module is loaded with the flag as it was at the start.
from _pytest.assertion.rewrite import AssertionRewritingHook as _RewritingHook  # noqa: E402

_real_exec_module = _RewritingHook.exec_module


def _exec_module(self: Any, module: Any) -> None:
    sys.dont_write_bytecode = _BYTECODE_OFF_AT_START
    _real_exec_module(self, module)


_RewritingHook.exec_module = _exec_module  # type: ignore[method-assign]


def pytest_collectstart(collector: Any) -> None:
    """CL-638: a start made while a test module is imported (collected) belongs to that module; from the first collected module on, a start outside any module is judged too."""
    if isinstance(collector, pytest.Module):
        _process_module[0] = collector.path.stem
        _process_armed[0] = True


def pytest_collectreport(report: Any) -> None:
    _process_module[0] = None
    sys.dont_write_bytecode = _BYTECODE_OFF_AT_START  # CL-756, below


# CL-756: the two launchers (`clients/crewhub_launch.py`, `clients/crewhub_backup.py`) set `sys.dont_write_bytecode = True` when imported (CL-491: no __pycache__
# beside an installed bin/). That stays as it is in production. A test module that imports one (directly or through a helper) turned it on for the rest of
# its pytest process, so pytest stopped writing its assertion-rewrite cache and rewrote ~270 test modules from source on every run (collection 3.4 s instead
# of 1.6 s in a fresh worktree). The flag the process started with (`-B`, PYTHONDONTWRITEBYTECODE) is put back after each collected module and each test.
_BYTECODE_OFF_AT_START = sys.dont_write_bytecode


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: Any, nextitem: Any) -> Any:
    """CL-635 (C): the whole run of one test (setup with its module fixtures, call, teardown) is wrapped: no plugins for an app of a module that does not use one, and the setting is put
    back when the test is over, whatever happened. A wrapper of the protocol (not of the setup hook) so that a test that calls a hook by hand with a stand-in item cannot leave it set."""
    module = getattr(getattr(item, "module", None), "__name__", None)
    _current_item[0] = item  # CL-875: `_cached_openapi` asks which test is running
    no_plugins.arm(module)
    caller_env.plant_sentinels(
        module
    )  # CL-633: before any fixture, so the autouse clear has something to clear (the self-test's module only)
    try:
        return (yield)
    finally:
        _current_item[0] = None
        try:
            caller_env.take_out_sentinels()
        finally:  # CL-633 (review): the plugin switch is put back whatever the sentinels' cleanup does
            no_plugins.disarm()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: Any, nextitem: Any) -> Any:
    """A wrapper: the report runs after every other teardown (the fixture finalizers, the module's and the session's too, which end inside the last test's teardown) and cannot be
    skipped by an exception one of them raises. A teardown that raised keeps ITS exception, unchanged (a fixture error keeps its traceback, `pytest.exit` and a KeyboardInterrupt still stop the run): the touches are added
    to it as a note and handed to the session's end (`pytest_sessionfinish`), which fails the run. Only a teardown that raised nothing is failed here.
    CL-638: the process starts a module made that is not on PROCESS_MODULES (recorded since the last report: setup of module fixtures, the test, every teardown) are reported the same way."""
    try:
        result = yield
    except BaseException as error:  # noqa: BLE001  (not replaced: noted, then raised again as it was)
        held, mine = list(_live_paths_held), live_paths_guard.disarm()
        _live_paths_held.clear()
        text = live_paths_guard.failure_text(item.nodeid, held, mine)
        reads = release_env.failure_text(item.nodeid, release_env.end())
        if text:
            error.add_note(text)
            live_paths_guard.hand_to_session(item.nodeid, held, mine)
        if reads:
            error.add_note(reads)
        starts = _take_process_starts()
        if starts:
            error.add_note("\n".join(starts))
        bitbucket = _take_bitbucket_violations()
        if bitbucket:
            error.add_note("\n".join(bitbucket))
        raise
    held, mine = list(_live_paths_held), live_paths_guard.disarm()
    _live_paths_held.clear()
    text = live_paths_guard.failure_text(item.nodeid, held, mine)
    reads = release_env.failure_text(item.nodeid, release_env.end())
    starts = _take_process_starts()
    bitbucket = _take_bitbucket_violations()
    text = "\n".join(filter(None, [text, reads, *starts, *bitbucket]))
    if text:
        pytest.fail(text, pytrace=False)
    return result


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    """xdist's controller: a worker that touched a live path after its last test says so in its `workeroutput` (see `pytest_sessionfinish`)."""
    _wj_nodedown(node, error)
    _live_paths_from_workers.extend(getattr(node, "workeroutput", {}).get("live_paths_held", []))
    _release_reads_from_workers.extend(
        getattr(node, "workeroutput", {}).get("release_reads_held", [])
    )
    _process_from_workers.extend(getattr(node, "workeroutput", {}).get("process_held", []))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: Any, exitstatus: Any) -> None:
    """Touches nobody judged (made after the last test: a session fixture's end, the app's shutdown) fail the run and are named. A worker of an `-n 2` run hands its
    own to the controller, which owns the exit status. CL-638: the process starts that were made after the last test's teardown are held the same way."""
    _wj_finish(session)
    caller_env.sweep_sentinels()  # CL-633: after an interrupt the fixtures' undo (run just before this, trylast) put the planted sentinels back
    held = live_paths_guard.drain()
    reads = release_env.drain()
    late = _take_process_starts()
    if hasattr(session.config, "workeroutput"):  # an xdist worker
        session.config.workeroutput["live_paths_held"] = held
        session.config.workeroutput["release_reads_held"] = reads
        session.config.workeroutput["process_held"] = late
        return
    held += _live_paths_from_workers
    _live_paths_from_workers.clear()
    reads += _release_reads_from_workers
    _release_reads_from_workers.clear()
    late += _process_from_workers
    _process_from_workers.clear()
    if reads:
        sys.stderr.write("\n" + str(release_env.failure_text(None, reads)) + "\n")
        if session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if late:
        sys.stderr.write(
            "\nCL-638: a process was started after the last test, by a module that is not on PROCESS_MODULES (blocked, never started):\n"
            + "".join(f"  - {what}\n" for what in late)
        )
        if session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if held:
        sys.stderr.write(
            "\nCL-637: a LIVE path of this host was touched after the last test (blocked, never reached):\n"
            + "".join(f"  - {what}\n" for what in held)
        )
        if session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


real_migrate = runner.migrate
_template: tuple[int, sqlite3.Connection] | None = None


def fresh_chain() -> tuple[int, sqlite3.Connection]:
    """Keep the real runner's return value as well as the database it built in a single batch."""
    global _template
    if _template is None:
        conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        _template = real_migrate(conn), conn
    return _template


def template() -> sqlite3.Connection:
    return fresh_chain()[1]


def _empty_memory_database(conn: sqlite3.Connection) -> bool:
    # CL-466: an empty FILE database gets the copy too (the file tests that start from nothing paid 70 ms for the chain each); test_migration_chain pins the copy to the real chain
    return (
        not conn.in_transaction
        and conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        and conn.execute("PRAGMA user_version").fetchone()[0] == 0  # CL-292: marked = real runner
    )


# CL-466: a test that wants "the database as it was at version N" copies the repo's first N files into a folder and migrates an empty database over it (70 ms for 70 files, per test).
# CL-923: a database at an old version is built when the first test of this worker asks for it (all of them took every worker 0.5 s and 180 MB, and few files use one), and kept as
# bytes, which no test can write in. It is built one file at a time by the real runner: from an empty database, or from the nearest lower version that was built that way before. A
# folder that holds exactly the repo's files up to some N, byte for byte, gets a copy. Any other folder (an added or changed file, a gap) still runs the real runner.
_REPO_MIGRATIONS = runner.MIGRATIONS_DIR  # as it is before any test: a version is built during one
_snapshots: dict[tuple[str, ...], tuple[int, bytes]] = {}


def _repo_names() -> tuple[str, ...]:
    return tuple(sorted(p.name for p in _REPO_MIGRATIONS.glob("*.sql")))


def snapshot(names: tuple[str, ...]) -> tuple[int, bytes]:
    """The version that the first files of the repo make, and the database at it. `names` are those files."""
    if names in _snapshots:
        return _snapshots[names]
    assert names and names == _repo_names()[: len(names)], "only the repo's own first files"
    start = max((n for n in _snapshots if n == names[: len(n)]), key=len, default=())
    import tempfile

    conn = sqlite3.connect(":memory:", isolation_level=None)
    quiet = runner.log.disabled
    runner.log.disabled = True  # the lines are not of the test that asks
    try:
        if start:
            conn.deserialize(_snapshots[start][1])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            version = 0
            for name in names:
                (folder / name).write_bytes((_REPO_MIGRATIONS / name).read_bytes())
                if name not in start:
                    version = real_migrate(conn, folder)
        _snapshots[names] = (version, conn.serialize())
    finally:
        runner.log.disabled = quiet
        conn.close()
    return _snapshots[names]


def _is_repo_prefix(directory: Path) -> tuple[str, ...] | None:
    names = tuple(sorted(p.name for p in directory.glob("*.sql")))
    if names and names == _repo_names()[: len(names)]:
        if all((directory / n).read_bytes() == (_REPO_MIGRATIONS / n).read_bytes() for n in names):
            return names
    return None


def migrate(
    conn: sqlite3.Connection, directory: Path = runner.MIGRATIONS_DIR, before: Any = None
) -> int:
    if not _empty_memory_database(conn):
        return real_migrate(conn, directory, before)
    if directory != runner.MIGRATIONS_DIR:
        names = _is_repo_prefix(directory)
        if names is None:
            return real_migrate(conn, directory)
        version, data = snapshot(names)
        conn.deserialize(data)
        return version
    template().backup(conn)
    return runner.current_version(conn)


runner.migrate = migrate  # before any module does `from crewhub_loops.db.migrate import migrate`


# Speed-up D: the app's own start (`backup_gate.migrate`, called by `create_app` for every app a test builds) is `discover` + `migrate_fresh_aware`: the same chain
# copy as above, then `settle_seeded_account` (a scan of every table's foreign keys, ~1 ms) and a second listing of the migration folder, per app. For a FRESH in-memory (or empty) database
# on the repo's own folder the whole result is built ONCE per process, by the real `migrate_fresh_aware` running over the template, and every later app gets a copy of it; the
# listing of the repo's folder is kept for the run. Nothing else is touched: `runner.migrate_fresh_aware` itself (the direct tests of the settle step), any other folder and any
# database that is not empty still run the real code. A test never holds the template (only `backup` reads it), so no test can see what another one wrote.
import crewhub_loops.backup_gate as _backup_gate  # noqa: E402

_real_fresh_aware = runner.migrate_fresh_aware
_real_discover = runner.discover
_settled: list[sqlite3.Connection] = []
_listed: list[list[Any]] = []


def settled_template() -> sqlite3.Connection:
    if not _settled:
        conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        _real_fresh_aware(
            conn
        )  # the real thing, over the chain copy: the migrations, then the settle of a fresh database
        _settled.append(conn)
    return _settled[0]


def _fresh_aware(
    conn: sqlite3.Connection, directory: Path = runner.MIGRATIONS_DIR, before: Any = None
) -> int:
    if directory == runner.MIGRATIONS_DIR and _empty_memory_database(conn):
        settled_template().backup(conn)
        return runner.current_version(conn)
    return _real_fresh_aware(conn, directory, before)


def _discover(directory: Path = runner.MIGRATIONS_DIR) -> list[Any]:
    if directory != runner.MIGRATIONS_DIR:
        return _real_discover(directory)
    if not _listed:
        _listed.append(_real_discover(directory))
    return list(_listed[0])


_backup_gate.migrate_fresh_aware = _fresh_aware  # type: ignore[attr-defined]
_backup_gate.discover = _discover  # type: ignore[attr-defined]


# CL-288: no test starts a REAL herdr, launchctl, systemctl or docker (a lead start asks `herdr session list`, a launchd test asks launchctl...). A test that needs one puts a fake
# wrapper in a temp folder on PATH (as test_setup_space does) or stubs the function; a start of anything else resolves outside the temp folder and fails the test, loudly.
# CL-466: `argparse` asks gettext for a translation (a search of the locale folders) at every `add_parser` / help line: the client's parser has 100 subcommands and is built per
# test (0.1 s). The tests read the English words, so the lookup is the identity here.
import argparse  # noqa: E402
import os  # noqa: E402

argparse._ = lambda message: message  # type: ignore[attr-defined]
argparse.ngettext = lambda singular, plural, n: singular if n == 1 else plural  # type: ignore[attr-defined]

# CL-446: the home the agents' folders must lie in has no built-in value any more (`agent_validation.agent_home()` needs CHL_AGENT_HOME). Every test starts with this one;
# a test of the missing variable removes it itself (monkeypatch). Not a path of any real machine.
TEST_HOME = "/home/tester"
os.environ["CHL_AGENT_HOME"] = TEST_HOME
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402

REAL_TOOLS = frozenset({"herdr", "launchctl", "systemctl", "docker"})
_popen_init = subprocess.Popen.__init__

# CL-638 (the coordinator, 11/11): NO GENERAL "no process" rule, but a LIST PER MODULE: these test modules start a process today (a script of the repo run in a temp folder, a `bash -n`
# parse, a real `git` in a temporary checkout, a child Python). A module that starts one and is NOT on the list fails until it is added; adding one needs a line in the PR
# saying why (the lead's word is enough). Threat model: honest mistakes (a test written with a real `tailscale` or `ss` call in it), not hostile code. The one place every start passes is
# `subprocess.Popen` (`run`, `check_output`, `os.popen` and the asyncio subprocess calls all end in it); `os.system`, `os.posix_spawn(p)`, `os.fork`, `os.forkpty`, `os.spawn*` and `os.exec*` are held the same way.
PROCESS_MODULES = frozenset(
    {
        "test_app_keys_folder",  # the repo's own script run in a temp folder (`sh`)
        "test_build_env",  # the repo's own build script run in tmp (`bash`)
        "test_build_tmp",  # the same
        "test_client_intake_box",  # CL-857: one program in the closed box of crewhub intake advise
        "test_child_env",  # CL-639: ONE child Python reports the variables it inherits
        "test_doctor_no_agent_key",  # the repo's own script run in tmp (`bash`)
        "test_live_paths_guard",  # CL-637: the guard is proven against `true` and a child
        "test_merge_sh_whole_file_list",  # CL-784: a copy of merge.sh in a tmp checkout (`git init`), with a FAKE gh on PATH (no real gh, token or PR)
    }
)  # `tailscale` (test_folders_report) and `ss` (test_service_update) are fakes now: those two modules are NOT on the list
_process_module: list[str | None] = [
    None
]  # the module of the test that is set up or running now, or of the module being imported (collected); None: neither
_process_armed = [
    False
]  # set at the first collected module: before it (pytest's own set-up, xdist starting its workers) a start is nobody's; from it on a start outside any module is judged too
_process_starts: list[
    str
] = []  # starts by a module that is not on the list, kept until the next teardown reports them (an `except Exception` in the code under test cannot hide one); never cleared by a test's start
_abandoned_worlds: list[
    str
] = []  # CL-638: door worlds whose shutdown was given up (see `_DoorWorlds.close`); while there is one, no other module is started


def _process_rule_hit(what: object) -> None:
    module = _process_module[0]
    if module in PROCESS_MODULES or (module is None and not _process_armed[0]):
        return
    where = module or "a start outside any test module (a session fixture, a thread, a hook)"
    text = f"{where} started a process ({what}) and is not on PROCESS_MODULES in tests/conftest.py: fake it, or add the module with a line in the PR saying why"
    _process_starts.append(text)
    raise AssertionError(text)


def _take_process_starts() -> list[str]:
    taken = list(_process_starts)
    _process_starts.clear()
    return taken


def _no_real_tools(
    self: subprocess.Popen[object], args: object, *rest: object, **kw: object
) -> None:
    command = args if isinstance(args, (list, tuple)) else str(args).split()
    first = os.fspath(command[0]) if command else ""  # type: ignore[arg-type]
    _process_rule_hit(os.path.basename(first))
    if os.path.basename(first) in REAL_TOOLS:
        env = kw.get("env")
        path = env.get("PATH") if isinstance(env, dict) else os.environ.get("PATH")
        found = first if os.path.isabs(first) else shutil.which(first, path=path)
        temp = os.path.realpath(tempfile.gettempdir()) + os.sep
        if found is None or not os.path.realpath(found).startswith(temp):
            raise AssertionError(
                f"a test started the real {os.path.basename(first)} ({found}): stub it, or put a fake in a temp folder on PATH"
            )
    _popen_init(self, args, *rest, **kw)  # type: ignore[arg-type]


subprocess.Popen.__init__ = _no_real_tools  # type: ignore[method-assign,assignment]


def _guarded(name: str, real: Any) -> Any:
    """`real` (the `os.<name>` function) behind the process rule: a start by a module that is not on the list is refused BEFORE `real` runs."""

    def start(*args: Any, **kw: Any) -> Any:
        _process_rule_hit(f"os.{name}")
        return real(*args, **kw)

    start.__process_rule__ = True  # type: ignore[attr-defined]  (test_process_rule checks that every starter below is held)
    return start


# every other way a Python process starts another one or turns into one: `os.fork` (multiprocessing with the fork method goes through it), `os.forkpty`, `os.spawn*`, `os.exec*`
for _name in (
    "system",
    "posix_spawn",
    "posix_spawnp",
    "fork",
    "forkpty",
    *(f"spawn{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
    *(f"exec{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
):
    if hasattr(os, _name):
        setattr(os, _name, _guarded(_name, getattr(os, _name)))

# CL-463: no test waits on a disk flush. 550 real fsyncs (key files, atomic writes, ledgers) were 4.5 s of the run; what a test checks is the ORDER of the calls (the tests that do
# patch os.fsync themselves, after this), never that the bytes reached the platter.
os.fsync = lambda fd: None  # type: ignore[assignment]
os.sync = lambda: None  # type: ignore[assignment]

# CL-463: the same for SQLite's own flushes: every commit on a FILE database waited ~20 ms for the disk (test_mac_restore: 115 commits, 2.3 s). A connection a test opens on a file
# starts with synchronous OFF; the code under test still sets its own PRAGMAs after that, and no test can observe a power cut.
_real_connect = sqlite3.connect


def _connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
    conn = _real_connect(database, *args, **kwargs)
    if str(database) not in (":memory:", ""):
        conn.execute("PRAGMA synchronous = OFF")
    return conn


sqlite3.connect = _connect  # type: ignore[assignment]


# `Database` sets `synchronous = NORMAL` itself right after it connects, which undoes the line above for every database the app opens (a close of a WAL file then waits on the disk: 12 ms).
import crewhub_loops.db.connection as _connection  # noqa: E402

_real_database_init = _connection.Database.__init__


def _database_init(self: Any, path: Any, *args: Any, **kwargs: Any) -> None:
    _real_database_init(self, path, *args, **kwargs)
    if str(path) != ":memory:":
        with self.exclusive("a test world: a file database trades durability for speed") as conn:
            conn.execute("PRAGMA synchronous = OFF")


_connection.Database.__init__ = _database_init  # type: ignore[method-assign]


# CL-289: the password hasher of the TESTS costs almost nothing. `AuthService` builds `PasswordHasher()` with its defaults (time 3, 64 MiB, 4 lanes: 27 ms) and
# hashes once at EVERY app start (the dummy hash against a timing oracle): 84 hashes were 2 s of a 17 s run. Here the same class is built with the lowest cost
# (time 1, 8 KiB, 1 lane): the same algorithm (argon2id), the same hash format and the same verify code path; nothing else about hashing is replaced, no fake
# hash, no equality shortcut. A hash a test stores made with other parameters verifies as before (a hash carries its own parameters). One test,
# test_password_hasher_real.py, builds the hasher exactly as production does and pins the real parameters, so a weakening in src still fails the set.
RealPasswordHasher = argon2.PasswordHasher
TEST_COST = {"time_cost": 1, "memory_cost": 8, "parallelism": 1}


def _cheap_hasher(*args: Any, **kwargs: Any) -> argon2.PasswordHasher:
    return (
        RealPasswordHasher(*args, **kwargs) if args or kwargs else RealPasswordHasher(**TEST_COST)
    )


auth_service.PasswordHasher = _cheap_hasher  # type: ignore[misc,assignment]


# CL-289d: the 400 handler (api/errors.py `_validation`) asks `app.openapi()` which field names may leave, and FastAPI builds the whole 230-route schema on the
# first call of EACH app: 0.42 s (the build is cached per app, so in production it happens once per process and is fine). Five test apps paid it: 2.1 s. Here the
# schema is cached across apps, keyed by the app's set of (path, methods): the same routes give the same schema, an app with other plugin routes has its own key.
# The handler itself is untouched: it still filters on a real schema.
from fastapi import FastAPI  # noqa: E402

from crewhub_loops.api.security import iter_api_routes  # noqa: E402

_real_openapi = FastAPI.openapi
_schemas: dict[frozenset[tuple[str, tuple[str, ...]]], dict[str, Any]] = {}
# CL-875: the bitbucket-only route set is built by the session fixture `bitbucket_only_schema`, in the worker of a module that asks for it, not on every worker at
# the session start. ONE identity for the guard and the cache: the route set's key (below). It is the bitbucket-only set when it is the default core route set
# (`_core_key`, recorded at the session start from the no-plugin app) plus routes under `/api/plugins/bitbucket/` and nothing else, whatever other plugin is
# installed without routes. A test that reaches that schema must have the fixture's own value (`_bitbucket_only_token`: a parameter or a local fixture of the same
# name does not count), and the schema must be there. Otherwise the violation is RECORDED before the error is raised (cleared in `pytest_runtest_setup`), and
# the teardown wrapper fails the test AFTER every finalizer, module and session ones included, as for a live-path touch: a route handler that turns the error into
# a 500, in the test, a module fixture's setup or a finalizer, cannot hide it. Never a silent build in a test's own time (CL-425).
BITBUCKET_ONLY = "bitbucket_only_schema"
_BITBUCKET_ROUTES = "/api/plugins/bitbucket/"
_bitbucket_only_token = object()
_bitbucket_violations: list[str] = []
_building_bitbucket_only = [False]
_core_key: list[frozenset[tuple[str, tuple[str, ...]]]] = []
# the test being run (`pytest_runtest_protocol`), None outside one
_current_item: list[Any] = [None]


def _route_key(app: FastAPI) -> frozenset[tuple[str, tuple[str, ...]]]:
    return frozenset((r.path, tuple(sorted(r.methods or ()))) for r in iter_api_routes(app))


def _is_bitbucket_only(key: frozenset[tuple[str, tuple[str, ...]]]) -> bool:
    if not _core_key or not _core_key[0] <= key:
        return False
    extra = key - _core_key[0]
    return bool(extra) and all(path.startswith(_BITBUCKET_ROUTES) for path, _ in extra)


# CL-923: the schemas of the route sets built outside any test (`_warm_route_set`) are the same in every worker, so one worker builds each and the others read it from a file in
# the folder of the run. Every worker reads its OWN copy, so nothing a test can change is shared. A schema that a test makes an app build is never written: it stays in its worker.
_building_route_set = [False]
_run_folder: list[Path] = []  # empty in a run without workers: it builds what it needs


def _schema_file(key: frozenset[tuple[str, tuple[str, ...]]]) -> Path:
    import hashlib
    import json

    name = hashlib.sha256(json.dumps(sorted(key)).encode()).hexdigest()
    return _run_folder[0] / f"schema-{name}.json"


def _run_schema(
    app: FastAPI,
    key: frozenset[tuple[str, tuple[str, ...]]],
    build: Any = _real_openapi,
    *,
    held: Any = None,
    of_a_test: bool = False,
) -> dict[str, Any]:
    if not _run_folder:
        return build(app)
    import json

    file = _schema_file(key)
    with held or file.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # the second worker waits for the first, not builds too
        if file.exists():
            return json.loads(file.read_text())
        schema = build(app)
        if of_a_test:
            return schema
        text = json.dumps(schema)
        if json.loads(text) == schema:  # what a file cannot hold is not shared
            whole = file.with_suffix(".part")
            whole.write_text(text)
            whole.replace(file)
        return schema


# The schema of the core route set is needed in every worker, but not before its first test. xdist starts no test until every worker has collected, so a worker that builds it
# before that holds them all up (0.7 s of every run). The first worker takes the lock of it at the session start and builds it right after it told what it collected. The others
# read the file between two tests, as soon as it is there; a test that needs it before that waits for the lock.
_core_app: list[
    tuple[FastAPI, Any]
] = []  # in the first worker, until it is built: the app, the lock
_core_waits = [False]  # in the other workers, until it is read


def _leave_core_schema_for_later(app: FastAPI, worker: str) -> None:
    if worker == "gw0":
        lock = _schema_file(_core_key[0]).with_suffix(".lock").open("w")
        fcntl.flock(lock, fcntl.LOCK_EX)
        _core_app.append((app, lock))
    else:
        _core_waits[0] = True


@pytest.hookimpl(trylast=True)  # after xdist's own, which tells the controller what was collected
def pytest_collection_finish() -> None:
    while _core_app:
        app, lock = _core_app.pop()
        _schemas[_core_key[0]] = _run_schema(app, _core_key[0], held=lock)


def _read_core_schema() -> None:
    """Between two tests."""
    if _core_key[0] in _schemas:
        _core_waits[0] = False
    elif (file := _schema_file(_core_key[0])).exists():
        import json

        _schemas[_core_key[0]] = json.loads(file.read_text())
        _core_waits[0] = False


def _cached_openapi(self: FastAPI) -> dict[str, Any]:
    key = _route_key(self)
    if _is_bitbucket_only(key) and not _building_bitbucket_only[0]:
        item = _current_item[0]
        asked = (
            item is not None
            and getattr(item, "funcargs", {}).get(BITBUCKET_ONLY) is _bitbucket_only_token
        )
        if not asked or key not in _schemas:
            message = (
                f"CL-875: {getattr(item, 'nodeid', 'outside a test')} reaches the schema of the bitbucket-only route set without the `{BITBUCKET_ONLY}` fixture having run for it: "
                f'give its module `pytestmark = pytest.mark.usefixtures("{BITBUCKET_ONLY}")` (conftest builds it once per worker, in the setup)'
            )
            if item is not None:
                _bitbucket_violations.append(message)
            raise RuntimeError(message)
    if self.openapi_schema is not None:
        return self.openapi_schema
    if key not in _schemas:
        if _building_route_set[0]:
            _schemas[key] = _run_schema(self, key)
        elif _core_waits[0] and key == _core_key[0]:
            _schemas[key] = _run_schema(self, key, of_a_test=True)
        else:
            _schemas[key] = _real_openapi(self)
    self.openapi_schema = _schemas[key]
    return self.openapi_schema


FastAPI.openapi = _cached_openapi  # type: ignore[method-assign]


def _warm_route_set(
    state: Path,
    plugins_dir: Path | None,
    *,
    schema: bool = True,
    keep: list[FastAPI] | None = None,
) -> frozenset[tuple[str, tuple[str, ...]]]:
    """CL-425: build one route set's schema outside any test (`plugins_dir=None`: the repository's plugins); returns its key.
    `schema=False` (CL-923): start and stop the app only. `keep`: the app is put there."""
    from fastapi.testclient import TestClient

    from crewhub_loops.api.main import create_app
    from crewhub_loops.settings import Settings

    repo = Path(__file__).resolve().parents[3]
    settings = Settings(
        state_dir=state,
        db_path=Path(":memory:"),
        uploads_dir=state / "uploads",
        config_dir=repo / "config",
        watchdog_mode="off",
        owner_user_id=OWNER_ID,
        **({} if plugins_dir is None else {"plugins_dir": plugins_dir}),
    )
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        if schema:
            _building_route_set[0] = True
            try:
                client.app.openapi()  # type: ignore[attr-defined]
            finally:
                _building_route_set[0] = False
        if keep is not None:
            keep.append(client.app)  # type: ignore[arg-type]
        return _route_key(client.app)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def bitbucket_only_schema() -> object:
    """CL-875: the schema of an app whose only plugin is bitbucket, built once per worker in the setup of the first test that asks (by name or the module's `usefixtures`),
    so no test carries the build in its own time (CL-425). A test that reaches that schema without asking is an error (`_cached_openapi`)."""
    import tempfile

    repo = Path(__file__).resolve().parents[3]
    _building_bitbucket_only[0] = True
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(repo / "plugins" / "bitbucket", root / "plugins" / "bitbucket")
            key = _warm_route_set(root / "state", root / "plugins")
    finally:
        _building_bitbucket_only[0] = False
    assert _is_bitbucket_only(key) and key in _schemas, (
        "CL-875: the fixture's app is not the bitbucket-only route set the guard knows"
    )
    return _bitbucket_only_token


def _take_bitbucket_violations() -> list[str]:
    """CL-875: what `_cached_openapi` recorded since this test's setup, taken (the list is empty after)."""
    found = list(dict.fromkeys(_bitbucket_violations))
    _bitbucket_violations.clear()
    return found


# CL-328: FastAPI works out the dependency tree of a route (signature, parameters, sub-dependencies) at every app start: ~100 apps x ~700 routes, a third of the
# run. The same function with the same path and scopes gives the same tree, so it is worked out once per run. FastAPI MUTATES what it gets back (routing.py,
# `dependant.dependencies.insert(0, ...)` for every router- and route-level dependency, and the real get_dependant appends sub-dependants to its own result), so
# every caller gets a FRESH copy: every list is a new list, sub-dependants are copied the same way (read in fastapi 0.141.1: the only mutation after creation is
# that insert; copying the whole tree covers any other). The ModelFields and the callables are shared, they are not changed. A request still resolves its
# dependencies fresh and `dependency_overrides` is read at request time. test_dependant_cache.py proves a cached build equals an uncached one.
import dataclasses  # noqa: E402

import fastapi.dependencies.utils as _fastapi_utils  # noqa: E402
import fastapi.routing as _fastapi_routing  # noqa: E402

_real_get_dependant = _fastapi_utils.get_dependant
_dependants: dict[tuple[Any, ...], Any] = {}


def _fresh(dep: Any) -> Any:
    return dataclasses.replace(
        dep,
        path_params=list(dep.path_params),
        query_params=list(dep.query_params),
        header_params=list(dep.header_params),
        cookie_params=list(dep.cookie_params),
        body_params=list(dep.body_params),
        dependencies=[_fresh(d) for d in dep.dependencies],
        own_oauth_scopes=None if dep.own_oauth_scopes is None else list(dep.own_oauth_scopes),
        parent_oauth_scopes=None
        if dep.parent_oauth_scopes is None
        else list(dep.parent_oauth_scopes),
    )


def _cached_get_dependant(**kw: Any) -> Any:
    key = (
        kw["path"],
        kw["call"],
        kw.get("name"),
        tuple(kw.get("own_oauth_scopes") or ()),
        tuple(kw.get("parent_oauth_scopes") or ()),
        kw.get("use_cache", True),
        kw.get("scope"),
    )
    if key not in _dependants:
        _dependants[key] = _fresh(_real_get_dependant(**kw))  # the stored one is never handed out
    return _fresh(_dependants[key])


_fastapi_utils.get_dependant = _cached_get_dependant
_fastapi_routing.get_dependant = _cached_get_dependant


# CL-396: the first request of EACH app makes FastAPI build the state of all ~250 routes, and a third of that is the pydantic TypeAdapter of each route's
# RESPONSE field (`create_model_field(name="Response_<id>", type_=<model>, mode="serialization")`): ~35 ms per app, ~300 apps. The same name and type give the same
# field, and a ModelField is not changed after it is made (the dependant cache above shares them the same way), so it is made once per run. Only the plain form
# is cached (no `field_info`, which is built fresh per call); a field of another shape is made as ever.
import fastapi.utils as _fastapi_utils_mod  # noqa: E402

_real_create_model_field = _fastapi_utils_mod.create_model_field
_fields: dict[tuple[Any, ...], Any] = {}


def _cached_create_model_field(
    name: str,
    type_: Any,
    default: Any = None,
    field_info: Any = None,
    alias: Any = None,
    mode: str = "validation",
) -> Any:
    if field_info is not None:
        return _real_create_model_field(name, type_, default, field_info, alias, mode)  # type: ignore[arg-type]
    try:
        key = (name, type_, repr(default), alias, mode)
        hash(key)
    except TypeError:
        return _real_create_model_field(name, type_, default, field_info, alias, mode)  # type: ignore[arg-type]
    if key not in _fields:
        _fields[key] = _real_create_model_field(name, type_, default, field_info, alias, mode)  # type: ignore[arg-type]
    return _fields[key]


_fastapi_routing.create_model_field = _cached_create_model_field  # type: ignore[attr-defined]


# CL-396: every app start reads the same seed files (projects, agents, features, tutorial ...): ~7 `yaml.safe_load` of the same text, ~20 ms per app, ~300 apps.
# The same text gives the same data, so it is parsed once per run and every caller gets its OWN deep copy (a caller that edits what it loaded changes nothing for
# the next). A text that does not parse raises as ever (nothing is cached for it), and a stream that is not a string is read as ever.
import copy  # noqa: E402

import yaml  # noqa: E402

_real_safe_load = yaml.safe_load
_yaml_texts: dict[str, Any] = {}


def _cached_safe_load(stream: Any) -> Any:
    if not isinstance(stream, str):
        return _real_safe_load(stream)
    if stream not in _yaml_texts:
        _yaml_texts[stream] = _real_safe_load(stream)
    return copy.deepcopy(_yaml_texts[stream])


yaml.safe_load = _cached_safe_load  # type: ignore[assignment]


# CL-923: at every app start the server reads all imports of its two built-in plugins (`bundled.absolute_imports_known`: every file of the package parsed, 30 ms), after it has
# checked the hash of their whole content. The same content gives the same answer, so it is worked out once per content. A package that has no hash (a link in it, too large,
# not readable) is always read again, and a changed byte or a renamed file is another content. A test that changes which modules are allowed (`_allowed_top_level`) never gets a
# kept answer: that list is part of what an answer is kept under.
from crewhub_loops.plugins import bundled as _bundled  # noqa: E402

_real_imports_known = _bundled.absolute_imports_known
_imports_known: dict[tuple[str, frozenset[str]], bool] = {}


def _cached_imports_known(folder: Path) -> bool:
    content = _bundled.package_sha256(folder)
    if content is None:
        return _real_imports_known(folder)
    key = (content, frozenset(_bundled._allowed_top_level()))
    if key not in _imports_known:
        _imports_known[key] = _real_imports_known(folder)
    return _imports_known[key]


_bundled.absolute_imports_known = _cached_imports_known


# CL-425: the first 400 answer of a route set makes the handler ask `app.openapi()` (above: built once per route set, 0.4 s). A test that happened to be the first
# to answer a 400 on a route set paid it in its own time (the "slowest tests" list). The route sets the tests start (the default app; an app with no plugin; an app with the
# bitbucket plugin only: what test_host_tasks, test_bitbucket_plugin and the plugin tests make) are built HERE, before the first test, so no test carries the build.
# CL-923: the default app's schema is the exception: two test modules need it and ask for it (tests/full_schema.py).
def pytest_sessionstart(session: Any) -> None:
    import tempfile

    # CL-633: the names of `caller_env.CLEARED` (the owner's id) are gone for the whole run, module-scoped fixtures included (a module's `Settings(...)` is built before the
    # per-test clear of `_no_caller_pane_environment`, which still clears them for a test that was given one). Only this test process's environment; the caller's shell keeps its own.
    for name in (*caller_env.CLEARED, *child_env.UNSET, *child_env.UNSET_FOR_THE_RUN_ONLY):
        os.environ.pop(
            name, None
        )  # CL-727: the path settings that mean "off" when empty are unset too (tests/child_env.py `UNSET`)
    # CL-752: the built-in owner id names no one, so the tests name their own owner, for the whole run, right after the caller's value is gone
    # (every `Settings()`, also one a session or module fixture builds, and every child process a test starts); each test's autouse fixture sets it
    # again after its own clear.
    os.environ["CHL_OWNER_USER_ID"] = OWNER_ID

    # CL-756: under xdist the controller runs no test, and its workers start only after this hook (xdist's own `pytest_sessionstart` is trylast): the apps
    # below are built in each worker, never in the controller (they were 2.8 s of every `-n` run before any worker started).
    # xdist registers `dsession` only in a controller that distributes: one process (no `-n`, `-n 0`, `-p no:xdist`, --collect-only) still builds them once.
    if session.config.pluginmanager.has_plugin("dsession"):
        return

    # CL-836: the one folder every test's safe paths point under (tests/child_env.py `unwritable_root`), made here, before any test: it raises when the folder can be
    # written all the same (root), and the session stops before any test runs
    global _never_made
    _never_made = unwritable_root(session.config._tmp_path_factory.getbasetemp())
    if hasattr(session.config, "workerinput"):  # a worker's folder lies in the one of the run
        _run_folder[:] = [session.config._tmp_path_factory.getbasetemp().parent]

    # CL-923: the collector is off from here on, not only after the warm-up: nothing built below is garbage before the one collection at the end
    import gc

    gc.disable()

    # CL-875: the bitbucket-only route set is no longer built here, on every worker: only a worker that runs a module asking for `bitbucket_only_schema` builds it
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "no-plugins").mkdir()
        # CL-923: the default app is started, but its schema (0.5 s) is built only in a worker that runs a module asking for it: tests/full_schema.py.
        _warm_route_set(root / "default", None, schema=False)
        core: list[FastAPI] = []
        alone = not _run_folder  # one process builds the core schema here
        _core_key[:] = [
            _warm_route_set(root / "no-plugins-state", root / "no-plugins", schema=alone, keep=core)
        ]  # CL-875: the core route set the bitbucket-only identity is measured against
        if not alone:
            _leave_core_schema_for_later(core[0], session.config.workerinput["workerid"])

    # The objects every test shares (the modules, the route sets and schemas built above) are moved out of the collector's reach, and the collector does not run
    # INSIDE a test: a full collection walks the whole heap (160 ms here) and landed, by chance, in whichever test allocated at that moment: that was most of the
    # "slowest tests" list (re-measured with the collector off: no first request over 50 ms). The garbage of the tests is collected between tests, every
    # GC_EVERY tests, where no test's time is running.
    gc.collect()
    gc.freeze()


GC_EVERY = 60  # tests between two collections
GC_FULL_EVERY = 20  # every 20th collection is a FULL one (see `collect_between_tests`; CL-923: 10 before, the memory of a whole run stayed the same)
_finished = 0
_collections = 0


def collect_between_tests() -> None:
    """The collection that runs between tests (never inside one: CL-425), made cheap. What survives a collection is long-lived (the module apps, the route-set
    caches, the modules pytest holds): it is frozen, so the next collection does not walk it again (it was 0.3 s growing to 0.75 s each, 17 s of the run, for
    garbage that is a few hundred thousand objects). The price of a freeze: an object that was alive when it was frozen and later becomes CYCLIC garbage (a
    module's app, once its module is over) is no longer found by an ordinary collection. So every `GC_FULL_EVERY`th collection first unfreezes everything:
    that frozen garbage, and anything else, is collected at most `GC_EVERY * GC_FULL_EVERY` tests later, and what is alive is frozen again. Objects freed by
    reference counting are not affected by a freeze at all."""
    global _collections
    import gc

    _collections += 1
    if _collections % GC_FULL_EVERY == 0:
        gc.unfreeze()
    gc.collect()
    gc.freeze()


def pytest_runtest_logfinish(nodeid: str, location: Any) -> None:
    global _finished
    sys.dont_write_bytecode = _BYTECODE_OFF_AT_START  # CL-756: a test that loaded a launcher leaves no flag for the next one's imports
    _finished += 1
    if _core_waits[0]:
        _read_core_schema()
    if _finished % GC_EVERY == 0:
        collect_between_tests()


# CL-463: the write-boundary record opens a real WAL file at every app start and checkpoints it at every stop (211 starts: ~3 s of the run). Only the two modules that test the
# record need the file; for every other test the record keeps its worker, its schema and its state, on an in-memory connection.
import contextlib as _contextlib  # noqa: E402
from collections.abc import Iterator as _Iterator  # noqa: E402

import pytest  # noqa: E402

import crewhub_loops.auth.permission_observer as _observer  # noqa: E402
import crewhub_loops.auth.role_counts as _role_counts  # noqa: E402
import crewhub_loops.auth.write_boundary_record as _record  # noqa: E402
from agent_table_recorder import agents_keep_out_of_these_tables  # noqa: E402, F401  (CL-853)

_REAL_RECORD_MODULES = frozenset({"test_write_boundary", "test_cli_request_road"})


def _memory_record_open(self: Any) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    conn.executescript(_record._SCHEMA)
    return conn


# CL-923: the permission observer opens its own WAL file at every app start and checkpoints it at every stop, as the record above did. It keeps its worker, its schema and its
# state, on an in-memory connection (`GET /api/permissions/observed` finds no file then and answers with no counts: test_permission_observer.py reads a filled one). `_REAL_RECORD_MODULES` keep this file too:
# test_write_boundary.py counts the descriptors a whole app run leaves open, with both files in use.
def _memory_observer_open(self: Any) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    conn.executescript(_observer._SCHEMA)
    return conn


# CL-853: the same for the kept counts of the roles (`GET /api/permissions/role-counts` then finds no file).
def _memory_role_counts_open(self: Any) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    _role_counts._prepare(conn)
    return conn


@pytest.fixture(autouse=True)
def _record_in_memory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.module.__name__ not in _REAL_RECORD_MODULES:
        monkeypatch.setattr(_record.Recorder, "_open", _memory_record_open)
        monkeypatch.setattr(_observer.Observer, "_open", _memory_observer_open)
        monkeypatch.setattr(_role_counts.RoleCounts, "_open", _memory_role_counts_open)


@pytest.fixture(scope="session", autouse=True)
def intake_list() -> "_Iterator[Any]":
    """CL-856: the tests of Intake switch it on, so for them nothing is open. Gives the list as it stands in the code (test_intake_open.py judges that one)."""
    from crewhub_loops.domain import intake_open

    with pytest.MonkeyPatch.context() as mp:
        real = intake_open.OPEN
        mp.setattr(intake_open, "OPEN", ())
        yield real


@pytest.fixture(scope="session", autouse=True)
def filling_list() -> "_Iterator[Any]":
    """CL-853: the same for the first filling of the roles (`test_filling_open.py` judges the list in the code)."""
    from crewhub_loops.domain import filling_open

    with pytest.MonkeyPatch.context() as mp:
        real = filling_open.OPEN
        mp.setattr(filling_open, "OPEN", ())
        yield real


@_contextlib.contextmanager
def record_in_memory_for_module_app() -> "_Iterator[None]":
    """CL-683: the same in-memory write-boundary record and permission observer for an app a test MODULE builds once (a module-scoped fixture starts before the
    function-scoped `_record_in_memory` above): enter it before the app starts and keep it for the app's life. No database on disk."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(_record.Recorder, "_open", _memory_record_open)
        mp.setattr(_observer.Observer, "_open", _memory_observer_open)
        mp.setattr(_role_counts.RoleCounts, "_open", _memory_role_counts_open)
        yield


# CL-684: no test file leaves a write-boundary database on disk (test rule 2), nor (CL-923) a permission observer's. Judged by the RESULT, per test file. Excepted BY NAME:
# the two modules that test the recorder itself (`_REAL_RECORD_MODULES`: they need the real files). The scan looks only at the folders THIS worker made while the file ran (the new entries of `getbasetemp()`: under xdist that is the worker's own `popen-gwN` folder,
# so a file of another worker's module cannot be blamed on this one, and the cost stays in the file's own folders). Not seen: a state folder made outside the session's temporary folder
# (`tempfile.mkdtemp` and the like); the tests that do that build their app per test, where `_record_in_memory` above already applies.
_RECORD_FILE_ALLOWED = _REAL_RECORD_MODULES


@pytest.fixture(scope="module", autouse=True)
def _no_write_boundary_file_left(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> "_Iterator[None]":
    module = request.module.__name__
    base = tmp_path_factory.getbasetemp()
    before = set(os.listdir(base))
    yield
    if module in _RECORD_FILE_ALLOWED:
        return
    names = (_record.FILE_NAME, _observer.FILE_NAME, _role_counts.FILE_NAME)
    found = []
    for name in sorted(set(os.listdir(base)) - before):
        top = base / name
        if name.startswith(names):
            found.append(top)
        elif top.is_dir():
            for file in names:
                found.extend(top.rglob(f"{file}*"))
    if found:
        pytest.fail(
            f"{module}.py left a database of an app's own worker on disk ({found[0].relative_to(base)}"
            f"{' and more' if len(found) > 1 else ''}): start its module-scoped app inside "
            "`with conftest.record_in_memory_for_module_app():` (before the app starts, kept for its whole life)",
            pytrace=False,
        )


# CL-685: a temporary folder that is not a short plain path explains failures, it does not stop anything. Tests build a home, a runtime folder or a stub UNDER pytest's base temporary folder,
# and the product checks such a path on purpose: a path typed into a shell word or a launchd value is at most 200 plain characters (`clients/crewhub.py` SHELL_PLAIN,
# `domain/desktop_jobs.py` word), a stored path at most 255 (`domain/agent_validation.py` PATH_MAX), and a folder is plain names (`domain/folders.py` _COMPONENT_RE: no component that starts with
# `-`; `key_like`: no 32+ letters-and-digits run, e.g. a UUID). The first failure came at a 120-character base (measured, CL-685), so 110 is the margin. check.sh's folder is about 90 characters.
# A single test file is often run by hand with `--basetemp` under a scratch folder, so nothing is skipped or stopped: one sentence in the header, the same sentence in the report of a test that
# fails, and one line in the terminal summary when both are true. A clean session prints nothing.
TEMP_PATH_MAX = 110


def _temp_base(config: pytest.Config) -> str:
    """The base temporary folder of this session as pytest will make it (`--basetemp`, else `<temp>/pytest-of-<user>/pytest-NN`): worker folders (`popen-gwN`) come below it and are not counted."""
    import getpass
    import tempfile

    given = config.option.basetemp
    if given:
        base = Path(given).resolve()
        if hasattr(config, "workerinput") and base.name.startswith(
            "popen-gw"
        ):  # an xdist worker's option is its own folder below the base
            base = base.parent
        return str(base)
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001  (no passwd entry: the name only adds a few characters)
        user = "user"
    return str(Path(tempfile.gettempdir()).resolve() / f"pytest-of-{user}" / "pytest-99")


def temp_path_problem(base: str) -> str | None:
    """What is wrong with the base temporary folder for these tests, or None when it is short and plain."""
    from crewhub_loops.domain.agent_validation import key_like

    if len(base) > TEMP_PATH_MAX:
        return f"it is {len(base)} characters, over the {TEMP_PATH_MAX} these tests are measured to take"
    if any(part.startswith("-") for part in base.split("/")):
        return "a component of it starts with '-'"
    if key_like(base):
        return "a component of it is key-shaped (32 or more letters, digits and dashes, such as a UUID)"
    return None


def _temp_path_sentence(config: pytest.Config) -> str | None:
    base = _temp_base(config)
    problem = temp_path_problem(base)
    if problem is None:
        return None
    return (
        f"The temporary folder {base} is not a short plain path ({problem}): a test that builds a home, a runtime folder or a stub under it can fail on the product's 200-character plain-path rule, "
        "its 255-character stored-path limit or its folder rule, with an error that looks unrelated; run with a short plain --basetemp, as scripts/check.sh does (a folder under the checkout)."
    )


def pytest_report_header(config: pytest.Config) -> list[str]:
    sentence = _temp_path_sentence(config)
    # CL-491: the live-paths guard's one line (a COUNT of the host folders it protects, or that none are configured), read from the guard: nothing is written
    return [live_paths_guard.HEADER[0]] + ([] if sentence is None else [f"WARNING: {sentence}"])


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: Any, call: Any) -> Any:
    outcome = yield
    report = outcome.get_result()
    if report.failed:
        sentence = _temp_path_sentence(item.config)
        if sentence is not None:
            report.sections.append(("Temporary folder", sentence))


def pytest_terminal_summary(terminalreporter: Any, config: pytest.Config) -> None:
    stats = terminalreporter.stats
    if (stats.get("failed") or stats.get("error")) and _temp_path_sentence(config) is not None:
        terminalreporter.write_line(
            "A test failed while the temporary folder is not a short plain path (CL-685): the failure may be that, not the test; run with a short plain --basetemp, as scripts/check.sh does.",
            yellow=True,
        )


# CL-836: set by `pytest_sessionstart` in the process that runs the tests
_never_made: Path | None = None

# CL-836 (review): a write under the never-made folder fails (the folder is read-only), but code that swallows the `OSError` would hide it. So every ATTEMPT is recorded by
# an audit hook of this process, and the test that made one fails at its teardown, naming the operation. Only writes (an `open` for writing, a made, moved, removed or changed
# entry, a copy into it, a database file or a bound socket there). A child process is not watched: its write fails, and the test sees it only through
# the child's own answer.
_WRITE_EVENTS: dict[str, tuple[int, ...]] = {
    "os.mkdir": (0,),
    "os.remove": (0,),
    "os.rmdir": (0,),
    "os.rename": (0, 1),
    "os.symlink": (1,),
    "os.link": (1,),
    "os.truncate": (0,),
    "os.chmod": (0,),
    "os.chown": (0,),
    "os.utime": (0,),
    "shutil.copyfile": (1,),
    "shutil.copytree": (1,),
    "shutil.move": (0, 1),
    "shutil.rmtree": (0,),
    "sqlite3.connect": (0,),
    "socket.bind": (1,),
}
# The path argument and its directory descriptor in each CPython audit event.
# For rename the source and destination may have different parents. The open event has no dir_fd slot.
_WRITE_DIR_FDS = {
    ("os.mkdir", 0): 2,
    ("os.remove", 0): 1,
    ("os.rmdir", 0): 1,
    ("os.rename", 0): 2,
    ("os.rename", 1): 3,
    ("os.symlink", 1): 2,
    ("os.link", 1): 3,
    ("os.chmod", 0): 2,
    ("os.chown", 0): 3,
    ("os.utime", 0): 3,
    ("shutil.rmtree", 0): 1,
}
_OPEN_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_stray_writes: list[str] = []
# the never-made folder's parent (`no-home`) while a test runs, else empty: that folder ITSELF and everything under it
_watch_stray: list[str] = []


def _write_path(event: str, args: tuple[Any, ...], index: int, name: str) -> str:
    if event == "sqlite3.connect" and name.startswith("file:"):
        name = live_paths_guard._from_uri(name)
    if not name or name.startswith("\0"):  # unnamed database or abstract socket
        return ""
    try:
        if not os.path.isabs(name):
            slot = _WRITE_DIR_FDS.get((event, index))
            fd = args[slot] if slot is not None and slot < len(args) else None
            if isinstance(fd, int) and fd >= 0:
                # Tests can simulate another platform without changing the host's descriptors.
                getpath = getattr(fcntl, "F_GETPATH", None)
                if getpath is not None:
                    raw = fcntl.fcntl(fd, getpath, bytes(1024))
                    parent = os.fsdecode(raw.partition(b"\0")[0])
                else:
                    parent = os.readlink(f"/proc/self/fd/{fd}")
                name = os.path.join(parent, name)
            else:
                name = os.path.join(os.getcwd(), name)
        if name.startswith("//"):
            name = "/" + name.lstrip("/")
        return os.path.normpath(name)
    except OSError:
        # A closed descriptor or a removed cwd must not replace the operation's own error.
        return ""


def _record_stray_write(event: str, args: tuple[Any, ...]) -> None:
    if not _watch_stray:
        return
    root = _watch_stray[0]
    if event == "open":
        mode, flags = args[1], args[2]
        if not (
            (isinstance(mode, str) and any(c in mode for c in "wax+"))
            or (isinstance(flags, int) and flags & _OPEN_WRITE_FLAGS)
        ):
            return
        indexes: tuple[int, ...] = (0,)
    else:
        found = _WRITE_EVENTS.get(event)
        if found is None:
            return
        indexes = found
    for index in indexes:
        value = args[index] if index < len(args) else None
        if isinstance(value, (str, bytes, os.PathLike)):
            text = _write_path(event, args, index, os.fsdecode(value))
            # also no-home itself: a chmod, rmdir or rename of it would make the place writable for the next tests
            if text == root or text.startswith(root + os.sep):
                _stray_writes.append(f"{event} {text}")


sys.addaudithook(_record_stray_write)


@pytest.fixture(autouse=True)
def _no_caller_pane_environment(monkeypatch: pytest.MonkeyPatch) -> "Iterator[None]":
    """CL-632: every HERDR_* and CREWHUB_* variable of the caller is cleared for each test (tests/caller_env.py); a test that needs one sets it itself.
    CL-639: then every variable that picks a default live path (the socket, the state, uploads, secrets, cache and run folders: tests/child_env.py) and HOME are pointed at a
    safe path, so a CHILD process the test starts inherits safe defaults (the live-paths guard is an audit hook of this process only). CL-836: that path is under the worker's
    never-made folder (`child_env.unwritable_root`): no temp folder and no home is made per test, a read finds nothing, a write fails in the test that tried it. A test that
    needs a real, empty home asks for `private_home`."""
    clear_caller_environment(monkeypatch)
    monkeypatch.setenv(
        "CHL_OWNER_USER_ID", OWNER_ID
    )  # CL-752: the tests' owner (tests/owner_id.py)
    if _never_made is None:
        raise RuntimeError(
            "CL-836: pytest_sessionstart did not make the never-made folder of this process: the safe paths have nowhere to point"
        )
    set_safe_defaults(monkeypatch, _never_made, make_home=False)
    _stray_writes.clear()
    _watch_stray[:] = [str(_never_made.parent)]
    try:
        yield
    finally:
        _watch_stray.clear()
    _fail_stray_writes()


def _fail_stray_writes() -> None:
    if _stray_writes:
        tried = sorted({entry.split(" ", 1)[0] for entry in _stray_writes})
        _stray_writes.clear()
        pytest.fail(
            f"CL-836: this test tried to write under the never-made folder (HOME or a safe default path; it was refused): {'; '.join(tried[:5])}. "
            'Name its own folder (`tmp_path`), or ask for `@pytest.mark.usefixtures("private_home")` when the code must find a real, empty home.',
            pytrace=False,
        )


@pytest.fixture
def private_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> "Iterator[Path]":  # `Iterator` is imported further down this file
    """CL-836, opt-in (by name or `@pytest.mark.usefixtures("private_home")`): what every test had before CL-836. The safe paths are under the test's OWN temp folder and HOME
    is a private, EMPTY home that exists (`child_env.private_home`, a sibling of the temp folder). For a test whose code looks at its home (a lead's folder is the home, a
    listing of it) or that checks those paths themselves. Returns the home."""
    set_safe_defaults(monkeypatch, tmp_path)
    home = child_env.private_home(tmp_path)
    yield home
    try:
        home.rmdir()  # its own, EMPTY: a home a child wrote into is left for pytest's own temp rotation
    except OSError:
        pass


@pytest.fixture(autouse=True)
def _no_real_host_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """CL-530: the host watch reads THIS computer's `lane.toml` from the host config folder: a test that does not name its own folder must never see the real one (the deploy lead wrote
    the real `lane.toml` on the machine that runs this suite, and the old-road tests then answered `no_lane`). A folder that does not exist is the clean "not set up here"; a test that sets
    `CHL_HOST_CONFIG_DIR` itself overrides this. CL-836 (review): it is under the worker's read-only never-made folder, so it can never be made: before, it was one writable
    folder that every test of a worker shared."""
    assert _never_made is not None, "CL-836: pytest_sessionstart did not make the never-made folder"
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(_never_made.parent / "no-host-config"))


# -- CL-610.9: the real door ---------------------------------------------------------------------------------------------------------------
# 33 test files override `current_principal`, and then AuthGuard steps aside: those tests never pass the real door. `real_door` overrides
# NOTHING: the app is built as tests/test_viewer_key.py's World builds it, and every caller comes in through the real credential check.
# Not autouse: a test asks for it by name. Every secret (a password, a key) is made in the test and never printed.
import secrets  # noqa: E402
from collections.abc import Iterator  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402


def _register_plugin_timers_only(registry: Any) -> None:
    """The door world's `start_plugin_timers`: it schedules NOTHING. A plugin's `ctx.every(seconds, fn)` is still REGISTERED (the callbacks stay in each
    plugin context's `timers`, so a test can call one by hand: `RealDoor.plugin_timers()`), but no asyncio task is made for it and no executor thread runs
    it. The real one makes a task per timer on the world's event loop that later runs `fn` in an executor, which can outlive a test or fire after a test's
    patches are gone."""


class RealDoor:
    """Three ways in, none of them an override: `session` (a real login), `key` (a real agent key), `anonymous` (nothing)."""

    def __init__(self, app: FastAPI, origin: str, portal: Any = None, reset: Any = None) -> None:
        self.app, self.origin, self.portal, self.reset = (
            app,
            origin,
            portal,
            reset,
        )  # `reset`: what runs between two tests (a test of it calls it)
        self.state: Any = app.state.chl  # type: ignore[attr-defined]
        self.db = self.state.db
        self.services: dict[str, Any] = self.state.services

    def plugin_timers(self) -> list[tuple[str, int, Any]]:
        """The timers the loaded plugins REGISTERED with `ctx.every`, as (plugin id, seconds, callback). The world schedules none of them: a test that wants
        one to run calls the callback itself, on its own thread."""
        from functools import partial

        from crewhub_loops.plugins.click import run_timer  # as the loader runs one

        registry = self.services.get("plugins")
        if registry is None:
            return []
        return [
            (installed.manifest.id, seconds, partial(run_timer, installed.manifest.id, fn))
            for installed in registry.list()
            if installed.context is not None
            for seconds, fn in installed.context.timers
        ]

    def _client(self) -> TestClient:
        client = TestClient(self.app, base_url="http://localhost")
        if self.portal is not None:
            client.portal = self.portal  # the app's own running portal: one event loop for every request, not a thread and a loop started for each
        return client

    def session(self, user_id: str, role: str = "admin") -> TestClient:
        """A user made with `AuthService.create_user` + `set_password` (a password made here), logged in through the real
        `POST /api/auth/login` with an Origin header; the returned client carries the real session cookie."""
        from crewhub_loops.auth.service import HOST

        auth = self.services["auth"]
        if auth.store.get_user(user_id) is None:
            auth.create_user(user_id, user_id.title(), role, acting=HOST)
        password = secrets.token_urlsafe(18)  # made here: no real secret in a test
        auth.set_password(user_id, password)
        client = self._client()
        sent = client.post(
            "/api/auth/login",
            json={"id": user_id, "password": password},
            headers={"origin": self.origin},
        )
        assert sent.status_code == 200, sent.status_code
        client.password = password  # type: ignore[attr-defined]  # the one a test needs to change it
        return client

    def make_agent(self, agent: str, kind: str = "lead") -> None:
        """An agent WITHOUT a key (what the crewhub lead's first-key road needs as a target). `kind` as for `key`."""
        from crewhub_loops.auth.deps import Principal
        from crewhub_loops.domain import agent_admin

        owner = Principal(
            id=self.state.settings.owner_user_id,
            kind="user",
            display_name="Owner",
            via="session",
            role="admin",
        )
        agent_admin.create_agent(
            self.db, None, actor_id=owner.id, owner_user_id=owner.id, authorization=owner, name=agent, display_name=agent,
            herdr_session="" if kind in ("reader", "viewer") else "door", role="probe" if kind in ("builder", "probe") else "lead",
            external=kind in ("reader", "viewer"), reader=kind == "reader", viewer=kind == "viewer",
        )  # fmt: skip
        if kind == "builder":
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE agents SET is_builder_reader = 1 WHERE principal_id = ?", (agent,)
                )

    def key(self, agent: str, kind: str = "lead", scope: str = "agent") -> TestClient:
        """An agent made with `agent_admin.create_agent` and a key `chl_` + 32 random bytes registered by its digest. `kind`: lead,
        builder (the shared read-only builder key, a probe), probe (an ordinary probe: not the builder, not gate-sync), reader, viewer. The client sends the key as a Bearer header.
        `scope="admin"` (lead only): the ADMIN-scope key of the enabled crewhub lead (the install seeds that agent; `agent` is then ignored), registered
        the way the product registers it (`register_digest(..., scope="admin")`, service_provision.py): it needs the owner's account to exist."""
        from crewhub_loops.auth.agents import key_digest

        if kind not in ("lead", "builder", "probe", "reader", "viewer"):
            raise ValueError(f"unknown key kind {kind!r}")
        if scope not in ("agent", "admin") or (scope == "admin" and kind != "lead"):
            raise ValueError("an admin-scope key is the crewhub lead's: kind lead")
        if scope == "admin":
            # the full `config` seeds `loop-lead` without the flag (only a named lead of the generic config has it): flag it, as tests/test_every_get_route.py does
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'loop-lead'"
                )
            seeded = self.db.query_one(
                "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
            )
            agent = str(seeded["principal_id"])
        if kind == "builder":  # the install seeds the one shared read-only builder agent (CL-120)
            seeded = self.db.query_one(
                "SELECT principal_id FROM agents WHERE is_builder_reader = 1"
            )
            agent = str(seeded["principal_id"]) if seeded else agent
        if self.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (agent,)) is None:
            self.make_agent(agent, kind)
        raw = "chl_" + secrets.token_urlsafe(32)  # made here: never printed, never logged
        self.services["auth"].keys.register_digest(
            agent,
            key_digest(raw),
            scope=scope,
            human_session=True,
            made_by=self.state.settings.owner_user_id,
        )
        client = self._client()
        client.headers["authorization"] = f"Bearer {raw}"
        return client

    def gate_sync(self) -> TestClient:
        """The seeded gate-sync identity (CL-156: a probe pinned by name to the two gate-slot reads) with a key made here."""
        from crewhub_loops.auth.agents import key_digest
        from crewhub_loops.auth.gate_sync import GATE_SYNC_AGENT

        if (
            self.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (GATE_SYNC_AGENT,))
            is None
        ):
            self.make_agent(
                GATE_SYNC_AGENT, "probe"
            )  # a config without the seeded agent: the same shape
        raw = "chl_" + secrets.token_urlsafe(32)  # made here: never printed, never logged
        self.services["auth"].keys.register_digest(
            GATE_SYNC_AGENT,
            key_digest(raw),
            human_session=True,
            made_by=self.state.settings.owner_user_id,
        )
        client = self._client()
        client.headers["authorization"] = f"Bearer {raw}"
        return client

    def host_key(self, label: str = "host-key-door", local: bool | None = None) -> TestClient:
        """A HOST key (`chh_` + 32 random bytes), enrolled as the product does (`hosts.enroll` with the sha256 digest only).
        CL-768 (one device): the first host of a door is THE local host (the install's own computer) unless `local` says
        otherwise; a later one is another recorded host."""
        import hashlib

        from other_host import record_other_host

        raw = "chh_" + secrets.token_urlsafe(32)  # made here: never printed, never logged
        db = self.services["auth"].hosts.db
        if local is None:
            local = db.query_one("SELECT 1 FROM hosts WHERE is_local = 1") is None
        digest = hashlib.sha256(raw.encode()).hexdigest()
        if local:
            host_id, _, _ = self.services["auth"].hosts.enroll(label, digest, local=True)
        else:  # CL-768 3b: another computer is a host recorded before; enroll refuses a new one
            host_id, _ = record_other_host(db, label, digest)
        client = self._client()
        client.headers["authorization"] = f"Bearer {raw}"
        client.host_id = host_id  # type: ignore[attr-defined]  # the host this key signs for (a door test names it in a path)
        return client

    def anonymous(self) -> TestClient:
        return self._client()

    def login(self, owner: TestClient) -> TestClient:
        """A terminal login (`chp_`), made as the product makes one: the owner's signed-in session asks for a code with the owner's password
        (`POST /api/cli-logins/codes`), the terminal redeems it (`POST /api/cli-logins/redeem`). The client sends the token as a Bearer header."""
        headers = {"origin": self.origin}
        made = owner.post(
            "/api/cli-logins/codes", json={"password": owner.password}, headers=headers
        )  # type: ignore[attr-defined]
        assert made.status_code == 201, made.status_code
        redeemed = self._client().post(
            "/api/cli-logins/redeem", json={"code": made.json()["code"], "label": "a-terminal"}
        )
        assert redeemed.status_code == 201, redeemed.status_code
        client = self._client()
        client.headers["authorization"] = "Bearer " + redeemed.json()["token"]
        return client


def _end_read_log_timers() -> None:
    """A read-log flush timer is a `threading.Timer` whose function is `reader_log.flush`. `cancel` stops one that has not fired; one that HAS fired and is
    running (it waits for the database's write lock to take and write the pending counts) is not stopped by it. So every
    such thread is cancelled AND joined: a running flush finishes into the database that is about to be put back, and nothing is left to write into it
    afterwards. (Holding the write lock across the restore would not do it: a flush waiting for the lock would then run right after the restore.)"""
    import threading

    from crewhub_loops.domain import reader_log

    for thread in threading.enumerate():
        if isinstance(thread, threading.Timer) and thread.function is reader_log.flush:
            thread.cancel()
            thread.join()


# CL-610.9 (agent terminal, outside review r1 on #1326): the pane sweeper is a task of the world's loop that runs `pane_service.sweep` in a worker thread every 3 s. A sweep that holds the OLD
# channel could close old leases and write their audit rows into the NEXT test's database after `reset` restored the snapshot. `pane_service.sweep` therefore runs under a lock, and
# `reset` takes the same lock (bounded) before it drops the channel and restores the database, holding it to the end: an in-flight sweep finishes first, and one that starts during the
# reset waits and then finds no channel (`sweep` returns at once when there is none). The product code is not touched: only the name `pane_service.sweep`, which the sweeper looks up on
# every call, is replaced. CL-641: and only for as long as a door world exists (`_gate_sweeps` when the first world is built, `_ungate_sweeps` when the last one closes): every other test
# runs with the product's own `pane_service.sweep`.
SWEEP_QUIESCE_SECONDS = 10.0
import threading  # noqa: E402

from crewhub_loops.domain import pane_service  # noqa: E402

_sweep_gate = threading.Lock()
_sweep_blocked = threading.Event()  # set by a `reset` that found the gate HELD (its non-blocking try failed): proof that it had to wait for a sweep
_original_sweep = pane_service.sweep  # the product's own, before any world
_real_sweep = _original_sweep
_sweep_worlds = [0]  # door worlds alive now: the gate is installed while there is one


def _gated_sweep(state: Any) -> None:
    with _sweep_gate:
        _real_sweep(state)


def _gate_sweeps() -> None:
    if _sweep_worlds[0] == 0:
        pane_service.sweep = _gated_sweep  # type: ignore[assignment]
    _sweep_worlds[0] += 1


def _ungate_sweeps() -> None:
    _sweep_worlds[0] -= 1
    if _sweep_worlds[0] == 0:
        pane_service.sweep = _original_sweep  # type: ignore[assignment]


class _DoorWorld:
    """One app of one setting, built ONCE per test module and kept until the module ends. The app is the real one (nothing overridden); what is shared is
    its construction, which was the cost of every door test (the app, its migrations and its plugins: about 30 ms each, and the garbage of each app
    was paid for again by the collector between tests). Every test still starts from the database the app had when it was built: `reset` puts that
    snapshot back before the test, so no test can see what another one made. In-process state outside the database is not touched by a test."""

    def __init__(
        self,
        request: pytest.FixtureRequest,
        tmp_path_factory: pytest.TempPathFactory,
        param: dict[str, Any],
    ) -> None:
        _gate_sweeps()  # CL-641: the sweep gate lives as long as a world does (before the app's lifespan starts the sweeper)
        self._gated = True
        try:
            self._build(request, tmp_path_factory, param)
        except BaseException:
            self._gated = False
            _ungate_sweeps()
            raise

    def _build(
        self,
        request: pytest.FixtureRequest,
        tmp_path_factory: pytest.TempPathFactory,
        param: dict[str, Any],
    ) -> None:
        import sqlite3 as _sqlite3
        from contextlib import ExitStack

        from crewhub_loops import desktop_proof
        from crewhub_loops.api.main import create_app
        from crewhub_loops.settings import Settings

        param = dict(param)
        proof_router = bool(
            param.pop("_proof_router", False)
        )  # the proof route is mounted only when the shell's secret exists as the app is built
        config_name = param.pop(
            "_config", getattr(request.module, "DOOR_CONFIG", "")
        )  # a world may name its own config folder (the module's `DOOR_CONFIG` is the default)
        self.tmp = tmp_path_factory.mktemp("door")
        settings = Settings(
            state_dir=self.tmp,
            db_path=Path(":memory:"),
            uploads_dir=self.tmp / "uploads",
            config_dir=Path(__file__).resolve().parents[3] / "config" / config_name,
            watchdog_mode="off",
            **{
                "owner_user_id": OWNER_ID,
                **getattr(request.module, "door_settings", lambda _tmp: {})(self.tmp),
                **param,
            },
        )
        self.stack = ExitStack()
        with (
            pytest.MonkeyPatch.context() as mp
        ):  # what the autouse fixtures give every other test, for the building of this app
            mp.setenv("CHL_AGENT_HOME", str(self.tmp))
            assert _never_made is not None, (
                "CL-836: pytest_sessionstart did not make the never-made folder"
            )
            mp.setenv(
                "CHL_HOST_CONFIG_DIR", str(_never_made.parent / "no-host-config")
            )  # CL-836: the same never-made place as `_no_real_host_config`
            mp.setattr(_record.Recorder, "_open", _memory_record_open)
            mp.setattr(_observer.Observer, "_open", _memory_observer_open)
            mp.setattr(_role_counts.RoleCounts, "_open", _memory_role_counts_open)
            mp.setattr(
                "crewhub_loops.api.main.start_plugin_timers", _register_plugin_timers_only
            )  # no plugin timer is scheduled in a test world (see `RealDoor.plugin_timers`)
            mp.setattr(
                "crewhub_loops.api.main.PANE_SWEEP_S", 3600.0
            )  # CL-923: a world outlives the real 3 s, so the sweep could run in the middle of a test; the tests call it themselves (read at the lifespan's start)
            before = desktop_proof._material  # noqa: SLF001  (a test's own secret, if it set one first, is put back)
            if proof_router:
                desktop_proof.set_material(
                    os.urandom(desktop_proof.SECRET_LEN + desktop_proof.START_ID_LEN)
                )
            try:
                self.app = create_app(settings)
                assert (
                    not self.app.dependency_overrides
                )  # the whole point: nothing steps AuthGuard aside
                lifespan = self.stack.enter_context(
                    TestClient(self.app, base_url="http://localhost")
                )  # the lifespan: migrations, services
                self.portal = (
                    lifespan.portal
                )  # running while the app is: every client of a test sends its requests through it
            finally:
                desktop_proof._material = before  # noqa: SLF001
        self.origin = settings.allowed_origins[0]
        self.db = self.app.state.chl.db  # type: ignore[attr-defined]
        find_limiters(
            self.app
        )  # CL-638: a limiter-shaped type with no clearing fails the BUILD of the world (see `clear_limiters`)
        self.snapshot = _sqlite3.connect(":memory:")
        with self.db.exclusive("a test world: the snapshot copy") as conn:
            conn.backup(self.snapshot)

    def remember(self) -> None:
        """What the app holds in memory and in its folder as it was built, for `as_built`."""
        self.memory = _app_memory(self.app)
        self.files = set(self.tmp.rglob("*"))
        self.marks = self._marks()

    def _marks(self) -> tuple[Any, ...]:
        """What no reset can put back. Another app that starts or stops in this process changes the last two."""
        state = self.app.state.chl  # type: ignore[attr-defined]
        return (
            state.bus.closing,
            state.settings.model_dump(),
            len(self.app.router.routes),
            _plugin_answers._armed,  # noqa: SLF001
            _shadow_tap._armed,  # noqa: SLF001
        )

    def rest(self) -> None:
        """The module that used the shared world is over: nothing of it goes on, and the pane sweep is the product's own again."""
        self.reset()
        self.app.state.chl.services["write_boundary_recorder"].stop()  # type: ignore[attr-defined]
        self._gated = False
        _ungate_sweeps()

    def as_built(self) -> bool:
        """For the next module: all the app remembers is as when it was built. False: that cannot be promised, so the caller builds a new one."""
        if self._marks() != self.marks:
            return False
        _gate_sweeps()
        self._gated = True
        self.app.dependency_overrides.clear()
        _put_back(self.memory)
        for left in sorted(set(self.tmp.rglob("*")) - self.files, reverse=True):
            left.rmdir() if left.is_dir() and not left.is_symlink() else left.unlink()
        self.app.state.chl.watcher_asked_at = utcnow()  # type: ignore[attr-defined]  (as a server that just started)
        return True

    def reset(self) -> None:
        """Before each test: what lives OUTSIDE the database is put back too, then the database. (1) The viewer-key read log counts in process-wide pending
        counts with a flush timer (`domain/reader_log.py`): they are written into the database that is about to be thrown away (its own `flush`, forced),
        and the timer is cancelled, so nothing of an earlier test is written into a later one. (2) The write-boundary recorder has its own queue, counters
        and in-memory file that the snapshot does not reach: it is stopped and a fresh one is started, as the app's lifespan starts one. (3) CL-638: every limiter
        kept on `app.state` (the account, device, change and setup pacers, the reader and bearer limits, `import_pace`) is cleared. (4) The agent terminal's channel is dropped, with the
        pane sweep held off (see `_sweep_gate`)."""
        from crewhub_loops.domain import reader_log

        got = _sweep_gate.acquire(blocking=False)
        if not got:  # a sweep is in flight: say so (a test shows the reset waited), then wait for it, bounded
            _sweep_blocked.set()
            got = _sweep_gate.acquire(timeout=SWEEP_QUIESCE_SECONDS)
        assert got, (
            f"a pane sweep did not finish in {SWEEP_QUIESCE_SECONDS:g} s: the world cannot be reset under it"
        )
        try:
            self._reset_quiet(reader_log)
        finally:
            _sweep_gate.release()

    def _reset_quiet(self, reader_log: Any) -> None:
        _end_read_log_timers()
        reader_log.flush(self.db, force=True)
        with reader_log._lock:  # noqa: SLF001
            reader_log._timer = None  # noqa: SLF001
        self._fresh_recorder()
        self.app.state.chl.services.pop(  # type: ignore[attr-defined]
            "pane_channel", None
        )  # the agent terminal's views live in process memory (made on first use): a test must not see another's leases or read counts
        clear_limiters(
            self.app
        )  # CL-638: the pacing in process memory (found again now: one is made on first use), as the recorder and the read log above
        with self.db.exclusive("a test world: the restore of the snapshot") as conn:
            self.snapshot.backup(conn)

    def _fresh_recorder(self) -> None:
        services = self.app.state.chl.services  # type: ignore[attr-defined]
        old = services["write_boundary_recorder"]
        old.stop()
        fresh = type(old)(old.path)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                _record.Recorder, "_open", _memory_record_open
            )  # in memory, as for every other test
            fresh.start()
        services["write_boundary_recorder"] = fresh

    def close(self, seconds: float) -> bool:
        """False when the app's shutdown did not finish in `seconds` (CL-638; see `_DoorWorlds.close`). Only the shutdown runs in the bounding thread: the snapshot is a sqlite
        connection of THIS thread."""
        try:  # CL-641: the recorder's lookup and stop are inside the `try` too: a failure there still puts the sweep gate back
            self.app.state.chl.services["write_boundary_recorder"].stop()  # type: ignore[attr-defined]  (the one `reset` started, if any)
            finished = close_within(self.stack.close, seconds)
            self.snapshot.close()
        finally:
            if self._gated:
                self._gated = False
                _ungate_sweeps()
        return finished


# CL-638: PACING STATE. A limiter lives in process memory, so the database snapshot never puts it back: a test that paces a person (10 imports a minute, the failed-login
# pace, a reader key's window, the bearer failures, the open event streams) would leave the next test of the module paced too (the ids of the snapshot are the same in every
# test). `reset` clears every limiter it can reach, FOUND AGAIN AT EVERY RESET (one is made on first use: `StreamLimiter`, `import_pace`): the objects reachable from `app.state` and
# those held by a global of an `crewhub_loops.api` module. A limiter is judged by its TYPE: an instance of a class of the app that has a limiter's method (`acquire`, `charge`,
# `try_begin`, `record_failure`, `take`) or a limiter's name, and that is not in `_LIMITER_CLEARERS` (keyed by the class itself), fails the reset naming it. A limiter that is a
# module global of another package folder (the desktop proof's token bucket is a function over module state) is not reached and is not touched here.
_LIMITER_NAME = ("Pacer", "Limiter", "Bucket", "Throttl")
_LIMITER_METHODS = ("acquire", "charge", "try_begin", "record_failure", "take")


def _clear_account_pacer(pacer: Any) -> None:
    pacer._fresh.clear()
    pacer._paced.clear()
    pacer._inflight.clear()


def _clear_bearer_limiter(limiter: Any) -> None:
    limiter._failures.clear()
    limiter._locked_until = 0.0


def _clear_reader_pacer(pacer: Any) -> None:
    pacer._seen.clear()
    pacer._refused.clear()
    pacer._swept = 0.0


def _clear_upload_rate_limiter(limiter: Any) -> None:
    limiter._attempts.clear()


def _clear_stream_limiter(limiter: Any) -> None:
    limiter.by_principal.clear()
    limiter.total = 0
    limiter.generations.clear()


def _require_idle_database_lock(lock: Any) -> None:
    # The database mutex also has acquire(). A reset must never discard an open
    # write or silently flush another test's deferred diagnostics.
    assert not lock._is_owned(), "database lock still owned at reset"
    assert lock._block.active is None, "unfinished database write at reset"
    assert not lock._block.refusals, "unflushed database diagnostics at reset"


def _clear_report_input(waiting: Any) -> None:
    """Not a limiter (it has a `take`), but a queue in memory that the next test must not find."""
    while waiting._take() is not None:
        pass
    waiting._lost.clear()
    waiting._pending.clear()
    waiting._sampled = False


def _limiter_clearers() -> dict[type, Any]:
    from crewhub_loops.api.stream import StreamLimiter
    from crewhub_loops.auth.agents import BearerLimiter, ReaderPacer
    from crewhub_loops.auth.service import AccountPacer
    from crewhub_loops.db.connection import _DatabaseLock
    from crewhub_loops.domain.report_input import ReportInput
    from crewhub_loops.uploads.service import RateLimiter

    return {
        AccountPacer: _clear_account_pacer,
        BearerLimiter: _clear_bearer_limiter,
        ReaderPacer: _clear_reader_pacer,
        RateLimiter: _clear_upload_rate_limiter,
        StreamLimiter: _clear_stream_limiter,
        _DatabaseLock: _require_idle_database_lock,
        ReportInput: _clear_report_input,
    }


def _looks_like_a_limiter(kind: type) -> bool:
    return any(word in kind.__name__ for word in _LIMITER_NAME) or any(
        callable(getattr(kind, method, None)) for method in _LIMITER_METHODS
    )


# CL-923: what the scan does with an object depends on its class only, so that is worked out once per class (the scan runs before every door test). A plain value is a "leaf".
_SCAN_SORTS: dict[type, str] = {}


def _scan_sort(kind: type, known: tuple[type, ...]) -> str:
    in_app = kind.__module__.startswith("crewhub_loops")
    if issubclass(kind, known):
        sort = "limiter"
    elif in_app and _looks_like_a_limiter(kind):
        sort = "unknown"
    elif issubclass(kind, dict):
        sort = "dict"
    elif issubclass(kind, (list, tuple)):
        sort = "list"
    else:
        sort = "object" if in_app else "leaf"
    _SCAN_SORTS[kind] = sort
    return sort


# CL-923: most names of a module are its functions, classes and imported modules, and stay so: they are left out once per module. Every other name is looked at each time, also
# one that is None now (a limiter is made on first use). A module with more or fewer names than before is read again.
_SCAN_NAMES: dict[str, tuple[Any, int, tuple[str, ...]]] = {}


def _names_to_scan(module: Any) -> tuple[str, ...]:
    held = vars(module)
    kept = _SCAN_NAMES.get(module.__name__)
    if kept is None or kept[0] is not module or kept[1] != len(held):
        names = tuple(
            attr
            for attr, value in list(held.items())
            if not isinstance(value, (type, type(collections))) and not callable(value)
        )
        kept = _SCAN_NAMES[module.__name__] = (module, len(held), names)
    return kept[2]


def find_limiters(app: Any, depth: int = 7) -> list[tuple[str, Any]]:
    """Every limiter reachable from the app's state, and held by a global of a `crewhub_loops.api` module: (path, object). Fails, naming it, on a limiter-shaped type that has no clearing."""
    import sys

    known = tuple(_limiter_clearers())
    found: list[tuple[str, Any]] = []
    unknown: list[str] = []
    seen: set[int] = set()

    def walk(obj: Any, path: tuple[Any, ...], left: int) -> None:
        kind = type(obj)
        sort = _SCAN_SORTS.get(kind) or _scan_sort(kind, known)
        if sort == "leaf" or id(obj) in seen or left < 0:
            return
        seen.add(id(obj))
        if sort == "limiter":
            found.append((".".join(map(str, path)), obj))
            return
        if sort == "unknown":
            unknown.append(f"{'.'.join(map(str, path))}: {kind.__module__}.{kind.__name__}")
            return
        if sort == "dict":
            children = list(obj.items())
        elif sort == "list":
            children = list(enumerate(obj))
        else:
            children = list(getattr(obj, "__dict__", {}).items())
        for name, child in children:
            if _SCAN_SORTS.get(type(child)) != "leaf":
                walk(child, (*path, name), left - 1)

    walk(app.state._state, ("app.state",), depth)  # noqa: SLF001
    for name, module in list(sys.modules.items()):
        if name.startswith("crewhub_loops.api") and module is not None:
            held = vars(module)
            for attr in _names_to_scan(module):
                if attr in held and _SCAN_SORTS.get(type(held[attr])) != "leaf":
                    walk(held[attr], (name, attr), 3)
    assert not unknown, (
        f"a limiter-shaped type that tests/conftest.py (`_limiter_clearers`) does not clear between tests: {unknown}"
    )
    return found


def clear_limiters(app: Any) -> None:
    known = _limiter_clearers()
    for _path, limiter in find_limiters(app):
        next(clear for kind, clear in known.items() if isinstance(limiter, kind))(limiter)
    pace = app.state.__dict__.get("import_pace")
    if pace is not None:
        pace.clear()


WORLD_CLOSE_SECONDS = 20.0  # a world closes in about 50 ms; 20 s is "never"


def close_within(close: Any, seconds: float) -> bool:
    """Runs `close()` in a daemon thread and waits `seconds` for it. True: it finished (an exception it raised is raised here). False: it is still running (the thread is left)."""
    import threading

    errors: list[BaseException] = []

    def run() -> None:
        try:
            close()
        except BaseException as error:  # noqa: BLE001  (handed to the caller's thread)
            errors.append(error)

    thread = threading.Thread(target=run, name="door-world-close", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        return False
    if errors:
        raise errors[0]
    return True


# CL-923: the memory of an app, for a world that goes from one test module to the next. Not a list of known places: every object of crewhub's own classes that is reachable from
# `app.state`, and every dict, list, set and deque in one, with what it held. The database, the bus and the two recorders look after themselves (`reset`, `_marks`).
from crewhub_loops.api.bus import Bus as _Bus  # noqa: E402
from crewhub_loops.db.connection import Database as _Database  # noqa: E402
from crewhub_loops.domain import plugin_answers as _plugin_answers  # noqa: E402
from crewhub_loops.domain import shadow_tap as _shadow_tap  # noqa: E402
from crewhub_loops.timeutil import utcnow  # noqa: E402
from roles_stand import before_the_roles  # noqa: E402

_KEEP_THEIR_OWN = (
    _Database,
    _Bus,
    _record.Recorder,
    _observer.Observer,
    _role_counts.RoleCounts,
    threading.Thread,
)


def _app_memory(app: Any) -> list[tuple[Any, Any]]:
    """(the object or container, a shallow copy of what it holds), each once."""
    found: list[tuple[Any, Any]] = []
    seen: set[int] = set()
    todo: list[Any] = [app.state._state]  # noqa: SLF001
    while todo:
        item = todo.pop()
        if id(item) in seen or isinstance(item, (type, *_KEEP_THEIR_OWN)):
            continue
        seen.add(id(item))
        if isinstance(item, (dict, list, set, collections.deque)):
            found.append((item, item.copy()))
            todo.extend(item.values() if isinstance(item, dict) else item)
        elif isinstance(item, (tuple, frozenset)):
            todo.extend(item)
        elif type(item).__module__.startswith("crewhub_loops") and hasattr(item, "__dict__"):
            found.append((vars(item), dict(vars(item))))
            todo.extend(vars(item).values())
    return found


def _put_back(memory: list[tuple[Any, Any]]) -> None:
    for item, held in memory:
        if isinstance(item, dict):  # never empty in between: a thread of the app may read it
            item.update(held)
            for name in item.keys() - held.keys():
                del item[name]
        elif len(item) != len(held) or any(a is not b for a, b in zip(item, held, strict=True)):
            item.clear()
            item.update(held) if isinstance(item, set) else item.extend(held)


# CL-923: the standard world of the door tests is built once per worker and goes from module to module. Only a module that says nothing of its own about the app takes part.
_standard_world: list[_DoorWorld] = []


def _takes_the_standard_world(module: Any) -> bool:
    return module.__name__.startswith("test_real_door") and not (
        hasattr(module, "DOOR_CONFIG")
        or hasattr(module, "door_settings")
        or hasattr(module, "BEFORE_THE_ROLES")  # its worlds start as an older installation
    )


class _DoorWorlds:
    """The worlds of one test module, one per app setting (a parametrized `real_door` asks for another), closed when the module ends."""

    def __init__(
        self, request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        self.request, self.tmp_path_factory, self.worlds = request, tmp_path_factory, {}
        self.shared: _DoorWorld | None = None

    def share(self) -> None:
        """Take the standard world as it was built; when it cannot be trusted any more, close it and build a new one."""
        if _standard_world and not _standard_world[0].as_built():
            self.worlds["the standard world"] = _standard_world.pop()
            self.close()
            self.worlds.clear()
        if not _standard_world:
            world = _DoorWorld(self.request, self.tmp_path_factory, {})
            world.remember()
            _standard_world.append(world)
        self.shared = _standard_world[0]

    def get(self, param: dict[str, Any]) -> _DoorWorld:
        if self.shared is not None and not param:
            self.shared.reset()
            return self.shared
        key = repr(sorted(param.items(), key=lambda item: item[0]))
        world = self.worlds.get(key)
        if world is None:
            world = self.worlds[key] = _DoorWorld(self.request, self.tmp_path_factory, param)
        else:
            world.reset()
        return world

    def close(self, module: str = "") -> None:
        """CL-638: bounded. A world's shutdown (`TestClient.__exit__`: `portal.call(wait_shutdown)`, then the portal's own stop and thread join) waits without a limit,
        so a lifespan that never ends held the whole run until the CI's own kill. Each world now closes in `close_within`; one that does not finish in
        `WORLD_CLOSE_SECONDS` is left (its daemon thread cannot stop the run) and the module's teardown FAILS with a message naming the module; the run goes on."""
        stuck: list[str] = []
        errors: list[BaseException] = []
        module = module or self.request.module.__name__
        for (
            key,
            world,
        ) in self.worlds.items():  # a plain loop: a world given up is RECORDED at once, before the next one is closed (that one may raise)
            name = key if key != "[]" else "the default setting"
            try:
                if not world.close(WORLD_CLOSE_SECONDS):
                    stuck.append(name)
                    # The abandoned shutdown is still running and may touch PROCESS-GLOBAL state (reader_log's `_counts` and `_timer`, and any similar global): it cannot be made
                    # private to the abandoned world without product code, so NO further module is started (`pytest_runtest_setup` exits the run with this message).
                    _abandoned_worlds.append(f"{module} ({name})")
            except BaseException as error:  # noqa: BLE001  (the other worlds are still closed; raised below)
                errors.append(error)
        if stuck:
            names = ", ".join(stuck)
            pytest.fail(
                f"{module}: the shutdown of {len(stuck)} door world(s) did not finish in {WORLD_CLOSE_SECONDS:g} s (a lifespan or a portal call that never returns); left as it was, and NO further module is started: the shutdown could still touch process-global state. World(s): {names}",
                pytrace=False,
            )
        if errors:
            raise errors[0]


@pytest.fixture(scope="session")
def _standard_world_closes(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """The standard world's end, by the same bounded close as every other world's."""
    yield
    if _standard_world:
        last = _DoorWorlds(request, tmp_path_factory)
        last.worlds["the standard world"] = _standard_world.pop()
        last.close("the end of the run")


@pytest.fixture(scope="module", autouse=True)
def _an_older_installation_when_the_file_asks(request: pytest.FixtureRequest) -> Iterator[None]:
    """Only for a file that says `BEFORE_THE_ROLES = "why"` (`roles_stand`): every other file gets the roles on, as
    every new installation."""
    if not hasattr(request.module, "BEFORE_THE_ROLES"):
        yield
        return
    with before_the_roles(request.module):
        yield


@pytest.fixture(scope="module")
def _door_worlds(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[_DoorWorlds]:
    worlds = _DoorWorlds(request, tmp_path_factory)
    if _takes_the_standard_world(request.module):  # here, before any patch of a test is there
        request.getfixturevalue("_standard_world_closes")
        worlds.share()
    yield worlds
    try:
        if worlds.shared is not None:
            worlds.shared.rest()
    finally:
        worlds.close()


@pytest.fixture
def real_door(
    request: pytest.FixtureRequest, _door_worlds: _DoorWorlds, monkeypatch: pytest.MonkeyPatch
) -> RealDoor:
    """The real door of an app built once per module, or once per worker for the `test_real_door_*` modules that ask for nothing of their own (`_standard_world`). A test module may name another config folder with a module constant `DOOR_CONFIG` (e.g.
    "generic": a fresh install whose lead is not named yet), and extra Settings (a desktop sidecar, a service profile, plugins) with a function
    `door_settings(tmp_path) -> dict`; a test may also parametrize the fixture indirectly (`@pytest.mark.parametrize("real_door", [{"service_profile":
    True}], indirect=True)`) to build another app setting (one app per setting, per module); `_proof_router` in that dict mounts the desktop proof route and `_config` names the config folder of that world (the module's `DOOR_CONFIG` is the default).

    BACKGROUND WORK of the world (CL-610.9, the outside review on #1311). Started by the app's lifespan and still running in a test world, and why each is safe:
    - NO plugin timer: `crewhub_loops.api.main.start_plugin_timers` is replaced while the app is built, so a plugin's `ctx.every` is registered and never
      scheduled (`RealDoor.plugin_timers()` lists the callbacks); the git plugin's tick therefore never runs in a world.
    - the write-boundary recorder (`Recorder`): a worker thread over an IN-MEMORY file; `reset` stops it and starts a fresh one before every test, `close`
      stops the last.
    - the viewer keys' read-log flush: a `threading.Timer` that writes into the world's own in-memory database; `reset` cancels AND joins every one before
      the database is put back.
    - the uploads janitor: a daemon thread that sweeps once at the start and then every hour (`JANITOR_INTERVAL_SECONDS`), only in the world's own temp
      uploads folder and in-memory database; an hour is never reached by a module, and `close` joins it.
    - `_pane_sweeper`: an asyncio task on the world's own loop. The real one wakes every 3 s, which a world outlives, and a sweep in the middle of a test would
      end views that test still uses: a world is built with a sleep of an hour (CL-923), and it is cancelled when the lifespan ends.
    - the watchdog: `watchdog_mode="off"` starts no thread (a module that turns it on in `door_settings` owns the consequence); the service profile's
      provisioner and the sharing listener start only in a module whose settings ask for the service profile.
    - the TestClient's portal (an anyio event loop in a thread): the world's own infrastructure, closed with the world."""
    world = _door_worlds.get(getattr(request, "param", {}))
    monkeypatch.setenv("CHL_AGENT_HOME", str(world.tmp))
    return RealDoor(world.app, world.origin, world.portal, world.reset)


@pytest.fixture(autouse=True)
def _door_guard(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    """CL-634: the safety net of EVERY door test, one fixture for all of them (autouse for every `test_real_door_*` module; threat model:
    honest mistakes; tests/nothing_starts.py). The process, herdr and spawn fakes are installed. For a test that uses `real_door` the world is built FIRST so the world's loop can be
    read; every door test gets the snapshot of its threads and pool queues, and at the end fails on anything NEW that is still alive or queued, on a pool
    worker still BUSY, on any call a fake refused: all reported together. Hands the `Guard` to the test."""
    if not request.module.__name__.startswith("test_real_door"):
        yield None
        return
    import nothing_starts

    door = request.getfixturevalue("real_door") if "real_door" in request.fixturenames else None
    guard = nothing_starts.install(monkeypatch, None if door is None else door.portal)
    guard.snapshot()
    yield guard
    problems = [*guard.called, *guard.leftover()]
    assert problems == [], problems


@pytest.fixture
def project_db() -> Any:
    """An in-memory database with ONE admin person (`ada`), ONE lead agent (`leader`, session `s`) and ONE project (`alpha`, key `AL`, led by `leader`): the world of the
    settings tests that write a project's features (`test_settings_store.py`, `test_project_feature_audit.py`; CL-602: one place, no copy per file)."""
    from crewhub_loops.db.connection import Database
    from crewhub_loops.timeutil import now_iso

    database = Database(":memory:")
    migrated(database)  # the snapshot copy of this file's `migrate` (see the top)
    now = now_iso()
    with database.write() as conn:
        for who, kind in (("ada", "user"), ("leader", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (who, kind, who, now),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('leader', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_1', 'alpha', 'AL', 'Alpha', 'leader', ?, ?)",
            (now, now),
        )
    return database


_WJ_BASELINE = Path(__file__).resolve().parents[3] / "scripts" / "write-uncovered-baseline.txt"
_wj_seen: set[str] = set()  # the groups (`opener > issuer table op`) this process saw uncovered
_wj_seen_by_workers: set[str] = set()
_wj_raw: collections.Counter[str] = collections.Counter()  # test file -> rows with no product frame
_wj_raw_by_workers: collections.Counter[str] = collections.Counter()
_wj_late: list[str] = []  # judged at the end of the session (outside every test's own window)
_wj_late_by_workers: list[str] = []
_wj_workers = {"started": 0, "reported": 0}  # the controller: workers configured / that reported
_wj_worker_errors: list[str] = []
_wj_deselected = [0]
_wj_deselected_by_workers = [0]
_wj_issuers_by_workers: set[str] = set()  # CL-853 B2a: the write sites the workers reached
_wj_roads_by_workers: set[str] = set()  # CL-916: the covered write roads the workers reached
_wj_pending: dict[str, Any] = {}  # the controller's verdict, published after the session guards


def wj_baseline() -> dict[str, str]:
    """CL-853 B1: `scripts/write-uncovered-baseline.txt`: one line `opener > issuer table op | reason`
    per group that still writes a governed table outside an authorized scope. It can only shrink."""
    lines: dict[str, str] = {}
    for raw in _WJ_BASELINE.read_text(encoding="utf-8").splitlines():
        if raw.strip() and not raw.startswith("#"):
            key, _, reason = raw.partition(" | ")
            lines[key.strip()] = reason.strip()
    return lines


def _wj_mode(config: Any) -> str:
    """The strict mode of THIS session, from pytest's own configuration only: `-o
    write_journal_strict=full` (check.sh: judge per group, fail a stale line, a partial run, a
    missing worker report), `=1` (judge only: a targeted run), `=report` (a survey: rows go to the
    file named by CHL_WRITE_JOURNAL_STRICT_REPORT, nothing fails). No environment variable turns
    it on, and a child pytest a test starts inherits nothing."""
    getini = getattr(config, "getini", None)  # a test's stand-in config has none
    named = str(getini("write_journal_strict")) if getini else ""
    return named if named in ("1", "full", "report") else ""


def pytest_configure(config: Any) -> None:
    from crewhub_loops.domain import write_journal as _wj

    _wj.force_strict(_wj_mode(config) != "")
    if _wj_mode(config) == "full" and not hasattr(config, "workerinput"):
        # CL-853 B2a: a file an earlier run left must never be read as this run's
        _wj_forget_seen_file(config)
        # ... and the file is written by a wrapper of the session end that runs AFTER every other
        # hook and wrapper (pytest's own `--max-warnings` verdict included)
        config.pluginmanager.register(_WjPublisher(), "wj_publish")


def pytest_deselected(items: Any) -> None:
    _wj_deselected[0] += len(items)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    _wj_workers["started"] += 1


def wj_groups(rows: list[tuple[str, str, str | None, str]]) -> set[str]:
    """The groups (`opener > issuer table operation`) of the uncovered rows. A row whose key is
    empty is raw SQL a test ran itself (a statement through `Tx` with no product frame on its
    stack, in a transaction a test opened): it is no group and is only counted."""
    return {f"{site} {table} {op}" for table, op, _obj, site in rows if site}


def wj_unknown(rows: list[tuple[str, str, str | None, str]], baseline: dict[str, str]) -> list[str]:
    """The groups of these rows that the baseline does not list: what makes a strict test fail."""
    return sorted(wj_groups(rows) - baseline.keys())


_WJ_OFF_TESTS = Path(__file__).resolve().parents[3] / "scripts" / "write-journal-off-tests.txt"


def wj_off_tests() -> dict[str, str]:
    """`scripts/write-journal-off-tests.txt`: the tests that switch the journal off or fail it ON
    PURPOSE (the journal's own tests), one `test id | reason` per line. It can only shrink."""
    lines: dict[str, str] = {}
    for raw in _WJ_OFF_TESTS.read_text(encoding="utf-8").splitlines():
        if raw.strip() and not raw.startswith("#"):
            key, _, reason = raw.partition(" | ")
            lines[key.strip()] = reason.strip()
    return lines


def wj_problems(
    nodeid: str,
    rows: list[tuple[str, str, str | None, str]],
    off: list[str],
    baseline: dict[str, str],
) -> list[str]:
    """What fails the test whose window held these rows: a group the baseline does not list, and
    a write transaction that ran while the journal was off or failed (its writes were not
    watched). Counts the raw rows and the groups seen."""
    raw = sum(1 for _t, _o, _b, site in rows if not site)
    if raw:
        _wj_raw[nodeid.split("::")[0]] += raw
    _wj_seen.update(wj_groups(rows))
    problems = []
    unknown = wj_unknown(rows, baseline)
    if unknown:
        problems.append(
            "governed write(s) outside an authorized scope from a group the baseline does not "
            "list: " + "; ".join(unknown[:5]) + " (give it an authorize scope, or it is a new gap)"
        )
    if off and nodeid not in wj_off_tests():
        problems.append(
            f"a write transaction ran while the write journal was not watching ({off[0]}): its "
            "writes were not judged"
        )
        # the session keeps it too: an `xfail` swallows this test's own failure, not the run's
        _wj_late.append(f"{nodeid}: {problems[-1]}")
    return problems


@pytest.fixture
def strict_on() -> "_Iterator[None]":
    """Strict mode on for a test that looks at the journal's records (it is on already in a
    session that asked for it). The test's real writes still reach the session judge; a test that
    makes SYNTHETIC records on purpose gives its own database a sandbox (`wj.sandbox(db)`)."""
    from crewhub_loops.domain import write_journal as wj

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(wj, "_strict_forced", [True])
        yield


@pytest.fixture
def swapped_session_logs() -> "_Iterator[None]":
    """For a test that runs the REAL judge on records it injects itself: the session's logs and
    cursors are set aside for the duration of the test (restored before the session's own fixture
    judges), so what was pending for the session is still pending afterwards."""
    from crewhub_loops.domain import write_journal as wj

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(wj, "_strict_forced", [True])
        mp.setattr(wj, "_strict_log", [])
        mp.setattr(wj, "_strict_off", [])
        mp.setattr(wj, "_cursors", {"judge": 0, "off": 0, "inspect": 0})
        yield


@pytest.fixture(autouse=True)
def _strict_write_journal(request: pytest.FixtureRequest) -> "_Iterator[None]":
    """CL-853 B1 (strict test mode, see `_wj_mode`). An uncovered governed write fails the test
    whose window holds it unless its GROUP, `opener > issuer table operation`, is a line of the
    baseline. The issuer is the product function that ran the statement; the opener is the
    product function that opened the transaction, or `test-entry:` and the outermost product
    function a test called when the test opened it (a transaction a test opens is NOT exempt:
    the product writes made inside it are judged). A row with no product frame on its stack is a
    test's own raw SQL: counted in the run's summary, no group. No setup drain: rows made outside
    a test's window (a module or session fixture, the app's start and stop, a thread between
    tests) are judged with the next test, or at the end of the session. A write transaction run
    while the journal was off or failed fails the test unless it is on the pinned off-tests
    list. Off (no option): nothing is recorded, but every test still starts with a live journal."""
    from crewhub_loops.domain import write_journal as _wj

    _wj.revive()  # a test that switched the journal off must not hide the next test's writes
    mode = _wj_mode(request.config)
    unknown, counts = dict(_wj._unknown), _wj._counts.copy()
    yield
    _wj.sandbox_clear()  # after EVERY test: its planted rows and its database are nobody else's
    # Nor is what it counted, or an action it made up: one that is left holds the roles back in a
    # test of another file. What the judge still has to read stands apart (`_strict_*`).
    for held, before in ((_wj._unknown, unknown), (_wj._counts, counts)):
        held.clear()
        held.update(before)
    if not mode:
        _wj.revive()  # the same without the strict mode, for a file that runs by itself
        return
    rows = _wj.strict_judge_take()
    off = _wj.strict_off_take()
    # On again here too: what this module closes, and what a fixture of the next module or of the
    # session opens, runs before the next test's own `revive` and must be watched as well.
    _wj.revive()
    if mode == "report":
        report = os.environ.get("CHL_WRITE_JOURNAL_STRICT_REPORT")
        if rows and report:
            import json as _json

            with open(report, "a", encoding="utf-8") as out:
                for table, op, obj, site in rows:
                    row = {"table": table, "op": op, "object": obj, "site": site}
                    out.write(_json.dumps({"test": request.node.nodeid, **row}) + "\n")
        return
    problems = wj_problems(request.node.nodeid, rows, off, wj_baseline())
    if problems:
        pytest.fail("; ".join(problems))


def _wj_finish(session: Any) -> None:
    """CL-853 B1, the end of the session. What no test's window held is judged here (a worker
    hands its findings to the controller through `workeroutput`, no file). The controller owns
    the exit status: a group seen and not in the baseline fails the run whatever a test's own
    report said (an `xfail` swallows a teardown failure); in `full` it also fails for a stale
    line (the group was scoped), a worker that errored or sent no report, and a narrowed
    collection (`-k`, `-m`, a deselected test): a partial run proves nothing."""
    config = session.config
    from crewhub_loops.domain import write_journal as _wj

    mode = _wj_mode(config)
    if not mode or mode == "report":
        return
    leftover = _wj.strict_judge_take()
    off = _wj.strict_off_take()
    if leftover or off:
        _wj_late.extend(wj_problems("(outside any test)", leftover, off, wj_baseline()))
    if hasattr(config, "workeroutput"):
        config.workeroutput["wj_seen"] = sorted(_wj_seen)
        config.workeroutput["wj_raw"] = dict(_wj_raw)
        config.workeroutput["wj_late"] = list(_wj_late)
        config.workeroutput["wj_deselected"] = _wj_deselected[0]
        config.workeroutput["wj_issuers"] = _wj.seen_issuers()
        config.workeroutput["wj_roads"] = _wj.seen_roads()
        return
    out = sys.stderr
    failures: list[str] = []
    if _wj_raw or _wj_raw_by_workers:
        total = collections.Counter(_wj_raw) + collections.Counter(_wj_raw_by_workers)
        out.write(
            f"\nwrite journal strict: {sum(total.values())} uncovered row(s) with no product frame "
            f"(a test's own raw SQL, not judged) in {len(total)} test file(s): "
            + ", ".join(f"{name} ({n})" for name, n in total.most_common())
            + "\n"
        )
    seen = _wj_seen | _wj_seen_by_workers
    baseline = wj_baseline()
    failures += [f"group not in the baseline: {g}" for g in sorted(seen - baseline.keys())]
    failures += list(_wj_late) + list(_wj_late_by_workers)
    if mode == "full":
        failures += [
            f"line no test reached (remove it, the group is scoped now): {g}"
            for g in sorted(baseline.keys() - seen)
        ]
        failures += list(_wj_worker_errors)
        if _wj_workers["reported"] != _wj_workers["started"]:
            failures.append(
                f"{_wj_workers['started']} worker(s) started, {_wj_workers['reported']} handed "
                "the journal report: a partial run"
            )
        option = config.option
        narrowed = [
            name
            for name in ("keyword", "markexpr", "deselect", "ignore", "ignore_glob")
            if getattr(option, name, None)
        ]
        if not _wj_whole_suite(config):
            narrowed.append("args")
        if narrowed or _wj_deselected[0] or _wj_deselected_by_workers[0]:
            failures.append(
                "the collection was narrowed (-k, -m, --deselect, --ignore, --ignore-glob, a file or "
                "node selection, a deselected test on a worker): a partial run"
            )
    if failures:
        out.write("\nwrite-uncovered baseline: " + "\n  ".join(["", *failures]) + "\n")
        session.exitstatus = 1
    _wj_pending.clear()
    if mode == "full":  # published by `_wj_publish`, after the session's other guards have spoken
        _wj_pending.update(failures=list(failures), own=_wj.seen_issuers(), roads=_wj.seen_roads())


def _wj_whole_suite(config: Any) -> bool:
    """Full mode judges the WHOLE test root: the arguments must be the tests folder (or the api
    folder above it), never a file or a node: a subset proves nothing about the sites."""
    tests = Path(__file__).resolve().parent
    args = getattr(config, "args", None)
    if not args:
        return False
    for arg in args:
        if "::" in str(arg) or Path(str(arg)).resolve() not in (tests, tests.parent):
            return False
    return True


def _wj_forget_seen_file(config: Any) -> None:
    path = str(config.getini("write_sites_seen") or "")
    if path:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as error:  # never a traceback that carries the path of this host
            name = os.path.basename(path)
            raise pytest.UsageError(
                f"the write-sites file {name} cannot be removed: {error.strerror or 'error'}"
            ) from None


class _WjPublisher:
    """The outermost wrapper of the session end: the seen file is written after everything else
    has had its say on the exit status."""

    def __init__(self) -> None:
        self.test_functions: set[str] = set()

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        # Both serial pytest and xdist report starts to the controller, including skipped
        # tests. A function counts once, and no parameter values belong in the inventory.
        self.test_functions.add(nodeid.partition("[")[0])

    def discovery(self, config: Any) -> dict[str, list[str]]:
        # A collection override can leave the total high even though tests disappeared.
        return {
            "test_functions": sorted(self.test_functions),
            "python_files": list(config.getini("python_files")),
            "python_functions": list(config.getini("python_functions")),
            "python_classes": list(config.getini("python_classes")),
        }

    @pytest.hookimpl(tryfirst=True, wrapper=True)
    def pytest_sessionfinish(self, session: Any, exitstatus: Any) -> "_Iterator[None]":
        yield
        _wj_publish(session, self.discovery(session.config))


def _wj_publish(session: Any, discovery: dict[str, list[str]]) -> None:
    """CL-853 B2a: write the seen file as the very last step of the controller's session end:
    `complete` only when the run's own exit status is still 0 AND the journal checks found
    nothing. A path that cannot be written fails the run."""
    if not _wj_pending:
        return
    failures = list(_wj_pending["failures"])
    own = list(_wj_pending["own"])
    roads = list(_wj_pending["roads"])
    _wj_pending.clear()
    complete = int(session.exitstatus) == 0 and not failures
    problems = _wj_write_seen_file(
        session.config,
        own,
        roads,
        complete=complete,
        collected=int(getattr(session, "testscollected", 0)),
        discovery=discovery,
    )
    if problems:
        sys.stderr.write("\nwrite-uncovered baseline: " + "\n  ".join(["", *problems]) + "\n")
        session.exitstatus = 1


def _wj_write_seen_file(
    config: Any,
    own: list[str],
    roads: list[str],
    *,
    complete: bool,
    collected: int,
    discovery: dict[str, list[str]],
) -> list[str]:
    """CL-853 B2a (no gate yet): in `full` mode the controller writes ONE file with the product
    functions the run saw issue a journalled write to a governed table (covered by a scope or
    not), and prints how many. The path comes from pytest's configuration
    (`-o write_sites_seen=<file>`, check.sh), never from the environment; unset: nothing is written.
    `complete` is true only when the exit status is 0 after every session guard AND the journal
    checks found nothing; the journal checks cover the narrowings they know (-k, -m, --deselect,
    --ignore, --ignore-glob, a file or node selection, a worker that sent no report), so a reader
    that needs more (a skipped test, `--collect-only`) judges `collected` and `args` itself.
    Returns the failures (a path that cannot be written)."""
    path = str(config.getini("write_sites_seen") or "")
    issuers = sorted(set(own) | _wj_issuers_by_workers)
    modules = {site.partition("::")[0] for site in issuers}
    sys.stderr.write(
        f"\nwrite sites seen: {len(issuers)} product function(s) in {len(modules)} module(s) issued"
        " a journalled governed write\n"
    )
    if not path:
        return []
    document = {
        "version": 1,
        "complete": complete,
        "workers_started": _wj_workers["started"],
        "workers_reported": _wj_workers["reported"],
        "collected": collected,
        "args": [os.path.basename(str(a)) for a in getattr(config, "args", [])],
        **discovery,
        "issuers": issuers,
        "roads": sorted(set(roads) | _wj_roads_by_workers),
    }
    try:
        import json as _json
        import tempfile

        fd, tmp = tempfile.mkstemp(
            dir=os.path.dirname(os.path.abspath(path)), prefix=os.path.basename(path) + "."
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                _json.dump(document, handle, indent=1)
                handle.write("\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as error:
        name = os.path.basename(path)  # the check's output never carries a path of this host
        return [f"the write-sites file {name} cannot be written: {error.strerror or error}"]
    return []


def _wj_nodedown(node: Any, error: Any = None) -> None:
    out = getattr(node, "workeroutput", {})
    if error:
        _wj_worker_errors.append(f"a worker went down with an error: {str(error)[:120]}")
    if out.keys() >= {"wj_seen", "wj_issuers", "wj_roads"}:  # a missing key is not an empty list
        _wj_workers["reported"] += 1
    _wj_seen_by_workers.update(out.get("wj_seen", []))
    _wj_raw_by_workers.update(out.get("wj_raw", {}))
    _wj_late_by_workers.extend(out.get("wj_late", []))
    _wj_deselected_by_workers[0] += int(out.get("wj_deselected", 0))
    _wj_issuers_by_workers.update(out.get("wj_issuers", []))
    _wj_roads_by_workers.update(out.get("wj_roads", []))
