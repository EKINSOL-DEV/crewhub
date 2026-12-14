"""Imports `links/plugins/*.py` and offers detection and explicit-target resolution."""

import importlib
import pkgutil
import re
from dataclasses import dataclass

from crewhub_loops.links import plugins as plugins_pkg
from crewhub_loops.links.base import LinkPlugin, LinkType, compile_type
from crewhub_loops.links.config import LinksConfig


@dataclass(frozen=True)
class Match:
    type: str
    ref: str
    url: str
    start: int
    end: int


@dataclass(frozen=True)
class Target:
    type: str
    ref: str
    url: str


class Registry:
    def __init__(self, cfg: LinksConfig) -> None:
        self.cfg = cfg
        found: list[LinkPlugin] = []
        for info in pkgutil.iter_modules(plugins_pkg.__path__):
            module = importlib.import_module(f"{plugins_pkg.__name__}.{info.name}")
            plugin = module.PLUGIN(cfg)
            if plugin is not None:
                found.append(plugin)
        ids = [p.type.id for p in found]
        if len(set(ids)) != len(ids):
            raise ValueError(f"duplicate link type ids: {sorted(ids)}")
        # Stable order for the API: by priority (high first), then id.
        self.plugins: dict[str, LinkPlugin] = {
            p.type.id: p for p in sorted(found, key=lambda p: (-p.type.priority, p.type.id))
        }
        self._compiled = {p.type.id: compile_type(p.type) for p in self.plugins.values()}

    @property
    def types(self) -> list[LinkType]:
        return [p.type for p in self.plugins.values()]

    def detect(self, text: str) -> list[Match]:
        """Leftmost match wins; at the same start the higher priority, then the longer match.

        The web `detectLinks` implements the same rule (`apps/web/src/links/registry.ts`).
        """
        found: list[tuple[re.Match[str], LinkPlugin, str, str]] = []
        for plugin in self.plugins.values():
            for m in self._compiled[plugin.type.id].finditer(text):
                canon = plugin.canonical(m)
                if canon is not None:
                    found.append((m, plugin, canon[0], canon[1]))
        found.sort(key=lambda f: (f[0].start(), -f[1].type.priority, -(f[0].end() - f[0].start())))
        out: list[Match] = []
        last_end = 0
        for m, plugin, ref, url in found:
            if m.start() < last_end:
                continue
            out.append(Match(plugin.type.id, ref, url, m.start(), m.end()))
            last_end = m.end()
        return out

    def resolve_text(self, text: str) -> Target | None:
        """The first link in pasted `text` (trimmed), or None."""
        matches = self.detect(text.strip())
        return None if not matches else Target(matches[0].type, matches[0].ref, matches[0].url)

    def resolve_ref(self, type_id: str, ref: str) -> Target | None:
        """An explicit `{type, ref}`: the plugin must accept the ref."""
        plugin = self.plugins.get(type_id)
        canon = None if plugin is None else plugin.from_ref(ref)
        return None if canon is None else Target(type_id, canon[0], canon[1])
