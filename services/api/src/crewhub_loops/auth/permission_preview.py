"""CL-847: what each person and agent would GAIN or LOSE in each project under the standard roles.

CL-845 decision 6: the standard roles go to every project at once. Before that switch the owner
reads this report, per project, per person and per agent, so a right an agent needs is seen before
it is lost. Read-only; computed from the database as it is now, with nothing on any request path.

Two sides, worked out INDEPENDENTLY, one letter per project action (`Y` yes, `C` conditional, `O`
the author only, `-` no):

* TODAY: the credential's ceiling (`permission_catalogue.py`), narrowed by what the live agent write
  boundary does to an agent that is not a member of the project: in mode `on` it is left with the
  conditional standings only (assignee, wait, mention) on tickets and comments; in `log` and `off`
  it writes as a member. A person's, a lead's and a credential-only class's today is its ceiling.
* PROPOSED: the proposed standard role of that standing (`permission_roles.py`), cut to the same
  ceiling. A conditional right stays conditional on both sides.

An entry lists `lost` (a plain yes today, no under the role), `maybeLost` (conditional today, no
under the role), `gained` (no today, a plain yes under the role) and `maybeGained` (no today,
conditional under the role). What cannot be resolved (the boundary mode could not be read) is
`undetermined`, never a loss. Every pair stays in the report, with its assigned roles and empty
differences when nothing changes.
"""

from __future__ import annotations

from typing import Any

from crewhub_loops.auth.permission_catalogue import PROJECT, actions, ceiling
from crewhub_loops.auth.permission_roles import CEILING_KINDS, proposed_letters, roles_for

_PROJECT_ACTIONS = tuple(a.id for a in actions(scope=PROJECT, status="existing"))
# What an agent outside a project keeps in mode `on`: only the standings of one ticket (assignee,
# wait, mention). Creating work and the project-level writes need a membership.
_STANDING_ONLY_PREFIXES = ("ticket.", "comment.", "card.", "attachment.")
_NEEDS_MEMBERSHIP = frozenset(
    {"ticket.create", "ticket.create_done", "ticket.create_override_rules", "ticket.quick_ask"}
)


def agent_class(role: str, *, builder_reader: bool, reader: bool, viewer: bool) -> str:
    """The credential class of an agent row, from the SAME flags authentication reads
    (`auth/agents.py`): the shared builder key, an external reader or viewer, a probe, a router,
    or an ordinary writing agent (role `lead`)."""
    if builder_reader:
        return "builder"
    if reader or viewer:
        return "reader"
    if role == "probe":
        return "service"
    return "router" if role == "router" else "agent"


def _ceiling_letters(kind: str) -> dict[str, str]:
    return {a: ceiling(a, kind) for a in _PROJECT_ACTIONS}


def _today(kind: str, *, standing: bool, mode: str | None) -> dict[str, str] | None:
    """Today's letters; None when it cannot be resolved (the boundary mode is unknown)."""
    base = _ceiling_letters(kind)
    if kind not in ("agent", "router") or standing or mode in ("log", "off"):
        return base
    if mode != "on":
        return None
    return {
        a: (
            "C"
            if letter != "-"
            and a.startswith(_STANDING_ONLY_PREFIXES)
            and a not in _NEEDS_MEMBERSHIP
            else "-"
        )
        for a, letter in base.items()
    }


def _diff(today: dict[str, str], proposed: dict[str, str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"lost": [], "maybeLost": [], "gained": [], "maybeGained": []}
    for a in _PROJECT_ACTIONS:
        t, p = today[a], proposed[a]
        if t in "YO" and p == "-":
            out["lost"].append(a)
        elif t == "C" and p == "-":
            out["maybeLost"].append(a)
        elif t == "-" and p in "YO":
            out["gained"].append(a)
        elif t == "-" and p == "C":
            out["maybeGained"].append(a)
    return out


def _entry(
    kind: str, *, member: bool, standing: bool, admin_right: bool, mode: str | None
) -> dict[str, Any]:
    roles = roles_for(kind, member=member or standing, admin_right=admin_right)
    proposed = (
        proposed_letters(kind, roles) if kind not in CEILING_KINDS else _ceiling_letters(kind)
    )
    today = _today(kind, standing=standing, mode=mode)
    result: dict[str, Any] = {
        "roles": [r.id for r in roles] or ["credential ceiling"],
        "lost": [],
        "maybeLost": [],
        "gained": [],
        "maybeGained": [],
        "undetermined": [],
    }
    if today is None:
        # the boundary mode is unknown: whatever differs under either mode is undetermined
        for assumed in ("on", "log"):
            guess = _today(kind, standing=standing, mode=assumed)
            assert guess is not None
            changed = _diff(guess, proposed)
            result["undetermined"] += [a for names in changed.values() for a in names]
        result["undetermined"] = sorted(set(result["undetermined"]))
        return result
    result.update(_diff(today, proposed))
    return result


def build_preview(db: Any, mode: str | None) -> dict[str, Any]:
    """`mode`: the live mode of the agent write boundary (`on`, `log`, `off`), None when unknown."""
    projects = db.query(
        "SELECT id, slug, name, lead_id FROM projects WHERE archived_at IS NULL ORDER BY slug"
    )
    people = db.query(
        "SELECT u.principal_id AS id, p.display_name AS name, u.role AS role FROM users u"
        " JOIN principals p ON p.id = u.principal_id WHERE u.disabled = 0 ORDER BY 1"
    )
    agents = db.query(
        "SELECT a.principal_id AS id, p.display_name AS name, a.role AS role,"
        " a.is_operator AS operator, a.is_builder_reader AS builder_reader, a.reader AS reader,"
        " a.viewer AS viewer FROM agents a JOIN principals p ON p.id = a.principal_id"
        " WHERE a.disabled = 0 ORDER BY 1"
    )
    members = {
        (str(r["agent_id"]), str(r["project_id"]))
        for r in db.query("SELECT agent_id, project_id FROM agent_projects")
    }
    rights = {
        (str(r["agent_id"]), None if r["project_id"] is None else str(r["project_id"]))
        for r in db.query(
            "SELECT agent_id, project_id FROM agent_rights WHERE \"right\" = 'project_admin'"
            " AND revoked_at IS NULL"
        )
    }
    entries: list[dict[str, Any]] = []
    for project in projects:
        pid = str(project["id"])
        for person in people:
            kind = "admin" if person["role"] == "admin" else "member"
            body = _entry(kind, member=True, standing=True, admin_right=False, mode=mode)
            entries.append(_row(project, person, "person", kind, body))
        for agent in agents:
            aid = str(agent["id"])
            cls = agent_class(
                str(agent["role"]),
                builder_reader=bool(agent["builder_reader"]),
                reader=bool(agent["reader"]),
                viewer=bool(agent["viewer"]),
            )
            leads = str(project["lead_id"]) == aid
            member = (aid, pid) in members
            if cls == "agent" and (leads or agent["operator"]):
                cls = "lead"
            right = (aid, pid) in rights or (aid, None) in rights
            body = _entry(
                cls,
                member=member,
                standing=member or leads or cls == "lead",
                admin_right=right and cls not in CEILING_KINDS,
                mode=mode,
            )
            entries.append(_row(project, agent, "agent", cls, body))
    return {
        "proposed": True,
        "note": (
            "The standard roles are PROPOSED (auth/permission_roles.py). Nothing is enforced; "
            "today's checks decide. Today's side follows the live agent write boundary mode."
        ),
        "boundaryMode": mode if mode is not None else "unknown",
        "projects": len(projects),
        "people": len(people),
        "agents": len(agents),
        "entries": entries,
        "byProject": _group(entries, "project"),
        "byPerson": _group([e for e in entries if e["principalKind"] == "person"], "principal"),
        "byAgent": _group([e for e in entries if e["principalKind"] == "agent"], "principal"),
    }


def _row(
    project: Any, who: Any, principal_kind: str, kind: str, body: dict[str, Any]
) -> dict[str, Any]:
    return {
        "project": str(project["slug"]),
        "principal": str(who["id"]),
        "name": str(who["name"]),
        "principalKind": principal_kind,
        "today": kind,
        **body,
    }


def _group(entries: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    by: dict[str, dict[str, Any]] = {}
    for e in entries:
        g = by.setdefault(
            e[key],
            {
                "id": e[key],
                "name": e["name"] if key == "principal" else e[key],
                "pairs": 0,
                "changed": 0,
                "lostActions": set(),
                "maybeLostActions": set(),
                "gainedActions": set(),
                "maybeGainedActions": set(),
                "undeterminedActions": set(),
            },
        )
        g["pairs"] += 1
        g["changed"] += bool(e["lost"] or e["maybeLost"] or e["gained"] or e["maybeGained"])
        g["lostActions"] |= set(e["lost"])
        g["maybeLostActions"] |= set(e["maybeLost"])
        g["gainedActions"] |= set(e["gained"])
        g["maybeGainedActions"] |= set(e["maybeGained"])
        g["undeterminedActions"] |= set(e["undetermined"])
    return [
        {**g, **{k: sorted(v) for k, v in g.items() if isinstance(v, set)}}
        for g in sorted(by.values(), key=lambda g: (-g["changed"], g["id"]))
    ]
