"""GitHub pull requests: title and open/merged/closed."""

import re
from urllib.parse import quote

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

# Owner: GitHub logins are alphanumeric and hyphens. Repo: word chars, dots and hyphens, but never
# `.` or `..` (checked in `_make`), so a ref can not walk out of /repos/{owner}/{repo}/pulls/{n}.
_OWNER = r"[A-Za-z0-9-]+"
_REPO = r"[\w.-]+"
_REF = re.compile(rf"^({_OWNER})/({_REPO})#(\d+)$", re.ASCII)
_PATH = re.compile(rf"^/({_OWNER})/({_REPO})/pull/(\d+)/?$", re.ASCII)

TYPE = LinkType(
    id="github_pr",
    label="GitHub pull request",
    icon="pr",
    pattern=rf"https://github\.com/{_OWNER}/{_REPO}/pull/\d+",
    flags="i",
    chip="{ref} · {title}",
    priority=50,
)


def _make(owner: str, repo: str, number: str) -> tuple[str, str] | None:
    if repo in (".", "..") or owner.startswith("-") or len(number) > 9:
        return None
    n = int(number)
    return f"{owner}/{repo}#{n}", f"https://github.com/{owner}/{repo}/pull/{n}"


class GithubPrPlugin(BasePlugin):
    host = "github.com"
    api_host = "api.github.com"
    secret_name = "links-github-token"  # noqa: S105 - a file name, not a secret

    def __init__(self, cfg: LinksConfig) -> None:
        self.type = TYPE

    def canonical(self, m: re.Match[str]) -> tuple[str, str] | None:
        parts = parse_https(m.group(0), self.host)
        path = _PATH.match(parts.path) if parts else None
        return None if path is None else _make(*path.groups())

    def from_ref(self, ref: str) -> tuple[str, str] | None:
        m = _REF.match(ref.strip())
        return None if m is None else _make(*m.groups())

    async def fetch(self, ref: str, http: httpx.AsyncClient, secret: str | None) -> Resolved | None:
        m = _REF.match(ref)
        made = None if m is None else _make(*m.groups())
        if m is None or made is None:
            raise FetchError("bad ref")
        owner, repo, number = m.groups()
        data = await request_json(
            http,
            "GET",
            f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
            f"/pulls/{int(number)}",
            headers={
                "Authorization": f"Bearer {secret}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "crewhub-loops",
            },
        )
        try:
            title, state, merged = data["title"], data["state"], bool(data.get("merged"))
        except (KeyError, TypeError):
            raise FetchError("bad response") from None
        if not isinstance(title, str):
            raise FetchError("not found")
        return Resolved(title=title, status="merged" if merged else str(state))


PLUGIN = GithubPrPlugin
