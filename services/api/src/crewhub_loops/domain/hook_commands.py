"""CL-852 (S4): the core's wrappers of the closed command table (`hooks/commands.py` holds the names
and the declaration; a test holds the two lists equal), and `TxContext`, the unit of work a
write transaction offers the dispatcher.

Each wrapper runs in the caller's transaction (`call.tx`, inside a savepoint), for the project the
session named (`call.project_id`) and as the caller's actor (`call.actor`), and calls the function
the core already has, so that function's own refusals stand. A wrapper that writes holds the actor
to what the normal route holds it to: a key that only reads writes nothing, and an agent is held to
the write boundary the comment route uses. A wrapper takes no actor, no SQL and no connection as an
input.

Nothing here imports the hooks package: the table is handed to the `Dispatcher` once."""

import re
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import write_boundary
from crewhub_loops.auth.deps import key_scope_refusal
from crewhub_loops.domain import audit, comments, host_tasks, plugin_permissions, role_asks
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx

_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


def _may_write(call: Any) -> None:
    """A key that only reads writes nothing, whatever it asks for (the route says the same)."""
    actor = call.actor
    if actor.reader or actor.viewer or actor.builder_reader:
        raise ApiError("forbidden", "This key can only read")


def _bounded(pattern: re.Pattern[str], field: str, value: object) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ApiError("validation_error", f"{field} is a short plain identifier")
    return value


def comment_create(call: Any, *, ref: str, text: str) -> Any:
    """What `ctx.comment` does, as the command's actor, inside the caller's transaction, on a
    ticket of THIS project only, under the comment route's write boundary."""
    _may_write(call)
    ticket = get_ticket(call.tx, ref)
    if str(ticket["project_id"]) != call.project_id:
        raise ApiError("not_found", "Ticket not found")
    if plugin_permissions.reviewed_before(call.tx, call.project_id, call.feature_id):
        raise ApiError("forbidden", "Prior project access prevents unscoped comments")
    # the key's scope, by the one function the route's dependency uses (probe, admin, lane-watch)
    key_scope_refusal(call.actor, "POST", f"/api/tickets/{ticket['key']}/comments")
    write_boundary.enforce_comment_write(call.tx, call.actor, ticket, call.owner_user_id)
    body, body_text = comments.plugin_text_envelope(text)
    role_asks.ask(
        call.tx, call.actor.id, "comment.create", call.project_id, on=("ticket", str(ticket["id"]))
    )
    return comments.create_comment_in_tx(
        call.tx,
        ref,
        timestamp_action="comment.create",
        actor_id=call.actor.id,
        body=body,
        body_text=body_text,
    )


def host_task_ask(call: Any, *, task: str, values: dict[str, str]) -> dict[str, Any]:
    """What `ctx.host_task` does, by the same function (`host_tasks.plugin_ask_host`): the
    refusals of both are one rule. The plugin ID is the feature ID (`hook_load`)."""
    _may_write(call)
    host = host_tasks.plugin_ask_host(
        call.tx,
        plugin=call.feature_id,
        declared=call.host_tasks,
        task=task,
        is_human=call.actor.is_human,
        host=None,
    )
    return host_tasks.ask_tx(
        call.tx,
        plugin=call.feature_id,
        task=task,
        values=values,
        host_id=host,
        asked_by=call.actor.id,
    )


def audit_record(call: Any, *, target_id: str, outcome: str, command: str) -> int:
    """One audit entry by the actor, naming the feature and a short command word. Every free
    value is a bounded identifier: this log is append-only, so no text or structure goes in."""
    _may_write(call)
    # the same rule as a comment: after a review this plugin acts here only by its approved access
    if plugin_permissions.reviewed_before(call.tx, call.project_id, call.feature_id):
        raise ApiError("forbidden", "Prior project access prevents unscoped audit entries")
    return audit.record(
        call.tx,
        actor_id=call.actor.id,
        action="plugins.feature.command",
        target_id=_bounded(_ID, "target_id", target_id),
        outcome=_bounded(_SLUG, "outcome", outcome),
        evidence={"feature": call.feature_id, "command": _bounded(_SLUG, "command", command)},
    )


COMMANDS: MappingProxyType[str, Callable[..., Any]] = MappingProxyType(
    {
        "comment.create": comment_create,
        "host_task.ask": host_task_ask,
        "audit.record": audit_record,
    }
)


@dataclass(frozen=True)
class _Scope:
    tx: Tx
    owner_user_id: str | None


class TxContext:
    """The unit of work of a write transaction: what the dispatcher's `Context` asks, and the
    savepoint a command runs in. `enabled`: the effective features read on THIS transaction;
    `owner_of`: reads the install's owner when a command writes (the write boundary needs it).
    """

    def __init__(
        self,
        tx: Tx,
        enabled: Callable[[str], Collection[str]],
        owner_of: Callable[[], str | None],
    ) -> None:
        self._tx = tx
        self._enabled = enabled
        self._owner_of = owner_of  # read per write, never kept (the desktop app's owner changes)

    @property
    def alive(self) -> bool:
        """False once the transaction is over (committed or rolled back)."""
        return not self._tx.ended

    def enabled(self, project_id: str) -> Collection[str]:
        return self._enabled(project_id)

    def isolated(self) -> Any:
        return self._tx.savepoint()

    @contextmanager
    def write(self) -> Iterator[_Scope]:
        with self._tx.savepoint():
            yield _Scope(self._tx, self._owner_of())
