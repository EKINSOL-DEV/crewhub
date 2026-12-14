"""The folders-only host key (`deploy-folders`, CL-183) may not claim or answer a lead start (the first outside review round over CL-259 step 5, F1): both routes refuse it (403), nothing is claimed, the
lane row and the audit are unchanged; a normal host key still reads and answers."""

from pathlib import Path

from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.domain import lead_starts
from crewhub_loops.settings import Settings
from other_host import record_other_host
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
FOLDERS_KEY = "chh_" + "F" * 43
NORMAL_KEY = "chh_" + "N" * 43


def test_the_folders_only_key_neither_claims_nor_answers_a_lead_start(tmp_path: Path) -> None:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=ROOT / "config",
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        db = app.state.chl.db
        folders, _ = record_other_host(db, "deploy-folders", host_key_digest(FOLDERS_KEY))
        # CL-768: the shape after the flip: the normal host is THE local host, deploy-folders only reports folders
        normal, _, _ = HostKeys(db).enroll("mac", host_key_digest(NORMAL_KEY), local=True)
        asked = lead_starts.request_start(db, "triage-lead", OWNER_ID)

        def call(method: str, host: str, key: str, path: str, **kw: object):  # type: ignore[no-untyped-def]
            headers = {"authorization": f"Bearer {key}", "origin": settings.public_url}
            return client.request(method, f"/api/hosts/{host}/{path}", headers=headers, **kw)

        def state() -> tuple[object, ...]:
            row = db.query_one(
                "SELECT claimed_by, answered_at, answer FROM lead_start_requests WHERE id = ?",
                (asked["id"],),
            )
            lanes = [tuple(r) for r in db.query("SELECT * FROM agent_lanes ORDER BY id")]
            audits = db.query_one("SELECT count(*) AS n FROM audit_entries")["n"]
            return (tuple(row), lanes, audits)

        before = state()
        assert call("GET", folders, FOLDERS_KEY, "lead-starts").status_code == 403
        answer = call(
            "POST",
            folders,
            FOLDERS_KEY,
            f"lead-starts/{asked['id']}/answer",
            json={"answer": "ok", "pane": "w9:p2"},
        )
        assert answer.status_code == 403
        assert (
            state() == before and before[0][0] is None
        )  # nothing claimed, nothing answered, no lane or audit change
        got = call("GET", normal, NORMAL_KEY, "lead-starts")  # a normal host key still works
        assert got.status_code == 200 and [r["id"] for r in got.json()["requests"]] == [asked["id"]]
        assert (
            call(
                "POST",
                normal,
                NORMAL_KEY,
                f"lead-starts/{asked['id']}/answer",
                json={"answer": "no_key"},
            ).status_code
            == 204
        )
