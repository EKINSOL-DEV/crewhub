"""Background fetch of link titles and states (PLAN §4).

Rules: each plugin talks to its own fixed https `api_host` only, `follow_redirects=False`,
responses capped at 256 KiB, `fetch_timeout_seconds` per attempt, retries only for 5xx, timeouts
and network errors. A missing or empty secret file means no fetch and nothing stored (the chip
shows icon + ref). A failure stores a short `fetch_error` (never a response body or a secret) and
the chip still renders.
"""

import asyncio
import logging
from pathlib import Path

import httpx

from crewhub_loops.domain.common import clip, strip_control
from crewhub_loops.fault_record import outside
from crewhub_loops.links.base import FetchError, LinkPlugin, Resolved
from crewhub_loops.links.registry import Registry

logger = logging.getLogger(__name__)

MAX_TITLE = 300
MAX_STATUS = 64


def read_secret(secrets_dir: Path, name: str) -> str | None:
    """The stripped content of a secret file; None when missing, unreadable or empty."""
    try:
        value = (secrets_dir / name).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value or None


def _clean(resolved: Resolved | None) -> Resolved | None:
    """Remote text is untrusted: no control characters, bounded length."""
    if resolved is None:
        return None
    title = (
        None if resolved.title is None else clip(strip_control(resolved.title).strip(), MAX_TITLE)
    )
    status = (
        None
        if resolved.status is None
        else clip(strip_control(resolved.status).strip(), MAX_STATUS)
    )
    return Resolved(title=title or None, status=status or None)


class Outcome:
    """What one fetch produced: nothing to store (`skipped`), a result, or an error text."""

    __slots__ = ("error", "resolved", "skipped")

    def __init__(
        self, *, skipped: bool = False, resolved: Resolved | None = None, error: str | None = None
    ) -> None:
        self.skipped = skipped
        self.resolved = resolved
        self.error = error


class Fetcher:
    def __init__(
        self,
        registry: Registry,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.registry = registry
        self.transport = transport

    @staticmethod
    def _guard(request: httpx.Request, api_host: str) -> None:
        url = request.url
        if url.scheme != "https" or url.userinfo or url.port is not None or url.host != api_host:
            raise FetchError("foreign host refused")

    @staticmethod
    async def _refuse_redirect(response: httpx.Response) -> None:
        if response.is_redirect:
            raise FetchError("redirect refused")

    def _client(self, plugin: LinkPlugin, registry: Registry | None = None) -> httpx.AsyncClient:
        api_host = plugin.api_host or ""

        async def guard(request: httpx.Request) -> None:
            self._guard(request, api_host)

        outside()
        return httpx.AsyncClient(
            transport=self.transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout((registry or self.registry).cfg.fetch_timeout_seconds),
            event_hooks={"request": [guard], "response": [self._refuse_redirect]},
        )

    async def fetch(self, type_id: str, ref: str) -> Outcome:
        # One registry for the whole fetch: a refresh that swaps it (a new project key) lets this
        # fetch finish on the old one.
        registry = self.registry
        plugin = registry.plugins.get(type_id)
        if plugin is None or not plugin.fetchable:
            return Outcome(skipped=True)
        secret = None
        if plugin.secret_name is not None:
            secret = read_secret(registry.cfg.secrets_dir, plugin.secret_name)
            if secret is None:  # graceful degradation: no key, no fetch, no error
                return Outcome(skipped=True)
        attempts = 1 + max(0, registry.cfg.fetch_retries)
        deadline = registry.cfg.fetch_timeout_seconds
        error = "fetch failed"
        async with self._client(plugin, registry) as http:
            for attempt in range(attempts):
                retry = False
                try:
                    async with asyncio.timeout(deadline):
                        return Outcome(resolved=_clean(await plugin.fetch(ref, http, secret)))
                except FetchError as exc:
                    error, retry = str(exc) or error, exc.retryable
                except (TimeoutError, httpx.TimeoutException):
                    error, retry = "timeout", True
                except httpx.HTTPError as exc:
                    error, retry = f"network error ({type(exc).__name__})", True
                if not retry:
                    break
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.2)
        # CL-450: INFO, which the desktop app never writes (a test pins the root level at
        # WARNING), and the same text is stored as `fetch_error` for the person to see: a feature
        logger.info("link fetch failed type=%s ref=%s error=%s", type_id, ref, error)
        return Outcome(error=error[:200])
