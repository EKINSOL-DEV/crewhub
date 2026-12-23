"""Intake as a plugin of our own (CL-856): its declaration, its check, and how the start binds it.

Core holds the code. The folder `plugins/intake` brings the storage only (`intake_guard`), so no
file there can register anything. Bound means installed and OFF: a project uses it only after an
admin approved the declaration on this channel, the owner allowed its check, and an admin switched
it on there."""

from types import ModuleType
from typing import TYPE_CHECKING, Final

from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain.tx import verified_storage
from crewhub_loops.plugins import intake_guard

if TYPE_CHECKING:
    from collections.abc import Callable

    from crewhub_loops.domain.plugin_intake_host import IntakeHost
    from crewhub_loops.domain.plugin_permissions import Change
    from crewhub_loops.plugins.hook_context import Sdk2Context
    from crewhub_loops.plugins.loader import PluginRegistry

HOST: Final = "intake_host"
CHECK: Final = "validate"
# What Intake may change, and for the board also where
OPERATIONS: Final[tuple[tuple[str, str | None], ...]] = (
    ("intake.submit", None),
    ("intake.read_own", None),
    ("intake.reply", None),
    ("intake.ask", None),
    ("intake.note", None),
    ("intake.reclassify", None),
    ("intake.sensitive_review", None),
    ("intake.admit", "backlog"),
    ("intake.admit", "planned"),
    ("intake.decline", None),
    ("intake.requester_view", None),
)
MANIFEST: Final = PluginManifest.model_validate(
    {
        "id": intake_guard.ID,
        "title": "Intake",
        "sdk": 2,
        "version": "0.1.0",
        "requires": {"hooks": ">=2.6.0 <3.0.0"},
        "access": {
            "permissions": [
                {
                    "action": action,
                    **({"status": status} if status else {}),
                    "guards": [CHECK],
                    "required": [CHECK],
                }
                for action, status in OPERATIONS
            ]
        },
    }
)


def validate(change: "Change") -> bool:
    """The last lock on a change: exactly an operation of the declaration, by Intake itself. The
    limits on the classes are core's (`domain/intake_service.py`), inside the same write."""
    return (
        change.plugin_id == intake_guard.ID
        and bool(change.project_id)
        and (change.action, change.status) in OPERATIONS
    )


def bind(
    state: AppState,
    registry: "PluginRegistry",
    load: "Callable[[PluginManifest, ModuleType], Sdk2Context]",
    mount: "Callable[[Sdk2Context], None]",
) -> None:
    """After the storage was verified at this start; without that nothing of Intake is installed.
    `load` and `mount` are the loader's own, as for every plugin."""
    from crewhub_loops.domain.plugin_intake_host import IntakeHost
    from crewhub_loops.plugins import bundled
    from crewhub_loops.plugins.loader import Installed

    state.services.pop(HOST, None)
    if intake_guard.ID not in verified_storage(state.db):
        return
    module = ModuleType("crewhub_intake")
    module.__dict__["register"] = lambda ctx: ctx.hooks.guard(CHECK, validate)
    context = load(MANIFEST, module)
    item = Installed(MANIFEST, bundled.program_plugins_dir() / intake_guard.ID, version_applied=1)
    registry.installed[MANIFEST.id] = item
    mount(context)
    # The one context core lets veto, and its check runs in the bounded worker of CL-921
    item.guard_owner = context
    item.guard_dispatch = lambda check, change: check(change)
    state.services[HOST] = IntakeHost(state, context)


def current_host(state: AppState) -> "IntakeHost | None":
    host: IntakeHost | None = state.services.get(HOST)
    return host
