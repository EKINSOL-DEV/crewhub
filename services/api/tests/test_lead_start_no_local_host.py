"""CL-768 (one device; it replaces CL-731's "no computer can claim it"): a lead start that THIS install's computer can never
claim is refused at the click with one sentence (`no_local_host`): no local host, a disabled one, one whose keys are all
revoked, or the container road's folders-only key. Every request this computer can claim is made, whatever a project's old
folder binding says. In memory (`project_db`: the admin `ada`, the lead `leader`, the project `alpha`)."""

from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import desktop_lead, hosts, lead_starts
from crewhub_loops.domain.agent_validation import LANE_PLACEMENTS, agent_home
from crewhub_loops.timeutil import now_iso


def _host(db: Database, host_id: str, label: str, *, local: bool = False, key: bool = True) -> None:
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, ?, ?, ?)",
            (host_id, label, int(local), now),
        )
        if key:
            conn.execute(
                "INSERT INTO host_keys (fingerprint, host_id, digest, created_at)"
                " VALUES (?, ?, ?, ?)",
                (f"fp-{host_id}", host_id, f"digest-{host_id}", now),
            )


def _refusal(db: Database) -> ApiError:
    with pytest.raises(ApiError) as refused:
        lead_starts.request_start(db, "leader", "ada")
    return refused.value


def _requests(db: Database) -> list[tuple[str | None, str | None]]:
    return [
        (r["answered_at"], r["answer"])
        for r in db.query("SELECT * FROM lead_start_requests ORDER BY rowid")
    ]


def _run(db: Database, *statements: str) -> None:
    with db.write() as w:
        for sql in statements:
            w.execute(sql)


def test_a_click_this_computer_cannot_claim_is_refused_with_the_sentence(
    project_db: Database,
) -> None:
    """No local host, a disabled one, one whose keys are all revoked, the folders-only local key: refused, nothing stored."""
    cases = {
        "no local host": lambda: _host(
            project_db, "hs_other", "other-mac"
        ),  # only another recorded host
        "disabled": lambda: _run(
            project_db, "UPDATE hosts SET is_local = 1, disabled = 1 WHERE id = 'hs_other'"
        ),
        "revoked only": lambda: _run(
            project_db,
            "UPDATE hosts SET disabled = 0 WHERE id = 'hs_other'",
            "UPDATE host_keys SET revoked_at = 'x' WHERE host_id = 'hs_other'",
        ),
    }
    for what, make in cases.items():
        make()
        refused = _refusal(project_db)
        assert (refused.status, refused.code, refused.message) == (
            409,
            "conflict",
            lead_starts.NO_LOCAL_HOST,
        ), what
        assert refused.detail == {"reason": "no_local_host"}, what
    with project_db.write() as conn:
        conn.execute("DELETE FROM host_keys")
        conn.execute("DELETE FROM hosts")
    _host(
        project_db, "hs_fo", hosts.FOLDERS_ONLY_LABEL, local=True
    )  # the container road's key is the local host
    assert _refusal(project_db).detail == {"reason": "no_local_host"}
    assert _requests(project_db) == [], "nothing was stored"


def test_every_lead_this_computer_can_claim_can_be_asked_whatever_the_old_binding_says(
    project_db: Database,
) -> None:
    _host(project_db, "hs_mac", "mac", local=True)
    _host(
        project_db, "hs_other", "other-mac"
    )  # another recorded host (line 5): it changes nothing here
    for bound, by in ((None, None), ("hs_other", "owner"), (None, "owner"), ("hs_mac", "owner")):
        with project_db.write() as conn:
            conn.execute("DELETE FROM lead_start_requests")
            conn.execute(
                "UPDATE projects SET folders_host_id = ?, folders_bound_by = ? WHERE id = 'pr_1'",
                (bound, by),
            )
        assert lead_starts.request_start(project_db, "leader", "ada")["state"] == "open", (
            bound,
            by,
        )
        assert [r["id"] for r in lead_starts.open_for_host(project_db, "hs_mac")] != [], (
            "this computer claims it"
        )
        assert lead_starts.open_for_host(project_db, "hs_other") == [], (
            "another recorded host is handed nothing"
        )


def test_this_computer_disabled_after_the_request_refuses_the_second_click_and_keeps_the_row(
    project_db: Database,
) -> None:
    _host(project_db, "hs_mac", "mac", local=True)
    first = lead_starts.request_start(project_db, "leader", "ada")
    with project_db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 1 WHERE id = 'hs_mac'")
    assert _refusal(project_db).message == lead_starts.NO_LOCAL_HOST
    assert lead_starts.last_request(project_db, "leader") == first, (
        "the stored open request is left as it is: not expired, not answered"
    )


def test_the_server_wizards_click_names_no_computer_and_opens_its_request_on_this_one(
    project_db: Database,
) -> None:
    with project_db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)",
            (now_iso(),),
        )
    folder = f"{agent_home()}/work/gamma"
    fields: dict[str, Any] = {
        "lead_name": "gammalead",
        "kind": "codex",
        "model": "gpt-5",
        "effort": None,
        "session": "gamma",
        "folder": folder,
        "where": sorted(LANE_PLACEMENTS)[0],
        "project_type": None,
        "install_drafts": False,
        "root_folder": folder,
        "start_from": None,  # a server click (CL-530 part 2): it carries start_from, never a computer
        "account_id": None,
        "project_slug": "gamma",
        "project_key": "GA",
        "project_name": "Gamma",
    }
    assert (
        "no_host" in desktop_lead.plan(project_db, fields, reserved=(), known_types=())["problems"]
    )
    _host(project_db, "hs_mac", "mac", local=True)
    card = desktop_lead.plan(project_db, fields, reserved=(), known_types=())
    assert card["problems"] == []
    owner = Principal(id="ada", kind="user", display_name="ada", via="session", role="admin")
    made = desktop_lead.create(
        project_db, None, owner, fields, card["digest"], reserved=(), known_types=()
    )
    assert made["request"]["state"] == "open"
    row = project_db.query_one(
        "SELECT folders_host_id, folders_bound_by FROM projects WHERE slug = 'gamma'"
    )
    assert (row["folders_host_id"], row["folders_bound_by"]) == (None, None), (
        "nobody chooses a computer any more"
    )
