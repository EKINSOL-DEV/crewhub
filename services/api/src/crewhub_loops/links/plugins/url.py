"""Plain web links: detected, never fetched. The ref is the URL (the per-ticket unique key)."""

import re
from urllib.parse import urlsplit

from crewhub_loops.links.base import BasePlugin, LinkType, compile_type
from crewhub_loops.links.config import LinksConfig

TYPE = LinkType(
    id="url",
    label="Web link",
    icon="link",
    # Stops before trailing sentence punctuation, so "see https://x.io/a." links https://x.io/a.
    pattern=r"https?://[^\s<>\"']*[^\s<>\"'.,;:!?)\]}]",
    flags="i",
    chip="{ref}",
    priority=0,
)


MAX_URL = 2048
_FULL = compile_type(TYPE)


class UrlPlugin(BasePlugin):
    fetchable = False

    def __init__(self, cfg: LinksConfig) -> None:
        self.type = TYPE

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        return self._normalize(m.group(0))

    def from_ref(self, ref: str) -> tuple[str, str] | None:
        """The whole ref must be one URL of this type (no text around it)."""
        url = ref.strip()
        return self._normalize(url) if _FULL.fullmatch(url) else None

    @staticmethod
    def _normalize(url: str) -> tuple[str, str] | None:
        """Lower-case scheme and host; refuse userinfo, a bad port, no host, or > 2048 chars."""
        if len(url) > MAX_URL:
            return None
        try:
            parts = urlsplit(url)
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            return None
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return None
        if "@" in parts.netloc:  # userinfo
            return None
        normal = parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower()).geturl()
        return normal, normal


PLUGIN = UrlPlugin
