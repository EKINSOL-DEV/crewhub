"""CL-963: a command on the computer says in words that the disk is full, and shows no Python error."""

import io
import sqlite3

import pytest

from crewhub_loops.auth import agents_cli, hosts_cli, users_cli
from crewhub_loops.db.connection import Database
from crewhub_loops.fault_record import FULL_MAYBE_SAVED


def test_a_password_that_does_not_fit_on_the_disk(
    project_db: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = project_db
    monkeypatch.setattr(users_cli, "open_db", lambda: db)
    monkeypatch.setattr(users_cli, "close_db", lambda _db: None)
    monkeypatch.setattr(users_cli, "read_secret", lambda *_a, **_k: "not-a-real-one-1")
    assert users_cli.main(["create", "ann"]) == 0
    with db.write() as conn:
        conn.execute("CREATE TABLE filler (x)")
    pages = db.query_one("PRAGMA page_count")[0]
    with db.write() as conn:  # SQLite itself says that it is full
        conn.execute("INSERT INTO filler VALUES (zeroblob(8192))")
        conn.execute(f"PRAGMA max_page_count = {pages + 3}")
    capsys.readouterr()
    code = 0
    for _ in range(200):
        code = users_cli.main(["set-password", "ann"])
        if code:
            break
    said = capsys.readouterr().err.strip()
    assert (code, said) == (1, f"error: {FULL_MAYBE_SAVED[1]}")


@pytest.mark.parametrize("cli", [users_cli, hosts_cli, agents_cli])
@pytest.mark.parametrize("full", [True, False])
def test_every_command_and_only_for_a_full_disk(
    cli: object, full: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fails(*_: object, **__: object) -> None:
        fault = sqlite3.OperationalError("database or disk is full")
        fault.sqlite_errorcode = sqlite3.SQLITE_FULL if full else sqlite3.SQLITE_IOERR
        raise fault

    monkeypatch.setattr(cli, "open_db", fails)
    monkeypatch.setattr("sys.stdin", io.StringIO("0" * 64))
    argv = ["enroll", "--label", "one", "--digest-stdin"] if cli is hosts_cli else ["list"]
    if full:
        assert cli.main(argv) == 1  # type: ignore[attr-defined]
        assert capsys.readouterr().err.strip() == f"error: {FULL_MAYBE_SAVED[1]}"
    else:
        with pytest.raises(sqlite3.OperationalError):
            cli.main(argv)  # type: ignore[attr-defined]
