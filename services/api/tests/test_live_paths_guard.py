"""CL-637: the live-paths guard (`tests/live_paths_guard.py`, wired from `conftest.py`) BITES. To prove it without touching a live path, each case points the guard at a
temp folder or a free port (the module's own state, restored by `monkeypatch`) and does the touch there: it must be blocked before the operation, and recorded. The
last cases show that the real defaults (the live run folder, its default socket, the live data folder, ports 8091 and 9443) are what the guard protects, by asking its
judge about them (a question, never a touch), and that a recorded touch fails its test at the teardown (the conftest hooks, called by hand)."""

import os
import pwd
import shutil
import socket
import sqlite3
import stat
import subprocess
import tempfile
import traceback
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import conftest
import live_paths_guard as guard
from crewhub_loops.settings import Settings


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A folder the guard treats as live for this test, and a free port it treats as live too. The folder is under a SHORT path (`/tmp/cl637-...`, never TMPDIR):
    a unix socket's address is limited to 108 bytes and the kernel refuses a longer one while the address is parsed, before any audit event, so a long temp path
    (check.sh's TMPDIR) could not carry the socket cases. The real live socket `/run/crewhub-loops/api.sock` is short."""
    # macOS resolves /tmp to /private/tmp for getcwd and symlink targets.
    root = Path(tempfile.mkdtemp(prefix="cl637-", dir="/tmp")).resolve()
    folder = root / "live"
    folder.mkdir()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [str(folder)])
    monkeypatch.setattr(guard, "PROTECTED_PORTS", {port})
    monkeypatch.setattr(guard, "TEST_PORT", port, raising=False)
    yield folder
    monkeypatch.undo()  # the real paths are protected again before the folder is removed
    shutil.rmtree(root, ignore_errors=True)


def _unix(operation: str, live: Path) -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        getattr(sock, operation)(str(live / "api.sock"))
    finally:
        sock.close()


def _port(operation: str) -> None:
    sock = socket.socket()
    try:
        getattr(sock, operation)(("127.0.0.1", guard.TEST_PORT))  # type: ignore[attr-defined]
    finally:
        sock.close()


KINDS = {
    "connect to a unix socket": (
        lambda live: _unix("connect", live),
        "connect of the unix socket",
    ),
    "bind a unix socket": (
        lambda live: _unix("bind", live),
        "bind of the unix socket",
    ),
    "unlink": (lambda live: os.remove(live / "keys-ready"), "os.remove"),
    "open for write": (lambda live: open(live / "x", "w"), "open"),  # noqa: SIM115
    "open for read": (lambda live: open(live / "y"), "open"),  # noqa: SIM115
    "rename out of it": (lambda live: os.rename(live / "a", live.parent / "b"), "os.rename"),
    "rename into it": (lambda live: os.rename(live.parent / "b", live / "a"), "os.rename"),
    "mkdir": (lambda live: os.mkdir(live / "d"), "os.mkdir"),
    "rmdir": (lambda live: os.rmdir(live / "d"), "os.rmdir"),
    "list it": (lambda live: os.listdir(live), "os.listdir"),
    "symlink into it": (lambda live: os.symlink("x", live / "l"), "os.symlink"),
    "a database in it": (lambda live: sqlite3.connect(live / "db"), "sqlite3.connect"),
    "a database by a file: URI (read only, as the product opens one)": (
        lambda live: sqlite3.connect(f"file:{live}/db?mode=ro", uri=True),
        "sqlite3.connect",
    ),
    "a database by a file:/// URI": (
        lambda live: sqlite3.connect(f"file://{live}/db", uri=True),
        "sqlite3.connect",
    ),
    "a database by a file: URI with percent escapes": (
        lambda live: sqlite3.connect(f"file:{quote(str(live), safe='')}%2Fdb?mode=ro", uri=True),
        "sqlite3.connect",
    ),
    "a process started in it (cwd)": (
        lambda live: subprocess.run(["true"], cwd=live, check=False),
        "subprocess.Popen",
    ),
    "a name with two leading slashes": (lambda live: open("/" + str(live) + "/x", "w"), "open"),  # noqa: SIM115
    "connect to a live port": (lambda live: _port("connect"), "connect to port"),
    "bind a live port": (lambda live: _port("bind"), "bind to port"),
    "connect to a live port by name": (
        lambda live: socket.create_connection(("127.0.0.1", guard.TEST_PORT)),  # type: ignore[attr-defined]
        "connect to port",
    ),
}


@pytest.mark.parametrize("kind", list(KINDS))
def test_each_kind_of_touch_is_blocked_before_it_happens_and_recorded(
    live: Path, kind: str
) -> None:
    touch, said = KINDS[kind]
    with guard.collecting() as seen:
        with pytest.raises(PermissionError, match="CL-637"):
            touch(live)
    assert len(seen) == 1
    assert said in seen[0]
    for name in ("api.sock", "keys-ready", "x", "y", "a", "d", "l", "db"):
        assert not (
            live / name
        ).exists()  # nothing was made or bound in it (`exists` only stats: the guard does not watch it)


def test_a_path_that_is_not_live_and_a_port_that_is_not_live_are_free(live: Path) -> None:
    other = live.parent / "live-other"  # a sibling whose name only STARTS like the live folder
    other.mkdir()
    (other / "f").write_text("x")
    os.remove(other / "f")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))  # a free port that is not the protected one
    assert guard._judge("open", (str(other / "g"), "r", 0)) is None
    assert guard._judge("socket.connect", (None, ("127.0.0.1", 80))) is None
    assert guard._judge("socket.connect", (None, "\0abstract-name")) is None
    assert guard._judge("os.remove", (3,)) is None  # a file descriptor names no path


def test_a_relative_name_and_a_dotted_name_are_judged_where_they_lead(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = (
        live / "locked"
    )  # protect a folder INSIDE the fixture's, so the test can stand in its parent
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [str(locked)])
    monkeypatch.chdir(live)
    with guard.collecting() as seen:
        with pytest.raises(PermissionError):
            open("locked/inside.txt", "w")  # noqa: SIM115
        with pytest.raises(PermissionError):
            os.mkdir(live.parent / "x" / ".." / "live" / "locked" / "d")
    assert len(seen) == 2


def test_the_real_defaults_are_what_the_guard_protects_and_asking_touches_nothing() -> None:
    assert guard.PROTECTED_PATHS[0] == "/run/crewhub-loops"
    assert guard.PROTECTED_PORTS == {8091, 9443}
    default_socket = str(
        Settings.model_fields["socket_path"].default
    )  # the setting a test must never leave at its default (the FIELD's default: the autouse environment points `Settings()` itself at the test's temp folder, CL-639)
    assert guard._judge("socket.connect", (None, default_socket)) is not None
    assert guard._judge("os.remove", ("/run/crewhub-loops/keys-ready",)) is not None
    assert guard._judge("os.remove", ("//run/crewhub-loops/keys-ready",)) is not None
    assert guard._judge("os.remove", ("///run/crewhub-loops/keys-ready",)) is not None
    assert guard._judge("sqlite3.connect", ("file:/run/crewhub-loops/x.db?mode=ro",)) is not None
    assert guard._judge("sqlite3.connect", ("file:///run/crewhub-loops/x.db",)) is not None
    assert guard._judge("sqlite3.connect", ("file::memory:",)) is None
    assert (
        guard._judge("subprocess.Popen", (None, ["true"], "/run/crewhub-loops", None)) is not None
    )
    for port in (8091, 9443):
        assert guard._judge("socket.connect", (None, ("203.0.113.9", port))) is not None
        assert guard._judge("socket.bind", (None, ("0.0.0.0", port))) is not None  # noqa: S104
        assert guard._judge("socket.connect", (None, ("::1", port, 0, 0))) is not None
    # this checkout is NOT a host folder, and neither is a sibling whose name only starts like one
    checkout_free = (
        guard._judge("open", (str(Path(__file__).resolve().parents[3] / "AGENTS.md"), "r", 0))
        is None
    )  # a plain bool: a failure prints no path (CL-753)
    assert checkout_free, "this checkout is refused"
    for index, folder in enumerate(guard.HOST_FOLDERS, 1):
        sibling_free = (
            guard._judge("open", (folder + "-x/f", "r", 0)) is None
        )  # a plain bool: a failure prints the INDEX only, never a folder
        assert sibling_free, f"a sibling of host folder {index} is refused"


def _teardown(item: SimpleNamespace, inner: BaseException | None = None) -> None:
    """The conftest's teardown WRAPPER, driven by hand: it runs to its `yield`, then the (stand-in) rest of the teardown ends normally or with `inner`."""
    wrapper = conftest.pytest_runtest_teardown(item, None)
    next(wrapper)
    try:
        if inner is None:
            wrapper.send(None)
        else:
            wrapper.throw(inner)
    except StopIteration:
        return


def test_a_touch_fails_its_test_at_the_teardown_and_one_made_outside_a_test_fails_the_next(
    request: pytest.FixtureRequest,
) -> None:
    """The conftest hooks, called by hand on a stand-in item: a recorded touch is a Failed at teardown that names the test and the touch; a touch made while no
    test is armed is held and reported by the next test that starts. The real item is armed again at the end."""
    stand_in = SimpleNamespace(nodeid="tests/fake.py::a_test")
    try:
        conftest.pytest_runtest_setup(stand_in)
        with pytest.raises(PermissionError):
            guard._hook("os.remove", ("/run/crewhub-loops/keys-ready",))
        with pytest.raises(pytest.fail.Exception) as failed:
            _teardown(stand_in)
        assert "tests/fake.py::a_test" in str(failed.value)
        assert "os.remove /run/crewhub-loops/keys-ready" in str(failed.value)
        # between two tests: no node is armed, the touch is held for the next one
        with pytest.raises(PermissionError):
            guard._hook("socket.connect", (None, "/run/crewhub-loops/api.sock"))
        conftest.pytest_runtest_setup(stand_in)
        with pytest.raises(pytest.fail.Exception) as next_one:
            _teardown(stand_in)
        assert "made outside any test" in str(next_one.value)
        assert "/run/crewhub-loops/api.sock" in str(next_one.value)
        # a test that touched nothing passes the teardown
        conftest.pytest_runtest_setup(stand_in)
        _teardown(stand_in)
    finally:
        conftest.pytest_runtest_setup(
            request.node
        )  # the real test is armed again: its own teardown judges what is left


def _a_finalizer_that_broke() -> BaseException:
    """An error with a REAL traceback (raised in this function), as a fixture finalizer's would have."""
    try:
        raise RuntimeError("a finalizer broke")
    except RuntimeError as error:
        return error


def test_a_teardown_that_raised_keeps_its_exception_and_the_touch_is_noted_and_handed_to_the_session(
    request: pytest.FixtureRequest, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outside review r2: the teardown's own exception is NOT replaced by a `Failed`: the very same object goes on, its traceback kept, the touch added as a note; the touch is
    also handed to the session's end, which fails the run. A teardown that raised and touched nothing goes on with no note and no hand-over."""
    stand_in = SimpleNamespace(nodeid="tests/fake.py::a_test")
    original = _a_finalizer_that_broke()
    try:
        conftest.pytest_runtest_setup(stand_in)
        with pytest.raises(PermissionError):
            guard._hook("os.remove", ("/run/crewhub-loops/keys-ready",))
        with pytest.raises(RuntimeError) as raised:
            _teardown(stand_in, original)
        assert raised.value is original  # the same exception, not a Failed that names it
        assert any("os.remove /run/crewhub-loops/keys-ready" in note for note in original.__notes__)
        frames = [frame.name for frame in traceback.extract_tb(original.__traceback__)]
        assert "_a_finalizer_that_broke" in frames  # its own traceback is kept
        session = SimpleNamespace(exitstatus=0, config=SimpleNamespace())
        conftest.pytest_sessionfinish(
            session, 0
        )  # ... and the run still fails, naming the touch and the test
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
        said = capsys.readouterr().err
        assert "os.remove /run/crewhub-loops/keys-ready" in said
        assert "tests/fake.py::a_test" in said
        # no touch: the error goes on as it was, no note, nothing handed over
        conftest.pytest_runtest_setup(stand_in)
        plain = _a_finalizer_that_broke()
        with pytest.raises(RuntimeError):
            _teardown(stand_in, plain)
        assert not getattr(plain, "__notes__", [])
        clean = SimpleNamespace(exitstatus=0, config=SimpleNamespace())
        conftest.pytest_sessionfinish(clean, 0)
        assert clean.exitstatus == 0
    finally:
        guard.drain()
        conftest.pytest_runtest_setup(request.node)


@pytest.mark.parametrize(
    ("make", "status", "expected"),
    [
        (lambda: pytest.exit.Exception("stop", returncode=0), 0, pytest.ExitCode.TESTS_FAILED),
        (lambda: pytest.exit.Exception("stop", returncode=3), 3, 3),
        (lambda: KeyboardInterrupt(), 2, 2),  # noqa: PLW0108
    ],
    ids=["pytest.exit(0)", "pytest.exit(3)", "KeyboardInterrupt"],
)
def test_pytest_exit_and_a_keyboard_interrupt_still_stop_the_run_and_the_status_is_not_zero(
    request: pytest.FixtureRequest,
    make,
    status: int,
    expected: int,  # type: ignore[no-untyped-def]
) -> None:
    """A teardown that raises `pytest.exit` (or is interrupted) and also touched a live path: the exception goes on exactly as it was (the run stops as
    `pytest.exit` says), carries the touch as a note, and the session status is never 0 (a non-zero status of its own is kept)."""
    stand_in = SimpleNamespace(nodeid="tests/fake.py::a_test")
    error = make()
    try:
        conftest.pytest_runtest_setup(stand_in)
        with pytest.raises(PermissionError):
            guard._hook("os.remove", ("/run/crewhub-loops/keys-ready",))
        with pytest.raises(type(error)) as raised:
            _teardown(stand_in, error)
        assert raised.value is error
        assert any("os.remove /run/crewhub-loops/keys-ready" in note for note in error.__notes__)
        session = SimpleNamespace(exitstatus=status, config=SimpleNamespace())
        conftest.pytest_sessionfinish(session, status)
        assert session.exitstatus == expected
        assert session.exitstatus != 0
    finally:
        guard.drain()
        conftest.pytest_runtest_setup(request.node)


def test_a_touch_after_the_last_test_fails_the_session_and_a_worker_hands_it_to_the_controller(
    request: pytest.FixtureRequest, capsys: pytest.CaptureFixture[str]
) -> None:
    try:
        guard.disarm()  # no test is running (the stand-in end of the run)
        with pytest.raises(PermissionError):
            guard._hook("socket.bind", (None, ("0.0.0.0", 8091)))  # noqa: S104
        # a plain run: the session fails and the touch is named
        session = SimpleNamespace(exitstatus=0, config=SimpleNamespace())
        conftest.pytest_sessionfinish(session, 0)
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
        assert "after the last test" in capsys.readouterr().err
        # nothing held: the status stays
        clean = SimpleNamespace(exitstatus=0, config=SimpleNamespace())
        conftest.pytest_sessionfinish(clean, 0)
        assert clean.exitstatus == 0
        # an xdist worker: it hands its touches over (and does not own the status); the controller fails the run
        with pytest.raises(PermissionError):
            guard._hook("os.remove", ("/run/crewhub-loops/keys-ready",))
        worker = SimpleNamespace(exitstatus=0, config=SimpleNamespace(workeroutput={}))
        conftest.pytest_sessionfinish(worker, 0)
        assert worker.exitstatus == 0
        assert worker.config.workeroutput["live_paths_held"] == [
            "os.remove /run/crewhub-loops/keys-ready"
        ]
        conftest.pytest_testnodedown(SimpleNamespace(workeroutput=worker.config.workeroutput), None)
        controller = SimpleNamespace(exitstatus=0, config=SimpleNamespace())
        conftest.pytest_sessionfinish(controller, 0)
        assert controller.exitstatus == pytest.ExitCode.TESTS_FAILED
        assert "os.remove /run/crewhub-loops/keys-ready" in capsys.readouterr().err
    finally:
        guard.drain()
        conftest.pytest_runtest_setup(request.node)


# -- CL-610.9 (releases, the coordinator): the known places of real minisign keys. Asked, never touched: the judge only compares NAMES ----------------------------------------


def test_the_places_of_real_signing_keys_are_protected_by_name_and_asking_touches_nothing() -> None:
    home = pwd.getpwuid(os.getuid()).pw_dir
    assert guard.REAL_HOME == home  # the password database's home ...
    assert guard.REAL_HOME != os.environ.get(
        "HOME"
    )  # ... not `$HOME`, which a test has private (CL-639): that one would guard nothing
    assert guard.PROTECTED_PATHS[1] == f"{home}/.minisign"
    assert guard.PROTECTED_KEY_ROOTS == [f"{home}/.config"]
    for event, name in (
        ("open", f"{home}/.minisign/minisign.key"),
        ("os.listdir", f"{home}/.minisign"),
        ("open", f"{home}/.config/some-tool/signing.key"),
        ("open", f"{home}/.config/deep/er/still/other.KEY"),
        ("os.remove", f"{home}/.config/x.key"),
        ("os.chdir", f"{home}/.minisign/../.minisign"),
    ):
        assert guard._judge(event, (name, "r", 0)) is not None, name
    for name in (  # what is NOT a key place: another file of ~/.config, a sibling that only starts alike, a key-looking file elsewhere
        f"{home}/.config/some-tool/settings.json",
        f"{home}/.config.key",
        f"{home}/.minisign-other/x",
        f"{home}/.keys/a.key",
        "/tmp/a.key",
    ):
        assert guard._judge("open", (name, "r", 0)) is None, name


def test_a_key_file_under_a_protected_config_folder_is_blocked_before_it_happens_and_another_file_is_free(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `*.key` rule bites on a STAND-IN folder (a temp folder the test points the rule at), so the real ~/.config is never touched to prove it."""
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [])
    monkeypatch.setattr(guard, "PROTECTED_KEY_ROOTS", [str(live)])
    (live / "sub").mkdir()
    with guard.collecting() as seen:
        with pytest.raises(PermissionError, match="CL-637"):
            open(live / "a.key", "w")  # noqa: SIM115
        with pytest.raises(PermissionError, match="CL-637"):
            open(live / "sub" / "b.KEY", "w")  # noqa: SIM115
        (live / "a.txt").write_text("free")  # any other file of the folder is not a key
    assert len(seen) == 2
    assert not (live / "a.key").exists()
    assert not (live / "sub" / "b.KEY").exists()
    assert (live / "a.txt").read_text() == "free"


# -- CL-610.9 (releases, outside review r1 on #1322): a link that leads to a live path or a key place is judged where it leads ----------------------------------------------------


def test_a_link_to_a_protected_path_is_followed_and_blocked_and_a_plain_path_is_free(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check is skipped under the test's own temp folder (a test's own links are its own), so the stand-in for 'somewhere else' is made by emptying that list here."""
    monkeypatch.setattr(guard, "_NO_RESOLVE", ())
    monkeypatch.setattr(guard, "_DIRS", {})
    elsewhere = live.parent / "elsewhere"
    elsewhere.mkdir()
    os.symlink(live, elsewhere / "to-live")  # a link to the live folder itself
    (elsewhere / "plain").mkdir()
    with guard.collecting() as seen:
        with pytest.raises(PermissionError, match="CL-637"):
            open(elsewhere / "to-live" / "keys-ready", "w")  # noqa: SIM115
        assert guard._judge("open", (str(elsewhere / "plain" / "f"), "r", 0)) is None
    assert len(seen) == 1
    assert not (live / "keys-ready").exists()


def test_a_link_to_a_key_file_is_followed_and_blocked(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guard, "_NO_RESOLVE", ())
    monkeypatch.setattr(guard, "_DIRS", {})
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [])
    monkeypatch.setattr(guard, "PROTECTED_KEY_ROOTS", [str(live)])
    elsewhere = live.parent / "elsewhere"
    elsewhere.mkdir()
    (live / "a.txt").write_text("free")
    os.symlink(
        live / "k.key", elsewhere / "innocent-name"
    )  # a name that does not end in .key, a target that does
    with guard.collecting() as seen:
        with pytest.raises(PermissionError, match="CL-637"):
            open(elsewhere / "innocent-name", "w")  # noqa: SIM115
    assert len(seen) == 1
    assert not (live / "k.key").exists()


def test_a_dotdot_after_a_link_is_followed_from_the_link_not_from_its_spelling(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`elsewhere/link/../signing.key` where `link` points into a fake `~/.config`: written as spelled it names `elsewhere/signing.key`, but the kernel leads it to the
    folder ABOVE the link's target, the fake config folder. The guard resolves the spelling as given."""
    monkeypatch.setattr(guard, "_NO_RESOLVE", ())
    monkeypatch.setattr(guard, "_DIRS", {})
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [])
    fake_config = live / ".config"
    (fake_config / "tool").mkdir(parents=True)
    monkeypatch.setattr(guard, "PROTECTED_KEY_ROOTS", [str(fake_config)])
    elsewhere = live.parent / "elsewhere"
    elsewhere.mkdir()
    os.symlink(fake_config / "tool", elsewhere / "link")
    spelled = str(elsewhere / "link" / ".." / "signing.key")
    with guard.collecting() as seen:
        with pytest.raises(PermissionError, match="CL-637"):
            open(spelled, "w")  # noqa: SIM115
        assert (
            guard._judge("open", (str(elsewhere / "signing.key"), "r", 0)) is None
        )  # the plain spelling of the folder with the link is free
    assert len(seen) == 1
    assert not (fake_config / "signing.key").exists()


# -- CL-610.9 (owner delegations, the coordinator): the real home's Claude account places. A FAKE real home under tmp proves the judge; the real folders are never touched ----------------


def test_the_real_homes_claude_account_places_are_protected_by_name_and_asking_touches_nothing() -> (
    None
):
    home = pwd.getpwuid(os.getuid()).pw_dir
    assert guard.claude_places(home) == [
        f"{home}/.claude",
        f"{home}/.claude-flowz",
        f"{home}/.claude.json",
    ]
    assert guard.PROTECTED_PATHS[2:5] == guard.claude_places(
        guard.REAL_HOME
    )  # the password database's home, not `$HOME`
    for event, name in (
        ("open", f"{home}/.claude/.credentials.json"),
        ("open", f"{home}/.claude-flowz/.claude.json"),
        ("open", f"{home}/.claude.json"),
        ("os.listdir", f"{home}/.claude-flowz"),
    ):
        assert guard._judge(event, (name, "r", 0)) is not None, (
            name
        )  # asked by name: nothing is opened


def test_a_claude_account_file_of_the_fake_real_home_is_blocked_before_it_happens_and_a_sibling_is_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fake real home is a folder under tmp whose Claude places the guard is pointed at: opening, listing, renaming, copying or removing anything in them is blocked and recorded;
    a name that only starts alike, and the test's own HOME, are free. The files are created by the test and the guard is asked about them: nothing real is involved."""
    fake_home = tmp_path / "real-home"
    for folder in (".claude", ".claude-flowz", ".claude-other"):
        (fake_home / folder).mkdir(parents=True)
    (fake_home / ".claude" / ".credentials.json").write_text(
        "{}"
    )  # before the guard is pointed here
    (fake_home / ".claude-flowz" / ".claude.json").write_text("{}")
    (fake_home / ".claude.json").write_text("{}")
    (fake_home / ".claude-other" / "x").write_text("free")
    monkeypatch.setattr(guard, "PROTECTED_PATHS", guard.claude_places(str(fake_home)))
    monkeypatch.setattr(guard, "PROTECTED_KEY_ROOTS", [])
    with guard.collecting() as seen:
        for operation in (
            lambda: open(fake_home / ".claude" / ".credentials.json").read(),
            lambda: open(fake_home / ".claude-flowz" / ".claude.json", "w"),
            lambda: open(fake_home / ".claude.json").read(),
            lambda: os.listdir(fake_home / ".claude-flowz"),
            lambda: os.rename(fake_home / ".claude.json", fake_home / "moved.json"),
            lambda: os.remove(fake_home / ".claude" / ".credentials.json"),
            lambda: shutil.copyfile(
                fake_home / ".claude-flowz" / ".claude.json", fake_home / "copy.json"
            ),
            lambda: sqlite3.connect(fake_home / ".claude" / "x.db"),
        ):
            with pytest.raises(guard.LivePathTouchError):
                operation()
    assert len(seen) == 8
    assert (
        fake_home / ".claude" / ".credentials.json"
    ).exists()  # nothing was removed or moved: the touch is refused before the syscall
    assert not (fake_home / "moved.json").exists() and not (fake_home / "copy.json").exists()
    with guard.collecting() as free:
        assert (fake_home / ".claude-other" / "x").read_text() == "free"
        assert os.listdir(fake_home) != []
    assert free == []


def test_a_link_in_tmp_to_a_claude_account_place_is_followed_and_blocked_and_a_link_to_tmp_is_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside review r1 on #1327: a path under the test's temp folder used to be exempt from link resolution, so an ALIAS made there (a folder that is a link to the account folder, a renamed link
    to `.claude.json`, a link in the middle of a path) passed, and even listed the folder. Now it is judged where it leads. The fake real home is under tmp; nothing real is touched."""
    fake_home = Path(os.path.realpath(tmp_path)) / "real-home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / ".credentials.json").write_text("{}")
    (fake_home / ".claude.json").write_text("{}")
    elsewhere = fake_home.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "note.txt").write_text("free")
    aliases = fake_home.parent / "aliases"
    aliases.mkdir()
    (aliases / "folder").symlink_to(fake_home / ".claude")  # a differently named folder
    (aliases / "renamed.json").symlink_to(fake_home / ".claude.json")  # a differently named file
    (aliases / "chain").symlink_to(aliases / "folder")  # a link to a link
    (aliases / "plain").symlink_to(elsewhere)  # a link that stays in tmp
    monkeypatch.setattr(guard, "PROTECTED_PATHS", guard.claude_places(str(fake_home)))
    monkeypatch.setattr(guard, "PROTECTED_KEY_ROOTS", [])
    with guard.collecting() as seen:
        for operation in (
            lambda: open(aliases / "folder" / ".credentials.json").read(),
            lambda: os.listdir(aliases / "folder"),
            lambda: open(aliases / "renamed.json").read(),
            lambda: (aliases / "renamed.json").read_text(),
            lambda: open(aliases / "chain" / ".credentials.json").read(),
            lambda: os.listdir(aliases / "chain"),
        ):
            with pytest.raises(guard.LivePathTouchError):
                operation()
    assert len(seen) == 6
    with guard.collecting() as free:
        assert (aliases / "plain" / "note.txt").read_text() == "free"
        assert os.listdir(aliases / "plain") == ["note.txt"]
    assert free == []


def test_a_dangling_link_is_not_cached_so_a_target_made_later_into_a_protected_place_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside review r2 on #1327: a folder was cached even when a link in it was DANGLING; if its target was made later as a link into a protected place, the stale entry let the path through.
    A folder is cached only when every component exists. The fake real home is under tmp; nothing real is touched."""
    fake_home = Path(os.path.realpath(tmp_path)) / "real-home"
    (fake_home / ".claude").mkdir(parents=True)
    aliases = fake_home.parent / "aliases"
    aliases.mkdir()
    (aliases / "alias").symlink_to(aliases / "later")  # `later` does not exist yet
    monkeypatch.setattr(guard, "PROTECTED_PATHS", guard.claude_places(str(fake_home)))
    monkeypatch.setattr(guard, "PROTECTED_KEY_ROOTS", [])
    with guard.collecting() as first:
        with pytest.raises(
            FileNotFoundError
        ):  # the target is missing: an ordinary failure, not a touch
            open(aliases / "alias" / "x", "w")
    assert first == []
    assert str(aliases / "alias") not in guard._DIRS  # a dangling link is not kept
    (aliases / "later").symlink_to(
        fake_home / ".claude"
    )  # the target now leads into the protected place
    with guard.collecting() as second:
        with pytest.raises(guard.LivePathTouchError):
            open(aliases / "alias" / "x", "w")
    assert len(second) == 1
    assert not (fake_home / ".claude" / "x").exists()  # refused before the syscall


def test_the_folder_cache_is_cleared_at_its_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guard, "_DIRS_MAX", 2)
    monkeypatch.setattr(guard, "_DIRS", {})
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()
        guard._resolved(str(tmp_path / name / "f"))
    assert len(guard._DIRS) <= 2 and str(tmp_path / "c") in guard._DIRS


# -- CL-491 (the coordinator's word on design note v2 and on round 1): THIS HOST'S folders come from a values file outside the repository. A values file that EXISTS and is bad is
# always a stop; a MISSING one is a stop only where an install marker is. Each case uses a temp values file and a fake marker (a temp file): the real file and the real marker
# places are never opened by these tests. Control characters are made with chr(), so no raw one stands in this file. -------------------------------------------------------------

TAB, VTAB, CR, BOM = chr(9), chr(11), chr(13), chr(0xFEFF)


def _markers(tmp_path: Path, present: bool) -> tuple[tuple[str, str], ...]:
    marker = tmp_path / "fake-install-marker"
    if present:
        marker.write_text("")
    return ((str(marker), "a fake install marker"),)


BAD_FILES = {
    "empty": ("", "is empty"),
    "only-a-comment": ("# only a comment\n\n", "is empty"),
    "relative": ("relative/folder\n", "is not an absolute path"),
    "the-root": ("/\n", "is the root folder"),
    "dotdot": ("/a/../b\n", "is not a plain path"),
    "trailing-space": ("/srv/live-data \n", "its line 1 has white space at its start or end"),
    "leading-space": (" /srv/live-data\n", "its line 1 has white space at its start or end"),
    "a-tab-at-the-end": (f"/srv/live-data{TAB}\n", "its line 1 holds a control character"),
    "a-vertical-tab-inside": (f"/srv/live{VTAB}data\n", "its line 1 holds a control character"),
    "a-comment-after-the-folder": ("/srv/ok\n/srv/live-data   # a note\n", "its line 2 holds ' #'"),
    "a-white-space-only-line": ("/srv/ok\n   \n", "its line 2 has white space at its start or end"),
    "too-many-bytes": ("#" * 70000 + "\n", "longer than 65536 bytes"),
    "too-many-bytes-a-character-split-at-the-limit": (  # CL-753: the size is judged BEFORE the decode
        "#" * 65536 + chr(0xE9) + "\n",
        "longer than 65536 bytes",
    ),
    "a-final-carriage-return-without-a-newline": (
        f"/srv/live-data{CR}",
        "its line 1 holds a control character",
    ),
    "a-carriage-return-inside": (f"/srv/live{CR}data\n", "its line 1 holds a control character"),
    "a-c1-control-u0085": (f"/srv/live{chr(0x85)}data\n", "its line 1 holds a control character"),
    "a-line-separator-u2028": (
        f"/srv/live{chr(0x2028)}data\n",
        "its line 1 holds a control character",
    ),
    "a-no-break-space-u00a0": (
        f"/srv/live{chr(0xA0)}data\n",
        "its line 1 holds a control character",
    ),
    "a-comment-line-hiding-a-folder-after-a-lone-carriage-return": (
        f"# a note{CR}/srv/live-data\n/srv/other\n",
        "its line 1 holds a control character",
    ),
    "a-zero-width-space-u200b": (
        f"/srv/live{chr(0x200B)}data\n",
        "its line 1 holds a control character",
    ),
}


@pytest.mark.parametrize("marker", [True, False], ids=["with-a-marker", "without-a-marker"])
@pytest.mark.parametrize("kind", list(BAD_FILES))
def test_a_values_file_that_exists_and_is_bad_stops_the_run_in_one_sentence_with_or_without_a_marker(
    tmp_path: Path, kind: str, marker: bool
) -> None:
    content, said = BAD_FILES[kind]
    values = tmp_path / "protected-folders"
    values.write_text(content, encoding="utf-8")
    with pytest.raises(guard.HostFoldersStop) as stop:
        guard.host_folders(str(values), _markers(tmp_path, present=marker))
    sentence = str(stop.value)
    assert isinstance(stop.value, SystemExit)  # pytest prints its one sentence and exits non-zero
    assert said in sentence and guard.VALUES_FILE_SPELLED in sentence and "NO test runs" in sentence
    assert ("a fake install marker" in sentence) is marker
    assert (
        "\n" not in sentence and str(tmp_path) not in sentence and "live-data" not in sentence
    )  # one line; no entry and no path in it


@pytest.mark.parametrize(
    "kind",
    [stat.S_IFIFO, stat.S_IFDIR, stat.S_IFCHR, stat.S_IFSOCK],
    ids=["a-named-pipe", "a-folder", "a-device", "a-socket"],
)
def test_a_values_file_that_is_not_a_regular_file_is_refused_by_a_stat_before_any_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: int
) -> None:
    """A named pipe at the file's place would make a read wait for ever. NO real pipe here: the loader's look at the file is FAKED (the stat of that one path says a pipe, a
    folder, a device or a socket; every other stat is the real one) and its `open` FAILS THE TEST if it is ever called. So a stat-first check that is broken fails here at
    once instead of hanging the run (the coordinator's condition, round 1)."""
    values = str(tmp_path / "protected-folders")
    real_stat = os.stat
    opened: list[str] = []

    def fake_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if path == values:
            return os.stat_result((kind | 0o600, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    def no_open(*args: object, **kwargs: object) -> None:
        opened.append("open")
        pytest.fail("the loader opened a values file that is not a regular file")

    monkeypatch.setattr(os, "stat", fake_stat)
    monkeypatch.setattr(
        guard, "open", no_open, raising=False
    )  # the module's own name shadows the builtin for the loader only
    for marker in (True, False):
        where = tmp_path / (
            "with-a-marker" if marker else "without-a-marker"
        )  # its own folder per pass: the second pass REALLY has no marker (CL-753)
        where.mkdir()
        with pytest.raises(
            guard.HostFoldersStop, match=r"unreadable \(not a regular file\)"
        ) as stop:
            guard.host_folders(values, _markers(where, present=marker))
        assert ("a fake install marker" in str(stop.value)) is marker
    assert opened == []


@pytest.mark.parametrize("marker", [True, False], ids=["with-a-marker", "without-a-marker"])
def test_a_dangling_link_at_the_values_files_place_is_unreadable_a_stop_with_or_without_a_marker_and_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: bool
) -> None:
    """A link that leads nowhere: a NAME is there (it exists), but it cannot be read as a regular file, so it is bad: a stop with or without a marker (the coordinator's
    decision 2; round 2). 'Missing' is only: no name at that path at all. Nothing is opened."""
    values = tmp_path / "protected-folders"
    os.symlink(tmp_path / "nowhere", values)
    opened: list[str] = []

    def no_open(*args: object, **kwargs: object) -> None:
        opened.append("open")
        pytest.fail("the loader opened a dangling link")

    monkeypatch.setattr(guard, "open", no_open, raising=False)
    with pytest.raises(guard.HostFoldersStop, match=r"unreadable \(a link that leads nowhere\)"):
        guard.host_folders(str(values), _markers(tmp_path, present=marker))
    assert opened == []


def test_a_missing_values_file_stops_only_where_an_install_marker_is(tmp_path: Path) -> None:
    values = tmp_path / "protected-folders"
    with pytest.raises(guard.HostFoldersStop, match="is missing, so NO test runs"):
        guard.host_folders(str(values), _markers(tmp_path, present=True))
    (tmp_path / "fake-install-marker").unlink()
    folders, header = guard.host_folders(str(values), _markers(tmp_path, present=False))
    assert folders == []
    assert header.startswith("live-paths guard: no host folders configured")


@pytest.mark.parametrize("marker", [True, False], ids=["with-a-marker", "without-a-marker"])
def test_a_good_values_file_is_read_as_it_stands_and_each_distinct_folder_is_refused_even_one_that_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: bool
) -> None:
    """A good file is read, with a marker or without one, and is no stop. A byte-order mark at the start and a carriage return before each newline are dropped, comment lines and blank lines
    skipped, trailing slashes (one, or two) dropped, and a folder named twice counts once."""
    there, absent = tmp_path / "live-data", tmp_path / "not-made"
    there.mkdir()
    values = tmp_path / "protected-folders"
    values.write_text(f"{BOM}# this host{CR}\n{there}/{CR}\n\n{absent}//\n{there}\n", newline="")
    folders, header = guard.host_folders(str(values), _markers(tmp_path, present=marker))
    assert folders == [str(there), str(absent)]
    assert (
        header.startswith("live-paths guard: 2 host folder(s) protected")
        and str(tmp_path) not in header
    )
    monkeypatch.setattr(guard, "PROTECTED_PATHS", folders)
    for folder in folders:
        assert guard._judge("open", (folder + "/crewhub.db", "r", 0)) is not None
        assert guard._judge("os.listdir", (folder,)) is not None
        assert guard._judge("open", (folder + "-other/f", "r", 0)) is None
    assert not absent.exists()


def test_a_refused_touch_of_a_host_place_names_its_number_never_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exception and the recorded failure say the operation and 'host folder N of the values file' (or the values file, or its folder): no value of the file reaches
    pytest's output. Another protected place keeps its path in the text, as before."""
    first, second, values_folder, other = (
        tmp_path / "one",
        tmp_path / "two",
        tmp_path / "values",
        tmp_path / "other",
    )
    for folder in (first, second, values_folder, other):
        folder.mkdir()
    monkeypatch.setattr(
        guard, "PROTECTED_PATHS", [str(first), str(second), str(values_folder), str(other)]
    )
    monkeypatch.setattr(
        guard, "_HOST_WORDS", guard.host_words([str(first), str(second)], str(values_folder))
    )
    with guard.collecting() as seen:
        with pytest.raises(PermissionError) as refused:
            open(second / "secret-name.db", "w")  # noqa: SIM115
        with pytest.raises(PermissionError):
            os.listdir(first)
        with pytest.raises(PermissionError):
            open(values_folder / "protected-folders", "w")  # noqa: SIM115
        with pytest.raises(PermissionError):
            os.mkdir(values_folder / "beside")
        with pytest.raises(PermissionError):
            open(other / "f", "w")  # noqa: SIM115
    assert seen[:4] == [
        "open a name in host folder 2 of the values file",
        "os.listdir host folder 1 of the values file",
        "open the values file",
        "os.mkdir a name in the values file's folder",
    ]
    assert str(tmp_path) not in str(refused.value) and "secret-name" not in str(refused.value)
    assert not any(str(tmp_path) in what for what in seen[:4])
    assert seen[4] == f"open {other / 'f'}"  # not a host place: the path, as before
    assert not (second / "secret-name.db").exists()


def test_every_host_folder_read_at_install_and_the_values_files_folder_are_refused_and_asking_touches_nothing() -> (
    None
):
    """The folders THIS process read from the real values file at `install()` (none on a machine without the file): each is asked about by name, never touched. The header's
    count is theirs, and the values file's own folder is protected after it was read. Every assert here holds a plain bool and says an INDEX: a failure prints no folder."""
    count_said = guard.HEADER[0].startswith(
        f"live-paths guard: {len(guard.HOST_FOLDERS)} host folder(s) protected"
    ) or (
        guard.HOST_FOLDERS == []
        and guard.HEADER[0].startswith("live-paths guard: no host folders configured")
    )
    assert count_said, "the header's count is not the number of host folders read"
    values_folder_last = guard.PROTECTED_PATHS[-1] == guard.VALUES_FOLDER
    assert values_folder_last, "the values file's folder is not the last protected name"
    for index, folder in enumerate([*guard.HOST_FOLDERS, guard.VALUES_FOLDER], 1):
        protected = folder in guard.PROTECTED_PATHS
        write_said = guard._judge("open", (folder + "/x", "w", 0))
        list_said = guard._judge("os.listdir", (folder,))
        refused = write_said is not None and list_said is not None
        no_path_in_it = refused and folder not in str(write_said) and folder not in str(list_said)
        assert protected, f"host place {index} is not protected"
        assert refused, f"host place {index} is not refused"
        assert no_path_in_it, f"the refusal of host place {index} names its path"


def test_install_itself_under_a_fake_real_home_reads_the_file_then_protects_then_sets_the_hook_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`install()` end to end, pointed at a FAKE real home: its module names that come from the real home (the values file, its folder, the markers) are set to the fake home's
    for this test, and `sys.addaudithook` is replaced by a recorder (a real second hook cannot be removed). No line of the guard changes for it. With a fake marker and a good
    file: the folders are read, protected with the file's folder AFTER the read and BEFORE the hook, the header has their count, and the hook is set once. With the marker
    and NO file: the stop, nothing protected, no hook."""
    home = tmp_path / "fake-home"
    folder = home / ".config" / "crewhub-loops-tests"
    folder.mkdir(parents=True)
    marker = home / ".config" / "crewhub-loops"
    marker.mkdir()
    live = tmp_path / "live-data"
    values = folder / "protected-folders"
    values.write_text(f"{live}\n")
    hooks: list[list[str]] = []
    monkeypatch.setattr(guard, "VALUES_FILE", str(values))
    monkeypatch.setattr(guard, "VALUES_FOLDER", str(folder))
    monkeypatch.setattr(guard, "INSTALL_MARKERS", ((str(marker), "a fake install marker"),))
    monkeypatch.setattr(guard, "PROTECTED_PATHS", ["/run/crewhub-loops"])
    monkeypatch.setattr(guard, "HOST_FOLDERS", [])
    monkeypatch.setattr(guard, "HEADER", ["live-paths guard: not installed"])
    monkeypatch.setattr(guard, "_HOST_WORDS", {})
    monkeypatch.setattr(guard, "_installed", False)
    monkeypatch.setattr(
        guard,
        "sys",
        SimpleNamespace(
            addaudithook=lambda hook: hooks.append(list(guard.PROTECTED_PATHS)),
            prefix=guard.sys.prefix,
            base_prefix=guard.sys.base_prefix,
        ),
    )
    guard.install()
    guard.install()  # once per process: the second call does nothing
    assert guard.HOST_FOLDERS == [str(live)]
    assert hooks == [
        ["/run/crewhub-loops", str(live), str(folder)]
    ]  # protected after the read, before the hook; one hook
    assert guard.HEADER[0].startswith("live-paths guard: 1 host folder(s) protected")
    assert (
        guard._judge("open", (str(live) + "/x", "w", 0))
        == "open a name in host folder 1 of the values file"
    )
    assert guard._judge("open", (str(values), "w", 0)) == "open the values file"

    monkeypatch.setattr(
        guard, "PROTECTED_PATHS", ["/run/crewhub-loops"]
    )  # unprotected again BEFORE the test removes its own file
    monkeypatch.setattr(guard, "HOST_FOLDERS", [])
    monkeypatch.setattr(guard, "_HOST_WORDS", {})
    values.unlink()
    monkeypatch.setattr(guard, "_installed", False)
    hooks.clear()
    with pytest.raises(
        guard.HostFoldersStop,
        match="this machine has a crewhub install \\(a fake install marker\\).*is missing",
    ):
        guard.install()
    assert (
        hooks == [] and guard.PROTECTED_PATHS == ["/run/crewhub-loops"] and guard.HOST_FOLDERS == []
    )


def test_a_name_spelled_through_a_host_folder_into_another_protected_place_is_refused_without_its_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-753: `host-folder/../other/f` lands in ANOTHER protected place (not a host one). Its refusal names the host folder by number, never the spelling, which holds the
    host folder's path; a name that does not pass through a host folder keeps its text as before."""
    host, other = tmp_path / "host", tmp_path / "other"
    host.mkdir()
    other.mkdir()
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [str(host), str(other)])
    monkeypatch.setattr(
        guard, "_HOST_WORDS", guard.host_words([str(host)], str(tmp_path / "values"))
    )
    spelled = f"{host}/../other/f"
    said = guard._judge("open", (spelled, "w", 0))
    assert said == "open a name spelled through host folder 1 of the values file"
    with guard.collecting() as seen:
        with pytest.raises(PermissionError) as refused:
            open(spelled, "w")  # noqa: SIM115
    assert str(tmp_path) not in str(refused.value) and seen == [said]
    assert (
        guard._judge("open", (f"{other}/f", "w", 0)) == f"open {other}/f"
    )  # not through a host folder: as before
    assert not (other / "f").exists()


# -- CL-753, point 1: an entry that covers the run itself is a clean stop. The run's places are FAKE here (folders under tmp), given to the loader by the test. --------


def _fake_places(tmp_path: Path) -> list[tuple[str, str]]:
    for name in ("home", "work/checkout", "tmp", "py/venv"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return guard.run_places(
        [
            (str(tmp_path / "home"), "the real home"),
            (str(tmp_path / "work" / "checkout"), "this checkout"),
            (str(tmp_path / "tmp"), "the temp folder"),
            (str(tmp_path / "py" / "venv"), "the Python in use"),
        ]
    )


@pytest.mark.parametrize("marker", [True, False], ids=["with-a-marker", "without-a-marker"])
@pytest.mark.parametrize(
    ("entry", "kind"),
    [
        ("home", "the real home"),
        ("work", "this checkout"),
        ("work/checkout", "this checkout"),
        ("tmp", "the temp folder"),
        ("py", "the Python in use"),
    ],
    ids=[
        "the-real-home",
        "a-parent-of-the-checkout",
        "the-checkout",
        "the-temp-root",
        "a-parent-of-the-python",
    ],
)
def test_an_entry_that_covers_the_run_itself_is_a_clean_stop_that_names_the_kind_only(
    tmp_path: Path, entry: str, kind: str, marker: bool
) -> None:
    places = _fake_places(tmp_path)
    values = tmp_path / "protected-folders"
    values.write_text(f"{tmp_path}/elsewhere\n{tmp_path}/{entry}/\n")
    with pytest.raises(guard.HostFoldersStop) as stop:
        guard.host_folders(str(values), _markers(tmp_path, present=marker), places)
    sentence = str(stop.value)
    assert (
        f"its line 2 covers the run itself ({kind} is inside it; list the live folder itself, or a folder below, never one that holds {kind})"
        in sentence
    )
    assert str(tmp_path) not in sentence


def test_an_entry_that_holds_a_run_place_only_through_a_link_is_a_stop_too(tmp_path: Path) -> None:
    """The run place is spelled through a link (`link/checkout`, the link leading to `elsewhere`): the entry `elsewhere`, as written, holds it only once it is resolved."""
    (tmp_path / "elsewhere" / "checkout").mkdir(parents=True)
    os.symlink(tmp_path / "elsewhere", tmp_path / "link")
    places = guard.run_places([(str(tmp_path / "link" / "checkout"), "this checkout")])
    values = tmp_path / "protected-folders"
    values.write_text(f"{tmp_path}/elsewhere\n")
    with pytest.raises(
        guard.HostFoldersStop,
        match=r"its line 1 covers the run itself \(this checkout is inside it;",
    ):
        guard.host_folders(str(values), _markers(tmp_path, present=False), places)


def test_an_entry_beside_or_inside_a_run_place_loads(tmp_path: Path) -> None:
    """A sibling whose name only starts like the checkout (the live data folder beside the checkouts is such a one) and a folder INSIDE the temp root are no stop."""
    places = _fake_places(tmp_path)
    values = tmp_path / "protected-folders"
    values.write_text(
        f"{tmp_path}/work/checkout-data\n{tmp_path}/tmp/inside\n{tmp_path}/home/deep/releases\n"
    )
    folders, header = guard.host_folders(str(values), _markers(tmp_path, present=True), places)
    assert folders == [
        f"{tmp_path}/work/checkout-data",
        f"{tmp_path}/tmp/inside",
        f"{tmp_path}/home/deep/releases",
    ]
    assert header.startswith("live-paths guard: 3 host folder(s) protected")


def test_the_runs_own_places_are_read_from_the_process() -> None:
    kinds = {kind for _place, kind in guard.run_places()}
    assert kinds == {"the real home", "this checkout", "the temp folder", "the Python in use"}
    checkout_read = (
        str(Path(__file__).resolve().parents[3]),
        "this checkout",
    ) in guard.run_places()
    assert checkout_read, "this checkout is not one of the run's places"


def test_a_checkout_reached_through_a_link_is_covered_by_an_entry_naming_its_spelled_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-753 round 1: the checkout is taken from the guard's file path AS SPELLED (the resolved form is added like every place's). Here the checkout is reached through
    a link: the entry names the link, the checkout's spelled place; the resolved checkout lies elsewhere. It is a stop."""
    (tmp_path / "real" / "checkout" / "services" / "api" / "tests").mkdir(parents=True)
    os.symlink(tmp_path / "real", tmp_path / "spelled")
    monkeypatch.setattr(
        guard,
        "__file__",
        str(
            tmp_path / "spelled" / "checkout" / "services" / "api" / "tests" / "live_paths_guard.py"
        ),
    )
    values = tmp_path / "protected-folders"
    values.write_text(f"{tmp_path}/spelled\n")
    with pytest.raises(
        guard.HostFoldersStop,
        match=r"its line 1 covers the run itself \(this checkout is inside it;",
    ):
        guard.host_folders(str(values), _markers(tmp_path, present=False))


@pytest.mark.parametrize(
    "slashes", ["//", "///"], ids=["two-leading-slashes", "three-leading-slashes"]
)
def test_a_spelling_through_a_host_folder_with_extra_leading_slashes_is_not_printed_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slashes: str
) -> None:
    """CL-753 round 1: a name with two (or three) leading slashes is the root's, as the judge folds it; its spelling through a host folder is not printed either."""
    host, other = tmp_path / "host", tmp_path / "other"
    host.mkdir()
    other.mkdir()
    monkeypatch.setattr(guard, "PROTECTED_PATHS", [str(host), str(other)])
    monkeypatch.setattr(
        guard, "_HOST_WORDS", guard.host_words([str(host)], str(tmp_path / "values"))
    )
    spelled = slashes + str(host).lstrip("/") + "/../other/f"
    said = guard._judge("open", (spelled, "w", 0))
    assert said == "open a name spelled through host folder 1 of the values file"
    assert str(host) not in str(said)
