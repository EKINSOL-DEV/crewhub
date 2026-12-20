"""CL-859 W3e-2c: the one place where a render site hands the shadow what it rendered.

A line is made where it is made (a stall's message when postman sends it, a notice when it is
shown): the site calls `offer(make, hook, kind)` right after it has its text. With no shadow,
`offer` is one global read. With one, `make` builds a plain frozen `ShadowCompose` or
`ShadowDelivery` (the inputs, core's own answer) and the shadow's setup
(`watchdog/shadow_setup.py`, the only module that knows the hooks) turns it into a question.
Nothing here raises into a caller, and nothing of core's output is read back.

* A `make` that cannot build its record is a LOSS, not silence: the sink gets a `ShadowLost`
  (hook, kind) and the shadow counts it and taints its boot. A `make` that returns None has
  nothing to ask (a ticket that is gone, no config): not a loss.
* A record made INSIDE a write transaction waits (`in_tx=True` while `hold()` is open): it is
  handed over by the transaction's own `after_commit` (`write_tx(..., after_commit=)`), so only a
  commit hands anything over: a rollback, an error and a commit guard's silent drop (`WriteDropped`:
  the callback is not run) all hand over nothing. A hand-over that fails is a counted loss.
* The tap belongs to the shadow that armed it (`arm(sink, lost, owner)`, `disarm(owner)`): a
  second app in the same process cannot disarm, or be disarmed by, another's."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

_armed: tuple[Callable[[object], None], Callable[[str, str], None], object | None] | None = None
_local = threading.local()


@dataclass(frozen=True)
class ShadowLost:
    """A comparison that could not be built: the shadow counts it (skipped) and taints its boot."""

    hook: str
    kind: str


def arm(
    sink: Callable[[object], None],
    lost: Callable[[str, str], None] | None = None,
    owner: object | None = None,
) -> None:
    """`sink` takes one record; `lost(hook, kind)` is told of a record that could not be handed
    over (the sink raised): the shadow counts it."""
    global _armed  # noqa: PLW0603 - the one switch of the tap, set at start, cleared at stop
    _armed = (sink, lost or (lambda hook, kind: None), owner)


def disarm(owner: object | None = None) -> None:
    """Clear the tap; with an owner, only when that owner is the one that armed it."""
    global _armed  # noqa: PLW0603
    if owner is not None and (_armed is None or owner is not _armed[2]):
        return
    _armed = None


def armed() -> bool:
    return _armed is not None


def _deliver(raw: object, hook: str, kind: str) -> None:
    taken = _armed
    if taken is None:
        return
    sink, lost, _ = taken
    try:
        sink(raw)
    except Exception:  # noqa: BLE001 - never raised into a caller: a counted loss
        try:
            lost(hook, kind)
        except Exception:  # noqa: BLE001, S110 - the loss of a loss: nothing left to do
            pass


def _lose(hook: str, kind: str) -> None:
    taken = _armed
    if taken is not None:
        try:
            taken[1](hook, kind)
        except Exception:  # noqa: BLE001, S110 - the loss of a loss: nothing left to do
            pass


def offer(make: Callable[[], object | None], hook: str, kind: str, *, in_tx: bool = False) -> None:
    if _armed is None:
        return
    if in_tx and getattr(_local, "held", None) is None:
        # a write transaction that did not open a hold: never handed over before its commit, and
        # never silently dropped: a counted loss (the caller must `hold()` first)
        _lose(hook, kind)
        return
    try:
        raw = make()
    except Exception:  # noqa: BLE001 - counted, never raised: a comparison that was lost
        raw = ShadowLost(hook, kind)
    if raw is None:
        return
    held = getattr(_local, "held", None)
    if in_tx and held is not None:
        held.box.append((raw, hook, kind))
    else:
        _deliver(raw, hook, kind)


class Held:
    """What is offered inside ONE write transaction, until it is known to have committed.

        held = shadow_tap.hold()
        with held, write_tx(db, bus, after_commit=held.after_commit) as tx: ...

    `after_commit` is the transaction's own callback: it runs only after a real commit. Leaving the
    block drops whatever it did not hand over. With no shadow armed `hold()` is a shared object
    that does nothing and `after_commit` is None, so the call is `write_tx`'s own."""

    __slots__ = ("after_commit", "box", "tap", "_outer")

    def __init__(self, live: bool) -> None:
        self.tap = _armed  # the shadow this hold belongs to, whatever happens to the tap meanwhile
        self.box: list[tuple[object, str, str]] = []
        self.after_commit: Callable[[], None] | None = self._release if live else None
        self._outer: object | None = None

    def _release(self) -> None:
        box, self.box = self.box, []
        mine = self.tap
        for raw, hook, kind in box:
            now = _armed
            if mine is not None and (now is None or now[2] is not mine[2]):
                # the tap was disarmed (or replaced) between the offer and the commit: the record
                # is a counted loss on the shadow that held it, never a silent one
                try:
                    mine[1](hook, kind)
                except Exception:  # noqa: BLE001, S110 - the loss of a loss
                    pass
            else:
                _deliver(raw, hook, kind)

    def __enter__(self) -> Held:
        if self.after_commit is not None:
            self._outer = getattr(_local, "held", None)
            _local.held = self
        return self

    def __exit__(self, *exc: object) -> None:
        if self.after_commit is not None:
            _local.held = self._outer
            self.box = []  # rolled back, dropped or errored: nothing was committed to compare


_NOT_HELD = Held(False)


def hold() -> Held:
    return Held(True) if _armed is not None else _NOT_HELD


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
