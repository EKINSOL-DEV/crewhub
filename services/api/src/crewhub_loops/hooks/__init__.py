"""CL-852 (S1): the typed hook dispatcher of SDK 2, modelled on pluggy and our own.

THE THREAT MODEL: honest mistakes by our own builders and by plugin authors, not hostile code. A
check here must catch the mistake a builder would really make; it need not survive deliberate
evasion (calling `importlib` with a string, say, is out of scope).

A pure package: it imports nothing of `api`, `domain` or `plugins` (a test reads the imports), and
nothing outside it calls it yet (a test reads that too). Later slices wire it in: registration
(S2), per-project enablement from the feature state store (S3), commands (S4), events (S5), jobs
(S6). Every hook starts in `observe` mode: it records who would be called and calls nobody.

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
