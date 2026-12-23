"""CL-954: a change of a lane names the revision it was based on, on every lane route: a browser that
names none, or an older one, changes nothing. A key may leave it out (an older command line)."""

import os

import pytest

from owner_id import OWNER_ID
from test_real_door_agents import _agents

LANE = {"session": "door", "pane": "door:1", "effort": "high"}
CHANGES = {
    "": {**LANE, "kind": "claude", "model": "sonnet", "accountId": 1},
    "/account": {"accountId": 2},
    "/model": {"model": "sonnet", "effort": "low"},
    "/permission-mode": {"permissionMode": "bypassPermissions"},
    "/program-dir": {"programDir": None},
}


@pytest.mark.parametrize("route", CHANGES)
def test_a_lane_is_changed_only_on_the_revision_that_was_read(route: str, real_door) -> None:  # type: ignore[no-untyped-def]
    door, owner = real_door, real_door.session(OWNER_ID, "admin")
    o = {"origin": door.origin}
    (state,) = _agents(door, owner, o, 1)
    url, cwd = f"/api/agents/{state['name']}/lane", f"{os.environ['CHL_AGENT_HOME']}/w"
    codex = route == "/program-dir"
    first = {**LANE, "cwd": cwd, "kind": "codex" if codex else "claude"}
    first |= {"model": "gpt-5.6"} if codex else {"model": "opus", "accountId": 1}
    made = owner.put(url, json=first, headers=o)  # no lane yet, so no revision to name
    assert made.status_code == 200, made.text
    now = made.json()["revision"]
    with door.db.write() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO claude_accounts (id, label, config_dir) VALUES (2, 'two', ?)",
            (f"{cwd}-two",),
        )
        conn.execute("UPDATE agent_lanes SET desired_program_dir = ? WHERE kind = 'codex'", (cwd,))

    def row() -> dict[str, object]:
        found = door.db.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (state["name"],))
        return dict(found)

    change = {**CHANGES[route], **({"cwd": cwd} if route == "" else {})}
    before = row()
    none = owner.put(url + route, json=change, headers=o)
    assert none.status_code == (409 if route == "" else 400), none.text
    old = owner.put(url + route, json={**change, "revision": now + 1}, headers=o)
    assert (old.status_code, old.json()["error"]["code"]) == (409, "request_stale")
    assert row() == before
    done = owner.put(url + route, json={**change, "revision": now}, headers=o)
    assert (done.status_code, done.json()["revision"]) == (200, now + 1), done.text
