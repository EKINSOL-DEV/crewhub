"""The old launcher runs the incoming API's migration before it restarts the jobs."""

import json
import os
import plistlib
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import crewhub_loops
from crewhub_loops import serve, service_handoff
from crewhub_loops.settings import Settings

INSTALL = "1234567890abcdef1234"
RELEASE = "v2+" + "b" * 40
JOBS = ("service", "host-watch", "postman-watch", "lane-watch")
HOME = Path("/home/test")
AGENTS = HOME / "Library/LaunchAgents"


@pytest.fixture
def candidate(monkeypatch: pytest.MonkeyPatch):
    # The installed launcher passes the service config directory, but no lab suffix.
    monkeypatch.delenv("CREWHUB_LAB_SUFFIX", raising=False)
    settings = Settings(
        service_profile=True,
        service_dir=HOME / ".local/share/crewhub-loops",
        service_config_dir=HOME / ".config/crewhub-loops",
        state_dir=HOME / ".local/state/crewhub-loops/state",
        install_id=INSTALL,
        release_id=RELEASE,
        owner_lock_fd=7,
    )
    monkeypatch.setattr(serve, "Settings", lambda: settings)
    runtime = SimpleNamespace(platform="darwin", argv=["serve", "--migrate-only"], exit=sys.exit)
    monkeypatch.setattr(serve, "sys", runtime)
    monkeypatch.setattr(serve, "refuse_newer_database", lambda _: None)
    state = SimpleNamespace(now=0.0, events=[], gone_at={}, unloaded=set(), error=None)
    state.settings = settings

    def manifest(**over):
        body = {"v": 1, "install_id": INSTALL, "release": "v1+" + "a" * 40, "next": RELEASE}
        state.json = json.dumps({**body, **over}).encode()

    def agent(suffix="", *, marked=True, **over):
        label = "dev.crewhub.service" + (f".{suffix}" if suffix else "")
        body = {
            "Label": label,
            "ProgramArguments": [str(settings.service_dir / "bin/crewhub-launch")],
            "EnvironmentVariables": {"HOME": str(HOME), "CREWHUB_LAB_SUFFIX": suffix},
        }
        xml = plistlib.dumps({**body, **over})
        if marked:
            marker = b"<!-- crewhub-service: written by `crewhub service install` -->\n"
            xml = xml.replace(b"<plist ", marker + b"<plist ", 1)
        state.plist_path = AGENTS / f"{label}.plist"
        state.xml = xml

    def read_private(path: Path, limit: int, *, plist: bool = False) -> bytes:
        assert state.events == ["locked"]
        if plist:
            if path != state.plist_path:
                raise FileNotFoundError(path)
            data = state.xml
        else:
            assert path == settings.service_config_dir / "service.json"
            data = state.json
        assert len(data) <= limit
        return data

    def take(settings):
        assert settings.owner_lock_fd == 7
        state.events.append("locked")
        return SimpleNamespace(release=lambda: state.events.append("released"))

    def sleep(seconds):
        assert 0 < seconds <= 30 - state.now
        state.now += seconds

    def launchctl(argv, *, timeout, **kwargs):
        assert state.events == ["locked"]
        assert 0 < timeout <= min(3.0, 30 - state.now)
        assert kwargs["shell"] is False
        if state.error == "timeout":
            raise subprocess.TimeoutExpired(argv, timeout)
        tool, verb, target = argv
        assert (tool, verb) == ("/bin/launchctl", "print")
        if state.error:
            return subprocess.CompletedProcess(argv, state.error, "", "")
        if state.now < state.gone_at[target]:
            return subprocess.CompletedProcess(argv, 0, "state = not running", "")
        state.unloaded.add(target)
        return subprocess.CompletedProcess(argv, 113, "", "")

    def migrate(settings):
        assert state.unloaded == set(state.gone_at)
        state.events.append(("migrated", state.now))

    def no_bind(*args, **kwargs):
        pytest.fail("the update candidate must never bind a listener")

    state.manifest = manifest
    state.agent = agent
    manifest()
    agent()
    monkeypatch.setattr(serve.owner_lock, "take_for", take)
    state.migrate_only = serve.migrate_only
    monkeypatch.setattr(serve, "migrate_only", migrate)
    monkeypatch.setattr(serve, "bind_tcp", no_bind)
    monkeypatch.setattr(serve, "bind_unix", no_bind)
    monkeypatch.setattr(service_handoff, "_read_private", read_private)
    monkeypatch.setattr(service_handoff.subprocess, "run", launchctl)
    clock = SimpleNamespace(monotonic=lambda: state.now, sleep=sleep)
    monkeypatch.setattr(service_handoff, "time", clock)
    return state


@pytest.mark.parametrize("suffix", ["", "lab-1"])
def test_candidate_waits_under_lock_until_all_four_labels_are_gone(candidate, suffix):
    if suffix:
        candidate.manifest(label_suffix=suffix)
        candidate.agent(suffix)
    tail = f".{suffix}" if suffix else ""
    candidate.gone_at = {
        f"gui/{os.getuid()}/dev.crewhub.{job}{tail}": when
        for job, when in zip(JOBS, (0, 1, 2, 4), strict=True)
    }
    serve.main()
    assert candidate.events == ["locked", ("migrated", 4), "released"]


def test_retiring_labels_share_one_deadline_and_timeout_before_migration(candidate):
    candidate.gone_at = {
        f"gui/{os.getuid()}/dev.crewhub.{job}": when
        for job, when in zip(JOBS, (0, 10, 20, 31), strict=True)
    }
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == 6 and candidate.now == 30
    assert candidate.events == ["locked", "released"]


@pytest.mark.parametrize("platform,profile", [("linux", True), ("darwin", False)])
def test_other_migrations_never_query_launchd(candidate, monkeypatch, platform, profile):
    def unexpected(_settings):
        pytest.fail("the launchd handoff is only for macOS service updates")

    # Fail even a lazy import without a call, despite the fixture importing the helper.
    assert "service_handoff" not in vars(serve)
    monkeypatch.setattr(service_handoff, "wait_for_launchd", unexpected)
    monkeypatch.delattr(crewhub_loops, "service_handoff")
    monkeypatch.setitem(sys.modules, "crewhub_loops.service_handoff", None)
    monkeypatch.setattr(serve.sys, "platform", platform)
    candidate.settings.service_profile = profile
    serve.main()
    assert candidate.events == ["locked", ("migrated", 0), "released"]


@pytest.mark.parametrize(
    "change", [{"label_suffix": "a/b"}, {"install_id": "f" * 16}, {"next": "v3+" + "c" * 40}]
)
def test_candidate_refuses_an_invalid_or_unrelated_manifest_before_probing(candidate, change):
    candidate.manifest(**change)
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == 6
    assert candidate.events == ["locked", "released"]


@pytest.mark.parametrize("change", [{}, {"label_suffix": "lab-2"}])
def test_missing_or_wrong_suffix_cannot_skip_a_lab_service(candidate, change):
    candidate.agent("lab-1")
    candidate.manifest(**change)
    # The real watchers are still retiring. All four wrong labels would return 113.
    wrong = ".lab-2" if change else ""
    candidate.gone_at = {
        f"gui/{os.getuid()}/dev.crewhub.{job}{suffix}": delay
        for job in JOBS
        for suffix, delay in ((".lab-1", 4), (wrong, 0))
    }
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == 6 and candidate.events == ["locked", "released"]
    assert not candidate.unloaded and candidate.now == 0


@pytest.mark.parametrize(
    "change",
    [
        {"marked": False},
        {"Label": "dev.crewhub.service.other"},
        {"ProgramArguments": ["/elsewhere/bin/crewhub-launch"]},
        {"EnvironmentVariables": {"HOME": "/elsewhere", "CREWHUB_LAB_SUFFIX": "lab-1"}},
        {"EnvironmentVariables": {"HOME": str(HOME), "CREWHUB_LAB_SUFFIX": ""}},
    ],
)
def test_candidate_rejects_an_unmarked_or_mismatched_agent(candidate, change):
    candidate.manifest(label_suffix="lab-1")
    candidate.agent("lab-1", **change)
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == 6 and candidate.events == ["locked", "released"]


def test_ambiguous_launchctl_result_is_not_confirmation_of_unload(candidate):
    candidate.error = 1
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == 6 and candidate.now == 0
    assert candidate.events == ["locked", "released"]


def test_late_final_unloaded_answer_cannot_authorize_migration(candidate, monkeypatch):
    candidate.gone_at = {f"gui/{os.getuid()}/dev.crewhub.{job}": 0 for job in JOBS}
    probe = service_handoff.subprocess.run

    def late_answer(argv, **kwargs):
        result = probe(argv, **kwargs)
        if argv[-1].endswith(".lane-watch"):
            candidate.now = 30.01
        return result

    monkeypatch.setattr(service_handoff.subprocess, "run", late_answer)
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == serve.EXIT_REFUSED
    assert candidate.unloaded == set(candidate.gone_at)
    assert candidate.events == ["locked", "released"]


def test_hung_launchctl_refuses_with_recovery_advice(candidate, caplog):
    candidate.error = "timeout"
    with pytest.raises(SystemExit) as exc:
        serve.main()
    assert exc.value.code == serve.EXIT_REFUSED
    assert candidate.events == ["locked", "released"]
    assert "crewhub service restart" in caplog.text
    assert str(candidate.settings.service_config_dir) not in caplog.text


def test_unloaded_agents_reach_the_existing_migration_path(candidate, monkeypatch):
    class MemoryDatabase:
        def __init__(self, path, *, busy_timeout_ms):
            assert candidate.unloaded == set(candidate.gone_at)
            self.conn = sqlite3.connect(":memory:", isolation_level=None)

        @contextmanager
        def exclusive(self, _reason):
            yield self.conn

        def close(self):
            self.conn.close()

    def migrate(conn, settings, directory):
        assert candidate.events == ["locked"] and settings is candidate.settings
        conn.execute("PRAGMA user_version = 1")
        candidate.version = conn.execute("PRAGMA user_version").fetchone()[0]
        return candidate.version

    candidate.gone_at = {f"gui/{os.getuid()}/dev.crewhub.{job}": 0 for job in JOBS}
    monkeypatch.setattr(serve.has_run, "Database", MemoryDatabase)
    monkeypatch.setattr(serve.backup_gate, "migrate", migrate)
    monkeypatch.setattr(serve, "migrate_only", candidate.migrate_only)
    serve.main()
    assert candidate.now == 0 and candidate.events == ["locked", "released"]
    assert candidate.version == 1
