"""Resolve a human's Intake entry points without granting any operation.

Every page of the web asks this, so it only reads: no write transaction, and none of the
plugin's own checks, which may take long. A tab therefore says what a role and the reviewed
declaration allow. The page or the command behind it rechecks everything, those checks included,
and says so when it refuses.
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue, permission_check
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.intake import Destination
from crewhub_loops.contracts.intake_navigation import (
    IntakeDirectoryOut,
    IntakeNoticeOut,
    IntakePage,
    IntakeProjectOut,
)
from crewhub_loops.domain import intake_mark, intake_notices, intake_reopened, write_journal
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_history import InvalidDecisionError, Rule
from crewhub_loops.domain.intake_look import Look
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.plugin_permissions import AccessRequest, PluginPolicy
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import intake_guard

if TYPE_CHECKING:
    from crewhub_loops.plugins.loader import Installed

REFUSED = frozenset({"forbidden", "conflict", "owner_only", "not_found"})


@dataclass(frozen=True, slots=True)
class _Hints(IntakeHost):
    """The same questions for one list, in one read: whether a project's approval stands is asked
    once, and the plugin's own checks are not run."""

    asked: dict[str, tuple["Installed", PluginPolicy, AccessRequest] | None] = field(
        default_factory=dict
    )

    def _active(
        self, tx: Tx, project: str
    ) -> tuple["Installed", PluginPolicy, AccessRequest] | None:
        if project not in self.asked:
            self.asked[project] = IntakeHost._active(self, tx, project)
        return self.asked[project]

    def _run(self, *_: object) -> None:
        return None


def _visible(service: Intake, action: str) -> bool:
    try:
        service.require(action)
    except ApiError as exc:
        if exc.code not in REFUSED:
            raise
        return False
    return True


def _erases(service: Intake) -> bool:
    """A project admin who is no triager reads the page too, only to remove or erase."""
    try:
        return service.require_page()
    except ApiError as exc:
        if exc.code not in REFUSED:
            raise
        return False


def _kinds(service: Intake) -> dict[str, Rule]:
    try:
        return service.class_rules()
    except InvalidDecisionError:  # damaged guardrails: the project stays in the list
        return {}


def standstill(entry: IntakeProjectOut, actor: Principal) -> str | None:
    """Intake keeps a record of every change. While this server cannot, nothing is changed and
    everything stays readable: what each reader can do about it."""
    state = write_journal.status()["state"]
    if state == "on":
        return None
    if actor.is_admin:
        step = (
            "Start crewhub again. If this comes back, read the server log at 'write journal'."
            if state == "failed"
            else f"Take the setting {write_journal.ENV}=off away and start crewhub again."
        )
        return f"Nothing can be changed in Intake: this server keeps no record of changes. {step}"
    if "inbox" in entry.pages or entry.review_targets or "visibility" in entry.pages:
        return "Nothing can be changed in Intake now. An admin of crewhub must solve this."
    return "This cannot be done just now. Try again later."


UNMARKED = (
    "crewhub could not write down that Intake was closed. If an older backup is put back now,"
    " requesters may see the full ticket again. crewhub tries again every hour. Look at the free"
    " space and the rights of the folder; the log of crewhub names it."
)


def cannot_close(actor: Principal) -> str:
    """Showing the requester less is a line in Intake's own history, so without the record of
    changes it waits. What does close now, for who has that page: Intake off for the project."""
    if not actor.is_admin:
        return (
            "This cannot be saved now: crewhub keeps no record of changes. An admin of crewhub can"
            " close it now by switching Intake off for this project."
        )
    return (
        "This cannot be saved now: crewhub keeps no record of changes. To close it now, switch"
        " Intake off for this project. People from outside then read nothing of it any more; a page"
        " they have open closes within a minute, as long as crewhub answers. Switch it on again and"
        " they see only the outcome, until somebody chooses here what they see."
    )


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
            review_keys={},
            waiting=0,
            classified=0,
            held=0,
            second_person_missing=False,
            classes={},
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
    triager = "inbox" in pages
    if not triager and _erases(service):
        pages.insert(1 if "requests" in pages else 0, "inbox")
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
    can_classify = triager and declared("intake.reclassify")
    statuses: tuple[Destination, ...] = ("backlog", "planned")
    return IntakeProjectOut(
        project_id=project,
        slug=slug,
        name=name,
        pages=pages,
        active=True,
        review_targets=targets,
        review_keys={request: store.key_of(tx, project, request) for request in targets},
        waiting=0 if actor.restricted else service.waiting_for_me(),
        classified=service.classified() if "policies" in pages else 0,
        held=service.held() if "policies" in pages else 0,
        second_person_missing=("policies" in pages or triager)
        and not intake_notices.holders(tx, project, "sensitive_reviewer"),
        classes=_kinds(service) if can_classify else {},
        choose=("visibility" in pages or triager) and intake_reopened.to_choose(tx, project),
        can_submit="requests" in pages and declared("intake.submit"),
        can_reply="requests" in pages
        and declared("intake.reply")
        and any(
            permission_catalogue.ceiling("intake.reply", kind) != "-"
            for kind in permission_check.caller_kinds(actor)
        ),
        can_classify=can_classify,
        can_decline=triager and declared("intake.decline"),
        destinations=[
            status for status in statuses if triager and declared("intake.admit", status)
        ],
    )


def nowhere(actor: Principal) -> IntakeDirectoryOut:
    """The directory of somebody without any Intake."""
    if not actor.is_human or actor.via != "session" or actor.bound_user is not None:
        raise ApiError("forbidden", "A human session is required")
    return IntakeDirectoryOut(person_id=actor.id, restricted=actor.restricted, projects=[])


def directory(reader: Tx | Look, actor: Principal, host: IntakeHost) -> IntakeDirectoryOut:
    result = nowhere(actor)
    host = _Hints(host.app, host.context, host.resolve_run)
    tx = cast(Tx, reader)  # only its reading half is used here, and `Look` has no other
    if intake_guard.ID not in tx.verified_plugin_storage:
        return result
    unmarked = actor.is_admin and intake_mark.missing(tx, host.app.db)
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
            entry.standstill = standstill(entry, actor)
            entry.unmarked = UNMARKED if unmarked else None
            result.projects.append(entry)
    if actor.restricted:
        slugs = {p.project_id: p.slug for p in result.projects if "requests" in p.pages}
        result.notices = [
            IntakeNoticeOut(key=key, project=slugs[project], what=what, at=at)
            for key, project, what, at in intake_notices.waiting(tx, actor.id, slugs)
            if what
            in (
                "question",
                "accepted",
                "declined",
                "reply",
                "reply_kept",
                "reply_new",
                "reply_refused",
                "ticket_rejected",
                "ticket_reopened",
            )
        ]
    return result
