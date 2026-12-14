"""Outline documents on the configured HTTPS host."""

import re

import httpx

from crewhub_loops.links.base import (
    FetchError,
    LinkType,
    Resolved,
    parse_https,
    request_json,
)
from crewhub_loops.links.config import LinksConfig

_SLUG = re.compile(r"^[\w-]+$")


class OutlinePlugin:
    fetchable = True
    secret_name = "links-outline-api-key"  # noqa: S105 - a file name, not a secret

    def __init__(self, cfg: LinksConfig) -> None:
        host = cfg.outline_host
        if host is None:
            raise ValueError("Outline requires CHL_OUTLINE_HOST")
        self.host = self.api_host = host
        self.type = LinkType(
            id="outline",
            label="Outline page",
            icon="doc",
            pattern=rf"https://{re.escape(host)}/doc/[\w-]+",
            flags="i",
            chip="{title}",
            priority=50,
        )

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        parts = parse_https(m.group(0), self.host)
        if parts is None or parts.query or parts.fragment:
            return None
        return self.from_ref(parts.path.removeprefix("/doc/"))

    def from_ref(self, ref: str) -> tuple[str, str] | None:
        slug = ref.strip()
        if not _SLUG.match(slug):
            return None
        return slug, f"https://{self.host}/doc/{slug}"

    async def fetch(self, ref: str, http: httpx.AsyncClient, secret: str | None) -> Resolved | None:
        # Outline resolves the short url id, the last dash segment of the slug.
        data = await request_json(
            http,
            "POST",
            f"https://{self.api_host}/api/documents.info",
            headers={"Authorization": f"Bearer {secret}"},
            json_body={"id": ref.rsplit("-", 1)[-1]},
        )
        try:
            title = data["data"]["title"]
        except (KeyError, TypeError):
            raise FetchError("bad response") from None
        if not isinstance(title, str):
            raise FetchError("not found")
        return Resolved(title=title)


def _plugin(cfg: LinksConfig) -> OutlinePlugin | None:
    return OutlinePlugin(cfg) if cfg.outline_host else None


PLUGIN = _plugin
