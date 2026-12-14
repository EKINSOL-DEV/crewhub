"""Lead-start requests (CL-233 2c): what the owner's button and the machine's host key see. Fixed
words only; no key, path or project."""

from typing import Any, Literal

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.vocab import LanePlacement, ProgramKind

LeadStartAnswer = Literal[
    "ok",
    "no_herdr",
    "no_program",
    "not_logged_in",
    "no_api",
    "no_key",
    "pane_busy",
    "name_taken",
    "not_your_team",
    "old_python",
    "folder_untrusted",
    "start_unproven",
    "no_lane",
    "no_session",
]
LeadStartState = Literal["open", "claimed", "answered"]


class LeadStartOut(Response):
    id: str
    agent: str
    state: LeadStartState
    requested_at: str
    answered_at: str | None = None
    answer: LeadStartAnswer | Literal["expired"] | None = None
    # CL-530 part 2: "clone" while the start waits for the project's repo to be cloned
    # (it is neither claimed nor expired meanwhile)
    held: Literal["clone"] | None = None


class LeadStartResponse(Response):
    request: LeadStartOut | None = None


class HostLeadLane(Response):
    """What a start needs of the lead's lane; nothing else of it is read by a host key."""

    session: str
    kind: ProgramKind
    model: str | None = None
    effort: str | None = None
    cwd: str | None = None
    where: LanePlacement = "split"  # CL-286: where the new pane goes
    claude_config_dir: str | None = None  # a claude lane's account directory: back on ITS account
    account_id: int | None = (
        None  # CL-530: the account's number (the lane runner's own lane.toml names its folder)
    )
    # CL-538: what the server vouches for about the folder: the root folder of the lead's one live
    # project whose folder computer is this host; the runner may answer claude's trust question
    # only for exactly that folder
    project_root: str | None = None
    # CL-744: a codex lane's own home (its pane is told CODEX_HOME), CL-770: an opencode lane's
    # settings folder (OPENCODE_CONFIG_DIR). Left OUT of the answer when null: an older host's
    # lane runner refuses a request with a key it does not know, so the key reaches a host only for
    # the lanes that have a folder (codex and opencode lanes: that runner starts only claude)
    program_dir: str | None = None

    @model_serializer(mode="wrap")
    def _without_null_program_dir(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for key in ("programDir", "program_dir"):
            if key in data and data[key] is None:
                del data[key]
        return data


class HostLeadStart(Response):
    id: str
    agent: str
    last_seen_at: str | None = None
    lane: HostLeadLane | None = None
    first_key: bool = False  # CL-421: the host may register this lead's first key for this request


class HostLeadStartsResponse(Response):
    requests: list[HostLeadStart]


class LeadStartAnswerIn(Request):
    answer: LeadStartAnswer
    # the lead's NEW pane (a herdr pane id), only with `ok`: written into its lane row, nothing else
    pane: str | None = None


class FirstKeyIn(Request):
    """CL-421: only the sha256 of the key the machine made; never the key."""

    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
