"""Projects and labels (PLAN §2)."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from crewhub_loops.contracts.common import (
    HistoryRef,
    LabelColor,
    PrincipalId,
    PrincipalRef,
    Request,
    Response,
    Status,
)
from crewhub_loops.contracts.releases import AppNoteMode, ReleaseScheme
from crewhub_loops.contracts.vocab import CloneWord
from crewhub_loops.ids import PROJECT_SLUG_RE

ProjectColor = Literal["coral", "tangerine", "circle", "mist", "ink"]
ProjectIcon = Literal["home", "inbox", "bot", "spark", "users", "star", "folder"]
ProjectKey = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9]{1,7}$")]
ProjectSlug = Annotated[str, Field(pattern=PROJECT_SLUG_RE.pattern)]
HerdrSession = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
ProjectName = Annotated[str, Field(min_length=1, max_length=80)]
ProjectDescription = Annotated[str, Field(max_length=500)]
# The bounds only; the format of a folder is the domain's (`domain/folders.py`).
ProjectType = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]  # CL-294
FolderPath = Annotated[str, Field(min_length=1, max_length=512)]


class EffectiveRoute(Response):
    """Where a delivery to the lead goes: the agent's own herdr session first, the project's
    fallback session only when
    that is empty. `session`/`source` are null when neither is set (the delivery would be
    unroutable)."""

    agent: str
    session: str | None = None
    source: Literal["agent", "project"] | None = None


class ProjectOut(Response):
    id: str
    slug: str
    key: str
    name: str
    lead: PrincipalRef
    lead_off: bool = False  # CL-959: the lead is switched off, so nobody leads the project now
    herdr_session: str | None = None  # the fallback session; normally unused (Q3)
    counts: dict[Status, int]  # open + done tickets per status
    # Unarchived tickets per assignee (principal id -> n >= 1): what the assignee filter lists.
    assignee_counts: dict[str, int] = {}
    # The project's release target (`project_repos`): its scheme (None = unversioned, or no
    # target) and its `owner/name`, the repo the lead tags in.
    release_scheme: ReleaseScheme | None = None
    release_repo: str | None = None
    app_note: AppNoteMode = "none"
    # Where the project's agents launch, and optional extra folders. Host paths; their format is
    # checked here, the folders themselves on the host (`crewhub project show`).
    root_folder: str | None = None
    extra_folders: list[str] = []
    type: str | None = None  # CL-294: an id of GET /api/project-types; null = a project without one
    revision: int = 1  # compare-and-swap of the project's fields
    color: ProjectColor | None = None
    icon: ProjectIcon | None = None
    # CL-583: the uploaded picture of the project (its icon), `/api/projects/<slug>/image?v=<id>`,
    # or null: the web then shows the icon name or the letters
    image_url: str | None = None
    description: str = ""
    archived_at: str | None = None
    archived_by: PrincipalRef | None = None
    effective_route: EffectiveRoute
    repo_count: int = 0  # the project's live (not retired) repos
    ticket_total: int = 0  # every ticket the project ever had, archived ones included
    key_locked: bool = False  # `ticket_total > 0`: the key can no longer change


class ProjectsResponse(Response):
    projects: list[ProjectOut]
    order_revision: int = 1  # compare-and-swap of PUT /api/projects/order
    link_types_version: str = (
        ""  # equals GET /api/links/types `version`; a browser refetches the types when it changes
    )


class DraftSkippedOut(Response):
    name: str
    reason: str


class ProjectDraftsOut(Response):
    """CL-437: what `installDrafts` did when the project was made: the drafts added (as drafts, the
    automations switch OFF) and the ones the validator refused, each with its sentence."""

    created: list[str]
    skipped: list[DraftSkippedOut]
    labels_created: list[str] = []  # CL-492: the labels made for the drafts that were added


class ProjectResponse(Response):
    project: ProjectOut
    drafts: ProjectDraftsOut | None = None  # only on create with `installDrafts`


# CL-500: `owner/repo` as typed (the domain splits and checks it with the repo administration's
# rules) and the branch (null = the repo's default).
StartRepo = Annotated[str, Field(min_length=3, max_length=141)]
StartBranch = Annotated[str, Field(min_length=1, max_length=100)]
StartWord = CloneWord  # the clone's closed words: one definition, contracts/vocab.py


class StartFromIn(Request):
    repo: StartRepo
    branch: StartBranch | None = None


class StartOut(Response):
    """What the server stores of a start (never a path, a URL, a token or output)."""

    owner: str
    repo: str
    branch: str | None = None  # the branch asked for; null = the repo's default
    state: Literal["pending", "cloned", "stopped", "failed"]
    word: StartWord | None = None
    branch_done: str | None = None  # only when cloned
    head: str | None = None  # 12 hex, only when cloned
    reported_at: str | None = None
    # the project's root folder AS THE SERVER STATES IT: where `crewhub lead new` clones (the read
    # only; null in a report's answer)
    root_folder: str | None = None
    # CL-529: "waiting" while the computer has not answered the owner's "Clone now"; "expired" when
    # it did not answer in time (null in a report's answer and when nothing is asked)
    clone: Literal["waiting", "expired"] | None = None


class StartResponse(Response):
    start: StartOut | None = None  # null: the project was not made from a repo


class ByRootMatch(Response):
    """The ONE project whose stored root folder is the folder that was asked: its slug and the
    state of its start (null: not made from a repo). Nothing else, no path."""

    slug: ProjectSlug
    start_state: Literal["pending", "cloned", "stopped", "failed"] | None = None


class ByRootResponse(Response):
    match: ByRootMatch | None = None  # null: no project has that root folder


class StartReportRequest(Request):
    """`POST /api/projects/{slug}/start/report`: ONE closed word; a `cloned` report adds the branch
    and a 12-hex head id, every other word adds neither (the domain checks the pairs). Nothing else
    is accepted."""

    word: StartWord
    branch: StartBranch | None = None
    head: Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")] | None = None


class CreateProjectRequest(Request):
    slug: ProjectSlug
    key: ProjectKey
    name: ProjectName
    lead_id: PrincipalId  # an existing lead agent (a new lead is made with `crewhub lead new`)
    herdr_session: HerdrSession | None = None
    color: ProjectColor | None = None
    icon: ProjectIcon | None = None
    description: ProjectDescription = ""
    root_folder: FolderPath | None = None  # where the agents launch; its format is the domain's
    type: ProjectType | None = None  # an id of GET /api/project-types (CL-294)
    # CL-437: also install the type's draft rules (as drafts, the automations switch stays OFF).
    # Needs a type and a human admin (the rights of the Automations tab's button); anything else is
    # refused BEFORE the project is made.
    install_drafts: bool = False
    # CL-500: also record the GitHub repo the lead's first start clones into the root folder (admin
    # only; needs `rootFolder`). Nothing is cloned by this request.
    start_from: StartFromIn | None = None


class PatchProjectRequest(Request):
    """Absent = unchanged. An explicit `null` is allowed only for `herdrSession`, `color`, `icon`
    and `rootFolder`; every other field always has a value. CL-768: `foldersHostId` is gone (one
    device: the folders are on this install's computer); a body that still sends it is a 400
    `validation_error`, the shared shape of every refused body.

    `releaseScheme` and `releaseRepo` are no longer settings of the project: a repo and its scheme
    are managed through the repos of the project (`/api/projects/{slug}/repos`). Sending either
    is a 400 `validation_error` that says so (the router), so the fields are still declared."""

    revision: Annotated[int, Field(ge=1)]
    name: ProjectName | None = None
    key: ProjectKey | None = None
    lead_id: PrincipalId | None = None
    herdr_session: HerdrSession | None = None
    color: ProjectColor | None = None
    icon: ProjectIcon | None = None
    description: ProjectDescription | None = None
    root_folder: FolderPath | None = None
    type: ProjectType | None = None  # CL-294; an explicit null clears it
    extra_folders: Annotated[list[FolderPath], Field(max_length=10)] | None = None
    # Refused when sent (see above); any JSON value, so the answer is always the same 400.
    release_scheme: JsonValue = None
    release_repo: JsonValue = None
    app_note: AppNoteMode | None = None  # the release setting that stays on the project

    @model_validator(mode="after")
    def _null_only_where_it_means_something(self) -> "PatchProjectRequest":
        for field in ("name", "key", "lead_id", "description", "app_note", "extra_folders"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class ArchiveProjectRequest(Request):
    """`POST /api/projects/{slug}/archive` and `/restore`: the revision the admin saw."""

    revision: Annotated[int, Field(ge=1)]


class ReorderProjectsRequest(Request):
    order_revision: Annotated[int, Field(ge=1)]
    # The transaction checks the exact length against the active project set.
    slugs: Annotated[list[ProjectSlug], Field(min_length=1)]


class ReorderProjectsResponse(Response):
    projects: list[ProjectOut]
    order_revision: int


class KeyCheckResponse(Response):
    key: str
    valid: bool
    reserved: bool
    taken: bool


class LeadImpactResponse(Response):
    open_deliveries_to_current_lead: int
    unassigned_open_tickets: int
    assigned_to_current_lead: int
    release_draft: str | None = (
        None  # id of the open draft release (its carrier stays with the old lead)
    )
    effective_session: EffectiveRoute  # where the new lead's deliveries would go


class ProjectHistoryItem(Response):
    seq: int
    ts: str
    actor: HistoryRef
    type: str
    changed: list[str] = []
    old: dict[str, JsonValue] = {}
    new: dict[str, JsonValue] = {}
    leads: dict[str, HistoryRef] = {}  # the agents that `old` and `new` name as lead


class ProjectHistoryResponse(Response):
    items: list[ProjectHistoryItem]
    next_cursor: str | None = None


FeatureType = Literal["bool", "enum", "int"]


class FeatureOut(Response):
    key: str
    label: str
    type: FeatureType
    value: JsonValue
    default: JsonValue
    options: list[str] | None = None  # the choices of an `enum` feature
    minimum: int | None = None  # the range of an `int` feature (null = no limit is a value too)
    maximum: int | None = None
    revision: int  # 0 = never set: the default applies
    updated_at: str | None = None
    updated_by: str | None = None


class FeaturesResponse(Response):
    features: list[FeatureOut]


class PutFeatureRequest(Request):
    """Set one feature. `revision` is the one the caller saw (0 for a feature never set)."""

    key: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")]
    value: JsonValue
    revision: Annotated[int, Field(ge=0)]


class LabelOut(Response):
    id: str
    project_id: str | None = None  # None = global
    name: str
    color: LabelColor
    revision: int = 1  # the compare-and-swap of a rename or recolour (admin label routes)
    usage: int | None = (
        None  # tickets carrying it; only where an admin asks (the label lists), else null
    )


class LabelsResponse(Response):
    labels: list[LabelOut]


class CreateLabelRequest(Request):
    name: Annotated[str, Field(min_length=1, max_length=40)]
    color: LabelColor


class LabelResponse(Response):
    label: LabelOut


class PatchLabelRequest(Request):
    """`PATCH …/labels/{id}`: the revision the admin saw and the fields to change."""

    revision: int
    name: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    color: LabelColor | None = None
