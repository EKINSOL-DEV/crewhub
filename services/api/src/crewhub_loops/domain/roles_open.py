"""CL-853: what only people can say about the project roles, and is not done yet.

The server cannot see whether something was reviewed, chosen or tried. So it stands here, one
sentence each, and `roles_switch` refuses while a line is left. `log` holds back Log, and On with
it; `on` holds back only On. A line leaves in a commit of its own, when somebody has shown that it
is done. The owner's own line leaves only after the owner answered it themselves."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Line:
    id: str
    holds: Literal["log", "on"]
    sentence: str


OPEN: tuple[Line, ...] = (
    Line("counts", "log", "The counts of the days on Log are not kept yet."),
    Line(
        "own_work",
        "log",
        "The rules for an agent's own work, and for work that it was given, are not ready yet.",
    ),
    Line(
        "no_member",
        "log",
        "The owner has not chosen yet what agents may do in a project where they are no member.",
    ),
    Line("parts", "log", "Not every part of the project roles is in this version yet."),
    Line("checks", "log", "The checks that every action asks the roles are not finished yet."),
    Line("project_rule", "on", "A rule of a project cannot allow a change of status yet."),
    Line(
        "requests",
        "on",
        "Giving or taking a role by hand does not end an open request about it yet.",
    ),
    Line(
        "own_wait",
        "on",
        "It is not written down yet what happens when somebody answers a wait of their own.",
    ),
    Line(
        "who_decides",
        "on",
        "It is not written down yet for every kind of record what decides about it.",
    ),
    Line("plugins", "on", "It is not settled yet in whose name a plugin writes."),
    Line(
        "confirmed", "on", "A change that the owner confirmed was not tried with the roles on yet."
    ),
    Line("forms", "on", "The forms for tickets and labels were not tried with the roles on yet."),
    Line(
        "links",
        "on",
        "Refreshing a link and the progress of a milestone were not tried with the roles on yet.",
    ),
    Line("notices", "on", "The notices about the roles were not seen on a real server yet."),
    Line("trial", "on", "This version was not tried on a real server with the roles on yet."),
    Line("losses", "on", "Nobody has looked yet at who would lose something they can do today."),
    Line("review", "on", "The project roles as a whole were not reviewed yet."),
    Line("owner", "on", "The owner has not decided yet to turn the project roles on."),
)
