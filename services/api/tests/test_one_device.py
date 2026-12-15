"""CL-768 (one device), slices 2 and 3a: the working host W (THE local host, when it can work) and the folders host F
(the container road's `deploy-folders` row by its LABEL, else the local host), in production's shape before and after the
flip of `scripts/lead/cl768-flip-local.sql`; every active project is checked, the owner's old opt-out and a project
bound to the other host included; `folder_verified` is gone; Tools v2 shows one machine; a PATCH or a server lead that
still names a computer is refused; the flip scripts' guard. In memory (`project_db`: the project `alpha`)."""

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.leads import ServerLeadFields
from crewhub_loops.contracts.projects import PatchProjectRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import hosts, lead_starts
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso


def _host(db: Database, host_id: str, label: str, local: bool) -> None:
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, ?, ?, ?)",
            (host_id, label, int(local), now),
        )
        conn.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES (?, ?, ?, ?)",
            (f"fp_{host_id}", host_id, f"digest_{host_id}", now),
        )


def _production(db: Database) -> None:
    """Production before the flip: row A `deploy-folders` is local (the --deploy timer), row B (the hand-enrolled host the
    host watch runs as) is not. Projects: `alpha` with no binding, `optout` the owner's "No computer" (bound_by owner, no
    host), `onb` bound to B, `arch` archived."""
    _host(db, "hs_A", hosts.FOLDERS_ONLY_LABEL, True)
    _host(db, "hs_B", "row-b", False)
    now = now_iso()
    with db.write() as conn:
        conn.execute("UPDATE projects SET root_folder = '/w/alpha' WHERE id = 'pr_1'")
        for pid, slug, key, bound, by, archived in (
            ("pr_2", "optout", "OP", None, "owner", None),
            ("pr_3", "onb", "OB", "hs_B", "owner", None),
            ("pr_4", "arch", "AR", "hs_A", "owner", now),
        ):
            conn.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, root_folder, folders_host_id, folders_bound_by,"
                " archived_at, created_at, updated_at) VALUES (?, ?, ?, ?, 'leader', ?, ?, ?, ?, ?, ?)",
                (pid, slug, key, slug, f"/w/{slug}", bound, by, archived, now, now),
            )


def _flip(db: Database) -> None:
    with db.write() as conn:
        conn.execute("UPDATE hosts SET is_local = 0 WHERE id = 'hs_A'")
        conn.execute("UPDATE hosts SET is_local = 1 WHERE id = 'hs_B'")


def _report(db: Database, host_id: str) -> None:
    """The folders host's report: every folder it was asked for, ok."""
    asked = hosts.host_folders(db, host_id)["folders"]
    lines = [
        SimpleNamespace(project=f["project"], role=f["role"], path=f["path"], project_revision=f["project_revision"],
                        ok=True, problem=None)
        for f in asked
    ]  # fmt: skip
    with write_tx(db, None) as tx:
        hosts._store_folders(
            tx, host_id, cast(Any, SimpleNamespace(folders=lines, observed_at=now_iso()))
        )


def _states(db: Database) -> dict[str, str]:
    out = {}
    for slug in ("alpha", "optout", "onb"):
        found = hosts.project_folders(db, slug)
        assert found is not None
        out[slug] = found["folders"][0]["state"]
    return out


def test_production_before_the_flip_has_no_working_host_and_deploy_folders_checks_every_active_project(
    project_db: Database,
) -> None:
    _production(project_db)
    assert (hosts.working_host(project_db), hosts.folders_host(project_db)) == (None, "hs_A")
    asked = {f["project"] for f in hosts.host_folders(project_db, "hs_A")["folders"]}
    assert asked == {"alpha", "optout", "onb"}, (
        "the opt-out and the B-bound project are asked; the archived one not"
    )
    assert hosts.host_folders(project_db, "hs_B")["folders"] == []
    _report(project_db, "hs_A")
    assert _states(project_db) == {"alpha": "ok", "optout": "ok", "onb": "ok"}
    tools = hosts.tools_view(project_db)
    assert (tools["machine"]["id"], tools["machine"]["folders_only"], tools["others"]) == (
        "hs_A",
        True,
        1,
    )


def test_after_the_flip_row_b_works_deploy_folders_still_checks_and_every_project_reads_its_check(
    project_db: Database,
) -> None:
    _production(project_db)
    _flip(project_db)
    assert (hosts.working_host(project_db), hosts.folders_host(project_db)) == ("hs_B", "hs_A")
    assert hosts.host_folders(project_db, "hs_B")["folders"] == [], (
        "the working host is asked no folders"
    )
    _report(project_db, "hs_A")
    assert _states(project_db) == {"alpha": "ok", "optout": "ok", "onb": "ok"}, (
        "the opt-out project and the project bound to row B are checked after the flip"
    )
    bound = dict(project_db.conn.execute("SELECT slug, folders_host_id FROM projects").fetchall())
    assert bound == {"alpha": None, "optout": None, "onb": "hs_B", "arch": "hs_A"}, (
        "CL-768 slice 4: the plugin bridge is gone, nothing writes the column (an empty one stays empty)"
    )
    tools = hosts.tools_view(project_db)
    assert (tools["machine"]["id"], tools["machine"]["folders_only"], tools["others"]) == (
        "hs_B",
        False,
        0,  # line 5 counts no deploy-folders row (3b): production after the flip says nothing
    )
    assert "label" not in tools["machine"]


def test_a_plain_install_has_one_host_that_works_and_checks(project_db: Database) -> None:
    _host(project_db, "hs_M", "mac", True)
    assert (hosts.working_host(project_db), hosts.folders_host(project_db)) == ("hs_M", "hs_M")
    assert hosts.tools_view(project_db)["others"] == 0


def test_folder_verified_is_gone(project_db: Database) -> None:
    """Dead since #514 (no caller): removed with slice 3a, so nothing can gate on another computer's check again."""
    assert not hasattr(hosts, "folder_verified")


def test_a_patch_or_a_server_lead_that_names_a_computer_is_refused() -> None:
    with pytest.raises(ValidationError):
        PatchProjectRequest.model_validate({"revision": 1, "foldersHostId": "hs_000000000000"})
    with pytest.raises(ValidationError):
        PatchProjectRequest.model_validate({"revision": 1, "foldersHostId": None})
    assert "host_id" not in ServerLeadFields.model_fields


def _approved_request(db: Database, host: Any) -> str:
    """A wizard request with the owner's approval (and the first-key door open), whose stored approval names `host`: a
    legacy approval made BEFORE the deploy (`"absent"`: no `host` key, as every approval from now on)."""
    with db.write() as conn:
        made = lead_starts.open_request(conn, "leader", "ada", first_key=True, approve=True)
        if host != "absent":
            row = conn.execute(
                "SELECT approved FROM lead_start_requests WHERE id = ?", (made["id"],)
            ).fetchone()
            conn.execute(
                "UPDATE lead_start_requests SET approved = ? WHERE id = ?",
                (
                    json.dumps({**json.loads(row["approved"]), "host": host}, sort_keys=True),
                    made["id"],
                ),
            )
    return str(made["id"])


@pytest.mark.parametrize("host", ["hs_B", None, "absent"])
def test_an_approval_naming_this_computer_or_no_host_is_claimed_as_before(
    project_db: Database, host: Any
) -> None:
    _production(project_db)
    _flip(project_db)  # W is row B
    request = _approved_request(project_db, host)
    assert [r["id"] for r in lead_starts.open_for_host(project_db, "hs_B")] == [request]
    assert lead_starts.register_first_key(project_db, None, "hs_B", request, "e" * 64)


def test_a_legacy_approval_naming_another_host_is_voided_with_its_word_and_never_claimed(
    project_db: Database,
) -> None:
    """Outside review P1 (#1680 round 1): an approval stored before the deploy for ANOTHER computer never approved this one."""
    _production(project_db)
    _flip(project_db)
    request = _approved_request(project_db, "hs_A")
    assert lead_starts.open_for_host(project_db, "hs_B") == []
    row = project_db.query_one("SELECT * FROM lead_start_requests WHERE id = ?", (request,))
    assert (row["claimed_by"], row["answer"], row["first_key_until"]) == (
        None,
        "not_your_team",
        None,
    )
    with pytest.raises(ApiError):
        lead_starts.register_first_key(project_db, None, "hs_B", request, "e" * 64)
    keys = project_db.query_one("SELECT count(*) AS n FROM agent_keys WHERE agent_id = 'leader'")[
        "n"
    ]
    assert keys == 0, "no first key was registered"
