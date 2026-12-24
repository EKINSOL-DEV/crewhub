"""CL-852 (S5): events, in observation mode. The declaration of every event the server emits, and
the two hooks a feature may subscribe with.

An event type is declared once, from the CLOSED lists of the server (`contracts/events.py`: all
types, the admin-only ones, the activity-feed ones; `domain/hook_events.py` builds the
declarations and a test holds them equal to the lists), so no event name or visibility is invented
here. A subscriber is declared with a hook, a `phase` and a priority like any other hook:

- `on_event` runs BEFORE the commit, in the emitting transaction, isolated (one savepoint per
  subscriber), so a failing feature loses only its own writes;
- `after_event` is `deferred`: it runs after the commit, from the saved events, one plugin at a time
  (`plugins/after_events.py`, through `Dispatcher.deliver`).

`on_event` is not called for real: the dispatcher OBSERVES an event (records which subscribers
would run in the project of the event, and compares that with what the hard-wired path did), calls
nobody, and never raises into the write. This package imports nothing of the server."""

from dataclasses import dataclass

from crewhub_loops.hooks.spec import HookSpec, Kind

ON_EVENT = HookSpec(
    "on_event",
    Kind.ISOLATE,
    args=("event_type", "ticket_id"),
    caller="hooks.dispatch.Dispatcher.observe_event",
    doc="An event was emitted in the project of the call (before the commit, in its transaction).",
)
AFTER_EVENT = HookSpec(
    "after_event",
    Kind.DEFERRED,
    args=("event_type", "ticket_id", "seq", "project", "payload"),
    caller="hooks.dispatch.Dispatcher.deliver",
    doc=(
        "An event of a project where the plugin is on was saved. It gets the payload as the live"
        " stream gives it to a reader who is nobody in particular. The same seq can come twice."
    ),
)
EVENT_HOOKS = (ON_EVENT, AFTER_EVENT)


@dataclass(frozen=True)
class EventDecl:
    """One declared event type, with what the closed lists say about it: whether it is on the admin
    event list (`ADMIN_EVENT_TYPES`; NOT the whole visibility, which `domain/event_visibility.py`
    decides, e.g. onboarding state is for admins too), whether it is an activity-feed row, and the
    NAME of its payload schema in `contracts/events.py` (None when that module has no model for
    it). A name only, so this package stays free of the server."""

    type: str
    in_admin_list: bool
    in_feed: bool
    payload: str | None = None
