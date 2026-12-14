"""CL-491 (PR A): an install whose setup is CLOSED and whose owner id in force names no enabled admin SAYS that it has no owner: one line at the
start, and on the service profile the state word (never an id) in `XS/run/owner-state`, which `crewhub service status` reads. Nothing is refused
and nothing is written to the database. A normal install (an owner that exists, or setup still open) prints nothing new. In memory; the status
cases run the whole command with the recorder's fakes."""

import logging
import os
import stat
from pathlib import Path

import pytest

from crewhub_loops.auth import owner
from crewhub_loops.auth import setup_token as st
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings
from test_service_commands import (
    fake_tools,  # noqa: F401  (the autouse fixture: the status cases find no real tool)
)
from test_service_status_probe import PROBE, WHEN, linux, main_lines, props, run_status


def _settings(tmp_path: Path, owner_id: str, *, service: bool) -> Settings:
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    return Settings(
        state_dir=tmp_path,
        socket_path=run / "api.sock",
        owner_user_id=owner_id,
        service_profile=service,
    )


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.auth.owner"]


def _meta(db: Database) -> list[tuple[str, str]]:
    return [
        (r["key"], r["value"]) for r in db.conn.execute("SELECT key, value FROM meta ORDER BY key")
    ]


def test_a_service_install_closed_by_system_with_no_owner_says_it_once_and_writes_only_the_word(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # `project_db`: the admin `ada` was inserted before setup, so the users trigger closed setup by `system` (migration 035): no person completed it
    assert (
        st.get(project_db, st.STATE) == "closed" and st.get(project_db, st.COMPLETED_BY) == "system"
    )
    settings = _settings(tmp_path, "the-code-default", service=True)
    before = _meta(project_db)
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
        assert owner.announce(project_db, settings) == "none"
    assert _lines(caplog) == [owner.NONE_SERVICE]
    assert owner.NONE_SERVICE == (
        "this install has no owner: restarting, renaming and confirming agents are off. An admin of this install names the owner on this computer"
        " with: crewhub service owner <id>"
    )
    state = tmp_path / "run" / owner.STATE_FILE
    assert state.read_bytes() == b"none\n"  # the word alone: no id
    assert stat.S_IMODE(os.lstat(state).st_mode) == 0o600
    assert _meta(project_db) == before  # nothing written to the database
    assert settings.owner_user_id == "the-code-default"  # and nothing adopted


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("", "missing"),
        ("UPDATE users SET role = 'member' WHERE principal_id = 'ada'", "not an admin"),
        ("UPDATE users SET disabled = 1 WHERE principal_id = 'ada'", "disabled"),
    ],
)
def test_a_server_install_says_why_its_configured_owner_is_no_owner_and_writes_no_file(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture, change: str, why: str
) -> None:
    if change:
        with project_db.write() as conn:
            conn.execute(change)
    owner_id = "ada" if change else "nobody-here"
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
        assert owner.announce(project_db, _settings(tmp_path, owner_id, service=False)) == "none"
    assert _lines(caplog) == [
        f"this install has no owner: CHL_OWNER_USER_ID names no enabled admin here ({why}). Set it to the id of an enabled admin and restart."
    ]
    assert owner_id not in _lines(caplog)[0]  # the id itself is not printed
    assert not (tmp_path / "run" / owner.STATE_FILE).exists()


def test_a_normal_install_prints_nothing_new(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="crewhub_loops.auth.owner"):
        # a server install whose configured owner is an enabled admin
        assert owner.announce(project_db, _settings(tmp_path, "ada", service=False)) == "present"
        # a service install whose setup a person completed: that person is the owner
        with project_db.write() as conn:
            st.put(conn, st.COMPLETED_BY, "ada")
        assert (
            owner.announce(project_db, _settings(tmp_path, "the-code-default", service=True))
            == "present"
        )
    assert _lines(caplog) == []
    assert (tmp_path / "run" / owner.STATE_FILE).read_bytes() == b"present\n"


def test_an_install_whose_setup_is_open_waits_as_before_and_says_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from conftest import runner

    db = Database(":memory:")
    runner.migrate(db.conn)  # wholly empty: migration 035 opens setup
    assert st.get(db, st.STATE) == "open"
    with caplog.at_level(logging.DEBUG, logger="crewhub_loops.auth.owner"):
        assert (
            owner.announce(db, _settings(tmp_path, "the-code-default", service=True))
            == "setup-open"
        )
        assert (
            owner.announce(db, _settings(tmp_path, "the-code-default", service=False))
            == "setup-open"
        )
    assert _lines(caplog) == []


def _say_in_a_thread(db: Database, settings: Settings) -> tuple[bool, object]:
    """Run `announce` in a thread that a test can give up on: a blocking open would leave it alive."""
    import threading

    result: list[object] = []
    worker = threading.Thread(
        target=lambda: result.append(owner.announce(db, settings)), daemon=True
    )
    worker.start()
    worker.join(5)
    return worker.is_alive(), (result[0] if result else None)


@pytest.mark.parametrize("kind", ["fifo", "regular"])
def test_something_at_the_temporary_name_never_hangs_the_start_and_leaves_no_stale_word(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    settings = _settings(tmp_path, "the-code-default", service=True)
    run = tmp_path / "run"
    (run / owner.STATE_FILE).write_bytes(b"present\n")  # an earlier start's word
    temp = run / f".{owner.STATE_FILE}.{os.getpid()}.tmp"
    if kind == "fifo":
        os.mkfifo(temp, 0o600)  # no reader: a plain open for writing would block forever
    else:
        temp.write_bytes(b"someone else's\n")
        os.chmod(temp, 0o644)
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
        hanging, word = _say_in_a_thread(project_db, settings)
    assert not hanging and word == "none"
    assert _lines(caplog) == [
        owner.NONE_SERVICE,
        f"{owner.UNWRITTEN}: {owner.LEFT[True]}",
    ]  # the start line is still said
    assert not (run / owner.STATE_FILE).exists()  # the old word is gone: status prints nothing new
    if (
        kind == "regular"
    ):  # the file at the temporary name is not ours: untouched, ITS mode kept, never published
        assert (
            temp.read_bytes() == b"someone else's\n"
            and stat.S_IMODE(os.lstat(temp).st_mode) == 0o644
        )


@pytest.mark.parametrize("step", ["write", "replace"])
def test_a_write_that_fails_after_the_create_leaves_no_temporary_file(
    project_db: Database,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    settings = _settings(tmp_path, "the-code-default", service=True)
    run = tmp_path / "run"
    (run / owner.STATE_FILE).write_bytes(b"present\n")

    def broken(*_a: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(owner.os, step, broken)
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
        assert owner.announce(project_db, settings) == "none"
    monkeypatch.undo()
    assert _lines(caplog) == [owner.NONE_SERVICE, f"{owner.UNWRITTEN}: {owner.LEFT[True]}"]
    assert (
        sorted(p.name for p in run.iterdir()) == []
    )  # neither the temporary file nor the old word is left


def test_a_check_that_cannot_be_read_removes_an_old_word_and_never_raises(
    project_db: Database,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3

    settings = _settings(tmp_path, "the-code-default", service=True)
    (tmp_path / "run" / owner.STATE_FILE).write_bytes(b"none\n")  # an earlier start said none

    def locked(*_a: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(owner, "owner_state", locked)
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
        assert owner.announce(project_db, settings) is None
    assert _lines(caplog) == [f"{owner.UNREADABLE}: {owner.LEFT[True]}"]
    assert not (tmp_path / "run" / owner.STATE_FILE).exists()


def test_a_state_file_that_cannot_be_removed_is_said_as_such(
    project_db: Database,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-491 (PR B, carried over from A's review): the removal is best effort; the line says what happened."""
    import sqlite3

    settings = _settings(tmp_path, "the-code-default", service=True)
    run = tmp_path / "run"
    (run / owner.STATE_FILE).write_bytes(b"none\n")
    os.chmod(
        run, 0o500
    )  # the run folder lost its write permission: neither a new file nor a removal is possible

    def locked(*_a: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    try:
        with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
            assert (
                owner.announce(project_db, settings) == "none"
            )  # the write fails: the word cannot be published
            monkeypatch.setattr(owner, "owner_state", locked)
            assert (
                owner.announce(project_db, settings) is None
            )  # the check fails: the old word cannot be removed
    finally:
        os.chmod(run, 0o700)
    assert _lines(caplog) == [
        owner.NONE_SERVICE,
        f"{owner.UNWRITTEN}: {owner.LEFT[False]}",
        f"{owner.UNREADABLE}: {owner.LEFT[False]}",
    ]
    assert (run / owner.STATE_FILE).read_bytes() == b"none\n"  # still there, and the log says so


# --- `crewhub service status`: one red line only when the server said `none`; else exactly what it printed before


def _status(tmp_path: Path, content: bytes | None) -> tuple[int, list[str], list[str]]:
    home, run, lay, manifest = linux(tmp_path)
    run.when_has("show", PROBE, out=props("inactive", "success", 0, WHEN))
    (lay.xs / "run").mkdir(parents=True, exist_ok=True)
    if content is not None:
        (lay.xs / "run" / "owner-state").write_bytes(content)
    code, shown = run_status(home, run, manifest)
    before = [*main_lines(manifest, lay), f"team probe: ran well, last run at {WHEN}"]
    return code, shown, before


def test_status_with_no_owner_prints_the_one_line_and_is_red(tmp_path: Path) -> None:
    code, shown, before = _status(tmp_path, b"none\n")
    assert shown[: len(before)] == before
    assert shown[len(before)] == (
        "owner: NONE: restarting, renaming and confirming agents are off; name one on this computer with: crewhub service owner <id>"
    )
    assert "RED: the install has no owner" in shown and code != 0


@pytest.mark.parametrize(
    "content", [None, b"present\n", b"setup-open\n", b"none", b"none\nnone\n", b"NONE\n", b""]
)
def test_status_of_a_normal_install_or_an_unreadable_word_prints_nothing_new(
    tmp_path: Path, content: bytes | None
) -> None:
    code, shown, before = _status(tmp_path, content)
    assert code == 0 and not any(line.startswith("owner:") or "no owner" in line for line in shown)
    assert shown[: len(before)] == before


def test_status_ignores_a_link_in_place_of_the_file(tmp_path: Path) -> None:
    home, run, lay, manifest = linux(tmp_path)
    run.when_has("show", PROBE, out=props("inactive", "success", 0, WHEN))
    (lay.xs / "run").mkdir(parents=True, exist_ok=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"none\n")
    (lay.xs / "run" / "owner-state").symlink_to(elsewhere)
    code, shown = run_status(home, run, manifest)
    assert code == 0 and not any(line.startswith("owner:") for line in shown)


def test_on_the_service_profile_the_word_follows_the_browser_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real app (in memory, the generic seed): `setup-open` at the start, `present` as soon as the first account is made; no restart needed."""
    from fastapi.testclient import TestClient

    from conftest import TEST_HOME
    from crewhub_loops.api.main import create_app

    monkeypatch.setenv("CHL_LEAD_NAME", "atlas")
    monkeypatch.setenv("CHL_LEAD_SESSION", "s1")
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)
    # the setup ADOPTS the first account as the owner, in the process environment too (`owner.adopt`): set through monkeypatch, so it is put back
    monkeypatch.setenv("CHL_OWNER_USER_ID", "the-code-default")
    run = tmp_path / "run"
    run.mkdir()
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=Path(__file__).resolve().parents[3] / "config" / "generic",
        socket_path=run / "api.sock",
        service_profile=True,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(
        app, base_url="http://localhost", headers={"origin": settings.public_url}
    ) as client:
        assert (run / owner.STATE_FILE).read_bytes() == b"setup-open\n"
        code, _ = st.issue(app.state.chl.db)
        made = client.post(
            "/api/setup/admin",
            json={"token": code, "id": "someone", "name": "Someone", "password": "correct horse"},
        )
        assert made.status_code in (200, 201), made.text
        assert (run / owner.STATE_FILE).read_bytes() == b"present\n"


def test_cl752_the_built_in_owner_id_names_no_one_and_a_user_who_carries_it_is_never_the_owner(
    project_db: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CL-752: with NO `CHL_OWNER_USER_ID`, the built-in owner id is the reserved value that names no one; every road that makes a principal
    refuses it (test_owner_unset_roads.py); and a hand-made database that HOLDS an enabled admin of that id still has no owner: the reason `reserved`,
    said loudly at the start, never a user who only happens to carry the id (the invariant)."""
    from crewhub_loops.domain.agent_validation import owner_problem
    from crewhub_loops.ids import OWNER_UNSET
    from crewhub_loops.seed.config_loader import _RESERVED

    monkeypatch.delenv("CHL_OWNER_USER_ID", raising=False)
    default = Settings().owner_user_id
    assert default == OWNER_UNSET == "owner-unset"
    assert (
        default in _RESERVED and default in owner.NOT_OWNERS
    )  # the seed and the owner check; setup, users and agents refuse it last on their own roads (test_owner_unset_roads.py)
    assert (
        owner_problem(project_db, default) == "missing"
    )  # no database holds it: no owner, as for any id nobody bears
    with (
        project_db.write() as conn
    ):  # a hand-made or adopted database: written past every road's refusal
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'x', '2026-01-01T00:00:00Z')",
            (default,),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', '2026-01-01T00:00:00Z')",
            (default,),
        )
    assert owner_problem(project_db, default) == "reserved"
    settings = _settings(tmp_path, default, service=False)
    assert owner.owner_state(project_db, settings) == ("none", "reserved")
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.auth.owner"):
        assert owner.announce(project_db, settings) == "none"
    assert _lines(caplog) == [owner.NONE_SERVER.format(why="a reserved id, never an owner")]
