"""CL-955: an admin has the report written of a release whose report was given up after seven days."""

from collections.abc import Iterator
from contextlib import closing
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers_releases import release_out
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import activity, features, release_actions, releases, reports
from crewhub_loops.domain.features import RELEASE_REPORT
from crewhub_loops.timeutil import to_iso
from test_bundled_builtins import removal
from test_park_kept_every_writer import world
from test_release_report_recovery import PUBLISHED, _at
from test_report_system import _published_release, _report_after

WEEK = 7 * 24 * 60 * 60
NICK = Principal("nick", "user", "Nick", via="session", role="admin")


@pytest.fixture
def given_up(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Two releases whose reports were given up; `first` is the one that is due longest."""
    db, _ = world()
    with closing(db):
        features.set_feature(db, None, "demo", "releases", True, revision=0, actor_id="nick")
        made = []
        for number, second in ((1, 0), (2, 60)):
            _at(monkeypatch, second)
            monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
            made.append(_published_release(db, number, f"v{number}", ["Shipped"]))
            _report_after(db, made[-1])
        with db.write() as conn:
            conn.execute("UPDATE releases SET published_at = ?", (to_iso(PUBLISHED),))
        monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 5)
        for later in (1, 2):
            _at(monkeypatch, WEEK + later)
            assert not reports.retry_due_release_report(db, None)
        _at(monkeypatch, WEEK + 3600)
        yield SimpleNamespace(db=db, first=made[0], second=made[1])


def shown(db: Database, release: str) -> Any:
    return release_out(db, releases.get_release(db, release)).report_given_up


def kept(db: Database) -> list[Any]:
    """Everything a click may write."""
    tables = ("reports", "events", "audit_entries", "releases", "deliveries")
    return [[tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in tables]  # noqa: S608


def click(db: Database, release: str, who: Principal = NICK, bus: Bus | None = None) -> None:
    release_actions.write_given_up_report(db, bus, release, principal=who)


def test_the_release_that_was_asked_for_gets_its_report_once_with_its_own_date(
    given_up: SimpleNamespace,
) -> None:
    db, bus = given_up.db, Bus()
    since = shown(db, given_up.second)
    assert (since.since, since.blocked) == (to_iso(PUBLISHED.replace(day=8, second=32)), None)
    click(db, given_up.second, bus=bus)
    (report,) = db.query("SELECT * FROM reports")
    assert (report["source_ref"], report["title"]) == (given_up.second, "Release v2")
    assert (report["author_id"], report["created_at"]) == ("system", to_iso(PUBLISHED))
    assert activity.list_activity(db, limit=10, types=["reports"])[0] == []
    (line,) = db.query("SELECT * FROM audit_entries WHERE action = 'releases.report.write'")
    assert (line["actor_id"], line["target_id"]) == ("nick", given_up.second)
    assert shown(db, given_up.second) is None and shown(db, given_up.first) is not None
    before = kept(db)
    click(db, given_up.second, bus=bus)  # a second click
    reports.delete_report(db, None, "demo", report["number"], actor_id="nick", is_admin=True)
    gone = kept(db)
    click(db, given_up.second, bus=bus)  # a deleted report was a report too
    assert before != gone == kept(db) and bus.version == 1


def test_a_report_that_exists_meanwhile_is_enough(given_up: SimpleNamespace) -> None:
    db = given_up.db
    reports.create_report(
        db,
        None,
        "demo",
        actor_id="system",
        title="Original",
        summary="Saved another way",
        body=None,
        source="release",
        source_ref=given_up.first,
    )
    assert shown(db, given_up.first) is None
    before = kept(db)
    click(db, given_up.first)
    assert kept(db) == before


@pytest.mark.parametrize("why", ["plugin_removed", "switched_off", "archived"])
def test_the_page_and_the_refusal_say_what_is_in_the_way(
    given_up: SimpleNamespace, why: str
) -> None:
    db = given_up.db
    with db.write() as conn:
        if why == "plugin_removed":
            removal(conn, "r1", "release-report", 1)
        elif why == "archived":
            conn.execute("UPDATE projects SET archived_at = ?", (to_iso(PUBLISHED),))
        else:
            conn.execute(
                "UPDATE project_features SET value = 'false' WHERE key = ?", (RELEASE_REPORT,)
            )
    assert shown(db, given_up.first).blocked == why
    before = kept(db)
    with pytest.raises(ApiError) as refused:
        click(db, given_up.first)
    if why != "archived":  # an archived project refuses every write in its own words
        assert refused.value.detail == {"reason": why}
    assert kept(db) == before


def test_a_report_that_cannot_be_written_leaves_the_release_as_it_was(
    given_up: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = given_up.db
    before = kept(db)
    with monkeypatch.context() as full:
        full.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        with pytest.raises(ApiError) as refused:
            click(db, given_up.first)
    assert refused.value.detail == {"reason": "not_written"} and kept(db) == before
    click(db, given_up.first)
    assert db.query_one("SELECT source_ref FROM reports")[0] == given_up.first


@pytest.mark.parametrize(
    "who",
    [
        Principal("nick", "user", "Nick", via="cli", role="admin"),  # a terminal login
        Principal("nick", "user", "Nick", via="agent_key", role="admin"),
        Principal("mia", "user", "Mia", via="session", role="member"),
        Principal("mia", "user", "Mia", via="session", role="admin"),  # no admin any more
    ],
)
def test_only_an_admin_signed_in_here_can_ask(given_up: SimpleNamespace, who: Principal) -> None:
    with given_up.db.write() as conn:
        now = to_iso(PUBLISHED)
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('mia', 'user', 'Mia', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('mia', 'member', ?)", (now,)
        )
    before = kept(given_up.db)
    with pytest.raises(ApiError) as refused:
        click(given_up.db, given_up.first, who)
    assert refused.value.code == "forbidden" and kept(given_up.db) == before


def test_a_report_that_still_waits_is_not_given_up(
    given_up: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = given_up.db
    third = _published_release(db, 3, "v3", ["Shipped"])
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
    _report_after(db, third)
    assert shown(db, third) is None
    with pytest.raises(ApiError) as refused:
        click(db, third)
    assert refused.value.detail == {"reason": "not_given_up"}
