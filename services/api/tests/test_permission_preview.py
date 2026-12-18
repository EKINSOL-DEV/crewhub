"""CL-847: the roles preview tells the owner what each person and agent would GAIN or LOSE before the standard roles go to every project.

In memory, no database. One project, its lead, a person, an agent outside the project, a router and a read-only external agent. With the boundary in `log` the
outside agent loses its writes; in `on` the router (refused today) gains them and the outside agent keeps only its conditional standings; the read-only agent and the
person are in the report with empty differences; an unreadable mode is undetermined, never a loss."""

from typing import Any

from crewhub_loops.auth.permission_preview import build_preview


class FakeDb:
    """The five reads the preview makes, answered from canned rows."""

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[dict[str, Any]]:
        if "FROM projects" in sql:
            return [{"id": "p1", "slug": "alpha", "name": "Alpha", "lead_id": "boss"}]
        if "FROM users" in sql:
            return [{"id": "ann", "name": "Ann", "role": "member"}]
        if "FROM agents" in sql:
            plain = {"operator": 0, "builder_reader": 0, "reader": 0, "viewer": 0}
            return [
                {"id": "boss", "name": "Boss", "role": "lead", **plain},
                {"id": "stray", "name": "Stray", "role": "lead", **plain},
                {"id": "post", "name": "Post", "role": "router", **plain},
                {"id": "ext", "name": "Ext", "role": "lead", **{**plain, "reader": 1}},
            ]
        return []  # agent_projects and agent_rights: nobody is a plain member, nobody holds a right


def by_principal(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["principal"]: e for e in report["entries"]}


def test_the_preview_shows_a_real_loss_a_real_gain_and_leaves_the_rest_unchanged() -> None:
    log = by_principal(build_preview(FakeDb(), "log"))
    assert "ticket.create" in log["stray"]["lost"] and "comment.create" in log["stray"]["lost"]
    assert log["stray"]["roles"] == ["viewer"]
    assert log["boss"]["lost"] == []  # the designated lead keeps every plain right
    for unchanged in ("ann", "ext"):  # a person and a read-only agent: in the report, no change
        assert not any(log[unchanged][k] for k in ("lost", "maybeLost", "gained", "maybeGained"))
    assert log["post"]["today"] == "router"  # its own class, not a reader and not an ordinary agent
    assert log["ext"]["roles"] == ["credential ceiling"]  # never a false loss for a reader

    on_report = build_preview(FakeDb(), "on")
    on = by_principal(on_report)
    assert "ticket.create" in on["post"]["gained"]  # refused today, a Contributor under the roles
    assert on["stray"]["lost"] == [] and "ticket.edit_text" in on["stray"]["maybeLost"]
    assert [p["id"] for p in on_report["byPerson"]] == ["ann"]  # an unchanged person is listed

    unknown = by_principal(build_preview(FakeDb(), None))
    assert unknown["stray"]["lost"] == [] and unknown["stray"]["undetermined"]
