"""CL-315: membership as the write boundary for agent keys: recorded in `log`, refused in `on`.

The rule (the coordinator, 10/10): an agent key writes in a project when it is a member
(`agent_projects`) or the project's lead (`projects.lead_id`); the operator FLAG passes in every
project (never a name); on ONE ticket the assignee may do every write there, and an agent that waits
on the ticket or was mentioned on it may comment there while the ticket is open. None of these
counts when the agent did it ITSELF: assigned the ticket to itself, put the wait on itself, or wrote
its own name; nor when an automation did it, nor when the name was written before this agent was
made (an earlier agent had that name). Which of these ties count, and those with a release, a
report, a comment or a milestone, stands in the one table `domain/ties.py`; the roles ask it too.
This is the ONE place that rule lives. A hit is recorded (in
its own small file,
`write_boundary_record.py`, capped) in the modes `log` and `on`, and in no other. `log` (the
default) goes on with the request; `on` (slice 2, the owner's setting `agent_write_boundary`)
REFUSES it with the very 404 the road gives for a missing ticket, comment, milestone, release or
project (same status, code and sentence: nothing says the target exists), unless the agent can read
that very thing with this key: then it is told why (`NOT_A_MEMBER`, `api/ordinary_read.py`). `off`
records nothing and refuses nothing. While the project roles are on the mode is always `on`,
whatever the setting says (`features.write_boundary_mode`).

DEFAULT-DENY shape: the dependency `write_boundary` sits on the router families that carry ticket,
comment, milestone-member and release writes (the pattern `COVERED`), and
`assert_write_boundary_routes` fails the START for any write route that is neither covered, nor
refused to an agent by its own dependency (a person-only route), nor public, nor in
the router file's `BOUNDARY_EXEMPT` with its reason. A new road is therefore classified by
whoever adds it: the app does not boot until it is.

A system write never meets the predicate: postman's system comments and the watchdog's writes run
inside the domain with the actor `system`, not through a route with a principal.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import role_counts
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    require_admin,
    require_human,
    require_owner_or_login,
    require_pairing,
)
from crewhub_loops.auth.write_boundary_record import CAP_PER_ACTOR_HOUR, Hit, Recorder

log = logging.getLogger(__name__)


WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The routes the predicate judges: (template regex, what the path names). Anything that matches
# MUST carry `write_boundary` (the boot check); a new road under these prefixes is covered by the
# router family's dependency without anyone remembering.
COVERED: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^/api/tickets$"), "body_project"),
    (re.compile(r"^/api/tickets/\{ref\}(/.*)?$"), "ticket"),
    (re.compile(r"^/api/comments/\{comment_id\}$"), "comment"),
    (re.compile(r"^/api/milestones/\{ref\}/(attach|detach|tickets/new)$"), "milestone"),
    (re.compile(r"^/api/releases/\{release_id\}(/.*)?$"), "release"),
    # CL-312 S5: a lead's proposal is a JUDGED agent write in its OWN project (slug in the path)
    (re.compile(r"^/api/projects/\{slug\}/automations/proposals$"), "project_slug"),
    # CL-497 S3: a lead's scheduled-task proposal, the same road as an automation's
    (re.compile(r"^/api/projects/\{slug\}/scheduled-tasks/proposals$"), "project_slug"),
    # CL-498: a report, and a comment on it, is written in the project named in the path
    (re.compile(r"^/api/projects/\{slug\}/reports(/.*)?$"), "project_slug"),
    # CL-546: a project link is written in the project named in the path (the domain wants the lead)
    (re.compile(r"^/api/projects/\{slug\}/links(/.*)?$"), "project_slug"),
    # CL-857: the lead fetches a brief and leaves advice in the project named in the path
    (re.compile(r"^/api/intake/\{project_id\}/lead(/.*)?$"), "project_id"),
    # CL-969: a thread is there only for who is of its project: no reason in the refusal (`READS`)
    (re.compile(r"^/api/projects/\{slug\}/threads$"), "threads_slug"),
    (re.compile(r"^/api/threads/\{thread_id\}/(messages|read|close|reopen)$"), "thread"),
)

_COMMENT_ROADS = re.compile(r"^/api/(tickets/\{ref\}/comments|comments/\{comment_id\})$")

# Why a write route is not judged, BY REASON (CL-592.1: each router file declares its own routes
# in `BOUNDARY_EXEMPT`, by one of these reasons; `api/declare.py` joins them). An agent can reach
# each of these.
EXEMPT_REASONS: dict[str, str] = {
    "agent_administration": (
        "agents, rights, delegations, terminal logins and project settings: who may do "
        "what is what they edit; the owner, the crewhub lead's admin-scope key "
        "(`ADMIN_ROUTES`) or a delegation holds them."
    ),
    "project_admin_right": (
        "an agent reaches these only through an owner-granted, project-scoped project- "
        "admin right (`domain/rights.py`), which is its own explicit standing; slice 2 "
        "decides if membership also applies. Listed so the choice is a decision, not an "
        "omission."
    ),
    "read_only_validate": (
        "CL-312 S1: the validator of the Automations tab: a POST that is READ-ONLY. It "
        "writes no domain data and takes no domain lock; the authentication's own "
        "bookkeeping (key last-used, session refresh) is the same as for every GET. Any "
        "signed-in principal may ask it, so it is not person-only and has nothing to "
        "judge."
    ),
    "system_role": (
        "a system role's own routes (postman = router, the probes, the deploy operator): "
        "none writes ticket content as a member"
    ),
    "own_object": (
        "the caller's own object: its delivery's `seen`, its own chat thread, its own unbound draft"
    ),
    "no_ticket": ("the link cache: no ticket or project content"),
}


@cache
def exempt_routes() -> dict[str, tuple[tuple[str, str], ...]]:
    """The exempt write routes by reason, joined from the router files on first use (the routers
    import this module, so it cannot be done at import). `create_app` calls it at boot."""
    from crewhub_loops.api.declare import boundary_exempt

    return boundary_exempt()


@cache
def exempt_by_route() -> dict[tuple[str, str], str]:
    return {route: reason for reason, routes in exempt_routes().items() for route in routes}


# Writes into a SECOND ticket that the predicate does not judge, each with its reason (CL-464). They
# are fixed effects of a relationship the caller already holds standing for, not a target the caller
# chooses in a body or a path (those are judged: `note_other_ticket`, the blockers). Listed so the
# choice is a decision, not an omission; a new such effect is added here with its reason, or it is
# judged.
FIXED_SECOND_TICKET_EFFECTS: dict[str, str] = {
    "subtask_move_writes_parent_history": (
        "Moving a subtask writes one history row and one event on its PARENT ticket (counts, "
        "`subtask` field; domain/subtasks.py `note_change`, called from domain/board.py). The "
        "parent is the subtask's own parent, in the same project (`check_parent`), so the standing "
        "judged on the subtask covers it; the parent's version is untouched."
    ),
    "blocker_transition_wakes_dependants": (
        "When a blocker reaches Review, is archived or loses a relation, the tickets it blocks "
        "that are free now get an event and an `unblocked` delivery, also in OTHER projects "
        "(domain/relations.py `releasing`, called from domain/board.py). The dependants are "
        "relations made by someone with standing on BOTH tickets (the blockers road judges both "
        "ends); the effect only wakes the dependant's own recipient, it writes no content there "
        "and never changes it."
    ),
}

# A route whose OWN dependency refuses an agent key is no agent road: it needs no judging.
_PERSON_DEPENDENCIES = (require_human, require_admin, require_pairing, require_owner_or_login)


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    leg: str  # allowed: member | lead | operator | a tie of `domain/ties.py`;
    #           denied: no_standing | standing_comment_only
    note: str | None = None  # `mention_search_bounded`: the bounded search may have missed one;
    #                          `only_quote`, `only_copy`, `only_automation`, `only_outsider`,
    #                          `only_left`, `only_removed`:
    #                          refused for that alone


MENTION_TEXT_MAX = 20_000  # characters of one body that are searched
MENTION_JSON_MAX = 60_000  # a larger comment document is read by itself, within the next total
MENTION_LARGE_JSON_TOTAL = 1_200_000  # shared by all larger documents, newest first in each group
MENTION_COMMENTS_WINDOW = 200  # the newest comments that are searched at all
MENTION_COMMENTS_MAX = 20  # of those, at most this many that hold the name are read, and as many
#                            that seem to hold only a longer one
MENTION_BODY_REVISIONS = 200  # earlier descriptions read, one by one, to find who wrote the name
# worst case per outsider COMMENT write, in CHARACTERS (not bytes: a character is up to 4 bytes):
# the ticket body (<= 20k text + 60k json, already in the row) + its earlier texts (1.2 million) and
# 40 comments, each (20k text + 60k json) + the larger documents (1.2 million) = about 5.7 million
# characters read into Python, and at most 200 x 20k = 4 million characters scanned INSIDE SQLite by
# `substr`/`instr`, and again by `GLOB` where the name was found; no count


def _text_names(agent_id: str, text: str, raw: Any) -> str | None:
    """How this description or comment names the agent: `named`, or only in a `quote` or a `copy`
    (a card's option or question). The one place that tells them apart; only `named` counts."""
    from crewhub_loops.domain.routing import comment_mention_handles, extract_mention_handles

    if "@" + agent_id not in text:
        return None
    try:
        envelope = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        envelope = None
    if agent_id in comment_mention_handles(text, envelope):
        return "named"
    doc = envelope.get("doc") if isinstance(envelope, dict) else None
    if agent_id in extract_mention_handles(text, doc, skip_quotes=True):
        return "copy"
    return "quote" if agent_id in extract_mention_handles(text, doc) else None


def _born(reader: Any, agent_id: str) -> str:
    """When this agent was made. A name that was written before is of an earlier agent: only text
    can still hold it, since an agent that anything else points at is never deleted."""
    row = reader.query_one("SELECT created_at FROM principals WHERE id = ?", (agent_id,))
    return "" if row is None else str(row["created_at"])


def _body_named_by(
    reader: Any, agent_id: str, ticket: sqlite3.Row, born: str
) -> tuple[str, str] | None:
    """Who wrote the mention of `agent_id` that stands in the description now, and when: the author
    of the first text of the unbroken run that holds it, so a later edit by somebody else does not
    make it theirs. Whoever made the ticket counts only when the name stood there from the start.
    None: nobody that counts, or nobody can tell. That is a release ticket, whose description copies
    the titles of other tickets, or a ticket that began as a request, whose first description is the
    requester's and not of whoever accepted it, or a run that is too long to read, or a change from
    before the earlier texts were kept, or a name from before the agent was made (`born`)."""
    if reader.query_one("SELECT 1 FROM releases WHERE ticket_id = ?", (ticket["id"],)):
        return None
    from crewhub_loops.domain import outside

    before, read, kept = 2**62, 0, 0
    while True:  # a row: the text BEFORE a change, and who changed it
        row = reader.query_one(
            "SELECT id, actor_id, ts, body_text, body_json FROM ticket_body_revisions"
            " WHERE ticket_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (ticket["id"], before),
        )
        if row is None:
            break
        before, kept = int(row["id"]), kept + 1
        read += len(row["body_text"]) + len(row["body_json"] or "")
        if kept > MENTION_BODY_REVISIONS or read > MENTION_LARGE_JSON_TOTAL:
            return None
        if _text_names(agent_id, str(row["body_text"]), row["body_json"]) != "named":
            wrote = str(row["actor_id"]), str(row["ts"])
            return wrote if wrote[1] >= born else None
    changes = reader.query_one(
        "SELECT count(*) AS n FROM ticket_history WHERE ticket_id = ? AND field = 'body'",
        (ticket["id"],),
    )
    if int(changes["n"]) > kept or str(ticket["id"]) in outside.tickets(reader, [ticket["id"]]):
        return None
    maker = str(ticket["created_by"]), str(ticket["created_at"])
    return maker if maker[1] >= born else None


# Whose assigning, or whose wait, counts (`given_by`), and which tie of `domain/ties.py` it is: for
# the boundary and the roles. An automation counts only for a ticket that it assigned.
CARD_SENT_WITHIN = 5 / 86400  # five seconds, in days, before the wait: the two are one write
GIVEN_COUNTS = frozenset({"another", "rule"})
ASSIGNED_BY = {"another": "assignee", "rule": "assignee_by_automation"}


def _removed(reader: Any, agent_id: str, ticket: sqlite3.Row, at: str) -> bool:
    from crewhub_loops.domain import stood_then

    return stood_then.removed_since(reader, agent_id, str(ticket["project_id"]), at)


def _giver(reader: Any, giver: str, ticket: sqlite3.Row, at: str) -> str:
    """May this account let an agent in on this ticket (`another`)? Only when it could work in the
    project itself when it wrote this, and still can (`stood_then`): a tie never gives a tie, and a
    requester none. Else an `outsider`, or somebody who `left`."""
    from crewhub_loops.domain import stood_then

    return stood_then.standing(reader, giver, str(ticket["project_id"]), at)


# Why somebody or something else gave no tie: counted apart, and said to whoever is refused.
ALMOST_GIVEN = frozenset({"automation", "outsider", "left", "removed"})


def _was_empty(reader: Any, agent_id: str, ticket: sqlite3.Row, field: str) -> bool:
    """The first change of this field says that the ticket did not begin with this agent. When no
    change gave it to the agent either, nobody can tell who did."""
    first = reader.query_one(
        "SELECT old FROM ticket_history WHERE ticket_id = ? AND field = ? ORDER BY id LIMIT 1",
        (ticket["id"], field),
    )
    return first is not None and first["old"] != json.dumps(agent_id)


def _card_asked(reader: Any, agent_id: str, ticket: sqlite3.Row, at: str) -> str | None:
    """Did crewhub itself give this wait back, with the answers to a card of this agent? Then when
    the agent asked them last: the answer is new, but nobody asked the agent anything since. The
    wait is written right after the card is sent, with no other change of the wait between them."""
    row = reader.query_one(
        "SELECT g.sent_at, max(c.created_at) AS asked FROM ticket_grill g"
        " JOIN comments c ON c.id = g.question_comment_id"
        " WHERE g.ticket_id = ? AND g.asker_id = ? AND g.sent_at <= ?"
        " AND julianday(?) - julianday(g.sent_at) < ?"
        " GROUP BY g.sent_at ORDER BY g.sent_at DESC LIMIT 1",
        (ticket["id"], agent_id, at, at, CARD_SENT_WITHIN),
    )
    if row is None or reader.query_one(
        "SELECT 1 FROM ticket_history WHERE ticket_id = ? AND field = 'waiting_on'"
        " AND ts > ? AND ts < ?",
        (ticket["id"], row["sent_at"], at),
    ):
        return None
    return str(row["asked"])


def given_by(reader: Any, agent_id: str, ticket: sqlite3.Row, field: str) -> str:
    """Who gave the agent this ticket (`assignee`) or put the wait on it (`waiting_on`): `another`,
    the agent `itself`, a `rule` (an automation that assigned it and counts, `first_cause`), any
    other `automation`, an `outsider` or somebody who `left`
    (`_giver`). `taken off`: it had the ticket too, and that was taken away after the wait was put
    on it, so the wait is over for it. `removed`: it was taken out of the project after this was
    given. `GIVEN_COUNTS` says which count. The last history row that gave it to this agent says
    who; without one it stands since the ticket was made, unless the history says otherwise."""
    row = reader.query_one(
        "SELECT id, actor_id, ts FROM ticket_history WHERE ticket_id = ? AND field = ? AND new = ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket["id"], field, json.dumps(agent_id)),
    )
    who = str(ticket["created_by"] if row is None else row["actor_id"])
    if who == agent_id:
        return "itself"
    if row is None and _was_empty(reader, agent_id, ticket, field):
        return "outsider"
    if field == "waiting_on" and reader.query_one(
        "SELECT 1 FROM ticket_history WHERE ticket_id = ? AND field = 'assignee' AND id > ?"
        " AND old = ?",
        (ticket["id"], 0 if row is None else row["id"], json.dumps(agent_id)),
    ):
        return "taken off"
    at = str(ticket["created_at"] if row is None else row["ts"])
    asked = _card_asked(reader, agent_id, ticket, at) if field == "waiting_on" else None
    if _removed(reader, agent_id, ticket, asked or at):
        return "removed"
    if who != "system":
        return _giver(reader, who, ticket, at)
    if field != "assignee" or row is None:
        return "automation"
    from crewhub_loops.domain import first_cause

    found = first_cause.standing(reader, agent_id, ticket, at)
    return "rule" if found == "another" else found or "automation"


def mentions(reader: Any, agent_id: str, ticket: sqlite3.Row) -> tuple[bool, bool, str | None]:
    """(was `agent_id` @mentioned on this ticket, was the search bounded, how it is named when that
    does not count: only in a `quote`, a `copy`, an `automation`'s comment, or by an `outsider` or
    somebody who `left`). Evidence is the TEXT of the bodies (a mention is plain `@handle` text
    outside code: there is no mention node and no mention table), never the deliveries a mention
    made. The agent's OWN text is never evidence: it would let itself in. Only comment roads ask (a
    mention is a comment-only standing). A system-authored comment or a grill SUMMARY
    (`grill_summaries`, by comment id and ticket) is never evidence, even after an edit; nor is a
    comment from before this agent was made, whose `@name` meant an earlier agent. These comments
    still count in the window and cap. A copied label or quote cannot grant standing either.
    Bounded: the ticket body, and of its newest `MENTION_COMMENTS_WINDOW` comments at most
    `MENTION_COMMENTS_MAX` that hold the handle, each cut to `MENTION_TEXT_MAX`. A comment that
    seems to hold only a longer handle (`@name-two`) takes none of those places: it has as many of
    its own, because code right behind a real one looks the same in plain text. Only a comment's
    document tells a mention from a quote, so a larger one is read too, never its plain text
    instead, until `MENTION_LARGE_JSON_TOTAL` is used up. Search previews that may contain a
    complete name, including clipped previews, have first claim on that allowance."""
    from crewhub_loops.domain.routing import extract_mention_handles

    needle = "@" + agent_id
    born = _born(reader, agent_id)
    bounded = False
    candidates: list[tuple[sqlite3.Row, Any]] = []
    body = str(ticket["body_text"] or "")
    if len(body) > MENTION_TEXT_MAX:
        bounded = True
    raw_body = ticket["body_json"]
    use = raw_body if isinstance(raw_body, str) else None
    if use is not None and len(use) > MENTION_LARGE_JSON_TOTAL:
        use = None
    almost: str | None = None
    how = _text_names(agent_id, body[:MENTION_TEXT_MAX], use)
    if how not in (None, "named") and ticket["created_by"] != agent_id:
        almost = how
    if how == "named":
        author = _body_named_by(reader, agent_id, ticket, born)
        if author is None:
            bounded = True
        elif author[0] != agent_id:
            almost = _giver(reader, author[0], ticket, author[1])
            if _removed(reader, agent_id, ticket, author[1]):
                almost = "removed"
            if almost == "another":
                return True, bounded, None
    # ONE query. `idx_comments_ticket (ticket_id, created_at)` serves "this ticket, newest first":
    # the scan walks it backwards and stops after `MENTION_COMMENTS_WINDOW + 1` qualifying rows (no
    # count over the ticket). The extra row only says "there were more"; of the window, the rows
    # that hold the handle get a place, apart from those with only a longer one (`longer`). At most
    # `MENTION_COMMENTS_MAX` of each are read, one more says "more matches".
    # Code before a mention disappears from the authored text but touches
    # the handle in this preview. Only use the right edge to set priority.
    complete_name = re.compile(re.escape(needle) + r"(?![a-z0-9-])")
    priority: list[sqlite3.Row] = []
    ambiguous: list[sqlite3.Row] = []
    for row in reader.query(
        "SELECT n, place, id, author_id, created_at, coalesce(edited_at, created_at) AS wrote_at,"
        " length(body_json) AS json_length,"
        " CASE WHEN n > ? THEN NULL ELSE substr(body_text, 1, ?) END AS t,"
        " CASE WHEN n > ? THEN NULL ELSE length(body_text) END AS full_length,"
        " CASE WHEN n <= ? AND length(body_json) <= ? THEN body_json END AS j,"
        " CASE WHEN created_at < ? OR EXISTS (SELECT 1 FROM grill_summaries g"
        "  WHERE g.comment_id = o.id AND g.ticket_id = ?) THEN 'no'"
        "  WHEN author_id = 'system' THEN 'automation' END AS generated FROM ("
        "  SELECT hit, n, row_number() OVER (PARTITION BY n > ?, longer ORDER BY n) AS place FROM ("
        "   SELECT id AS hit, n, length(body_text) <= ?"
        "          AND body_text || ' ' NOT GLOB ? AND body_text || ' ' NOT GLOB ? AS longer FROM ("
        "    SELECT id, author_id, body_text, row_number() OVER (ORDER BY created_at DESC) AS n"
        "    FROM (SELECT id, author_id, body_text, created_at FROM comments"
        "          WHERE ticket_id = ? AND deleted_at IS NULL AND kind = 'normal'"
        "          ORDER BY created_at DESC LIMIT ?))"
        "   WHERE n > ? OR (author_id <> ? AND instr(substr(body_text, 1, ?), ?) > 0)))"
        " JOIN comments o ON o.id = hit WHERE place <= ? ORDER BY n",
        (
            MENTION_COMMENTS_WINDOW,
            MENTION_TEXT_MAX,
            MENTION_COMMENTS_WINDOW,
            MENTION_COMMENTS_WINDOW,
            MENTION_JSON_MAX,
            born,
            ticket["id"],  # the summary mark
            MENTION_COMMENTS_WINDOW,
            MENTION_TEXT_MAX,  # a clipped one may hold the name further on
            f"*{needle}[^a-z0-9-]*",
            f"*{needle}-[^a-z0-9]*",  # a hyphen at the end is no part of a name
            ticket["id"],
            MENTION_COMMENTS_WINDOW + 1,
            MENTION_COMMENTS_WINDOW,
            agent_id,  # its own comments: no evidence, and they use up no place
            MENTION_TEXT_MAX,
            needle,
            MENTION_COMMENTS_MAX + 1,
        ),
    ):
        if int(row["n"]) > MENTION_COMMENTS_WINDOW:
            bounded = True  # a 201st comment exists: the window cut the ticket
            continue
        if int(row["place"]) > MENTION_COMMENTS_MAX:
            bounded = True  # more matches than are read
            continue
        clipped = int(row["full_length"]) > MENTION_TEXT_MAX
        if clipped:
            bounded = True
        if row["generated"]:
            if row["generated"] == "automation" and _text_names(agent_id, str(row["t"]), row["j"]):
                almost = "automation"
            continue  # an automation's comment too; they still count towards both limits
        text = str(row["t"])
        if row["j"] is not None:
            candidates.append((row, row["j"]))
        elif clipped or complete_name.search(text) or agent_id in extract_mention_handles(text):
            # A clipped preview may show only a longer name. Keep the
            # parser's own matches too, including a trailing hyphen.
            priority.append(row)
        else:
            # SQL also finds longer names. Inline code beside a real handle
            # can look identical in plain text, so keep these for any space left.
            ambiguous.append(row)
    large_left = MENTION_LARGE_JSON_TOTAL
    for row in priority + ambiguous:
        large_left -= int(row["json_length"])
        if large_left < 0:
            bounded = True  # plain text would re-activate quoted or copied handles
            break
        large = reader.query_one("SELECT body_json FROM comments WHERE id = ?", (row["id"],))
        if large is not None:
            candidates.append((row, large["body_json"]))
    for row, raw in candidates:
        how = _text_names(agent_id, str(row["t"]), raw)
        if how == "named":
            # of an edited comment only the last text is kept, so the last edit is the moment
            how = _giver(reader, str(row["author_id"]), ticket, str(row["wrote_at"]))
            # and for the same reason a name in a comment from before a removal is an old name
            if _removed(reader, agent_id, ticket, str(row["created_at"])):
                how = "removed"
            if how == "another":
                return True, bounded, None
        almost = how or almost
    return False, bounded, almost


def judge(
    reader: Any,
    principal: Principal,
    project_id: str,
    ticket: sqlite3.Row | None,
    *,
    comment_only: bool,
) -> Verdict:
    """The rule, once, but for the ties with something else than the ticket (`ties.on_road`).
    `comment_only`: the road is a comment (the narrow standings pass it)."""
    if reader.query_one(
        "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
        (principal.id, project_id),
    ):
        return Verdict(True, "member")
    project = reader.query_one("SELECT lead_id FROM projects WHERE id = ?", (project_id,))
    if project is not None and str(project["lead_id"]) == principal.id:
        return Verdict(True, "lead")
    if principal.is_operator:  # the FLAG, never a name
        return Verdict(True, "operator")
    from crewhub_loops.domain import ties

    if ticket is not None:
        note = None
        open_ticket = ticket["status"] != "done" and ticket["archived_at"] is None
        if open_ticket and ticket["assignee_id"] == principal.id:
            who = given_by(reader, principal.id, ticket, "assignee")
            tie = ASSIGNED_BY.get(who)
            if tie is not None and ties.active(tie):
                return Verdict(True, tie)
            note = f"only_{who}" if who in ALMOST_GIVEN else None
        narrow = None
        if open_ticket and ticket["waiting_on_id"] == principal.id:
            who = given_by(reader, principal.id, ticket, "waiting_on")
            if who in GIVEN_COUNTS and ties.active("waiting_on"):
                narrow = "waiting_on"
            elif who in ALMOST_GIVEN and comment_only:
                note = f"only_{who}"
        if narrow is None and open_ticket and comment_only:
            # a mention is comment-only: no other road reads bodies
            found, bounded, almost = mentions(reader, principal.id, ticket)
            if found and ties.active("mention"):
                narrow = "mention"
            elif note is None and (almost or bounded):
                note = f"only_{almost}" if almost else "mention_search_bounded"
        if narrow is not None:
            if comment_only:
                return Verdict(True, narrow)
            return Verdict(False, "standing_comment_only")
        return Verdict(False, "no_standing", note)
    return Verdict(False, "no_standing")


def _target(request: Request, reader: Any, how: str) -> tuple[str, str, sqlite3.Row | None] | None:
    """(project id, project slug, the ticket row when the road names one), or None."""
    from crewhub_loops.domain.milestones import get_milestone
    from crewhub_loops.domain.releases import get_release
    from crewhub_loops.domain.tickets import get_ticket

    params = request.path_params
    ticket: sqlite3.Row | None = None
    project_id: str | None = None
    if how == "ticket":
        ticket = get_ticket(reader, str(params["ref"]))
        project_id = str(ticket["project_id"])
    elif how == "comment":
        found = reader.query_one(
            "SELECT t.* FROM comments c JOIN tickets t ON t.id = c.ticket_id WHERE c.id = ?",
            (params["comment_id"],),
        )
        if found is None:
            return None
        ticket = found
        project_id = str(ticket["project_id"])
    elif how == "milestone":
        project_id = str(get_milestone(reader, str(params["ref"]))["project_id"])
    elif how == "release":
        project_id = str(get_release(reader, str(params["release_id"]))["project_id"])
    elif how == "thread":
        found = reader.query_one(
            "SELECT project_id FROM threads WHERE id = ?", (params["thread_id"],)
        )
        project_id = None if found is None else str(found["project_id"])
    elif how in ("project_slug", "threads_slug"):
        found = reader.query_one("SELECT id FROM projects WHERE slug = ?", (params["slug"],))
        project_id = None if found is None else str(found["id"])
    elif how == "project_id":
        project_id = str(params["project_id"])
    if project_id is None:
        return None
    project = reader.query_one("SELECT slug FROM projects WHERE id = ?", (project_id,))
    return None if project is None else (project_id, str(project["slug"]), ticket)


# -- the record: the request only JUDGES (reads); a worker owns a file of its own ---------
# (`write_boundary_record.py`: started and stopped by the app's lifespan, never in a request)


def recorder_of(state: Any) -> Recorder | None:
    found = state.services.get("write_boundary_recorder")
    return found if isinstance(found, Recorder) else None


# What each road says for a target that is not there (the roads' own sentences): a refusal says the
# same, so an agent outside the boundary learns nothing about what exists.
_MISSING = {
    "ticket": "Ticket not found",
    "comment": "Comment not found",
    "milestone": "Milestone not found",
    "release": "Release not found",
    "project_slug": "Project not found",
    "project_id": "Project not found",
    "body_project": "Project not found",
    "threads_slug": "Project not found",
    "thread": "Thread not found",
}


def _not_found(how: str) -> ApiError:
    return ApiError("not_found", _MISSING[how])


# Only for an agent that can read the thing anyway (`api/ordinary_read.py`). A 404 like the other
# answer: the record of the permissions counts a 403 as a guard that is stricter than its catalogue.
NOT_A_MEMBER = (
    "You can read this, but you cannot make this change: you are not a member of the project"
    " {project}. Ask its lead to do it. Only the owner of crewhub can make you a member."
)


def _judge_and_submit(
    state: Any,
    principal: Principal,
    method: str,
    template: str,
    target: tuple[str, str, sqlite3.Row | None],
    params: Mapping[str, Any],
) -> bool:
    """Judge, record a hit, and say whether the write may go on."""
    from crewhub_loops.domain import ties

    project_id, slug, ticket = target
    verdict = judge(
        state.db, principal, project_id, ticket, comment_only=bool(_COMMENT_ROADS.match(template))
    )
    if not verdict.allowed:
        tie = ties.on_road(state.db, principal.id, method, template, params)
        verdict = Verdict(True, tie) if tie is not None else verdict
    recorder = recorder_of(state)
    if not verdict.allowed and recorder is not None:
        recorder.submit(Hit(principal.id, slug, method, template, verdict.leg, verdict.note))
    return verdict.allowed


def _mode(state: Any) -> str:
    from crewhub_loops.domain.features import write_boundary_mode

    return write_boundary_mode(state.db, owner_user_id=state.settings.owner_user_id)


def _unavailable(fault: Exception | None = None) -> ApiError:
    """In `on` a write that could not be judged is refused, not let through (a fixed sentence). When
    nobody can read whether the roles are on, an agent hears the same words as a person."""
    from crewhub_loops.domain.project_access import SwitchUnreadableError

    if isinstance(fault, SwitchUnreadableError):
        return ApiError("unavailable", fault.message, status=503)
    return ApiError("unavailable", "The write could not be checked just now; try again", status=503)


def _enforce(
    state: Any,
    principal: Principal,
    method: str,
    template: str,
    how: str,
    locate: Callable[[], tuple[str, str, sqlite3.Row | None] | None],
    request: Request | None = None,
    params: Mapping[str, Any] | None = None,
) -> None:
    """The one place a write is held to the boundary: the mode, the target, the verdict.

    TIMING (CL-464, accepted while reads are open): a refused target costs a few more reads than a
    missing one (the standing queries, on a comment road the bounded mention scan, the recorder's
    queue put, the question whether the agent can read it), so the two can be told apart by time. An
    agent can read every project's tickets today, so nothing new is revealed. If reads are ever
    limited by membership, equalise this first (the same reads for a missing target).

    `off`: nothing. `log`: judge and record, never raise. `on`: a write outside the boundary AND a
    target that is not there are refused with the very same 404 (the road's own sentence for a
    missing target), before the road's own validation and rights checks, so the answer does not
    depend on whether the target exists. Only who can read the target is told the reason
    (`request`: whose reading is asked; without one the answer stays the 404). A mode that cannot be
    read, or a write that could not be judged, is refused with a fixed 503 (fail closed). The
    refusal is recorded like a hit."""
    mode: str | None = None  # None: not read yet / unreadable
    try:
        mode = _mode(state)
        if mode == "off":
            return
        try:
            found = locate()
        except ApiError as exc:
            if exc.status != 404:
                raise
            found = None
        if found is None:
            if mode == "on":
                raise _RefusedError(how)
            return  # `log`: the road answers its own 404
        if (
            not _judge_and_submit(state, principal, method, template, found, params or {})
            and mode == "on"
        ):
            project = _readable(request, state, principal, how, found)
            said = None if project is None else _why(state, principal, template, how, found[2])
            raise _RefusedError(how, project, said)
    except _RefusedError as refused:
        if refused.project is not None:
            said = refused.said or NOT_A_MEMBER.format(project=refused.project)
            raise ApiError("not_a_member", said) from None
        raise _not_found(refused.how) from None
    except Exception as fault:  # noqa: BLE001 - `log` never fails a request; `on` and an unreadable mode do
        log.warning("write boundary: could not judge %s %s", method, template, exc_info=True)
        if mode is None:
            role_counts.gap("switch")  # refused before the roles could be asked
        if mode in (None, "on"):
            raise _unavailable(fault) from None


def _readable(
    request: Request | None,
    state: Any,
    principal: Principal,
    how: str,
    found: tuple[str, str, sqlite3.Row | None],
) -> str | None:
    """The short name of the target's project, only when this caller can read the target."""
    from crewhub_loops.api.ordinary_read import can_read

    _, slug, ticket = found
    if request is None or not can_read(request, state.db, principal, how, slug, ticket):
        return None
    return slug


def _why(
    state: Any, principal: Principal, template: str, how: str, ticket: sqlite3.Row | None
) -> str | None:
    """What an agent that had a tie with this ticket can ask for now, in the words of the roles
    (`role_asks.LOST`). Only the words of a refusal: any fault gives the ordinary ones."""
    from crewhub_loops.domain import role_asks, ties

    if how != "ticket" or ticket is None:
        return None
    # a tie with the ticket opens every road of it here, and some ties only its comments (`judge`)
    action = "comment.create" if _COMMENT_ROADS.match(template) else "ticket.edit_text"
    try:
        lost = ties.almost(state.db, principal.id, action, ("ticket", ticket))
    except Exception as exc:  # noqa: BLE001 - the refusal stands, and says less
        log.info("the reason of a refusal is left out: %s", type(exc).__name__)
        return None
    said = role_asks.LOST.get(lost)
    return None if said is None else said.strip()


def enforce_comment_write(
    reader: Any, principal: Principal, ticket: sqlite3.Row, owner_user_id: str | None
) -> None:
    """The comment route's own boundary for a write made OUTSIDE a request (a feature's
    `comment.create` command): the same `_enforce`, the same mode, verdict and refusal (the road's
    404 in `on`, without the reason: there is no request whose reading can be asked), on the
    caller's `reader` (a transaction sees its own uncommitted rows). A person
    is not held to it, as on the route. The record of hits is the request path's: none here."""
    if principal.kind != "agent":
        return
    if owner_user_id is None:  # the owner is unknown: the mode cannot be read, so fail closed
        raise _unavailable()
    state = SimpleNamespace(
        db=reader, settings=SimpleNamespace(owner_user_id=owner_user_id), services={}
    )

    def locate() -> tuple[str, str, sqlite3.Row | None] | None:
        project_id = str(ticket["project_id"])
        project = reader.query_one("SELECT slug FROM projects WHERE id = ?", (project_id,))
        return None if project is None else (project_id, str(project["slug"]), ticket)

    _enforce(state, principal, "POST", "/api/tickets/{ref}/comments", "ticket", locate)


def write_boundary(request: Request, principal: PrincipalDep) -> None:
    """The router-family dependency, a PLAIN `def` (FastAPI runs it in the threadpool: its reads
    never sit on the event loop). It runs before the route's own validation and rights checks, like
    every dependency of the router, and adds only reads (no lock, no write); see `_enforce`."""
    if request.method not in WRITE_METHODS or principal.kind != "agent":
        return
    template = getattr(request.scope.get("route"), "path", None)
    if not isinstance(template, str):
        return
    how = next((h for pattern, h in COVERED if pattern.match(template)), None)
    if how is None or how == "body_project":  # a create is judged in its own route (below)
        return
    state = request.app.state.chl
    _enforce(
        state,
        principal,
        request.method,
        template,
        how,
        lambda: _target(request, state.db, how),
        request,
        request.path_params,
    )


class _RefusedError(Exception):
    """Inside this module only: the predicate said no and the mode is `on`."""

    def __init__(self, how: str, project: str | None = None, said: str | None = None) -> None:
        super().__init__(how)
        self.how = how
        self.said = said  # why, when it could do this before (`_why`)
        self.project = project  # its short name: the caller can read the target and is told why


def judged_in_route(function: Any) -> Any:
    """Marks an endpoint that calls `note_create` itself (the boot check looks for it)."""
    function.__write_boundary_inline__ = True
    return function


def note_create(state: Any, request: Request, principal: Principal, project_slug: str) -> None:
    """`POST /api/tickets`: judged from the route's OWN parsed model (no second read of the raw
    body), after it parsed and before it writes. Same contract as the dependency."""
    if principal.kind != "agent":
        return

    def locate() -> tuple[str, str, sqlite3.Row | None] | None:
        row = state.db.query_one("SELECT id, slug FROM projects WHERE slug = ?", (project_slug,))
        return None if row is None else (str(row["id"]), str(row["slug"]), None)

    _enforce(state, principal, "POST", "/api/tickets", "body_project", locate, request)


def note_other_ticket(
    state: Any, request: Request, principal: Principal, template: str, ref: str
) -> None:
    """A write that names a SECOND ticket (a blocker: the other ticket's version, history and
    events change too) judges that ticket as a target of its own, before anything is written: the
    same verdict, the same answer, the same record. A road that names another ticket calls this; the
    other roads' second names are checked inside their own project. The fixed second-ticket effects
    of a relationship are listed in `FIXED_SECOND_TICKET_EFFECTS`."""
    if principal.kind != "agent":
        return

    def locate() -> tuple[str, str, sqlite3.Row | None] | None:
        from crewhub_loops.domain.tickets import get_ticket

        ticket = get_ticket(state.db, ref)
        project = state.db.query_one(
            "SELECT slug FROM projects WHERE id = ?", (ticket["project_id"],)
        )
        return (
            None if project is None else (str(ticket["project_id"]), str(project["slug"]), ticket)
        )

    _enforce(state, principal, request.method, template, "ticket", locate, request)


def report(path: Any, since_iso: str, mode: str, recorder: Recorder | None) -> dict[str, Any]:
    """The list the lead reads after the record-only days, from the record's own file."""
    from crewhub_loops.auth.write_boundary_record import read_record

    data = read_record(path, since_iso)
    health = (
        recorder.health()
        if recorder is not None
        else {"state": "not started", "workerAlive": False}
    )
    return {
        "mode": mode,
        "since": since_iso,
        "capPerActorHour": CAP_PER_ACTOR_HOUR,
        "recorder": health,
        "cappedHits": data["cappedHits"],
        "readFailed": bool(data.get("readFailed")),
        "rows": data["rows"],
    }


def classify(method: str, path: str, dependant: Any) -> str | None:
    """What the boundary makes of ONE write route; the start check and the generator of
    `docs/route-access.txt` both ask here, so they cannot disagree. The order is the rule:
    `covered:<how>` (plus `+comment-road` on the comment roads), else `exempt:<reason>`, else
    `person-only` (a person-only dependency), else `public` (no principal at all), else None
    (a write road nobody classified). It takes the route it is given and does not walk."""
    from crewhub_loops.api.security import _depends_on
    from crewhub_loops.auth.deps import current_principal

    covered = next((how for pattern, how in COVERED if pattern.match(path)), None)
    if covered is not None:
        return f"covered:{covered}" + ("+comment-road" if _COMMENT_ROADS.match(path) else "")
    reason = exempt_by_route().get((method, path))
    if reason is not None:
        return f"exempt:{reason}"
    if any(_depends_on(dependant, dep) for dep in _PERSON_DEPENDENCIES):
        return "person-only"
    if not _depends_on(dependant, current_principal):
        return "public"
    return None


def route_problems(app: FastAPI) -> tuple[list[str], list[str]]:
    """(write roads nobody classified, exemptions that are not mounted)."""
    from crewhub_loops.api.security import _depends_on, iter_api_routes

    problems: list[str] = []
    seen_exempt: set[tuple[str, str]] = set()
    for route in iter_api_routes(app):
        for method in sorted((route.methods or set()) & WRITE_METHODS):
            verdict = classify(method, route.path, route.dependant)
            if verdict is None:
                problems.append(f"{method} {route.path}: a write road nobody classified")
            elif verdict.startswith("covered:"):
                covered = verdict.removeprefix("covered:").removesuffix("+comment-road")
                inline = getattr(route.endpoint, "__write_boundary_inline__", False)
                if covered == "body_project" and not inline:
                    problems.append(
                        f"{method} {route.path}: a create that does not call note_create"
                    )
                elif not _depends_on(route.dependant, write_boundary):
                    problems.append(f"{method} {route.path}: covered but without write_boundary")
            elif verdict.startswith("exempt:"):
                seen_exempt.add((method, route.path))
    stale = sorted(f"{m} {p}" for m, p in set(exempt_by_route()) - seen_exempt)
    return problems, stale


def assert_write_boundary_routes(app: FastAPI) -> None:
    """Default-deny at boot: an unclassified write road stops the start. A STALE exemption (an
    exempt route that is not mounted) is a warning here and a failure of the test set: it must
    never keep a production start from happening."""
    problems, stale = route_problems(app)
    for item in stale:
        log.warning("write boundary: exempt route is not mounted: %s", item)
    if problems:
        raise RuntimeError("write boundary routes: " + "; ".join(problems))
