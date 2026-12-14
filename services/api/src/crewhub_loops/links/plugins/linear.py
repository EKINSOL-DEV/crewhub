"""Linear issues: linear.app issue URLs, and bare keys (`ABC-123`) only when the host set BOTH its
team keys and its workspace (`links/config.py`, CL-491.2): without a workspace a bare key has no
correct address, so it is not linked (never a guessed one)."""

import re

import httpx

from crewhub_loops.links.base import (
    BasePlugin,
    FetchError,
    LinkType,
    Resolved,
    parse_https,
    request_json,
)
from crewhub_loops.links.config import LinksConfig

_QUERY = "query($id: String!) { issue(id: $id) { title state { name } } }"
_URL_PATH = re.compile(r"^/([\w-]+)/issue/([A-Za-z][A-Za-z0-9]*-\d+)(?:/[\w-]*)?/?$")


class LinearPlugin(BasePlugin):
    host = "linear.app"
    api_host = "api.linear.app"
    secret_name = "links-linear-api-key"  # noqa: S105 - a file name, not a secret

    def __init__(self, cfg: LinksConfig) -> None:
        self.workspace = cfg.linear_workspace
        teams = "|".join(re.escape(t) for t in cfg.linear_teams)
        url = r"https://linear\.app/[\w-]+/issue/[A-Za-z]+-\d+(?:/[\w-]*)?"
        # bare keys only with both: no team keys = nothing to match; no workspace = no address
        bare = rf"\b(?:{teams})-\d{{1,6}}\b|" if teams and self.workspace else ""
        self.type = LinkType(
            id="linear",
            label="Linear issue",
            icon="linear",
            # Bare keys: upper case only. URL alternative: https, lower-case host.
            pattern=bare + url,
            flags="",
            chip="{ref} · {title}",
            priority=50,
        )

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        text = m.group(0)
        if "/" not in text:
            if not self.workspace:  # the pattern has no bare part then; a fence
                return None
            return text, f"https://linear.app/{self.workspace}/issue/{text}"
        parts = parse_https(text, self.host)
        if parts is None or parts.query or parts.fragment:
            return None
        path = _URL_PATH.match(parts.path)
        if path is None:
            return None
        key = path.group(2).upper()
        return key, f"https://linear.app/{path.group(1)}/issue/{key}"

    async def fetch(self, ref: str, http: httpx.AsyncClient, secret: str | None) -> Resolved | None:
        data = await request_json(
            http,
            "POST",
            "https://api.linear.app/graphql",
            headers={"Authorization": secret or ""},
            json_body={"query": _QUERY, "variables": {"id": ref}},
        )
        try:
            issue = data["data"]["issue"]
        except (KeyError, TypeError):
            raise FetchError("bad response") from None
        if not isinstance(issue, dict) or not isinstance(issue.get("title"), str):
            raise FetchError("not found")
        state = issue.get("state")
        name = state.get("name") if isinstance(state, dict) else None
        return Resolved(title=issue["title"], status=name if isinstance(name, str) else None)


PLUGIN = LinearPlugin
