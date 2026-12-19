"""CL-852 (S1): what a hook IS: its name, its failure policy and its arguments.

The policy follows the analysis (CL-844 §3, "Failure rules"). A spec is plain data, so the
generated docs of a later step can list every hook from `Registry.describe_api()`.

* `veto`: a mandatory guard or effect. Any exception from an implementation stops the call and
  reaches the caller unchanged; the caller's transaction rolls back.
* `isolate`: an optional transactional subscriber. One savepoint per implementation; on an
  exception the savepoint and the unit's in-memory bookkeeping are rolled back, the failure is
  recorded and the next implementation runs.
* `collect`: an optional read. An exception omits that implementation's result and marks the
  answer degraded; the others still answer.
* `deferred`: work that runs after commit (a durable worker, a later slice). It is declared here
  so it can be registered and observed; this dispatcher never executes it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import TypeVar

F = TypeVar("F", bound=Callable[..., object])


RESERVED_ARGS = frozenset(
    {"project_id", "spec_name", "feature_id", "self"}
)  # the names a call uses
# The ONE hook that took `feature_id` before it was reserved (`run_targeted` names the feature
# positionally, so a hook argument of that name could never collide, but a new one is not allowed):
RESERVED_EXCEPTIONS = {"on_state_changed": frozenset({"feature_id"})}


class Kind(StrEnum):
    VETO = "veto"
    ISOLATE = "isolate"
    COLLECT = "collect"
    DEFERRED = "deferred"


class Scope(StrEnum):
    PROJECT = "project"  # filtered by the project's effective features
    INSTALLATION = "installation"  # not about one project: every registered feature takes part


class Mode(StrEnum):
    OBSERVE = "observe"  # resolve, order, filter and record; call nothing (the default)
    EXECUTE = "execute"


class Priority(IntEnum):
    """`tryfirst` before normal before `trylast`, inside one phase and feature rank."""

    TRYFIRST = -1
    NORMAL = 0
    TRYLAST = 1


@dataclass(frozen=True)
class HookSpec:
    """One hook. `args` are the keyword names a call passes; an implementation may take any
    subset of them. `result` is the type an implementation may return (None is always "no
    opinion"); `firstresult` stops at the first non-None result."""

    name: str
    kind: Kind
    args: tuple[str, ...] = ()
    result: type | None = None
    firstresult: bool = False
    scope: Scope = Scope.PROJECT
    doc: str = ""
    # S6: called in the REVERSE of the dispatch order (dependents before what they need), as
    # shutdown wants. A reverse hook takes no phase and no wrapper (the registry refuses both), so
    # the order is exactly the feature rank, highest first.
    reverse: bool = False
    # S7, the boot check: WHERE the server calls this hook (a dotted path to the function, below
    # `crewhub_loops`; an OBSERVING site counts, nothing need execute it yet), or
    # `declared_only=True` when no call site exists yet. A spec with neither,
    # or with both, stops the start (`registry.check_pending`): no hook is declared and forgotten.
    caller: str = ""
    declared_only: bool = False

    def __post_init__(self) -> None:
        # a string where an enum belongs is read through the enum (an unknown word is an error),
        # never compared by identity with the string later
        object.__setattr__(self, "kind", Kind(self.kind))
        object.__setattr__(self, "scope", Scope(self.scope))
        if not self.name or self.name != self.name.strip():
            raise ValueError("a hook has a name")
        reserved = set(self.args) & (
            RESERVED_ARGS - RESERVED_EXCEPTIONS.get(self.name, frozenset())
        )
        if reserved:
            raise ValueError(f"hook {self.name}: {sorted(reserved)} are names of the call")
        if len(set(self.args)) != len(self.args):
            raise ValueError(f"hook {self.name}: an argument is named twice")
        if self.firstresult and self.kind is not Kind.VETO and self.kind is not Kind.COLLECT:
            raise ValueError(f"hook {self.name}: firstresult is for veto and collect hooks")


@dataclass(frozen=True)
class ImplMark:
    """What `hookimpl` stores on a function: the hook it implements and its place in the order."""

    spec: str
    priority: Priority = Priority.NORMAL
    phase: int = 0  # an explicit group: lower runs first, before feature rank and priority
    wrapper: bool = False


MARK = "__chl_hookimpl__"


def hookimpl(
    spec: str, *, priority: Priority = Priority.NORMAL, phase: int = 0, wrapper: bool = False
) -> Callable[[F], F]:
    """Mark a function as an implementation of the hook `spec`. A wrapper is a generator with ONE
    `yield` around the call; only a core-owned registration may hold one."""

    def mark(fn: F) -> F:
        setattr(fn, MARK, ImplMark(spec, priority, phase, wrapper))
        return fn

    return mark


def spec_key(mark: object) -> str | None:
    """The hook name a mark asks for, EXACTLY as the registry looks it up (`Registry._impl`): the
    spec when it is a `str` (a `str`-enum member too: it equals and hashes as its text), else
    `None`. Whoever must recognise a hook by name uses this, so a name cannot be spelled so that
    one reader sees it and the other does not."""
    spec = getattr(mark, "spec", None)
    return spec if isinstance(spec, str) else None
