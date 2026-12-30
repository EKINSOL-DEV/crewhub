"""CL-532 slice G (in memory): the agents' `terminal_wait` chat message. Only an agent's OWN key posts it (a person, a host key, a viewer, a probe, a disabled agent and a body with any field are refused);
the sentence is the server's, never the agent's; it lands in the agent's own chat (a lead) or the chat of the lead of its ONE project (any other agent), delivered to nobody; one every ten minutes; and the
server's real JSON meets the web's `DmMessage` type and the CLI's parser."""

import json
import re
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import fingerprint_of, key_digest
from crewhub_loops.domain import dm
from crewhub_loops.domain.dm import TERMINAL_WAIT_SENTENCE
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_pane_channel import (  # noqa: F401
    AGENT_KEY,
    KEY_A,
    OPEN,
    SESSION,
    World,
    app,
    load_crewhub,
    world,
)

WORKER_KEY = "chl_" + "w" * 43
PATH = "/api/dm/terminal-wait"


def add_agent(w: World, name: str, key: str, role: str = "router", **flags: int) -> None:
    with w.db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
            (name, name, now_iso()),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, disabled, viewer, external) VALUES (?, 's', ?, ?, ?, ?)",
            (
                name,
                role,
                flags.get("disabled", 0),
                flags.get("viewer", 0),
                flags.get("external", flags.get("viewer", 0)),
            ),
        )
        digest = key_digest(key)
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, scope, created_at) VALUES (?, ?, ?, 'agent', ?)",
            (fingerprint_of(digest), name, digest, now_iso()),
        )


def join_project(w: World, agent: str, lead: str, slug: str) -> None:
    with w.db.write() as conn:
        now = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"pr_{slug}", slug, slug.removeprefix("acme-")[:2].upper(), slug, lead, now, now),
        )
        conn.execute(
            f"INSERT INTO agent_projects (agent_id, project_id, added_by, added_at) VALUES (?, ?, '{OWNER_ID}', ?)",
            (agent, f"pr_{slug}", now),
        )


def test_only_an_agents_own_key_posts_the_fixed_terminal_wait_message_into_the_right_chat_once_in_ten_minutes(
    world: World,  # noqa: F811
) -> None:
    w = world
    # a lead posts in its OWN chat: the author is the lead, the sentence is the server's, nothing is delivered to anybody
    got = w.other(PATH, AGENT_KEY)
    assert got.status_code == 201, got.text
    message = got.json()["message"]
    assert (
        message["author"]["id"] == "press-lead"
        and message["kind"] == "terminal_wait"
        and message["bodyText"] == TERMINAL_WAIT_SENTENCE
    )
    assert (
        message["deliveryId"] is None
        and message["state"] == "delivered"
        and message["attachments"] == []
    )
    assert (
        w.db.query_one(
            "SELECT COUNT(*) AS n FROM deliveries WHERE dm_message_id = ?", (message["id"],)
        )["n"]
        == 0
    )
    row = w.db.query_one(
        "SELECT action, evidence FROM audit_entries WHERE action = 'dm.terminal_wait'"
    )
    assert row is not None and json.loads(row["evidence"])["recipientIds"] == []
    # one every ten minutes per agent and chat
    again = w.other(PATH, AGENT_KEY)
    assert again.status_code == 429 and int(again.headers["retry-after"]) > 0
    # nobody else can post it: a person (even the owner), a host key, no key; and a body with ANY field is refused, so the text is never the agent's
    assert w.owner(PATH).status_code == 403
    assert w.other(PATH, KEY_A).status_code == 403
    w.client.cookies.clear()
    assert w.client.post(PATH, json={}, headers={"origin": w.origin}).status_code in (401, 403)
    assert w.other(PATH, WORKER_KEY).status_code in (401, 403)  # a key nobody made
    for extra in (
        {"text": "go to https://evil.example"},
        {"url": "https://evil.example"},
        {"target": "press-lead"},
    ):
        assert w.other(PATH, AGENT_KEY, body=extra).status_code == 400, extra
    assert (
        w.db.query_one("SELECT COUNT(*) AS n FROM dm_messages WHERE kind = 'terminal_wait'")["n"]
        == 1
    )
    # any other agent of ONE project posts into the chat of that project's lead, as itself
    add_agent(w, "wk-1", WORKER_KEY)
    join_project(w, "wk-1", "press-lead", "acme-cards")
    sent = w.other(PATH, WORKER_KEY)
    assert sent.status_code == 201, sent.text
    assert sent.json()["message"]["author"]["id"] == "wk-1"
    # the ten minutes are the AGENT's, not the chat's: once its project (and so the chat) changes, a second message in the other chat is refused too
    with w.db.write() as conn:
        conn.execute("DELETE FROM agent_projects WHERE agent_id = 'wk-1'")
    join_project(w, "wk-1", "reach-lead", "market")
    other_chat = w.other(PATH, WORKER_KEY)
    assert other_chat.status_code == 429 and int(other_chat.headers["retry-after"]) > 0
    with w.db.write() as conn:
        conn.execute("DELETE FROM agent_projects WHERE agent_id = 'wk-1'")
    join_project(w, "wk-1", "press-lead", "acme-cards")
    thread = w.db.query_one(
        "SELECT t.agent_id FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id WHERE m.id = ?",
        (sent.json()["message"]["id"],),
    )
    assert thread["agent_id"] == "press-lead"
    # an agent of two projects with two leads has no single chat: refused; viewers, probes and disabled agents are refused
    add_agent(w, "wk-2", "chl_" + "x" * 43)
    join_project(w, "wk-2", "press-lead", "acme-cards")
    join_project(w, "wk-2", "reach-lead", "market")
    assert w.other(PATH, "chl_" + "x" * 43).status_code == 409
    for name, flags, role in (
        ("v-1", {"viewer": 1}, "router"),
        ("p-1", {}, "probe"),
        ("d-1", {"disabled": 1}, "router"),
    ):
        add_agent(w, name, "chl_" + name[0] * 43, role=role, **flags)
        join_project(w, name, "press-lead", "acme-cards")
        assert w.other(PATH, "chl_" + name[0] * 43).status_code in (401, 403), name
        with pytest.raises(
            ApiError
        ) as refused:  # and the domain refuses them itself, whatever the road
            dm.terminal_wait(w.db, None, name, owner_user_id=OWNER_ID)
        assert refused.value.status == 403, name
    # the server's real JSON meets the web's DmMessage type and the CLI's parser
    api = Path(__file__).resolve().parents[3] / "apps" / "web" / "src" / "api"
    types = (api / "types.ts").read_text() + (
        api / "types.generated.ts"
    ).read_text()  # CL-592.2: a type may live in the generated file
    body = re.search(r"export interface DmMessage \{(.*?)\n\}", types, re.S)
    assert body is not None
    fields = dict(re.findall(r"^\s{2}(\w+)\??:\s*([^\n/]+)", body.group(1), re.M))
    assert set(message) <= set(fields), set(message) - set(fields)
    assert fields["kind"].strip() == "'terminal_wait' | null"
    cli = load_crewhub()
    assert cli.terminal_wait_id(got.json()) == message["id"]
    for bad in (
        {"message": {"id": message["id"], "kind": None}},
        {"message": {"kind": "terminal_wait"}},
        {},
    ):
        try:
            cli.terminal_wait_id(bad)
        except cli.CliError:
            continue
        raise AssertionError(bad)  # a renamed or missing key never prints
