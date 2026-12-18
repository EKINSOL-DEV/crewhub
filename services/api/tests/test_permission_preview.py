"""CL-847: the roles preview tells the owner what an agent would LOSE before the standard roles go to every project.

In memory, no database: a person who is a member keeps everything; an agent that writes in a project it is not a member of would lose its
writes there, and the entry says how many writes it made."""

from typing import Any

from crewhub_loops.auth.permission_preview import build_preview


class FakeDb:
    """The four reads the preview makes, answered from canned rows."""

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[dict[str, Any]]:
        if "FROM projects" in sql:
            return [{"id": "p1", "slug": "alpha", "name": "Alpha", "lead_id": "boss"}]
        if "FROM users" in sql:
            return [{"id": "ann", "name": "Ann", "role": "member"}]
        if "FROM agents" in sql:
            return [
                {"id": "boss", "name": "Boss", "role": "lead", "operator": 0},
                {"id": "stray", "name": "Stray", "role": "lead", "operator": 0},
            ]
        return []  # agent_projects: nobody is a plain member


def test_an_agent_outside_the_project_would_lose_its_writes_and_a_member_person_nothing() -> None:
    report = build_preview(FakeDb(), {("stray", "alpha"): 7})
    by_principal = {e["principal"]: e for e in report["entries"]}
    assert report["proposed"] is True
    assert "ann" not in by_principal  # a member keeps every right today's rules give them
    assert (
        by_principal["boss"]["lost"] == []
    )  # the designated lead keeps every plain right (a project-admin right is only conditional)
    stray = by_principal["stray"]
    assert stray["roles"] == ["viewer"]
    assert "ticket.create" in stray["lost"] and "comment.create" in stray["lost"]
    assert stray["observedWrites"] == 7  # a real loss, not a theoretical one
    assert report["byAgent"][0]["id"] == "stray"
