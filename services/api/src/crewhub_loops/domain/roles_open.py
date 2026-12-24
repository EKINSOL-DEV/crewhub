"""CL-853: what only people can say about the project roles, and is not done yet.

The server cannot see whether something was reviewed, chosen or tried. So it stands here, one
sentence each, and `roles_switch` refuses while a line is left. `log` holds back Log, and On with
it; `on` holds back only On. A line leaves in a commit of its own, when somebody has shown that it
is done. The owner's own line leaves only after the owner answered it themselves. The text above a
line says what else has to be right before it leaves.

A commit that only takes lines away, here, in the test of this list and in the one sentence of the
guide about it, does not count as another version. What was tried on the version before it still
holds. Adding or changing a line does count.
The guide says what cannot be reached yet, and a test holds that sentence to this list."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Line:
    id: str
    holds: Literal["log", "on"]
    sentence: str


OPEN: tuple[Line, ...] = (
    # Four kinds of write are counted apart from the first day on, or the days begin again.
    Line("counts", "log", "The counts of the days on Log are not kept yet."),
    # The owner has answered what counts as work that an agent was given. Only who may read a ticket
    # reads why it was refused there.
    Line(
        "own_work",
        "log",
        "The rules for an agent's own work, and for work that it was given, are not ready yet.",
    ),
    # The owner has answered every part of that question, not only the first.
    Line(
        "no_member",
        "log",
        "The owner has not chosen yet what agents may do in a project where they are no member.",
    ),
    # The settings say what the write boundary does while the roles are on, and every sentence that
    # was agreed is in.
    Line("parts", "log", "Not every part of the project roles is in this version yet."),
    # Every check that was agreed is in, each with its test.
    Line("checks", "log", "The checks that every action asks the roles are not finished yet."),
    # In place of the ordinary right, never beside it. Before Log: it changes who may move a ticket,
    # so the days on Log have to count with it.
    Line("project_rule", "log", "A rule of a project cannot allow a change of status yet."),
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
    # It leaves only when no table is marked `proven` in `scripts/write-table-words.txt` any more.
    Line(
        "who_decides",
        "on",
        "It is not written down yet for every kind of record what decides about it.",
    ),
    Line("plugins", "on", "It is not settled yet in whose name a plugin writes."),
    # What was agreed about plugins of somebody else is in, each with its test.
    Line(
        "other_plugins",
        "on",
        "It is not settled yet how plugins of somebody else work with the project roles.",
    ),
    Line(
        "confirmed", "on", "A change that the owner confirmed was not tried with the roles on yet."
    ),
    Line("forms", "on", "The forms for tickets and labels were not tried with the roles on yet."),
    Line(
        "links",
        "on",
        "Refreshing a link and the progress of a milestone were not tried with the roles on yet.",
    ),
    # Every way to write once with a good answer, and what it wrote.
    Line("every_action", "on", "Not every action was tried with the roles on yet."),
    # Made again on the version that goes on: the one that `checks` needed is a week older.
    Line(
        "roads",
        "on",
        "The list of what asks the roles was not made again for this version yet.",
    ),
    # With as many changes in one project, and on the whole server, as there really are.
    Line(
        "long_history",
        "on",
        "It was not measured yet how fast the project roles are in a project with a long history.",
    ),
    Line("notices", "on", "The notices about the roles were not seen on a real server yet."),
    Line("trial", "on", "This version was not tried on a real server with the roles on yet."),
    # Also while something else is broken, and by a click on the page, on a phone and on a desktop.
    Line("off_again", "on", "Turning the project roles off was not tried on this version yet."),
    # Beside it stands how many open tickets were given before the record of changes began.
    Line("losses", "on", "Nobody has looked yet at who would lose something they can do today."),
    Line("review", "on", "The project roles as a whole were not reviewed yet."),
    Line(
        "first_days",
        "on",
        "It is not agreed yet who watches the first days with the roles on, and when they go off"
        " again.",
    ),
    Line("owner", "on", "The owner has not decided yet to turn the project roles on."),
)
