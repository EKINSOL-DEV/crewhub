"""The newest commit of a repo's branch right now (CL-128): what a Deploy request is pinned to.

The server asks GitHub ONE read-only question (`GET /repos/{owner}/{name}/commits?sha={branch}` for
one commit: the list form, which carries no files), with the same token file the link previews use
(`links-github-token` in the links secrets directory; none is fine for a public repo). It never
pins a sha that a browser sent. A failure is `sha_unavailable` (the Deploy is refused, nothing is
recorded): a deploy is never pinned to a guess. The title is text from outside: one line, no
control characters, cut off; it is only shown, never kept. A test (or an install without outbound
access) replaces the resolver with `state.services["deploy_head"]`."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain.common import clip, strip_control
from crewhub_loops.domain.repos import NAME_RE, OWNER_RE
from crewhub_loops.fault_record import outside

SHA_RE = re.compile(r"[0-9a-f]{40}")
TIME_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
TITLE_MAX = 120
REPLY_MAX = 1 << 20  # bytes of the answer: one commit without its files is a few kB


@dataclass(frozen=True)
class Head:
    sha: str
    title: str = ""
    committed_at: str | None = None


HeadResolver = Callable[[str, str, str], Head]
SERVICE_KEY = "deploy_head"
TOKEN_FILE = "links-github-token"  # noqa: S105 - a file name, not a secret
TIMEOUT_S = 8.0


def _unavailable() -> ApiError:
    return ApiError(
        "sha_unavailable",
        "The server could not read the current commit of the branch; nothing was recorded",
        status=503,
    )


def _one_line(message: object) -> str:
    """The title of a commit: the first line of its message, as plain text."""
    lines = message.strip().splitlines() if isinstance(message, str) else []
    return clip(" ".join(strip_control(lines[0]).split()), TITLE_MAX) if lines else ""


def _head_of(raw: bytes) -> Head:
    try:
        [found] = json.loads(raw)
        sha, commit = found["sha"], found["commit"]
        title, at = _one_line(commit["message"]), commit["committer"]["date"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise _unavailable() from None
    if not isinstance(sha, str) or SHA_RE.fullmatch(sha) is None:
        raise _unavailable()
    return Head(sha, title, at if isinstance(at, str) and TIME_RE.fullmatch(at) else None)


def github_head(secrets_dir: Path, transport: httpx.BaseTransport | None = None) -> HeadResolver:
    def resolve(owner: str, name: str, branch: str) -> Head:
        if not OWNER_RE.fullmatch(owner) or not NAME_RE.fullmatch(name) or name in (".", ".."):
            raise _unavailable()
        if any(part in ("", ".", "..") for part in branch.split("/")):
            raise _unavailable()  # not the name of a branch
        headers = {
            "Accept": "application/vnd.github+json",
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
            f"/commits?sha={quote(branch, safe='')}&per_page=1"
        )
        raw = b""
        outside()
        try:
            with (
                httpx.Client(
                    timeout=TIMEOUT_S, follow_redirects=False, transport=transport
                ) as http,
                http.stream("GET", url, headers=headers) as reply,
            ):
                if reply.status_code != 200:
                    raise _unavailable()
                for part in reply.iter_bytes():
                    raw += part
                    if len(raw) > REPLY_MAX:
                        raise _unavailable()
        except httpx.HTTPError:
            raise _unavailable() from None
        return _head_of(raw)

    return resolve


def resolver(state: AppState) -> HeadResolver:
    custom = state.services.get(SERVICE_KEY)
    if callable(custom):
        return custom  # type: ignore[no-any-return]
    from crewhub_loops.links.service import get_service

    return github_head(get_service(state).cfg.secrets_dir)
