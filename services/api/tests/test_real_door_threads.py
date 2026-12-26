"""Threads (CL-969) through the REAL door: its routes for who is of the project, and nothing at all for anybody else, in the words that an unknown id
gives, also with the write boundary on."""

from typing import Any

import pytest

from crewhub_loops.domain import thread_search
from door_checks import PROJECT_LEAD, error_code, new_ticket
from owner_id import OWNER_ID
from test_real_door_restricted import _mark

HERE, LEAD = "crewhub-loops", PROJECT_LEAD
NAME = "The name of the thread"
SEARCH = "/api/threads/search"


def _message(sent: str, text: str = "Is it done?") -> dict[str, str]:
    return {"spoken": text, "clientId": sent}


def _on(door: Any, boundary: str = "off") -> None:
    with door.db.write() as conn:
        conn.execute(
            "INSERT INTO project_plugins SELECT id, 'threads', 1, 1, 't', ? FROM projects WHERE slug = ?",
            (OWNER_ID, HERE),
        )
        conn.execute("DELETE FROM global_features WHERE key = 'agent_write_boundary'")
        conn.execute(
            "INSERT INTO global_features (key, value, updated_at, updated_by) VALUES ('agent_write_boundary', ?, 't', ?)",
            (f'"{boundary}"', OWNER_ID),
        )


def _bot(door: Any, owner: Any, o: dict[str, str]) -> Any:
    made = owner.post(
        "/api/agents",
        json={"name": "some-bot", "displayName": "Some bot", "external": True},
        headers=o,
    )
    assert made.status_code == 201
    return door.key("some-bot")


def test_a_person_the_lead_and_the_outside_agent_of_the_project_talk(real_door: Any) -> None:
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    bot, lead = _bot(door, owner, o), door.key(LEAD)
    _on(door, "on")
    assert owner.put(f"/api/agents/some-bot/projects/{HERE}", headers=o).status_code == 200
    with door.db.write() as conn:
        conn.execute("INSERT INTO external_agent_wakes VALUES ('some-bot', ?)", (LEAD,))
    first = {"title": NAME, **_message("a")}
    made = bot.post(f"/api/projects/{HERE}/threads", json=first)
    assert made.status_code == 201
    thread = made.json()["thread"]
    at = f"/api/threads/{thread['id']}"
    again = bot.post(f"/api/projects/{HERE}/threads", json=first)
    assert again.json()["thread"] == thread
    assert (thread["lead"]["id"], thread["leadTold"], thread["leadReadTo"]) == (LEAD, False, 0)
    [listed] = lead.get("/api/threads", params={"unread": True}).json()["threads"]
    assert (listed["title"], listed["unread"], listed["messages"]) == (NAME, 1, 1)
    assert lead.post(f"{at}/read", json={"readFrom": 1, "readTo": 1}).status_code == 204
    assert lead.get("/api/threads", params={"unread": True}).json()["threads"] == []
    said = {**_message("b", "Yes"), "longer": "It went out."}
    assert lead.post(f"{at}/messages", json=said).status_code == 201
    assert owner.post(f"{at}/messages", json=_message("c", "Good"), headers=o).status_code == 201
    got = bot.get(at, params={"after": 1, "limit": 1}).json()
    assert (got["thread"]["unread"], got["thread"]["leadReadTo"], got["more"]) == (2, 1, True)
    [message] = got["messages"]
    assert [m["outside"] for m in bot.get(at).json()["messages"]] == [True, False, False]
    [newest] = bot.get(at, params={"limit": 1}).json()["messages"]
    assert (newest["number"], newest["spoken"]) == (3, "Good")
    for number in (3, 1):  # the lead reads on; a late one never takes it back
        assert lead.post(f"{at}/read", json={"readFrom": 1, "readTo": number}).status_code == 204
        assert owner.get(at).json()["thread"]["leadReadTo"] == 3
    listed = owner.get("/api/threads", params={"project": HERE}).json()
    [row] = listed["threads"]
    assert (row["lastAuthor"]["id"], row["lastSpoken"], row["readTo"]) == (OWNER_ID, "Good", 0)
    assert listed["outside"] is row["outside"] is True  # the page warns who writes here
    assert owner.delete(f"/api/agents/some-bot/projects/{HERE}", headers=o).status_code == 200
    assert owner.get(at).json()["thread"]["outside"] is False
    assert (message["number"], message["author"]["id"], message["longer"]) == (
        2,
        LEAD,
        "It went out.",
    )


@pytest.mark.parametrize("boundary", ["off", "on"])
def test_for_everybody_else_it_is_as_if_there_were_no_thread(real_door: Any, boundary: str) -> None:
    """A person who is restricted to Intake, an outside agent that was asked on one ticket by its name, a lead of no project here, and the keys that only
    read. Each hears from every route the same about this thread and this project as about none, and the feed of events holds no line of it."""
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    bot, restricted = _bot(door, owner, o), door.session("rina", "member")
    ticket = new_ticket(owner, o)
    asked = {"bodyMarkdown": "Can you look, @some-bot?"}
    assert owner.post(f"/api/tickets/{ticket['key']}/comments", json=asked, headers=o).is_success
    _mark(door, "rina")
    _on(door, boundary)
    first = {"title": NAME, **_message("a")}
    made = owner.post(f"/api/projects/{HERE}/threads", json=first, headers=o)
    assert made.status_code == 201
    thread = made.json()["thread"]["id"]
    # on that one ticket it may answer, so what follows is about an agent with a tie
    assert bot.post(
        f"/api/tickets/{ticket['key']}/comments", json={"bodyMarkdown": "Yes"}
    ).is_success
    events = "SELECT count(*) AS n FROM events WHERE type = 'thread.written'"
    who = {"restricted": restricted, "one ticket": bot, "other lead": door.key("boss")}
    who |= {kind: door.key(kind, kind) for kind in ("reader", "viewer", "builder")}
    with door.db.write() as conn:  # members of the project, and still they read no thread
        conn.execute(
            "INSERT OR IGNORE INTO agent_projects SELECT a.principal_id, p.id, ?, 't' FROM agents a, projects p"
            " WHERE p.slug = ? AND (a.reader = 1 OR a.viewer = 1 OR a.is_builder_reader = 1)",
            (OWNER_ID, HERE),
        )

    def answers(client: Any, thread: str, project: str) -> list[tuple[int, str]]:
        at, mine = f"/api/threads/{thread}", {} if "authorization" in client.headers else o
        return [
            (answer.status_code, answer.text)
            for answer in (
                client.get("/api/threads", params={"project": project}),
                client.get(at),
                client.post(f"/api/projects/{project}/threads", json=first, headers=mine),
                client.post(f"{at}/messages", json=_message("b"), headers=mine),
                client.post(f"{at}/read", json={"readFrom": 1, "readTo": 1}, headers=mine),
                client.post(SEARCH, json={"words": "thread", "project": project}, headers=mine),
                client.post(f"{at}/messages/1/erase", headers=mine),
                client.post(f"{at}/title/erase", headers=mine),
                client.post(f"{at}/close", json={"seen": 1}, headers=mine),
                client.post(f"{at}/reopen", headers=mine),
            )
        ]

    for name, client in who.items():
        real = answers(client, thread, HERE)
        assert real == answers(client, "th_000000000000", "none"), name
        assert {status for status, _ in real} <= {403, 404}, name
        feed = client.get("/api/events", params={"limit": 200})
        for text in (feed.text, client.get("/api/threads").text):
            assert '"thread.' not in text, name
            assert NAME not in text and thread not in text, name
    assert door.db.query_one(events)["n"] == 1
    assert "thread.written" in owner.get("/api/events", params={"limit": 200}).text


@pytest.mark.parametrize("boundary", ["off", "on"])
def test_who_may_read_may_search_and_a_search_writes_nothing(
    real_door: Any, boundary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why the write boundary leaves the search alone (`read_only_validate`): it writes nothing, and the same function decides who may search as for the list.
    One table for both: the list of threads and a search give every reader the same yes or no, also with Threads off and in an archived project."""
    monkeypatch.setattr(thread_search, "PER_MINUTE", 100)
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    bot, restricted = _bot(door, owner, o), door.session("rina", "member")
    _mark(door, "rina")
    _on(door, boundary)
    body = {"title": NAME, **_message("a")}
    assert owner.post(f"/api/projects/{HERE}/threads", json=body, headers=o).status_code == 201
    who = {"owner": owner, "restricted": restricted, "lead": door.key(LEAD), "bot": bot}
    who |= {"other lead": door.key("boss"), "person": door.session("mia", "member")}
    who |= {kind: door.key(kind, kind) for kind in ("reader", "viewer", "builder")}
    # when a key or a login was used last, and the book of what a key that only reads asked for
    own = ("agent_keys", "user_sessions", "sessions", "reader_reads", "sqlite_sequence")

    def everything() -> dict[str, list[tuple[Any, ...]]]:
        tables = door.db.query("SELECT name FROM sqlite_schema WHERE type = 'table'")
        return {
            t["name"]: [tuple(row) for row in door.db.query(f'SELECT * FROM "{t["name"]}"')]
            for t in tables
            if t["name"] not in own
        }

    def table() -> dict[str, int]:
        """Per reader the status, the same for both; what is found is what is listed."""
        said = {}
        for name, client in who.items():
            mine = {} if "authorization" in client.headers else o
            for project in ({}, {"project": HERE}, {"project": "none"}):
                listed = client.get("/api/threads", params=project)
                found = client.post(SEARCH, json={"words": "ofthethread", **project}, headers=mine)
                assert listed.is_success == found.is_success, (name, project, found.text)
                if listed.is_success:
                    ids = [t["id"] for t in listed.json()["threads"]]
                    assert [t["id"] for t in found.json()["threads"]] == ids, (name, project)
                if project.get("project") == HERE:
                    said[name] = found.status_code
        return said

    for client in who.values():
        client.get("/api/threads")  # what a first request writes about the caller

    def asked() -> dict[str, int]:
        before = everything()
        said = table()
        assert everything() == before  # no event, no line of a journal, nothing
        book = [str(tuple(row)) for row in door.db.query("SELECT * FROM reader_reads")]
        assert book and not any("ofthethread" in line for line in book)
        return said

    assert {name for name, status in asked().items() if status == 200} == {
        "owner",
        "person",
        "lead",
    }
    assert owner.put(f"/api/agents/some-bot/projects/{HERE}", headers=o).status_code == 200
    assert asked()["bot"] == 200
    with door.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't' WHERE slug = ?", (HERE,))
    assert asked()["person"] == 200  # nobody can write there, and it can still be read
    with door.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = NULL WHERE slug = ?", (HERE,))
        conn.execute("UPDATE project_plugins SET enabled = 0")
    assert set(asked().values()) <= {403, 404, 409}


def test_it_is_off_until_a_person_turns_it_on_and_without_its_package(
    real_door: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    where, switch = f"/api/projects/{HERE}/threads", f"/api/projects/{HERE}/plugins/threads"
    first = {"title": NAME, **_message("a")}

    def there() -> list[tuple[int, str]]:
        """What a new thread gives, and the list of this project."""
        got = (
            owner.post(where, json=first, headers=o),
            owner.get("/api/threads", params={"project": HERE}),
        )
        return [(a.status_code, "" if a.is_success else error_code(a)) for a in got]

    off, on = [(409, "feature_off")] * 2, [(201, ""), (200, "")]
    assert there() == off
    for revision, (enabled, then) in enumerate(((True, on), (False, off), (True, on))):
        body = {"enabled": enabled, "revision": revision}
        assert owner.put(switch, json=body, headers=o).status_code == 200
        assert there() == then
    [thread] = owner.get("/api/threads").json()["threads"]  # kept while it was off
    assert thread["title"] == NAME
    monkeypatch.delitem(door.services["plugins"].installed, "threads")
    assert there() == off
    assert owner.get("/api/threads").status_code == 409


def test_a_message_without_what_it_needs_is_refused_and_says_why(real_door: Any) -> None:
    door, o = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID, "admin")
    where = f"/api/projects/{HERE}/threads"
    off = owner.post(where, json={"title": NAME, **_message("a")}, headers=o)
    assert (error_code(off), off.json()["error"]["message"]) == (
        "feature_off",
        "Not saved. Threads is off in this project.",
    )
    _on(door)
    for wrong in ({"title": ""}, {"spoken": "x" * 301}, {"clientId": "a b"}):
        body = {"title": NAME, **_message("a"), **wrong}
        assert owner.post(where, json=body, headers=o).status_code == 400
    assert owner.get("/api/threads").json()["threads"] == []
