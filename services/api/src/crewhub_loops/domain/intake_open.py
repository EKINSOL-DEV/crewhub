"""CL-856: what only people can say about Intake, and is not done yet.

The server cannot see whether something was reviewed, answered or tried. So it stands here, one
sentence each, and no project can switch Intake on while a line is left. Switching off asks nothing
of this list, and a project where Intake is on already keeps it on. A line leaves in a commit of its
own, when somebody has shown that it is done. The owner's own lines leave only after the owner
answered them themselves. The text above a line says what else has to be right before it leaves."""

from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError


@dataclass(frozen=True)
class Line:
    id: str
    sentence: str


OPEN: tuple[Line, ...] = (
    # Every part that was agreed is in, each with its test, and read by somebody else.
    Line("parts", "Not every part of Intake is in this version yet."),
    # That one question is asked apart, before the owner decides about Intake itself.
    Line(
        "told",
        "The owner has not answered yet whether people are told beforehand who reads their"
        " request.",
    ),
    # Every program and every command line that reads tickets, counted just before.
    Line(
        "programs",
        "It was not checked yet whether every program that reads tickets can show which text comes"
        " from outside.",
    ),
    # From sending a request to erasing it, on a computer and on a phone, also with a full disk and
    # with a connection that breaks halfway through a file.
    Line("trial", "This version was not tried on a real server with Intake on yet."),
    # The 26 that the trial of `every_action` (once a line of `roles_open`) left out: each way once
    # with a good answer, and what it wrote.
    Line("roles", "The ways to write of Intake were not tried with the project roles on yet."),
    Line("mac", "Erasing a request was not tried on a real Mac yet."),
    # A disk that is not there never counts as a file that is gone.
    Line("disk", "Erasing was not tried yet while the disk with the files is away."),
    # Every project shows only the outcome until somebody chooses again.
    Line("backup", "Putting back an older backup was not tried with Intake yet."),
    # Two whole installed versions, one after the other.
    Line(
        "versions",
        "It was not tried yet whether a project keeps its choice of what requesters see after an"
        " update.",
    ),
    Line("review", "Intake as a whole was not reviewed yet."),
    Line("owner", "The owner has not decided yet to use Intake."),
)


def require_none() -> None:
    """The answer says the first line; `missing` holds them all."""
    if not OPEN:
        return
    more = len(OPEN) - 1
    rest = f" {more} more {'thing is' if more == 1 else 'things are'} not ready." if more else ""
    raise ApiError(
        "conflict",
        f"Intake cannot be switched on yet. {OPEN[0].sentence}{rest}",
        {
            "reason": "intake_not_ready",
            "missing": [{"id": line.id, "sentence": line.sentence} for line in OPEN],
        },
    )
