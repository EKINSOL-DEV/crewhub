"""Tests never touch live host state (DEV-RULES): the shared support of both conftests (services/api/tests and clients).

`private_host(test_id)` gives ONE test a SHORT private root (`/tmp/xr...`, 0700; short because systemd and any AF_UNIX socket derive paths
from it, 108 bytes at most) holding its own `XDG_RUNTIME_DIR`, `HOME`, XDG state/config/cache/data and every `CHL_*` path setting, and arms a
guard for the test's duration: opening, listing, making or connecting to a path under the user's REAL runtime dir (`/run/user/<uid>`), state
dir (`~/.local/state/ekinsol`, the gate slots and the postman's locks) or data dir (`~/Work/crewhub-loops-data`) fails the test with an
error that names the test and the path. The real paths are captured when this module is imported, before any fixture changes `HOME`.

The hook is a `sys.addaudithook` (it cannot be removed, so it only acts while a test is armed): it sees `open`, `os.mkdir`, `os.listdir`,
`os.scandir` and `socket.connect` of THIS process. A subprocess a test starts is not hooked: it must be given the private environment (it
inherits `os.environ`; a rig that builds its own env passes `XDG_RUNTIME_DIR` and `HOME` itself). A violation is also recorded and re-raised at
the end of the test, in case the code under test swallowed the first error."""

import itertools
import os
import pwd
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

_HOME = pwd.getpwuid(os.getuid()).pw_dir
REAL_PATHS = tuple(
    dict.fromkeys(
        variant
        for base in (
            f"/run/user/{os.getuid()}",
            f"{_HOME}/.local/state/ekinsol",
            f"{_HOME}/Work/crewhub-loops-data",
        )
        for variant in (base, os.path.realpath(base))
    )
)
SHORT_ROOT_LIMIT = 60
TMP = Path(os.path.realpath("/tmp"))  # CL-208: on macOS `/tmp` is a link (to `/private/tmp`); the programs under test say the resolved path, so the tests use it too. Linux: `/tmp`
_counter = itertools.count(1)

# -- one directory per RUN, removed by the process that started the run (CL-215) ---------------------------------------------------------------------
# Every short directory a test needs (the private roots below, the socket directories of the live-API fixtures) lives under ONE parent,
# `/tmp/xr<pid of the process that started the run>`; the private roots (`/tmp/xr<pid>-<n>`, which must stay directly under `/tmp`) are recorded in it
# by name. A worker that is killed or crashes cannot clean up after itself, and 138 `/tmp/xr*` and 28 `/tmp/chl*` directories had piled up that
# way; the run's own process (the controller under xdist) removes the recorded roots and the parent, by their exact names, when the run ends,
# whatever happened to the workers. A run that is itself killed with SIGKILL still leaves its one parent: nothing else can.
RUN_DIR_ENV = "CHL_TEST_RUN_DIR"
_run_dir_owned: list[Path] = []


def _procreg() -> Any:
    """`clients/procreg.py` (the processes a run's rigs start, CL-215): by name from the clients' directory, by path from the API tests' conftest."""
    if "procreg" in sys.modules:
        return sys.modules["procreg"]
    try:
        import procreg  # type: ignore[import-not-found]

        return procreg
    except ImportError:
        import importlib.util

        spec = importlib.util.spec_from_file_location("procreg", Path(__file__).with_name("procreg.py"))
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["procreg"] = module
        spec.loader.exec_module(module)
        return module


def run_dir() -> Path | None:
    """The run's parent directory, or None when no run directory was started (hostguard used outside the conftests)."""
    given = os.environ.get(RUN_DIR_ENV)
    return Path(given) if given else None


def start_run_dir(config: pytest.Config) -> None:
    """In `pytest_configure`: the process that starts the run makes the parent and publishes it in the environment (xdist workers, started later,
    inherit it and only use it). A worker, or a run started inside another run, finds the variable already set and makes nothing."""
    if hasattr(config, "workerinput") or os.environ.get(RUN_DIR_ENV):
        return
    path = TMP / f"xr{os.getpid()}"
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        return  # a stale directory of an earlier process with this pid: never reused, never removed by us; the old per-test names are used instead
    _run_dir_owned.append(path)
    os.environ[RUN_DIR_ENV] = str(path)
    (path / "procs").mkdir(mode=0o700)
    _procreg().join_run(path)  # the rigs' servers find this run by their ancestry and record themselves in procs/


def _fix_and_retry(function: object, name: str, error: BaseException) -> None:
    """`shutil.rmtree(onexc=...)`: a test that made a directory unreadable (`chmod 0`) must not keep the run's parent alive."""
    parent = os.path.dirname(name)
    try:
        os.chmod(parent, stat.S_IRWXU)
        os.chmod(name, stat.S_IRWXU)
        function(name)  # type: ignore[operator]
    except OSError:
        pass


def finish_run_dir(session: pytest.Session) -> None:
    """In `pytest_sessionfinish`: remove the parent this process made, by its exact name. If it is still there afterwards the run FAILS (a directory
    nobody can remove is the leak this guards against)."""
    for path in _run_dir_owned:
        alive = reap_processes(path / "procs")
        if alive:
            print("\nhostguard: this run left processes running, now ended: " + ", ".join(alive), file=sys.stderr)
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        _procreg().leave_run()
        for entry in sorted(os.listdir(path)):  # the roots a killed worker never removed, by the exact names they were made with
            if ROOT_NAME.fullmatch(entry) and (path / entry).is_file():
                shutil.rmtree(TMP / entry, onexc=_fix_and_retry)
        shutil.rmtree(path, onexc=_fix_and_retry)
        if path.exists():
            print(f"\nhostguard: {path} could not be removed", file=sys.stderr)
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if _run_dir_owned:
        os.environ.pop(RUN_DIR_ENV, None)
    _run_dir_owned.clear()


def reap_processes(procs: Path) -> list[str]:
    """End every process of this run's records that is still alive, by its exact pid after its START TIME was compared with the recorded one (never
    by name or pattern, never a pid that was reused). Returns what it had to end, as `label (pid N)`: whatever is in that list was left behind."""
    registry = _procreg()
    ended: list[str] = []
    for item in registry.records(procs):
        if registry.alive(item) and not registry.wait_gone(item):
            registry.end(item)
            ended.append(f"{item.get('label', '?')} (pid {item['pid']})")
    return ended


def end_recorded_since(before: set[tuple[int, int]]) -> list[str]:
    """After one test: end what THIS process's rigs recorded since `before` and that is still alive (a server the test's own fixtures did not end);
    returns it as `label (pid N)`. Attributed by the pids above the recorded process, so a test running in another worker is never touched."""
    base = run_dir()
    if base is None:
        return []
    registry = _procreg()
    mine = os.getpid()
    ended: list[str] = []
    for item in registry.records(base / "procs"):
        if (item["pid"], item["start"]) in before or mine not in item.get("above", []):
            continue
        if registry.alive(item) and not registry.wait_gone(item):  # a fixture's own SIGKILL may still be on its way
            registry.end(item)
            ended.append(f"{item.get('label', '?')} (pid {item['pid']})")
    return ended


def recorded_now() -> set[tuple[int, int]]:
    base = run_dir()
    if base is None:
        return set()
    return {(item["pid"], item["start"]) for item in _procreg().records(base / "procs")}


@contextmanager
def short_tmp(prefix: str) -> Iterator[str]:
    """A short private directory for what needs a short path (an AF_UNIX socket: 108 bytes), under the run's parent: removed when the block ends,
    and by the run's own process if this one never gets there. The place of `tempfile.TemporaryDirectory(prefix="chl")`, which left its directory
    in `/tmp` when the process was killed."""
    base = run_dir()
    path = tempfile.mkdtemp(prefix=prefix, dir=str(base) if base is not None else None)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def no_stray_directories() -> Iterator[None]:
    """For a session-scoped autouse fixture of each package: every directory named `chl*` or `xr*` that this process makes through
    `tempfile.mkdtemp` (which `TemporaryDirectory` uses) is recorded by its exact name, and when the session ends none of them may still exist: the
    run fails and names them (they are removed, by those exact names). Attributed to THIS process, so another run on the same machine cannot cause
    a failure here."""
    made: list[str] = []
    real = tempfile.mkdtemp

    def tracking(suffix: str | None = None, prefix: str | None = None, dir: str | None = None) -> str:  # noqa: A002
        path = real(suffix, prefix, dir)
        if os.path.basename(path).startswith(("chl", "xr")):
            made.append(path)
        return path

    tempfile.mkdtemp = tracking  # type: ignore[assignment]
    try:
        yield
    finally:
        tempfile.mkdtemp = real  # type: ignore[assignment]
        left = [path for path in made if os.path.lexists(path)]
        for path in left:
            shutil.rmtree(path, onexc=_fix_and_retry)
        if left:
            raise AssertionError("this run left directories behind: " + " ".join(left))


ROOT_NAME = re.compile(r"xr[0-9]+-[0-9]+")


def neutral_root() -> Path:
    """A fresh private root `/tmp/xr<pid>-<n>` (0700, ours): digits only after `xr`. `tempfile.mkdtemp` appends 8 random letters and digits, which
    can spell a word an output redaction hides (the test HOME then disappears from a failure line: CL-167). `os.mkdir` fails on an existing
    path (a stale directory or a planted symlink), so the next number is tried; nothing existing is ever reused. The root stays directly under
    `/tmp` (the user-namespace route checks of the lane locks allow exactly the parent of the runtime directory); its exact name is also written
    into the run's parent as an empty file (CL-215), which is how the run's own process finds it if this worker is killed before it removes it."""
    for _ in range(1000):
        name = f"xr{os.getpid()}-{next(_counter)}"
        root = TMP / name
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            continue
        base = run_dir()
        if base is not None:
            try:
                (base / name).touch(mode=0o600)
            except OSError:
                pass  # no marker: this root is then cleaned only by its own test (as before)
        return root
    raise RuntimeError("no free private root in 1000 tries")


def forget_root(root: Path) -> None:
    """The root was removed by its test: its marker in the run's parent goes too."""
    base = run_dir()
    if base is not None:
        try:
            (base / root.name).unlink()
        except OSError:
            pass

_armed: dict[str, object] = {"test": None, "violations": []}


def real_path_hit(path: object) -> str | None:
    """The protected real directory `path` is, or is under, else None. Not resolved through links (a lookup would be an event itself)."""
    try:
        text = os.fsdecode(path)  # type: ignore[call-overload]
    except TypeError:
        return None  # a descriptor or None
    if not text:
        return None
    try:
        absolute = os.path.normpath(os.path.join(os.getcwd(), text))
    except OSError:
        return None
    for real in REAL_PATHS:
        if absolute == real or absolute.startswith(real + os.sep):
            return absolute
    return None


def _hook(event: str, args: tuple[object, ...]) -> None:
    test = _armed["test"]
    if test is None:
        return
    target: object = None
    if event in ("open", "os.mkdir", "os.listdir", "os.scandir"):
        target = args[0]
    elif event == "socket.connect" and isinstance(args[1], (str, bytes)):
        target = args[1]
    if target is None:
        return
    hit = real_path_hit(target)
    if hit is not None:
        message = f"{test} touched live host state: {event} {hit} (tests use the private environment of the conftest)"
        violations = _armed["violations"]
        assert isinstance(violations, list)
        violations.append(message)
        raise AssertionError(message)


def clear_violations() -> None:
    """For the guard's own tests, which trip it on purpose."""
    violations = _armed["violations"]
    assert isinstance(violations, list)
    violations.clear()


sys.addaudithook(_hook)

# The path settings of the app and of the host client that must never point at the machine's real directories during a test.
PATH_ENV = {
    "CHL_STATE_DIR": "state",  # the database derives from it (`CHL_DB_PATH` is left unset: a test of the derivation must see it)
    "CHL_UPLOADS_DIR": "uploads",
    "CHL_SOCKET_PATH": "api.sock",
    "CHL_LINKS_SECRETS_DIR": "links-secrets",
}


@contextmanager
def private_host(test_id: str) -> Iterator[Path]:
    """Arm the guard and the private environment for one test; undo both after the test's own fixtures (a private MonkeyPatch, not the
    `monkeypatch` fixture, which would be set up first and undone last, after `tmp_path`), then remove the directory."""
    root = neutral_root()  # 0700, ours, short, and its name cannot spell a redacted word
    assert len(str(root)) < SHORT_ROOT_LIMIT, root
    patch = pytest.MonkeyPatch()
    violations: list[str] = []
    try:
        (root / "home").mkdir(mode=0o700)
        for relative in PATH_ENV.values():
            (root / relative).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        patch.setenv("XDG_RUNTIME_DIR", str(root))
        patch.setenv("HOME", str(root / "home"))
        for name, relative in PATH_ENV.items():
            patch.setenv(name, str(root / relative))
        _armed["test"], _armed["violations"] = test_id, violations
        yield root
    finally:
        _armed["test"] = None
        patch.undo()
        shutil.rmtree(root, ignore_errors=True)
        forget_root(root)
    if violations:
        raise AssertionError("; ".join(violations))
