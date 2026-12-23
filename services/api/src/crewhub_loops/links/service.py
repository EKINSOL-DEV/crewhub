"""Ticket links: the API T5's routers call (PLAN §2 "Comments and links", §4).

    from crewhub_loops.links import service as links

    svc = links.get_service(state)            # `links.setup(state)` in the lifespan
    link = svc.add(ticket_ref, principal.id, target)   # POST /tickets/{ref}/links -> 201 {link}
    background.add_task(svc.fetch_in_background, link.id)   # after the commit
    svc.remove(ticket_ref, link_id, principal.id)      # DELETE -> 204
    svc.list_for_ticket(ticket_id)            # LinkOut list

`add`/`remove` are thin: `resolve()` (registry) plus the domain `add_link`/`remove_link`, so
there is one error code (`conflict`) and one history/event payload. `ticket_ref` is a `tk_…` id
or a key.

Create path (`POST /api/tickets` with `links`, `api/routers/tickets.py` + `api/link_input.py`):
every match of a `{text}` (`svc.detect`) and each `{type, ref}` (`svc.try_resolve`) is resolved
before the transaction, deduplicated and skipped when it does not resolve (a ticket is never
refused because of a pasted reference); they are inserted inside `create_ticket`'s `extra` hook
and fetched after the commit:

    def extra(tx, ticket):
        for t in targets:
            link = add_link_tx(tx, ticket, actor_id=..., type_=t.type, link_ref=t.ref, url=t.url)
            link_ids.append(link["id"])
    ...create_ticket(..., extra=extra)
    for link_id in link_ids:
        background.add_task(svc.fetch_in_background, link_id)

Opening a ticket schedules `svc.refresh_stale_in_background(ticket_id)`.
"""

import asyncio
import hashlib
import logging
import sqlite3
import threading
import time
from datetime import timedelta

import httpx

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.common import PrincipalRef
from crewhub_loops.contracts.links import LinkOut, LinkTypeOut
from crewhub_loops.contracts.richtext import LinkTarget
from crewhub_loops.domain import links as domain_links
from crewhub_loops.domain import role_asks
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.links.base import LinkType, Resolved
from crewhub_loops.links.config import LinksConfig, load_config
from crewhub_loops.links.fetcher import Fetcher
from crewhub_loops.links.plugins.ticket import TicketPlugin
from crewhub_loops.links.registry import Match, Registry, Target
from crewhub_loops.shutdown import WorkersClosedError
from crewhub_loops.timeutil import now_iso, parse_iso, utcnow

logger = logging.getLogger(__name__)

SERVICE_KEY = "links"
MAX_TEXT = 20_000
MAX_REF = 2048
REFRESH_COOLDOWN = 30.0  # seconds between manual refreshes of one link
SYSTEM = "system"  # actor of events the server itself causes (background fetches)

_SELECT = (
    "SELECT l.*, p.kind AS added_by_kind, p.display_name AS added_by_name"
    " FROM links l JOIN principals p ON p.id = l.added_by"
)


def link_out(row: sqlite3.Row) -> LinkOut:
    return LinkOut(
        id=row["id"],
        ticket_id=row["ticket_id"],
        type=row["type"],
        ref=row["ref"],
        url=row["url"],
        title=row["title"],
        status=row["status"],
        fetched_at=row["fetched_at"],
        fetch_error=row["fetch_error"],
        added_by=PrincipalRef(
            id=row["added_by"], kind=row["added_by_kind"], display_name=row["added_by_name"]
        ),
        created_at=row["created_at"],
    )


class LinksService:
    def __init__(self, state: AppState, cfg: LinksConfig, fetcher: Fetcher) -> None:
        self.state = state
        self.fetcher = fetcher
        # The config and the registry built from it are ONE object, replaced whole: a reader that
        # takes `cfg` and then `registry` never sees the new one and the old one together.
        self._snapshot = (cfg, fetcher.registry)
        self._tasks: set[asyncio.Task[None]] = set()
        self._inflight: dict[str, asyncio.Future[None]] = {}
        self._last_refresh: dict[str, float] = {}
        self._refresh_lock = threading.Lock()
        # SQLite's data_version when the key set was last brought up to date; only ever set after
        # that succeeded (see `refresh_ticket_prefixes`), so a failed refresh is tried again.
        self.data_version = -1

    @property
    def cfg(self) -> LinksConfig:
        return self._snapshot[0]

    @property
    def registry(self) -> Registry:
        return self._snapshot[1]

    def _bind_ticket_lookup(self, registry: Registry) -> None:
        ticket = registry.plugins.get("ticket")
        if isinstance(ticket, TicketPlugin):
            ticket.lookup = self._lookup_ticket

    def refresh_ticket_prefixes(self, seen_version: int | None = None) -> None:
        """Bring the ticket-link prefixes up to date with the project keys (called after a commit
        that made or renamed one, and by `get_service` when another process committed).

        Everything happens under one lock: the keys are read, a complete new registry is built
        (a fresh `TicketPlugin` with the new pattern, its ticket lookup bound) and only then
        published, in one assignment, together with its config; the fetcher's registry follows. A
        fetch that is running keeps the registry it started with. Two refreshes at once take
        turns, so the last to read is last to publish.

        `seen_version` is the database's `data_version` read BEFORE the keys: it is recorded only
        after the registry is published (a failure leaves it alone and the next call tries again),
        and a caller that finds it already recorded, because another thread got there first, does
        nothing."""
        with self._refresh_lock:
            if seen_version is not None and seen_version == self.data_version:
                return
            cfg = self.cfg.with_ticket_prefixes(_project_keys(self.state))
            if cfg.ticket_prefixes != self.cfg.ticket_prefixes:
                registry = Registry(cfg)
                self._bind_ticket_lookup(registry)
                self.fetcher.registry = registry
                self._snapshot = (cfg, registry)
            if seen_version is not None:
                self.data_version = seen_version

    def types_version(self) -> str:
        """Let browsers detect changes to the project keys or Outline host."""
        cfg = self.cfg
        joined = ",".join(sorted(cfg.ticket_prefixes)) + "|" + (cfg.outline_host or "")
        return hashlib.sha256(joined.encode()).hexdigest()[:12]

    # -- types and detection ---------------------------------------------------------------------

    def types(self) -> list[LinkTypeOut]:
        return [_type_out(t) for t in self.registry.types]

    def detect(self, text: str) -> list[Match]:
        if len(text) > MAX_TEXT:
            raise ApiError("validation_error", f"text is limited to {MAX_TEXT} characters")
        return self.registry.detect(text)

    def resolve(self, target: LinkTarget) -> Target:
        """`{text}` or `{type, ref}` to a canonical target; ApiError `no_link_type` if none."""
        if len(target.text or "") > MAX_TEXT or len(target.ref or "") > MAX_REF:
            raise ApiError("validation_error", "The link is too long")
        if target.text is not None:
            found = self.registry.resolve_text(target.text)
        else:
            assert target.type is not None and target.ref is not None
            found = self.registry.resolve_ref(target.type, target.ref)
        if found is None:
            raise ApiError("no_link_type", "No link type recognises that text")
        return found

    def try_resolve(self, target: LinkTarget) -> Target | None:
        """`resolve()` that returns None instead of raising (ticket create skips such targets)."""
        try:
            return self.resolve(target)
        except ApiError:
            return None

    # -- ticket links ----------------------------------------------------------------------------

    def add(self, ticket_ref: str, actor_id: str, target: LinkTarget) -> LinkOut:
        """`resolve(target)` then the domain `add_link` (one transaction, history, event).

        ApiError: `no_link_type` 400, `not_found` 404 (ticket), `conflict` 409 (already there).
        """
        found = self.resolve(target)
        row = domain_links.add_link(
            self.state.db,
            self.state.bus,
            ticket_ref,
            actor_id=actor_id,
            type_=found.type,
            link_ref=found.ref,
            url=found.url,
        )
        return self.get(str(row["id"]))

    def remove(self, ticket_ref: str, link_id: str, actor_id: str) -> None:
        """The domain `remove_link`; ApiError `not_found` for an unknown ticket or link."""
        domain_links.remove_link(
            self.state.db, self.state.bus, ticket_ref, link_id, actor_id=actor_id
        )

    def get(self, link_id: str) -> LinkOut:
        row = self.state.db.query_one(f"{_SELECT} WHERE l.id = ?", (link_id,))
        if row is None:
            raise ApiError("not_found", "Link not found")
        return link_out(row)

    def list_for_ticket(self, ticket_id: str) -> list[LinkOut]:
        rows = self.state.db.query(
            f"{_SELECT} WHERE l.ticket_id = ? ORDER BY l.created_at, l.id", (ticket_id,)
        )
        return [link_out(r) for r in rows]

    # -- fetching --------------------------------------------------------------------------------

    async def fetch(self, link_id: str) -> LinkOut:
        """Fetch title and state now and store the outcome; emits `link.updated` when it changed.

        No secret (or a type that never fetches): nothing is stored and no error is raised.
        """
        link = await self.state.db.workers.run_sync(self.get, link_id)
        outcome = await self.fetcher.fetch(link.type, link.ref)
        if outcome.skipped:
            return link
        if outcome.error is not None:
            await self.state.db.workers.run_sync(self._store, link, None, None, outcome.error)
        else:
            resolved = outcome.resolved or Resolved(title=None)
            await self.state.db.workers.run_sync(
                self._store, link, resolved.title, resolved.status, None
            )
        return await self.state.db.workers.run_sync(self.get, link_id)

    async def refresh(self, link_id: str) -> LinkOut:
        """`POST /api/links/{id}/refresh`: fetch now; ApiError `link_fetch_failed` (502) on failure.

        The failure is stored as `fetch_error` first, so the chip still renders. A link refreshed
        less than 30 s ago is returned as it is (no second request to the remote service).
        """
        now = time.monotonic()
        last = self._last_refresh.get(link_id)
        if last is not None and now - last < REFRESH_COOLDOWN:
            return await self.state.db.workers.run_sync(self.get, link_id)
        self._last_refresh[link_id] = now
        link = await self._fetch_once(link_id)
        if link.fetch_error is not None:
            raise ApiError("link_fetch_failed", "Could not fetch the link", link.fetch_error)
        return link

    async def _fetch_once(self, link_id: str) -> LinkOut:
        """`fetch`, but a second caller for the same link waits for the running fetch."""
        running = self._inflight.get(link_id)
        if running is None:
            future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._inflight[link_id] = future
            try:
                return await self.fetch(link_id)
            finally:
                del self._inflight[link_id]
                future.set_result(None)
        await asyncio.shield(running)
        return await self.state.db.workers.run_sync(self.get, link_id)

    def stale_ids(self, ticket_id: str) -> list[str]:
        """Links of the ticket never fetched or older than `stale_after_hours`."""
        cutoff = utcnow() - timedelta(hours=self.cfg.stale_after_hours)
        ids = []
        for link in self.list_for_ticket(ticket_id):
            plugin = self.registry.plugins.get(link.type)
            if plugin is None or not plugin.fetchable:
                continue
            if link.fetched_at is None or parse_iso(link.fetched_at) < cutoff:
                ids.append(link.id)
        return ids

    async def fetch_in_background(self, link_id: str) -> None:
        """For `BackgroundTasks`: never raises; concurrent calls for one link share one fetch."""
        try:
            await self._fetch_once(link_id)
        except (ApiError, WorkersClosedError):  # removed meanwhile, or shutdown won the race
            pass
        except Exception:
            logger.exception("link fetch crashed link=%s", link_id)

    async def refresh_stale_in_background(self, ticket_id: str) -> None:
        """Lazy refresh when a ticket is opened; never raises."""
        try:
            ids = await self.state.db.workers.run_sync(self.stale_ids, ticket_id)
        except WorkersClosedError:
            return
        await asyncio.gather(*(self.fetch_in_background(i) for i in ids))

    def kick(self, link_id: str) -> None:
        """Start `fetch_in_background` from inside the event loop when no BackgroundTasks exist."""
        task = asyncio.get_running_loop().create_task(self.fetch_in_background(link_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _lookup_ticket(self, key: str) -> Resolved | None:
        # TicketPlugin schedules this callback itself. Refuse late entry at the DB boundary.
        try:
            finish = self.state.db.workers.reserve()
        except WorkersClosedError:
            return None
        try:
            row = self.state.db.query_one("SELECT title, status FROM tickets WHERE key = ?", (key,))
        finally:
            finish()
        return None if row is None else Resolved(title=row["title"], status=row["status"])

    def _store(
        self, link: LinkOut, title: str | None, status: str | None, error: str | None
    ) -> None:
        """Write the outcome. An error keeps the old title and status; `changed` is decided
        against the row inside the transaction, so two racing fetches emit one event. Only on the
        link that was fetched: one that is gone since, or points elsewhere, is left alone."""
        with write_tx(self.state.db, self.state.bus) as tx:
            row = tx.query_one(
                "SELECT * FROM links WHERE id = ? AND type = ? AND ref = ?",
                (link.id, link.type, link.ref),
            )
            if row is None:
                return
            role_asks.asks_nothing(tx, "link title")
            if error is not None:
                title, status = row["title"], row["status"]
            changed = (title, status, error) != (row["title"], row["status"], row["fetch_error"])
            tx.execute(
                "UPDATE links SET title = ?, status = ?, fetch_error = ?, fetched_at = ?"
                " WHERE id = ?",
                (title, status, error, now_iso(), link.id),
            )
            if changed:
                tx.emit(
                    "link.updated",
                    actor_id=SYSTEM,
                    ticket_id=row["ticket_id"],
                    payload={"linkId": link.id, "type": row["type"], "ref": row["ref"]},
                )


def _type_out(t: LinkType) -> LinkTypeOut:
    return LinkTypeOut(
        id=t.id,
        label=t.label,
        icon=t.icon,
        pattern=t.pattern,
        flags=t.flags,
        chip=t.chip,
        priority=t.priority,
    )


def setup(
    state: AppState,
    *,
    cfg: LinksConfig | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LinksService:
    """Build the service and register it as `state.services["links"]`. Call from the lifespan.

    `cfg` and `transport` are for tests (a `MockTransport`); production passes neither.
    """
    cfg = cfg or load_config(state.settings.config_dir)
    seen = _data_version(state)  # before the keys: a commit in between shows on the next call
    # Ticket-key prefixes are the project keys in the DB (projects are seeded before this runs).
    cfg = cfg.with_ticket_prefixes(_project_keys(state))
    fetcher = Fetcher(Registry(cfg), transport=transport)
    svc = LinksService(state, cfg, fetcher)
    svc._bind_ticket_lookup(fetcher.registry)
    svc.data_version = seen  # built from the keys as of `seen`: nothing to catch up on
    state.services[SERVICE_KEY] = svc  # published last, complete
    return svc


def _project_keys(state: AppState) -> list[str]:
    """Every project key, archived projects included: a key is never reused and its tickets stay
    linkable."""
    return [str(r["key"]) for r in state.db.query("SELECT key FROM projects")]


def get_service(state: AppState) -> LinksService:
    """The service; built on first use (default config) if `setup(state)` was not called.

    It also follows the project keys another process changed (`crewhub-seed --import-missing`): the
    ticket-link prefixes come from the keys, so a new key would stay plain text until a restart."""
    svc = state.services.get(SERVICE_KEY)
    if not isinstance(svc, LinksService):
        return setup(state)
    return _following_the_keys(state, svc)


def _data_version(state: AppState) -> int:
    """SQLite's `data_version`: it changes when ANOTHER connection commits (this process's writes
    do not move it), so a change made by the CLI shows up here for the price of one PRAGMA."""
    row = state.db.query_one("PRAGMA data_version")
    return int(row[0]) if row is not None else 0


def _following_the_keys(state: AppState, svc: LinksService) -> LinksService:
    """Compare the project keys only when the database moved under us. The version is read first,
    and recorded by `refresh_ticket_prefixes` only once the new registry is in place."""
    seen = _data_version(state)
    if seen != svc.data_version:
        svc.refresh_ticket_prefixes(seen)
    return svc
