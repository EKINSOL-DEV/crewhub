"""CL-949: what ends a request that waits for the owner's click, or that was confirmed and not used.

A request is about the moment it was made. When what it is about changes, by a person, by a terminal
login or by another request, it ends in the same transaction, and the lead reads why.

Taking access away never fails on this: when a request cannot be ended then, that stands in the log,
and `request_cards.only_decline` still refuses it. Giving access back does fail on it, so a request
that stayed behind never becomes valid again.
"""

import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TypedDict

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader, strip_control
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)


class StillThere(TypedDict):
    kind: str
    agent: str
    project: str | None  # None: every project
    archived: bool


@dataclass(frozen=True)
class About:
    """What a request is about, by the ids that are stored: never by a name a person reads."""

    agents: frozenset[str] = frozenset()
    project: str | None = None
    right: tuple[str, str | None] | None = None  # the agent; one project, or None for all
    member: tuple[str, str] | None = None
    setting: tuple[str, str] | None = None
    makes: tuple[str, str | None, str] | None = None  # the kind, the project, the name


# THE FIXED LIST of what only takes access away; ending a membership, not adding one. Every other
# action gives or changes something, a later one as well.
ONLY_TAKES_AWAY = frozenset({"rights.revoke", "membership.set"})


def takes_away(action: str, asked: dict[str, Any]) -> bool:
    """Such a request outlives an archive or a switch-off and is carried out meanwhile too: else the
    owner would think that the right is gone."""
    return action in ONLY_TAKES_AWAY and (action != "membership.set" or asked["member"] is False)


def _project_id(tx: Reader, asked: dict[str, Any]) -> str | None:
    if isinstance(asked.get("project_id"), str):
        return str(asked["project_id"])
    slug = asked.get("slug", asked.get("project_slug"))
    if slug is not None:
        row = tx.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
        return None if row is None else str(row["id"])
    if asked.get("ref") is not None:
        row = tx.query_one("SELECT project_id FROM milestones WHERE id = ?", (asked["ref"],))
        return None if row is None else str(row["project_id"])
    return None


def about(tx: Reader, action: str, asked: dict[str, Any]) -> About:
    project = _project_id(tx, asked)
    agents = {asked["lead_id"]} if isinstance(asked.get("lead_id"), str) else set()
    if action == "rights.revoke":
        row = tx.query_one(
            "SELECT agent_id, project_id FROM agent_rights WHERE id = ?", (asked["right_id"],)
        )
        if row is None:
            return About()
        agent = str(row["agent_id"])
        return About(frozenset({agent}), row["project_id"], right=(agent, row["project_id"]))
    if action == "rights.grant":
        agent = str(asked["agent_id"])
        return About(frozenset({agent}), project, right=(agent, asked["project_id"]))
    if action == "membership.set":
        agent = str(asked["name"])
        member = None if project is None else (agent, project)
        return About(frozenset({agent}), project, member=member)
    if action == "features.set" and project is not None:
        return About(project=project, setting=(project, str(asked["key"])))
    makes: tuple[str, str | None, str] | None = None
    if action == "agents.create":
        makes = ("agent", None, _same(asked["name"]))
    elif action == "labels.create":
        makes = ("label", project, _same(asked["name"]))
    elif action == "milestones.create":
        makes = ("milestone", project, _same(asked["title"]))
    elif action == "repos.create":
        makes = ("repository", project, _same(f"{asked['owner']}/{asked['name']}"))
    if action.startswith("agents."):
        agents.add(str(asked["name"]))
    return About(frozenset(agents), project, makes=makes)


def _same(name: Any) -> str:
    return " ".join(strip_control(str(name)).split()).casefold()


def asked_of(row: Any) -> dict[str, Any] | None:
    """The content a request was made with, or None for one of before it was stored."""
    said = json.loads(row["facts"] or "[]")
    found = said[0].get("asked") if said else None
    return found if isinstance(found, dict) else None


# -- what a request is worth at the moment it is carried out ---------------------------------------


def _overlap(one: str | None, other: str | None) -> bool:
    """Two projects of a right: the same one, or one of the two is for all projects."""
    return one is None or other is None or one == other


def _roles_by_hand(tx: Reader, what: About) -> list[list[Any]]:
    """Per project of the request the newest change of a role of its agent by hand. Not a role that
    came or went with a membership or the lead: that change ends its own requests."""
    if what.project is None and what.right is None:
        return []
    rows = tx.query(
        "SELECT v.project_id, max(v.revision) AS last FROM audit_entries a"
        " JOIN project_access_revisions v"
        " ON v.operation_id = json_extract(a.evidence, '$.operation')"
        " WHERE a.target_id IN (SELECT value FROM json_each(?))"
        " AND a.action IN ('project-access.give', 'project-access.take')"
        " GROUP BY v.project_id ORDER BY v.project_id",
        (json.dumps(sorted(what.agents)),),
    )
    return [[r["project_id"], r["last"]] for r in rows if _overlap(what.project, r["project_id"])]


def state(tx: Reader, action: str, asked: dict[str, Any]) -> Any:
    """What a request without a revision is compared with, at the click and when it is carried out.
    It holds only what the request is about, so that another change leaves the request as it is."""
    what = about(tx, action, asked)
    found, roles = _state(tx, action, asked, what), _roles_by_hand(tx, what)
    return {"state": found, "roles": roles} if roles else found


def _state(tx: Reader, action: str, asked: dict[str, Any], what: About) -> Any:
    if what.right is not None:
        rows = tx.query(
            "SELECT id, project_id, revoked_at IS NULL AS on_now FROM agent_rights"
            " WHERE agent_id = ? AND \"right\" = 'project_admin' ORDER BY id",
            (what.right[0],),
        )
        return [[r["id"], r["on_now"]] for r in rows if _overlap(r["project_id"], what.right[1])]
    if what.member is not None:
        row = tx.query_one(
            "SELECT added_at FROM agent_projects WHERE agent_id = ? AND project_id = ?", what.member
        )
        return None if row is None else row["added_at"]
    if action == "agents.create":  # how often an agent of this name was removed
        row = tx.query_one(
            "SELECT count(*) AS n FROM audit_entries WHERE target_id = ?"
            " AND action = 'agents.remove'",
            (asked["name"],),
        )
        return None if row is None else row["n"]
    return None


def missing(tx: Reader, action: str, asked: dict[str, Any]) -> str | None:
    """What the request names and is not there: no request waits for something that comes later."""
    if action == "rights.revoke":
        there = tx.query_one("SELECT 1 FROM agent_rights WHERE id = ?", (asked["right_id"],))
        return "right" if there is None else None
    if action == "rights.grant" or action in ("agents.patch", "membership.set"):
        name = asked["agent_id"] if action == "rights.grant" else asked["name"]
        if tx.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is None:
            return "agent"
    lead = asked.get("lead_id")
    if isinstance(lead, str) and not tx.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ?", (lead,)
    ):
        return "agent"
    if action == "projects.create":
        return None
    if isinstance(asked.get("project_id"), str):
        found = tx.query_one("SELECT 1 FROM projects WHERE id = ?", (asked["project_id"],))
        return "project" if found is None else None
    named = asked.get("slug", asked.get("project_slug"))
    return "project" if named is not None and _project_id(tx, asked) is None else None


def switched_off(tx: Reader, action: str, asked: dict[str, Any]) -> str | None:
    """The agent or the project that is off now, for a request that would give or change something
    there. To switch it on again is the one thing that can be asked for it."""
    what = about(tx, action, asked)
    if takes_away(action, asked):
        return None
    on_again = action == "agents.patch" and asked["changes"].get("disabled") is False
    if action != "agents.create" and not on_again:
        for name in sorted(what.agents):
            row = tx.query_one("SELECT disabled FROM agents WHERE principal_id = ?", (name,))
            if row is None or row["disabled"]:
                return "agent"
    if what.project is not None and action not in ("projects.restore", "projects.archive"):
        return "project" if _archived(tx, what.project) else None
    return None


def _archived(tx: Reader, project: str | None) -> bool:
    row = tx.query_one("SELECT archived_at FROM projects WHERE id = ?", (project,))
    return row is None or row["archived_at"] is not None


# -- what ends a request -------------------------------------------------------------------------


def _open(tx: Tx) -> list[sqlite3.Row]:
    """Also one whose hour has passed, so that it can still be ended."""
    return tx.query(
        "SELECT * FROM delegations WHERE consumed_at IS NULL AND declined_at IS NULL"
        " AND expires_at > ? ORDER BY rowid",
        (now_iso(),),
    )


def _still_there(tx: Reader, action: str, asked: dict[str, Any]) -> StillThere | None:
    """What a request would have taken away and what stays now that it has ended, by its ids."""
    if not takes_away(action, asked):
        return None
    what = about(tx, action, asked)
    if what.right is not None:
        agent, project = what.right
        sql = "SELECT 1 FROM agent_rights WHERE id = ? AND revoked_at IS NULL"
        values: tuple[object, ...] = (asked["right_id"],)
    elif what.member is not None:
        agent, project = what.member
        sql = "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?"
        values = (agent, project)
    else:
        return None
    if tx.query_one(sql, values) is None:
        return None
    row = tx.query_one("SELECT slug FROM projects WHERE id = ?", (project,))
    return {
        "kind": "membership" if what.right is None else "right",
        "agent": agent,
        "project": None if row is None else str(row["slug"]),
        "archived": what.right is None and _archived(tx, project),
    }


def _still_said(kept: StillThere) -> str:
    where = "ALL projects" if kept["project"] is None else f'the project "{kept["project"]}"'
    if kept["kind"] == "right":
        return (
            f' THE RIGHT IS STILL THERE: "{kept["agent"]}" may manage {where}. The owner can'
            " take it away on the page of that agent, under Rights."
        )
    again = " It counts again as soon as that project is opened." if kept["archived"] else ""
    return (
        f' THE MEMBERSHIP IS STILL THERE: "{kept["agent"]}" is a member of {where}.{again} The'
        " owner can end it on the page of that agent, under Projects."
    )


@contextmanager
def _not_in_the_way(tx: Tx, why: str, *, giving: bool) -> Iterator[None]:
    """A part of the ending, taken back alone when it fails. Access is taken away all the same, and
    the fault stands in the log; access is not given then."""
    try:
        with tx.savepoint():
            yield
    except Exception as fault:
        if not tx.conn.in_transaction:
            raise  # the database took the whole transaction back: nothing may be written after it
        if giving:
            raise ApiError(
                "conflict", "The open requests about this could not be ended, so nothing changed"
            ) from fault
        log.exception("a part of ending the open requests failed (%s)", why)


def _end(
    tx: Tx,
    why: str,
    hit: Callable[[sqlite3.Row, dict[str, Any]], bool],
    *,
    giving: bool,
    gone: str | None = None,
) -> list[StillThere]:
    """Ends the open requests that `hit`; answers what they would have taken away and still is
    there, so that nobody thinks it is gone. `gone`: the lead that is not there to read it; then
    the owner is told in another chat."""
    ended: list[tuple[sqlite3.Row, dict[str, Any]]] = []
    still: list[StillThere] = []
    rows: list[sqlite3.Row] = []
    with _not_in_the_way(tx, why, giving=giving):
        rows = _open(tx)
    for row in rows:  # each on its own: one that cannot be ended keeps no other open
        with _not_in_the_way(tx, why, giving=giving):
            asked = asked_of(row)
            if asked is None or not hit(row, asked):
                continue  # one of before its content was stored is refused anyway
            tx.execute(
                "UPDATE delegations SET declined_at = ? WHERE id = ?", (now_iso(), row["id"])
            )
            ended.append((row, asked))
    for row, asked in ended:
        said = ""
        with _not_in_the_way(tx, "what is still there", giving=False):
            kept = _still_there(tx, row["action"], asked)
            if kept is not None:
                still.append(kept)
                said = _still_said(kept)
        tell(tx, row, "end", f"has ended, because {why}", said)
        if said and gone is not None:
            tell_the_owner(tx, row, {gone, still[-1]["agent"]}, said, gone)
    return still


def tell(tx: Tx, row: sqlite3.Row, key: str, what: str, kept: str = "") -> None:
    """The line to the lead. A line that cannot be written does not bring the request back."""
    from crewhub_loops.domain.delegations import line_to_the_lead

    try:
        with tx.savepoint():
            line_to_the_lead(tx, row, key, what, kept)
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("the lead could not be told that a request %s", key)


def tell_the_owner(tx: Tx, row: sqlite3.Row, leave_out: set[str], said: str, gone: str) -> None:
    """What is still there, in a chat that the owner uses: with the crewhub lead, else with the
    coordinator, else with another lead that is on. Never a new chat: an agent with a chat cannot be
    removed any more. The answer of the switch says it as well, and alone when there is no chat."""
    from crewhub_loops.domain import dm

    with _not_in_the_way(tx, "the owner was not told what is still there", giving=False):
        chat = tx.query_one(
            "SELECT t.id FROM dm_threads t JOIN agents a ON a.principal_id = t.agent_id"
            " WHERE a.disabled = 0 AND a.role = 'lead' AND a.external = 0"
            " AND a.principal_id NOT IN (SELECT value FROM json_each(?))"
            " AND EXISTS (SELECT 1 FROM dm_messages m WHERE m.thread_id = t.id)"
            " ORDER BY a.is_crewhub_lead DESC, a.is_coordinator DESC, a.principal_id LIMIT 1",
            (json.dumps(sorted(leave_out)),),
        )
        if chat is not None:
            text = (
                f'For the owner: what "{gone}" asked you to take away was NOT carried out, and its'
                f" request has ended.{said}"
            )
            dm.notice(tx, str(chat["id"]), text, f"cf_{row['id']}_owner")


def right_changed(tx: Tx, agent: str, project: str | None, *, given: bool) -> None:
    def hit(row: sqlite3.Row, asked: dict[str, Any]) -> bool:
        right = about(tx, row["action"], asked).right
        return right is not None and right[0] == agent and _overlap(right[1], project)

    _end(tx, "the right it is about was changed since", hit, giving=given)


def membership_changed(tx: Tx, agent: str, project: str, *, given: bool) -> None:
    _end(
        tx,
        "the membership it is about was changed since",
        lambda row, asked: about(tx, row["action"], asked).member == (agent, project),
        giving=given,
    )


def role_changed(tx: Tx, agent: str, project: str, *, given: bool) -> None:
    """An admin gave the agent a role in the project by hand, or took one away. What the roles
    contain is not about one agent, so a change of that ends nothing."""

    def hit(row: sqlite3.Row, asked: dict[str, Any]) -> bool:
        what = about(tx, row["action"], asked)
        everywhere = what.right is not None and what.right[1] is None
        return agent in what.agents and (everywhere or what.project == project)

    _end(tx, "a role of its agent in the project was given or taken since", hit, giving=given)


def setting_changed(tx: Tx, project: str, key: str) -> None:
    """Its revision refuses the request as well, so a fault here stops nothing."""
    _end(
        tx,
        "the setting it is about was changed since",
        lambda row, asked: about(tx, row["action"], asked).setting == (project, key),
        giving=False,
    )


def _asked_by(tx: Tx, row: sqlite3.Row, agent: str) -> bool:
    return (
        tx.query_one(
            "SELECT 1 FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id"
            " WHERE m.id = ? AND t.agent_id = ?",
            (row["message_id"], agent),
        )
        is not None
    )


def agent_switched(tx: Tx, agent: str, *, on: bool) -> list[StillThere]:
    """The requests about the agent, and those it asked itself: the page shows a confirmed request
    in the chat of the agent that asked, and that chat goes away with it."""

    def hit(row: sqlite3.Row, asked: dict[str, Any]) -> bool:
        if _asked_by(tx, row, agent):
            return True
        named = agent in about(tx, row["action"], asked).agents
        return named and not takes_away(row["action"], asked)

    from crewhub_loops.domain import owner_requests

    why = "its agent was switched off or on since"
    # Off and then remove is the ordinary order: that request waits until the agent is on again
    with _not_in_the_way(tx, why, giving=on):
        owner_requests.lapse_for_agent(tx, agent, removal=on)
    return _end(tx, why, hit, giving=on, gone=agent)


def agent_made_or_removed(tx: Tx, agent: str, *, made: bool) -> None:
    _end(
        tx,
        "its agent was made or removed since",
        lambda row, asked: (
            _asked_by(tx, row, agent) or agent in about(tx, row["action"], asked).agents
        ),
        giving=made,
        gone=agent,
    )


def lead_changed(tx: Tx, agent: str, *, appointed: bool) -> None:
    """The role of crewhub lead came to the agent, or went to another: only that lead asks."""
    _end(
        tx,
        "another agent became the crewhub lead since",
        lambda row, asked: _asked_by(tx, row, agent),
        giving=appointed,
        gone=agent,
    )


def project_switched(tx: Tx, project: str, *, on: bool) -> None:
    from crewhub_loops.domain import owner_requests

    why = "its project was archived or opened again since"
    with _not_in_the_way(tx, why, giving=on):
        owner_requests.lapse_for_archived_project(tx, project)
    _end(
        tx,
        why,
        lambda row, asked: (
            about(tx, row["action"], asked).project == project
            and not takes_away(row["action"], asked)
        ),
        giving=on,
    )


def account_switched(tx: Tx, user: str, *, on: bool) -> None:
    _end(
        tx,
        "the account of the person who asked for it was switched off or on since",
        lambda row, asked: row["user_id"] == user and not takes_away(row["action"], asked),
        giving=on,
    )


def name_removed(tx: Tx, kind: str, project: str | None, name: str) -> None:
    """A label, a milestone or a repository went: an open request does not make it again. Nothing
    looks at that later, so a fault stops the removal."""
    _end(
        tx,
        f"a {kind} of that name was taken away since",
        lambda row, asked: about(tx, row["action"], asked).makes == (kind, project, _same(name)),
        giving=True,
    )
