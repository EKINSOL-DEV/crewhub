"""CL-852: the hooks an SDK 2 plugin can register today. `on_state_changed` is declared only (no
call site yet); `on_unload` runs at shutdown (`Dispatcher.unload`; the lifecycle port switches it
to execute) and the two event hooks of `hooks/events.py` are observed on every emitted event of a
project. Every hook starts in observe mode: nothing registered is called until it is switched."""

from crewhub_loops.hooks.events import EVENT_HOOKS
from crewhub_loops.hooks.spec import HookSpec, Kind, Scope

ON_STATE_CHANGED = HookSpec(
    "on_state_changed",
    Kind.ISOLATE,
    args=("feature_id", "enabled"),
    declared_only=True,
    doc="A feature was switched on or off for the project of the call.",
)
ON_UNLOAD = HookSpec(
    "on_unload",
    Kind.COLLECT,
    scope=Scope.INSTALLATION,
    reverse=True,
    caller="hooks.dispatch.Dispatcher.unload",
    doc="The server is stopping: release what the feature holds.",
)
SPECS = (ON_STATE_CHANGED, ON_UNLOAD, *EVENT_HOOKS)
