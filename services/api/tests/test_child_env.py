"""CL-639: the safe defaults of `child_env.py` hold for a CHILD process, and no default path of the settings is a live one. In memory, with a started process: a bare Python
(`-S`: no site import) that imports the stdlib-only client module and reports every variable and the paths the client resolves. That child, and the one of the
CL-836 test below, are the exceptions to 'nothing starts' in this module (the coordinator decides); nothing else here starts a process."""

import json
import os
import subprocess
import sys
import types
import typing
from pathlib import Path
from typing import Any

import pytest

import child_env
from crewhub_loops.settings import Settings

CLIENTS = str(Path(__file__).resolve().parents[3] / "clients")
ASK = (
    "import json, os, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import crewhub\n"
    "names = sys.argv[2:]\n"
    "print(json.dumps({\n"
    "    'env': {n: os.environ.get(n) for n in names},\n"
    "    'expanduser': os.path.expanduser('~'),\n"
    "    'app_mode': os.environ.get('CHL_APP_DATA'),\n"
    "    'client': {'socket': crewhub.socket_path(), 'secrets': crewhub.secrets_dir(), 'cache': str(crewhub.cache_dir()), 'receipts': str(crewhub.receipts_dir())},\n"
    "}))\n"
)


CHILD_WRITES = (
    "import json, os, sys\n"
    "try:\n"
    "    os.mkdir(os.environ['HOME'])\n"
    "    made = 'made'\n"
    "except OSError as refused:\n"
    "    made = type(refused).__name__\n"
    "print(json.dumps({'env': {n: os.environ.get(n) for n in sys.argv[1:]}, 'mkdir': made}))\n"
)


def test_an_ordinary_test_and_its_child_get_paths_under_the_never_made_folder_and_cannot_write_there(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """CL-836 (review): what EVERY test that does not ask for `private_home` gets from the autouse fixture. HOME, every `SAFE_PATHS` variable and the host config folder are
    under the worker's read-only `no-home` folder and do not exist; a write there is refused, in this process and in a child that inherits the environment; and a write the
    code swallows is still recorded (the recorder fails the test that made it at its teardown; this test takes its own record out)."""
    import conftest

    no_home = tmp_path_factory.getbasetemp() / "no-home"
    names = [*sorted(child_env.SAFE_PATHS), "HOME", "CHL_HOST_CONFIG_DIR"]
    for name in names:
        value = Path(os.environ[name])
        assert value.is_relative_to(no_home), (name, value)
        assert not value.exists(), name
    home = Path(os.environ["HOME"])
    assert Path.home() == home
    with pytest.raises(
        OSError
    ):  # EACCES or EPERM, or EROFS on a read-only disk (all three are what the probe accepts)
        home.mkdir()  # refused, and recorded although this test catches it
    assert conftest._stray_writes == [f"os.mkdir {home}"]
    conftest._stray_writes.clear()
    # the mode it has: a change of the folder ITSELF is recorded too (a chmod, rmdir or rename of it would open it)
    no_home.chmod(0o555)
    assert conftest._stray_writes == [f"os.chmod {no_home}"]
    conftest._stray_writes.clear()
    done = subprocess.run(  # noqa: S603 - the test's own interpreter, a fixed program
        [sys.executable, "-S", "-c", CHILD_WRITES, *names],
        capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-300:]
    seen = json.loads(done.stdout)
    assert seen["env"] == {name: os.environ[name] for name in names}
    assert seen["mkdir"] in ("PermissionError", "OSError") and not home.exists()


@pytest.mark.parametrize(
    "form", ["dir_fd", "rename_from", "rename_to", "relative", "uri", "socket"]
)
def test_swallowed_writes_under_no_home_fail_the_test(form: str) -> None:
    """Send real audit events without writing a file, opening SQLite or binding a socket."""
    import conftest

    home = Path.home()
    if form in ("dir_fd", "rename_from", "rename_to"):
        fd = os.open(home.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            if form == "dir_fd":
                sys.audit("os.mkdir", home.name, 0o700, fd)
            elif form == "rename_from":
                sys.audit("os.rename", home.name, "new", fd, -1)
            else:
                sys.audit("os.rename", "old", home.name, -1, fd)
        finally:
            os.close(fd)
    elif form == "relative":
        sys.audit("open", os.path.relpath(home), "w", os.O_WRONLY)
    elif form == "uri":
        sys.audit(
            "sqlite3.connect", home.as_uri().replace("never-made", "%6Eever-made") + "?mode=rwc"
        )
    else:
        sys.audit("socket.bind", None, os.fsencode(home))
    assert len(conftest._stray_writes) == 1
    with pytest.raises(pytest.fail.Exception, match="tried to write under"):
        conftest._fail_stray_writes()


def test_dir_fd_without_getpath_still_records_writes_when_simulating_darwin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import conftest

    home = Path.home()

    def readlink(path: str) -> str:
        assert path == "/proc/self/fd/42"
        return str(home.parent)

    def unsupported(*args: object) -> typing.NoReturn:
        pytest.fail("the host has no F_GETPATH")

    with monkeypatch.context() as fake:
        fake.setattr(sys, "platform", "darwin")
        fake.setattr(conftest, "fcntl", types.SimpleNamespace(fcntl=unsupported))
        fake.setattr(os, "readlink", readlink)
        conftest._record_stray_write("os.mkdir", (home.name, 0o700, 42))
    assert conftest._stray_writes == [f"os.mkdir {home}"]
    with pytest.raises(pytest.fail.Exception, match="tried to write under"):
        conftest._fail_stray_writes()


def test_the_write_recorder_ignores_reads_and_non_file_addresses() -> None:
    import conftest

    home = Path.home()
    sys.audit("open", str(home), "r", os.O_RDONLY)
    sys.audit("socket.bind", None, ("127.0.0.1", 0))
    sys.audit("socket.bind", None, b"\0" + os.fsencode(home))
    sys.audit("sqlite3.connect", home.parent.as_uri() + "-other/data")
    assert not conftest._stray_writes


@pytest.mark.usefixtures("private_home")  # CL-836: these check the private home's paths themselves
def test_a_child_python_that_inherits_the_environment_uses_paths_under_the_tests_temp_folder(
    tmp_path: Path,
) -> None:
    """Every variable of `SAFE_PATHS` and the HOME the child sees, and the client's socket (its default is the live `/run/crewhub-loops/api.sock`), secrets folder, cache and
    the postman's receipts folder (which falls back to the live `~/Work/crewhub-loops-data/postman/receipts` while that folder exists), as a child that inherits `os.environ`
    resolves them."""
    names = [*sorted(child_env.SAFE_PATHS), "HOME"]
    done = subprocess.run(  # noqa: S603 - the test's own interpreter, a fixed program
        [sys.executable, "-S", "-c", ASK, CLIENTS, *names],
        capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-300:]
    seen = json.loads(done.stdout)
    assert set(seen["env"]) == set(names)
    for name, value in seen["env"].items():
        assert value, name
        if name == "HOME":
            assert Path(value) == child_env.private_home(tmp_path)
        else:
            assert Path(value).is_relative_to(tmp_path), (name, value)
    assert seen["expanduser"] == seen["env"]["HOME"]  # `~` in the child is the private home
    assert seen["app_mode"] is None  # no mode switch is inherited
    for what, path in seen["client"].items():
        assert Path(path).is_relative_to(tmp_path), (what, path)
        assert not Path(path).exists()  # nothing is made: a connect is refused, a folder is absent


@pytest.mark.usefixtures("private_home")  # CL-836: these check the private home's paths themselves
def test_every_variable_names_a_path_under_the_temp_folder_and_makes_none(tmp_path: Path) -> None:
    for name in child_env.SAFE_PATHS:
        value = Path(os.environ[name])
        assert value.is_relative_to(tmp_path), name
        assert not value.exists(), name


@pytest.mark.usefixtures("private_home")  # CL-836: these check the private home's paths themselves
def test_the_home_is_private_empty_beside_the_temp_folder_and_a_mode_switch_is_removed(
    tmp_path: Path,
) -> None:
    home = Path(os.environ["HOME"])
    assert home == child_env.private_home(tmp_path)
    assert home.is_dir()
    assert list(home.iterdir()) == []  # empty: nothing of the real home is in it
    assert Path.home() == home  # what `Path.home()` and `~` say in this process too
    assert not [
        p for p in tmp_path.iterdir() if p.name == home.name
    ]  # it is NOT inside the folder a test lists
    with pytest.MonkeyPatch.context() as inner:
        inner.setenv("CHL_APP_DATA", "/live/app-data")  # a caller who had it
        child_env.set_safe_defaults(inner, tmp_path)
        assert "CHL_APP_DATA" not in os.environ


@pytest.mark.usefixtures("private_home")  # CL-836: these check the private home's paths themselves
def test_no_default_path_of_the_settings_is_absolute_outside_the_temp_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outside review on #1317: every field's RESOLVED default, so a `default_factory` is called and a string default of a `Path` field is read as the path it becomes: `Settings` is built
    with HOME at the private home and the environment at the safe values and nothing else of the caller's CHL_* set. An absolute path outside the temp folder (or the private home)
    is a live default no variable covers: `child_env.SAFE_PATHS` needs its `CHL_<FIELD>`, or `NOT_A_LIVE_PATH` the reason."""
    for name in [n for n in os.environ if n.startswith("CHL_") and n not in child_env.SAFE_PATHS]:
        monkeypatch.delenv(name)
    settings = Settings(_env_file=None)
    allowed = tuple(
        Path(os.path.realpath(base)) for base in (tmp_path, child_env.private_home(tmp_path))
    )  # CL-638: both sides are normalised (`..` and links resolved) before the containment check: `<tmp>/../elsewhere` is not under the temp folder
    outside: dict[str, str] = {}
    for field in Settings.model_fields:
        value = getattr(settings, field)
        for item in value if isinstance(value, (list, tuple, set, frozenset)) else [value]:
            if isinstance(item, (Path, str)) and str(item).startswith("/"):
                if not any(Path(os.path.realpath(item)).is_relative_to(base) for base in allowed):
                    outside[field] = str(item)
    unexplained = {k: v for k, v in outside.items() if k not in child_env.NOT_A_LIVE_PATH}
    assert not unexplained, f"live defaults with no safe variable: {unexplained}"
    assert set(outside) <= set(
        child_env.NOT_A_LIVE_PATH
    )  # and the explained ones really are outside (the list does not grow stale)


def can_hold_a_string(annotation: Any) -> bool:
    """CL-727: can a setting of this type carry a path? A `str`, a `Path`, an optional of those, a list/tuple/set of those: yes. A bool, an int, a float, `None` and a fixed choice (`Literal`): no. An
    annotation this cannot classify counts as one that can (the safe side: such a setting must be decided)."""
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return can_hold_a_string(typing.get_args(annotation)[0])
    if origin is typing.Literal:
        return False
    if origin in (typing.Union, types.UnionType):
        return any(can_hold_a_string(arg) for arg in typing.get_args(annotation))
    if origin in (list, tuple, set, frozenset):
        args = [a for a in typing.get_args(annotation) if a is not Ellipsis]
        return not args or any(can_hold_a_string(arg) for arg in args)
    if annotation in (bool, int, float, type(None)):
        return False
    return True


def test_every_string_capable_setting_is_decided_a_path_or_not_and_every_path_has_a_variable() -> (
    None
):
    """CL-727 (review round 1): no guess by name. EVERY `Settings` field whose type can hold a string is in exactly one of `child_env.PATH_SETTINGS` and `child_env.NOT_PATH_SETTINGS`, so a new
    string-valued setting fails here until someone decides which it is (a bool, an int, a float or a fixed choice cannot hold a path: not listed). Every path setting has its variable in `SAFE_PATHS`
    (a safe path), `UNSET` or `UNSET_FOR_THE_RUN_ONLY` (removed, with a reason)."""
    capable = {
        name for name, field in Settings.model_fields.items() if can_hold_a_string(field.annotation)
    }
    paths, others = set(child_env.PATH_SETTINGS), set(child_env.NOT_PATH_SETTINGS)
    assert not paths & others, f"in both lists: {sorted(paths & others)}"
    assert not capable - paths - others, (
        f"string-capable settings nobody decided (child_env.py): {sorted(capable - paths - others)}"
    )
    assert not (paths | others) - capable, (
        f"listed, but no string-capable setting (any more): {sorted((paths | others) - capable)}"
    )
    assert len(child_env.PATH_SETTINGS) == len(paths) and len(child_env.NOT_PATH_SETTINGS) == len(
        others
    )  # no name twice
    covered = {*child_env.SAFE_PATHS, *child_env.UNSET, *child_env.UNSET_FOR_THE_RUN_ONLY}
    uncovered = sorted(f"CHL_{n.upper()}" for n in paths if f"CHL_{n.upper()}" not in covered)
    assert not uncovered, (
        f"path settings with no safe value and no reason (child_env.py): {uncovered}"
    )


def test_the_classifier_reads_the_annotation_and_treats_what_it_cannot_classify_as_string_capable() -> (
    None
):
    assert [
        can_hold_a_string(t)
        for t in (
            str,
            Path,
            Path | None,
            list[str],
            tuple[Path, ...],
            typing.Annotated[list[str], "x"],
        )
    ] == [True] * 6
    assert [
        can_hold_a_string(t)
        for t in (bool, int, float, type(None), typing.Literal["on", "off"], list[int], int | None)
    ] == [False] * 7
    assert (
        can_hold_a_string(dict[str, int]) and can_hold_a_string(object) and can_hold_a_string(list)
    )  # not classified, or no element type: decided


def test_the_unset_variables_name_real_settings_once_each_with_its_reason() -> None:
    names = {f"CHL_{name.upper()}" for name in child_env.PATH_SETTINGS}
    unset = {*child_env.UNSET, *child_env.UNSET_FOR_THE_RUN_ONLY}
    assert unset <= names  # no stale name, and only path settings
    assert not unset & set(child_env.SAFE_PATHS)  # one answer per variable
    assert all(child_env.UNSET.values()) and all(child_env.UNSET_FOR_THE_RUN_ONLY.values())


@pytest.mark.usefixtures("private_home")  # CL-836: these check the private home's paths themselves
def test_a_shell_that_exports_the_unset_paths_reaches_no_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every `UNSET` variable is removed for the test (the caller's value would otherwise be read by any `Settings()`), and then each setting answers its own default: off (an empty path,
    None), the database derived from the safe state folder, the image's /app/config/generic as the config folder (absent on a host)."""
    for name in child_env.UNSET:
        assert name not in os.environ, name  # the fixture ran: nothing the shell had is left
    with pytest.MonkeyPatch.context() as inner:
        for name in child_env.UNSET:
            inner.setenv(name, "/made-up/folder-of-a-shell")
        child_env.set_safe_defaults(inner, tmp_path)
        assert not [n for n in child_env.UNSET if n in os.environ]
    for name in [n for n in os.environ if n.startswith("CHL_") and n not in child_env.SAFE_PATHS]:
        monkeypatch.delenv(name)
    settings = Settings(_env_file=None)
    for name in child_env.UNSET:
        field = name.removeprefix("CHL_").lower()
        expected = (
            settings.state_dir / "crewhub.db"
            if field == "db_path"
            else Settings.model_fields[field].default
        )
        assert getattr(settings, field) == expected, field
    assert Path(settings.db_path).is_relative_to(
        tmp_path
    )  # what a test sees: the database under the temp state folder
