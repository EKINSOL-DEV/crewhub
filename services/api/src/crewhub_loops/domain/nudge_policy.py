"""The intervention part of the watchdog's decision, as pure functions (CL-859 W2).

Nothing here reads a database, the clock or a setting: every input is a value the caller passes, so
the same facts always give the same answer and a plugin of the later slices can take this module
whole. The watchdog's observation (the verdict, the episode states, `resume` and the onsets) stays
in `watchdog.py`; what moves here is the part that decides whether a lead is TOLD something:

- `send_block_reasons`: why a nudge must wait (open delivery, cooldown, caps, a full group);
- `may_nudge`: whether the nudge budget and the re-nudge interval allow one more;
- `stalled_step`: rules 8 and 9 of the table (§2.3), the next nudge or the escalation.

`watchdog.decide` calls these and keeps the order of its rules, so no decision changes."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

TICKET_COOLDOWN = timedelta(minutes=30)  # one ticket is nudged at most once per this

StalledStep = Literal["nudge", "escalate", "none"]


def send_block_reasons(
    *,
    open_delivery: bool,
    last_stall_nudge_at: datetime | None,
    agent_nudges_last_hour: int,
    tick_nudges: int,
    now: datetime,
    agent_cap_per_hour: int,
    tick_cap: int,
    joins_group: bool = False,
    group_full: bool = False,
) -> tuple[str, ...]:
    """Why a nudge must wait; empty = free to send. Detection and the visible state never wait.

    `joins_group`: the lead already has a nudge in this tick (CL-76), and this ticket rides in that
    same message. The two caps count messages, so it adds none; the ticket's own rules still
    hold."""
    reasons: list[str] = []
    if open_delivery:
        reasons.append("open_delivery")
    if group_full:
        reasons.append("group_full")
    if last_stall_nudge_at is not None and now - last_stall_nudge_at < TICKET_COOLDOWN:
        reasons.append("ticket_cooldown")
    if not joins_group and agent_nudges_last_hour >= agent_cap_per_hour:
        reasons.append("agent_cap")
    if not joins_group and tick_nudges >= tick_cap:
        reasons.append("tick_cap")
    return tuple(reasons)


def may_nudge(
    *,
    mode: str,
    send_blocked: bool,
    nudges: int,
    max_nudges: int,
    now: datetime,
    last_nudge_at: datetime | None,
    renudge_min: int,
) -> bool:
    """One more nudge is allowed: the mode is `nudge`, nothing blocks the send, the episode's budget
    is not spent, and the re-nudge interval has passed since the last one (the first has none)."""
    if mode != "nudge" or send_blocked or nudges >= max_nudges:
        return False
    if nudges == 0:
        return True
    return last_nudge_at is None or now - last_nudge_at >= timedelta(minutes=renudge_min)


def stalled_step(
    *,
    unattended: bool,
    may: Callable[[], bool],
    nudges: int,
    max_nudges: int,
    now: datetime,
    delivery_state: str | None,
    delivery_updated_at: datetime | None,
    escalate_after_min: int,
    escalated: bool,
) -> StalledStep:
    """Rules 8 and 9 of the table for an open `stalled` episode in mode `nudge`.

    While the budget lasts (rule 8): the next nudge, only when the ticket is unattended (never into
    an approval dialog: blocked is attention) and `may()` allows it, else nothing. `may` is a
    function, asked only then (and never in rule 9): its arithmetic on stored times must not run
    for a ticket the rule has already settled. Once the budget is spent (rule 9): the
    coordinator's escalation when the last nudge was forwarded and stayed unanswered for
    `escalate_after_min`, once."""
    if nudges < max_nudges:
        return "nudge" if unattended and may() else "none"
    if (
        delivery_state == "forwarded"
        and delivery_updated_at is not None
        and now - delivery_updated_at >= timedelta(minutes=escalate_after_min)
        and not escalated
    ):
        return "escalate"
    return "none"
