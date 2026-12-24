"""CL-853: while nobody can read whether the project roles are on, an agent's ordinary writes are
refused, and every road that takes access away still works for the agent that may walk it. Over the
real door: the installation lead's admin key, the owner's message and the owner's click, all of it
AFTER the switch became unreadable."""

from collections.abc import Callable
from typing import Any

import pytest

from owner_id import OWNER_ID

OURS, THEIRS = "crewhub-loops", "acme-reach"
WORDS = (
    "crewhub cannot read whether the project roles are on, so nothing was saved."
    " Tell an admin of crewhub."
)


def _unknown_value(db: Any) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced','\"loog\"','t',?)",
            (OWNER_ID,),
        )


def _no_table(db: Any) -> None:
    with db.exclusive("a test takes a table away") as conn:
        conn.execute("PRAGMA legacy_alter_table = ON")
        conn.execute("ALTER TABLE project_access_seed RENAME TO gone")


LOST = {"an unknown value": _unknown_value, "no table": _no_table}


class World:
    def __init__(self, door: Any) -> None:
        self.db = door.db
        self.owner, self.click = door.session(OWNER_ID), {"origin": door.origin}
        self.lead = door.key("x", scope="admin")  # `loop-lead`, which also leads OURS
        self.agent = door.key("mate")
        door.make_agent("spare")  # in no project: only such an agent can be removed
        for slug in (OURS, THEIRS):
            self.did(self.owner.put(f"/api/agents/mate/projects/{slug}", headers=self.click))
        project = self.one(f"SELECT id FROM projects WHERE slug='{THEIRS}'")
        self.did(
            self.owner.post(
                "/api/agent-rights",
                json={"agentId": "mate", "right": "project_admin", "projectId": project},
                headers=self.click,
            )
        )
        self.right = self.one("SELECT id FROM agent_rights WHERE agent_id='mate'")

    @staticmethod
    def did(answer: Any) -> Any:
        assert answer.status_code in (200, 201, 204), (answer.status_code, answer.text[:300])
        return answer.json() if answer.content else None

    def one(self, sql: str) -> Any:
        return tuple(self.db.query_one(sql))[0]

    def asked(self, call: Callable[[dict[str, str]], Any]) -> Any:
        """The owner writes, the lead asks, the owner clicks, the lead asks again."""
        sent = self.owner.post(
            "/api/dm/threads/loop-lead/messages",
            json={"clientId": "taken", "bodyMarkdown": "please take that away"},
            headers=self.click,
        )
        named = {"crewhub-request-message": self.did(sent)["message"]["id"]}
        first = call(named)
        if first.status_code != 409:
            return first
        error = first.json()["error"]
        assert error["code"] == "confirmation_required", error
        ident = error["detail"]["delegationId"]
        self.did(self.owner.post(f"/api/delegations/{ident}/confirm", headers=self.click))
        return call(named)


def _revision(w: World, table: str, where: str) -> int:
    return int(w.one(f"SELECT revision FROM {table} WHERE {where}"))  # noqa: S608


# what the lead sends, and the count that must be 0 afterwards
TAKES: dict[str, tuple[Callable[[World, dict[str, str]], Any], str]] = {
    "a member out of its own project": (
        lambda w, h: w.lead.delete(f"/api/agents/mate/projects/{OURS}", headers=h),
        "SELECT count(*) FROM agent_projects m JOIN projects p ON p.id=m.project_id"
        f" WHERE m.agent_id='mate' AND p.slug='{OURS}'",
    ),
    "an agent switched off": (
        lambda w, h: w.lead.patch(
            "/api/agents/mate",
            json={
                "disabled": True,
                "revision": _revision(w, "agents", "principal_id='mate'"),
            },
            headers=h,
        ),
        "SELECT count(*) FROM agents WHERE principal_id='mate' AND disabled=0",
    ),
    "an agent removed": (
        lambda w, h: w.lead.delete("/api/agents/spare", headers=h),
        "SELECT count(*) FROM agents WHERE principal_id='spare'",
    ),
    "a right revoked": (
        lambda w, h: w.lead.post(f"/api/agent-rights/{w.right}/revoke", headers=h),
        "SELECT count(*) FROM agent_rights WHERE agent_id='mate' AND revoked_at IS NULL",
    ),
    "a project archived": (
        lambda w, h: w.lead.post(
            f"/api/projects/{THEIRS}/archive",
            json={"revision": _revision(w, "projects", f"slug='{THEIRS}'")},
            headers=h,
        ),
        f"SELECT count(*) FROM projects WHERE slug='{THEIRS}' AND archived_at IS NULL",
    ),
}


@pytest.mark.parametrize("lost", LOST)
@pytest.mark.parametrize("what", TAKES)
def test_access_is_taken_away_over_the_real_road(real_door: Any, what: str, lost: str) -> None:
    w = World(real_door)
    send, left = TAKES[what]
    LOST[lost](w.db)
    assert w.one(left) == 1
    answer = w.asked(lambda h: send(w, h))
    assert (answer.status_code // 100, w.one(left)) == (2, 0), (answer.status_code, answer.text)


@pytest.mark.parametrize("lost", LOST)
def test_nothing_else_goes_through_for_an_agent_then(real_door: Any, lost: str) -> None:
    w = World(real_door)
    ticket = w.did(
        w.owner.post("/api/tickets", json={"project": OURS, "title": "T"}, headers=w.click)
    )["ticket"]["key"]
    LOST[lost](w.db)
    counts = "SELECT (SELECT count(*) FROM comments)+(SELECT count(*) FROM tickets)"
    before = w.one(counts)
    for sent in (
        w.agent.post(f"/api/tickets/{ticket}/comments", json={"bodyMarkdown": "hello"}),
        w.agent.post("/api/tickets", json={"project": OURS, "title": "New"}),
    ):
        assert (sent.status_code, sent.json()["error"]["code"]) == (503, "unavailable")
    # a member out of a project that somebody else leads, and a member in: not taken along
    out = w.asked(lambda h: w.lead.delete(f"/api/agents/mate/projects/{THEIRS}", headers=h))
    assert (out.status_code, out.json()["error"]["message"]) == (503, WORDS)
    assert w.one(counts) == before
    assert w.one("SELECT count(*) FROM agent_projects WHERE agent_id='mate'") == 2
