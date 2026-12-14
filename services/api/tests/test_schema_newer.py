"""CL-292 P1: an older program refuses a database made by a newer one, the one allowance is the
exact string `1`, and only compose.omarchy.yaml passes it into a container."""

import hashlib
import logging
import re
import sqlite3
from pathlib import Path

import pytest

from crewhub_loops import serve
from crewhub_loops.auth.cli_common import open_db
from crewhub_loops.db.connection import Database
from crewhub_loops.db.drain import main as drain_main
from crewhub_loops.db.migrate import ALLOW_NEWER_ENV, SchemaNewer, discover, guard_schema, migrate
from crewhub_loops.settings import Settings
from public_copy import IS_PRIVATE_COPY, REPO, private_path


def newer_database() -> tuple[Database, int, int]:
    """A database migrated by the REAL runner, then marked as made by a newer version."""
    db = Database(":memory:")
    known = migrate(db.conn)
    db.conn.execute(f"PRAGMA user_version = {known + 2}")
    return db, known, known + 2


def test_the_real_runner_refuses_a_newer_database_and_the_allowance_is_exactly_one(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db, known, have = newer_database()
    monkeypatch.delenv(ALLOW_NEWER_ENV, raising=False)
    with pytest.raises(SchemaNewer) as refused:
        migrate(db.conn)
    sentence = str(refused.value)
    assert f"schema {have}" in sentence and f"knows schema {known}" in sentence
    assert "Nothing was changed" in sentence and "\n" not in sentence
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == have  # untouched
    for not_one in ("true", "0", "", "1 "):  # only the exact string counts
        monkeypatch.setenv(ALLOW_NEWER_ENV, not_one)
        with pytest.raises(SchemaNewer):
            migrate(db.conn)
    monkeypatch.setenv(ALLOW_NEWER_ENV, "1")
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.db.migrate"):
        assert migrate(db.conn) == have  # starts, changes nothing
    loud = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(loud) == 1 and "ONLY for a rollback" in loud[0] and "starting anyway" in loud[0]
    # the leftover setting is visible at every start, also when the database is NOT newer
    # (the guard itself: a fresh in-memory database goes through conftest's template, not the runner)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.db.migrate"):
        guard_schema(known, known)
    assert any("nothing is being allowed" in r.getMessage() for r in caplog.records)
    # a scratch database at schema 0 is never refused, with or without the setting
    guard_schema(0, known, allowed=False)


def test_a_newer_database_is_refused_before_any_write_by_serve_and_by_every_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(ALLOW_NEWER_ENV, raising=False)
    path = tmp_path / "crewhub.db"
    conn = sqlite3.connect(path)  # a classic (DELETE journal) database made by a newer version
    conn.execute(f"PRAGMA user_version = {len(discover()) + 1}")
    conn.execute("CREATE TABLE x (a)")
    conn.commit()
    conn.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    settings = Settings(state_dir=tmp_path, db_path=path)
    # the look of serve.main: exit 3, ONE sentence, the file byte-identical, no side file
    with caplog.at_level(logging.ERROR, logger="crewhub_loops.serve"):
        with pytest.raises(SystemExit) as stopped:
            serve.refuse_newer_database(settings)
    assert stopped.value.code == 3 and caplog.text.count("REFUSED") == 1
    # the constructor of Database checks BEFORE its WAL pragma (which would change the file), so a
    # tool that skips the look is refused too, and the journal mode is still the old one
    with pytest.raises(SchemaNewer):
        Database(path)
    # every command-line tool: the sentence on stderr and exit 3
    with pytest.raises(SystemExit) as tool:
        open_db(settings)
    assert tool.value.code == 3
    # the drain check is a tool too: a newer database is exit 3, never "drained"
    assert drain_main(["--db", str(path)]) == 3
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["crewhub.db"]
    # a missing file is not created by the look; the allowance passes; only the exact string counts
    serve.refuse_newer_database(Settings(state_dir=tmp_path, db_path=tmp_path / "none.db"))
    assert not (tmp_path / "none.db").exists()
    serve.refuse_newer_database(Settings(state_dir=tmp_path, db_path=path, allow_newer_schema="1"))
    with pytest.raises(SystemExit):
        serve.refuse_newer_database(
            Settings(state_dir=tmp_path, db_path=path, allow_newer_schema="true")
        )
    # a WAL database: the main file's content is untouched (the look may touch the -shm side file,
    # said in docs/deploy.md); the refusal is the same
    wal = tmp_path / "wal.db"
    c2 = sqlite3.connect(wal)
    c2.execute("PRAGMA journal_mode = WAL")
    c2.execute(f"PRAGMA user_version = {len(discover()) + 2}")
    c2.execute("CREATE TABLE y (a)")
    c2.commit()
    c2.close()
    wal_before = hashlib.sha256(wal.read_bytes()).hexdigest()
    with pytest.raises(SystemExit):
        serve.refuse_newer_database(Settings(state_dir=tmp_path, db_path=wal))
    assert hashlib.sha256(wal.read_bytes()).hexdigest() == wal_before
    # a look that FAILS is logged and does not turn the start into a refusal or skip the real check
    caplog.clear()
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database" * 50)
    with caplog.at_level(logging.WARNING, logger="crewhub_loops.serve"):
        serve.refuse_newer_database(Settings(state_dir=tmp_path, db_path=broken))
    assert "could not look at the database" in caplog.text


def test_only_compose_omarchy_passes_the_allowance_into_a_container() -> None:
    named = set()
    for path in REPO.glob("compose*.yaml"):
        if path.name == "compose.omarchy.yaml":
            path = private_path(path.name)
        if re.search(r"CHL_ALLOW_NEWER_SCHEMA", path.read_text()):
            named.add(path.name)
    for path in REPO.glob("scripts/install*.sh"):
        if path.name != "install-smoke.sh":
            assert "CHL_ALLOW_NEWER_SCHEMA" not in path.read_text(), path.name
    for path in REPO.glob("infra/**/*"):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith(("infra/user/", "infra/release-job/")):
            path = private_path(rel)
        assert "CHL_ALLOW_NEWER_SCHEMA" not in path.read_text(errors="ignore"), rel
    if not IS_PRIVATE_COPY:
        assert not named
        return
    omarchy = private_path("compose.omarchy.yaml").read_text()
    assert named == {"compose.omarchy.yaml"}
    assert "CHL_ALLOW_NEWER_SCHEMA: ${CHL_ALLOW_NEWER_SCHEMA:-}" in omarchy  # empty = refuse


@pytest.mark.parametrize("name", ["install.sh", "scripts/install-smoke.sh"])
def test_the_installers_never_pass_the_allowance(name: str) -> None:
    assert "CHL_ALLOW_NEWER_SCHEMA" not in private_path(name).read_text(), name


def test_the_marked_empty_database_and_the_dry_run_respect_a_newer_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(The container install's restore checkpoint, the third road this test once covered, is retired: CL-672 step 2.)"""
    from crewhub_loops.seed.importer import plan_readonly

    monkeypatch.delenv(ALLOW_NEWER_ENV, raising=False)
    # an EMPTY in-memory database marked newer is not given the template copy: the real guard runs
    marked = Database(":memory:")
    marked.conn.execute(
        f"PRAGMA user_version = {len(discover()) + 1}"
    )  # one past this release (it was a fixed 99: 099 made it the head)
    with pytest.raises(SchemaNewer):
        migrate(marked.conn)
    # `crewhub-seed --import-missing --dry-run` reads read-only and says the same sentence (exit 3)
    newer = tmp_path / "newer.db"
    conn = sqlite3.connect(newer)
    conn.execute(f"PRAGMA user_version = {len(discover()) + 1}")
    conn.execute("CREATE TABLE x (a)")
    conn.commit()
    conn.close()
    with pytest.raises(SchemaNewer):
        plan_readonly(newer, REPO / "config")
