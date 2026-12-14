"""The host report and the Tools read model (CL-43 O3a, PLAN-crewhub-loops-onboarding §3.1, §4.4).

A report says what is installed on a machine; it never carries an environment, a file's content, an
email, an organisation, an account id, a socket path or a token. Every string is short and plain
(no control or bidirectional character, nothing shaped like a key), every list is bounded, unknown
keys are refused. Version 1 has no `folders` (a `folders` key in a v1 is refused); version 2
(O7) adds the machine's check of the projects' folders. The server accepts both.
`docs/host-report.schema.json` is generated from `HostReportIn` (a test fails on drift).
"""

import re
from datetime import timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, ConfigDict, Field, RootModel, field_validator, model_validator

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.projects import ProjectSlug
from crewhub_loops.domain.folders import folder_ok
from crewhub_loops.textsafe import BAD_CHARS, KEY_LIKE
from crewhub_loops.timeutil import parse_iso

MAX_PROFILES_PER_TOOL = 8
MAX_SESSIONS = 64
MAX_TOOLS = 64
MAX_FOLDERS = 110  # at most ten projects with a root and ten extra folders each
PROBLEMS = ("missing", "not_directory", "unreadable", "symlink", "not_owned", "outside_roots")
MAX_PROVIDERS = 16
MAX_SEQ = 2**53
MAX_CLOCK_SKEW = timedelta(minutes=10)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


# A secret has a known prefix or is one long unbroken token; a name or a version is neither.
SECRET_SHAPED = re.compile(
    r"sk-[A-Za-z0-9-]{10,}|gh[pousr]_[A-Za-z0-9]{10,}|xox[abprs]-|AKIA[0-9A-Z]{12,}|[A-Za-z0-9_-]{32,}"
)


def _safe(value: str) -> str:
    if BAD_CHARS.search(value) or KEY_LIKE.search(value) or SECRET_SHAPED.search(value):
        raise ValueError("text with a control character, a key or a secret")
    return value


Name = Annotated[str, Field(pattern=NAME_RE.pattern), AfterValidator(_safe)]
# Every string a machine sends is a short token: a name, a version, or an OS word. Free text is not
# accepted, so a secret, an e-mail address or an account id has no field to hide in.
Version = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.+~:-]{0,63}$"), AfterValidator(_safe)
]
Word = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$"), AfterValidator(_safe)]


class _Strict(Request):
    """Strict types: `true` is not a version or a counter, `"2"` is not 2, `1` is not a bool."""

    model_config = ConfigDict(strict=True)


class ReportHost(_Strict):
    label: Annotated[str, Field(max_length=64), AfterValidator(_safe)]  # validated, never stored
    os: Word
    arch: Word


class ReportSession(_Strict):
    name: Name
    running: bool


class ReportHerdr(_Strict):
    installed: bool | None  # null: the lookup itself failed, never "not installed"
    version: Version | None = None
    sessions: Annotated[list[ReportSession], Field(max_length=MAX_SESSIONS)] = []


class ReportDocker(_Strict):
    installed: bool | None  # null: the lookup itself failed, never "not installed"
    version: Version | None = None


class ReportTailscale(_Strict):
    installed: bool | None  # null: the lookup itself failed, never "not installed"
    version: Version | None = None
    serving: bool = False


class ReportTwg(_Strict):
    """CL-259 step 5: Atlassian's `twg` is at its fixed place on the machine (the user's own file
    in the user's own folder). Only the file is looked at; twg is never started for the
    report. The key is absent from an older doctor (unknown)."""

    installed: bool


class ReportTool(_Strict):
    tool: Name
    profile: Name
    installed: bool | None  # null: the lookup itself failed, never "not installed"
    version: Version | None = None
    auth: Name | None = None
    auth_method: Name | None = None
    providers: Annotated[list[Name], Field(max_length=MAX_PROVIDERS)] = []
    capabilities: Annotated[list[Name], Field(max_length=0)] = []  # room for later: empty in v1
    error_code: Name | None = None


class ReportFolder(_Strict):
    """The machine's check of one folder of one project (O7). The path is judged by the API's own
    folder syntax, NOT by
    `_safe`: a directory name of 32 plain characters is a fine path and a secret-shaped one is not
    a reason to refuse every
    report of the machine."""

    project: ProjectSlug
    project_revision: Annotated[int, Field(ge=1, lt=MAX_SEQ)]
    role: Literal["root", "extra"]
    path: str
    ok: bool
    problem: (
        Literal["missing", "not_directory", "unreadable", "symlink", "not_owned", "outside_roots"]
        | None
    ) = None

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        if not folder_ok(value):
            raise ValueError("a folder is an absolute path of plain names")
        return value

    @model_validator(mode="after")
    def _ok_or_problem(self) -> "ReportFolder":
        if self.ok != (self.problem is None):
            raise ValueError("a folder is ok, or has exactly one problem")
        return self


class ReportExecutors(_Strict):
    """What can execute an agent action on the machine (CL-131): the user unit of an ordinary
    action, the unit of a create and the launch timer (enabled). null: the lookup itself failed (no
    user manager, no answer), never "not installed". Advisory: it is only ever shown."""

    ordinary: bool | None
    create: bool | None
    launcher: bool | None


class _ReportBody(_Strict):
    """What v1 and v2 share (everything but the version and the folders)."""

    seq: Annotated[int, Field(ge=1, lt=MAX_SEQ)]
    observed_at: str
    doctor_version: Version
    host: ReportHost
    herdr: ReportHerdr
    docker: ReportDocker
    tailscale: ReportTailscale
    tools: Annotated[list[ReportTool], Field(max_length=MAX_TOOLS)] = []
    executors: ReportExecutors | None = None  # CL-131: an older doctor does not send it
    twg: ReportTwg | None = None  # CL-259 step 5: an older doctor does not send it (unknown)

    @field_validator("observed_at")
    @classmethod
    def _observed(cls, value: str) -> str:
        try:
            parse_iso(value)
        except ValueError:
            raise ValueError("observedAt must be an ISO time") from None
        return value

    @model_validator(mode="after")
    def _bounds(self) -> "_ReportBody":
        seen: set[tuple[str, str]] = set()
        per_tool: dict[str, int] = {}
        for tool in self.tools:
            key = (tool.tool, tool.profile)
            if key in seen:
                raise ValueError("a tool profile appears twice")
            seen.add(key)
            per_tool[tool.tool] = per_tool.get(tool.tool, 0) + 1
            if per_tool[tool.tool] > MAX_PROFILES_PER_TOOL:
                raise ValueError("too many profiles of one tool")
        return self

    def content(self) -> dict[str, Any]:
        """What the report SAYS, without its counter, its clock and the label that is ignored."""
        body = self.model_dump(mode="json", by_alias=True)
        for key in ("seq", "observedAt"):
            body.pop(key)
        body["host"].pop("label")
        if body.get("executors") is None:
            body.pop(
                "executors", None
            )  # a report without it hashes as before: no extra `host.reported`
        if body.get("twg") is None:
            body.pop("twg", None)  # the same for twg
        return body


class HostReport(_ReportBody):
    """Version 1. A `folders` key is refused as any unknown key is (v2 has it)."""

    v: Literal[1]


class HostReportV2(_ReportBody):
    """Version 2 (O7): v1 plus the machine's check of the folders of the projects it was asked
    about."""

    v: Literal[2]
    folders: Annotated[list[ReportFolder], Field(max_length=MAX_FOLDERS)]

    @model_validator(mode="after")
    def _folders_once(self) -> "HostReportV2":
        seen = {(f.project, f.path) for f in self.folders}
        if len(seen) != len(self.folders):
            raise ValueError("a folder appears twice")
        return self


class HostReportIn(RootModel[Annotated[HostReport | HostReportV2, Field(discriminator="v")]]):
    """What a doctor may send: a v1 or a v2 report, told apart by `v` (anything else is a 400)."""

    @model_validator(mode="before")
    @classmethod
    def _version_is_an_integer(cls, data: Any) -> Any:
        # `true` and `1.0` equal 1 to a Literal, even in strict mode: the type comes first
        if isinstance(data, dict) and type(data.get("v")) is not int:
            raise ValueError("v must be an integer")
        return data


class HostSettingsResponse(Response):
    """CL-118: what the owner decided for the machine, and nothing else of the installation. `null`
    = crewhub says nothing: the host leaves its file as it is."""

    gate_slots: int | None
    light_slots: int | None


# -- the Tools read model (A) -------------------------------------------------------------------


class ToolKeyOut(Response):
    fingerprint: str
    created_at: str
    revoked_at: str | None
    last_used_at: str | None


class ToolOut(Response):
    tool: str
    profile: str
    installed: bool | None
    version: str | None
    auth: str | None
    auth_method: str | None
    providers: list[str]
    capabilities: list[str]
    error_code: str | None


class HerdrSessionOut(Response):
    """A stored session of a host's herdr, as the Tools page reads it back. A response model of its
    own (CL-610.12): a read must never run the report's input rule on a value that was stored before
    that rule widened."""

    name: str
    running: bool


class HerdrOut(Response):
    installed: bool | None
    version: str | None
    sessions: list[HerdrSessionOut]


class SoftwareOut(Response):
    installed: bool | None
    version: str | None


class TailscaleOut(SoftwareOut):
    serving: bool


class TwgOut(Response):
    installed: bool | None  # null: the machine's report did not say (an older doctor)


class MachineToolsOut(Response):
    """CL-768 (one device): THIS install's computer, as `GET /api/tools` shows it. `id` and `keys`
    are for Revoke (the owner: a leaked key must be revocable); no label, no list of computers."""

    id: str
    disabled: bool = False  # switched off by the owner: it cannot start leads (canStartLeads)
    folders_only: bool = (
        False  # until slice 6: the container road's folder reporter (no tools; warn before Revoke)
    )
    received_at: str | None
    observed_at: str | None
    stale: bool
    doctor_version: str | None
    os: str | None
    arch: str | None
    herdr: HerdrOut | None
    docker: SoftwareOut | None
    tailscale: TailscaleOut | None
    twg: TwgOut | None = None
    tools: list[ToolOut]
    keys: list[ToolKeyOut]


class ToolsResponse(Response):
    v: Literal[2] = 2  # CL-768: one machine instead of a list of hosts
    machine: MachineToolsOut | None  # null: this install has no computer of its own enrolled yet
    others: int = 0  # the count of other recorded hosts (never shown, never used): the notice


# -- the folders: what the host is asked (H) and what the page shows (A)
# ----------------------------


class HostFolderOut(Response):
    project: str
    project_revision: int
    role: Literal["root", "extra"]
    path: str


class HostFoldersResponse(Response):
    folders: list[HostFolderOut]
    truncated: bool  # more folders than one report may carry: the first MAX_FOLDERS are listed


class ProjectFolderOut(Response):
    """One folder of a project and where its check stands: `unchecked` is also a void check (the
    folders changed since,
    or another host) and a folder nobody checked yet. Never a host path beyond the folder's own."""

    role: Literal["root", "extra"]
    path: str
    state: Literal["ok", "problem", "unchecked"]
    problem: (
        Literal["missing", "not_directory", "unreadable", "symlink", "not_owned", "outside_roots"]
        | None
    )
    observed_at: str | None


class ProjectFoldersResponse(Response):
    folders: list[ProjectFolderOut]


def json_schema() -> dict[str, Any]:
    """The JSON Schema of a report, v1 or v2 (what a doctor may send): `docs/host-
    report.schema.json`."""
    return HostReportIn.model_json_schema(by_alias=True)


if __name__ == "__main__":  # cd services/api && uv run python -m crewhub_loops.contracts.hosts
    import json

    print(json.dumps(json_schema(), indent=2, sort_keys=True))
