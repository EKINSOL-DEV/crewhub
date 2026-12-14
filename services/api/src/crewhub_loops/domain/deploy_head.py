"""The sha of a repo's branch right now (CL-128): what a Deploy request is pinned to.

The server asks GitHub ONE read-only question (`GET /repos/{owner}/{name}/commits/{branch}` for the
sha), with the same token file the link previews use (`links-github-token` in the links secrets
directory; none is fine for a public repo). It never accepts a sha from a browser. A failure is
`sha_unavailable` (the Deploy is refused, nothing is recorded): a deploy is never pinned to a
guess. A test (or an install without outbound access) replaces the resolver with
`state.services["deploy_head"]`."""

import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import httpx

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain.repos import NAME_RE, OWNER_RE

SHA_RE = re.compile(r"[0-9a-f]{40}")
HeadResolver = Callable[[str, str, str], str]
SERVICE_KEY = "deploy_head"
TOKEN_FILE = "links-github-token"  # noqa: S105 - a file name, not a secret
TIMEOUT_S = 8.0


def _unavailable() -> ApiError:
    return ApiError(
        "sha_unavailable",
        "The server could not read the current commit of the branch; nothing was recorded",
        status=503,
    )


def github_head(secrets_dir: Path, transport: httpx.BaseTransport | None = None) -> HeadResolver:
    def resolve(owner: str, name: str, branch: str) -> str:
        if not OWNER_RE.fullmatch(owner) or not NAME_RE.fullmatch(name) or name in (".", ".."):
            raise _unavailable()
        if any(part in ("", ".", "..") for part in branch.split("/")):
            raise _unavailable()  # a dot segment would be resolved by the URL, off the commits path
        headers = {
            "Accept": "application/vnd.github.sha",
            "User-Agent": "crewhub-loops",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            token = (secrets_dir / TOKEN_FILE).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = (
            f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
            f"/commits/{quote(branch, safe='/')}"
        )
        try:
            with httpx.Client(
                timeout=TIMEOUT_S, follow_redirects=False, transport=transport
            ) as http:
                reply = http.get(url, headers=headers)
        except httpx.HTTPError:
            raise _unavailable() from None
        text = reply.text.strip()[:64]
        if reply.status_code != 200 or SHA_RE.fullmatch(text) is None:
            raise _unavailable()
        return text

    return resolve


def resolver(state: AppState) -> HeadResolver:
    custom = state.services.get(SERVICE_KEY)
    if callable(custom):
        return custom  # type: ignore[no-any-return]
    from crewhub_loops.links.service import get_service

    return github_head(get_service(state).cfg.secrets_dir)
