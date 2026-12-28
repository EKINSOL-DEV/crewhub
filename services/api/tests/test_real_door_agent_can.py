"""CL-970: what an agent can do now, through the REAL door: a card stands in the list exactly when its real request is done, what is not there gives no
sign, and the question leaves nothing behind."""

import json
import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import agent_can as route
from crewhub_loops.api.routers.plugins import decide_access
from crewhub_loops.auth import role_counts, write_boundary
from crewhub_loops.contracts.plugins import PluginManifest
from door_checks import PROJECT_LEAD, error_code
from owner_id import OWNER_ID
from roles_stand import roles_off
from test_plugin_permissions import ADMIN, _install
from test_plugin_permissions import app as app
from test_plugin_receipts import declared, mount
from test_plugin_reviews import _decision, _row
from test_real_door_threads import HERE, NAME, _bot, _message, _on

ROOT = Path(__file__).resolve().parents[3]
ASK, TEXT = "/api/agents/me/can", "Plans the presses. Paper is ordered on Tuesday."
BOTH = ["threads.read", "threads.write"]


def door_settings(tmp_path):  # type: ignore[no-untyped-def]
    """Threads, and one plugin that says something to agents."""
    plugins = tmp_path / "plugins"
    for name in ("hello", "threads"):
        shutil.copytree(
            ROOT / "plugins" / name, plugins / name, ignore=shutil.ignore_patterns("__pycache__")
        )
    manifest = plugins / "hello" / "plugin.json"
    manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"forAgents": TEXT}))
    return {"plugins_dir": plugins}


def _sql(door: Any, *lines: str) -> None:
    with door.db.write() as conn:
        for line in lines:
            conn.execute(line)


def _of(client: Any, project: str = HERE) -> dict[str, Any] | None:
    answer = client.get(ASK)
    assert answer.status_code == 200, answer.text
    return next((p for p in answer.json()["projects"] if p["project"] == project), None)


def _cards(client: Any) -> list[str]:
    found = _of(client)
    assert found is not None
    return [card["id"] for card in found["can"]]


def _plugin(door: Any, owner: Any, o: dict[str, str], on: bool) -> None:
    seen = owner.get(f"/api/plugins?project={HERE}").json()["plugins"]
    revision = next(p["revision"] for p in seen if p["id"] == "hello")
    body = {"enabled": on, "revision": revision}
    done = owner.put(f"/api/projects/{HERE}/plugins/hello", json=body, headers=o)
    assert done.status_code == 200, done.text


@pytest.fixture
def world(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The owner, and three agents of the project: its lead, an ordinary member and one from outside."""
    monkeypatch.setattr(route, "PER_MINUTE", 1000)
    o = {"origin": real_door.origin}
    owner = real_door.session(OWNER_ID, "admin")
    who = {"lead": real_door.key(PROJECT_LEAD), "member": real_door.key("web-lead")}
    who["outside"] = _bot(real_door, owner, o)
    for name in ("web-lead", "some-bot"):
        assert owner.put(f"/api/agents/{name}/projects/{HERE}", headers=o).status_code == 200
    return real_door, owner, o, who


@pytest.mark.parametrize("boundary", ["off", "on"])
def test_a_card_is_there_exactly_when_the_real_request_is_done(world: Any, boundary: str) -> None:
    door, _, _, who = world
    roles_off(door.db)
    sent = iter(range(1000))

    def look() -> dict[str, list[str]]:
        said = {}
        for name, client in who.items():
            said[name] = _cards(client)  # asked before the real one
            first = {"title": NAME, **_message(f"{name}-{next(sent)}")}
            real = {
                "threads.read": client.get("/api/threads", params={"project": HERE}),
                "threads.write": client.post(f"/api/projects/{HERE}/threads", json=first),
            }
            assert said[name] == [card for card, got in real.items() if got.is_success], name
        return said

    assert look() == {"lead": [], "member": [], "outside": []}  # Threads is off
    _on(door, boundary)
    assert look() == {"lead": BOTH, "member": BOTH, "outside": ["threads.read"]}
    _sql(door, f"INSERT INTO external_agent_wakes VALUES ('some-bot', '{PROJECT_LEAD}')")
    assert look()["outside"] == BOTH
    _sql(door, "UPDATE global_features SET value = 'true' WHERE key = 'roles_enforced'")
    assert look()["member"] == BOTH
    _sql(
        door,
        "INSERT INTO project_access_revisions (project_id, revision, operation_id, plan_kind, saved_by, saved_at)"
        " SELECT project_id, max(revision) + 1, 'op-taken', 'save', 'test', 't' FROM project_access_revisions"
        f" WHERE project_id = (SELECT id FROM projects WHERE slug = '{HERE}')",
        "UPDATE project_roles SET to_rev = (SELECT revision FROM project_access_revisions"
        " WHERE operation_id = 'op-taken') WHERE principal_id = 'web-lead' AND to_rev IS NULL"
        f" AND project_id = (SELECT id FROM projects WHERE slug = '{HERE}')",
    )
    assert "threads.write" not in look()["member"]  # it has no role any more
    _sql(door, f"UPDATE projects SET archived_at = 't' WHERE slug = '{HERE}'")
    assert _of(who["lead"]) is None


def test_what_is_not_there_gives_no_sign(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Off, not installed, not allowed and a fault: the same status, bytes and mark; and nothing of a project that is not its own."""
    door, owner, o, who = world
    bot = who["outside"]

    def seen(client: Any = bot) -> tuple[int, bytes, str]:
        got = client.get(ASK)
        return got.status_code, got.content, got.headers["etag"]

    off = seen()
    assert off[0] == 200 and json.loads(off[1])["projects"] == [
        {"project": HERE, "can": [], "fromPlugins": []}
    ]
    _plugin(door, owner, o, True)
    on = seen()
    assert _of(bot)["fromPlugins"] == [{"plugin": "hello", "title": "Hello", "text": TEXT}]
    same = bot.get(ASK, headers={"if-none-match": on[2]})
    assert (same.status_code, same.content) == (304, b"")
    _plugin(door, owner, o, False)
    assert seen() == off
    again = bot.get(ASK, headers={"if-none-match": on[2]})  # the old mark hides nothing
    assert (again.status_code, again.content) == off[:2]

    _on(door)
    assert _cards(bot) == ["threads.read"]
    with monkeypatch.context() as fault:

        def broken(*_: Any) -> None:
            raise RuntimeError("a fault")

        for card in route.agent_can.CARDS:
            fault.setitem(card.__dict__, "ask", broken)
        assert seen() == off
    with monkeypatch.context() as gone:
        for card in route.agent_can.CARDS:
            gone.setitem(card.__dict__, "installed", broken)
        assert seen() == off
    _sql(door, "DELETE FROM project_plugins WHERE plugin_id = 'threads'")
    _sql(
        door,
        f"INSERT INTO project_plugins SELECT id, 'threads', 1, 1, 't', '{OWNER_ID}' FROM projects WHERE slug = 'acme-shop'",
    )
    assert seen() == off  # on in a project that is not its own
    assert owner.delete(f"/api/agents/some-bot/projects/{HERE}", headers=o).status_code == 200
    assert bot.get(ASK).json() == {"projects": []}


def _lines(caplog: pytest.LogCaptureFixture, client: Any) -> list[int]:
    """The levels of what one question writes in the log about the cards it leaves out."""
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=route.agent_can.log.name):
        assert _cards(client) == []
    return [r.levelno for r in caplog.records if r.name == route.agent_can.log.name]


def test_a_project_without_threads_writes_no_ordinary_line(
    world: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _, _, _, who = world
    for name, client in who.items():
        assert _lines(caplog, client) == [logging.DEBUG] * 2, name


def test_a_fault_keeps_its_ordinary_line(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Also a refusal of a kind that is not known here, whatever its words say."""
    door, _, _, who = world
    _on(door)
    words = "feature_off: Threads is off in this project."
    codes = ("unavailable", "roles_switch_unreadable", "conflict")
    for fault in (RuntimeError(words), *(ApiError(code, words) for code in codes)):

        def broken(*_: Any, fault: Exception = fault) -> None:
            raise fault

        for card in route.agent_can.CARDS:
            monkeypatch.setitem(card.__dict__, "ask", broken)
        assert _lines(caplog, who["lead"]) == [logging.INFO] * 2, repr(fault)


def test_the_route_of_a_card_exists_and_a_write_is_under_the_boundary() -> None:
    """The boundary lets a route pass that it does not know, so a wrong one would say yes."""
    routes = (ROOT / "docs" / "route-access.txt").read_text()
    for card in route.agent_can.CARDS:
        at = f"\n{card.method}\t{card.route}\t"
        assert f"{at}guard\t" in routes, card.id
        if card.method != "GET":
            assert f"{at}write-boundary\tcovered:" in routes, card.id
            # judged in its own route and not at the door, so the door says nothing about it
            assert f"{at}write-boundary\tcovered:body_project" not in routes, card.id


def test_the_words_of_a_plugin_are_gone_when_its_access_is_taken_back(app: Any) -> None:  # noqa: F811
    _install(app)
    mount(app, declared(guard=False).model_copy(update={"for_agents": TEXT}))

    def said() -> list[str]:
        return [p.text for p in route.agent_can._from_plugins(app, "pr_1")]

    assert said() == []
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "approve"), ADMIN)
    assert said() == [TEXT]
    decide_access(app, "alpha", "demo", "stable", _decision(_row(app), "revoke"), ADMIN)
    assert said() == []


def test_the_question_leaves_nothing_behind(
    world: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The database is the same row by row, nobody is noted by the boundary, and the counts of the roles are the same; also when nobody can read whether
    the roles are on."""
    door, owner, o, who = world
    _on(door, "on")
    _plugin(door, owner, o, True)
    _sql(door, f"INSERT INTO external_agent_wakes VALUES ('some-bot', '{PROJECT_LEAD}')")
    noted: list[Any] = []
    monkeypatch.setattr(write_boundary.Recorder, "submit", lambda _, hit: noted.append(hit))
    counts = role_counts.RoleCounts(tmp_path / "counts.db", door.db, role_counts.Mark())
    monkeypatch.setitem(role_counts._of, door.db, counts)

    def counted() -> tuple[Any, ...]:
        return counts._now.asked, counts._now.why, list(counts._queue)

    def roles(value: str) -> None:
        _sql(
            door,
            "DELETE FROM global_features WHERE key = 'roles_enforced'",
            f"INSERT INTO global_features (key, value, updated_at, updated_by) VALUES ('roles_enforced', '{value}', 't', '{OWNER_ID}')",
        )

    def real(status: int) -> None:
        """What the list says of the write is what the write says, and that one does count."""
        before = counted()
        for name, client in who.items():
            assert client.get("/api/threads", params={"project": HERE}).status_code == 200, name
            first = {"title": NAME, **_message(f"{name}-{status}")}
            got = client.post(f"/api/projects/{HERE}/threads", json=first)
            assert got.status_code == status, (name, got.text)
        assert counted() != before

    own = ("agent_keys", "user_sessions", "sessions", "sqlite_sequence")  # when a key was used last

    def everything() -> dict[str, list[tuple[Any, ...]]]:
        tables = door.db.query("SELECT name FROM sqlite_schema WHERE type = 'table'")
        return {
            t["name"]: [tuple(row) for row in door.db.query(f'SELECT * FROM "{t["name"]}"')]
            for t in tables
            if t["name"] not in own
        }

    def ask(expected: list[str]) -> None:
        before = everything(), counted()
        for client in who.values():
            assert _cards(client) == expected
        assert (everything(), counted()) == before
        assert noted == []

    for client in who.values():
        client.get("/api/threads")  # what the first request of a key writes about it
    roles('"log"')
    ask(BOTH)
    with monkeypatch.context() as refused:
        no = write_boundary.Verdict(False, "no_standing")
        refused.setattr(write_boundary, "judge", lambda *_, **__: no)
        ask([])  # the door says no to the write, and the same rule to the reading
    whole = who["outside"].get(ASK).json()
    real(201)
    roles('"?"')
    ask(["threads.read"])
    broken = who["outside"].get(ASK)
    [mine] = whole["projects"]
    assert broken.json() == {"projects": [mine | {"can": mine["can"][:1], "fromPlugins": []}]}
    assert "etag" in broken.headers and "switch" not in broken.text and "role" not in broken.text
    real(503)


def test_only_an_agent_with_a_key_of_its_own_asks_and_not_too_often(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    door, owner, _, who = world
    others = {kind: door.key(kind, kind) for kind in ("reader", "viewer", "builder", "probe")}
    others |= {"admin key": door.key("any", scope="admin"), "person": owner}
    for name, client in others.items():
        assert client.get(ASK).status_code == 403, name
    monkeypatch.setattr(route, "PER_MINUTE", 10)
    monkeypatch.setattr(route, "_pace", type(route._pace)())
    assert [who["member"].get(ASK).status_code for _ in range(11)] == [200] * 10 + [429]
    late = who["member"].get(ASK)
    assert error_code(late) == "too_many_requests" and int(late.headers["retry-after"]) > 0
    assert who["lead"].get(ASK).status_code == 200  # each has its own number


@pytest.mark.parametrize(
    "text", ["", "x" * 301, "two\nlines", "hidden\u202eturn", "k chl_" + "a1" * 20]
)
def test_a_text_for_agents_is_one_short_plain_line(text: str) -> None:
    whole = json.loads((ROOT / "plugins" / "hello" / "plugin.json").read_text())
    assert PluginManifest.model_validate(whole | {"forAgents": f" {TEXT} "}).for_agents == TEXT
    with pytest.raises(ValueError, match="forAgents"):
        PluginManifest.model_validate(whole | {"forAgents": text})
