"""CL-852 (S4): what a feature may ask the core to DO. A closed table of named commands, and the
declaration of which of them a feature reaches.

A feature declares its commands when it registers (`Registration.commands`). A call for a feature
reaches only those: any other name is refused, a feature that registered nothing reaches none, and
a command takes only the inputs its wrapper names (never an actor, a connection or SQL). Each
command is a core-owned wrapper that runs in the CALLER's transaction, for the project and the
principal the caller names; the wrapper calls the function the core already has (the comment
function, the host task ask, the audit record), so that function's own refusals stand.

This package imports nothing of the server, so the wrappers live in `domain/hook_commands.py`
(a test holds the two name lists equal) and are handed in as `table` by the caller. Approving a
plugin's permissions per channel, guards that refuse in the write transaction and the admin's grants
are step 9, not here.

THE THREAT MODEL is unchanged: honest mistakes, not hostile code."""

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from crewhub_loops.hooks.errors import HookError

COMMAND_NAMES = frozenset({"comment.create", "host_task.ask", "audit.record"})


class CommandActor(Protocol):
    """The principal a command acts as: the caller's, never a feature's choice."""

    id: str
    is_human: bool


class CommandRefused(HookError):  # noqa: N818 - a refusal is a decision
    """A command the feature did not declare, an input the command does not take, or a table with
    no wrapper for it. Raised before anything is written."""


@dataclass(frozen=True)
class Capabilities:
    """What one feature declared: its commands, and the host tasks `host_task.ask` may ask."""

    commands: frozenset[str] = frozenset()
    host_tasks: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CommandCall:
    """What a wrapper gets besides the inputs of the call."""

    tx: Any
    feature_id: str
    actor: CommandActor
    host_tasks: frozenset[str]


class Commands:
    """The commands ONE feature reaches in ONE unit of work, as ONE actor."""

    def __init__(
        self,
        feature_id: str,
        capabilities: Capabilities,
        table: Mapping[str, Callable[..., Any]],
        tx: Any,
        actor: CommandActor,
    ) -> None:
        self._feature_id = feature_id
        self._capabilities = capabilities
        self._table = table
        self._tx = tx
        self._actor = actor

    def execute(self, name: str, **inputs: Any) -> Any:
        if name not in self._capabilities.commands:
            raise CommandRefused(f"feature {self._feature_id}: it did not declare {name!r}")
        wrapper = self._table.get(name)
        if wrapper is None:  # a declared name the core has no wrapper for: fail closed
            raise CommandRefused(f"the core has no command {name!r}")
        call = CommandCall(self._tx, self._feature_id, self._actor, self._capabilities.host_tasks)
        try:
            inspect.signature(wrapper).bind(call, **inputs)
        except TypeError:
            raise CommandRefused(f"command {name}: the inputs it takes are not these") from None
        return wrapper(call, **inputs)
