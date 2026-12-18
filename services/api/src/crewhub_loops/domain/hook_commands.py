"""CL-852 (S4): the core's wrappers of the closed command table (`hooks/commands.py` holds the names
and the declaration; a test holds the two lists equal). Each wrapper runs in the caller's
transaction (`call.tx`), as the caller's actor (`call.actor`), for the feature that declared the
command, and calls the function the core already has: that function's own refusals stand. A wrapper
takes no actor, no SQL and no connection as an input.

Nothing here imports the hooks package: the table is handed to `Dispatcher.commands`."""

from collections.abc import Callable
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import audit, comments, host_tasks
from crewhub_loops.domain.hosts import working_host
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.host_tasks import CORE_ONLY_TASKS, CORE_TASKS


def comment_create(call: Any, *, ref: str, text: str) -> Any:
    """What `ctx.comment` does, as the command's actor and inside the caller's transaction."""
    body, body_text = comments.plugin_text_envelope(text)
    return comments.create_comment_in_tx(
        call.tx, ref, actor_id=call.actor.id, body=body, body_text=body_text
    )


def host_task_ask(call: Any, *, task: str, values: dict[str, str]) -> dict[str, Any]:
    """What `ctx.host_task` does: only a task the feature declared AND the core's closed list
    knows, a person as the asker, THIS computer, at most one open task (the core's own rules)."""
    if task not in call.host_tasks or task not in CORE_TASKS or task in CORE_ONLY_TASKS:
        raise PluginError(
            f"feature {call.feature_id}: {task!r} is not a host task it declares",
            plugin=call.feature_id,
        )
    if not call.actor.is_human:
        raise ApiError("forbidden", "A person asks for a host task")
    host = working_host(call.tx)
    if host is None:
        raise ApiError("not_found", "No such host")
    return host_tasks.ask_tx(
        call.tx,
        plugin=call.feature_id,
        task=task,
        values=values,
        host_id=host,
        asked_by=call.actor.id,
    )


def audit_record(call: Any, *, target_id: str, outcome: str, what: str) -> int:
    """One audit entry, by the command's actor, naming the feature and what it did. The evidence
    keys are the audit registry's; its value check (no secret-like value) applies."""
    return audit.record(
        call.tx,
        actor_id=call.actor.id,
        action="plugins.feature.command",
        target_id=target_id,
        outcome=outcome,
        evidence={"feature": call.feature_id, "command": what},
    )


COMMANDS: dict[str, Callable[..., Any]] = {
    "comment.create": comment_create,
    "host_task.ask": host_task_ask,
    "audit.record": audit_record,
}
