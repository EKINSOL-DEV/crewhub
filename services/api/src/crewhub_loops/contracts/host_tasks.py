"""CL-259 step 5: the wire of the host tasks. What a machine reads (`GET /api/hosts/{id}/tasks`)
and what it answers (`POST .../tasks/{id}/answer`), and the strict result of
`twg.bitbucket.prs` version 1. Unknown keys are refused at every level; a missing field is absent,
never null; sizes are bounded; a url is https on bitbucket.org only. The body of
an answer is at most 64 KB (read capped, 413)."""

import re
from typing import Annotated, Any, Literal, get_args
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, field_validator, model_validator

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.vocab import CloneWord
from crewhub_loops.timeutil import parse_iso

MAX_ANSWER_BYTES = 64 * 1024
MAX_PULL_REQUESTS = 50
URL_SHAPE = re.compile(r"https://bitbucket\.org/[A-Za-z0-9._~%@:+/=,;!$&'()*-]{0,170}")
# CL-501: the GitHub twin. A FULL match of the raw text; the task's own owner/repo is checked on
# top of it (`plugins/host_tasks.py`, `_urls_name`), so a link never points at another repository
# than the one asked for.
_GH_NAME = r"[A-Za-z0-9._-]{1,100}"
GH_URL_SHAPE = re.compile(
    rf"https://github\.com/{_GH_NAME}/{_GH_NAME}/(?:pull|issues|commit)/[A-Za-z0-9]{{1,64}}"
)
MAX_GH_ROWS = 30
# the longest valid link: 19 (https://github.com/) + 100 + 1 + 100 + 1 + 7 (commit/) + 64 = 292
MAX_GH_URL = 300

# What a MACHINE may say; the server adds `expired` itself. TaskWord is the one list of task
# words (`WORDS`); HostWord is it without `expired`, the assert below says they cannot drift.
HostWord = Literal[
    "ok", "no_twg", "not_signed_in", "timeout", "too_big", "failed", "unknown_task", "bad_values"
]
TaskWord = Literal[
    "ok",
    "no_twg",
    "not_signed_in",
    "timeout",
    "too_big",
    "failed",
    "unknown_task",
    "bad_values",
    "expired",
]
WORDS: tuple[str, ...] = get_args(TaskWord)
assert get_args(HostWord) == tuple(w for w in WORDS if w != "expired")


class HostTaskOut(Response):
    id: str
    task: str
    values: dict[str, str]


class HostTasksResponse(Response):
    tasks: list[HostTaskOut]


class HostTaskAnswer(Request):
    """The body of an answer: one word, the version of the result shape, and (with `ok` only) the
    result. The result is parsed against the task's own shape afterwards."""

    word: HostWord
    version: int = Field(ge=1, le=1000, strict=True)
    result: dict[str, Any] | None = None


class _Strict(Request):
    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, strict=True
    )  # no coercion: an id given as a string or a boolean is refused

    @model_validator(mode="before")
    @classmethod
    def _no_null(cls, data: Any) -> Any:
        if isinstance(data, dict) and any(value is None for value in data.values()):
            raise ValueError("a missing field is absent, never null")
        return data


class PullRequestV1(_Strict):
    id: int = Field(ge=1, lt=2**53)
    title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    source: str | None = Field(default=None, max_length=200)
    target: str | None = Field(default=None, max_length=200)
    created: str | None = Field(default=None, max_length=200)
    updated: str | None = Field(default=None, max_length=200)
    state: Literal["OPEN", "MERGED", "DECLINED", "SUPERSEDED"] | None = None
    url: str | None = Field(default=None, max_length=200)

    @field_validator("created", "updated")
    @classmethod
    def _iso(cls, value: str | None) -> str | None:
        if value is not None:
            parse_iso(value)  # ValueError = refused
        return value

    @field_validator("url")
    @classmethod
    def _bitbucket_only(cls, value: str | None) -> str | None:
        if value is None:
            return value
        # The RAW text first, before urlsplit normalises anything: printable ASCII only (no control
        # character, space, tab, newline or non-ASCII), no backslash, and the one shape
        # `https://bitbucket.org/<path>`: no user info, no port (so no empty port `host:` either),
        # no query, no fragment.
        if URL_SHAPE.fullmatch(value) is None:
            raise ValueError("a url is https on bitbucket.org")
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.hostname != "bitbucket.org" or parts.port is not None:
            raise ValueError("a url is https on bitbucket.org")
        return value


class PullRequestsV1(_Strict):
    pull_requests: list[PullRequestV1] = Field(alias="pullRequests", max_length=MAX_PULL_REQUESTS)


# -- CL-501: the GitHub tasks (`git.gh.*`, version 1). Read by `gh` on the machine with the
# person's own login, reduced there, parsed again here. A link is https on github.com only, in
# the one shape above. No other key survives.


class _GhRow(_Strict):
    """What every GitHub row shares: a date is an ISO date-time that parses, a link is the one
    GitHub shape."""

    @field_validator("created", "updated", "date", "reset", check_fields=False)
    @classmethod
    def _iso(cls, value: str | None) -> str | None:
        if value is not None:
            parse_iso(value)  # ValueError = the whole answer is refused
        return value

    @field_validator("url", check_fields=False)
    @classmethod
    def _github_only(cls, value: str | None) -> str | None:
        if value is not None and GH_URL_SHAPE.fullmatch(value) is None:
            raise ValueError("a url is https on github.com: owner/repo/(pull|issues|commit)/id")
        return value


class CommitV1(_GhRow):
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    message: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    date: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=MAX_GH_URL)


class CommitsV1(_Strict):
    commits: list[CommitV1] = Field(max_length=MAX_GH_ROWS)


class PullRequestGhV1(_GhRow):
    id: int = Field(ge=1, lt=2**53)
    title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    source: str | None = Field(default=None, max_length=200)
    target: str | None = Field(default=None, max_length=200)
    created: str | None = Field(default=None, max_length=200)
    updated: str | None = Field(default=None, max_length=200)
    draft: bool | None = None
    url: str | None = Field(default=None, max_length=MAX_GH_URL)


class PullRequestsGhV1(_Strict):
    pull_requests: list[PullRequestGhV1] = Field(alias="pullRequests", max_length=MAX_GH_ROWS)


class IssueV1(_GhRow):
    id: int = Field(ge=1, lt=2**53)
    title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    created: str | None = Field(default=None, max_length=200)
    updated: str | None = Field(default=None, max_length=200)
    labels: list[Annotated[str, Field(max_length=40)]] | None = Field(default=None, max_length=5)
    url: str | None = Field(default=None, max_length=MAX_GH_URL)


class IssuesV1(_Strict):
    issues: list[IssueV1] = Field(max_length=MAX_GH_ROWS)


class SearchPrV1(_GhRow):
    """CL-521 `git.gh.search`: a pull request found by searching GitHub, open or closed (a
    search does not say merged)."""

    id: int = Field(ge=1, lt=2**53)
    title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    created: str | None = Field(default=None, max_length=200)
    updated: str | None = Field(default=None, max_length=200)
    draft: bool | None = None
    state: Literal["open", "closed"] | None = None
    url: str | None = Field(default=None, max_length=MAX_GH_URL)


class SearchV1(_Strict):
    """CL-521: what `git.gh.search` answers: the commits and the pull requests of ONE repo that name
    ONE ticket key, at most 30 of each, both lists always there (they may be empty)."""

    commits: list[CommitV1] = Field(max_length=MAX_GH_ROWS)
    pull_requests: list[SearchPrV1] = Field(alias="pullRequests", max_length=MAX_GH_ROWS)


class RateWindowV1(_GhRow):
    remaining: int = Field(ge=0, lt=2**31)
    reset: str = Field(max_length=200)


class RateV1(_Strict):
    core: RateWindowV1
    graphql: RateWindowV1


class GhStatusV1(_Strict):
    """A condition that is not a list: `no_gh` (gh is not at any of its fixed places on that
    machine). It travels as the `status` of an `ok` result because the core's list of words is
    closed (a new word is a table rebuild)."""

    status: Literal["no_gh"]


# CL-529 `git.clone`: the machine's clone of a project's repo into its root folder. The clone's
# own outcome travels as the `word` of an `ok` result (the core's list of task words is closed):
# the same closed words as the CLI's report (`domain/project_starts.py`); a `cloned` one carries
# the branch and a 12-hex head, every other one neither (`check_report` checks it when stored).


class CloneV1(_Strict):
    word: CloneWord
    branch: str | None = Field(default=None, max_length=100)
    head: str | None = Field(default=None, pattern=r"^[0-9a-f]{12}$")
