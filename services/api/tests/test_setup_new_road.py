"""CL-263, the two tests: the body `crewhub doctor --report` builds is accepted as a host report and turns the wizard's tools fact true; and the lead
step no longer waits for a team probe that never ran (but still does where one reported once)."""

import importlib.util
import json
from pathlib import Path

import pytest

from crewhub_loops.contracts.hosts import HostReportIn
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import hosts as host_service
from crewhub_loops.domain import onboarding
from crewhub_loops.timeutil import now_iso

HOST = "hs_AAAAAAAAAAAA"


def cli():
    path = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    spec = importlib.util.spec_from_file_location("crewhub_cli_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, 'mac', 1, ?)",
            (HOST, now),
        )
        conn.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES ('fp', ?, 'd', ?)",
            (HOST, now),
        )
    return db


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_doctor_report_body_reaches_the_api_and_the_tools_fact_turns_true(monkeypatch) -> None:
    crewhub = cli()
    db = world()
    assert onboarding._tools(db) == ["no_report"]
    found = {"herdr", "claude"}
    monkeypatch.setattr(
        crewhub, "find_program", lambda name: f"/x/{name}" if name in found else None
    )
    monkeypatch.setattr(
        crewhub,
        "_probe",
        lambda argv, limit=0: (
            0,
            "tool 1.2.3\n",
            '{"sessions": [{"name": "main", "running": true}]}',
        ),
    )
    check = crewhub.Check
    checks = [
        check("herdr", "ok", "herdr 1.2.3"),
        check("claude", "ok", "claude 1.2.3"),
        check("claude login", "ok", "logged in"),
        check("codex", "no_program", "not installed"),
        check("opencode", "no_program", "not installed"),
    ]
    body = crewhub.build_host_report(checks, "mac", 1)
    assert body["twg"] == {
        "installed": False
    }  # CL-259: the CLI sends the fact; the server's models take it as it is (the validation below)
    report = HostReportIn.model_validate_json(
        json.dumps(body)
    ).root  # the schema accepts it as it is
    host_service.store_report(db, None, HOST, "fp", report)
    assert onboarding._tools(db) == []
    assert {t["tool"]: t["auth"] for t in body["tools"]} == {
        "claude": "configured",
        "codex": "missing",
        "opencode": "missing",
    }


def test_the_lead_step_waits_for_a_snapshot_only_where_a_team_probe_ever_reported() -> None:
    db = world()
    with db.write() as conn:
        now = now_iso()
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('boing', 'agent', 'boing', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_i', 'inbox', 'IN', 'Inbox', 'boing', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope, last_used_at) VALUES ('a', 'boing', 'y', ?, 'admin', ?)",
            (now, now),
        )
    # only the lead's ADMIN key was used (the owner's own CLI calls): not a start
    assert onboarding.lead_missing(db, units_confirmed=False) == ["no_lead_key", "lead_not_started"]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope, last_used_at) VALUES ('k', 'boing', 'x', ?, 'agent', ?)",
            (now_iso(), now_iso()),
        )
    assert (
        onboarding.lead_missing(db, units_confirmed=False) == []
    )  # the key was used and no probe ever reported: done
    with db.write() as conn:  # a probe reported once, long ago
        conn.execute(
            "INSERT INTO team_snapshot (id, ts, payload, received_at) VALUES (1, 't', '{\"sessions\": []}', '2020-01-01T00:00:00.000Z')"
        )
    assert "no_snapshot" in onboarding.lead_missing(
        db, units_confirmed=False
    )  # the snapshot is demanded again
