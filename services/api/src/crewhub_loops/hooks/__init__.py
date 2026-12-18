"""CL-852 (S1): the typed hook dispatcher of SDK 2, modelled on pluggy and our own.

A pure package: it imports nothing of `api`, `domain` or `plugins` (a test reads the imports), and
nothing outside it calls it yet (a test reads that too). Later slices wire it in: registration
(S2), per-project enablement from the feature state store (S3), commands (S4), events (S5), jobs
(S6). Every hook starts in `observe` mode: it records who would be called and calls nobody.
"""

from crewhub_loops.hooks.dispatch import Dispatcher, Failure, Outcome, Session, WorkUnit
from crewhub_loops.hooks.errors import HookError, HookRegistrationError, Refusal, classify
from crewhub_loops.hooks.observe import FailureRecord, Observation
from crewhub_loops.hooks.registry import Registration, Registry
from crewhub_loops.hooks.spec import HookSpec, Kind, Mode, Priority, Scope, hookimpl

__all__ = [
    "Dispatcher",
    "Failure",
    "FailureRecord",
    "HookError",
    "HookRegistrationError",
    "HookSpec",
    "Kind",
    "Mode",
    "Observation",
    "Outcome",
    "Priority",
    "Refusal",
    "Registration",
    "Registry",
    "Scope",
    "Session",
    "WorkUnit",
    "classify",
    "hookimpl",
]
