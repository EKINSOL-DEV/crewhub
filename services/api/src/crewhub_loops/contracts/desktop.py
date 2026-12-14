"""The desktop app's background jobs, as the status page reads them (CL-297 S8).

FIXED WORDS ONLY. The supervisor writes free-looking sentences with numbers and names in them; this
contract never carries one. A job is one of three
names, its state one of seven words, its reason one of a short list of codes; the page has the
sentence for each. Never here: a pid, a path, a log line,
an argument, an environment value or a key.
"""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import PrincipalId, Request, Response
from crewhub_loops.contracts.projects import (
    FolderPath,
    HerdrSession,
    ProjectDraftsOut,
    ProjectKey,
    ProjectName,
    ProjectSlug,
    ProjectType,
)
from crewhub_loops.contracts.vocab import LanePlacement, ProgramKind

JobName = Literal["host-watch", "postman-watch", "team-probe"]
JobState = Literal[
    "waiting",
    "running",
    "backoff",
    "stopped",
    "needs attention",
    "finished",
    "old agent present",
    "unknown",
]
JobReason = Literal[
    "waiting_for_key_or_lead",
    "key_not_accepted",
    "old_agent_unclear",
    "old_agent",
    "restarting",
    "too_many_failures",
    "too_many_failures_herdr",
    "app_quitting",
    "unknown",
]
# `not_desktop`: this API is not the desktop app's. `missing`: the supervisor has not written yet.
# `unreadable`: the file is not what the supervisor writes.
JobsFile = Literal["ok", "not_desktop", "missing", "unreadable"]
# The shell's fact "this build has an update key": `off` makes the status page say that updates
# are off. `unknown`: not told (not the desktop app's API, or an older shell).
JobsUpdater = Literal["on", "off", "unknown"]


class JobOut(Response):
    name: JobName
    state: JobState
    reason: JobReason | None
    since: (
        Annotated[int, Field(gt=0, lt=4_102_444_800)] | None
    )  # epoch seconds; when the running process started
    restarts: int
    last_exit: int | None


class JobsResponse(Response):
    v: Literal[1] = 1
    file: JobsFile
    jobs: list[JobOut]
    updater: JobsUpdater = "unknown"


class SharingOut(Response):
    """CL-347: the desktop app's Tailscale name. `host` is what is stored (or null);
    `active` is whether it is in force now (an account exists and setup is closed)."""

    host: str | None
    active: bool
    port: (
        int | None
    )  # the sharing port `tailscale serve` must point at (the app's port + 1, on 127.0.0.1)
    listening: bool  # whether that port is open now (only while sharing is in force)


class SharingIn(Request):
    """`host` null stops sharing. Anything but `<machine>.<tailnet>.ts.net` (lower case) is
    a `validation_error`."""

    host: Annotated[str, Field(min_length=1, max_length=253)] | None


FINGERPRINT_PATTERN = r"^[0-9a-f]{64}:[0-9]{1,20}:[0-9]{1,20}:[0-9]{1,5}$"
CommandFile = Literal["ok", "not_desktop", "missing", "unreadable"]
# `ours`: the app's own command is in place. `dead_wrapper`: a leftover wrapper whose program
# is gone; the app may replace it after the owner says yes. `foreign`: another command
# answers `crewhub`; left alone.
CommandState = Literal["ours", "dead_wrapper", "foreign"]


class CommandOut(Response):
    """CL-332: which `crewhub` command is at ~/.local/bin/crewhub and what to do. `path` and
    `line` are of the owner's own machine, shown to an admin only; `target` is the program a
    dead wrapper still names."""

    v: Literal[1] = 1
    file: CommandFile
    state: CommandState | None = None
    path: str | None = None
    line: str | None = None
    target: str | None = None
    fingerprint: Annotated[str, Field(pattern=FINGERPRINT_PATTERN)] | None = None
    size: Annotated[int, Field(ge=0, le=1_000_000)] | None = None
    modified: Annotated[int, Field(gt=0, lt=4_102_444_800)] | None = None  # epoch seconds
    # only on the answer to a replace that did not happen: why, in one sentence of the program's own
    message: str | None = None


class CommandReplaceIn(Request):
    """The fingerprint of the exact file the card showed (sha256, device, inode, size)."""

    fingerprint: Annotated[str, Field(pattern=FINGERPRINT_PATTERN)]


# CL-350 S1 (CL-398): 'Start my assistant'. FIXED WORDS ONLY: the program's own text (a path, a
# command, a log line) never reaches this contract.
AssistantStepWord = Literal["doctor", "herdr_session", "assistant", "postman", "other"]
AssistantAnswerWord = Literal[
    "ok",
    "already_running",
    "restarted",
    "old_python",
    "no_herdr",
    "no_session",
    "no_program",
    "not_logged_in",
    "no_api",
    "no_key",
    "no_lead",
    "no_postman",
    "no_skill",
    "lane_exists",
    "folder_untrusted",
    "name_taken",
    "pane_busy",
    "not_your_team",
    "start_unproven",
    "stale",
    "timeout",
    "unknown",
]
AssistantRunState = Literal["idle", "running", "finished", "unknown"]


class AssistantPlanOut(Response):
    """What the server alone knows and a click must still find true: the assistant's name, its
    herdr session, its folder (shown as text). `digest` is what the POST carries."""

    name: str
    session: str
    folder: str
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class AssistantStepOut(Response):
    step: AssistantStepWord
    answer: AssistantAnswerWord


class AssistantRunOut(Response):
    state: AssistantRunState
    answer: AssistantAnswerWord | None
    steps: list[AssistantStepOut]
    started_at: Annotated[int, Field(gt=0, lt=4_102_444_800)] | None  # epoch seconds


class AssistantOut(Response):
    v: Literal[1] = 1
    plan: AssistantPlanOut | None  # None until the owner has named the assistant
    kinds: list[str]
    run: AssistantRunOut
    # CL-536: false on a service install without the trust-terminal route (Linux, WSL):
    # the page then shows the folder-trust step as a copyable command instead of a button
    trust_terminal: bool = True


class AssistantSetupIn(Request):
    """The owner's three choices (checked with the lane write's own validators) and the digest
    of the plan that was shown."""

    kind: ProgramKind
    model: Annotated[str, Field(min_length=1, max_length=80)]
    # CL-676: a plain word here; the server takes exactly the efforts config/models.json lists for
    # the chosen program and model (`desktop_assistant.check_effort`: 400 `effort_not_offered`)
    effort: Annotated[str, Field(pattern=r"^[a-z]{1,16}$")] = "medium"
    plan_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class TrustTerminalIn(Request):
    """The agent whose folder needs the program's one-time trust question and the digest of the card
    that was shown (the agent, the lane's folder and revision, the evidence's time). The folder
    itself is never sent."""

    agent: PrincipalId
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class TrustCardOut(Response):
    """What the click is about: the agent, its program, the ONE line to paste into the Terminal that
    opens (`cd '<folder>' && claude`) and the digest the click carries. The click itself opens no
    folder."""

    v: Literal[1] = 1
    agent: str
    program: Literal["claude", "codex"]
    line: str
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class TrustTerminalOut(Response):
    v: Literal[1] = 1
    opened: Literal[True] = True
    program: Literal["claude", "codex"]
    # CL-401: the program already runs in the window, or only Terminal opened (paste the line)
    mode: Literal["running", "plain"] = "plain"


# CL-421 (CL-413 B1): the first project lead from the wizard's own click. The key is never here.
LeadProblemWord = Literal[
    "name_taken",
    "slug_taken",
    "key_taken",
    "key_reserved",
    "files_authority",
    # CL-530 part 2 (a server install); CL-768: this install's computer cannot start leads
    "no_host",
    "no_session",  # ... and it does not report a running herdr session of that name
]
LeadStartState = Literal["open", "claimed", "answered"]


class LeadFields(Request):
    """What the wizard's card shows: the project and its lead (a PLAIN lead; no key, no pane)."""

    project_name: ProjectName
    project_key: ProjectKey
    project_slug: ProjectSlug
    project_type: ProjectType | None = None
    root_folder: FolderPath | None = None
    lead_name: PrincipalId
    kind: ProgramKind
    model: Annotated[str, Field(min_length=1, max_length=80)]
    effort: Annotated[str, Field(pattern=r"^[a-z]{1,16}$")] | None = None
    folder: Annotated[str, Field(min_length=1, max_length=255)]
    session: HerdrSession
    where: LanePlacement = "split"
    account_id: Annotated[int, Field(ge=1)] | None = None  # a claude lane needs one; 1 = standard
    # CL-437b: also install the type's draft rules (drafts, the automations switch OFF) in the same
    # transaction. Part of the fields, so the plan digest covers the choice; needs a type.
    install_drafts: bool = False


class LeadPlanOut(Response):
    """The fields as they will be written, what the server alone knows (`problems`: fixed words)
    and the digest a click must carry."""

    fields: LeadFields
    problems: list[LeadProblemWord]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    drafts: list[
        str
    ] = []  # CL-437b: the drafts the click will install (by name; covered by the digest)


class LeadCreateIn(LeadFields):
    plan_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class LeadStartView(Response):
    id: str
    state: LeadStartState
    answer: str | None = None


class LeadCreateOut(Response):
    """What the click made. The page then reads `GET /api/agents/{lead}/start-request` for the
    start's fixed answer words."""

    project_slug: str
    project_key: str
    lead: str
    request: LeadStartView
    drafts: ProjectDraftsOut | None = None  # CL-437b: only when the click asked for them


# CL-248 Q2: 'Install Claude Code'. FIXED WORDS ONLY (no URL, path or program output reaches this
# contract).
ClaudeInstallAnswerWord = Literal[
    "ok",
    "already_present",
    "no_network",
    "bad_signature",
    "bad_release",
    "bad_checksum",
    "bad_codesign",
    "install_failed",
    "timeout",
    "unsupported",
    "not_ready",
    "cleanup_failed",
    "timeout_vendor_may_run",
    "unknown",
]
ClaudeInstallWhy = Literal["unsupported", "present", "not_ready"]


class ClaudeInstallOfferOut(Response):
    """What a click would do: the platform, the pinned key's fingerprint, the click's digest."""

    platform: Literal["darwin-arm64", "darwin-x64"]
    fingerprint: Annotated[str, Field(pattern=r"^[0-9A-F]{40}$")]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ClaudeInstallRunOut(Response):
    state: AssistantRunState
    answer: ClaudeInstallAnswerWord | None
    started_at: Annotated[int, Field(gt=0, lt=4_102_444_800)] | None


class ClaudeInstallOut(Response):
    v: Literal[1] = 1
    offer: ClaudeInstallOfferOut | None
    why: ClaudeInstallWhy | None  # why there is no offer
    run: ClaudeInstallRunOut


class ClaudeInstallIn(Request):
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
