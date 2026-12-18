"""CL-847: what each person and agent would GAIN or LOSE in each project under the standard roles.

CL-845 decision 6: the standard roles go to every project at once. Before that switch the owner
reads this report, per project, per person and per agent, so a right an agent needs is seen before
it is lost. Read-only; computed from the database as it is now, with the PROPOSED roles of
`permission_roles.py`, against today's ceilings of the catalogue.

How to read an entry: `lost` = today's checks let this caller do it (a plain yes, or its own
objects) and the proposed role would not; `maybeLost` = today it is conditional and the role does
not hold it; `gained` = the role holds it and today's ceiling is a plain no. `observedWrites` = how
many writes the shadow counters saw this caller make in that project (so a loss that is only
theoretical can be told from one that would bite). Today's ceiling for an agent is the one of the
mode `log` of the agent write boundary: an agent that is not a member of a project can write there
today, and the standard role would stop it.
"""

from __future__ import annotations

from typing import Any

from crewhub_loops.auth.permission_catalogue import CALLERS
from crewhub_loops.auth.permission_roles import project_actions, roles_for, within_ceiling

_CEILING_ONLY_AGENT_ROLES = ("router", "probe")


def _today(kind: str) -> tuple[set[str], set[str]]:
    """(the project actions a caller kind may do today, the ones it may do only conditionally)."""
    from crewhub_loops.auth.permission_catalogue import ACTION_BY_ID

    column = CALLERS.index(kind)
    plain: set[str] = set()
    conditional: set[str] = set()
    for action_id in project_actions():
        letter = ACTION_BY_ID[action_id].ceilings[column]
        if letter in "YO":
            plain.add(action_id)
        elif letter == "C":
            conditional.add(action_id)
    return plain, conditional


def _entry(kind: str, member: bool) -> tuple[list[str], list[str], list[str], list[str]]:
    roles = roles_for(kind, member=member)
    under = within_ceiling(kind, roles) & set(project_actions())
    plain, conditional = _today(kind)
    return (
        [r.id for r in roles],
        sorted(under - plain - conditional),
        sorted(plain - under),
        sorted(conditional - under),
    )


def build_preview(db: Any, observed: dict[tuple[str, str], int]) -> dict[str, Any]:
    """`observed`: (actor, project slug) -> writes seen by the shadow counters."""
    projects = db.query(
        "SELECT id, slug, name, lead_id FROM projects WHERE archived_at IS NULL ORDER BY slug"
    )
    people = db.query(
        "SELECT u.principal_id AS id, p.display_name AS name, u.role AS role FROM users u"
        " JOIN principals p ON p.id = u.principal_id WHERE u.disabled = 0 ORDER BY 1"
    )
    agents = db.query(
        "SELECT a.principal_id AS id, p.display_name AS name, a.role AS role,"
        " a.is_operator AS operator FROM agents a JOIN principals p ON p.id = a.principal_id"
        " WHERE a.disabled = 0 ORDER BY 1"
    )
    members = {
        (str(r["agent_id"]), str(r["project_id"]))
        for r in db.query("SELECT agent_id, project_id FROM agent_projects")
    }
    entries: list[dict[str, Any]] = []
    unchanged = 0
    ceiling_only = 0

    def add(project: Any, who: Any, who_kind: str, kind: str, member: bool) -> None:
        nonlocal unchanged
        roles, gained, lost, maybe = _entry(kind, member)
        if not (gained or lost or maybe):
            unchanged += 1
            return
        entries.append(
            {
                "project": str(project["slug"]),
                "principal": str(who["id"]),
                "name": str(who["name"]),
                "principalKind": who_kind,
                "today": kind,
                "roles": roles,
                "gained": gained,
                "lost": lost,
                "maybeLost": maybe,
                "observedWrites": observed.get((str(who["id"]), str(project["slug"])), 0),
            }
        )

    for project in projects:
        for person in people:
            add(project, person, "person", "admin" if person["role"] == "admin" else "member", True)
        for agent in agents:
            if agent["role"] in _CEILING_ONLY_AGENT_ROLES:
                ceiling_only += 1  # a router or probe keeps its route ceiling
                continue
            leads = str(project["lead_id"]) == str(agent["id"])
            member = (str(agent["id"]), str(project["id"])) in members
            kind = "lead" if leads or agent["operator"] else "agent"
            add(project, agent, "agent", kind, member or leads)
    entries.sort(key=lambda e: (-e["observedWrites"], e["project"], e["principal"]))

    def group(key: str, kinds: tuple[str, ...]) -> list[dict[str, Any]]:
        by: dict[str, dict[str, Any]] = {}
        for e in entries:
            if e["principalKind"] not in kinds:
                continue
            g = by.setdefault(
                e[key],
                {
                    "id": e[key],
                    "name": e["name"] if key == "principal" else e[key],
                    "changes": 0,
                    "observedWrites": 0,
                    "lostActions": set(),
                    "maybeLostActions": set(),
                    "gainedActions": set(),
                },
            )
            g["changes"] += 1
            g["observedWrites"] += e["observedWrites"]
            g["lostActions"] |= set(e["lost"])
            g["maybeLostActions"] |= set(e["maybeLost"])
            g["gainedActions"] |= set(e["gained"])
        return [
            {
                **g,
                "lostActions": sorted(g["lostActions"]),
                "maybeLostActions": sorted(g["maybeLostActions"]),
                "gainedActions": sorted(g["gainedActions"]),
            }
            for g in sorted(
                by.values(), key=lambda g: (-g["observedWrites"], -g["changes"], g["id"])
            )
        ]

    return {
        "proposed": True,
        "note": (
            "The standard roles are PROPOSED (auth/permission_roles.py). Nothing is enforced; "
            "today's checks decide. Installation-level actions are not part of a project role."
        ),
        "projects": len(projects),
        "people": len(people),
        "agents": len(agents),
        "unchangedPairs": unchanged,
        "ceilingOnlyPairs": ceiling_only,
        "entries": entries,
        "byProject": group("project", ("person", "agent")),
        "byPerson": group("principal", ("person",)),
        "byAgent": group("principal", ("agent",)),
    }
