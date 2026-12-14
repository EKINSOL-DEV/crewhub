"""crewhub-loops tickets by key (`AP-12`); resolved against the local DB, no network."""

import re

import anyio.to_thread
import httpx

from crewhub_loops.links.base import (
    BasePlugin,
    FetchError,
    LinkType,
    Resolved,
    TicketLookup,
)
from crewhub_loops.links.config import LinksConfig


class TicketPlugin(BasePlugin):
    def __init__(self, cfg: LinksConfig) -> None:
        prefixes = "|".join(re.escape(p) for p in cfg.ticket_prefixes)
        # No project key yet: a pattern that matches nothing (an empty one would match "-5").
        self.type = LinkType(
            id="ticket",
            label="Ticket",
            icon="ticket",
            pattern=rf"\b(?:{prefixes})-\d+(?:\.\d{{1,3}})?\b" if prefixes else r"(?!)",
            flags="",
            chip="{ref} · {title}",
            priority=40,
        )
        # Wired by `links.service.setup`; without it the ticket chip just shows its key.
        self.lookup: TicketLookup | None = None

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        ref = m.group(0).upper()
        return ref, f"/t/{ref}"

    async def fetch(self, ref: str, http: httpx.AsyncClient, secret: str | None) -> Resolved | None:
        if self.lookup is None:
            return None
        found = await anyio.to_thread.run_sync(self.lookup, ref)
        if found is None:
            raise FetchError("ticket not found")
        return found


PLUGIN = TicketPlugin
