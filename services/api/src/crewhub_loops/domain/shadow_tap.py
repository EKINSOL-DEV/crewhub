"""CL-859 W3e-2c: the one place where a render site hands the shadow what it rendered.

A line is made where it is made (a stall's message when postman sends it, a notice when it is
shown): the site calls `offer(make)` right after it has its text. With no shadow, `offer` is one
global read. With one, `make` builds a plain frozen `ShadowCompose` (the inputs, core's own text and
recipient) and the shadow's setup (`watchdog/shadow_setup.py`, the only module that knows the
hooks) turns it into a question. Nothing here raises into a caller, and nothing of core's output is
read back."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

_sink: Callable[[object], None] | None = None


def arm(sink: Callable[[object], None]) -> None:
    global _sink  # noqa: PLW0603 - the one switch of the tap, set at start and cleared at stop
    _sink = sink


def disarm() -> None:
    global _sink  # noqa: PLW0603
    _sink = None


def offer(make: Callable[[], object]) -> None:
    sink = _sink
    if sink is None:
        return
    try:
        sink(make())
    except Exception:  # noqa: BLE001, S110 - the shadow is never worth a line
        pass


@dataclass(frozen=True)
class ShadowCompose:
    """One rendered line: what `compose_nudge` would be asked, and what core made of it.

    `members` are (ticket key, reminder, quiet since, open subtasks). `core_text` None: core said
    nothing (the function returned None). The recipient and the ticket keys of a notice are the
    row's own (core has no other grouping), so for a notice the comparison that can differ is the
    text and the number of messages; for a stall the keys come from core's live members."""

    kind: str
    now: datetime
    recipient: str
    members: tuple[tuple[str, int, str | None, str | None], ...]
    core_text: str | None
    prefix: str = ""
    link: str = ""
    who: str = ""
    delivery_id: str | None = None
    code: str | None = None
    detail: str | None = None
    minutes: int = 0
    threshold_min: int = 0
    holders: tuple[str, ...] = ()
    created_at: str | None = None
    blocked_names: tuple[str, ...] = ()
    episode_valid: bool = True
    stalled_delivery: bool = True


@dataclass(frozen=True)
class ShadowDelivery:
    """One revalidation of a queued nudge or notice by its MODE (the only part of the question the
    built-in decides today: the project's `watchdog_nudge` switch is core's own and is read first,
    so a switched-off project is never asked). `core_allowed`: core let it go on."""

    reason: str
    ticket_key: str
    project_id: str
    now: datetime
    mode: str
    core_allowed: bool
