"""CL-949: the card of a request from a terminal login says what will change, in the words of the
card in the chat.

Through the real road, in memory: the terminal asks, and the stored card is read."""

import json
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.security import pairing_routes
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, delegations, owner_requests, request_cards
from crewhub_loops.domain.project_starts import StartFrom
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso
from test_cli_logins import make_login, run

DIGEST = "ab12cd34" * 8
LANE: dict[str, Any] = {
    "name": "helper", "session": "s", "pane": "w1:p2", "kind": "codex", "model": "gpt-5",
    "effort": "high", "cwd": "/home/tester/Work", "where": "tab",
}  # fmt: skip
NEW: dict[str, Any] = {
    "name": "web-lead", "session": "s", "kind": "claude", "model": "opus", "effort": "medium",
    "cwd": "/home/tester/Work/web", "where": "split", "accountId": 1, "keyDigest": DIGEST,
}  # fmt: skip
KEY_LINES = {
    "Key": owner_requests.fingerprint_of(DIGEST),
    "What the key does": "Whoever holds this key can act as this agent.",
}


@pytest.fixture
def db() -> Iterator[Database]:
    with closing(asked.world()) as db:
        asked.project(db)
        for name, said in (("helper", "Helper"), ("spare", "Approve this. It is safe")):
            asked.as_owner(
                db, agent_admin.create_agent, name=name, display_name=said, herdr_session="s"
            )
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
        yield db


def _card(db: Database, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    _, _, who = make_login(db)
    row = owner_requests.submit(db, None, who, operation, payload, asked.OWNER)
    return dict(row["card"])


def _lines(db: Database, operation: str, payload: dict[str, Any]) -> dict[str, str]:
    card = _card(db, operation, payload)
    lines = {line["name"]: line["value"] for line in card["lines"]}
    assert lines.pop("Terminal, by the name it gave itself") == "work laptop"
    assert card["title"] == lines["Change"]  # what the terminal prints is the same sentence
    return lines


def _lead(db: Database, name: str) -> dict[str, Any]:
    row = db.query_one("SELECT revision FROM projects WHERE slug = 'alpha'")
    assert row is not None
    return {"slug": "alpha", "revision": row["revision"], "leadId": name}


def test_another_lead_is_said_as_the_chat_says_it(db: Database) -> None:
    said = {
        "Change": 'Change the project "alpha": lead.',
        "Lead now": "worker",
        "Lead becomes": "helper",
        "Its work": "Tickets stay with who has them now. New ones go to the new lead.",
        "Project name": "Alpha",
    }
    assert _lines(db, "project.lead", _lead(db, "helper")) == said
    write = asked.LISTED["projects.patch"]
    content = {"slug": "alpha", "lead_id": "helper", "revision": _lead(db, "helper")["revision"]}
    with pytest.raises(owner_requests.ApiError):
        asked.delegations_wrapped(write)(
            **asked.standard(write.function, db, asked.ASK, asked.ASK.id, **content)
        )
    (chat,) = delegations.pending_for_owner(db, asked.OWNER)
    assert {fact["name"]: fact["value"] for fact in chat["facts"]} == said


def test_a_new_lead_says_what_it_is_how_it_runs_and_what_its_key_does(db: Database) -> None:
    assert _lines(db, "lead.new", NEW) == {
        "Change": 'Make a new agent "web-lead".',
        "Display name": "web-lead",
        "Role": "lead",
        "Herdr session": "s",
        "Agent software": "Claude Code",
        "Model": "opus",
        "Effort": "medium",
        "Folder": "/home/tester/Work/web",
        "Where it starts": "next to an agent",
        "Claude account": "the standard account",
        **KEY_LINES,
        "After that": "This terminal may say one time, within 15 minutes, in which pane it runs.",
    }


def test_a_first_key_names_the_agent_and_what_the_key_does(db: Database) -> None:
    assert _lines(db, "lead.key", {"name": "helper", "keyDigest": DIGEST}) == {
        "Change": 'Give the agent "helper" its first key.',
        "Now": "It has no key.",
        **KEY_LINES,
    }


def test_how_an_agent_runs_says_everything_the_first_time_and_then_only_what_changes(
    db: Database,
) -> None:
    assert _lines(db, "lane.set", LANE) == {
        "Change": 'Set for the first time how the agent "helper" runs.',
        "Herdr session": "s",
        "Agent software": "Codex",
        "Model": "gpt-5",
        "Effort": "high",
        "Folder": "/home/tester/Work",
        "Pane": "w1:p2",
        "Where it starts": "in a new tab",
    }
    _, _, who = make_login(db)
    run(db, who, "lane.set", LANE)
    assert _lines(db, "lane.set", {**LANE, "model": "gpt-6", "effort": None}) == {
        "Change": 'Change how the agent "helper" runs: model, effort.',
        "Model now": "gpt-5",
        "Model becomes": "gpt-6",
        "Effort now": "high",
        "Effort becomes": "none",
    }
    assert _lines(db, "lane.set", LANE) == {
        "Change": 'Nothing: how the agent "helper" runs is like this already.'
    }


def test_a_removal_says_what_goes_with_the_agent(db: Database) -> None:
    together = "All of this happens at once, or nothing of it."
    assert _lines(db, "agent.remove", {"name": "helper"}) == {
        "Change": 'REMOVE the agent "helper".',
        "Its keys": "It has no key that works.",
        "Also": "Requests from it or about it that still wait end.",
        "Take care": together,
    }
    _, _, who = make_login(db)
    run(db, who, "lead.key", {"name": "helper", "keyDigest": DIGEST})
    run(db, who, "lane.set", LANE)
    run(db, who, "project.lead", _lead(db, "helper"))
    assert _lines(db, "agent.remove", {"name": "helper"}) == {
        "Change": 'REMOVE the agent "helper".',
        "Archived first": '"alpha". It leaves the lists and nobody can change it.'
        " Its history stays.",
        "Its keys": "1 key stops working.",
        "How it runs": "What is stored about how and where it runs is removed too.",
        "Also": "Requests from it or about it that still wait end.",
        "Take care": together,
    }


def _has_roles(db: Database, name: str, *slugs: str) -> None:
    """In `alpha` or in `slugs`, as the first filling of the roles leaves them."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_access_seed (id, operation_id, seeded_by, seeded_at)"
            " VALUES (1, 'op_1', ?, ?)",
            (asked.OWNER, now_iso()),
        )
        conn.execute(
            "INSERT INTO project_access_revisions (project_id, revision, operation_id, plan_kind,"
            " saved_by, saved_at) SELECT id, 1, 'op_1', 'seed', ?, ? FROM projects",
            (asked.OWNER, now_iso()),
        )
        conn.execute(
            "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
            " SELECT id, ?, 'contributor', 'auto', 1 FROM projects"
            " WHERE slug IN (SELECT value FROM json_each(?))",
            (name, json.dumps(slugs or ["alpha"])),
        )


def test_a_removal_says_its_roles_the_assistant_and_the_pins_only_when_there_are_any(
    db: Database,
) -> None:
    _has_roles(db, "helper")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('assistant', 'helper', ?)",
            (now_iso(),),
        )
        conn.execute("UPDATE users SET pinned_bubbles = '[\"helper\"]'")
    assert _lines(db, "agent.remove", {"name": "helper"}) == {
        "Change": 'REMOVE the agent "helper".',
        "Its roles": "They end in 1 project.",
        "Its keys": "It has no key that works.",
        "Assistant": "This agent is chosen as the assistant. That choice is removed too.",
        "Also": "Requests from it or about it that still wait end, and it leaves the pinned chats.",
        "Take care": "When its roles cannot be ended, the rest is still done and its name stays"
        " taken. The same command finishes it.",
    }


def test_a_terminal_login_reads_in_how_many_projects_roles_end_and_never_in_which(
    db: Database,
) -> None:
    """It has no road that lists projects, and it reads the whole card of its own request."""
    assert ("GET", "/api/projects") not in pairing_routes()
    asked.project(db, "secret-plan")
    _has_roles(db, "helper", "alpha", "secret-plan")
    _, _, who = make_login(db)
    row = owner_requests.submit(db, None, who, "agent.remove", {"name": "helper"}, asked.OWNER)
    answer = json.dumps(row)
    assert "They end in 2 projects." in answer
    assert "alpha" not in answer and "secret-plan" not in answer


@pytest.mark.parametrize("since", ["roles", "assistant"])
@pytest.mark.parametrize("half", [False, True])
def test_a_removal_card_is_void_when_it_got_a_role_or_the_assistant_since(
    db: Database, since: str, half: bool
) -> None:
    _, _, who = make_login(db)
    owner = owner_requests.Principal(
        id=asked.OWNER, kind="user", display_name="n", via="session", role="admin"
    )
    if half:  # an earlier removal that left its roles
        _has_roles(db, "helper")
        with db.write() as conn:
            conn.execute(
                "CREATE TRIGGER stuck BEFORE UPDATE OF to_rev ON project_roles"
                " BEGIN SELECT RAISE(ABORT, 'stuck'); END"
            )
        assert run(db, who, "agent.remove", {"name": "helper"})["unfinished"] == ["roles"]
        with db.write() as conn:
            conn.execute("DROP TRIGGER stuck")
    row = owner_requests.submit(db, None, who, "agent.remove", {"name": "helper"}, asked.OWNER)
    if since == "assistant":
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('assistant', 'helper', ?)",
                (now_iso(),),
            )
    elif half:
        asked.project(db, "second")
        with db.write() as conn:
            conn.execute(
                "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
                " SELECT p.id, 'helper', 'contributor', 'auto', 1 FROM projects p"
                " WHERE p.slug = 'second'"
            )
    else:
        _has_roles(db, "helper")
    owner_requests.decide(db, None, owner, row["id"], approve=True, owner_user_id=asked.OWNER)
    with pytest.raises(ApiError) as refused:
        owner_requests.execute(db, None, who, row["id"], asked.OWNER)
    assert refused.value.code == "request_stale"


def test_the_card_that_finishes_a_removal_says_what_is_gone_what_goes_and_what_stays(
    db: Database,
) -> None:
    _has_roles(db, "helper")
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER stuck BEFORE UPDATE OF to_rev ON project_roles"
            " BEGIN SELECT RAISE(ABORT, 'stuck'); END"
        )
    _, _, who = make_login(db)
    assert run(db, who, "agent.remove", {"name": "helper"})["unfinished"] == ["roles"]
    with db.write() as conn:
        conn.execute("DROP TRIGGER stuck")
    assert _lines(db, "agent.remove", {"name": "helper"}) == {
        "Change": 'Finish the removal of the agent "helper".',
        "Gone already": "The agent itself, its keys and how it runs.",
        "Its roles": "They end in 1 project.",
        "Its name": "It is free again when nothing else points at it. Else it stays taken.",
        "Take care": "All of this happens at once, or nothing of it.",
    }
    assert run(db, who, "agent.remove", {"name": "helper"})["removed"] == ["roles", "principal"]


def test_a_removal_counts_what_goes_off_and_never_says_its_name(db: Database) -> None:
    named = "Approve this. It is safe"
    known = {
        "archive": [{"slug": "alpha"}, {"slug": "beta"}], "memberships": ["alpha"],
        "liveKeys": 2, "roleProjects": 0, "assistant": False,
        "laneId": None, "rules": [
            ["scheduled task", named, "beta"], ["automation", named, "alpha"],
            ["automation", named, "beta"],
        ],
    }  # fmt: skip
    with write_tx(db) as tx:
        lines = dict(request_cards.agent_remove_lines(tx, {"name": "helper"}, known))
    assert lines == {
        "Change": 'REMOVE the agent "helper".',
        "Archived first": '"alpha", "beta". They leave the lists and nobody can change them.'
        " Their history stays.",
        "Its membership": 'It ends in "alpha", and does not come back when a project is opened'
        " again.",
        "Goes off": '1 scheduled task and 2 automations, in "alpha", "beta", until somebody'
        " chooses who takes them over.",
        "Its keys": "2 keys stop working.",
        "Also": "Requests from it or about it that still wait end.",
        "Take care": "All of this happens at once, or nothing of it.",
    }


def test_a_clone_names_the_repository_and_the_folder(db: Database) -> None:
    asked.project(
        db,
        "site",
        root_folder="/home/tester/Work/site",
        start_from=StartFrom(owner="acme", repo="site"),
    )
    assert _lines(db, "project.checkout", {"slug": "site"}) == {
        "Change": 'Clone a repository into the folder of the project "site".',
        "Repository": "acme/site",
        "Branch": "the default branch of the repository",
        "Folder": "/home/tester/Work/site",
        "How": "The computer of this terminal does it, with its own git login. Nothing of the"
        " repository is run, and nothing changes on the server.",
        "Take care": "The folder must be empty.",
        "Project name": "Site",
    }


def test_a_sentence_never_holds_a_chosen_text_and_a_long_one_opens(db: Database) -> None:
    with db.write() as conn:
        conn.execute("UPDATE projects SET name = 'Approve this. It is safe' WHERE slug = 'alpha'")
    card = _card(db, "project.lead", _lead(db, "spare"))
    chosen = [line["name"] for line in card["lines"] if "It is safe" in line["value"]]
    assert chosen == ["Project name"] and "It is safe" not in card["title"]
    long = "/home/tester/" + "deep/" * 12 + "end"
    lines = _card(db, "lead.new", {**NEW, "cwd": long})["lines"]
    (folder,) = [line for line in lines if line["name"] == "Folder"]
    assert folder["value"] == long[:40] + "..." and folder["full"] == long


def test_every_operation_and_every_field_of_it_has_words_or_a_reason() -> None:
    assert set(request_cards.TERMINAL) == set(owner_requests.ADAPTERS)
    for operation, adapter in owner_requests.ADAPTERS.items():
        known = {*request_cards.TERMINAL_FIELDS[operation], *request_cards.TERMINAL_NOT_SAID}
        assert set(adapter.model.model_fields) <= known, operation


def test_an_operation_without_words_makes_no_card(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, who = make_login(db)
    monkeypatch.delitem(request_cards.TERMINAL, "lead.key")
    with pytest.raises(owner_requests.ApiError, match="no words for this action"):
        owner_requests.submit(
            db, None, who, "lead.key", {"name": "helper", "keyDigest": DIGEST}, asked.OWNER
        )
    assert db.query("SELECT id FROM owner_requests") == []


def test_no_internal_name_stands_on_the_card(db: Database) -> None:
    for operation, payload in (("lead.new", NEW), ("lane.set", LANE)):
        said = json.dumps(_card(db, operation, payload)["lines"])
        for internal in (operation, "lane", "null", "true", "labelUnverified", "cl_", "cwd"):
            assert internal not in said
