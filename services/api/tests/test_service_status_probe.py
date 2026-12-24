"""CL-736: `crewhub service status` has ONE line for the team probe (a oneshot its timer starts), read from the job table, with the recorder's fakes.
THE RULE (written at the top of `_probe_line`): the line never raises and never guesses; `ran well`, `never ran yet` and `FAILED` each need positive evidence from the service manager, everything
else is `unknown` (or `NOT INSTALLED` / `not loaded`); it is never red and never changes the exit code, and the rest of the output is what it was. Every case here runs the whole command
(output and exit code). Linux asks `systemctl show`, macOS reads `launchctl print`; no real systemctl or launchctl."""

import json
import plistlib
import subprocess
from pathlib import Path

import pytest
import service_fs

from test_service_commands import (  # noqa: F401  (fake_tools: the autouse fixture that finds no real tool)
    Recorder,
    deps_for,
    fake_tools,
    install,
    service_cmd,
)

PROBE = "crewhub-team-probe.service"
WHEN = "Sun 2026-11-15 15:41:07 CET"
EXIT1 = "it could not read herdr or the API refused"
RED_WORD = "RED"
UNKNOWN_STATE = "team probe: unknown (the state is not one it knows)"


def props(active: str, result: str | None, code: object, when: str | None, sub: str = "") -> str:
    lines = [f"ActiveState={active}"]
    lines += [f"SubState={sub}"] if sub else []
    lines += [f"Result={result}"] if result is not None else []
    lines += [f"ExecMainStatus={code}"] if code is not None else []
    lines += (
        [f"ExecMainExitTimestamp={when}"] if when is not None else []
    )  # None: the property is ABSENT from the answer
    return "\n".join(lines) + "\n"


def run_status(home: Path, run, manifest: dict) -> tuple[int, list[str]]:  # noqa: ANN001
    good = {"ok": True, "installId": manifest["install_id"], "releaseId": manifest["release"]}
    shown: list[str] = []
    code = service_cmd.main(
        ["service", "status"], deps_for(home, run, health=lambda _p, g=good: g, out=shown.append)
    )
    return code, shown


def main_lines(manifest: dict, lay) -> list[str]:  # noqa: ANN001
    return [
        "service: active", "health: ok", f"release: {manifest['release']}", f"port: {manifest['port']} (sharing {manifest['port'] + 1})",
        f"data folder: {lay.xs}", "owner of the database: nobody", "last backup: none yet",
        "uploads: no daily copy. The uploaded files are not in the daily backup; there is no copy of them." + service_cmd.ADD_UPLOADS,
        "crewhub-host-watch: active", "crewhub-postman-watch: active", "crewhub-lane-watch: active",  # CL-776: the lane watch
    ]  # fmt: skip


def linux(tmp_path: Path):  # noqa: ANN201
    tmp_path.mkdir(parents=True, exist_ok=True)  # `install` makes only the last folder
    home, run, _deps, lay, manifest = install(tmp_path)
    for unit in (service_cmd.SERVER, *service_cmd.JOBS):
        run.when("is-active", unit, out="active\n")
    return home, run, lay, manifest


def only_probe_line(shown: list[str], *, red: bool = False) -> str:
    lines = [line for line in shown if line.startswith("team probe:")]
    assert len(lines) == 1 and (red or not any(line.startswith(RED_WORD) for line in shown))
    return lines[0]


def test_the_status_of_a_healthy_install_is_main_s_text_plus_the_one_probe_line(
    tmp_path: Path,
) -> None:
    home, run, lay, manifest = linux(tmp_path)
    run.when_has("show", PROBE, out=props("inactive", "success", 0, WHEN))
    code, shown = run_status(home, run, manifest)
    # the lines main prints (it has no probe line), then the one new line, then the install id
    assert code == 0 and shown == [
        *main_lines(manifest, lay),
        f"team probe: ran well, last run at {WHEN}",
        f"install id: {manifest['install_id']}",
    ]
    held = service_fs.RealFs(home).lock_folder(lay.xd / "releases")  # CL-927: an update runs
    code, shown = run_status(home, run, manifest)
    held.close()
    assert code == 0 and any("an update or restore is running now" in line for line in shown)


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        (props("inactive", "success", 0, WHEN), f"team probe: ran well, last run at {WHEN}"),
        (props("inactive", "success", 0, ""), "team probe: never ran yet"),
        (
            props("inactive", "success", 0, "n/a"),
            "team probe: never ran yet",
        ),  # tested BEFORE the time is cleaned
        (props("activating", "success", 0, WHEN), "team probe: running now"),
        (
            props("failed", "exit-code", 1, WHEN),
            f"team probe: FAILED at {WHEN}, exit 1 ({EXIT1}: run crewhub service logs)",
        ),
        (
            props("failed", "exit-code", 2, WHEN),
            f"team probe: FAILED at {WHEN}, exit 2 (its configuration is bad: run crewhub service logs)",
        ),
        (
            props("failed", "exit-code", 7, WHEN),
            f"team probe: FAILED at {WHEN}, exit 7 (see the log: run crewhub service logs)",
        ),
        # no positive evidence: unknown, never a guess
        (props("unknown", None, None, ""), UNKNOWN_STATE),
        (props("failed", None, 1, WHEN), UNKNOWN_STATE),  # no Result
        (props("failed", "exit-code", None, WHEN), UNKNOWN_STATE),  # no exit status
        (props("failed", "exit-code", "١", WHEN), UNKNOWN_STATE),  # a non-ASCII digit
        (props("failed", "success", 1, WHEN), UNKNOWN_STATE),  # contradicting
        (props("inactive", None, 0, WHEN), UNKNOWN_STATE),  # no Result
        (
            props("inactive", "success", 0, None),
            "team probe: unknown (the time of the last run was not reported)",
        ),  # absent is not empty
        (
            props("activating", "exit-code", 1, WHEN, sub="auto-restart"),
            f"team probe: FAILED at {WHEN}, exit 1 ({EXIT1}: run crewhub service logs)",
        ),  # not "running now"
        (props("activating", "success", 0, WHEN, sub="auto-restart"), UNKNOWN_STATE),
        (props("activating", "success", 0, WHEN, sub="start"), "team probe: running now"),
        (
            props("inactive", "success", 0, "yesterday"),
            "team probe: unknown (the time of the last run is not readable)",
        ),
    ],
)
def test_each_linux_state_has_its_own_line_and_the_exit_stays_0(
    tmp_path: Path, answer: str, line: str
) -> None:
    home, run, lay, manifest = linux(tmp_path)
    run.when_has("show", PROBE, out=answer)
    code, shown = run_status(home, run, manifest)
    assert code == 0 and only_probe_line(shown) == line
    assert [s for s in shown if not s.startswith("team probe:")] == [
        *main_lines(manifest, lay),
        f"install id: {manifest['install_id']}",
    ]


def test_a_time_with_escape_or_shell_characters_is_cleaned(tmp_path: Path) -> None:
    home, run, _lay, manifest = linux(tmp_path)
    run.when_has(
        "show",
        PROBE,
        out=props("failed", "exit-code", 1, "Sun 2026-11-15 15:41:07 CET\x1b[31m$(x)`y`"),
    )
    assert "FAILED at Sun 2026-11-15 15:41:07 CET31mxy, exit 1" in only_probe_line(
        run_status(home, run, manifest)[1]
    )


def test_when_the_manager_raises_or_does_not_answer_everything_else_prints_as_main_does_and_the_probe_is_unknown(
    tmp_path: Path,
) -> None:
    for how in (OSError("no systemctl"), subprocess.TimeoutExpired("systemctl", 120)):
        home, run, lay, manifest = linux(tmp_path / type(how).__name__)

        def boom(argv: list[str], _how: Exception = how, _inner: Recorder = run, **kw: object):  # noqa: ANN202
            if "show" in argv and PROBE in argv:
                raise _how
            return _inner(argv, **kw)

        good = {"ok": True, "installId": manifest["install_id"], "releaseId": manifest["release"]}
        shown: list[str] = []
        code = service_cmd.main(
            ["service", "status"],
            deps_for(home, boom, health=lambda _p, g=good: g, out=shown.append),
        )  # type: ignore[arg-type]
        assert code == 0 and shown == [
            *main_lines(manifest, lay),
            "team probe: unknown (it could not be read)",
            f"install id: {manifest['install_id']}",
        ]
    home, run, lay, manifest = linux(tmp_path / "answer")
    run.when_has("show", PROBE, code=1)
    code, shown = run_status(home, run, manifest)
    assert (
        code == 0
        and only_probe_line(shown) == "team probe: unknown (the service manager did not answer)"
    )
    (lay.units / PROBE).write_bytes(b"\xff\xfe not text")  # a unit file that cannot be decoded
    code, shown = run_status(home, run, manifest)
    assert code == 0 and only_probe_line(shown) == "team probe: unknown (it could not be read)"


def test_an_install_without_the_probe_unit_says_not_installed_asks_nothing_and_is_not_red(
    tmp_path: Path,
) -> None:
    home, run, lay, manifest = linux(tmp_path)
    (lay.units / PROBE).unlink()
    run.calls.clear()
    code, shown = run_status(home, run, manifest)
    assert (
        code == 0
        and only_probe_line(shown)
        == "team probe: NOT INSTALLED (this install has no team probe unit)"
    )
    assert not [
        c for c in run.systemctl() if "show" in c
    ]  # nothing is asked of the manager for a unit that is not here
    (lay.units / PROBE).write_text(
        "[Service]\nExecStart=/bin/true\n"
    )  # a unit of that name that is not ours is not this install's probe
    assert only_probe_line(run_status(home, run, manifest)[1]).startswith(
        "team probe: NOT INSTALLED"
    )


def test_a_red_line_that_status_already_had_is_the_same_with_any_probe_line(tmp_path: Path) -> None:
    results = []
    for answer in (props("inactive", "success", 0, WHEN), props("failed", "exit-code", 1, WHEN)):
        home, run, _lay, manifest = linux(tmp_path / str(len(results)))
        run.when(
            "is-active", service_cmd.JOBS[0], out="failed\n"
        )  # a failed watch job: RED, exit 1
        run.when_has("show", PROBE, out=answer)
        code, shown = run_status(home, run, manifest)
        only_probe_line(shown, red=True)
        results.append((code, [line for line in shown if line.startswith(RED_WORD)]))
    assert (
        results[0] == results[1]
        and results[0][0] == 1
        and results[0][1] == ["RED: crewhub-host-watch.service has failed"]
    )


def test_the_linux_logs_command_names_the_probe_too(tmp_path: Path) -> None:
    home, run, _deps, _lay, _manifest = install(tmp_path)
    run.calls.clear()
    assert service_cmd.main(["service", "logs"], deps_for(home, run)) == 0
    argv = next(c for c in run.calls if c[0].endswith("journalctl"))
    assert ["-u", PROBE] in [argv[i : i + 2] for i in range(len(argv) - 1)]


# ---------------------------------------------------------------------------------------------------------------- macOS: one launchd agent, no time
BASES = (
    "dev.crewhub.service",
    "dev.crewhub.host-watch",
    "dev.crewhub.postman-watch",
    "dev.crewhub.team-probe",
    "dev.crewhub.backup",
)
RUNNING = (0, "\tstate = running\n\truns = 3")
DONE_OK = (0, "\tstate = not running\n\truns = 2\n\tlast exit code = 0")


class Mac:
    """A macOS install on disk (a manifest, the launcher, a marked plist per agent) and a fake launchctl: `printed[base]` is what `launchctl print` answers for that agent as (exit code, text);
    an agent not in it is `113` (no such service)."""

    install_id = "id1"

    def __init__(
        self,
        tmp_path: Path,
        printed: dict[str, tuple[int, str]],
        *,
        plists: tuple[str, ...] = BASES,
    ) -> None:
        self.home = tmp_path / "machome"
        self.lay = service_cmd.Layout(self.home, service_cmd.Names(True))
        self.lay.xc.mkdir(parents=True)
        manifest = self.lay.xc / "service.json"
        manifest.write_text(
            json.dumps({"v": 1, "port": 8420, "install_id": self.install_id, "release": "v1"})
        )
        manifest.chmod(0o600)
        (self.lay.xd / "bin").mkdir(parents=True)
        (self.lay.xd / "bin" / "crewhub-launch").write_text("#!/bin/sh\n")
        self.lay.units.mkdir(parents=True)
        for base in plists:
            body = {"Label": base}
            if base == "dev.crewhub.service":
                body.update(
                    ProgramArguments=[str(self.lay.xd / "bin/crewhub-launch")],
                    EnvironmentVariables={"HOME": str(self.home), "CREWHUB_LAB_SUFFIX": ""},
                )
            marker = b"<!-- crewhub-service: written by `crewhub service install` -->\n"
            (self.lay.units / f"{base}.plist").write_bytes(
                plistlib.dumps(body).replace(b"<plist ", marker + b"<plist ", 1)
            )
        self.printed: dict[str, tuple[int, str]] = printed
        self.foreign: set[str] = (
            set()
        )  # agents `launchctl print` reports with the path of ANOTHER plist
        self.raises: set[str] = set()  # agents whose `launchctl print` raises
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if argv[1:2] == ["print"]:
            base = argv[2].rsplit("/", 1)[-1]
            if base in self.raises:
                raise OSError("launchctl is gone")
            code, text = self.printed.get(base, (113, ""))
            path = (
                "/elsewhere/other.plist"
                if base in self.foreign
                else self.lay.units / (base + ".plist")
            )
            body = f"{base} = {{\n\tpath = {path}\n{text}\n}}\n" if code == 0 else ""
            return subprocess.CompletedProcess(argv, code, body, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def deps(self, **over: object):  # noqa: ANN201
        return deps_for(self.home, self, platform="darwin", uid=lambda: 1000, **over)  # type: ignore[arg-type]

    def status(self) -> tuple[int, list[str]]:
        shown: list[str] = []
        good = {"ok": True, "installId": "id1", "releaseId": "v1"}
        return service_cmd.main(
            ["service", "status"], self.deps(health=lambda _p, g=good: g, out=shown.append)
        ), shown


def mac_up(probe: tuple[int, str] | None, **over: tuple[int, str]) -> dict[str, tuple[int, str]]:
    printed = {
        "dev.crewhub.service": RUNNING,
        "dev.crewhub.host-watch": RUNNING,
        "dev.crewhub.postman-watch": RUNNING,
        **over,
    }
    if probe is not None:
        printed["dev.crewhub.team-probe"] = probe
    return printed


@pytest.mark.parametrize(
    ("probe", "line"),
    [
        (
            (0, "\tstate = not running\n\truns = 1523\n\tlast exit code = 0"),
            "team probe: ran well (last exit 0, 1523 runs)",
        ),
        (
            (0, "\tstate = not running\n\truns = 0\n\tlast exit code = (never exited)"),
            "team probe: never ran yet (no run counted)",
        ),
        ((0, "\tstate = running\n\truns = 4\n\tlast exit code = 0"), "team probe: running now"),
        (
            (0, "\tstate = not running\n\truns = 9\n\tlast exit code = 1"),
            f"team probe: FAILED, exit 1 ({EXIT1}: run crewhub service logs)",
        ),
        (
            (0, "\tstate = not running\n\truns = 9\n\tlast exit code = 2"),
            "team probe: FAILED, exit 2 (its configuration is bad: run crewhub service logs)",
        ),
        # a state line that is missing or not one it knows is not "not running": unknown, whatever the run count and exit say
        (
            (0, "\n\truns = 2\n\tlast exit code = 0"),
            "team probe: unknown (launchd did not say whether it is running)",
        ),
        (
            (0, "\tstate = spawn scheduled\n\truns = 2\n\tlast exit code = 0"),
            "team probe: unknown (launchd did not say whether it is running)",
        ),
        (
            (0, "\tstate = waiting\n\truns = 2\n\tlast exit code = 0"),
            "team probe: ran well (last exit 0, 2 runs)",
        ),
        # launchd did not give the facts, or did not answer: unknown or not loaded, never "never ran"
        (
            (0, "\tstate = not running"),
            "team probe: unknown (launchd did not say how often it ran)",
        ),
        (
            (0, "\tstate = not running\n\truns = 5\n\tlast exit code = (never exited)"),
            "team probe: unknown (it started but launchd reports no exit yet)",
        ),
        ((1, ""), "team probe: unknown (the service manager did not answer)"),
        ((113, ""), "team probe: not loaded (launchd has no agent of that name)"),
    ],
)
def test_on_a_mac_each_state_has_its_own_line_through_the_whole_command_and_the_exit_stays_0(
    tmp_path: Path, probe: tuple[int, str], line: str
) -> None:
    code, shown = Mac(tmp_path, mac_up(probe)).status()
    assert code == 0 and only_probe_line(shown) == line
    assert (
        shown[0] == "service: active"
        and shown[-1] == "install id: id1"
        and "dev.crewhub.host-watch.plist: active" not in shown
        and "dev.crewhub.host-watch: active" in shown
    )


def test_on_a_mac_a_plist_that_is_not_ours_or_missing_is_not_installed_and_nothing_is_asked(
    tmp_path: Path,
) -> None:
    mac = Mac(tmp_path / "a", mac_up(DONE_OK))
    (mac.lay.units / "dev.crewhub.team-probe.plist").write_text(
        "<?xml version='1.0'?>\n<plist/>\n"
    )  # a plist of that name that carries no mark
    code, shown = mac.status()
    assert code == 0 and only_probe_line(shown).startswith("team probe: NOT INSTALLED")
    mac = Mac(tmp_path / "b", mac_up(DONE_OK), plists=tuple(b for b in BASES if "probe" not in b))
    code, shown = mac.status()
    assert code == 0 and only_probe_line(shown).startswith("team probe: NOT INSTALLED")
    assert not [c for c in mac.calls if c[1:2] == ["print"] and c[2].endswith("team-probe")]


def test_on_a_mac_a_stopped_service_stays_red_with_any_probe_line(tmp_path: Path) -> None:
    stopped_service = (
        0,
        "\tstate = not running\n\truns = 9\n\tlast exit code = 0",
    )  # the service itself is not running: a RED line main already had
    results = []
    for index, probe in enumerate(
        (DONE_OK, (0, "\tstate = not running\n\truns = 2\n\tlast exit code = 1"))
    ):
        code, shown = Mac(
            tmp_path / str(index), mac_up(probe, **{"dev.crewhub.service": stopped_service})
        ).status()
        only_probe_line(shown, red=True)
        results.append((code, [line for line in shown if line.startswith(RED_WORD)]))
    assert results[0] == results[1] and results[0][0] == 1 and len(results[0][1]) == 1


def test_the_mac_logs_command_adds_the_probe_log_only_when_it_exists(tmp_path: Path) -> None:
    mac = Mac(tmp_path, mac_up(None))
    mac.lay.logs.mkdir(parents=True)
    for base in BASES[:3]:
        (mac.lay.logs / f"{base}.log").write_text("x\n")
    assert (
        service_cmd.main(["service", "logs"], mac.deps()) == 0
    )  # an older install: three logs exist, so tail gets three files
    tail = next(c for c in mac.calls if c[0].endswith("tail"))
    assert [Path(f).name for f in tail if f.endswith(".log")] == sorted(
        f"{b}.log" for b in BASES[:3]
    )
    (mac.lay.logs / "dev.crewhub.team-probe.log").write_text("x\n")
    mac.calls.clear()
    assert service_cmd.main(["service", "logs"], mac.deps()) == 0
    tail = next(c for c in mac.calls if c[0].endswith("tail"))
    assert "dev.crewhub.team-probe.log" in [Path(f).name for f in tail]


def test_on_a_mac_a_loaded_agent_that_is_not_this_installs_or_a_raising_launchctl_is_unknown_and_the_rest_is_main_s(
    tmp_path: Path,
) -> None:
    mac = Mac(tmp_path / "a", mac_up(DONE_OK))
    mac.foreign.add("dev.crewhub.team-probe")  # loaded, but its plist is not this install's own
    code, shown = mac.status()
    assert (
        code == 0
        and only_probe_line(shown)
        == "team probe: unknown (an agent of that name is not this install's)"
    )
    mac = Mac(tmp_path / "b", mac_up(DONE_OK))
    mac.raises.add("dev.crewhub.team-probe")
    code, shown = mac.status()
    assert code == 0 and only_probe_line(shown) == "team probe: unknown (it could not be read)"
    assert (
        shown[0] == "service: active"
        and shown[-1] == "install id: id1"
        and "dev.crewhub.host-watch: active" in shown
    )


def test_the_install_rollback_stop_on_macos_takes_an_unknown_answer_as_unknown(
    tmp_path: Path,
) -> None:
    """CL-763: inside the install's rollback, only launchd's own "no such service" (113) means "not loaded"; any other answer stops the rollback, nothing is booted out."""
    mac = Mac(tmp_path, {"dev.crewhub.backup": (1, "")})
    assert service_cmd._stop_started(mac.deps(), mac.lay.names) != 0
    assert not any("bootout" in call for call in mac.calls)


def test_the_shared_stop_on_macos_keeps_mains_answer_for_an_unknown_answer(tmp_path: Path) -> None:
    """CL-763 keeps main's behaviour for uninstall, stop and update: their stop still reads a nonzero answer other than 113 as "not loaded" (a known gap, its own ticket)."""
    mac = Mac(tmp_path, {"dev.crewhub.backup": (1, "")})
    assert (
        service_cmd.systemctl(mac.deps(), "disable", "--now", *mac.lay.names.units).returncode == 0
    )


def test_the_install_rollback_stop_on_macos_refuses_a_failed_bootout(tmp_path: Path) -> None:
    """Coverage of a cell closed in round 2: a loaded agent whose bootout fails stops the rollback (nothing is deleted)."""

    class BootoutFails(Mac):
        def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            if argv[1:2] == ["bootout"]:
                self.calls.append(list(argv))
                return subprocess.CompletedProcess(argv, 5, "", "")
            return super().__call__(argv, **kw)

    mac = BootoutFails(tmp_path, {"dev.crewhub.service": RUNNING})
    assert service_cmd._stop_started(mac.deps(), mac.lay.names) != 0


FAILED_AGENT = (0, "\tstate = not running\n\truns = 7\n\tlast exit code = 1")


@pytest.mark.parametrize(
    "job", ["dev.crewhub.lane-watch", "dev.crewhub.host-watch", "dev.crewhub.postman-watch"]
)
def test_on_a_mac_a_failed_job_agent_is_red(tmp_path: Path, job: str) -> None:
    """CL-776 (Sol r2 on #1703): launchd's `is-active` answers only active or inactive, so a failed agent read as `inactive` and status stayed green. An installed
    job that is not active is asked `is-failed` too: the lane watch and its siblings (the host watch, the postman; the same gap on main) are red on a failed last exit."""
    lane = "dev.crewhub.lane-watch"
    printed = mac_up(DONE_OK, **{lane: RUNNING, job: FAILED_AGENT})
    code, shown = Mac(tmp_path, printed, plists=(*BASES, lane)).status()
    assert code == 1 and f"{job}: failed" in shown


def test_on_a_mac_an_install_from_before_the_lane_watch_stays_green(tmp_path: Path) -> None:
    """No lane-watch plist: `not installed`, exit 0."""
    code, shown = Mac(tmp_path, mac_up(DONE_OK)).status()
    assert code == 0 and any(
        line.startswith("dev.crewhub.lane-watch: not installed") for line in shown
    )


def test_on_a_mac_a_failed_server_or_backup_timer_was_already_red_by_its_own_read(
    tmp_path: Path,
) -> None:
    """CL-776 (the coordinator on #1703): the other job kinds do not go through the jobs' line. The server is red on any state but active, and the backup timer asks `is-failed` itself."""
    mac = Mac(tmp_path / "server", mac_up(DONE_OK, **{"dev.crewhub.service": FAILED_AGENT}))
    code, shown = mac.status()
    assert code == 1 and shown[0] == "service: inactive"
    mac = Mac(tmp_path / "backup", mac_up(DONE_OK, **{"dev.crewhub.backup": FAILED_AGENT}))
    code, shown = mac.status()
    assert code == 1
