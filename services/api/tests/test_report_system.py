"""CL-498 S4: the reports the SYSTEM writes. (1) A new project has `release_report` ON (written by `create_project_tx`), a
published release then gets ONE report made of facts, a ticket title that looks like a key does not stop it, and with the flag
off there is none. (2) The `write_report` action takes only the closed placeholders and makes every value one plain line, so a
ticket title cannot add markup, a line or a second report. In memory."""

import json
import secrets

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import automation_run, reports
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.features import RELEASE_REPORT, RELEASES, feature_enabled
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso


def _world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('lead', 'agent', 'L', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
    create_project(db, slug="demo", key="DM", name="Demo", lead_id="lead")
    return db


def _ticket(db: Database, number: int, title: str) -> str:
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at,"
            " status_changed_at) SELECT ?, ?, id, ?, ?, 'task', 'done', 'lead', ?, ?, ? FROM projects WHERE slug = 'demo'",
            (f"tk_{number}", f"DM-{number}", number, title, now, now, now),
        )
    return f"tk_{number}"


def _published_release(db: Database, number: int, version: str, titles: list[str]) -> str:
    now = now_iso()
    release_id = f"rl_{number}"
    carrier = _ticket(db, 100 + number, "carrier")
    members = [_ticket(db, number * 10 + n, title) for n, title in enumerate(titles, start=1)]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO releases (id, project_id, number, version, title, state, ticket_id, requested_lead_id, created_by, created_at,"
            " updated_at, published_at) SELECT ?, id, ?, ?, 'R', 'published', ?, 'lead', 'lead', ?, ?, ? FROM projects WHERE slug = 'demo'",
            (release_id, number, version, carrier, now, now, now),
        )
        for position, (ticket_id, title) in enumerate(zip(members, titles, strict=True), start=1):
            conn.execute(
                "INSERT INTO release_tickets (release_id, ticket_id, position, key, title, kind) VALUES (?, ?, ?, ?, ?, 'task')",
                (release_id, ticket_id, position, f"DM-{number * 10 + position}", title),
            )
    return release_id


def _report_after(db: Database, release_id: str) -> None:
    with write_tx(db) as tx:
        reports.release_report_after_publish(tx, release_id)


def test_a_new_project_reports_its_releases_and_a_ticket_title_cannot_stop_or_forge_it() -> None:
    db = _world()
    project = db.query_one("SELECT id FROM projects WHERE slug = 'demo'")
    assert project is not None and feature_enabled(
        db, str(project["id"]), RELEASE_REPORT
    )  # on for a NEW project
    with db.write() as conn:  # a project from before this change has no row: it stays off
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_old', 'old', 'OL', 'Old', 'lead', ?, ?)",
            (now_iso(), now_iso()),
        )
    assert not feature_enabled(db, "pr_old", RELEASE_REPORT)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by) VALUES (?, ?, 'true', 1, ?, 'lead')",
            (project["id"], RELEASES, now_iso()),
        )
    first = _published_release(db, 1, "1.2.0", ["Fix the login", "Line one\nLine two <b>x</b>"])
    _report_after(db, first)
    _report_after(db, first)  # a second publish step makes no second report
    rows = db.query("SELECT * FROM reports ORDER BY number")
    assert [(r["source"], r["source_ref"], r["author_id"], r["title"]) for r in rows] == [
        ("release", first, "system", "Release 1.2.0")
    ]
    assert (
        "DM-11 Fix the login" in rows[0]["body_text"]
        and "\nLine two" not in rows[0]["body_text"].split("DM-12")[1][:30]
    )

    odd = _published_release(
        db, 2, "1.3.0", ["Token chl_" + secrets.token_urlsafe(32)]
    )  # a title that looks like a key
    _report_after(db, odd)
    made = db.query_one("SELECT body_text FROM reports WHERE source_ref = ?", (odd,))
    assert (
        made is not None and "chl_" not in made["body_text"] and "DM-21" in made["body_text"]
    )  # keys only

    with db.write() as conn:
        conn.execute("UPDATE project_features SET value = 'false' WHERE key = ?", (RELEASE_REPORT,))
    _report_after(db, _published_release(db, 3, "1.4.0", ["Another"]))
    assert db.query_one("SELECT count(*) AS n FROM reports")["n"] == 2  # type: ignore[index]  # switched off: none


def test_write_report_takes_only_the_closed_placeholders_and_plain_lines() -> None:
    assert rules.report_problem("{key} done", "{ticket} is ready for {release}") is None
    assert (
        rules.report_problem("{evil}", "s") is not None
        and rules.report_problem("t", "a { b") is not None
    )
    assert (
        rules.report_problem("<b>t</b>", "s") is not None
        and rules.report_problem("t" * 121, "s") is not None
    )
    assert (
        automation_run._refused({"type": "write_report", "title": "{x}", "summary": "s"})
        is not None
    )

    db = _world()
    _ticket(db, 7, "Evil\nsecond line <script>alert(1)</script> {key}")
    rule = rules.RuleView("au_1", 'Rule "x"', 0, {"type": "created"}, {}, (), False)
    action = {"type": "write_report", "title": "Made {key}", "summary": "{ticket}"}
    with write_tx(db) as tx:
        project = tx.query_one("SELECT * FROM projects WHERE slug = 'demo'")
        done = automation_run._apply_write_report(tx, rule, action, "tk_7", project)  # type: ignore[arg-type]
    assert done["ok"] is True
    report = db.query_one("SELECT * FROM reports")
    assert (
        report is not None and report["source"] == "automation" and report["source_ref"] == "au_1"
    )
    assert (
        report["title"] == "Made DM-7"
        and "\n" not in report["summary"]
        and report["summary"].startswith("Evil second line")
    )
    assert (
        "script" in report["summary"]
    )  # data, as text: the viewer escapes it; the body is text nodes only
    assert all(
        node["type"] in ("paragraph", "text", "doc")
        for node in _nodes(json.loads(report["body_json"])["doc"])
    )
    event = db.query_one("SELECT payload FROM events WHERE type = 'report.created'")
    assert event is not None and json.loads(event["payload"])["automation"]["id"] == "au_1"


def _nodes(node: dict[str, object]) -> list[dict[str, object]]:
    found = [node]
    for child in node.get("content", []):  # type: ignore[attr-defined]
        found += _nodes(child)
    return found


def test_the_release_moment_fires_at_publish_not_at_the_draft() -> None:
    """Outside review r1 on #966: `release_published` is the publish (`release.published`), so the moment and the default report fire
    on the same event, once; the draft's `release.created` is no candidate."""
    db = _world()
    carrier = _ticket(db, 1, "carrier")
    with write_tx(db) as tx:
        tx.emit("release.created", actor_id="lead", ticket_id=carrier, payload={})
        assert tx.automation_candidates == []
        tx.emit("release.published", actor_id="lead", ticket_id=carrier, payload={})
        assert [c["type"] for c in tx.automation_candidates] == ["release.published"]
        assert automation_run.WHEN_OF["release.published"] == "release_published"
        tx.automation_candidates = []
