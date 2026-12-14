"""Speed-up D: the app's start (`backup_gate.migrate`) gets a copy of a database that was migrated and settled ONCE per process (`conftest.settled_template`). Two things must stay true:
the copy is exactly what the real fresh path makes, and no test can see what another one wrote into its copy."""

import sqlite3

import conftest
from crewhub_loops import backup_gate
from crewhub_loops.db import migrate as runner
from crewhub_loops.settings import Settings


def _dump(conn: sqlite3.Connection) -> list[str]:
    return list(conn.iterdump())


def test_the_settled_copy_is_the_chain_copy_with_the_seeded_account_settled() -> None:
    expected = sqlite3.connect(":memory:")
    conftest.template().backup(
        expected
    )  # the chain, pinned to the real runner by test_migration_chain
    runner.settle_seeded_account(
        expected
    )  # what a fresh start does after the migrations (the real function)
    got = sqlite3.connect(":memory:")
    version = backup_gate.migrate(got, Settings(_env_file=None))
    assert _dump(got) == _dump(expected)
    assert version == runner.current_version(expected) == runner.current_version(got)
    assert (
        got.execute(
            "SELECT count(*) FROM claude_accounts WHERE id = ?", (runner.SEEDED_ACCOUNT[0],)
        ).fetchone()[0]
        == 0
    )


def test_a_copy_is_private_to_its_test_and_the_template_is_never_written() -> None:
    first = sqlite3.connect(":memory:")
    backup_gate.migrate(first, Settings(_env_file=None))
    first.execute("INSERT INTO claude_accounts (id, label, config_dir) VALUES (99, 'mine', '/x')")
    first.commit()
    second = sqlite3.connect(":memory:")
    backup_gate.migrate(second, Settings(_env_file=None))
    assert second.execute("SELECT count(*) FROM claude_accounts WHERE id = 99").fetchone()[0] == 0
    assert (
        conftest.settled_template()
        .execute("SELECT count(*) FROM claude_accounts WHERE id = 99")
        .fetchone()[0]
        == 0
    )
