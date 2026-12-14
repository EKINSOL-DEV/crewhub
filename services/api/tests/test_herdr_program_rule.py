"""CL-651: the rule "this program file may be run" is ONE function, `hostpath.check_program`; `lane-watch`, `postman-watch` (lane mode), `team-probe.py` and `team-probe.sh` all ask it before they run herdr.
In memory: a fake disk of stat results (no file, no herdr, no process); each case well under 50 ms. The cases are the DIFFERENCES the old copies had (65534 hard-coded and accepted for every folder, the
uid read from nowhere, a sticky folder) pinned the way hostpath judges them."""

import importlib.machinery
import importlib.util
import os
import stat
import types
from pathlib import Path
from typing import Any

import crewhub
import hostpath
import pytest

ROOT = Path(__file__).resolve().parents[3]
ME = 1000
OVERFLOW = 65534


class Disk:
    """A fake disk: `nodes` maps a path to (kind, mode, uid); `links` maps a path to what `realpath` says it leads to."""

    def __init__(self) -> None:
        self.nodes: dict[str, tuple[str, int, int]] = {}
        self.links: dict[str, str] = {}

    def add(self, path: str, kind: str, mode: int, uid: int = 0) -> None:
        self.nodes[path] = (kind, mode, uid)

    def lstat(self, path: Any) -> os.stat_result:
        node = self.nodes.get(str(path))
        if node is None:
            raise FileNotFoundError(str(path))
        kind, mode, uid = node
        kind_bits = stat.S_IFDIR if kind == "dir" else stat.S_IFREG
        return os.stat_result((kind_bits | mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))

    def realpath(self, path: str) -> str:
        return self.links.get(path, path)


def install(
    monkeypatch: pytest.MonkeyPatch,
    disk: Disk,
    *,
    namespace: bool = False,
    overflow: int = OVERFLOW,
) -> None:
    """hostpath sees THIS `os` (only the calls the rule makes) and this namespace; nothing real is touched."""
    fake_os = types.SimpleNamespace(
        path=types.SimpleNamespace(
            isabs=os.path.isabs,
            normpath=os.path.normpath,
            realpath=disk.realpath,
            expanduser=lambda p: "/home/u" if p == "~" else p,
        ),
        lstat=disk.lstat,
        stat_result=os.stat_result,  # only for the annotations of the rule's inner functions
        getuid=lambda: ME,
        readlink=lambda p: disk.links[str(p)],
    )
    monkeypatch.setattr(hostpath, "os", fake_os)
    monkeypatch.setattr(hostpath, "in_user_namespace", lambda *a, **k: namespace)
    monkeypatch.setattr(hostpath, "overflow_uid", lambda *a, **k: overflow)


def system_disk(owner: int = 0) -> Disk:
    disk = Disk()
    for folder in ("/", "/usr", "/usr/bin"):
        disk.add(folder, "dir", 0o755, owner)
    disk.add("/usr/bin/herdr", "file", 0o755, owner)
    return disk


def home_disk(system_owner: int = 0) -> Disk:
    disk = Disk()
    for folder in ("/", "/home"):
        disk.add(folder, "dir", 0o755, system_owner)
    for folder in ("/home/u", "/home/u/.local", "/home/u/.local/bin"):
        disk.add(folder, "dir", 0o755, ME)
    disk.add("/home/u/.local/bin/herdr", "file", 0o755, ME)
    return disk


def test_a_clean_system_program_and_a_clean_home_program_are_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, system_disk())
    assert hostpath.check_program("/usr/bin/herdr") == "/usr/bin/herdr"
    install(monkeypatch, home_disk())
    assert hostpath.check_program("/home/u/.local/bin/herdr") == "/home/u/.local/bin/herdr"


def test_a_sticky_folder_is_hostpaths_rule_and_so_is_this_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = system_disk()
    disk.add(
        "/usr/bin", "dir", 0o1777, 0
    )  # the old copies refused any group/other write bit, a sticky folder too; hostpath's route rule accepts it
    install(monkeypatch, disk)
    assert hostpath.check_program("/usr/bin/herdr") == "/usr/bin/herdr"


def refusal(
    monkeypatch: pytest.MonkeyPatch, disk: Disk, path: str = "/usr/bin/herdr", **how: Any
) -> str:
    install(monkeypatch, disk, **how)
    with pytest.raises(hostpath.Refused) as caught:
        hostpath.check_program(path)
    return str(caught.value)


@pytest.mark.parametrize(
    ("what", "change", "says"),
    [
        (
            "file group-writable",
            lambda d: d.add("/usr/bin/herdr", "file", 0o775, 0),
            "writable by group or others",
        ),
        (
            "file of another user",
            lambda d: d.add("/usr/bin/herdr", "file", 0o755, 2000),
            "belongs to somebody else",
        ),
        (
            "file not executable",
            lambda d: d.add("/usr/bin/herdr", "file", 0o644, 0),
            "not executable",
        ),
        (
            "file is a folder",
            lambda d: d.add("/usr/bin/herdr", "dir", 0o755, 0),
            "not a regular file",
        ),
        (
            "folder group-writable",
            lambda d: d.add("/usr/bin", "dir", 0o775, 0),
            "a folder above it fails the route rule",
        ),
        (
            "folder of another user",
            lambda d: d.add("/usr", "dir", 0o755, 2000),
            "a folder above it fails the route rule",
        ),
        (
            "the file is a link",
            lambda d: d.links.update({"/usr/bin/herdr": "/opt/x/herdr"}),
            "a link",
        ),
        (
            "a folder on the way is a link",
            lambda d: d.links.update({"/usr/bin/herdr": "/usr/lib/bin/herdr"}),
            "a link",
        ),
    ],
)
def test_every_refusal_names_the_file(
    monkeypatch: pytest.MonkeyPatch, what: str, change: Any, says: str
) -> None:
    disk = system_disk()
    change(disk)
    sentence = refusal(monkeypatch, disk)
    assert says in sentence and "/usr/bin/herdr" in sentence, what
    assert sentence.endswith(hostpath.PROGRAM_ADVICE), (
        what
    )  # one reason that names the file, then what to do


@pytest.mark.parametrize(
    "path", ["herdr", "/usr/../usr/bin/herdr", "/usr/./bin/herdr", "/usr//bin/herdr"]
)
def test_a_path_that_is_not_absolute_and_normal_is_refused(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    assert path in refusal(monkeypatch, system_disk(), path)


def test_the_overflow_uid_counts_as_root_only_inside_a_real_namespace_and_only_where_hostpath_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # root's own /usr/bin shows as the overflow uid inside the unit's namespace: accepted for a system program
    install(monkeypatch, system_disk(OVERFLOW), namespace=True)
    assert hostpath.check_program("/usr/bin/herdr") == "/usr/bin/herdr"
    # the same listing outside a namespace is somebody else's
    assert "belongs to somebody else" in refusal(
        monkeypatch, system_disk(OVERFLOW), namespace=False
    )
    # the uid is the kernel's (`overflow_uid`), not a hard-coded 65534: on a kernel that says 65535, 65534 is a real other user
    assert "belongs to somebody else" in refusal(
        monkeypatch, system_disk(OVERFLOW), namespace=True, overflow=65535
    )
    # a program outside the system lists (a root-owned herdr in /opt/x, shown as 65534) was accepted by the old copies for every folder: it is refused now
    disk = Disk()
    for folder in ("/", "/opt", "/opt/x"):
        disk.add(folder, "dir", 0o755, OVERFLOW)
    disk.add("/opt/x/herdr", "file", 0o755, OVERFLOW)
    sentence = refusal(monkeypatch, disk, "/opt/x/herdr", namespace=True)
    assert "/opt/x/herdr" in sentence


def test_under_the_home_the_overflow_uid_counts_for_the_fixed_folders_above_the_home_and_for_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(
        monkeypatch, home_disk(OVERFLOW), namespace=True
    )  # `/` and `/home` as 65534: the list above a home
    assert hostpath.check_program("/home/u/.local/bin/herdr") == "/home/u/.local/bin/herdr"
    disk = home_disk(OVERFLOW)
    disk.add(
        "/home/u/.local", "dir", 0o755, OVERFLOW
    )  # a folder INSIDE the home shown as 65534 could be another user's
    sentence = refusal(monkeypatch, disk, "/home/u/.local/bin/herdr", namespace=True)
    assert "/home/u/.local/bin/herdr" in sentence


def test_the_command_line_entry_for_team_probe_sh_says_yes_or_the_sentence(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install(monkeypatch, system_disk())
    assert hostpath._main(["hostpath.py", "check-program", "/usr/bin/herdr"]) == 0
    bad = system_disk()
    bad.add("/usr/bin/herdr", "file", 0o775, 0)
    install(monkeypatch, bad)
    assert hostpath._main(["hostpath.py", "check-program", "/usr/bin/herdr"]) == 1
    assert "/usr/bin/herdr is writable by group or others" in capsys.readouterr().err
    assert hostpath._main(["hostpath.py"]) == 2


def test_team_probe_sh_carries_no_rule_of_its_own() -> None:
    text = (ROOT / "scripts" / "team-probe.sh").read_text()
    assert "hostpath.py" in text and "check-program" in text
    assert "65534" not in text and "safe_program" not in text and "uid_map" not in text


# -- the client's one call for the watchers that are Python ----------------------------------------------------------------------------------------


def test_the_client_judges_herdr_once_pins_what_it_judged_and_refuses_with_exit_3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(crewhub, "HERDR_CHECKED", [])
    monkeypatch.setattr(crewhub, "find_program", lambda name: "/usr/bin/herdr")
    monkeypatch.setattr(crewhub.hostpath, "check_program", lambda path: path)
    assert crewhub.herdr_program() == "/usr/bin/herdr"  # nothing checked yet: as before
    assert crewhub.check_herdr_program() == "/usr/bin/herdr"
    monkeypatch.setattr(crewhub, "find_program", lambda name: "/elsewhere/herdr")
    assert (
        crewhub.herdr_program() == "/usr/bin/herdr"
    )  # what runs is what was judged, not a second lookup


def test_a_herdr_that_must_not_be_run_or_is_missing_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(crewhub, "HERDR_CHECKED", [])

    def refuse(path: str) -> str:
        raise hostpath.Refused(f"{path} is writable by group or others")

    monkeypatch.setattr(crewhub, "find_program", lambda name: "/opt/x/herdr")
    monkeypatch.setattr(crewhub.hostpath, "check_program", refuse)
    with pytest.raises(crewhub.CliError) as caught:
        crewhub.check_herdr_program()
    assert caught.value.code == crewhub.EXIT_AUTH
    assert "/opt/x/herdr is writable by group or others" in str(caught.value)
    assert crewhub.HERDR_CHECKED == []  # nothing is pinned
    monkeypatch.setattr(crewhub, "find_program", lambda name: None)
    with pytest.raises(crewhub.CliError) as missing:
        crewhub.check_herdr_program()
    assert missing.value.code == crewhub.EXIT_AUTH


# -- the watchers -----------------------------------------------------------------------------------------------------------------------------


def load_script(name: str, as_name: str) -> Any:
    loader = importlib.machinery.SourceFileLoader(as_name, str(ROOT / "scripts" / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakeCliError(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def fake_client(checks: list[str], *, refuse: bool) -> types.SimpleNamespace:
    def check() -> str:
        checks.append("checked")
        if refuse:
            raise FakeCliError("herdr is not run: /opt/x/herdr is writable by group or others", 3)
        return "/usr/bin/herdr"

    def no_lock() -> Path:
        raise OSError("the lock folder is not for this test")

    return types.SimpleNamespace(
        CliError=FakeCliError,
        LockUnsafe=RuntimeError,
        check_herdr_program=check,
        lock_dir=no_lock,
    )


def test_postman_watch_judges_herdr_first_in_lane_mode_and_stops_with_exit_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    watch = load_script("postman-watch", "postman_watch_under_test")
    checks: list[str] = []
    monkeypatch.setattr(watch, "load_client", lambda: fake_client(checks, refuse=True))
    monkeypatch.setenv("POSTMAN_MODE", "lane")
    assert watch.main(["--once"]) == 3
    assert checks == ["checked"]
    assert "/opt/x/herdr is writable by group or others" in capsys.readouterr().err


def test_postman_watch_in_direct_mode_never_runs_herdr_so_it_never_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch = load_script("postman-watch", "postman_watch_under_test_direct")
    checks: list[str] = []
    monkeypatch.setattr(watch, "load_client", lambda: fake_client(checks, refuse=True))
    monkeypatch.setenv("POSTMAN_MODE", "direct")
    assert (
        watch.main(["--once"]) == 3
    )  # stopped by the fake lock folder, after the point where a lane watcher would have asked
    assert checks == []


def test_lane_watch_resolves_herdr_through_hostpath_and_names_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch = load_script("lane-watch", "lane_watch_under_test_rule")
    found: list[str | None] = ["/usr/bin/herdr"]
    monkeypatch.setattr(
        watch.shutil, "which", lambda name, path=None: found[0]
    )  # the PATH lookup is a fake too: no file is made
    env = {"PATH": "/usr/bin"}
    install(monkeypatch, system_disk())
    assert watch.resolve_herdr_binary(hostpath, env) == "/usr/bin/herdr"
    for change in (
        lambda d: d.add("/usr/bin/herdr", "file", 0o775, 0),  # the file is group-writable
        lambda d: d.add("/usr/bin", "dir", 0o775, 0),  # its folder is group-writable
    ):
        disk = system_disk()
        change(disk)
        install(monkeypatch, disk)
        with pytest.raises(watch.ConfigProblem) as caught:
            watch.resolve_herdr_binary(hostpath, env)
        assert "/usr/bin/herdr" in str(caught.value)  # the line names the file
    found[0] = None
    assert watch.resolve_herdr_binary(hostpath, env) is None
