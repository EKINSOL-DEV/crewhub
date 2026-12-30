"""Delivery routing (PLAN §1 routing table). Pure: no database, table-tested.

Only enabled agents of role `lead` receive deliveries. Never: the actor, `postman` (router) or a
probe, users (they get the dashboard), system comments, imports (system actors).
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

# Tickets carrying this label are smoke-test data (scripts/smoke.sh): they never reach a lane.
SMOKE_LABEL = "smoke"

MENTION_RE = re.compile(r"(?<![\w@/.-])@([a-z0-9][a-z0-9-]{1,31})\b")


@dataclass(frozen=True)
class Party:
    id: str
    kind: str  # user | agent | system
    agent_role: str | None = None
    disabled: bool = False
    successor_id: str | None = None  # a renamed agent: its old name is an alias of this one
    external: bool = False  # CL-314: a bot on another machine; it can hold work, never be a lead
    viewer: bool = False  # L1: a key that only looks (CrewHub World): never a recipient of work

    @property
    def receives_deliveries(self) -> bool:
        return (
            self.kind == "agent"
            and self.agent_role == "lead"
            and not self.disabled
            and not self.viewer
        )


@dataclass(frozen=True)
class Route:
    recipient_id: str
    reason: (
        str  # new_ticket | assigned | comment | mention | quick_ask | planned | release | stalled
    )


def _lead_of(lead: Party | None) -> Party | None:
    """The project lead as a first point of contact (CL-314): an external agent is never one (it
    cannot be set as a lead; this holds for a row that somehow is). Its own tickets still reach
    it."""
    return None if lead is not None and lead.external else lead


def _eligible(actor: Party, candidate: Party | None) -> bool:
    return (
        candidate is not None
        and actor.kind != "system"
        and candidate.id != actor.id
        and candidate.receives_deliveries
    )


def alias_recipient(actor: Party, party: Party) -> str | None:
    """Who an `@mention` of `party` reaches: an enabled lead, itself. The old name of a renamed
    agent (disabled, with a successor) is an alias of the successor: one hop here, the chain and
    the successor's eligibility are settled when the delivery is sent
    (`deliveries.recipient_ineligible`). The alias itself is never a recipient, an actor or a
    holder of rights."""
    if _eligible(actor, party):
        return party.id
    if (
        actor.kind != "system"
        and party.kind == "agent"
        and party.agent_role == "lead"
        and party.disabled
        and party.successor_id is not None
        and party.successor_id != actor.id
        and not party.viewer
    ):
        return party.successor_id
    return None


def route_ticket_created(
    *, actor: Party, assignee: Party | None, lead: Party | None, quick_ask: bool = False
) -> list[Route]:
    """The assignee if it is an agent, else the project lead if that is an agent."""
    target = assignee if assignee is not None and assignee.kind == "agent" else _lead_of(lead)
    if target is None or target.kind != "agent" or not _eligible(actor, target):
        return []
    return [Route(target.id, "quick_ask" if quick_ask else "new_ticket")]


def route_assignment(*, actor: Party, new_assignee: Party | None) -> list[Route]:
    """`ticket.updated` where the assignee became an agent."""
    if new_assignee is None or not _eligible(actor, new_assignee):
        return []
    return [Route(new_assignee.id, "assigned")]


# A person planning a ticket from these columns means "start this"; a reorder or step back does not.
PLANNED_FROM = frozenset({"backlog", "done"})


def route_planned(
    *, actor: Party, from_status: str, to_status: str, assignee: Party | None, lead: Party | None
) -> list[Route]:
    """`ticket.moved` by a person into `planned`: the agent assignee, else the project lead."""
    if actor.kind != "user" or to_status != "planned" or from_status not in PLANNED_FROM:
        return []
    target = assignee if assignee is not None and assignee.kind == "agent" else _lead_of(lead)
    if target is None or target.kind != "agent" or not _eligible(actor, target):
        return []
    return [Route(target.id, "planned")]


def route_release(*, actor: Party, lead: Party | None) -> list[Route]:
    """A release draft (or a new requested lead) asks the project lead for the notes."""
    lead = _lead_of(lead)
    if lead is None or not _eligible(actor, lead):
        return []
    return [Route(lead.id, "release")]


def route_stalled(assignee: Party | None, smoke: bool = False) -> list[Route]:
    """The watchdog's nudge (PLAN-watchdog §2.4): the assignee lead of a stalled ticket, alone.

    The actor is `system`, which `_eligible` refuses on purpose, so this has its own check: the
    same disabled/role rule (`receives_deliveries`) and the same smoke guard as ordinary routing.
    Workers are not principals; they are named in the message, never addressed."""
    if smoke or assignee is None or not assignee.receives_deliveries or assignee.external:
        return []  # CL-314: an external agent is not nudged (nothing watches a bot's lane)
    return [Route(assignee.id, "stalled")]


def route_comment(
    *,
    actor: Party,
    assignee: Party | None,
    mentioned: Iterable[Party] = (),
    system: bool = False,
    lead: Party | None = None,
) -> list[Route]:
    """The ticket assignee (`comment`) and every `@agent` mention (`mention`), one route each.

    A person's comment on a ticket whose assignee is not an agent (none, or a person) goes to the
    project `lead` instead (unless the author is that person assignee), so a reply on an
    unassigned ticket still reaches the lane.
    """
    if system:
        return []
    routes: list[Route] = []
    seen: set[str] = set()
    target = assignee
    if (
        actor.kind == "user"
        and (assignee is None or assignee.kind != "agent")
        and not (assignee is not None and assignee.id == actor.id)  # their own notes
    ):
        lead = _lead_of(lead)
        target = lead if lead is not None and lead.kind == "agent" else None
    if target is not None and _eligible(actor, target):
        routes.append(Route(target.id, "comment"))
        seen.add(target.id)
    for party in mentioned:
        recipient = alias_recipient(actor, party)
        if recipient is not None and recipient not in seen:
            routes.append(Route(recipient, "mention"))
            seen.add(recipient)
    return routes


def route_report_comment(
    *,
    actor: Party,
    author: Party | None,
    mentioned: Iterable[Party] = (),
    lead: Party | None = None,
    system: bool = False,
    report_deleted: bool = False,
) -> list[Route]:
    """CL-498 (the owner, Q8): who is told of a comment on a REPORT. One route each, all reason
    `report_comment` (the delivery row carries the report pointer, so a mention is one too).

    A PERSON's comment always reaches the project `lead` ("the project lead is then also notified,
    e.g. for questions"), and also the report's `author` when that is a different agent: on a
    ticket the lead hears only when no agent holds it, on a report the lead is always a recipient.
    An agent's comment tells nobody but the agents it `@mentions`; a system comment and a comment on
    a deleted report tell nobody. The actor never hears of its own comment (`_eligible`)."""
    if system or report_deleted:
        return []
    routes: list[Route] = []
    seen: set[str] = set()
    if actor.kind == "user":
        for target in (
            author if author is not None and author.kind == "agent" else None,
            _lead_of(lead),
        ):
            if target is not None and target.kind == "agent" and _eligible(actor, target):
                if target.id not in seen:
                    routes.append(Route(target.id, "report_comment"))
                    seen.add(target.id)
    for party in mentioned:
        recipient = alias_recipient(actor, party)
        if recipient is not None and recipient not in seen:
            routes.append(Route(recipient, "report_comment"))
            seen.add(recipient)
    return routes


def _collect(node: object, out: list[str], mentions: list[str], skip_quotes: bool) -> None:
    """Collect handles and text outside code, skipping quoted replies on ticket comments."""
    if isinstance(node, list):
        for child in node:
            _collect(child, out, mentions, skip_quotes)
    elif isinstance(node, dict):
        kind = node.get("type")
        if kind == "codeBlock" or (skip_quotes and kind == "blockquote"):
            out.append("\n")
        elif kind == "text":
            marks = node.get("marks")
            coded = isinstance(marks, list) and any(
                isinstance(m, dict) and m.get("type") == "code" for m in marks
            )
            out.append(" " if coded else str(node.get("text", "")))
        elif kind == "mention":
            attrs = node.get("attrs")
            if isinstance(attrs, dict) and isinstance(attrs.get("id"), str):
                mentions.append(attrs["id"])
            out.append(" ")
        else:
            _collect(node.get("content"), out, mentions, skip_quotes)
            out.append("\n")


def _mention_occurrences(body_text: str, doc: object, *, skip_quotes: bool) -> list[str]:
    if isinstance(doc, dict):
        out: list[str] = []
        mentions: list[str] = []
        _collect(doc, out, mentions, skip_quotes)
        text = "".join(out)
    else:
        text, mentions = body_text, []
    return [m.group(1) for m in MENTION_RE.finditer(text)] + mentions


def extract_mention_handles(
    body_text: str, doc: object = None, *, skip_quotes: bool = False
) -> list[str]:
    """`@handle` tokens and TipTap `mention` nodes, in order, without duplicates.

    With a TipTap `doc` only its text outside `code` marks and `codeBlock` nodes is scanned; the
    plain `body_text` is the fallback when there is no doc.
    """
    return list(dict.fromkeys(_mention_occurrences(body_text, doc, skip_quotes=skip_quotes)))


def mark_copied_handles(body: dict[str, object], authored_doc: object = None) -> None:
    """Keep one entry per copied occurrence, even if the author names the same person.

    The marker lives outside the rendered document in the server's stored envelope. The input
    sanitiser rebuilds that envelope, so callers cannot set the marker on an ordinary comment.
    """
    copied = Counter(_mention_occurrences("", body.get("doc"), skip_quotes=True))
    copied -= Counter(_mention_occurrences("", authored_doc, skip_quotes=True))
    if copied:
        body["copiedHandles"] = sorted(copied.elements())


def retain_copied_handles(body: dict[str, object], previous: object) -> None:
    """An editor receives no copy metadata. Retain up to the original number of copies
    so adding and removing a mention never turns an unchanged label into a mention."""
    if not isinstance(previous, dict) or not isinstance(
        copied := previous.get("copiedHandles"), list
    ):
        return
    after = Counter(_mention_occurrences("", body.get("doc"), skip_quotes=True))
    kept = Counter(h for h in copied if isinstance(h, str)) & after
    if kept:
        body["copiedHandles"] = sorted(kept.elements())


def comment_mention_handles(body_text: str, body: object) -> list[str]:
    """The same authored handles for ticket comment delivery, standing and notifications."""
    doc = body.get("doc") if isinstance(body, dict) else None
    copied = body.get("copiedHandles") if isinstance(body, dict) else None
    if not isinstance(copied, list):
        return extract_mention_handles(body_text, doc, skip_quotes=True)
    handles = Counter(_mention_occurrences(body_text, doc, skip_quotes=True))
    handles -= Counter(h for h in copied if isinstance(h, str))
    return list(handles)
