"""CL-852 (S1): the typed hook dispatcher of SDK 2, modelled on pluggy and our own.

THE THREAT MODEL: honest mistakes by our own builders and by plugin authors, not hostile code. A
check here must catch the mistake a builder would really make; it need not survive deliberate
evasion (calling `importlib` with a string, say, is out of scope).

A pure package: it imports nothing of `api`, `domain` or `plugins` (a test reads the imports).
Only the plugin loader calls it (a test reads that too, and names the files): it registers what
plugins contribute and builds the live registry (S2). Later slices wire in per-project enablement
(S3), commands (S4), events (S5) and jobs (S6). Every hook starts in `observe` mode: it records who
would be called and calls nobody; no request path dispatches a hook yet.

The registry also holds the inventory of what features mount and run (their routes and jobs);
`NOT_HOOKS` names what is NOT dispatched (a route is called by the web framework).

The interface is what is exported here. The rest (`HookError`, `Failure`, `Outcome`, `Session`,
`Context`, `Table`, ...) is importable from its own module.
"""

from crewhub_loops.hooks.dispatch import Dispatcher
from crewhub_loops.hooks.errors import Refusal
from crewhub_loops.hooks.observe import Observation
from crewhub_loops.hooks.registry import Registration, Registry
from crewhub_loops.hooks.spec import HookSpec, Kind, Mode, Priority, Scope, hookimpl

__all__ = [
    "Dispatcher",
    "HookSpec",
    "Kind",
    "Mode",
    "Observation",
    "Priority",
    "Refusal",
    "Registration",
    "Registry",
    "Scope",
    "hookimpl",
]
