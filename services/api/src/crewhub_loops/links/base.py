"""Link plugin contract (PLAN §4): a type description, `canonical()` and an optional `fetch()`."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol
from urllib.parse import SplitResult, urlsplit

import httpx


@dataclass(frozen=True)
class LinkType:
    """Served by `GET /api/links/types`; the web compiles `pattern` and `flags` itself."""

    id: str  # "linear"
    label: str  # "Linear issue" (fallback; the i18n key link.type.<id> wins)
    icon: str  # kit icon name: "linear" | "doc" | "pr" | "ticket" | "link"
    pattern: str  # regex in the common subset of Python re and JS (no lookbehind, no named groups)
    flags: str  # "i" or ""
    chip: str  # "{ref} · {title}"
    priority: int  # detection tie-break at the same start (higher wins), url = 0


@dataclass(frozen=True)
class Resolved:
    title: str | None
    status: str | None = None


MAX_RESPONSE_BYTES = 256 * 1024


class FetchError(Exception):
    """A failed fetch. `str(exc)` is stored as `fetch_error`: keep it short, never a secret.

    `retryable` is for transient failures (5xx); timeouts and network errors are always retried.
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class LinkPlugin(Protocol):
    type: LinkType
    # Host of the links this plugin recognises (None = any).
    host: ClassVar[str | None]
    # The only host `fetch` may talk to (None = never fetches).
    api_host: ClassVar[str | None]
    # Secret file name inside the secrets dir (None = no secret needed).
    secret_name: ClassVar[str | None]
    # False = `fetch` is never called (plain URLs).
    fetchable: ClassVar[bool]

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        """`(ref, url)` for a pattern match, or None = reject (it is not detected)."""

    def from_ref(self, ref: str) -> tuple[str, str] | None:
        """`(ref, url)` for an explicit `{type, ref}` add, or None = reject."""

    async def fetch(self, ref: str, http: httpx.AsyncClient, secret: str | None) -> Resolved | None:
        """Title and status from the service; None = nothing to show. FetchError on failure."""


# `ticket` resolves against the local DB: the integration wires `lookup` in `service.setup`.
TicketLookup = Callable[[str], Resolved | None]


def parse_https(url: str, host: str) -> SplitResult | None:
    """Structural check for a fetchable type: https, exact host, no userinfo, no port."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or "@" in parts.netloc or port is not None:
        return None
    if (parts.hostname or "").lower() != host or parts.username or parts.password:
        return None
    return parts


def compile_type(t: LinkType) -> re.Pattern[str]:
    """Python compile of the shared pattern. ASCII, like JS `\\w`/`\\d`/`\\b`."""
    return re.compile(t.pattern, re.ASCII | (re.IGNORECASE if "i" in t.flags else 0))


class BasePlugin:
    """Defaults: never fetches; an explicit ref is accepted when the pattern matches all of it."""

    type: LinkType
    host: ClassVar[str | None] = None
    api_host: ClassVar[str | None] = None
    secret_name: ClassVar[str | None] = None
    fetchable: ClassVar[bool] = True

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        raise NotImplementedError

    def from_ref(self, ref: str) -> tuple[str, str] | None:
        m = compile_type(self.type).fullmatch(ref.strip())
        return None if m is None else self.canonical(m)

    async def fetch(self, ref: str, http: httpx.AsyncClient, secret: str | None) -> Resolved | None:
        return None


async def request_json(
    http: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: object = None,
) -> Any:
    """One request; the body is streamed and aborted past `MAX_RESPONSE_BYTES`.

    Raises FetchError: non-200 (`http <n>`, retryable on 5xx), oversized body, bad JSON.
    """
    request = http.build_request(method, url, headers=headers, json=json_body)
    response = await http.send(request, stream=True)
    try:
        if response.status_code != 200:
            raise FetchError(f"http {response.status_code}", retryable=response.status_code >= 500)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_RESPONSE_BYTES:
                raise FetchError("response too large")
    finally:
        await response.aclose()
    try:
        return json.loads(body)
    except ValueError:
        raise FetchError("bad response") from None
