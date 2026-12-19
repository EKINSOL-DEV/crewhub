"""CL-852 (S2): the hooks an SDK 2 plugin can register today. Both are declared only: no call site
exists yet (a later slice wires each one, in observe mode first), so registering one is accepted
and nothing calls it."""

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
