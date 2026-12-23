"""Resolve a human's Intake entry points without granting any operation.

List permissions are checked in this transaction. Button hints use the reviewed
declaration only, so opening the directory never executes a proposed admission.
The actual command always rechecks current roles, scope, guards and versions.
"""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue, permission_check
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.intake import Destination
from crewhub_loops.contracts.intake_navigation import (
    IntakeDirectoryOut,
    IntakePage,
    IntakeProjectOut,
)
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import intake_guard

REFUSED = frozenset({"forbidden", "conflict", "owner_only", "not_found"})


def _visible(service: Intake, action: str) -> bool:
    try:
        service.require(action)
    except ApiError as exc:
        if exc.code not in REFUSED:
            raise
        return False
    return True


def _links(
    tx: Tx, actor: Principal, host: IntakeHost, project: str, slug: str, name: str
) -> IntakeProjectOut | None:
    service = Intake(tx, actor, project, host)
    try:
        frozen = service.require_inbox()
    except ApiError as exc:
        if exc.code not in REFUSED:
            raise
        frozen = False
    if frozen:
        return IntakeProjectOut(
            project_id=project,
            slug=slug,
            name=name,
            pages=["inbox"],
            active=False,
            review_targets=[],
            can_submit=False,
            can_reply=False,
            can_classify=False,
            can_decline=False,
            destinations=[],
        )
    pages: list[IntakePage] = []
    targets: list[str] = []
    if _visible(service, "intake.read_own"):
        pages.append("requests")
    if not actor.restricted:
        if _visible(service, "intake.ask"):
            pages.append("inbox")
        try:
            targets = service.review_targets()
        except ApiError as exc:
            if exc.code not in {"forbidden", "conflict"}:
                raise
        if _visible(service, "intake.requester_view"):
            pages.append("visibility")
        if actor.is_admin and _visible(service, "intake.policy_publish"):
            pages.append("policies")
            if actor.id == host.app.settings.owner_user_id and actor.id == host.owner(tx):
                pages.append("notices")
    if not pages and not targets:
        return None
    active = host._active(tx, project)
    if active is None:
        return None
    request = active[2]

    def declared(action: str, destination: Destination | None = None) -> bool:
        rule = request.permission(action, destination)
        return bool(rule and rule.required)

    # The prompts instruct a lead: no page for them while no lead takes part
    if "policies" in pages and declared("intake.classify"):
        if _visible(service, "intake.policy_edit"):
            pages.insert(pages.index("policies") + 1, "prompts")
    statuses: tuple[Destination, ...] = ("backlog", "planned")
    return IntakeProjectOut(
        project_id=project,
        slug=slug,
        name=name,
        pages=pages,
        active=True,
        review_targets=targets,
        can_submit="requests" in pages and declared("intake.submit"),
        can_reply="requests" in pages
        and declared("intake.reply")
        and any(
            permission_catalogue.ceiling("intake.reply", kind) != "-"
            for kind in permission_check.caller_kinds(actor)
        ),
        can_classify="inbox" in pages and declared("intake.reclassify"),
        can_decline="inbox" in pages and declared("intake.decline"),
        destinations=[
            status for status in statuses if "inbox" in pages and declared("intake.admit", status)
        ],
    )


def nowhere(actor: Principal) -> IntakeDirectoryOut:
    """The directory of somebody without any Intake."""
    if not actor.is_human or actor.via != "session" or actor.bound_user is not None:
        raise ApiError("forbidden", "A human session is required")
    return IntakeDirectoryOut(person_id=actor.id, restricted=actor.restricted, projects=[])


def directory(tx: Tx, actor: Principal, host: IntakeHost) -> IntakeDirectoryOut:
    result = nowhere(actor)
    if intake_guard.ID not in tx.verified_plugin_storage:
        return result
    # Every project where it is on, or was. `_links` asks the one reader of roles what the caller
    # may do
    for row in tx.query(
        "SELECT p.id,p.slug,p.name FROM projects p JOIN project_plugins s ON s.project_id=p.id"
        " WHERE s.plugin_id=? AND p.archived_at IS NULL ORDER BY p.name,p.id",
        (intake_guard.ID,),
    ):
        try:
            entry = _links(tx, actor, host, row["id"], row["slug"], row["name"])
        except UnavailableError:
            continue
        except ApiError as exc:
            if exc.code not in REFUSED:
                raise
            continue
        if entry is not None:
            result.projects.append(entry)
    return result
