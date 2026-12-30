"""Projects and labels (PLAN §2)."""

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from crewhub_loops.api.body_cap import parse_capped
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.api.serializers import Lookup, label_out, project_out, projects_out
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.authorize import require_admin_or_lead
from crewhub_loops.auth.deps import (
    Principal,
    PrincipalDep,
    require_admin,
    require_owner_or_login,
    require_owner_session,
    require_owner_terminal_login,
    require_reader_or_login,
    require_user,
)
from crewhub_loops.contracts.projects import (
    ArchiveProjectRequest,
    ByRootMatch,
    ByRootResponse,
    CreateLabelRequest,
    CreateProjectRequest,
    DraftSkippedOut,
    EffectiveRoute,
    FeatureOut,
    FeaturesResponse,
    KeyCheckResponse,
    LabelResponse,
    LabelsResponse,
    LeadImpactResponse,
    PatchLabelRequest,
    PatchProjectRequest,
    ProjectDraftsOut,
    ProjectHistoryItem,
    ProjectHistoryResponse,
    ProjectResponse,
    ProjectsResponse,
    PutFeatureRequest,
    ReorderProjectsRequest,
    ReorderProjectsResponse,
    StartOut,
    StartReportRequest,
    StartResponse,
)
from crewhub_loops.domain import automation_drafts, project_starts
from crewhub_loops.domain import features as feature_service
from crewhub_loops.domain import labels as label_service
from crewhub_loops.domain import project_type_store as type_store
from crewhub_loops.domain import projects as project_service
from crewhub_loops.domain.history_names import NamesThen
from crewhub_loops.links import service as links_service
from crewhub_loops.seed.config_loader import linear_team_keys

MOUNT_ORDER = 250  # CL-592.1: where create_app mounts this router (today's order)
AUDIT_DELEGATED = (  # CL-592.1: audit actions with the shared delegated-write evidence
    "features.set",
    "labels.create",
    "labels.delete",
    "labels.patch",
    "projects.archive",
    "projects.create",
    "projects.patch",
    "projects.restore",
)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-689: a person (an admin) switched a project feature: the key, the revision it made and
    # the value, as `feature.global.set`; an agent's delegated write is `features.set` above
    "feature.project.set": {"key", "revision", "value"},
    # CL-529: the owner's click on "Clone now" queued the clone for the computer with the folder
    "project.start.clone": {"branch", "owner", "repo"},
    "project.start.report": {"branch", "head", "owner", "repo", "word"},
    # CL-500: a project was made to start from a repo; the lead's start reported how the clone went
    # (the closed word only: never a path, a URL or output)
    "project.start.set": {"branch", "owner", "repo"},
    # CL-514: a person set the computer that holds a project's folders (host ids, no path). CL-768:
    # nothing writes it any more (one device); the declaration stays for the rows already stored.
    "projects.folders_host": {"after", "before", "projectSlug", "revision"},
    # CL-242: the crewhub lead sets a project's lead with its own admin key (the door of
    # `projects.update_project`): who, which project, the lead before and after, the revision it
    # made. The delegated road writes `projects.patch` as before.
    "projects.lead": {"after", "before", "projectSlug", "reportCommentsHanded", "revision"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        ("POST", "/api/projects"),
        ("POST", "/api/projects/{slug}/archive"),
        ("PUT", "/api/projects/{slug}/features"),
        ("POST", "/api/projects/{slug}/restore"),
        # CL-529: the owner's signed-in click only
        ("POST", "/api/projects/{slug}/start/clone"),
    ],
    "project_admin_right": [
        ("POST", "/api/labels"),
        ("DELETE", "/api/labels/{label_id}"),
        ("PATCH", "/api/labels/{label_id}"),
        ("PATCH", "/api/projects/{slug}"),
        ("POST", "/api/projects/{slug}/labels"),
        ("DELETE", "/api/projects/{slug}/labels/{label_id}"),
        ("PATCH", "/api/projects/{slug}/labels/{label_id}"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "pairing": [
        # CL-500: the clone's report of `crewhub lead new` (the route also takes the
        # owner's session)
        ("POST", "/api/projects/{slug}/start/report"),
        # CL-500: `lead new` reads the start with the same login
        ("GET", "/api/projects/{slug}/start"),
        # CL-528: which project has this root folder (the owner's login only)
        ("GET", "/api/projects/by-root"),
    ],
    "viewer_read": [
        ("GET", "/api/projects"),
        ("GET", "/api/projects/{slug}"),
        ("GET", "/api/projects/{slug}/features"),
    ],
    "login_read": [
        ("GET", "/api/projects/by-root"),
        ("GET", "/api/projects/{slug}/start"),
    ],
}
router = APIRouter(prefix="/api")


def _known_types(state: StateDep) -> frozenset[str]:
    """The ids a NEW project may take: the built-in types and the live made ones (CL-377)."""
    return type_store.selectable_ids(state.db, state.settings.config_dir, skills_dir())


def _reserved(state: StateDep) -> frozenset[str]:
    """The host's Linear team keys (`ABC-1` must stay a Linear reference): CHL_LINEAR_TEAMS and the
    seed folder's links.yaml (none built in, CL-491.2)."""
    return linear_team_keys(state.settings.config_dir)


@router.get("/projects")
def list_projects(
    state: StateDep,
    principal: PrincipalDep,
    include_archived: Annotated[bool, Query(alias="includeArchived")] = False,
) -> ProjectsResponse:
    if include_archived and not (principal.is_admin or principal.viewer):
        raise ApiError("forbidden", "Only an admin or a viewer key lists archived projects")
    rows = project_service.list_projects(state.db, include_archived=include_archived)
    return ProjectsResponse(
        projects=projects_out(state.db, rows),
        order_revision=project_service.order_revision(state.db),
        link_types_version=links_service.get_service(state).types_version(),
    )


@router.get("/projects/by-root")
def get_project_by_root(
    folder: Annotated[str, Query(min_length=1, max_length=512)],
    _login: Annotated[Principal, Depends(require_owner_terminal_login)],
    state: StateDep,
    real: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
) -> ByRootResponse:
    """CL-528: which project has `folder` as its root folder, for the owner's terminal login
    ONLY (`crewhub lead start` holds the project-lead skill back from a root whose clone is
    still to come). `real` is the same folder resolved on that computer (optional; either value may
    match the stored root). ONE match `{slug, startState}` or `match: null`, never a list; two
    projects with that root are 409 `ambiguous_root`; the folder is not echoed.
    Declared before `/projects/{slug}`."""
    found = project_starts.by_root(state.db, folder, real)
    return ByRootResponse(match=None if found is None else ByRootMatch.model_validate(found))


@router.get("/projects/key-check", dependencies=[Depends(require_admin)])
def key_check(key: Annotated[str, Query(max_length=32)], state: StateDep) -> KeyCheckResponse:
    """What the create form shows while the admin types a key: format, reserved (Linear), taken."""
    return KeyCheckResponse(**project_service.key_check(state.db, key, _reserved(state)))


@router.put("/projects/order", dependencies=[Depends(require_admin)])
def reorder_projects(
    body: ReorderProjectsRequest,
    principal: Annotated[Principal, Depends(require_admin)],
    state: StateDep,
) -> ReorderProjectsResponse:
    """The admin's order of the active projects (the default; each person's own order wins).
    Compare-and-swap."""
    revision = project_service.reorder_projects(
        state.db, state.bus, actor_id=principal.id, revision=body.order_revision, slugs=body.slugs
    )
    return ReorderProjectsResponse(
        projects=projects_out(state.db, project_service.list_projects(state.db)),
        order_revision=revision,
    )


@router.post("/projects", status_code=201)
def create_project(
    body: CreateProjectRequest,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> ProjectResponse:
    if body.install_drafts:  # CL-437: refused before anything is made
        if not principal.is_admin:
            raise ApiError("forbidden", "Only an admin installs the type's draft rules")
        if not body.type:
            raise ApiError(
                "validation_error",
                "Choose a project type first: the draft rules belong to a type",
                {"field": "installDrafts", "reason": "needs_type"},
            )
    start_from = None
    if body.start_from is not None:  # CL-500: refused before anything is made
        if not principal.is_admin:
            raise ApiError("forbidden", "Only an admin starts a project from a repo")
        if body.root_folder is None:
            raise ApiError(
                "validation_error",
                "A project that starts from a repo needs a root folder",
                {"field": "rootFolder"},
            )
        start_from = project_starts.parse_start_from(body.start_from.repo, body.start_from.branch)
    row = project_service.create_project(
        state.db,
        bus=state.bus,
        actor_id=principal.id,
        authorization=principal,
        owner_user_id=state.settings.owner_user_id,
        slug=body.slug,
        key=body.key,
        name=body.name,
        lead_id=body.lead_id,
        herdr_session=body.herdr_session,
        color=body.color,
        icon=body.icon,
        description=body.description,
        root_folder=body.root_folder,
        type=body.type,
        known_types=_known_types(state),
        reserved=_reserved(state),
        strict_lead=True,
        after_commit=links_service.get_service(state).refresh_ticket_prefixes,
        start_from=start_from,
    )
    installed = None
    if body.install_drafts:
        # the SAME install function and validator as the Automations tab's button, after the project
        # exists; whatever it refuses is reported, never undone: the project stays
        try:
            installed = ProjectDraftsOut.model_validate(
                automation_drafts.install(
                    state.db,
                    state.bus,
                    principal=principal,
                    slug=body.slug,
                    config_dir=state.settings.config_dir,
                    skills_dir=skills_dir(),
                )
            )
        except ApiError as refused:  # the project exists; the result page says why no draft came
            installed = ProjectDraftsOut(
                created=[], skipped=[DraftSkippedOut(name="*", reason=refused.message)]
            )
    return ProjectResponse(project=project_out(state.db, Lookup(state.db), row), drafts=installed)


@router.get("/projects/{slug}/start")
def get_project_start(
    slug: str, principal: Annotated[Principal, Depends(require_reader_or_login)], state: StateDep
) -> StartResponse:
    """CL-500: the repo the project starts from and how the clone went; `start: null` when the
    project was not made from a repo. An agent outside the project gets the 404 of a missing one.
    Also read by the owner's terminal login (`crewhub lead new`), which is a person here."""
    found = project_starts.read_start(
        state.db,
        slug,
        reader_id=principal.id,
        human=principal.is_human or principal.kind == "pairing",
        operator=principal.is_operator,
    )
    return StartResponse(start=None if found is None else StartOut.model_validate(found))


MAX_START_REPORT_BYTES = 512


@router.post("/projects/{slug}/start/report")
async def report_project_start(
    slug: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_owner_or_login)],
    state: StateDep,
) -> StartResponse:
    """CL-500: `crewhub lead new` says how the clone went. The OWNER only: the owner's terminal
    login or the owner's web session; no agent key, no admin key. At most 512 bytes, ONE closed
    word."""
    body = await parse_capped(request, StartReportRequest, MAX_START_REPORT_BYTES)
    stored = await state.db.workers.run_in_threadpool(
        project_starts.report,
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        word=body.word,
        branch=body.branch,
        head=body.head,
        owner_user_id=state.settings.owner_user_id,
    )
    return StartResponse(start=StartOut.model_validate(stored))


@router.post("/projects/{slug}/start/clone")
async def clone_project_now(
    slug: str,
    principal: Annotated[Principal, Depends(require_owner_session)],
    state: StateDep,
) -> StartResponse:
    """CL-529: "Clone now". The OWNER's signed-in click is the confirmation: it queues ONE
    `git.clone` host task for the computer that holds the project's root folder, with the values of
    the project's start row (there is no request body). A start that is pending, stopped or failed;
    a second click while one is waiting is 409."""
    stored = await state.db.workers.run_in_threadpool(
        project_starts.start_clone,
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
    )
    return StartResponse(start=StartOut.model_validate(stored))


@router.get("/projects/{slug}", dependencies=[Depends(require_user)])
def get_project(slug: str, state: StateDep) -> ProjectResponse:
    """An archived project resolves too: its Board and List load through this."""
    row = project_service.get_project(state.db, slug)
    return ProjectResponse(project=project_out(state.db, Lookup(state.db), row))


@router.patch("/projects/{slug}")
def patch_project(
    slug: str,
    body: PatchProjectRequest,
    principal: Annotated[Principal, Depends(require_user)],
    state: StateDep,
) -> ProjectResponse:
    """One transaction, one compare-and-swap on `revision`. Absent = unchanged; `null` clears
    `herdrSession`, `color`, `icon` and `rootFolder` only. The release repo and its scheme are
    not project fields any more: sending one is a 400 that points at the repos of the project."""
    sent = body.model_fields_set
    for column, field in (("release_scheme", "releaseScheme"), ("release_repo", "releaseRepo")):
        if column in sent:
            raise ApiError(
                "validation_error",
                "The release repo and its scheme are set on the repos of the project",
                {"field": field, "reason": "moved", "use": f"/api/projects/{slug}/repos"},
            )
    release = {
        column: getattr(body, column)
        for column in project_service.RELEASE_COLUMNS
        if column in sent
    }
    row = project_service.update_project(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        revision=body.revision,
        name=body.name,
        key=body.key,
        lead_id=body.lead_id,
        herdr_session=body.herdr_session if "herdr_session" in sent else project_service.UNSET,
        color=body.color if "color" in sent else project_service.UNSET,
        icon=body.icon if "icon" in sent else project_service.UNSET,
        description=body.description,
        root_folder=body.root_folder if "root_folder" in sent else project_service.UNSET,
        type=body.type if "type" in sent else project_service.UNSET,
        known_types=_known_types(state),
        extra_folders=body.extra_folders,
        release=release,
        reserved=_reserved(state),
        after_commit=links_service.get_service(state).refresh_ticket_prefixes,
    )
    return ProjectResponse(project=project_out(state.db, Lookup(state.db), row))


@router.post("/projects/{slug}/archive")
def archive_project(
    slug: str,
    body: ArchiveProjectRequest,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> ProjectResponse:
    """Archive: read-only and out of every list. 409 `project_protected` (the Inbox),
    `project_open_tickets {openTickets}`, `project_lead_live {lead}` (CL-542),
    `project_busy {deliveries, draftRelease}` (work in flight), `version_conflict`."""
    row = project_service.archive_project(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        authorization=principal,
        owner_user_id=state.settings.owner_user_id,
        revision=body.revision,
    )
    return ProjectResponse(project=project_out(state.db, Lookup(state.db), row))


@router.post("/projects/{slug}/restore")
def restore_project(
    slug: str,
    body: ArchiveProjectRequest,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> ProjectResponse:
    """Restore: writes reopen. Nothing is replayed: no delivery is requeued, no ticket reopened."""
    row = project_service.restore_project(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        authorization=principal,
        owner_user_id=state.settings.owner_user_id,
        revision=body.revision,
    )
    return ProjectResponse(project=project_out(state.db, Lookup(state.db), row))


@router.get("/projects/{slug}/lead-impact", dependencies=[Depends(require_admin)])
def lead_impact(
    slug: str, lead_id: Annotated[str, Query(alias="leadId", max_length=64)], state: StateDep
) -> LeadImpactResponse:
    """What changing the lead would touch: nothing that exists (future routing only), plus what it
    would meet."""
    impact = project_service.lead_impact(state.db, slug, lead_id)
    return LeadImpactResponse(
        **{**impact, "effective_session": EffectiveRoute(**impact["effective_session"])}
    )


@router.get("/projects/{slug}/history", dependencies=[Depends(require_admin)])
def project_history(
    slug: str,
    state: StateDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=32)] = None,
) -> ProjectHistoryResponse:
    """The project's audit events (project, repo and label changes), newest first, with old and new
    values."""
    before = None
    if cursor is not None:
        if not cursor.isdigit():
            raise ApiError("validation_error", "Invalid cursor", {"field": "cursor"})
        before = int(cursor)
    rows, next_seq = project_service.project_history(state.db, slug, limit=limit, before_seq=before)
    lookup = Lookup(state.db)
    payloads = [project_service.history_payload(row) for row in rows]
    leads = [
        {v for side in ("old", "new") if isinstance(v := p.get(side, {}).get("leadId"), str)}
        for p in payloads
    ]
    names = NamesThen(state.db, {str(row["actor_id"]) for row in rows}.union(*leads))
    items = []
    for row, payload, of_line in zip(rows, payloads, leads, strict=True):
        items.append(
            ProjectHistoryItem(
                seq=row["seq"],
                ts=row["ts"],
                actor=lookup.then(str(row["actor_id"]), row["ts"], names),
                type=row["type"],
                changed=[str(c) for c in payload.get("changed", [])],
                old=payload.get("old", {}),
                new=payload.get("new", {}),
                leads={
                    v: lookup.then(v, row["ts"], names)
                    for v in sorted(of_line)
                    if names.at(v, row["ts"])
                },
            )
        )
    return ProjectHistoryResponse(
        items=items, next_cursor=None if next_seq is None else str(next_seq)
    )


def _features_out(state: StateDep, slug: str) -> FeaturesResponse:
    project = project_service.get_project(state.db, slug)
    return FeaturesResponse(
        features=[
            FeatureOut(
                key=f.feature.key,
                label=f.feature.label,
                type=f.feature.type,
                value=f.value,
                default=f.feature.default,
                minimum=f.feature.minimum if f.feature.type == "int" else None,
                maximum=f.feature.maximum if f.feature.type == "int" else None,
                revision=f.revision,
                updated_at=f.updated_at,
                updated_by=f.updated_by,
            )
            for f in feature_service.list_features(state.db, str(project["id"]))
        ]
    )


@router.get("/projects/{slug}/features", dependencies=[Depends(require_user)])
def get_features(slug: str, state: StateDep) -> FeaturesResponse:
    """The project's feature flags (every registered key).

    `revision` 0 means never set: the default applies."""
    return _features_out(state, slug)


MAX_FEATURE_BODY_BYTES = 8 * 1024


@router.put("/projects/{slug}/features")
async def put_feature(
    slug: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin_or_lead)],
    state: StateDep,
) -> FeaturesResponse:
    """Admin: set one feature. Compare-and-swap on `revision` (409 `version_conflict`).

    The body is a few bytes: capped at 8 KiB before it is parsed (413), declared or streamed."""
    body = await parse_capped(request, PutFeatureRequest, MAX_FEATURE_BODY_BYTES)
    await state.db.workers.run_in_threadpool(
        feature_service.set_feature,
        state.db,
        state.bus,
        slug,
        body.key,
        body.value,
        revision=body.revision,
        actor_id=principal.id,
        authorization=principal,
        owner_user_id=state.settings.owner_user_id,
    )
    return _features_out(state, slug)


def _labels_out(state: StateDep, rows: list[sqlite3.Row], principal: Principal) -> LabelsResponse:
    """The label list; only an admin sees `usage` (the tickets carrying each label)."""
    usage = (
        label_service.label_usage(state.db, [str(r["id"]) for r in rows])
        if principal.is_admin
        else None
    )
    return LabelsResponse(
        labels=[label_out(r, None if usage is None else usage.get(str(r["id"]), 0)) for r in rows]
    )


def _label_out(state: StateDep, row: sqlite3.Row) -> LabelResponse:
    usage = label_service.label_usage(state.db, [str(row["id"])]).get(str(row["id"]), 0)
    return LabelResponse(label=label_out(row, usage))


@router.get("/projects/{slug}/labels")
def list_labels(
    slug: str, state: StateDep, principal: Annotated[Principal, Depends(require_user)]
) -> LabelsResponse:
    project = project_service.get_project(state.db, slug)
    return _labels_out(state, label_service.list_labels(state.db, str(project["id"])), principal)


@router.get("/labels")
def list_global_labels(
    state: StateDep,
    principal: Annotated[Principal, Depends(require_user)],
    scope: Annotated[Literal["global"], Query()] = "global",
) -> LabelsResponse:
    return _labels_out(state, label_service.list_global_labels(state.db), principal)


@router.post("/projects/{slug}/labels", status_code=201)
def create_label(
    state: StateDep,
    slug: str,
    body: CreateLabelRequest,
    principal: Annotated[Principal, Depends(require_user)],
) -> LabelResponse:
    row = label_service.create_label_admin(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        name=body.name,
        color=body.color,
        project_slug=slug,
    )
    return _label_out(state, row)


@router.post("/labels", status_code=201)
def create_global_label(
    state: StateDep,
    body: CreateLabelRequest,
    principal: Annotated[Principal, Depends(require_user)],
) -> LabelResponse:
    row = label_service.create_label_admin(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        name=body.name,
        color=body.color,
    )
    return _label_out(state, row)


def _patch_label(
    state: StateDep, principal: Principal, label_id: str, body: PatchLabelRequest, slug: str | None
) -> LabelResponse:
    row = label_service.update_label(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        label_id=label_id,
        revision=body.revision,
        name=body.name,
        color=body.color,
        project_slug=slug,
    )
    return _label_out(state, row)


@router.patch("/projects/{slug}/labels/{label_id}")
def patch_label(
    state: StateDep,
    slug: str,
    label_id: str,
    body: PatchLabelRequest,
    principal: Annotated[Principal, Depends(require_user)],
) -> LabelResponse:
    return _patch_label(state, principal, label_id, body, slug)


@router.patch("/labels/{label_id}")
def patch_global_label(
    state: StateDep,
    label_id: str,
    body: PatchLabelRequest,
    principal: Annotated[Principal, Depends(require_user)],
) -> LabelResponse:
    return _patch_label(state, principal, label_id, body, None)


@router.delete("/projects/{slug}/labels/{label_id}", status_code=204)
def delete_label(
    state: StateDep,
    slug: str,
    label_id: str,
    revision: Annotated[int, Query()],
    principal: Annotated[Principal, Depends(require_user)],
) -> Response:
    label_service.delete_label(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        label_id=label_id,
        revision=revision,
        project_slug=slug,
    )
    return Response(status_code=204)


@router.delete("/labels/{label_id}", status_code=204)
def delete_global_label(
    state: StateDep,
    label_id: str,
    revision: Annotated[int, Query()],
    principal: Annotated[Principal, Depends(require_user)],
) -> Response:
    label_service.delete_label(
        state.db,
        state.bus,
        actor_id=principal.id,
        owner_user_id=state.settings.owner_user_id,
        authorization=principal,
        label_id=label_id,
        revision=revision,
    )
    return Response(status_code=204)
