"""CL-852 (S4): what a feature may ask the core to DO. A closed table of named commands, and the
declaration of which of them a feature reaches.

A feature declares its commands when it registers (`Registration.commands`). Commands come from a
SESSION (`Session.commands(feature_id, actor, project_id)`), so they belong to ONE unit of work, ONE
project and ONE actor:

- a command the feature did not declare is refused; so is any use once the unit of work has ended
  (the session was closed), and any use for a project where the feature is not effective;
- a unit of work that cannot write (a reader) refuses up front;
- each command runs in a savepoint of the caller's transaction, so a refusal leaves nothing behind;
- a command takes only the inputs its wrapper names: never an actor, a connection or SQL.

Each command is a core-owned wrapper that runs for the project and as the principal the session
names, and calls the function the core already has (the comment function, the host task ask, the
audit record), so that function's own refusals stand. The table is handed to the dispatcher once,
at construction, and is read-only after that.

This package imports nothing of the server, so the wrappers live in `domain/hook_commands.py` (a
test holds the two name lists equal). Approving a plugin's permissions per channel, guards that
refuse in the write transaction and the admin's grants are step 9, not here.

THE THREAT MODEL is unchanged: honest mistakes, not hostile code."""

import inspect
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from crewhub_loops.hooks.errors import HookError

COMMAND_NAMES = frozenset({"comment.create", "host_task.ask", "audit.record"})


class CommandActor(Protocol):
    """The principal a command acts as: the caller's own (a real `Principal` fits), never a
    feature's choice. Read-only members."""

    @property
    def id(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def is_human(self) -> bool: ...

    @property
    def is_operator(self) -> bool: ...

    @property
    def reader(self) -> bool: ...

    @property
    def viewer(self) -> bool: ...

    @property
    def builder_reader(self) -> bool: ...


class WriteScope(Protocol):
    """What a unit of work hands a command: the transaction (inside a savepoint) and the owner's
    user id the write boundary reads."""

    @property
    def tx(self) -> Any: ...

    @property
    def owner_user_id(self) -> str | None: ...


class Unit(Protocol):
    """The session a `Commands` object lives in (`dispatch.Session`)."""

    @property
    def alive(self) -> bool: ...

    def effective(self, project_id: str) -> frozenset[str]: ...

    def write(self) -> AbstractContextManager[WriteScope]: ...


class CommandRefused(HookError):  # noqa: N818 - a refusal is a decision
    """A command the feature did not declare, one used after its unit of work ended or for a
    project where the feature is off, an input the command does not take, a unit that cannot write,
    or a table with no wrapper for it. Raised before anything is written."""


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
    project_id: str
    host_tasks: frozenset[str]
    owner_user_id: str | None


class Commands:
    """The commands ONE feature reaches in ONE unit of work, for ONE project, as ONE actor."""

    def __init__(
        self,
        feature_id: str,
        capabilities: Capabilities,
        table: Mapping[str, Callable[..., Any]],
        unit: Unit,
        actor: CommandActor,
        project_id: str,
    ) -> None:
        self._feature_id = feature_id
        self._capabilities = capabilities
        self._table = table  # the dispatcher's read-only table
        self._unit = unit
        self._actor = actor
        self._project_id = project_id

    def execute(self, name: str, /, **inputs: Any) -> Any:
        who = f"feature {self._feature_id}"
        if not self._unit.alive:
            raise CommandRefused(f"{who}: its unit of work has ended")
        if name not in COMMAND_NAMES or name not in self._capabilities.commands:
            raise CommandRefused(f"{who}: it did not declare {name!r}")
        if self._feature_id not in self._unit.effective(self._project_id):
            raise CommandRefused(f"{who}: it is not on for this project")
        wrapper = self._table.get(name)
        if wrapper is None:  # a declared name the core has no wrapper for: fail closed
            raise CommandRefused(f"the core has no command {name!r}")
        with self._unit.write() as scope:
            call = CommandCall(
                scope.tx,
                self._feature_id,
                self._actor,
                self._project_id,
                self._capabilities.host_tasks,
                scope.owner_user_id,
            )
            try:
                inspect.signature(wrapper).bind(call, **inputs)
            except TypeError:
                raise CommandRefused(f"command {name}: the inputs it takes are not these") from None
            return wrapper(call, **inputs)
