"""CL-610.12: an AUTOMATIC report writer copies display text it did not write (a ticket's title, a release's label, a
rule's name). The report validator refuses a string that looks like a key (`agent_validation.key_like`: our own keys,
vendor keys, a long mixed run), and the whole report was lost. The copied text is redacted first by
`agent_validation.redact_key_like`, defined beside the validator, so a copy is never refused. In memory."""

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES
from crewhub_loops.domain import automation_run
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.agent_validation import key_like, redact_key_like
from crewhub_loops.domain.features import RELEASES
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso
from test_report_system import _published_release, _report_after, _ticket, _world

# one shaped value per kind the validator refuses (spelled in pieces: no key-shaped text in this file)
SHAPED = [prefix + "abcdefgh" for prefix in TOKEN_PREFIXES.values()]
SHAPED += ["sk" + "-abcdefgh12", "gh" + "p_abcdefgh12", "AK" + "IA" + "A" * 12, "a1" * 20]


def test_an_automatic_report_with_a_key_shaped_title_label_or_rule_name_is_written_redacted() -> (
    None
):
    assert TOKEN_PREFIXES
    for shaped in SHAPED:
        marked = key_like(
            shaped
        )  # the setup-code prefix joins when #1220 lands: this holds before and after
        assert not key_like(redact_key_like(f"Bug {shaped} found")), shaped
        db = _world()
        _ticket(db, 7, f"Bug {shaped} found")
        rule = rules.RuleView("au_1", f"Rule {shaped}", 0, {"type": "created"}, {}, (), False)
        action = {"type": "write_report", "title": "Made {key}", "summary": "{ticket}"}
        with write_tx(db) as tx:
            project = tx.query_one("SELECT * FROM projects WHERE slug = 'demo'")
            done = automation_run._apply_write_report(tx, rule, action, "tk_7", project)  # type: ignore[arg-type]
        assert done["ok"] is True, (shaped, done)  # the report is written, not lost
        report = db.query_one("SELECT summary, body_text FROM reports")
        assert (report["summary"] == "Bug [redacted] found") is marked
        assert (shaped in report["summary"] + report["body_text"]) is not marked

        db = _world()
        project = db.query_one("SELECT id FROM projects WHERE slug = 'demo'")
        with db.write() as conn:
            conn.execute(
                "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
                " VALUES (?, ?, 'true', 1, ?, 'lead')",
                (project["id"], RELEASES, now_iso()),
            )
        # the label AND a member title are key-shaped: the other member's title must survive
        release = _published_release(db, 2, shaped, [f"Bug {shaped}", "Fix the login"])
        _report_after(db, release)
        made = db.query_one("SELECT title, body_text FROM reports WHERE source_ref = ?", (release,))
        assert made is not None, (shaped, "the release report is written, not lost")
        assert made["title"] == ("Release [redacted]" if marked else f"Release {shaped}")
        assert "Fix the login" in made["body_text"]
        assert (shaped in made["body_text"]) is not marked


def test_a_report_template_with_a_key_shaped_literal_or_a_shape_across_a_placeholder_is_written_redacted() -> (
    None
):
    """The saved template is expanded by `fill`; the finished title and summary are redacted like the copied values."""
    for shaped in SHAPED:
        db = _world()
        _ticket(
            db, 7, "abcdefgh12"
        )  # the placeholder value that completes a shape started in the template
        rule = rules.RuleView("au_1", "Rule", 0, {"type": "created"}, {}, (), False)
        action = {
            "type": "write_report",
            "title": f"Hi {shaped}",
            "summary": "gh" + "p_{ticket} ok",
        }
        with write_tx(db) as tx:
            project = tx.query_one("SELECT * FROM projects WHERE slug = 'demo'")
            done = automation_run._apply_write_report(tx, rule, action, "tk_7", project)  # type: ignore[arg-type]
        assert done["ok"] is True, (shaped, done)
        report = db.query_one("SELECT title, summary FROM reports")
        assert report["summary"] == "[redacted] ok"
        assert (report["title"] == "Hi [redacted]") is key_like(shaped)
