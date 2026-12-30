"""The words of a stall nudge, as pure functions (CL-859 W2).

A nudge line carries ids, numbers and UTC times only (amendment 3a): never a title, an actor or a
member name. These functions only join the pieces; the caller reads them (the ticket's key, the
minutes counted to the moment the nudge was made, the open-subtask counts), so a retry of a send
repeats the same line, byte for byte. Nothing here reads a database or the clock."""

from collections.abc import Sequence


def single_line(
    *,
    prefix: str,
    key: str,
    minutes: int,
    since: str,
    subtasks: str | None,
    reminder: int,
    link: str,
) -> str:
    """`postman: [ev N] stalled CL-21: quiet 47 min (since 10:29 UTC), no one on it — reply on the
    ticket or move it: <url>`. A parent names which of its subtasks are open; a second nudge or
    later appends ` (reminder N)`."""
    line = (
        f"{prefix} stalled {key}: quiet {minutes} min (since {since} UTC), no one on it"
        f" \u2014 reply on the ticket or move it"
    )
    if subtasks:
        line += f" ({key}: open subtasks {subtasks})"
    if reminder >= 2:
        line += f" (reminder {reminder})"
    return f"{line}: {link}"


def group_line(
    *,
    prefix: str,
    shown: str,
    many: bool,
    minutes: int,
    since: str,
    subtasks: Sequence[tuple[str, str]],
    reminder: int,
    link: str,
) -> str:
    """`postman: [ev N] stalled CL-41,CL-64,CL-72: quiet 47 min (since 10:29 UTC) for the longest,
    no one on them — reply on each ticket or move it: <url>`: one message for every ticket the nudge
    still carries (`shown` is their compressed keys, `subtasks` the (key, open subtasks) of those
    that are parents)."""
    line = (
        f"{prefix} stalled {shown}: quiet {minutes} min (since {since} UTC)"
        + (" for the longest" if many else "")
        + (", no one on them" if many else ", no one on it")
        + (
            " \u2014 reply on each ticket or move it"
            if many
            else " \u2014 reply on the ticket or move it"
        )
    )
    for key, open_ in subtasks:
        line += f" ({key}: open subtasks {open_})"
    if reminder >= 2:
        line += f" (reminder {reminder})"
    return f"{line}: {link}"


def attention_line(*, tickets: str, who: str, minutes: int) -> str:
    """`postman: attention CL-1,CL-2: lane-a blocked 30 min`: the coordinator's notice that lanes
    are blocked (names already checked against the strict pattern by the caller)."""
    return f"postman: attention {tickets}: {who} blocked {minutes} min"


def unanswered_line(
    *, tickets: str, lead: str, minutes: int, since: str, count: int, delivery: str
) -> str:
    """`postman: stalled CL-1 unanswered: lead quiet 91 min (since 10:29 UTC), 2 nudges, d_1`: a
    nudge that stayed unanswered (rule 9)."""
    return (
        f"postman: stalled {tickets} unanswered: {lead} quiet"
        f" {minutes} min"
        f" (since {since} UTC), {count} nudges, {delivery}"
    )


def alert_line(
    *,
    tickets: str,
    code: str,
    lead: str,
    minutes: int,
    since: str,
    count: int,
    delivery: str,
    detail: str,
) -> str:
    """`postman: stalled CL-1 nudge uncertain: lead quiet 91 min (since 10:29 UTC), nudge 2, d_1
    (detail)`: the alert of a nudge's own delivery that could not be sent."""
    return (
        f"postman: stalled {tickets}"
        f" nudge {code}: {lead} quiet"
        f" {minutes} min (since {since} UTC), nudge {count},"
        f" {delivery} ({detail})"
    )


def planned_agent_line(*, n: int, minutes: int, keys: str, more: str) -> str:
    """The agent's Planned summary: `planned: 7 tickets in Planned > 30 min: CL-1,CL-2 (+2 more) —
    start each or say why on the ticket` (an em dash)."""
    noun = "ticket" if n == 1 else "tickets"
    return (
        f"postman: planned: {n} {noun} in Planned > {minutes} min: {keys}{more}"
        f" \u2014 start {'it' if n == 1 else 'each'} or say why on the ticket"
    )


def planned_coordinator_line(*, n: int, minutes: int, keys: str, more: str, holders: str) -> str:
    """The coordinator's Planned summary: `planned: 4 tickets in Planned > 120 min: CL-1,CL-2, held
    by a,b`."""
    noun = "ticket" if n == 1 else "tickets"
    return (
        f"postman: planned: {n} {noun} in Planned > {minutes} min: {keys}{more}, held by {holders}"
    )
