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
