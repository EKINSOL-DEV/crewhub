"""Compare the dormant composer with the report written for a synthetic published release."""

from collections.abc import Iterator

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import reports
from crewhub_loops.domain.features import RELEASES
from crewhub_loops.domain.tx import dumps
from release_report_candidate.compose import Report, compose
from test_report_system import _published_release, _report_after, _world

STAMP = "2026-03-01T23:59:59.999Z"


@pytest.fixture
def db() -> Iterator[Database]:
    database = _world()
    try:
        with database.write() as conn:
            conn.execute(
                "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
                " SELECT id, ?, 'true', 1, ?, 'lead' FROM projects WHERE slug = 'demo'",
                (RELEASES, STAMP),
            )
        yield database
    finally:
        database.close()


def candidate(db: Database, release_id: str) -> Report:
    """Core's facts boundary. No release row, raw titles or write context leave it."""
    release = db.query_one(
        "SELECT version, title, number, published_at FROM releases WHERE id = ?", (release_id,)
    )
    assert release is not None
    label = release["version"] or release["title"] or f"#{release['number']}"
    members = db.query(
        "SELECT key, title FROM release_tickets WHERE release_id = ? ORDER BY position",
        (release_id,),
    )
    return compose(
        label=reports.copied(label, 10_000),
        day=release["published_at"][:10],
        count=len(members),
        members=tuple(
            (reports.plain(row["key"], 10_000), reports.copied(row["title"], 10_000))
            for row in members[: reports.FACTS_SHOWN]
        ),
    )


def matches_saved(db: Database, release_id: str, report: Report, bullets: tuple[str, ...]) -> None:
    (saved,) = db.query("SELECT * FROM reports")
    assert (saved["source"], saved["source_ref"], saved["author_id"]) == (
        "release",
        release_id,
        "system",
    )
    assert (saved["title"], saved["summary"]) == (report.title, report.summary)
    body, _ = reports.facts_body(list(report.lines), list(bullets))
    assert saved["body_json"] == dumps(body)
    assert saved["body_text"] == "\n".join((*report.lines, *bullets))
    assert len(db.query("SELECT seq FROM events WHERE type = 'report.created'")) == 1


@pytest.mark.parametrize("count", [0, 1, 2, 50, 51])
def test_the_composer_matches_one_stored_report_across_the_list_boundary(db: Database, count: int):
    titles = [f"Part {count - i}" for i in range(count)]
    release = _published_release(db, 1, "1.2.3", titles)
    with db.write() as conn:
        conn.execute("UPDATE releases SET published_at = ? WHERE id = ?", (STAMP, release))
    copy = candidate(db, release)
    assert (
        copy.lines[0]
        == f"Release 1.2.3 was published on 2026-03-01 (UTC) with {count} ticket{'' if count == 1 else 's'}."
    )
    assert len(copy.bullets) == min(count, 50)
    assert copy.lines[1:] == (("And 1 more.",) if count == 51 else ())
    _report_after(db, release)
    _report_after(db, release)
    matches_saved(db, release, copy, copy.bullets)


def test_the_composer_keeps_text_literal_and_truncates_after_substitution(db: Database):
    repeated = "a1" * 20
    title = "A" * 65 + " " + repeated + " long label"
    member = "Fix\nline\u202e <b>literal</b> " + repeated + " " + "x" * 120
    release = _published_release(db, 1, "1.2.3", [member, member])
    with db.write() as conn:
        conn.execute("UPDATE releases SET version = NULL, title = ? WHERE id = ?", (title, release))
        conn.execute(
            "UPDATE release_tickets SET key = ? WHERE release_id = ? AND position = 2",
            ("K" * 41, release),
        )
    copy = candidate(db, release)
    assert copy.title == "Release " + "A" * 65 + " [redacted] lon"
    assert copy.bullets[0].startswith("DM-11 Fix line <b>literal</b> [redacted] ")
    assert len(copy.bullets[0]) == len("DM-11 ") + 120
    assert copy.keys_only == ("DM-11", "K" * 40)
    _report_after(db, release)
    matches_saved(db, release, copy, copy.bullets)


def test_the_saved_title_is_trimmed_when_cleaning_removes_the_entire_label(db: Database):
    release = _published_release(db, 1, "1.2.3", ["First"])
    with db.write() as conn:
        conn.execute(
            "UPDATE releases SET version = NULL, title = ? WHERE id = ?", (" \u202e ", release)
        )
    copy = candidate(db, release)
    assert copy.title == "Release"
    _report_after(db, release)
    matches_saved(db, release, copy, copy.bullets)


def test_the_keys_only_retry_matches_the_real_writer(db: Database, monkeypatch: pytest.MonkeyPatch):
    release = _published_release(db, 1, "1.2.3", ["First", "Second"])
    copy = candidate(db, release)
    create = reports.create_report_in_tx
    attempts = []

    def refuse_titles_once(*args, **kwargs):
        attempts.append(kwargs["body_text"])
        if len(attempts) == 1:
            raise ApiError("validation_error", detail={"reason": "key_like"})
        return create(*args, **kwargs)

    monkeypatch.setattr(reports, "create_report_in_tx", refuse_titles_once)
    _report_after(db, release)
    assert attempts == [
        "\n".join((*copy.lines, *items)) for items in (copy.bullets, copy.keys_only)
    ]
    matches_saved(db, release, copy, copy.keys_only)


def test_the_composer_refuses_a_truncated_preview_without_a_matching_count():
    with pytest.raises(ValueError):
        compose(label="1.2.3", day=STAMP[:10], count=2, members=(("DM-1", "First"),))
