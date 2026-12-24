"""CL-853: what only people can say about the first filling of the project roles, and is not done
yet.

The filling cannot be undone, and the server cannot see whether it was tried, chosen or allowed. So
it stands here, one sentence each, and `filling_obstacles` names every line that is left: the page
shows them and has no button, and the filling itself refuses, whoever calls it. A line leaves in a
commit of its own, when somebody has shown that it is done. The owner's own lines leave only after
the owner answered them themselves. The text above a line says what else has to be right before it
leaves."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Line:
    id: str
    sentence: str


OPEN: tuple[Line, ...] = (
    # The answer is built too, and with it nobody loses anything on a fresh copy.
    Line(
        "no_member",
        "The owner has not chosen yet what agents may do in a project where they are no member.",
    ),
    # Both, on a closed copy of the real database, by whoever runs it.
    Line(
        "tried",
        "Filling in the roles, and the way back after it, were not tried on a copy yet.",
    ),
    Line("owner", "The owner has not decided yet to fill in the roles."),
)
