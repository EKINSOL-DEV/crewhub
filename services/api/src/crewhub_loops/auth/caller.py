"""CL-853: the caller of the running request, with its key. For whoever has only an actor's id.

It can only make a caller LESS than its account: an agent that came in with its admin key is that
key, and holds no role. Without a request (a job of the server) there is none, and the account
itself is judged."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from crewhub_loops.auth.deps import Principal

current: ContextVar[Principal | None] = ContextVar("caller", default=None)


@dataclass
class Seen:
    """What the running request did, so that its end can tell a write that asked no role. Per
    transaction: a second one that forgot is not hidden by a first one that asked."""

    wrote: bool = False
    forgot: bool = False


seen: ContextVar[Seen | None] = ContextVar("seen", default=None)


def by_admin_key(actor_id: str) -> bool:
    who = current.get()
    return who is not None and who.id == actor_id and who.key_scope == "admin"
