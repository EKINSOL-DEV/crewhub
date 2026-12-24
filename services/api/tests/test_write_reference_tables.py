"""Static checks for foreign-key vocabularies with a single migration seed."""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from crewhub_loops.auth import write_catalogue as cat

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import check_write_inventory as inventory  # noqa: E402
import write_roads as roads  # noqa: E402

TABLE = "delivery_reasons"


def _problems(
    *,
    source: str = "",
    extra: str = "",
    column: str = "id TEXT PRIMARY KEY",
    seed_path: str | None = None,
    suffix: str = "",
    replace: str | None = None,
    later: list[tuple[str, str]] | None = None,
) -> list[str]:
    scanner, _ = roads.fixture_scan({"domain/store": source})
    migrations = []
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE parent (id TEXT PRIMARY KEY)")
        for table, (path, names) in inventory.REFERENCE_SEEDS.items():
            schema = column if table == TABLE else "id TEXT PRIMARY KEY"
            conn.execute(f"CREATE TABLE {table} ({schema})")
            values = ", ".join(f"('{name}')" for name in names.split())
            seed = f"INSERT INTO {table} (id) VALUES {values};"
            conn.execute(seed)
            if table == TABLE:
                path = seed_path or path
                seed = (seed if replace is None else replace) + suffix
            migrations.append((path, seed))
        for table, seeds in inventory.LATER_SEEDS.items():
            for path, names in seeds:
                conn.execute(inventory.seed_of(table, names))
                migrations.append((path, inventory.seed_of(table, names)))
        if later is not None:
            migrations = [m for m in migrations if "ticket_history_fields" not in m[1]] + later
        conn.executescript(extra)
        return inventory.check_reference_tables(conn, scanner, migrations)


def test_only_four_fixed_names_have_migration_only_proof() -> None:
    assert set(inventory.REFERENCE_SEEDS) == {
        "automation_when_types",
        "owner_request_operations",
        "ticket_history_fields",
        "delivery_reasons",
    }
    assert not cat.PENDING.intersection(inventory.REFERENCE_SEEDS)
    assert _problems(source="def read(tx): tx.query('SELECT id FROM delivery_reasons')") == []


@pytest.mark.parametrize("table", sorted(inventory.REFERENCE_SEEDS))
def test_a_product_write_invalidates_the_exemption(table: str) -> None:
    source = f"def edit(tx): tx.execute('DELETE FROM main /* note */ . [{table}]')"
    assert _problems(source=source) == [f"{table}: application writer domain/store.py::edit"]


def test_a_trigger_without_an_application_caller_also_invalidates_the_exemption() -> None:
    assert _problems(
        extra="CREATE TRIGGER change AFTER INSERT ON parent BEGIN "
        "UPDATE /* note */ delivery_reasons SET id = 'changed'; END;"
    ) == ["delivery_reasons: trigger write from parent"]


@pytest.mark.parametrize(
    "action", ["ON UPDATE CASCADE", "ON DELETE SET NULL", "ON DELETE SET DEFAULT"]
)
def test_foreign_key_actions_can_write_the_child_without_a_trigger(action: str) -> None:
    assert _problems(column=f"id TEXT PRIMARY KEY REFERENCES parent(id) {action}") == [
        "delivery_reasons: trigger write from parent",  # the chain follows a reference too
        "delivery_reasons: mutating foreign key from parent",
    ]


def test_the_seed_file_and_every_statement_are_pinned_separately_from_the_final_rows() -> None:
    expected = [
        "delivery_reasons: expected only the original seed in 106_history_fields_delivery_reasons.sql"
    ]
    assert (
        _problems(seed_path="plugins/demo/migrations/106_history_fields_delivery_reasons.sql")
        == expected
    )
    assert _problems(suffix="UPDATE delivery_reasons SET id = id;") == expected
    assert _problems(replace="") == expected
    assert _problems(replace="INSERT INTO delivery_reasons (id) VALUES ('other');") == expected
    assert _problems(extra="DELETE FROM delivery_reasons WHERE id = 'planned';") == [
        "delivery_reasons: rows differ from the original seed"
    ]


def test_a_generated_column_is_still_an_extra_column() -> None:
    assert _problems(column="id TEXT PRIMARY KEY, extra TEXT AS (upper(id))") == [
        "delivery_reasons: expected only the id text primary key"
    ]


def test_a_name_added_later_is_that_word_from_that_file_after_the_first_seed() -> None:
    table = "ticket_history_fields"
    file, word = "128_history_attachment_removed.sql", "attachment.removed"
    second = ("131_history_comment_erased.sql", "comment.erased")
    last = ("132_plugin_statuses.sql", "plugin_status")
    assert inventory.LATER_SEEDS == {table: ((file, word), second, last)}
    path, names = inventory.REFERENCE_SEEDS[table]
    first, added = (path, inventory.seed_of(table, names)), (file, inventory.seed_of(table, word))
    then = [(name, inventory.seed_of(table, said)) for name, said in (second, last)]
    assert _problems(later=[first, added, *then]) == []
    files = f"{path} and {file} and {second[0]} and {last[0]}"
    expected = [f"{table}: expected only the original seed in {files}"]
    for wrong in (
        [first, (file, inventory.seed_of(table, "attachment.gone")), *then],  # another word
        [first, ("130_other.sql", added[1]), *then],  # another file
        [added, first, *then],  # another order
        [first, added],
        [first, added, *then, ("130_other.sql", inventory.seed_of(table, "one.more"))],
    ):
        assert _problems(later=wrong) == expected, wrong
