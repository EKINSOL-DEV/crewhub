"""The glue between the views of the hooks and the pure rules of this package (CL-859 W3d).

Everything here is a function of its arguments: no clock, no database, no setting. The rules are
`policy`'s and the words are `text`'s (byte copies of core's `nudge_policy` and `nudge_text` until
the slice that removes core's); this file only turns the contract's values (ISO text, plain
fields) into what they take, and back into the contract's answers."""

import re
import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from crewhub_loops.hooks.nudge_views import (
    Allow,
    ComposedGroup,
    ComposeInput,
    Composition,
    Decline,
    DeliveryFacts,
    Deny,
    Eligibility,
    EligibleItem,
    Intervene,
    NoticeMember,
    ObservationFacts,
    PlannedBatch,
    SendGate,
)

from . import policy, text

PLANNED_SHOWN = 5  # keys a Planned notice names; the others are counted ("+M more")
MAX_NAMES = 3  # holders a coordinator's Planned notice names
CLIP = 20  # characters of a name a line prints
_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$", re.ASCII)


def parse(value: str) -> datetime:
    """The contract's times are `YYYY-MM-DDTHH:MM:SS.mmmZ` (any ISO-8601 with an offset works)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _opt(value: str | None) -> datetime | None:
    return None if value is None else parse(value)


def blocked(gate: SendGate, now: datetime) -> tuple[str, ...]:
    return policy.send_block_reasons(
        open_delivery=gate.open_delivery,
        last_stall_nudge_at=_opt(gate.last_stall_nudge_at),
        agent_nudges_last_hour=gate.agent_nudges_last_hour,
        tick_nudges=gate.tick_nudges,
        now=now,
        agent_cap_per_hour=gate.agent_cap_per_hour,
        tick_cap=gate.tick_cap,
        joins_group=gate.joins_group,
        group_full=gate.group_full,
    )


def observe(facts: ObservationFacts) -> Intervene | Decline:
    """Choose an intervention from the gate and episode, including when core held it.
    Core owns the onsets and resolutions. For an open stall the next step is ours."""
    if facts.mode != "nudge":
        return Decline(reason="mode")
    now = parse(facts.now)

    def may() -> bool:
        return policy.may_nudge(
            mode=facts.mode,
            send_blocked=bool(blocked(facts.gate, now)),
            nudges=facts.nudges,
            max_nudges=facts.max_nudges,
            now=now,
            last_nudge_at=_opt(facts.last_nudge_at),
            renudge_min=facts.renudge_min,
        )

    if facts.observed == "onset_stalled":
        return Intervene(kind="nudge") if may() else Decline(reason="not_allowed")
    if (
        facts.state == "stalled"
        and facts.observed in ("none", "nudge", "escalate")
        and facts.verdict in ("unattended", "attention")
    ):
        step = policy.stalled_step(
            unattended=facts.verdict == "unattended",
            may=may,
            nudges=facts.nudges,
            max_nudges=facts.max_nudges,
            now=now,
            delivery_state=facts.nudge_delivery_state,
            delivery_updated_at=_opt(facts.nudge_delivery_updated_at),
            escalate_after_min=facts.escalate_after_nudge_min,
            escalated=facts.escalated,
        )
        if step != "none":
            return Intervene(kind=step)
        return Decline(reason="not_allowed")
    return Decline(reason="not_a_stall")


def planned(batch: PlannedBatch) -> Eligibility:
    """The rule of the Planned pass, for the whole batch: a recipient gets at most ONE notice per
    window, whatever its level (`last_notice_at` is its last of either level), and none while an
    earlier one still waits to be said (`notice_waiting`). The agent notices are decided first;
    a recipient that is given one is reserved, so its coordinator notice waits for the next window
    (core's `planned_pass`). A candidate is due when it has waited its threshold. A stamp from the
    future counts as old."""
    now = parse(batch.now)
    reserved: set[str] = set()
    items: list[EligibleItem] = []
    for level in ("agent", "coordinator"):
        given: set[str] = set()
        for c in batch.candidates:
            if c.level != level or c.recipient in reserved or c.notice_waiting:
                continue
            if c.waiting_min < c.threshold_min:
                continue
            if c.last_notice_at is not None:
                age = (now - parse(c.last_notice_at)).total_seconds()
                if 0 <= age < c.window_min * 60:
                    continue
            items.append(EligibleItem(ticket_key=c.ticket_key, level=c.level))
            given.add(c.recipient)
        reserved |= given
    return Eligibility(items=tuple(items))


def delivery(facts: DeliveryFacts) -> Allow | Deny:
    """Nothing is said unless the server runs in mode `nudge` (the project's switch is the
    feature's own, checked by core before it asks)."""
    return Allow() if facts.mode == "nudge" else Deny(reason="mode")


def compress_keys(keys: Sequence[str]) -> str:
    """`CL-111.1,.2,CL-5`: a family names its parent once (a subtask key follows a key of the same
    root with just `.n`)."""
    out: list[str] = []
    previous_root = None
    for key in keys:
        root, dot, n = key.partition(".")
        if dot and n.isdigit() and root == previous_root:
            out.append(f".{n}")
        else:
            out.append(key)
        previous_root = root
    return ",".join(out)


def _pack(members: Sequence[NoticeMember], budget: int) -> list[list[NoticeMember]]:
    """Split in order into groups whose ticket keys, comma-joined, fit `budget` characters."""
    out: list[list[NoticeMember]] = []
    used = 0
    for m in members:
        need = len(m.ticket_key) + 1
        if not out or used + need > budget:
            out.append([])
            used = 0
        out[-1].append(m)
        used += need
    return out


def one_line(value: str) -> str:
    """Every line separator and control, format, surrogate, private-use or unassigned character
    becomes one space (nothing is deleted)."""
    return "".join(
        " " if unicodedata.category(c) in ("Zl", "Zp") or unicodedata.category(c)[0] == "C" else c
        for c in value
    )


def safe(value: object) -> str:
    """A name or id a line prints: the strict pattern, else `?`."""
    cleaned = one_line(str(value))
    return cleaned if _SAFE.match(cleaned) else "?"


def short(value: object) -> str:
    """`safe`, clipped: a line the client takes is at most 400 characters."""
    return safe(value)[:CLIP]


def _stamps(members: Sequence[NoticeMember]) -> list[datetime]:
    out: list[datetime] = []
    for m in members:
        if m.quiet_since:
            try:
                out.append(parse(m.quiet_since))
            except ValueError:
                continue
    return out


def _since(members: Sequence[NoticeMember]) -> str:
    stamps = _stamps(members)
    return min(stamps).strftime("%H:%M") if stamps else "?"


def _minutes(now: str, since: datetime | None) -> int:
    if since is None:
        return 0
    return max(0, int((parse(now) - since).total_seconds() // 60))


def _attention_who(i: ComposeInput, first: NoticeMember) -> str:
    """The lanes a notice names, as core reads them from the first ticket of the message: its first
    three blocked ones (each clipped), else its agent, else "lane". The input's own names and agent
    stand in only for a ticket that carries neither."""
    blocked, agent = first.blocked_names, first.who
    if not blocked and agent is None:
        blocked, agent = i.blocked_names, i.who
    if blocked:
        names = [short(n) for n in blocked]
        return ",".join(names[:MAX_NAMES]) + (
            f",+{len(names) - MAX_NAMES}" if len(names) > MAX_NAMES else ""
        )
    return short(agent or "lane")


def _count(members: Sequence[NoticeMember]) -> int:
    n = max((m.reminder for m in members), default=0)
    return n if 0 <= n < 100 else 0


def _parts(i: ComposeInput) -> list[tuple[str, Sequence[NoticeMember]]]:
    """Partition in input order. A Planned pass visits agents in recipient order instead.
    The stall gate already deferred excess tickets. Only attention splits a partition."""
    if not i.members:
        return []
    if i.kind == "planned_agent":
        agents: dict[str, list[NoticeMember]] = {}
        for m in i.members:
            agents.setdefault(m.recipient or i.recipient, []).append(m)
        return [(who, agents[who]) for who in sorted(agents)]
    if i.kind == "unanswered":
        deliveries: dict[str | None, list[NoticeMember]] = {}
        for m in i.members:
            deliveries.setdefault(m.delivery_id, []).append(m)
        return [(i.recipient, part) for part in deliveries.values()]
    if i.kind not in ("stall", "attention"):
        return [(i.recipient, i.members)]
    places: dict[tuple[str | None, str | None], list[NoticeMember]] = {}
    for m in i.members:
        lead = (m.recipient or i.recipient) if i.kind == "stall" else m.recipient
        places.setdefault((lead, m.project), []).append(m)
    if i.kind == "stall":
        return [(lead or i.recipient, part) for (lead, _), part in places.items()]
    return [
        (i.recipient, chunk) for part in places.values() for chunk in _pack(part, i.max_keys_chars)
    ]


def _stall(i: ComposeInput) -> tuple[ComposedGroup, ...]:
    """The message of ONE delivery's tickets (core hands the members it still carries and has
    already kept the message within the keys budget: the excess waited, `group_full`). One message
    per lead and project. A message of exactly the delivery's own ticket keeps the event's numbers
    and link; any other (another ticket survived, or several) is the group form: the link goes to
    its first ticket and the quiet time is counted from its own tickets."""
    own = i.link.rsplit("/", 1)[-1]
    base = i.link.rsplit("/", 1)[0]
    groups: list[ComposedGroup] = []
    for recipient, chunk in _parts(i):
        keys = [one_line(m.ticket_key) for m in chunk]
        reminder = max(m.reminder for m in chunk)
        if len(chunk) == 1 and keys[0] == own:
            body = text.single_line(
                prefix=i.prefix,
                key=keys[0],
                minutes=i.minutes,
                since=_since(chunk),
                subtasks=chunk[0].subtasks,
                reminder=reminder,
                link=i.link,
            )
        else:
            stamps = _stamps(chunk)
            body = text.group_line(
                prefix=i.prefix,
                shown=compress_keys(keys),
                many=len(chunk) > 1,
                minutes=_minutes(i.created_at or i.now, min(stamps) if stamps else None),
                since=_since(chunk),
                subtasks=[(k, m.subtasks) for k, m in zip(keys, chunk, strict=True) if m.subtasks],
                reminder=reminder,
                link=f"{base}/{keys[0]}",
            )
        groups.append(ComposedGroup(recipient=recipient, ticket_keys=tuple(keys), text=body))
    return tuple(groups)


def _one(i: ComposeInput, body: str) -> tuple[ComposedGroup, ...]:
    keys = tuple(m.ticket_key for m in i.members)
    return (ComposedGroup(recipient=i.recipient, ticket_keys=keys, text=body),)


def _holders(names: Sequence[str]) -> str:
    who = sorted({short(h) for h in names})
    return ",".join(who[:MAX_NAMES]) + (f",+{len(who) - MAX_NAMES}" if len(who) > MAX_NAMES else "")


def compose(i: ComposeInput) -> Composition:
    """The words and the grouping; an empty `groups` says nothing (what core's lines call "no
    notice": a Planned notice of no tickets, an unanswered or alert notice without a usable quiet
    time, or one without a delivery)."""
    if getattr(i, "grouping_only", False):  # older callers only ask for rendered lines
        return Composition(
            groups=tuple(
                ComposedGroup(
                    recipient=recipient, ticket_keys=tuple(m.ticket_key for m in part), text=""
                )
                for recipient, part in _parts(i)
            )
        )
    if i.kind == "stall":
        return Composition(groups=_stall(i))
    if i.kind == "attention":
        if not i.episode_valid or not i.members:
            return Composition(groups=())
        return Composition(
            groups=tuple(
                ComposedGroup(
                    recipient=recipient,
                    ticket_keys=tuple(m.ticket_key for m in chunk),
                    text=text.attention_line(
                        tickets=compress_keys([safe(m.ticket_key) for m in chunk]),
                        who=_attention_who(i, chunk[0]),
                        minutes=i.minutes,
                    ),
                )
                for recipient, chunk in _parts(i)
            )
        )
    keys = [safe(m.ticket_key) for m in i.members]
    if i.kind in ("unanswered", "alert"):
        if i.kind == "alert" and not i.stalled_delivery:
            return Composition(groups=())
        # the longest quiet, as core's SQL takes it: the minimum RAW stamp (an empty one wins), then
        # parsed; an unusable one is no notice
        raws = [m.quiet_since for m in i.members if m.quiet_since is not None]
        if not raws or not i.delivery_id or not keys:
            return Composition(groups=())
        try:
            since = parse(min(raws))
        except ValueError:
            return Composition(groups=())
        common: dict[str, Any] = {
            "tickets": compress_keys(keys),
            "lead": short(i.who or "lane"),
            "minutes": _minutes(i.now, since),
            "since": since.strftime("%H:%M"),
            "count": _count(i.members),
            "delivery": safe(i.delivery_id),
        }
        if i.kind == "unanswered":
            return Composition(groups=_one(i, text.unanswered_line(**common)))
        return Composition(
            groups=_one(
                i,
                text.alert_line(
                    **common, code=safe(i.code or ""), detail=short(i.detail) if i.detail else "?"
                ),
            )
        )
    if not keys:
        return Composition(groups=())
    n = len(keys)
    shown = compress_keys(keys[:PLANNED_SHOWN])
    more = f" (+{n - PLANNED_SHOWN} more)" if n > PLANNED_SHOWN else ""
    if i.kind == "planned_agent":
        body = text.planned_agent_line(n=n, minutes=i.threshold_min, keys=shown, more=more)
    else:
        body = text.planned_coordinator_line(
            n=n, minutes=i.threshold_min, keys=shown, more=more, holders=_holders(i.holders)
        )
    return Composition(groups=_one(i, body))


__all__: list[Any] = [
    "blocked",
    "compose",
    "delivery",
    "observe",
    "parse",
    "planned",
]
