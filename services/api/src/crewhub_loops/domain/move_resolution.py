"""The resolution rule of a ticket move (CL-89), in a LEAF module: `domain/board.py` (the move) and
`auth/permission_transitions.py` (the generated transition table, CL-853) both import it, so the
table never imports the board, and the board can reach the table later without an import cycle.
It imports nothing of the domain."""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.common import RESOLUTION_REASON_MAX
from crewhub_loops.textsafe import clean_text, has_key

# `resolution` of a move that does not say: a reorder inside Done keeps how the ticket closed, any
# other move sets it to none. `None` says "plain Done" out loud.
KEEP_RESOLUTION = "__keep__"


def check_resolution(status: str, resolution: str | None, reason: str | None) -> str | None:
    """The cleaned reason. A resolution needs Done and a 1-280 character reason; a reason alone
    is refused."""
    if resolution is None or resolution == KEEP_RESOLUTION:
        if reason is not None:
            raise ApiError("validation_error", "A reason needs a resolution", {"field": "reason"})
        return None
    if status != "done":
        raise ApiError(
            "validation_error", "A resolution goes with the Done status", {"field": "resolution"}
        )
    cleaned = clean_text(reason or "")
    if not 1 <= len(cleaned) <= RESOLUTION_REASON_MAX:
        raise ApiError(
            "validation_error",
            f"A rejected ticket needs a reason of 1-{RESOLUTION_REASON_MAX} characters",
            {"field": "reason"},
        )
    if has_key(cleaned):
        raise ApiError("validation_error", "The reason looks like a key", {"field": "reason"})
    return cleaned


def resolution_after_move(
    from_status: str,
    stored: tuple[str | None, str | None],
    status: str,
    requested: tuple[str | None, str | None],
) -> tuple[str | None, str | None]:
    """The (resolution, reason) a move leaves, from the stored one and the requested one (already
    passed through `check_resolution`). CL-89: a reorder inside Done keeps how the ticket closed
    when the request leaves the resolution out; any other move sets or clears it. Pure: the move
    and the generated transition table (`auth/permission_transitions.py`) both use it."""
    if requested[0] == KEEP_RESOLUTION:
        return stored if status == "done" and from_status == "done" else (None, None)
    return requested
