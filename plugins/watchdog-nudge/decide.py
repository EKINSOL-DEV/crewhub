"""The glue between the views of the hooks and the pure rules of this package (CL-859 W3d).

Everything here is a function of its arguments: no clock, no database, no setting. The rules are
`policy`'s and the words are `text`'s (byte copies of core's `nudge_policy` and `nudge_text` until
the slice that removes core's); this file only turns the contract's values (ISO text, plain
fields) into what they take, and back into the contract's answers."""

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
    """Whether the decision core observed is one that TELLS a lead (rules 6 to 9 of the table).
    `Intervene` only when this package's own rules agree with the observation."""
    if facts.mode != "nudge":
        return Decline(reason="mode")
    now = parse(facts.now)
    reasons = blocked(facts.gate, now)

    def may() -> bool:
        return policy.may_nudge(
            mode=facts.mode,
            send_blocked=bool(reasons),
            nudges=facts.nudges,
            max_nudges=facts.max_nudges,
            now=now,
            last_nudge_at=_opt(facts.last_nudge_at),
            renudge_min=facts.renudge_min,
        )

    if facts.observed == "onset_stalled":
        return Intervene(kind="nudge") if may() else Decline(reason="not_allowed")
    if facts.observed in ("nudge", "escalate") and facts.state == "stalled":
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
        if step == facts.observed:
            return Intervene(kind=step)
        return Decline(reason="not_allowed")
    return Decline(reason="not_a_stall")


def planned(batch: PlannedBatch) -> Eligibility:
    """A candidate is due when it has waited its threshold and its recipient has not had a Planned
    notice of this kind within the window (a stamp from the future counts as old)."""
    now = parse(batch.now)
    items: list[EligibleItem] = []
    for c in batch.candidates:
        if c.waiting_min < c.threshold_min:
            continue
        if c.last_notice_at is not None:
            age = now - parse(c.last_notice_at)
            if age.total_seconds() >= 0 and age.total_seconds() < c.window_min * 60:
                continue
        items.append(EligibleItem(ticket_key=c.ticket_key, level=c.level))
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


def _since(members: Sequence[NoticeMember], fallback: str) -> str:
    stamps = [parse(m.quiet_since) for m in members if m.quiet_since]
    return min(stamps).strftime("%H:%M") if stamps else fallback


def _stall(i: ComposeInput) -> tuple[ComposedGroup, ...]:
    by_recipient: dict[str, list[NoticeMember]] = {}
    for m in i.members:
        by_recipient.setdefault(m.recipient or i.recipient, []).append(m)
    groups: list[ComposedGroup] = []
    for recipient, members in by_recipient.items():
        for chunk in _pack(members, i.max_keys_chars):
            keys = [m.ticket_key for m in chunk]
            since = _since(chunk, "?")
            reminder = max(m.reminder for m in chunk)
            if len(chunk) == 1:
                one = chunk[0]
                body = text.single_line(
                    prefix=i.prefix,
                    key=one.ticket_key,
                    minutes=i.minutes,
                    since=since,
                    subtasks=one.subtasks,
                    reminder=one.reminder,
                    link=i.link,
                )
            else:
                body = text.group_line(
                    prefix=i.prefix,
                    shown=compress_keys(keys),
                    many=True,
                    minutes=i.minutes,
                    since=since,
                    subtasks=[(m.ticket_key, m.subtasks) for m in chunk if m.subtasks],
                    reminder=reminder,
                    link=f"{i.link.rsplit('/', 1)[0]}/{keys[0]}",
                )
            groups.append(ComposedGroup(recipient=recipient, ticket_keys=tuple(keys), text=body))
    return tuple(groups)


def _one(i: ComposeInput, body: str) -> tuple[ComposedGroup, ...]:
    keys = tuple(m.ticket_key for m in i.members)
    return (ComposedGroup(recipient=i.recipient, ticket_keys=keys, text=body),)


def _holders(names: Sequence[str]) -> str:
    return ",".join(names[:MAX_NAMES]) + (
        f",+{len(names) - MAX_NAMES}" if len(names) > MAX_NAMES else ""
    )


def compose(i: ComposeInput) -> Composition:
    keys = [m.ticket_key for m in i.members]
    since = _since(i.members, "?")
    count = max((m.reminder for m in i.members), default=0)
    if i.kind == "stall":
        return Composition(groups=_stall(i))
    if i.kind == "attention":
        return Composition(
            groups=_one(
                i, text.attention_line(tickets=compress_keys(keys), who=i.who, minutes=i.minutes)
            )
        )
    if i.kind == "unanswered":
        return Composition(
            groups=_one(
                i,
                text.unanswered_line(
                    tickets=compress_keys(keys),
                    lead=i.who,
                    minutes=i.minutes,
                    since=since,
                    count=count,
                    delivery=i.delivery_id or "",
                ),
            )
        )
    if i.kind == "alert":
        return Composition(
            groups=_one(
                i,
                text.alert_line(
                    tickets=compress_keys(keys),
                    code=i.code or "",
                    lead=i.who,
                    minutes=i.minutes,
                    since=since,
                    count=count,
                    delivery=i.delivery_id or "",
                    detail=i.detail or "",
                ),
            )
        )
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
