"""CL-536 slice 4: the service commands, the daily backup and `crewhub migrate --adopt`, with a FAKE systemctl/loginctl/docker (a recorded argv list).

Nothing here starts a process, installs a unit or touches the real HOME: every command runs against a temporary HOME and `Deps.run` is a recorder. The real
proof (units that start, a killed process that comes back, a start after logout, the timer, the uploads archive) is a lab task on another machine.
"""

import fcntl
import functools
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

CLIENTS = Path(
    os.environ.get("CHL_TEST_CLIENTS") or Path(__file__).resolve().parents[3] / "clients"
)  # the override is for the mutation runs
sys.path.insert(0, str(CLIENTS))


def load(name: str):  # noqa: ANN201
    spec = importlib.util.spec_from_file_location(name, CLIENTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


service_cmd = load("service_cmd")
service_backup = sys.modules["service_backup"]
SOURCE_INFRA = Path(__file__).resolve().parents[3] / "infra" / "service"


@functools.cache
def release_key() -> str:
    """The release public key of this repository (one source, CL-536), read on first use (CL-836: a module that only imports a name from this file reads nothing)."""
    return (Path(__file__).resolve().parents[3] / "signing" / "minisign.pub").read_text()


class Recorder:
    """`Deps.run`: records every argv and answers from rules (a predicate on the argv -> (exit code, stdout)); the default answer is success."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.rules: list[tuple[Callable[[list[str]], bool], tuple[int, str]]] = []

    def when(self, *tail: str, code: int = 0, out: str = "") -> None:
        self.rules.insert(0, (lambda argv, t=tail: tuple(argv[-len(t) :]) == t, (code, out)))

    def when_has(self, *words: str, code: int = 0, out: str = "") -> None:
        self.rules.insert(0, (lambda argv, w=words: all(x in argv for x in w), (code, out)))

    def __call__(self, argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        for test, (code, out) in self.rules:
            if test(argv):
                return subprocess.CompletedProcess(argv, code, out, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def systemctl(self) -> list[list[str]]:
        return [c[2:] for c in self.calls if c[0].endswith("systemctl")]


def deps_for(home: Path, run: Recorder, **over: object):  # noqa: ANN201
    def stage(_source: Path, dest: Path, _uv: str) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "RELEASE").write_text("version=v1\ncommit=" + "a" * 40 + "\n")

    base = {
        "home": home, "run": run, "which": lambda name: "/fake/uv" if name == "uv" else None, "stage": stage, "health": lambda _p: {"ok": True},
        "ports_ok": lambda _p, **_k: [], "uid": lambda: 1000, "user": lambda: "tester", "platform": "linux", "is_wsl": False, "out": lambda _t: None,
        "sleep": lambda _s: None, "isatty": lambda: False, "proc_holders": lambda _paths: [],
    }  # fmt: skip
    base.update(over)
    return service_cmd.Deps(**base)


def release_dir(tmp: Path) -> Path:
    source = tmp / "release"
    if source.exists():
        return source
    (source / "infra").mkdir(parents=True)
    os.symlink(SOURCE_INFRA, source / "infra" / "service")
    (source / "RELEASE").write_text("version=v1\ncommit=" + "a" * 40 + "\n")
    (source / "WEB-BUILT").write_text("built-web=apps/web/dist\n")
    (source / "signing").mkdir()
    (source / "signing" / "minisign.pub").write_text(
        release_key()
    )  # the repository's own key (CL-536: one source, no literal)
    return source


@pytest.fixture(autouse=True)
def fake_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_cmd, "_tool", lambda candidates, _what: candidates[0])


def install(tmp_path: Path, **over: object):  # noqa: ANN201
    home = tmp_path / "home"
    home.mkdir()
    run = Recorder()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    deps = deps_for(home, run, **over)
    assert (
        service_cmd.main(["service", "install", "--release-dir", str(release_dir(tmp_path))], deps)
        == 0
    )
    lay = service_cmd.Layout(home)
    return home, run, deps, lay, json.loads((lay.xc / "service.json").read_text())


def test_install_refusals_write_nothing_and_rollback_puts_everything_back(tmp_path: Path) -> None:
    home, run = tmp_path / "home", Recorder()
    home.mkdir()
    source = release_dir(tmp_path)
    run.when("show-user", "tester", "-p", "Linger", "--value", out="no\n")
    args = ["service", "install", "--release-dir", str(source)]
    # no systemd user manager (WSL says the sentence), lingering refused, a bad port, a HOME that cannot be written safely into a unit: nothing is written
    run.when("show-environment", code=1)
    assert service_cmd.main(args, deps_for(home, run, is_wsl=True)) == 6
    run.rules.pop(0)
    run.when("enable-linger", "tester", code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    run.rules.pop(0)
    assert (
        service_cmd.main(
            args, deps_for(home, run, ports_ok=lambda *_a, **_k: ["port 8091 is reserved"])
        )
        == 6
    )
    spaced = tmp_path / "a home"
    spaced.mkdir()
    assert service_cmd.main(args, deps_for(spaced, run)) == 6
    assert (
        not (home / ".config").exists()
        and not (home / ".local").exists()
        and not any(spaced.iterdir())
    )
    # a failed staging removes its own half release, so the retry works
    calls = {"n": 0}

    def flaky(_s: Path, dest: Path, _u: str) -> None:
        calls["n"] += 1
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "half").write_text("x")
        if calls["n"] == 1:
            raise OSError("disk full")
        (dest / "RELEASE").write_text("version=v1\ncommit=" + "a" * 40 + "\n")

    assert (
        service_cmd.main(args, deps_for(home, run, stage=flaky)) == 6
        and not (home / ".local/share/crewhub-loops/releases/v1").exists()
    )
    # the second attempt fails at `enable --now` after it started some units: everything is stopped, put back, systemd reloaded, the wrapper gone,
    # and a manifest that was there before is RESTORED
    (home / ".config/crewhub-loops").mkdir(parents=True, mode=0o700)
    old = {
        "v": 1,
        "install_id": "0123456789abcdef0123",
        "port": 8420,
        "release": "v0+" + "b" * 40,
        "uploads_backup": False,
    }
    (home / ".config/crewhub-loops/service.json").write_text(json.dumps(old))
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.calls.clear()
    assert service_cmd.main(args, deps_for(home, run, stage=flaky)) == 6
    assert ["disable", "--now", *service_cmd.ENABLE] in run.systemctl() and run.systemctl().count(
        ["daemon-reload"]
    ) == 2
    assert json.loads((home / ".config/crewhub-loops/service.json").read_text()) == old
    assert (
        not (home / ".local/bin/crewhub").exists()
        and not (home / ".config/systemd/user/crewhub.service").exists()
    )
    assert (
        not (home / ".local/share/crewhub-loops/releases/v1").exists()
        and not (home / ".config/crewhub-loops/install-inventory.json").exists()
    )


def test_install_lifecycle_and_status(tmp_path: Path) -> None:
    home, run, deps, lay, manifest = install(tmp_path)
    assert ["enable", "--now", *service_cmd.ENABLE] in run.systemctl()
    assert ["enable-linger", "tester"] not in [
        c[1:] for c in run.calls if c[0].endswith("loginctl")
    ]  # lingering was on already
    assert manifest["port"] == 8420 and manifest["release"] == "v1+" + "a" * 40
    assert (lay.xs / "state" / ".owner-lock-v1").is_file() and (lay.xd / "current").is_symlink()
    inv = json.loads((lay.xc / "install-inventory.json").read_text())
    assert (
        inv["install_id"] == manifest["install_id"]
        and str(lay.xs / "state") in inv["dirs"]
        and "v1" in inv["releases"]
    )
    assert {Path(f["path"]).name for f in inv["files"]} >= {
        "plugin-secrets.key",
        "crewhub-launch",
        "crewhub",
        "crewhub.service",
    }
    assert (
        manifest["inventory_sha256"]
        == hashlib.sha256((lay.xc / "install-inventory.json").read_bytes()).hexdigest()
    )
    for name in service_cmd.UNITS:
        text = (lay.units / name).read_text()
        assert text.startswith("# crewhub-service:") and not [
            t for t in ("@XD@", "@XC@", "@XS@", "@HOME@", "@PORT@") if t in text
        ]
        assert "sh -c" not in text and "/bin/sh" not in text
    assert f"ExecStart={lay.xd}/bin/crewhub-launch\n" in (lay.units / "crewhub.service").read_text()
    assert (
        service_cmd.main(["service", "install", "--release-dir", str(release_dir(tmp_path))], deps)
        == 6
    )  # already installed

    # start checks the install id AND the release id; stop touches only OUR units (an operator's own unit of a fixed name is not ours)
    (lay.units / "crewhub-team-probe.service").write_text(
        "[Service]\nExecStart=/bin/true\n"
    )  # not marked: not ours
    run.calls.clear()
    good = {"ok": True, "installId": manifest["install_id"], "releaseId": manifest["release"]}
    assert service_cmd.main(["service", "start"], deps_for(home, run, health=lambda _p: good)) == 0
    assert ["start", service_cmd.SERVER, *service_cmd.JOBS] in run.systemctl()
    assert (
        service_cmd.main(
            ["service", "start"],
            deps_for(home, run, health=lambda _p: {**good, "releaseId": "other"}),
        )
        == 6
    )
    assert (
        service_cmd.main(["service", "stop"], deps_for(home, run)) == 0
        and ["stop", *service_cmd.JOBS, service_cmd.SERVER] in run.systemctl()
    )
    (lay.units / "crewhub-team-probe.service").unlink()

    # status: red for a stopped unit, a foreign server, another release, a failed backup, a failed job
    shown: list[str] = []
    run.when("is-active", service_cmd.SERVER, out="active\n")
    assert service_cmd.main(
        ["service", "status"], deps_for(home, run, health=lambda _p: good, out=shown.append)
    ) == 0 and any(line.startswith("uploads: no daily copy") for line in shown)
    for body, text in (
        ({**good, "installId": "x"}, "another server answers"),
        ({**good, "releaseId": "old"}, "answering release"),
    ):
        shown.clear()
        assert (
            service_cmd.main(
                ["service", "status"],
                deps_for(home, run, health=lambda _p, b=body: b, out=shown.append),
            )
            == 1
        )
        assert any(text in line for line in shown)
    run.when("is-active", service_cmd.SERVER, out="inactive\n")
    shown.clear()
    assert service_cmd.main(
        ["service", "status"], deps_for(home, run, out=shown.append)
    ) == 1 and any("not running" in line for line in shown)
    service_backup.write_last(lay.xs / "backup", {"ok": False, "at": "t", "error": "disk full"})
    shown.clear()
    assert service_cmd.main(
        ["service", "status"], deps_for(home, run, out=shown.append)
    ) == 1 and any("FAILED" in line for line in shown)
    # CL-951: more than seven are kept while crewhub is stopped, and an older date is not a missed night
    (lay.xs / "backup" / "state-20200101-023000-daily").mkdir()
    (lay.xs / "backup" / "state-20200101-023000-daily" / "SHA256SUMS").write_text("one")
    service_backup.write_last(
        lay.xs / "backup",
        {
            "ok": True,
            "at": "t",
            "name": "state-20200101-023000-daily",
            "unchanged": True,
            "kept": 2,
        },
    )
    shown.clear()
    service_cmd.main(["service", "status"], deps_for(home, run, out=shown.append))
    assert any("has not changed since; last looked at t" in line for line in shown)
    assert any(line.startswith("old backups: 2 more than usual are kept") for line in shown)
    # the flag is rewritten in the manifest; the inventory (and the hash the manifest holds of it) does not change
    assert service_cmd.main(["service", "backup", "--uploads-backup", "on"], deps) in (0, 1)
    by_hand = [str(lay.xd / "current/.venv/bin/python"), "-B", str(lay.xd / "bin/crewhub-backup")]
    assert [c for c in run.calls if c[:3] == by_hand][-1][3:] == ["--by-hand"]
    again = json.loads((lay.xc / "service.json").read_text())
    assert (
        again["uploads_backup"] is True
        and again["inventory_sha256"] == manifest["inventory_sha256"]
    )


def test_install_replaces_only_a_wrapper_that_is_byte_for_byte_its_own(tmp_path: Path) -> None:
    xd = Path(tmp_path / "home") / ".local/share/crewhub-loops"
    old = (
        f'#!/bin/sh\n# crewhub-service wrapper (CL-536)\nexec "{xd}/current/.venv/bin/python" '
        f'"{xd}/current/clients/crewhub.py" "$@"\n'
    )
    other = old.replace(str(xd), "/home/x/.local/share/other")
    fooled = (
        other + f'exec "{xd}/current/.venv/bin/python" "{xd}/current/clients/crewhub.py" "$@"\n'
    )
    for text, replaced in (
        (old, True),
        (other, False),
        (fooled, False),
        ("#!/bin/sh\necho mine\n", False),
    ):
        home = tmp_path / f"case{len(text)}" / "home"
        (home / ".local/bin").mkdir(parents=True)
        (home / ".local/bin/crewhub").write_text(text.replace("/home/u", str(home)))
        lay = service_cmd.Layout(home)
        text = text.replace(str(xd), str(lay.xd))
        (home / ".local/bin/crewhub").write_text(text)
        said: list[str] = []
        run = Recorder()
        run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
        deps = deps_for(home, run, out=said.append)
        source = release_dir(tmp_path)
        argv = ["service", "install", "--release-dir", str(source)]
        assert service_cmd.main(argv, deps) == 0
        now = (home / ".local/bin/crewhub").read_text()
        assert (now == service_cmd.wrapper_body(lay.xd, lay.xs, lay.xc)) is replaced
        assert replaced or (now == text and any("belongs to something else" in t for t in said))


def test_a_rollback_never_touches_what_it_did_not_create(tmp_path: Path) -> None:
    source = release_dir(tmp_path)
    args = ["service", "install", "--release-dir", str(source)]
    # a pre-existing release folder (no manifest, not made by this run): refused, untouched
    home = tmp_path / "home"
    home.mkdir()
    run = Recorder()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    mine = home / ".local/share/crewhub-loops/releases/v1"
    mine.mkdir(parents=True)
    (mine / "keep").write_text("mine")
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (mine / "keep").read_text() == "mine"
    # a pre-existing DANGLING link where the plugin key goes (lstat says it is there, exists() says it is not): refused, the link is untouched, and what
    # this run had made before it is taken away again
    home2 = tmp_path / "home2"
    secrets_dir = home2 / ".config/crewhub-loops/secrets"
    secrets_dir.mkdir(parents=True, mode=0o700)
    os.symlink(tmp_path / "nowhere", secrets_dir / "plugin-secrets.key")
    assert service_cmd.main(args, deps_for(home2, run)) == 6
    assert (
        os.readlink(secrets_dir / "plugin-secrets.key") == str(tmp_path / "nowhere")
        and not (secrets_dir / "plugin-secrets.key").exists()
    )
    assert (
        not (home2 / ".local/share/crewhub-loops/releases").exists()
        and not (home2 / ".config/systemd").exists()
    )
    assert not (home2 / ".local/state/crewhub-loops/state").exists()
    # the same for the marker, a folder and the pointer: a dangling link / a file in the way is refused, nothing of it is touched
    home3 = tmp_path / "home3"
    state = home3 / ".local/state/crewhub-loops/state"
    state.mkdir(parents=True, mode=0o700)
    os.symlink(tmp_path / "nowhere2", state / ".owner-lock-v1")
    assert service_cmd.main(args, deps_for(home3, run)) == 6
    assert os.readlink(state / ".owner-lock-v1") == str(tmp_path / "nowhere2")
    # the rollback helper itself: nothing is registered before this run's own exclusive create succeeded, and a link/folder in the way is refused
    box = tmp_path / "box"
    box.mkdir()
    os.symlink(tmp_path / "gone", box / "dangling")
    (box / "plain").write_text("mine")
    undo = service_cmd.Undo(box)
    with pytest.raises(FileExistsError):
        undo.create(box / "dangling", b"x", 0o600)
    with pytest.raises(service_cmd.Refused):
        undo.write(box / "dangling", b"x", 0o600)
    with pytest.raises(service_cmd.Refused):
        undo.mkdir(box / "dangling")
    with pytest.raises(service_cmd.Refused):
        undo.link(box / "plain", "somewhere")
    with pytest.raises(FileExistsError):
        undo.make_tree(box / "plain")
    assert undo.steps == []
    undo.rollback()
    assert (
        os.readlink(box / "dangling") == str(tmp_path / "gone")
        and (box / "plain").read_text() == "mine"
    )
    home4 = tmp_path / "home4"
    (home4 / ".local/share").mkdir(parents=True)
    os.symlink(tmp_path / "nowhere3", home4 / ".local/share/crewhub-loops")  # XD itself is a link
    assert service_cmd.main(args, deps_for(home4, run)) == 6
    assert os.readlink(home4 / ".local/share/crewhub-loops") == str(tmp_path / "nowhere3")


def test_a_rollback_that_cannot_stop_what_it_started_deletes_nothing(tmp_path: Path) -> None:
    home, run = tmp_path / "home", Recorder()
    home.mkdir()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.when_has("disable", "--now", code=1)
    assert (
        service_cmd.main(
            ["service", "install", "--release-dir", str(release_dir(tmp_path))], deps_for(home, run)
        )
        == 6
    )
    lay = service_cmd.Layout(home)
    assert (
        (lay.xd / "bin" / "crewhub-launch").is_file()
        and (lay.units / "crewhub.service").is_file()
        and (lay.xd / "releases" / "v1").is_dir()
    )


class _Scripted(Recorder):
    """The recorder, plus scripted `systemctl` verbs (CL-763): `act(verb..., do=f)` calls f(argv, nth) on the nth call (1-based) of that verb; f raises
    (a timeout, a missing program), or returns an exit code, or returns None for the recorder's own answer. Nothing is started."""

    def __init__(self) -> None:
        super().__init__()
        self.acts: list[tuple[list[str], Callable[[list[str], int], int | None]]] = []
        self.seen: dict[str, int] = {}

    def act(self, *verb: str, do: Callable[[list[str], int], int | None]) -> None:
        self.acts.append((list(verb), do))

    def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        for verb, do in self.acts:
            if argv[0].endswith("systemctl") and argv[2 : 2 + len(verb)] == verb:
                key = " ".join(verb)
                self.seen[key] = self.seen.get(key, 0) + 1
                self.calls.append(list(argv))
                code = do(argv, self.seen[key])
                if code is not None:
                    return subprocess.CompletedProcess(argv, code, "", "")
                self.calls.pop()
        return super().__call__(argv, **kw)


def _timeout(argv: list[str], _nth: int) -> int | None:
    raise subprocess.TimeoutExpired(argv, 120)


def _missing(_argv: list[str], _nth: int) -> int | None:
    raise FileNotFoundError(2, "No such file or directory")


def _server_wrote(
    home: Path, then: Callable[[list[str], int], int | None]
) -> Callable[[list[str], int], int | None]:
    """What a started server makes before the call returns: its database and its owner lock in the state folder this install made."""

    def do(argv: list[str], nth: int) -> int | None:
        state = home / ".local/state/crewhub-loops/state"
        (state / "crewhub.db").write_bytes(b"x")
        (state / ".owner.lock").write_bytes(b"")
        return then(argv, nth)

    return do


def _install_world(tmp_path: Path) -> tuple[Path, _Scripted, list[str]]:
    home, run = tmp_path / "home", _Scripted()
    home.mkdir()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    return home, run, ["service", "install", "--release-dir", str(release_dir(tmp_path))]


def _tree_is_gone(home: Path) -> bool:
    lay = service_cmd.Layout(home)
    return (
        not (lay.units / "crewhub.service").exists()
        and not (home / ".local/bin/crewhub").exists()
        and not (lay.xc / "service.json").exists()
        and not (lay.xd / "releases" / "v1").exists()
    )


def _tree_is_there(home: Path) -> bool:
    lay = service_cmd.Layout(home)
    return (
        (lay.xd / "bin" / "crewhub-launch").is_file()
        and (lay.units / "crewhub.service").is_file()
        and (lay.xd / "releases" / "v1").is_dir()
    )


def test_an_install_whose_rollback_disable_passes_its_limit_deletes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.act("disable", "--now", do=_timeout)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err
    assert (
        "and `systemctl` did not answer within 120 seconds: nothing was deleted. Left in place and possibly running:"
        in said
        and "TimeoutExpired" not in said
    )
    assert _tree_is_there(home)


def test_an_install_whose_rollback_cannot_run_the_unit_manager_deletes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.act("disable", "--now", do=_missing)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err
    assert (
        "and the unit manager could not be run (No such file or directory): nothing was deleted. Left in place and possibly running:"
        in said
    )
    assert _tree_is_there(home)


def test_an_install_whose_rollback_cannot_stop_a_job_a_timer_started_deletes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.when("stop", "crewhub-backup.service", "crewhub-team-probe.service", code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err
    assert (
        "and systemd could not stop and disable the service: nothing was deleted. Left in place and possibly running:"
        in said
    )
    assert _tree_is_there(home)


def test_an_install_with_leftovers_and_a_failed_last_reload_says_both(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.act("enable", "--now", do=_server_wrote(home, lambda _a, _n: 1))
    run.act("daemon-reload", do=lambda argv, nth: _timeout(argv, nth) if nth == 2 else None)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err.splitlines()
    assert (
        said[0] == "crewhub: systemctl --user enable failed: ['no message']"
        and said[-1]
        == "the unit manager did not confirm its reload: run `systemctl --user daemon-reload`"
    )
    assert (
        f"  the server's data: {home / '.local/state/crewhub-loops/state'} (new, 2 entries, 2 not listed here)"
        in said
    )


def _left_in_place(said: str, home: Path) -> bool:
    """The left-in-place road reads the disk too: the program, the command and the units are named by kind (nothing was deleted)."""
    lay = service_cmd.Layout(home)
    return (
        "nothing was deleted. Left in place and possibly running:" in said
        and f"  the program: {lay.xd} (new" in said
        and f"  the `crewhub` command: {home / '.local/bin/crewhub'} (new)" in said
        and f"  a unit file: {lay.units / 'crewhub.service'} (new)" in said
    )


def test_an_install_whose_rollback_cannot_find_the_unit_manager_deletes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, run, args = _install_world(tmp_path)
    gone = {"now": False}

    def refused(_a: list[str], _n: int) -> int:
        gone["now"] = True  # from here on the tool lookup finds nothing
        return 1

    def lookup(candidates: tuple[str, ...], what: str) -> str:
        if gone["now"]:
            raise service_cmd.Refused(f"{what} was not found in its usual place")
        return candidates[0]

    monkeypatch.setattr(service_cmd, "_tool", lookup)
    run.act("enable", "--now", do=refused)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err
    assert (
        "and systemctl was not found in its usual place: nothing was deleted." in said
        and _left_in_place(said, home)
        and _tree_is_there(home)
    )


@pytest.mark.parametrize("fault", [_timeout, _missing])
def test_an_install_whose_second_stop_call_fails_deletes_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fault: Callable[[list[str], int], int | None],
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.act("stop", "crewhub-backup.service", do=fault)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err
    assert _left_in_place(said, home) and _tree_is_there(home)


def test_an_install_that_cannot_read_a_folder_before_it_starts_refuses_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"
    xs.mkdir(parents=True, mode=0o700)
    xs.chmod(0)
    try:
        assert service_cmd.main(args, deps_for(home, run)) == 6
    finally:
        xs.chmod(0o700)
    assert (
        capsys.readouterr().err
        == f"crewhub: the install cannot read {xs} (Permission denied): nothing was touched\n"
    )
    assert (
        not (home / ".local/share").exists()
        and not (home / ".config").exists()
        and all(call[0] not in ("daemon-reload", "enable") for call in run.systemctl())
    )


def test_an_install_whose_second_reading_cannot_read_a_folder_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    backup = home / ".local/state/crewhub-loops/backup"

    def locked(_argv: list[str], _nth: int) -> int:
        (backup / "made-by-a-job").write_text("x")
        backup.chmod(0)  # the second reading cannot list it
        return 1

    run.act("enable", "--now", do=locked)
    try:
        assert service_cmd.main(args, deps_for(home, run)) == 6
    finally:
        backup.chmod(0o700)
    assert (
        f"  the server's data: {backup} (could not be read now: Permission denied)"
        in capsys.readouterr().err.splitlines()
    )


def test_an_install_left_in_place_names_everything_present_also_what_was_there_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    state = home / ".local/state/crewhub-loops/state"
    state.mkdir(parents=True, mode=0o700)  # there before and unchanged: still named
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.when_has("disable", "--now", code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err
    assert (
        _left_in_place(said, home)
        and f"  the server's data: {state} (there before; 1 new entry)" in said
    )


def test_an_install_refuses_an_unreadable_folder_before_it_turns_on_lingering(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("show-user", "tester", "-p", "Linger", "--value", out="no\n")
    xs = home / ".local/state/crewhub-loops"
    xs.mkdir(parents=True, mode=0o700)
    xs.chmod(0)
    try:
        assert service_cmd.main(args, deps_for(home, run)) == 6
    finally:
        xs.chmod(0o700)
    assert "nothing was touched" in capsys.readouterr().err and not any(
        "enable-linger" in call for call in run.calls
    )


@pytest.mark.parametrize("fault", ["missing", "lookup"])
def test_an_install_whose_last_reload_cannot_run_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Coverage of a cell closed in round 2: the last reload's operating-system error and its tool not found."""
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    if fault == "missing":
        run.act("daemon-reload", do=lambda argv, nth: _missing(argv, nth) if nth == 2 else None)
    else:
        seen = {"n": 0}
        real = service_cmd.systemctl

        def lookup_fails_on_the_last_reload(deps: object, *a: str, **k: bool) -> object:
            if a == ("daemon-reload",):
                seen["n"] += 1
                if seen["n"] == 2:
                    raise service_cmd.Refused("systemctl was not found in its usual place")
            return real(deps, *a, **k)  # type: ignore[arg-type]

        monkeypatch.setattr(service_cmd, "systemctl", lookup_fails_on_the_last_reload)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (
        capsys.readouterr().err.splitlines()[-1]
        == "the unit manager did not confirm its reload: run `systemctl --user daemon-reload`"
    )


# CL-763: the frame every failure road prints after the first change: whole lines
_HEAD = "what is on this machine now, read by name (the folders' direct entries, whether each file exists; contents are not read), against before this install began:"
_NO_COMMAND = (
    "`crewhub service uninstall` shows what a record on this machine lets it remove, or refuses (a dry run unless you type the install id at a terminal; it keeps the data and the key unless you add --purge-data, and even then it leaves the uploads and the backups);"
    " what is marked new appeared during this install: a file marked new can be removed, a folder marked new only when it is empty (after you remove a unit file, run `systemctl --user daemon-reload`);"
    " everything marked as there before was on this machine before this install: leave it"
)
_STOP = "stop it with `systemctl --user disable --now` on those units"
_LINGER_BEFORE = "lingering for your account: it was on before this install"
_RELOAD = "the unit manager did not confirm its reload: run `systemctl --user daemon-reload`"
_ASKED = "services of this install were asked to start and may have run for a moment; they may have written into what was already there under the state tree: "
_TIMEOUT = "crewhub: the install stopped: `systemctl` did not answer within 120 seconds"
_REFUSED = "crewhub: systemctl --user enable failed: ['no message']"


def _nothing_new(home: Path) -> str:
    lay = service_cmd.Layout(home)
    own, other = service_cmd.reading_folders(lay, lay.names, home / ".local/bin/crewhub")
    count = len(own) + len(other) + 1 + len(lay.names.units)
    return f"the reading by name shows nothing new: it read {count} paths: this install's folders and their parents, the units folder, its unit files and the `crewhub` command; the cache of uv (the dependency tool) under {home / '.cache'} is not read"


def test_an_install_whose_enable_passes_its_limit_lists_and_removes_every_folder_it_made(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.act("enable", "--now", do=_timeout)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _TIMEOUT,
        _HEAD,
        _nothing_new(home),
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]
    # the stop names the timers' two services too, before anything is deleted; then systemd is reloaded
    assert run.systemctl()[-3:] == [
        ["disable", "--now", *service_cmd.ENABLE],
        ["stop", "crewhub-backup.service", "crewhub-team-probe.service"],
        ["daemon-reload"],
    ]
    assert (
        list(home.iterdir()) == []
    )  # a first install on a new machine: the parent folders it created (~/.local, ~/.config, ...) are gone too


def test_an_install_whose_enable_passes_its_limit_after_the_server_wrote_lists_what_is_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.act("enable", "--now", do=_server_wrote(home, _timeout))
    assert service_cmd.main(args, deps_for(home, run)) == 6
    xs = home / ".local/state/crewhub-loops"
    assert capsys.readouterr().err.splitlines() == [
        _TIMEOUT,
        _HEAD,
        f"  the server's data: {xs} (new, 1 entry)",
        f"  the server's data: {xs / 'state'} (new, 2 entries, 2 not listed here)",
        f"  a parent folder: {home / '.local'} (new, 1 entry)",
        f"  a parent folder: {home / '.local/state'} (new, 1 entry)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]
    assert (xs / "state" / "crewhub.db").is_file() and _tree_is_gone(home)


def test_an_install_whose_enable_is_refused_after_the_server_wrote_keeps_its_line_and_lists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.act("enable", "--now", do=_server_wrote(home, lambda _a, _n: 1))
    assert service_cmd.main(args, deps_for(home, run)) == 6
    xs = home / ".local/state/crewhub-loops"
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,  # main's line, unchanged
        _HEAD,
        f"  the server's data: {xs} (new, 1 entry)",
        f"  the server's data: {xs / 'state'} (new, 2 entries, 2 not listed here)",
        f"  a parent folder: {home / '.local'} (new, 1 entry)",
        f"  a parent folder: {home / '.local/state'} (new, 1 entry)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]


def test_an_install_that_fails_while_writing_lists_a_folder_it_could_not_remove(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"

    def stage(_s: Path, dest: Path, _u: str) -> None:
        (xs / "backup" / "kept").write_text(
            "x"
        )  # a file nobody registered, in a folder this install made: the folder cannot be removed
        raise OSError("disk full")

    assert service_cmd.main(args, deps_for(home, run, stage=stage)) == 6
    assert capsys.readouterr().err.splitlines() == [
        "crewhub: the install stopped (OSError)",
        _HEAD,
        f"  the server's data: {xs} (new, 1 entry)",
        f"  the server's data: {xs / 'backup'} (new, 1 entry, 1 not listed here)",
        f"  a parent folder: {home / '.local'} (new, 1 entry)",
        f"  a parent folder: {home / '.local/state'} (new, 1 entry)",
        _NO_COMMAND,
        _LINGER_BEFORE,
    ]  # nothing was asked to start: no line about it


@pytest.mark.parametrize("answer", ["timeout", "no"])
def test_an_install_whose_last_reload_is_not_confirmed_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], answer: str
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.act(
        "daemon-reload",
        do=lambda argv, nth: (
            (_timeout(argv, nth) if answer == "timeout" else 1) if nth == 2 else None
        ),
    )
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        _nothing_new(home),
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
        _RELOAD,
    ]


def test_an_install_lists_what_the_server_wrote_in_a_state_folder_that_was_there_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"
    (xs / "state").mkdir(parents=True, mode=0o700)
    (xs / "state" / "older.db").write_bytes(b"an older install's data")
    run.act("enable", "--now", do=_server_wrote(home, lambda _a, _n: 1))
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        f"  the server's data: {xs} (there before)",
        f"  the server's data: {xs / 'state'} (there before; 2 new entries)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + f"{xs}, {xs / 'state'}",
    ]
    assert (xs / "state" / "older.db").is_file()


def test_an_install_whose_deletion_helper_raises_after_removing_lists_what_the_disk_says(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, run, args = _install_world(tmp_path)
    run.act("enable", "--now", do=_timeout)
    real = service_cmd.service_fs.unlink_hashed

    def removes_then_raises(*a: object, **k: object) -> object:
        real(*a, **k)  # type: ignore[arg-type]
        raise OSError("close failed")  # the file IS gone; only the helper's last step failed

    monkeypatch.setattr(service_cmd.service_fs, "unlink_hashed", removes_then_raises)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _TIMEOUT,
        _HEAD,
        _nothing_new(home),
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]


def test_an_install_with_names_as_before_still_lists_and_says_started_services_may_have_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"
    (xs / "state").mkdir(parents=True, mode=0o700)
    (xs / "state" / "crewhub.db").write_bytes(
        b"an older install's data"
    )  # same names after: contents are not read, and not claimed
    run.act("enable", "--now", do=_timeout)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _TIMEOUT,
        _HEAD,
        f"  the server's data: {xs} (there before)",
        f"  the server's data: {xs / 'state'} (there before)",
        _nothing_new(home),
        _LINGER_BEFORE,
        _ASKED + f"{xs}, {xs / 'state'}",
    ]


def _restore_fails(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    real, calls = service_cmd._write_replace, {"n": 0}

    def write(path: Path, data: bytes, mode: int) -> None:
        if path == target:
            calls["n"] += 1
            if (
                calls["n"] == 2
            ):  # the first call is the install's write, the second the rollback's restore
                raise OSError("disk full")
        real(path, data, mode)

    monkeypatch.setattr(service_cmd, "_write_replace", write)


def test_an_install_whose_rollback_cannot_restore_a_unit_file_names_it_as_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, run, args = _install_world(tmp_path)
    unit = service_cmd.Layout(home).units / "crewhub.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(service_cmd.UNIT_MARK + " an earlier install\n")
    _restore_fails(monkeypatch, unit)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        f"  a unit file: {unit} (there before; this install changed it and could not put it back)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]


def test_an_install_whose_rollback_cannot_restore_the_settings_file_names_it_as_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, run, args = _install_world(tmp_path)
    xc = home / ".config/crewhub-loops"
    xc.mkdir(parents=True, mode=0o700)
    (xc / "service.json").write_text(
        json.dumps(
            {
                "v": 1,
                "install_id": "0123456789abcdef0123",
                "port": 8420,
                "release": "v0+" + "b" * 40,
                "uploads_backup": False,
            }
        )
    )
    _restore_fails(monkeypatch, xc / "service.json")
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        f"  the settings: {xc} (there before)",
        f"  the settings: {xc / 'service.json'} (there before; this install changed it and could not put it back)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]


class _LingerTurnsOn(_Scripted):
    """`loginctl show-user` answers "no" first, "yes" after `enable-linger` ran: this install turned lingering on."""

    def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if argv[1:2] == ["show-user"]:
            self.calls.append(list(argv))
            on = any(c[1:2] == ["enable-linger"] for c in self.calls)
            return subprocess.CompletedProcess(argv, 0, "yes\n" if on else "no\n", "")
        return super().__call__(argv, **kw)


def test_an_install_says_it_turned_lingering_on_and_leaves_it_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run = tmp_path / "home", _LingerTurnsOn()
    home.mkdir()
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    args = ["service", "install", "--release-dir", str(release_dir(tmp_path))]
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        _nothing_new(home),
        "lingering for your account: turned on by this install; still on",
        _ASKED + "none of its folders was there before",
    ]
    assert not any("disable-linger" in c for c in run.calls)


def test_an_install_puts_back_the_mode_of_a_folder_that_was_there_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"
    xs.mkdir(parents=True, mode=0o755)
    xs.chmod(0o755)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (
        stat.S_IMODE(xs.stat().st_mode) == 0o755
    )  # the install set 0700; the rollback put the old mode back
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        f"  the server's data: {xs} (there before)",
        _nothing_new(home),
        _LINGER_BEFORE,
        _ASKED + str(xs),
    ]


def test_an_install_refuses_what_is_in_the_way_before_it_changes_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("show-user", "tester", "-p", "Linger", "--value", out="no\n")
    secrets_dir = home / ".config/crewhub-loops/secrets"
    secrets_dir.mkdir(parents=True)
    os.symlink(tmp_path / "elsewhere", secrets_dir / "plugin-secrets.key")
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (
        capsys.readouterr().err
        == "crewhub: plugin-secrets.key exists and is not a plain file (a link is in the way): move it away, nothing was touched\n"
    )
    assert (
        not any("enable-linger" in c for c in run.calls) and not (home / ".local").exists()
    )  # main's words, now true: no lingering, no folder


def test_an_install_whose_enable_cannot_even_be_run_does_not_say_services_were_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"
    (xs / "state").mkdir(parents=True, mode=0o700)
    run.act("enable", "--now", do=_missing)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        "crewhub: the install stopped (FileNotFoundError)",
        _HEAD,
        f"  the server's data: {xs} (there before)",
        f"  the server's data: {xs / 'state'} (there before)",
        _nothing_new(home),
        _LINGER_BEFORE,
    ]  # no line about services asked to start: the enable call could not even run


def test_an_install_left_in_place_says_the_stop_before_any_word_about_removing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("enable", "--now", *service_cmd.ENABLE, code=1)
    run.when_has("disable", "--now", code=1)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    said = capsys.readouterr().err.splitlines()
    assert said[-4:] == [
        _STOP,
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]


def test_an_install_names_a_parent_it_made_that_another_program_filled(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)

    def another_program(_argv: list[str], _nth: int) -> int:
        (
            home / ".config" / "another-program"
        ).mkdir()  # not this install's: the folder it sits in must be left
        return 1

    run.act("enable", "--now", do=another_program)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        f"  a parent folder: {home / '.config'} (new, 1 entry, 1 not listed here)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]


def test_an_install_on_wsl_without_a_task_to_write_ignores_what_is_at_that_path(
    tmp_path: Path,
) -> None:
    home, run = tmp_path / "home", Recorder()
    home.mkdir()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    conf = tmp_path / "wsl.conf"
    conf.write_text("[boot]\nsystemd=true\n")
    (home / ".config/crewhub-loops" / service_cmd.WSL_KEEPALIVE_XML).mkdir(
        parents=True
    )  # main never looked at it when it writes no task
    args = ["service", "install", "--release-dir", str(release_dir(tmp_path))]
    assert (
        service_cmd.main(args, deps_for(home, run, is_wsl=True, wsl_conf=conf, distro="Ubuntu"))
        == 0
    )  # the release carries no task template: as on main


def test_an_install_over_an_earlier_record_never_says_whose_record_it_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xc = home / ".config/crewhub-loops"
    xc.mkdir(parents=True, mode=0o700)
    (xc / "service.json").write_text(
        json.dumps(
            {
                "v": 1,
                "install_id": "0123456789abcdef0123",
                "port": 8420,
                "release": "v0+" + "b" * 40,
                "uploads_backup": False,
            }
        )
    )
    (xc / "install-inventory.json").write_text(
        json.dumps(
            {"v": 1, "install_id": "0123456789abcdef0123", "dirs": [], "releases": {}, "files": []}
        )
    )
    run.act("enable", "--now", do=_server_wrote(home, lambda _a, _n: 1))
    assert service_cmd.main(args, deps_for(home, run)) == 6
    xs = home / ".local/state/crewhub-loops"
    said = capsys.readouterr().err.splitlines()
    assert said == [
        _REFUSED,
        _HEAD,
        f"  the settings: {xc} (there before)",
        f"  the server's data: {xs} (new, 1 entry)",
        f"  the server's data: {xs / 'state'} (new, 2 entries, 2 not listed here)",
        f"  a parent folder: {home / '.local'} (new, 1 entry)",
        f"  a parent folder: {home / '.local/state'} (new, 1 entry)",
        _NO_COMMAND,
        _LINGER_BEFORE,
        _ASKED + "none of its folders was there before",
    ]
    assert not any(
        "this install's record" in line for line in said
    )  # the earlier install's record was put back: the line never says whose it is


def test_an_install_leaves_a_parent_whose_listed_folder_holds_another_programs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)

    def another_program(_argv: list[str], _nth: int) -> int:
        (home / ".config" / "systemd" / "another-program").mkdir()
        return 1

    run.act("enable", "--now", do=another_program)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (
        capsys.readouterr().err.splitlines()
        == [
            _REFUSED,
            _HEAD,
            f"  a parent folder: {home / '.config'} (new, 1 entry)",  # its only entry is a listed folder: not empty, so by the line below it stays
            f"  a parent folder: {home / '.config/systemd'} (new, 1 entry, 1 not listed here)",
            _NO_COMMAND,
            _LINGER_BEFORE,
            _ASKED + "none of its folders was there before",
        ]
    )


def test_an_in_the_way_file_wins_over_a_later_staging_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    (home / ".local/share/crewhub-loops/bin/crewhub-launch").mkdir(parents=True)

    def stage(_s: Path, _d: Path, _u: str) -> None:
        raise OSError("disk full")

    assert service_cmd.main(args, deps_for(home, run, stage=stage)) == 6
    assert (
        capsys.readouterr().err
        == "crewhub: crewhub-launch exists and is not a plain file (a link or a folder is in the way): move it away, nothing was touched\n"
    )


def test_an_unreadable_folder_wins_over_a_refused_lingering(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    run.when("show-user", "tester", "-p", "Linger", "--value", out="no\n")
    run.when("enable-linger", "tester", code=1)
    xs = home / ".local/state/crewhub-loops"
    xs.mkdir(parents=True, mode=0o700)
    xs.chmod(0)
    try:
        assert service_cmd.main(args, deps_for(home, run)) == 6
    finally:
        xs.chmod(0o700)
    assert (
        capsys.readouterr().err
        == f"crewhub: the install cannot read {xs} (Permission denied): nothing was touched\n"
    )
    assert not any("enable-linger" in c for c in run.calls)


def test_a_file_where_a_parent_of_the_units_folder_goes_is_refused_before_any_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    (home / ".config").mkdir()
    (home / ".config/systemd").write_text("not a folder")
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (
        capsys.readouterr().err
        == f"crewhub: the install cannot read {home / '.config/systemd/user'} (Not a directory): nothing was touched\n"
    )


def test_an_install_gives_no_removal_advice_for_a_folder_that_was_there_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    xs = home / ".local/state/crewhub-loops"
    (xs / "state").mkdir(parents=True, mode=0o700)
    (xs / "state" / "crewhub.db").write_bytes(b"an older install's database")

    def wal(_argv: list[str], _nth: int) -> int:
        (xs / "state" / "crewhub.db-wal").write_bytes(
            b"its write-ahead log"
        )  # one new entry in a folder that was there before
        return 1

    run.act("enable", "--now", do=wal)
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert capsys.readouterr().err.splitlines() == [
        _REFUSED,
        _HEAD,
        f"  the server's data: {xs} (there before)",
        f"  the server's data: {xs / 'state'} (there before; 1 new entry)",
        _NO_COMMAND,  # it says: everything marked as there before ... leave it
        _LINGER_BEFORE,
        _ASKED + f"{xs}, {xs / 'state'}",
    ]


def test_a_file_where_the_units_folder_goes_is_refused_before_any_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, args = _install_world(tmp_path)
    units = service_cmd.Layout(home).units
    units.parent.mkdir(parents=True)
    units.write_text(
        "not a folder"
    )  # main stopped inside its writes with FileExistsError; exit 6 then and now
    assert service_cmd.main(args, deps_for(home, run)) == 6
    assert (
        capsys.readouterr().err
        == f"crewhub: the install cannot read {units / 'crewhub.service'} (Not a directory): nothing was touched\n"
    )
    assert not (home / ".local").exists()


def test_a_first_install_gives_the_units_folder_and_the_command_folder_mains_mode(
    tmp_path: Path,
) -> None:
    home, _run, _deps, lay, _manifest = install(tmp_path)
    reference = tmp_path / "made-like-main"
    reference.mkdir()  # what main's mkdir(parents=True) gave: the process default under its umask
    want = stat.S_IMODE(reference.stat().st_mode)
    assert (
        stat.S_IMODE(lay.units.stat().st_mode) == want
        and stat.S_IMODE((home / ".local/bin").stat().st_mode) == want
    )


def test_status_asks_systemd_for_the_backup_units_result(tmp_path: Path) -> None:
    home, run, _deps, lay, manifest = install(tmp_path)
    run.when("is-active", service_cmd.SERVER, out="active\n")
    run.when(
        "is-failed", "crewhub-backup.service", out="failed\n"
    )  # the record could not be written (disk full) but the unit failed
    shown: list[str] = []
    good = {"ok": True, "installId": manifest["install_id"], "releaseId": manifest["release"]}
    assert (
        service_cmd.main(
            ["service", "status"], deps_for(home, run, health=lambda _p: good, out=shown.append)
        )
        == 1
    )
    assert any("backup failed" in line and "systemd" in line for line in shown)


def test_install_starts_the_lane_watch_and_status_tells_an_older_install_it_is_not_installed(
    tmp_path: Path,
) -> None:
    """CL-776: a new install writes, enables and starts the lane watch with the other jobs. On an install made before it (no lane-watch unit), `status` says
    `crewhub-lane-watch: not installed`, asks systemd nothing about it and stays green; an installed lane watch that has failed makes it red."""
    home, run, _deps, lay, manifest = install(tmp_path)
    unit = "crewhub-lane-watch.service"
    assert unit in service_cmd.JOBS and ["enable", "--now", *service_cmd.ENABLE] in run.systemctl()
    assert (lay.units / unit).read_text().startswith(service_cmd.UNIT_MARK)
    good = {"ok": True, "installId": manifest["install_id"], "releaseId": manifest["release"]}
    run.when("is-active", service_cmd.SERVER, out="active\n")
    run.when("is-active", unit, out="failed\n")
    shown: list[str] = []
    assert (
        service_cmd.main(
            ["service", "status"], deps_for(home, run, health=lambda _p: good, out=shown.append)
        )
        == 1
    )
    assert "crewhub-lane-watch: failed" in shown and any(
        f"{unit} has failed" in line for line in shown
    )
    (lay.units / unit).unlink()  # an install made before CL-776
    run.calls.clear()
    shown.clear()
    assert (
        service_cmd.main(
            ["service", "status"], deps_for(home, run, health=lambda _p: good, out=shown.append)
        )
        == 0
    )
    assert (
        "crewhub-lane-watch: not installed (an install from before CL-776; the next `crewhub service update` adds it)"
        in shown
    )
    assert not [c for c in run.systemctl() if unit in c], (
        "nothing is asked about a unit the install does not have"
    )
    (lay.units / unit).write_bytes(
        b"\xff\xfe not text"
    )  # a unit file that cannot be decoded: status still prints, never raises
    shown.clear()
    assert (
        service_cmd.main(
            ["service", "status"], deps_for(home, run, health=lambda _p: good, out=shown.append)
        )
        == 0
    )
    assert (
        "crewhub-lane-watch: not installed (an install from before CL-776; the next `crewhub service update` adds it)"
        in shown
    )
    for verb in (
        "stop",
        "start",
    ):  # Sol r1 on #1703: the same damaged file never stops start or stop; it is named once and left alone
        run.calls.clear()
        shown.clear()
        assert (
            service_cmd.main(
                ["service", verb], deps_for(home, run, health=lambda _p: good, out=shown.append)
            )
            == 0
        ), verb
        assert [line for line in shown if unit in line and "cannot be read" in line] == [
            f"the unit file {unit} cannot be read as text: it is not this install's, so it is left alone"
        ], verb
        assert not [c for c in run.systemctl() if unit in c], verb
        assert [c for c in run.systemctl() if c[:1] == [verb]], verb


def make_db(path: Path, version: int = 5) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.execute("CREATE TABLE principals (id TEXT, created_at TEXT)")
    conn.execute("INSERT INTO principals VALUES ('system', '2019-12-31T08:00:00.000Z')")
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    conn.close()


def test_daily_backup_in_prods_manual_shape_and_the_uploads_copy(tmp_path: Path) -> None:
    xs = tmp_path / "xs"
    make_db(xs / "state" / "crewhub.db")
    (xs / "uploads").mkdir()
    (xs / "uploads" / "a.txt").write_text("hello")
    (xs / "backup").mkdir(mode=0o700)
    (
        xs / "backup" / "state-20200101-000000-manual-pre-abcdef0"
    ).mkdir()  # a production snapshot: never touched
    folder, schema = service_backup.make_daily(xs, now=1_700_000_000)
    assert (
        schema == 5
        and folder.name == "state-20231114-221320-daily"
        and folder.stat().st_mode & 0o777 == 0o700
    )
    assert (
        sorted(p.name for p in folder.iterdir()) == ["SHA256SUMS", "crewhub.db"]
        and (folder / "crewhub.db").stat().st_mode & 0o777 == 0o600
    )
    assert (
        (folder / "SHA256SUMS").read_text().strip()
        == f"{hashlib.sha256((folder / 'crewhub.db').read_bytes()).hexdigest()}  crewhub.db"
    )
    for n in range(1, 9):
        service_backup.make_daily(xs, now=1_700_000_000 + n * 86400)
    removed = service_backup.prune_daily(xs / "backup")
    names = sorted(p.name for p in (xs / "backup").iterdir() if p.name.endswith("-daily"))
    assert (
        len(names) == 7
        and len(removed) == 2
        and (xs / "backup" / "state-20200101-000000-manual-pre-abcdef0").is_dir()
    )
    # the uploads copy (flag ON): a new archive, then NONE while the listing is the same, a new one when it changes, never below twice the space, the newest 3 kept
    first = service_backup.make_uploads(xs, now=1_700_000_000)
    assert (
        first is not None
        and first.name == "uploads-20231114-221320.tar"
        and (xs / "backup" / (first.name + ".sha256")).read_text().endswith(f"  {first.name}\n")
    )
    assert service_backup.make_uploads(xs, now=1_700_000_100) is None
    for n in range(1, 5):
        (xs / "uploads" / f"b{n}.txt").write_text("x" * n)
        assert service_backup.make_uploads(xs, now=1_700_000_100 + n * 1000) is not None
    assert len(service_backup.prune_uploads(xs / "backup")) == 2
    assert (
        len(
            [
                n
                for n in os.listdir(xs / "backup")
                if n.startswith("uploads-") and n.endswith(".tar")
            ]
        )
        == 3
    )
    (xs / "uploads" / "c.txt").write_text("y")
    with pytest.raises(service_backup.BackupFailed, match="twice"):
        service_backup.make_uploads(xs, now=1_700_999_999, free_bytes=1)


@pytest.mark.parametrize(("choice", "daily"), [("once", False), ("on", True), (None, False)])
def test_a_backup_by_hand_says_when_the_uploads_are_not_in_it(
    tmp_path: Path, choice: str | None, daily: bool
) -> None:
    home, run, _deps, lay, _manifest = install(tmp_path)
    shown: list[str] = []
    given = ["--uploads-backup", choice] if choice else []
    deps = deps_for(home, run, out=shown.append)
    assert service_cmd.main(["service", "backup", *given], deps) == 0
    called = [c for c in run.calls if c[2:3] == [str(lay.xd / "bin/crewhub-backup")]][-1][3:]
    assert called == ["--by-hand", *(["--uploads-once"] if choice == "once" else [])]
    assert json.loads((lay.xc / "service.json").read_text())["uploads_backup"] is daily
    said = [line for line in shown if "NOT in this backup" in line]
    assert len(said) == (choice is None)
    assert not said or "--uploads-backup once" in said[0]


def test_status_says_how_old_the_last_copy_of_the_uploads_is(tmp_path: Path) -> None:
    home, run, _deps, lay, _manifest = install(tmp_path)
    make_db(lay.xs / "state" / "crewhub.db")  # of the last day of 2019
    (lay.xs / "backup" / "uploads-20191201-023000.tar").write_text("")  # of another database

    def said() -> str:
        shown: list[str] = []
        service_cmd.main(["service", "status"], deps_for(home, run, out=shown.append))
        return next(line for line in shown if line.startswith("uploads:"))

    assert "there is no copy of them." in said()
    (lay.xs / "backup" / "uploads-20200101-023000.tar").write_text("")
    assert "the last copy of them is uploads-20200101-023000.tar, " in said() and " d old" in said()
    (lay.xs / "state" / "crewhub.db").write_bytes(b"not a database")
    assert "it is not known whether there is a copy of them." in said()


def test_the_uploads_are_copied_once_without_the_daily_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch, count=0)
    manifest = tmp_path / ".config" / "crewhub-loops" / "service.json"
    manifest.write_text('{"uploads_backup": false}')
    (xs / "uploads").mkdir()
    (xs / "uploads" / "a.txt").write_text("hello")
    assert daily.run(str(tmp_path)) == 0 and names()[1] == 0
    assert daily.run(str(tmp_path), uploads_once=True) == 0 and names()[1] == 1
    capsys.readouterr()
    assert daily.run(str(tmp_path), uploads_once=True) == 0 and names()[1] == 1
    kept = next(n for n in os.listdir(xs / "backup") if re.fullmatch(r"uploads-.*\.tar", n))
    assert f"unchanged since the last copy, {kept}" in capsys.readouterr().out
    assert daily.run(str(tmp_path)) == 0 and names()[1] == 1
    assert manifest.read_text() == '{"uploads_backup": false}'


def test_the_daily_script_records_every_failure(tmp_path: Path) -> None:
    daily = load("crewhub_backup")
    home = tmp_path / "home"
    xs = home / ".local" / "state" / "crewhub-loops"
    (xs / "backup").mkdir(parents=True, mode=0o700)
    (home / ".config" / "crewhub-loops").mkdir(parents=True)
    (home / ".config" / "crewhub-loops" / "service.json").write_text(
        json.dumps({"uploads_backup": True})
    )
    assert (
        daily.run(str(home)) == 1 and service_backup.read_last(xs / "backup")["ok"] is False
    )  # no database
    (xs / "state").mkdir()
    (xs / "state" / "crewhub.db").write_bytes(
        b"this is not a database" * 100
    )  # a SQLite error, not ours: recorded, not a crash
    assert daily.run(str(home)) == 1 and service_backup.read_last(xs / "backup")["ok"] is False
    (xs / "state" / "crewhub.db").unlink()
    make_db(xs / "state" / "crewhub.db", 7)
    assert daily.run(str(home)) == 0
    assert (
        service_backup.read_last(xs / "backup")["ok"] is True
        and service_backup.latest_daily(xs / "backup") is not None
    )


def nightly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int = 9):  # noqa: ANN201
    """CL-951: an install with `count` older daily backups and uploads archives, and a job whose lock and socket are fakes."""
    daily = load("crewhub_backup")
    xs = tmp_path / ".local" / "state" / "crewhub-loops"
    make_db(xs / "state" / "crewhub.db")
    (xs / "backup").mkdir(mode=0o700)
    (tmp_path / ".config" / "crewhub-loops").mkdir(parents=True)
    (tmp_path / ".config" / "crewhub-loops" / "service.json").write_text('{"uploads_backup": true}')
    for n in range(count):
        folder = xs / "backup" / f"state-2020010{n + 1}-023000-daily"
        folder.mkdir()
        (folder / "SHA256SUMS").write_text("older")
        shutil.copyfile(xs / "state" / "crewhub.db", folder / "crewhub.db")
        (xs / "backup" / f"uploads-2020010{n + 1}-023000.tar").write_text("")
    (xs / "backup" / "crewhub-backup-v1-20190101T000000Z.tar").write_text("")  # an update's own
    monkeypatch.setattr(daily, "hold", lambda _folder, alone=False: None)
    monkeypatch.setattr(daily, "answers", lambda _sock: True)
    nights, make = iter(range(1_700_000_000, 1_800_000_000, 86400)), service_backup.make_daily
    monkeypatch.setattr(service_backup, "make_daily", lambda xs: make(xs, now=next(nights)))

    def names() -> tuple[int, int, int]:
        found = os.listdir(xs / "backup")
        return tuple(
            sum(n.startswith(start) and not n.endswith(".sha256") for n in found)
            for start in ("state-", "uploads-", "crewhub-backup-")
        )

    return daily, xs, names


def test_the_nightly_backup_removes_nothing_while_crewhub_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch)
    monkeypatch.setattr(daily, "answers", lambda _sock: False)
    assert daily.run(str(tmp_path)) == 0 and names() == (10, 10, 1)
    assert service_backup.read_last(xs / "backup")["kept"] == 3 + 7
    monkeypatch.setattr(daily, "answers", lambda _sock: True)
    # at most two a night, so a bad week does not cost every good one at once
    assert daily.run(str(tmp_path)) == 0 and names() == (8, 8, 1)
    assert service_backup.read_last(xs / "backup")["kept"] == 1 + 5
    assert [daily.run(str(tmp_path)) for _ in range(3)] == [0] * 3 and names() == (7, 3, 1)


def test_the_nightly_backup_waits_for_a_restore_and_never_removes_during_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch)
    waited: list[float] = []

    def busy(_folder: Path, alone: bool = False) -> None:
        if not alone:
            raise daily.Busy

    def restore_ends(seconds: float) -> None:
        waited.append(seconds)
        assert names() == (9, 9, 1)  # no copy yet, nothing removed
        if len(waited) == 3:
            monkeypatch.setattr(daily, "hold", lambda _folder, alone=False: None)

    monkeypatch.setattr(daily, "hold", busy)
    assert daily.run(str(tmp_path), sleep=restore_ends) == 0 and len(waited) == 3
    # one that starts after the wait, right before the clean-up: nothing goes
    monkeypatch.setattr(daily, "hold", busy)
    before = names()
    assert daily.unless_busy(xs, lambda: pytest.fail("removed during a restore")) is None
    # one that never ends: no backup, and red
    waited.clear()
    assert daily.run(str(tmp_path), sleep=waited.append) == 1 and sum(waited) == 3600
    assert names() == before and "for an hour" in service_backup.read_last(xs / "backup")["error"]


def test_equal_copies_push_no_older_backup_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch, count=0)
    first, _ = service_backup.make_daily(xs)
    assert daily.run(str(tmp_path)) == 0 and names()[0] == 1
    last = service_backup.read_last(xs / "backup")
    assert last["name"] == first.name and last["unchanged"] is True
    (first / "crewhub.db").write_bytes(b"damaged")  # a damaged older one never replaces a good one
    third, _ = service_backup.make_daily(xs)
    assert service_backup.drop_if_same(third) is None and third.is_dir()


def test_a_clock_that_goes_back_never_costs_the_copy_just_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch, count=0)
    for n in range(1, 9):  # all newer by name than tonight's
        folder = xs / "backup" / f"state-2090010{n}-023000-daily"
        folder.mkdir()
        (folder / "SHA256SUMS").write_text("newer")
        shutil.copyfile(xs / "state" / "crewhub.db", folder / "crewhub.db")
    for n in range(1, 4):
        (xs / "backup" / f"uploads-2090010{n}-023000.tar").write_text("")
    assert daily.run(str(tmp_path)) == 0 and names()[:2] == (8, 4)
    last = service_backup.read_last(xs / "backup")
    assert (xs / "backup" / last["name"]).is_dir() and last["later"] == 7
    assert "clock" in capsys.readouterr().out


def test_a_folder_without_its_check_file_stays_and_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch, count=9)
    backup, database = xs / "backup", (xs / "state" / "crewhub.db").read_bytes()
    for n in range(1, 7):
        folder = backup / f"state-2020020{n}-023000-daily"
        folder.mkdir()
        (folder / "crewhub.db").write_bytes(database if n < 6 else database[:4096])
        if n == 1:
            (folder / "SHA256SUMS").write_text("")
    (folder / "crewhub.db-journal").write_bytes(b"x" * 100)  # what a kill during the copy leaves
    for whole in (8, 7, 7):  # these never push a good one out, and none of them goes
        assert daily.run(str(tmp_path)) == 0 and names()[0] == whole + 6
    room = 5 * len(database) + 4096 + 100
    last = service_backup.read_last(backup)
    assert last is not None and last["without_sums"] == {"n": 6, "bytes": room}
    line = service_backup.without_sums_line(last, backup)
    assert line == (
        f"6 backup folders in {backup} have no checksum file ({room / 1e6:.1f} MB): crewhub does"
        " not remove them. Look whether you still need them."
    )
    assert f"crewhub-backup: {line}\n" in capsys.readouterr().out
    for n in range(2, 7):
        shutil.rmtree(backup / f"state-2020020{n}-023000-daily")
    assert daily.run(str(tmp_path)) == 0
    said = capsys.readouterr().out
    assert f"1 backup folder in {backup} has no checksum file" in said and "remove it. Look" in said
    shutil.rmtree(backup / "state-20200201-023000-daily")
    assert daily.run(str(tmp_path)) == 0 and "checksum file" not in capsys.readouterr().out


def test_of_two_backups_at_once_the_second_does_nothing_and_a_person_hears_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    daily, xs, names = nightly(tmp_path, monkeypatch, count=2)

    def one_at_a_time(_folder: Path, alone: bool = False) -> None:
        if alone:
            raise daily.Busy

    monkeypatch.setattr(daily, "hold", one_at_a_time)
    assert daily.run(str(tmp_path)) == 0 and names()[0] == 2
    assert service_backup.read_last(xs / "backup") is None
    assert daily.run(str(tmp_path), by_hand=True) == 1 and names()[0] == 2
    assert "NO backup was made: another one is running now" in capsys.readouterr().err
    newer, _ = service_backup.make_daily(xs)
    older = newer.with_name("state-20200103-023000-daily")
    shutil.copytree(newer, older)
    assert service_backup.drop_if_same(older) is None and older.is_dir()


def test_a_crewhub_too_busy_to_answer_counts_as_in_doubt() -> None:
    daily = load("crewhub_backup")
    with tempfile.TemporaryDirectory() as short:  # a socket path must be short on a Mac
        path = Path(short) / "s"
        assert daily.answers(path) is False
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            server.listen(0)
            assert daily.answers(path) is True
            daily.ANSWER_SECONDS = 0.01
            # nobody accepts, so the queue fills up: alive, but too busy
            assert False in [daily.answers(path) for _ in range(5)]


def adopt_setup(tmp_path: Path) -> tuple[Path, Recorder, Path, list[str]]:
    home, run = tmp_path / "home", Recorder()
    state = home / ".local" / "state" / "crewhub-loops" / "state"
    make_db(state / "crewhub.db")
    state.chmod(0o700)
    return home, run, state, []


def test_adopt_proves_no_other_server_can_use_the_database(tmp_path: Path) -> None:
    home, run, state, shown = adopt_setup(tmp_path)
    # This test checks a real state directory; its owner is the runner's UID,
    # which is not necessarily the synthetic UID used by other service fakes.
    deps = deps_for(
        home,
        run,
        which=lambda name: "/fake/docker" if name == "docker" else None,
        out=shown.append,
        uid=os.getuid,
    )
    inspect_fmt = "{{.Name}}\t{{range .Mounts}}{{.Source}}\t{{end}}"
    ps = ("ps", "-a", "-q", "--no-trunc")
    run.when(*ps, out="c1\n")
    run.when_has("volume", "ls", out="")
    cases = [
        (f"/{state.parent}", "an ANCESTOR of the state folder"), (str(state), "the state folder itself"), (str(state / "crewhub.db"), "the database file"),
    ]  # fmt: skip
    for source, _what in cases:
        run.when_has("inspect", inspect_fmt, "c1", out=f"/old-stack\t{source}\t\n")
        assert (
            service_cmd.main(["migrate", "--adopt"], deps) == 6
            and not (state / ".owner-lock-v1").exists()
        )
    run.when_has("inspect", inspect_fmt, "c1", out="/other\t/somewhere/else\t\n")
    run.when_has("volume", "ls", out="vol1\n")
    run.when_has(
        "volume", "inspect", out=f"vol1\t{state.parent}\n"
    )  # a named volume whose mountpoint covers the folder
    assert service_cmd.main(["migrate", "--adopt"], deps) == 6
    run.rules = [r for r in run.rules if "volume" not in r[1][1]]
    run.when_has("volume", "ls", out="")
    run.when(*ps, code=1)  # docker installed but unreadable: refused
    assert service_cmd.main(["migrate", "--adopt"], deps) == 6
    run.when(*ps, out="")
    # a process of ours has the database open: refused; something holds the lock: refused
    assert (
        service_cmd.main(
            ["migrate", "--adopt"],
            deps_for(home, run, which=deps.which, proc_holders=lambda _p: [4242], uid=os.getuid),
        )
        == 6
    )
    holder = os.open(state / ".owner.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert service_cmd.main(["migrate", "--adopt"], deps) == 6
    os.close(holder)
    # the log comes FIRST: if it cannot be written, there is no marker
    log = home / ".local" / "state" / "crewhub-loops" / "adopt.log"
    log.mkdir()
    assert (
        service_cmd.main(["migrate", "--adopt"], deps) == 6
        and not (state / ".owner-lock-v1").exists()
    )
    log.rmdir()
    assert service_cmd.main(["migrate", "--adopt"], deps) == 0
    assert (state / ".owner-lock-v1").read_text() == "1\n" and "adopting" in log.read_text()
    (state / ".owner-lock-v1").write_text("keep\n")
    assert (
        service_cmd.main(["migrate", "--adopt"], deps) == 6
        and (state / ".owner-lock-v1").read_text() == "keep\n"
    )


def test_health_contract_server_serializer_into_the_hosts_parser() -> None:
    """The boundary (the coordinator 25/10): the SERVER's real output, not a hand-made dict. `HealthResponse` is the model the route sends, `identity_body` the
    two keys it adds; their JSON goes into the host's `health_view`, which must read ok, the install id and the release id out of it."""
    from crewhub_loops.api.routers.health import identity_body
    from crewhub_loops.contracts.auth import HealthChecks, HealthResponse
    from crewhub_loops.settings import Settings

    settings = Settings(release_id="v1+" + "a" * 40, install_id="0123456789abcdef0123")
    body = HealthResponse(
        ok=True, version="0", checks=HealthChecks(db=True, uploads=True, socket=True, tcp=True)
    ).dump()
    body.update(identity_body(settings))
    assert service_cmd.health_view(json.loads(json.dumps(body))) == (
        True,
        "0123456789abcdef0123",
        "v1+" + "a" * 40,
    )
    plain = HealthResponse(
        ok=True, version="0", checks=HealthChecks(db=True, uploads=True, socket=True, tcp=True)
    ).dump()
    assert service_cmd.health_view(json.loads(json.dumps(plain))) == (
        True,
        None,
        None,
    )  # the container road's body: no identity keys
    assert service_cmd.health_view(None) == (False, None, None)


def test_list_names_prints_a_refused_name_escaped_on_one_line_and_only_on_a_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-662: `crewhub service backup --list-names`: a name with a newline is one escaped line, the good name is not listed, and without a terminal nothing is printed."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "fine-1.txt").write_text("x")
    (uploads / "bad\nname.txt").write_text("x")
    monkeypatch.setattr(service_cmd, "_installed", lambda _deps: (SimpleNamespace(xs=tmp_path), {}))
    args = SimpleNamespace(list_names=True, uploads_backup=None)
    shown: list[str] = []
    assert service_cmd.cmd_backup(SimpleNamespace(out=shown.append, isatty=lambda: True), args) == 0
    assert shown[0] == "'bad\\nname.txt'" and "\n" not in shown[0] and len(shown) == 2
    assert "1 file name(s)" in shown[1]
    quiet: list[str] = []
    with pytest.raises(service_cmd.Refused):
        service_cmd.cmd_backup(SimpleNamespace(out=quiet.append, isatty=lambda: False), args)
    assert quiet == []


def test_the_host_watch_job_gives_the_drain_its_stop_time_on_linux_and_macos() -> None:
    """CL-771 (CL-544): the service's host-watch job, rendered as the install and the update render it, gives a lead start in flight more time
    to finish than the runner's longest deadline (systemd TimeoutStopSec, launchd ExitTimeOut); only a stop or restart call that names the host watch waits
    longer still, every other call keeps 120 s."""
    import plistlib
    import re

    lane = load("crewhub_lane")
    longest = lane.DEADLINE_RANGE[1]
    source = SOURCE_INFRA.parents[1]
    home = Path("/home/u")
    linux = service_cmd._units_text(source, service_cmd.Layout(home), 8080)
    unit = linux[service_cmd.Names(False).jobs[0]]
    found = re.search(r"^TimeoutStopSec=(\d+)$", unit, re.M)
    assert found, "no TimeoutStopSec in the rendered host-watch unit"
    mac_names = service_cmd.Names(True)
    mac = service_cmd._units_text(source, service_cmd.Layout(home, mac_names), 8080)
    plist = plistlib.loads(mac[mac_names.jobs[0]].encode())
    for stop_s in (int(found.group(1)), plist["ExitTimeOut"]):
        assert longest < stop_s < service_cmd.STOP_CALL_S
    for names in (
        service_cmd.Names(False),
        mac_names,
    ):  # the narrow road: ONLY a stop or restart that names the host watch waits that long
        watch, *others = names.jobs  # CL-776: the postman and the lane watch
        assert (
            service_cmd._call_limit("stop", [watch, *others, names.server], watch)
            == service_cmd.STOP_CALL_S
        )
        assert service_cmd._call_limit("restart", [watch], watch) == service_cmd.STOP_CALL_S
        assert service_cmd._call_limit("stop", [*others, names.server], watch) == 120
        assert service_cmd._call_limit("disable", ["--now", watch], watch) == 120
        assert service_cmd._call_limit("start", [watch], watch) == 120
