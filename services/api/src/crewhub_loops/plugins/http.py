"""The outbound HTTP client of a plugin (CL-259 step 3): `ctx.http()`. A plugin may call only the
hosts it declares in plugin.json (`hosts`), as `links/fetcher.py` does for link types: https only,
an exact host name, no user info, no other port, no proxy from the environment, and every hop of a
redirect is checked again (a redirect to an undeclared host is refused before it is sent)."""

from collections.abc import Callable

import httpx

from crewhub_loops.fault_record import outside
from crewhub_loops.plugins.errors import PluginError

MAX_REDIRECTS = 3
TIMEOUT_S = 10.0


def refuse_foreign(
    request: httpx.Request,
    hosts: frozenset[str],
    plugin_id: str,
    refusal: Callable[[str], PluginError] = PluginError,
) -> None:
    url = request.url
    if (
        url.scheme != "https"
        or url.userinfo
        or url.port not in (None, 443)
        or url.host.lower() not in hosts
    ):
        raise refusal(f"plugin {plugin_id}: it may call only its declared hosts, over https")


def plugin_client(
    plugin_id: str,
    hosts: list[str],
    transport: httpx.BaseTransport | None = None,
    refusal: Callable[[str], PluginError] = PluginError,
) -> httpx.Client:
    allowed = frozenset(h.lower() for h in hosts)

    def guard(request: httpx.Request) -> None:
        refuse_foreign(request, allowed, plugin_id, refusal)
        outside()

    return httpx.Client(
        transport=transport,
        trust_env=False,
        follow_redirects=True,
        max_redirects=MAX_REDIRECTS,
        timeout=TIMEOUT_S,
        event_hooks={"request": [guard]},
    )
