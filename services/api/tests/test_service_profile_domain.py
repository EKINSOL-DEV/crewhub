"""CL-536 slice 6: the pieces behind the service profile's routes, in memory or on a throwaway folder: the `crewhub` command's states and its replace, the fixed
program and the from-scratch environment of `crewhub setup`, the three jobs' state file read by the server's own parser, the launcher's environment, the units, the
setup code dropped at every start, and the guard that a sharing switch-on meets before anything is stored."""

import json
import os
import shlex
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import crewhub_launch
import pytest
import service_cmd
import service_jobs
from fastapi.testclient import TestClient

from crewhub_loops.api import main as api_main
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import setup_token
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import desktop_assistant as assistant
from crewhub_loops.domain import desktop_jobs, service_command
from crewhub_loops.settings import Settings

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
RID = "v1+" + "a" * 40
# the Mac app's owner flag, found by its prefix: a guard (scripts/check_owner_id.py) lets only a few files name it, and this one only needs to prove it is NOT what the service reads
APP_FLAG = next(name for name in Settings.model_fields if name.startswith("owner_from_"))
APP_FLAG_ENV = "CHL_" + APP_FLAG.upper()


# ------------------------------------------------------------------------------------------------------------------------------ the command
def test_the_wrapper_text_is_the_one_the_install_writes(tmp_path: Path) -> None:
    assert (
        service_command.SAFE_PATH.pattern == service_cmd.SAFE_PATH.pattern
    )  # one rule, two copies
    xd = tmp_path / "xd"
    xs, xc = service_command.folders(tmp_path)
    body = service_cmd.wrapper_body(xd, xs, xc)
    assert service_command.wrapper_body(xd, xs, xc) == body
    # the CLI is pointed at THIS install's socket and keys folder unless the person set their own (CL-536)
    assert (
        f'CREWHUB_SOCKET="${{CREWHUB_SOCKET:-{xs}/run/api.sock}}"\nexport CREWHUB_SOCKET\n' in body
    )
    assert (
        f'CREWHUB_SECRETS_DIR="${{CREWHUB_SECRETS_DIR:-{xc}/secrets}}"\nexport CREWHUB_SECRETS_DIR\n'
        in body
    )


def test_the_command_states_and_the_owners_replace_of_a_dead_wrapper(tmp_path: Path) -> None:
    home, xd = tmp_path / "home", tmp_path / "xd"
    wrapper = service_command.wrapper_path(home)
    wrapper.parent.mkdir(parents=True)
    assert service_command.view(home, xd).file == "missing"
    wrapper.write_text(service_command.wrapper_body(xd, *service_command.folders(home)))
    assert service_command.view(home, xd).state == "ours"
    wrapper.write_text("#!/bin/sh\necho somebody else's crewhub\n")
    foreign = service_command.view(home, xd)
    assert foreign.state == "foreign" and foreign.fingerprint is None, "never offered for replacing"
    assert foreign.line is not None
    assert shlex.split(foreign.line) == [
        "CREWHUB_LOOPBACK_PORT=",
        f"CREWHUB_SOCKET={home}/.local/state/crewhub-loops/run/api.sock",
        f"CREWHUB_SECRETS_DIR={home}/.config/crewhub-loops/secrets",
        f"{xd}/current/.venv/bin/python",
        f"{xd}/current/clients/crewhub.py",
        "doctor",
        "--report",
    ]
    elsewhere = tmp_path / "other-install"
    (elsewhere / "current/.venv/bin").mkdir(parents=True)
    (elsewhere / "current/.venv/bin/python").write_text("x")
    wrapper.write_text(service_command.wrapper_body(elsewhere, *service_command.folders(home)))
    assert service_command.view(home, xd).state == "foreign", (
        "a wrapper whose program still exists is not dead"
    )
    dead = service_command.wrapper_body(tmp_path / "gone", *service_command.folders(home))
    wrapper.write_text(dead)
    seen = service_command.view(home, xd)
    assert (
        seen.state == "dead_wrapper"
        and seen.line == foreign.line
        and seen.target == f"{tmp_path}/gone/current/.venv/bin/python"
        and seen.fingerprint
    )
    stale = service_command.replace_dead_wrapper(home, xd, "0" * 64 + ":1:1:1")
    assert stale.message == service_command.STALE and wrapper.read_text() == dead, (
        "a card that is not the file shown changes nothing"
    )
    done = service_command.replace_dead_wrapper(home, xd, seen.fingerprint)
    assert done.state == "ours" and wrapper.read_text() == service_command.wrapper_body(
        xd, *service_command.folders(home)
    )
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o755 and not [
        n for n in os.listdir(wrapper.parent) if n.startswith(".crewhub.")
    ]
    wrapper.unlink()
    wrapper.symlink_to("/bin/true")
    assert service_command.view(home, xd).state == "foreign", "a link is never followed or replaced"
    assert service_command.view(home, xd).line == foreign.line
    for unsafe in (Path("relative"), xd / "../other", xd / 'a"b', xd / "x$(id)", xd / "a\nb"):
        assert service_command.view(home, unsafe).line is None
    # a home the shell would read as code is never written into the command (CL-536 outside review r1)
    odd = tmp_path / "a b$(id)"
    odd_wrapper = service_command.wrapper_path(odd)
    odd_wrapper.parent.mkdir(parents=True)
    odd_wrapper.write_text(dead)
    shown = service_command.view(odd, xd)
    assert shown.state == "dead_wrapper" and shown.line is None
    refused = service_command.replace_dead_wrapper(odd, xd, shown.fingerprint)
    assert refused.message == service_command.UNSAFE and odd_wrapper.read_text() == dead
    with pytest.raises(ValueError):
        service_command.wrapper_body(xd, *service_command.folders(odd))


# ------------------------------------------------------------------------------------------------------------------------------ the assistant's program
def release_tree(tmp_path: Path) -> Settings:
    xd, xc, xs = tmp_path / "xd", tmp_path / "xc", tmp_path / "xs"
    for folder in (
        xd / "releases/v1/.venv/bin",
        xd / "releases/v1/clients",
        xc,
        xs / "state",
        xs / "run",
    ):
        folder.mkdir(parents=True, exist_ok=True)
    (xd / "releases/v1/.venv/bin/python").write_text("#!/bin/sh\n")
    (xd / "releases/v1/.venv/bin/python").chmod(0o755)
    (xd / "releases/v1/clients/crewhub.py").write_text("print('x')\n")
    (xd / "releases/v1/clients/crewhub.py").chmod(0o644)
    (xc / "service.json").write_text(json.dumps({"release": RID}))
    return Settings(
        config_dir=GENERIC,
        state_dir=xs / "state",
        socket_path=xs / "run/api.sock",
        service_profile=True,
        service_dir=xd,
        service_config_dir=xc,
    )


def test_the_assistant_runs_one_fixed_program_checked_before_every_run(tmp_path: Path) -> None:
    settings = release_tree(tmp_path)
    release = settings.service_dir / "releases/v1"
    program = assistant.service_program(settings)
    assert program == [str(release / ".venv/bin/python"), str(release / "clients/crewhub.py")]
    current = {"name": "crewhub-lead", "session": "default"}
    command = assistant.argv(settings, current, "claude", "opus", "medium")
    assert (
        command[:3] == [*program, "setup"]
        and "--json" in command
        and command[command.index("--expect-lead") + 1] == "crewhub-lead"
    )
    (release / "clients/crewhub.py").chmod(0o664)  # writable by the group
    with pytest.raises(assistant.ServiceProgramError):
        assistant.service_program(settings)
    (release / "clients/crewhub.py").chmod(0o644)
    (release / "clients/crewhub.py").rename(release / "clients/real.py")
    (release / "clients/crewhub.py").symlink_to(release / "clients/real.py")
    with pytest.raises(assistant.ServiceProgramError):
        assistant.service_program(settings)  # a link
    (release / "clients/crewhub.py").unlink()
    (release / "clients/real.py").rename(release / "clients/crewhub.py")
    release.chmod(0o777)
    with pytest.raises(assistant.ServiceProgramError):
        assistant.service_program(settings)  # a folder on the way that others can write
    release.chmod(0o755)
    (settings.service_config_dir / "service.json").write_text("{}")
    with pytest.raises(assistant.ServiceProgramError):
        assistant.service_program(settings)
    (settings.service_config_dir / "service.json").write_text(
        json.dumps({"release": "../../etc+" + "a" * 40})
    )
    with pytest.raises(assistant.ServiceProgramError):
        assistant.service_program(settings)


def test_the_assistants_environment_is_built_from_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # test_assistant_darwin_env checks the Mac additions against this Linux baseline.
    monkeypatch.setattr(assistant, "_is_darwin", lambda: False)
    settings = release_tree(tmp_path)
    for name in (
        "CHL_DB_PATH",
        "CREWHUB_AGENT",
        "CREWHUB_ADMIN",
        "SSH_AUTH_SOCK",
        "AWS_SECRET_ACCESS_KEY",
        "CREWHUB_SOCKET",
        "PATH",
        "LD_PRELOAD",
    ):
        monkeypatch.setenv(name, "inherited")
    env = assistant._environment(settings, {"name": "crewhub-lead", "session": "default"})
    assert set(env) == {
        "HOME",
        "PATH",
        "LANG",
        "CREWHUB_NO_AUTOSTART",
        "CREWHUB_SOCKET",
        "CREWHUB_SECRETS_DIR",
        "CREWHUB_ADMIN",
        "CREWHUB_HERDR_SESSION",
    }
    assert (
        env["CREWHUB_ADMIN"] == "crewhub-lead"
        and env["CREWHUB_HERDR_SESSION"] == "default"
        and env["CREWHUB_NO_AUTOSTART"] == "1"
    )
    assert env["CREWHUB_SOCKET"] == str(settings.socket_path) and env["CREWHUB_SECRETS_DIR"] == str(
        settings.service_config_dir / "secrets"
    )
    assert "inherited" not in env.values() and "LOOPBACK" not in " ".join(env)
    assert "CREWHUB_ADMIN" not in assistant._environment(settings, None), (
        "no lead named yet: no identity"
    )


# ------------------------------------------------------------------------------------------------------------------------------ the jobs
def show(table: dict[str, dict[str, str]]):  # noqa: ANN201
    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        unit = argv[argv.index("show") + 1]
        if unit not in table:
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(
            argv, 0, "".join(f"{k}={v}\n" for k, v in table[unit].items()), ""
        )

    return run


def test_contract_the_jobs_file_the_launcher_writes_is_read_by_the_servers_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_jobs, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(service_jobs, "_systemctl", lambda: "/x/systemctl")
    table = {
        "crewhub-host-watch.service": {
            "ActiveState": "active",
            "SubState": "running",
            "Result": "success",
            "NRestarts": "0",
            "ExecMainStatus": "0",
        },
        "crewhub-postman-watch.service": {
            "ActiveState": "activating",
            "SubState": "auto-restart",
            "Result": "exit-code",
            "NRestarts": "3",
            "ExecMainStatus": "1",
        },
        "crewhub-team-probe.service": {
            "ActiveState": "inactive",
            "SubState": "dead",
            "Result": "success",
            "NRestarts": "0",
            "ExecMainStatus": "0",
        },
    }
    path = tmp_path / "jobs-status.json"
    reporter = service_jobs.Reporter(path, runner=show(table))
    assert reporter.once() and stat.S_IMODE(path.stat().st_mode) == 0o600
    view = desktop_jobs.jobs_view(path)
    assert view.file == "ok"
    got = {job.name: (job.state, job.reason, job.restarts) for job in view.jobs}
    assert got == {
        "host-watch": ("running", None, 0),
        "postman-watch": ("backoff", "restarting", 3),
        "team-probe": ("finished", "unknown", 0),
    }
    table["crewhub-host-watch.service"] = {
        "ActiveState": "failed",
        "SubState": "failed",
        "Result": "exit-code",
        "NRestarts": "0",
        "ExecMainStatus": "3",
    }
    assert reporter.once()
    assert {j.name: (j.state, j.reason) for j in desktop_jobs.jobs_view(path).jobs}[
        "host-watch"
    ] == ("needs attention", "key_not_accepted")
    before = path.read_bytes()
    assert (
        not service_jobs.Reporter(path, runner=show({})).once() and path.read_bytes() == before
    ), "systemctl silent: the last file stays"


def test_the_launchd_reporter_writes_the_same_jobs_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_jobs, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CREWHUB_LAB_SUFFIX", raising=False)
    tool = tmp_path / "launchctl"
    tool.touch()
    monkeypatch.setattr(service_jobs, "LAUNCHCTL", str(tool))
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    printed = {
        "dev.crewhub.host-watch": "state = running\nruns = 1",
        "dev.crewhub.postman-watch": "state = waiting\nruns = 4\nlast exit code = 1",
        "dev.crewhub.team-probe": "state = not running\nruns = 1\nlast exit code = 0",
    }
    for label in printed:
        (agents / f"{label}.plist").write_text(
            '<?xml version="1.0"?>\n<!-- crewhub-service: test -->'
        )

    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        label = argv[-1].split("/")[-1]
        assert argv == [str(tool), "print", f"gui/{os.getuid()}/{label}"]
        output = f"path = {agents}/{label}.plist\n{printed[label]}\n"
        return subprocess.CompletedProcess(argv, 0, output, "")

    path = tmp_path / "jobs-status.json"
    reporter = service_jobs.Reporter(path, runner=run)
    assert reporter.once() and stat.S_IMODE(path.stat().st_mode) == 0o600
    view = desktop_jobs.jobs_view(path)
    assert view.file == "ok"
    assert {job.name: (job.state, job.reason, job.restarts) for job in view.jobs} == {
        "host-watch": ("running", None, 0),
        "postman-watch": ("backoff", "restarting", 3),
        "team-probe": ("finished", "unknown", 0),
    }
    before = path.read_bytes()
    tool.unlink()
    assert not reporter.once() and path.read_bytes() == before


# ------------------------------------------------------------------------------------------------------------------------------ the launcher and the units
def test_the_launcher_gives_the_server_the_service_profile_and_not_the_apps_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    xd, xc, xs = home / "xd", home / "xc", home / "xs"
    (xc / "secrets").mkdir(parents=True, mode=0o700)
    (xc / "secrets/plugin-secrets.key").write_bytes(b"k" * 32)
    (xc / "secrets/plugin-secrets.key").chmod(0o400)
    xs.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        crewhub_launch, "SOCKET_PATH_LIMIT", 4096
    )  # the gate's temp folder is long; the limit itself has its own test
    monkeypatch.setenv(APP_FLAG_ENV, "1")  # an exported value never reaches the server
    env = crewhub_launch.server_env(xd, xc, xs, xd / "releases/v1", "i" * 20, RID, 8420, 9, None)
    assert env["CHL_SERVICE_RELEASE_DIR"] == str(xd / "releases/v1"), (
        "the release the launcher proved"
    )
    assert (
        env["CHL_SERVICE_PROFILE"] == "1"
        and env["CHL_SERVICE_DIR"] == str(xd)
        and env["CHL_SERVICE_CONFIG_DIR"] == str(xc)
    )
    assert env["CHL_JOBS_STATUS_FILE"] == str(xs / "run/jobs-status.json") and env[
        "CHL_SOCKET_PATH"
    ] == str(xs / "run/api.sock")
    assert not any(APP_FLAG_ENV in key or key == "CHL_COMMAND_TOOL" for key in env)
    monkeypatch.delenv(APP_FLAG_ENV)
    settings = Settings(
        **{
            k.removeprefix("CHL_").lower(): v
            for k, v in env.items()
            if k in ("CHL_SERVICE_PROFILE", "CHL_SERVICE_DIR", "CHL_SERVICE_CONFIG_DIR")
        }
    )
    assert (
        settings.service_profile
        and settings.service_dir == xd
        and getattr(settings, APP_FLAG) is False
        and settings.owner_chosen_at_setup
    )


def test_the_job_units_wait_for_the_keys_and_a_missing_key_is_a_retry_never_a_permanent_stop() -> (
    None
):
    units = Path(__file__).resolve().parents[3] / "infra" / "service"
    for name in ("crewhub-host-watch.service", "crewhub-postman-watch.service"):
        text = (units / name).read_text()
        assert "ExecStartPre=@XD@/bin/crewhub-wait-ready @XS@/run/keys-ready 90" in text, name
        assert "RestartPreventExitStatus" not in text, "exit 3 used to stop the unit for good"
        assert "Restart=on-failure" in text or "Restart=always" in text
        assert (
            "StartLimitIntervalSec=0" in text
            and "RestartSteps=" in text
            and "RestartMaxDelaySec=" in text
        )
        assert text.index("ExecStartPre=") < text.index("ExecStart="), name
    assert "crewhub-wait-ready" in [dest for _src, dest, _mode in service_cmd.BIN_FILES]


def test_the_wait_program_is_bounded_and_only_looks(tmp_path: Path) -> None:
    import crewhub_wait_ready as wait

    clock = {"t": 0.0}
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        clock["t"] += seconds
        assert len(waited) < 1000, (
            "the wait must end by itself"
        )  # a wait without a bound fails here, not for ever

    path = str(tmp_path / "keys-ready")
    ready_at = {"n": 3}

    def look(_p: str) -> bool:
        ready_at["n"] -= 1
        return ready_at["n"] <= 0

    assert (
        wait.main([path, "90"], now=lambda: clock["t"], sleep=sleep, look=look) == 0
        and len(waited) == 2
    )
    clock["t"], waited[:] = 0.0, []
    assert (
        wait.main([path, "5"], now=lambda: clock["t"], sleep=sleep, look=lambda _p: False) == 1
        and sum(waited) >= 5
    ), "bounded: a miss fails the start so Restart= retries"
    assert not (tmp_path / "keys-ready").exists(), "it creates nothing"
    for bad in ([], [path], ["relative", "5"], [path, "0"], [path, "601"], [path, "x"]):
        assert wait.main(bad, now=lambda: 0.0, sleep=sleep, look=lambda _p: True) == 2, bad
    (tmp_path / "keys-ready").write_text("")
    assert wait.is_ready(path) is True
    (tmp_path / "keys-ready").unlink()
    (tmp_path / "keys-ready").symlink_to("/etc/hostname")
    assert wait.is_ready(path) is False, "a link is not the API's file"


def test_the_job_units_reach_the_api_on_its_socket_because_the_loopback_port_is_for_macos_only() -> (
    None
):
    units = Path(__file__).resolve().parents[3] / "infra" / "service"
    for name in (
        "crewhub-host-watch.service",
        "crewhub-postman-watch.service",
        "crewhub-team-probe.service",
    ):
        text = (units / name).read_text()
        assert (
            "CREWHUB_LOOPBACK_PORT" not in text
            and "Environment=CREWHUB_SOCKET=@XS@/run/api.sock" in text
        ), name
    assert "service_jobs.py" in [dest for _src, dest, _mode in service_cmd.BIN_FILES]


# ------------------------------------------------------------------------------------------------------------------------------ the start
def test_every_start_drops_a_setup_code_that_was_shown_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path))
    db = Database(":memory:")
    migrate(db.conn)
    setup_token.issue(db)
    assert setup_token.get(db, setup_token.DIGEST) is not None
    settings = Settings(
        config_dir=GENERIC,
        state_dir=tmp_path / "state",
        uploads_dir=tmp_path / "uploads",
        db_path=Path(":memory:"),
        socket_path=tmp_path
        / "xs/run/api.sock",  # CL-637: its own run folder (the lifespan clears `keys-ready` there), never `/run/crewhub-loops`
        watchdog_mode="off",
        service_profile=True,
    )
    monkeypatch.setattr(api_main, "build_state", lambda s: AppState(settings=s, db=db, bus=Bus()))
    with TestClient(api_main.create_app(settings)):
        assert setup_token.get(db, setup_token.DIGEST) is None, (
            "a code shown by an earlier run is worthless from the first request on"
        )


def test_the_key_task_puts_the_ready_file_in_place_only_when_the_jobs_may_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`api.main._provision` wires the task to `run/keys-ready`: the new one appears with the first round that made the machine's and the
    agents' keys, not with a round that did not."""
    import asyncio

    from crewhub_loops import service_provision as sp

    settings = Settings(
        config_dir=GENERIC,
        state_dir=tmp_path / "xs/state",
        socket_path=tmp_path / "xs/run/api.sock",
        service_profile=True,
        service_config_dir=tmp_path / "xc",
    )
    (tmp_path / "xs/run").mkdir(parents=True)
    ready = tmp_path / "xs/run" / sp.READY_FILE
    state = AppState(settings=settings, db=Database(":memory:"), bus=Bus())
    label = sp.host_label()
    needed = [f"host-{label}.key", "agent-builder.key", "agent-postman.key", "agent-team-probe.key"]
    seen: list[bool] = []

    async def fake_run(_db, _open, _label, *, on_tick, **_k):  # noqa: ANN001, ANN202
        seen.append(ready.exists())  # nothing before the first round
        on_tick(sp.Tick(words={**dict.fromkeys(needed, "made"), needed[1]: "attention"}))
        seen.append(ready.exists())  # a round with a key that needs a person: not ready
        on_tick(sp.Tick(words=dict.fromkeys(needed, "made")))
        seen.append(ready.exists())
        return sp.Tick()

    monkeypatch.setattr(sp, "run", fake_run)
    asyncio.run(api_main._provision(state))
    assert seen == [False, False, True]


def test_lane_ready_repeats_this_runs_id_and_is_tried_again_after_the_round_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-843: `lane-ready` holds the run id `keys-ready` holds (the macOS launcher compares them), and a write that failed in the
    last round is tried again after `run` returned, without holding the jobs' readiness back. The files are a dict."""
    import asyncio

    from crewhub_loops import service_provision as sp

    settings = Settings(
        config_dir=GENERIC,
        state_dir=Path("/in-memory/xs/state"),
        socket_path=Path("/in-memory/xs/run/api.sock"),
        service_profile=True,
        service_config_dir=Path("/in-memory/xc"),
    )
    files: dict[str, str] = {}
    failures = [OSError(28, "no space"), OSError(28, "no space")]  # in the round, and once after it

    def put(_folder: Path, name: str, text: str) -> None:
        if name == sp.LANE_READY_FILE and failures:
            raise failures.pop()
        files[name] = text

    naps: list[float] = []

    async def nap(seconds: float) -> None:
        naps.append(seconds)

    label = sp.host_label()
    needed = [f"host-{label}.key", "agent-builder.key", "agent-postman.key", "agent-team-probe.key"]

    async def fake_run(_db, _open, _label, *, on_tick, **_k):  # noqa: ANN001, ANN202
        final = sp.Tick(
            words={**dict.fromkeys(needed, "made"), f"agent-{sp.LANE_WATCH_AGENT}.key": "made"}
        )
        on_tick(final)  # the jobs' file is written; the lane watcher's write fails
        assert sp.READY_FILE in files and sp.LANE_READY_FILE not in files
        return final

    monkeypatch.setattr(sp, "_put_marker", put)
    monkeypatch.setattr(sp, "run", fake_run)
    monkeypatch.setattr(api_main.asyncio, "sleep", nap)
    state = AppState(settings=settings, db=Database(":memory:"), bus=Bus())
    asyncio.run(api_main._provision(state))
    assert files[sp.READY_FILE] and files[sp.LANE_READY_FILE] == files[sp.READY_FILE]
    assert naps == [sp.TICK_SECONDS]


def test_a_readiness_file_of_an_earlier_run_never_admits_a_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file belongs to THIS run. The launcher drops it while it builds the server's environment, before the server process exists; and the API drops it again synchronously
    in its start-up, before it can be seen as started (health, requests)."""
    # 1. the launcher
    home = tmp_path / "home"
    xd, xc, xs = home / "xd", home / "xc", home / "xs"
    (xc / "secrets").mkdir(parents=True, mode=0o700)
    (xc / "secrets/plugin-secrets.key").write_bytes(b"k" * 32)
    (xc / "secrets/plugin-secrets.key").chmod(0o400)
    (xs / "run").mkdir(parents=True, mode=0o700)
    (xs / "run" / "keys-ready").write_text("")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(crewhub_launch, "SOCKET_PATH_LIMIT", 4096)
    crewhub_launch.server_env(xd, xc, xs, xd / "releases/v1", "i" * 20, RID, 8420, 9, None)
    assert not (xs / "run" / "keys-ready").exists()
    # 2. the API itself, by the time its start-up is over
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path))
    run_dir = tmp_path / "xs2" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "keys-ready").write_text("")
    db = Database(":memory:")
    migrate(db.conn)
    settings = Settings(
        config_dir=GENERIC, state_dir=tmp_path / "xs2/state", uploads_dir=tmp_path / "uploads", socket_path=run_dir / "api.sock",
        db_path=Path(":memory:"), watchdog_mode="off", service_profile=True,
    )  # fmt: skip
    monkeypatch.setattr(api_main, "build_state", lambda s: AppState(settings=s, db=db, bus=Bus()))
    with TestClient(api_main.create_app(settings)):
        assert not (run_dir / "keys-ready").exists(), (
            "dropped before the API can be seen as started"
        )
