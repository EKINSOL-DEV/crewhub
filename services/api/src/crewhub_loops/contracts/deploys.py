"""Deploy requests (CL-128): the owner's press, the operator agent's claim and report."""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import PrincipalRef, Request, Response

DeployState = Literal[
    "requested", "running", "cancelling", "done", "failed", "refused", "cancelled"
]
DeployOutcome = Literal[
    "check_ok",
    "check_red",
    "drain",
    "deploy_failed",
    "smoke_failed",
    "sha_mismatch",
    "deploy_in_progress_on_host",
    "released",
    "cancelled",
    "other",
]
DeployAge = Literal["same", "older"]  # next to the commit that was put live last
ReportState = Literal["running", "done", "failed", "refused", "cancelled"]
ReportOutcome = Literal[
    "check_ok",
    "check_red",
    "drain",
    "deploy_failed",
    "smoke_failed",
    "sha_mismatch",
    "deploy_in_progress_on_host",
    "cancelled",
    "other",
]
Count = Annotated[int, Field(ge=0, le=1_000_000)]
# ALLOWLISTS (the outside review round 2): a deny-list of token shapes is never enough (`glpat-`
# passes it), so what a report may carry is only what
# matches these. A test NAME is a node id: a source file, then `::name` or `:line`, then a few plain
# characters. The short note is
# lower-case words (the server also refuses any run of 17+ letters or digits in it).
FailingName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=200,
        pattern=(
            r"^[A-Za-z0-9_./-]{1,100}\.(?:py|ts|tsx|js|mjs)"
            r"(?:::|:[0-9]+)[A-Za-z0-9_./:\[\]=, -]{0,100}$"
        ),
    ),
]
Note = Annotated[str, Field(max_length=80, pattern=r"^[a-z0-9 _.-]{0,80}$")]
FORCE_PHRASE = "the deploy may still be running"


class DeployTicket(Response):
    ticket_id: str
    key: str
    title: str
    from_outside: bool = False  # CL-856: the title is a requester's


class Deploy(Response):
    id: str
    project: str  # the slug
    state: DeployState
    repo: str
    branch: str
    sha: str  # the exact commit the press pinned: the operator deploys this one or refuses
    requested_by: PrincipalRef
    requested_at: str
    claimed_by: PrincipalRef | None = None
    claimed_at: str | None = None
    lease_expires_at: str | None = (
        None  # running or cancelling: the operator reports before this, else the owner may release
    )
    finished_at: str | None = None
    outcome: DeployOutcome | None = None
    report: str = ""
    failing: list[str] = []
    passed: int | None = None
    failed: int | None = None
    tickets: list[DeployTicket] = []
    moved: int | None = None
    skipped: int | None = None
    revision: int


class DeployCommit(Response):
    sha: str
    title: str  # plain text from outside: one line, cut off
    committed_at: str | None = None


class DeployChangeStep(Response):
    """One change of the release repository, or of its branch: who made it, and when."""

    kind: Literal["repo", "branch"]
    before: str | None = None
    after: str
    by: PrincipalRef | None = None
    on_behalf_of: PrincipalRef | None = None  # the owner who confirmed it for an agent
    at: str


class DeployChange(Response):
    """The last deploy took another repository or branch. `steps`: newest first, at most five; empty
    when the history does not say."""

    from_repo: str
    from_branch: str
    steps: list[DeployChangeStep] = []


class DeployNext(Response):
    """What a press would put live now (CL-947). `commit` is None when GitHub gave no answer."""

    repo: str
    branch: str
    commit: DeployCommit | None = None
    first: bool = False  # nothing of this project went live before
    change: DeployChange | None = None
    age: DeployAge | None = None
    tickets: list[DeployTicket] = []  # what goes out with it, in board order


class PressRequest(Request):
    """What the owner SAW when they pressed. The server compares it with what it reads itself and
    never uses it for anything else. A page from before CL-947 sends nothing: it must reload."""

    repo: Annotated[str | None, Field(max_length=200)] = None
    branch: Annotated[str | None, Field(max_length=255)] = None
    sha: Annotated[str | None, Field(pattern=r"^[0-9a-f]{40}$")] = None
    tickets: Annotated[list[Annotated[str, Field(max_length=64)]] | None, Field(max_length=200)] = (
        None  # their ids
    )


class DeployResponse(Response):
    deploy: Deploy


class DeployList(Response):
    deploys: list[Deploy]


class ReportRequest(Request):
    """The operator's word. `revision` is the one it saw (compare-and-swap). `running` is a progress
    note (the gate passed, deploying); the other three end the request. A `done` names the sha that
    is live: it must be the pinned one."""

    revision: Annotated[int, Field(ge=1)]
    state: ReportState
    outcome: ReportOutcome | None = None
    report: Note = ""
    failing: Annotated[list[FailingName], Field(max_length=20)] = []
    passed: Count | None = None
    failed: Count | None = None
    deployed_sha: Annotated[str | None, Field(pattern=r"^[0-9a-f]{40}$")] = None


class ClaimRequest(Request):
    revision: Annotated[int, Field(ge=1)]


class CancelRequest(Request):
    revision: Annotated[int, Field(ge=1)]


class ForceReleaseRequest(Request):
    """The owner frees the one-at-a-time slot of a deploy whose operator went silent past its lease.
    It names the risk: the deploy MAY STILL BE RUNNING on the machine, and the owner types that
    sentence (`FORCE_PHRASE`) to say they know."""

    revision: Annotated[int, Field(ge=1)]
    confirm: Annotated[str, Field(max_length=100)]
