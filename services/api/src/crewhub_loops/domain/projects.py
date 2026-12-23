"""Projects: lookup, listing with counts, admin edits, creation (seed and tests)."""

import json
import sqlite3
from collections.abc import Callable, Collection
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.auth.write_catalogue import Approval
from crewhub_loops.contracts.common import STATUSES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, delivery_wait, request_ends, role_asks
from crewhub_loops.domain.common import (
    Reader,
    get_principal,
    is_tutorial_project,
    require_assignable,
    require_lead_agent,
    require_not_external_lead,
    strip_control,
)
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.folders import extra_folders_of, validate_extra_folders, validate_folder
from crewhub_loops.domain.project_rules import (
    DESCRIPTION_MAX,
    NAME_MAX,
    PROJECT_KEY_RE,  # noqa: F401  (kept importable from here)
    PROJECT_SLUG_RE,  # noqa: F401
    key_format_ok,
    validate_color,
    validate_icon,
    validate_project_key,
    validate_session,
    validate_slug,
)
from crewhub_loops.domain.project_starts import StartFrom, set_start_tx
from crewhub_loops.domain.repos import Repo, release_target_of
from crewhub_loops.domain.rights import (
    require_human,
    require_human_or_project_admin,
)
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.write_journal import approval
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, utcnow

INBOX_SLUG = "inbox"
# The quick-ask receiver "the Inbox": the neutral wire token is "inbox" (the Inbox project's own
# slug); "g-man" is the OLD word, still accepted for one release so a browser tab opened before the
# deploy keeps working. REMOVE "g-man" next release (CL-267).
INBOX_TARGETS = ("inbox", "g-man")
ORDER_REVISION_KEY = "project_order_revision"
UNSET: Any = object()  # "not sent": an explicit `None` is a value (it clears a nullable field)


def quick_ask_slug(target: str) -> str:
    """The project slug a quick-ask `target` stands for: either wire word for the Inbox is the Inbox
    project; anything else is a slug."""
    return INBOX_SLUG if target in INBOX_TARGETS else target


def get_project(reader: Reader, slug: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM projects WHERE slug = ?", (slug,))
    if row is None:
        raise ApiError("not_found", "Project not found")
    return row


def get_project_by_id(reader: Reader, project_id: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM projects WHERE id = ?", (project_id,))
    if row is None:
        raise ApiError("not_found", "Project not found")
    return row


def list_projects(reader: Reader, *, include_archived: bool = False) -> list[sqlite3.Row]:
    where = "" if include_archived else " WHERE archived_at IS NULL"
    return reader.query(f"SELECT * FROM projects{where} ORDER BY sort, key")  # noqa: S608


def release_target(reader: Reader, project: sqlite3.Row) -> Repo | None:
    """The repo the project releases from (owner, name, default branch, scheme), or `None`: the
    one reader of "how does this project release". A release keeps its own snapshot of it, taken
    when the draft is made (`domain/releases.py`)."""
    return release_target_of(reader, str(project["id"]))


def ticket_counts(reader: Reader, project_id: str) -> dict[str, int]:
    """Tickets per status (archived ones excluded); every status is present."""
    counts: dict[str, int] = dict.fromkeys(STATUSES, 0)
    rows = reader.query(
        "SELECT status, count(*) AS n FROM tickets WHERE project_id = ? AND archived_at IS NULL"
        " AND parent_id IS NULL GROUP BY status",
        (project_id,),
    )
    for row in rows:
        counts[str(row["status"])] = int(row["n"])
    return counts


def project_is_archived(row: sqlite3.Row) -> bool:
    """The one test of "archived": `require_active_project` refuses on it, and the feature
    catalogue's `can_change` reads it, so the screen and the write cannot disagree."""
    return row["archived_at"] is not None


def require_active_project(reader: Reader, project_id: str) -> sqlite3.Row:
    """The project, or 409 `project_archived`: the one guard of every write in a project (tickets,
    comments, links, attachments, progress, labels, milestones, features, releases, requeue)."""
    row = get_project_by_id(reader, project_id)
    if project_is_archived(row):
        raise ApiError("project_archived", "This project is archived")
    return row


def _clean_name(name: str) -> str:
    cleaned = strip_control(name).strip()
    if not 1 <= len(cleaned) <= NAME_MAX:
        raise ApiError("validation_error", "Invalid project name", {"field": "name"})
    return cleaned


def _clean_description(text: str) -> str:
    cleaned = strip_control(text).strip()
    if len(cleaned) > DESCRIPTION_MAX:
        raise ApiError("validation_error", "The description is too long", {"field": "description"})
    return cleaned


def all_keys(reader: Reader) -> set[str]:
    """Every project key that exists, archived projects included (a key is never reused)."""
    return {str(r["key"]) for r in reader.query("SELECT key FROM projects")}


def key_check(reader: Reader, key: str, reserved: Collection[str]) -> dict[str, Any]:
    """What the create form shows while the admin types: `{key, valid, reserved, taken}`."""
    valid = key_format_ok(key)
    return {
        "key": key,
        "valid": valid,
        "reserved": valid and key in reserved,
        "taken": valid and key in all_keys(reader),
    }


# The actions that a change of the roles follows here, for the write journal.
CREATE_ARCHIVE = approval("project.create_archive")
LEAD = approval("project.lead")


def create_project_tx(
    tx: Tx,
    *,
    slug: str,
    key: str,
    name: str,
    lead_id: str,
    herdr_session: str | None = None,
    sort: int = 0,
    actor_id: str | None = None,
    color: str | None = None,
    icon: str | None = None,
    description: str = "",
    root_folder: str | None = None,
    reserved: Collection[str] = frozenset(),
    strict_lead: bool = False,
    authorization: Any = None,
    type: str | None = None,
    known_types: Collection[str] = frozenset(),
    start_from: StartFrom | None = None,
    action: Approval,
) -> str:
    """The body of `create_project`, in the caller's transaction (the New project wizard makes the
    lead agent in the same one). Returns the new project's id."""
    validate_slug(slug)
    now = now_iso()
    if actor_id is not None:
        require_human(tx, actor_id, admin=True, authorization=authorization)
    validate_project_key(key, reserved, all_keys(tx))
    if strict_lead:
        require_lead_agent(tx, lead_id)
    else:
        require_assignable(tx, lead_id, "leadId")
        require_not_external_lead(get_principal(tx, lead_id))
    if tx.query_one("SELECT 1 FROM projects WHERE slug = ?", (slug,)):
        raise ApiError("exists", "A project with this slug already exists", {"field": "slug"})
    if herdr_session is not None:
        validate_session(herdr_session)
    if color is not None:
        validate_color(color)
    if icon is not None:
        validate_icon(icon)
    if root_folder is not None:
        # the same rule as the PATCH; the folder itself is checked on the host
        validate_folder(root_folder)
    if type is not None:
        validate_project_type(type, known_types)
    project_id = new_id(PREFIXES["project"])
    clean_name = _clean_name(name)
    text = _clean_description(description)
    if sort == 0:  # a new project goes last in the admin order
        row = tx.query_one("SELECT COALESCE(MAX(sort), 0) AS top FROM projects")
        sort = int(row["top"]) + 1 if row is not None else 1
    tx.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, herdr_session, color, icon,"
        " description, root_folder, type, sort, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            project_id,
            slug,
            key,
            clean_name,
            lead_id,
            herdr_session,
            color,
            icon,
            text,
            root_folder,
            type,
            sort,
            now,
            now,
        ),
    )
    # CL-498 (the owner, Q2): release reports are ON for every new project; an admin switches the
    # flag off on the Features page. The row is written here, in the transaction of the project's
    # INSERT.
    tx.execute(
        "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
        " VALUES (?, 'release_report', 'true', 1, ?, ?)",
        (project_id, now, actor_id or lead_id),
    )
    if start_from is not None:
        # CL-500: the repo row and the start row belong to the project: one transaction, or none
        if actor_id is None or root_folder is None:
            raise ApiError(
                "validation_error",
                "A project that starts from a repo needs a root folder",
                {"field": "rootFolder"},
            )
        set_start_tx(tx, project_id, start_from, actor_id=actor_id)
    if actor_id is not None:
        initial: dict[str, Any] = {"name": clean_name, "key": key, "leadId": lead_id}
        for field, value in (
            ("herdrSession", herdr_session),
            ("color", color),
            ("icon", icon),
            ("description", text),
            ("rootFolder", root_folder),
            ("type", type),
        ):
            if value:
                initial[field] = value
        delegations.emit(
            tx,
            "project.created",
            actor_id=actor_id,
            project_id=project_id,
            payload={
                "slug": slug,
                "key": key,
                "leadId": lead_id,
                # The initial values, so the History tab renders the creation like any other
                # change.
                "changed": list(initial),
                "old": {},
                "new": initial,
            },
        )
    from crewhub_loops.domain import project_access_seed  # import cycle through features

    project_access_seed.new_project(
        tx, project_id, actor_id=actor_id or "system", saved=now, action=action
    )
    return project_id


@delegated_write("projects.create", "slug")
def create_project(
    db: Database,
    *,
    slug: str,
    key: str,
    name: str,
    lead_id: str,
    herdr_session: str | None = None,
    sort: int = 0,
    bus: Bus | None = None,
    actor_id: str | None = None,
    color: str | None = None,
    icon: str | None = None,
    description: str = "",
    root_folder: str | None = None,
    reserved: Collection[str] = frozenset(),
    strict_lead: bool = False,
    after_commit: Callable[[], None] | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
    type: str | None = None,
    known_types: Collection[str] = frozenset(),
    start_from: StartFrom | None = None,
) -> sqlite3.Row:
    """Create a project (seed, tests and the admin API).

    The admin API passes `actor_id` (a `project.created` event is written, with the initial values
    as its changes), the reserved Linear keys and `strict_lead` (the lead must be an enabled lead
    agent; the seed keeps the looser rule, its Inbox is led by the router). The key and slug rules
    are the shared ones; a duplicate slug or any existing key is 409 `exists`. `root_folder` is
    checked like the PATCH checks it and stored in the same transaction as the project."""
    validate_slug(slug)
    with write_tx(db, bus, after_commit=after_commit) as tx:
        project_id = create_project_tx(
            tx,
            slug=slug,
            key=key,
            name=name,
            lead_id=lead_id,
            herdr_session=herdr_session,
            sort=sort,
            actor_id=actor_id,
            color=color,
            icon=icon,
            description=description,
            root_folder=root_folder,
            type=type,
            known_types=known_types,
            reserved=reserved,
            strict_lead=strict_lead,
            authorization=authorization,
            start_from=start_from,
            action=CREATE_ARCHIVE,
        )
        if actor_id is not None:  # now that the project is there: a new one always has a lead
            role_asks.ask(tx, actor_id, "project.lead", project_id)
    return get_project(db, slug)


# The release settings that live on the project. The repo and its scheme live in `project_repos`.
RELEASE_COLUMNS = ("app_note",)


def _admin_key_without_message(who: Any) -> bool:
    """CL-236: an agent that came in with an ADMIN-scope key and no request message. A call with
    a message (the owner's delegation) and every other agent keep the old road exactly:
    delegation, `require_human_or_project_admin`."""
    from crewhub_loops.auth.deps import Principal

    return (
        isinstance(who, Principal)
        and who.kind == "agent"
        and who.key_scope == "admin"
        and not who.request_message
    )


def validate_project_type(value: str, known: Collection[str]) -> str:
    """CL-294: a type is an id of the closed list; the caller reads the list."""
    if value not in known:
        raise ApiError("validation_error", "Unknown project type", {"field": "type"})
    return value


def _sets_only_the_lead(arguments: dict[str, Any]) -> bool:
    """CL-236: the call changes the project's lead and nothing else (`update_project` then
    lets the crewhub lead's own admin key do it)."""
    who = arguments.get("authorization")
    return (
        _admin_key_without_message(who)
        and arguments.get("lead_id") is not None
        and arguments.get("name") is None
        and arguments.get("key") is None
        and arguments.get("description") is None
        and arguments.get("extra_folders") is None
        and not arguments.get("release")
        and all(
            arguments.get(f, UNSET) is UNSET
            for f in ("herdr_session", "color", "icon", "root_folder", "type")
        )
    )


@delegated_write("projects.patch", "slug", direct=_sets_only_the_lead)
def update_project(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str | None = None,
    revision: int | None = None,
    name: str | None = None,
    key: str | None = None,
    lead_id: str | None = None,
    herdr_session: Any = UNSET,
    color: Any = UNSET,
    icon: Any = UNSET,
    description: str | None = None,
    root_folder: Any = UNSET,
    type: Any = UNSET,
    known_types: Collection[str] = frozenset(),
    extra_folders: list[str] | None = None,
    release: dict[str, str | None] | None = None,
    reserved: Collection[str] = frozenset(),
    after_commit: Callable[[], None] | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Admin edit, one transaction and one compare-and-swap on `projects.revision`.

    `revision` is what the caller saw (the API always sends it; internal callers may leave it out).
    Only the given fields
    change; `herdr_session`, `color`, `icon` and `root_folder` accept an explicit `None` (they
    clear), the others do not.
    - `root_folder` and `extra_folders` are checked for their format only (`domain/folders.py`:
      the API does not see the host); an extra folder is never the root folder;
    - the key changes only while the project has had no ticket at all, checked in the same `BEGIN
    IMMEDIATE` as ticket
      creation (409 `key_in_use`); the slug never changes;
    - the lead must be an enabled lead agent; the change is for *future* routing only (assignments,
    waits and pending
      deliveries stay as they are);
    - an archived project is read-only (409 `project_archived`);
    - `release` maps `app_note` to its new value and marks the one-time release seed as used, so
      a reseed cannot overwrite an admin's choice (the repo and its scheme are in `project_repos`);
    `after_commit` runs once the change is committed, before the event reaches any client (the
    ticket-link prefixes
    follow the project keys through it). A `project.updated` event carries what changed with old and
    new values (none of it is
    sensitive). Nothing is written,
    not even the revision, when nothing changes."""
    wanted: dict[str, Any] = {}
    if name is not None:
        wanted["name"] = name
    if key is not None:
        wanted["key"] = key
    if lead_id is not None:
        wanted["lead_id"] = lead_id
    if description is not None:
        wanted["description"] = description
    for field, value in (
        ("herdr_session", herdr_session),
        ("color", color),
        ("icon", icon),
        ("root_folder", root_folder),
        ("type", type),
    ):
        if value is not UNSET:
            wanted[field] = value
    with write_tx(db, bus, after_commit=after_commit) as tx:
        row = require_active_project(tx, str(get_project(tx, slug)["id"]))
        evidence = {}
        door = False
        # Imported here: `auth.authorize` reaches this module again through `activity`.
        from crewhub_loops.auth.authorize import require_lead

        if (
            actor_id is not None
            and set(wanted) == {"lead_id"}
            and extra_folders is None
            and not release
            and _admin_key_without_message(authorization)
        ):
            # CL-236: the crewhub lead, with its own admin-scope key, may set a project's
            # lead (the new lead is checked below); this door opens for NOTHING else of a
            # project. Any other agent, or a key of another scope, gets `require_lead`'s 403.
            require_lead(
                tx,
                authorization,
                Settings().owner_user_id if owner_user_id is None else owner_user_id,
            )
            door = True
        elif actor_id is not None:
            evidence = require_human_or_project_admin(
                tx,
                actor_id,
                str(row["id"]),
                owner_user_id=owner_user_id,
                authorization=authorization,
            )
            if (
                set(wanted) - {"name", "description", "color", "icon"}
                or extra_folders is not None
                or release
            ):
                if delegations.attribution(tx, actor_id) is None:
                    require_human(tx, actor_id, admin=True)
        apply_project_update(
            tx,
            slug,
            row,
            wanted,
            actor_id=actor_id,
            revision=revision,
            evidence=evidence,
            door=door,
            extra_folders=extra_folders,
            release=release,
            reserved=reserved,
            known_types=known_types,
        )
    return get_project(db, slug)


def _ask_update(
    tx: Tx, actor_id: str, project_id: str, sets: dict[str, Any], *, release: bool, door: bool
) -> None:
    """The roles, for the fields that really change."""
    fields = {f for f in sets if f not in RELEASE_COLUMNS} | ({"release"} if release else set())
    actions = {role_asks.PATCH_FIELDS[f] for f in fields}
    if "project.configure" in actions:
        role_asks.ask(tx, actor_id, "project.configure", project_id)
    if "project.admin_fields" in actions:
        role_asks.ask(tx, actor_id, "project.admin_fields", project_id)
    if "project.lead" in actions:
        if door:
            from crewhub_loops.domain import lead_by_key

            lead_by_key.choose(tx, actor_id, str(sets["lead_id"]), project_id)
        role_asks.ask(tx, actor_id, "project.lead", project_id)


def apply_project_update(
    tx: Tx,
    slug: str,
    row: sqlite3.Row,
    wanted: dict[str, Any],
    *,
    actor_id: str | None,
    revision: int | None,
    evidence: dict[str, Any],
    door: bool,
    extra_folders: list[str] | None = None,
    release: dict[str, str | None] | None = None,
    reserved: Collection[str] = frozenset(),
    known_types: Collection[str] = frozenset(),
) -> bool:
    """The checks and the write of a project edit, in the CALLER's transaction and with no
    authorization of its own (the caller has decided who may): `update_project` for a person or a
    delegation, the approved owner request of a terminal login (CL-246). Compare-and-swap on
    `revision`; `False` when nothing changed."""
    if revision is not None and int(row["revision"]) != revision:
        raise revision_conflict("project", int(row["revision"]))
    sets: dict[str, Any] = {}
    old: dict[str, Any] = {}
    for field, value in wanted.items():
        if field == "name":
            value = _clean_name(value)
        elif field == "description":
            value = _clean_description(value)
        elif field == "herdr_session" and value is not None:
            validate_session(value)
        elif field == "color" and value is not None:
            validate_color(value)
        elif field == "icon" and value is not None:
            validate_icon(value)
        elif field == "root_folder" and value is not None:
            validate_folder(value)
        elif field == "type" and value is not None and value != row["type"]:
            validate_project_type(
                value, known_types
            )  # a project that keeps its (archived) type is not asked again
        elif field == "lead_id":
            require_lead_agent(tx, value)
        elif field == "key" and value != row["key"]:
            others = all_keys(tx) - {str(row["key"])}
            validate_project_key(value, reserved, others)
            tickets = tx.query_one(
                "SELECT count(*) AS n FROM tickets WHERE project_id = ?", (row["id"],)
            )
            # A request already holds a public project key before its ticket exists.
            # The reservation survives an absent package and a declined request.
            if tx.query_one(
                "SELECT 1 FROM sqlite_schema WHERE name='p_intake_requests' AND type='table'"
            ) and tx.query_one(
                "SELECT 1 FROM p_intake_requests WHERE project_id=? LIMIT 1", (row["id"],)
            ):
                raise ApiError("key_in_use", "The key is reserved by an Intake request")
            if tickets is not None and int(tickets["n"]) > 0:
                raise ApiError(
                    "key_in_use",
                    "The key cannot change once the project has had a ticket",
                    {"tickets": int(tickets["n"])},
                )
        if value != row[field]:
            sets[field] = value
            old[field] = row[field]
    if extra_folders is not None or "root_folder" in sets:
        root = sets.get("root_folder", row["root_folder"])
        current = extra_folders_of(row["extra_folders"])
        folders = validate_extra_folders(current if extra_folders is None else extra_folders, root)
        if folders != current:
            sets["extra_folders"] = folders
            old["extra_folders"] = current
    if release:
        if set(release) - set(RELEASE_COLUMNS) or release.get("app_note", "none") is None:
            raise ApiError("validation_error", "Invalid release settings")
        for field, value in release.items():
            if value != row[field]:
                sets[field] = value
                old[field] = row[field]
    marks_seed = bool(release)
    if not sets and not marks_seed:
        return False
    if actor_id is not None:
        _ask_update(tx, actor_id, str(row["id"]), sets, release=marks_seed, door=door)
    from crewhub_loops.domain import restriction  # it reaches this module again

    now = now_iso()
    assignments = [f"{col} = ?" for col in sets]
    params: list[Any] = [dumps(v) if isinstance(v, list) else v for v in sets.values()]
    if marks_seed:
        assignments.append("release_seeded_at = COALESCE(release_seeded_at, ?)")
        params.append(now)
    if sets:
        assignments.append("revision = revision + 1")
        if "root_folder" in sets or "extra_folders" in sets:
            # the machine's check of the old folders is void from this revision on (CL-43 O7);
            # other edits leave it
            assignments.append("folders_revision = revision + 1")
    params += [now, slug]
    who, pid = actor_id or "system", str(row["id"])
    if "lead_id" in sets:
        restriction.roles_settled(tx, str(sets["lead_id"]), pid, actor_id=who, action=LEAD)
    tx.execute(
        f"UPDATE projects SET {', '.join(assignments)}, updated_at = ? WHERE slug = ?",  # noqa: S608
        tuple(params),
    )
    if "lead_id" in sets:
        restriction.roles_given(tx, str(sets["lead_id"]), pid, actor_id=who, action=LEAD)
        restriction.roles_taken(tx, str(old["lead_id"]), pid, actor_id=who, action=LEAD)
        _follow_lead_triage(tx, pid, who, "lead", LEAD)
    report_lines = 0
    if "lead_id" in sets:  # CL-502: the old lead's lines of a person's comments on reports move
        from crewhub_loops.domain.membership_handoff import hand_lead_report_comments

        report_lines = hand_lead_report_comments(
            tx, actor_id or "system", str(row["id"]), str(old["lead_id"]), str(sets["lead_id"])
        )
    if door and "lead_id" in sets and actor_id is not None:
        from crewhub_loops.domain import audit

        audit.record(
            tx,
            actor_id=actor_id,
            action="projects.lead",
            target_id=str(row["id"]),
            outcome="ok",
            evidence={
                "projectSlug": slug,
                "before": old["lead_id"],
                "after": sets["lead_id"],
                "revision": int(row["revision"]) + 1,
                **({"reportCommentsHanded": report_lines} if report_lines else {}),
            },
        )
    if sets and actor_id is not None:
        delegations.emit(
            tx,
            "project.updated",
            actor_id=actor_id,
            project_id=str(row["id"]),
            payload={
                **evidence,
                "changed": [_camel(f) for f in sets],
                "old": {_camel(f): v for f, v in old.items()},
                "new": {_camel(f): v for f, v in sets.items()},
            },
        )
    return True


def _camel(column: str) -> str:
    head, *rest = column.split("_")
    return head + "".join(part.title() for part in rest)


# -- archive and restore ---------------------------------------------------------------------------

# A delivery in one of these states is still on its way: archiving under it would strand it.
BUSY_DELIVERY_STATES = ("pending", "claimed", "uncertain")


def project_busy(reader: Reader, project_id: str) -> dict[str, Any]:
    """The work in flight that refuses an archive: `{deliveries, draftRelease}` (the count of
    pending, claimed or uncertain deliveries on the project's tickets, and the id of its open draft
    release or `None`)."""
    states = ", ".join(f"'{s}'" for s in BUSY_DELIVERY_STATES)
    deliveries = reader.query_one(
        "SELECT count(*) AS n FROM deliveries d"  # noqa: S608
        " WHERE (d.ticket_id IN (SELECT id FROM tickets WHERE project_id = ?)"
        " OR d.report_id IN (SELECT id FROM reports WHERE project_id = ?))"  # CL-498
        f" AND d.state IN ({states})"
        # CL-925: a full input field, however long, does not keep a project from its archive
        " AND d.id NOT IN (SELECT value FROM json_each(?))",
        (project_id, project_id, json.dumps(delivery_wait.outwaited(reader, utcnow()))),
    )
    draft = reader.query_one(
        "SELECT id FROM releases WHERE project_id = ? AND state = 'draft' AND deleted_at IS NULL",
        (project_id,),
    )
    return {
        "deliveries": 0 if deliveries is None else int(deliveries["n"]),
        "draftRelease": None if draft is None else str(draft["id"]),
    }


def archive_lead_note(reader: Reader, slug: str) -> str | None:
    """CL-542, for the owner's confirm card of an archive: when the project's lead is running now
    AND leads other live projects (the case where the refusal "Stop its lead first" does not
    apply), the one line that says so, e.g. `loop-lead is running and leads 2 other projects`, so
    the owner sees it before the click. None otherwise (no such project, lead not running, or it
    leads nothing else)."""
    from crewhub_loops.domain.agents import agent_running_now

    row = reader.query_one("SELECT id, lead_id FROM projects WHERE slug = ?", (slug,))
    if row is None:
        return None
    lead = str(row["lead_id"])
    others = reader.query_one(
        "SELECT COUNT(*) AS n FROM projects WHERE lead_id = ? AND id != ? AND archived_at IS NULL",
        (lead, row["id"]),
    )
    count = 0 if others is None else int(others["n"])
    if count == 0 or not agent_running_now(reader, lead):
        return None
    return f"{lead} is running and leads {count} other project{'' if count == 1 else 's'}"


def check_archivable(tx: Tx, row: sqlite3.Row, *, revision: int | None = None) -> None:
    """Every refusal of an archive (CL-542), and nothing else is done: the Inbox, an archived
    project, a stale `revision` (when given), the tutorial project, open tickets, a running lead
    that leads no other live project, work in flight. The one place: the web's action, the CLI and
    the owner's remove-with-archive (CL-550) all get the same refusals."""
    if row["slug"] == INBOX_SLUG:
        raise ApiError("project_protected", "The Inbox cannot be archived")
    require_active_project(tx, str(row["id"]))
    if revision is not None and int(row["revision"]) != revision:
        raise revision_conflict("project", int(row["revision"]))
    if tx.query_one(
        "SELECT 1 FROM tutorial_runs WHERE project_id = ? AND archived_at IS NULL", (row["id"],)
    ):  # O8a: the sample project goes with its run (DELETE /api/tutorial)
        raise ApiError("tutorial_locked", "The tutorial project is removed with the tutorial")
    open_row = tx.query_one(
        "SELECT COUNT(*) AS n FROM tickets WHERE project_id = ? AND status != 'done'"
        " AND archived_at IS NULL",
        (row["id"],),
    )
    open_tickets = 0 if open_row is None else int(open_row["n"])
    if open_tickets:
        raise ApiError(
            "project_open_tickets",
            f"Close or move its {open_tickets} open ticket{'' if open_tickets == 1 else 's'} first",
            {"openTickets": open_tickets},
        )
    from crewhub_loops.domain.agents import agent_running_now

    lead = str(row["lead_id"])
    also_leads = tx.query_one(
        "SELECT 1 FROM projects WHERE lead_id = ? AND id != ? AND archived_at IS NULL",
        (lead, row["id"]),
    )
    if also_leads is None and agent_running_now(tx, lead):
        raise ApiError(
            "project_lead_live",
            "Stop its lead first: it is running now and this is the only live project it leads",
            {"lead": lead},
        )
    busy = project_busy(tx, str(row["id"]))
    if busy["deliveries"] or busy["draftRelease"] is not None:
        raise ApiError("project_busy", "The project still has work in flight", busy)


def _end_waiting(tx: Tx, project_id: str, actor_id: str) -> None:
    """CL-925: what still waited for a recipient that is in the way ends now, visibly. Its recipient
    is held, so no claim would find it soon."""
    from crewhub_loops.domain import deliveries  # noqa: PLC0415 - import cycle

    now = utcnow()
    rows = tx.query(
        "SELECT * FROM deliveries WHERE id IN (SELECT value FROM json_each(?))"
        " AND (ticket_id IN (SELECT id FROM tickets WHERE project_id = ?)"
        " OR report_id IN (SELECT id FROM reports WHERE project_id = ?)) ORDER BY rowid",
        (json.dumps(delivery_wait.outwaited(tx, now)), project_id, project_id),
    )
    deliveries.give_up(tx, rows, deliveries.PROJECT_ARCHIVED, actor_id, now)


def _follow_lead_triage(tx: Tx, project_id: str, actor_id: str, why: Any, action: Approval) -> None:
    from crewhub_loops.domain import lead_triage  # it reaches this module again

    lead_triage.follow(tx, project_id, actor_id=actor_id, trigger=why, action=action)


def archive_in_tx(
    tx: Tx, row: sqlite3.Row, actor_id: str, *, action: Approval, emit: bool = True
) -> None:
    """Make the project read-only (after `check_archivable`). `action`: what the caller does, an
    archive or the removal of the agent that leads it. `emit=False`: a rolled-back trial."""
    now = now_iso()
    tx.execute(
        "UPDATE projects SET archived_at = ?, archived_by = ?, revision = revision + 1,"
        " updated_at = ? WHERE id = ?",
        (now, actor_id, now, row["id"]),
    )
    if emit:
        request_ends.project_switched(tx, str(row["id"]), on=False)
        _follow_lead_triage(tx, str(row["id"]), actor_id, "archive", action)
        _end_waiting(tx, str(row["id"]), actor_id)
        delegations.emit(
            tx,
            "project.archived",
            actor_id=actor_id,
            project_id=str(row["id"]),
            payload={
                "changed": ["archivedAt"],
                "old": {"archivedAt": None},
                "new": {"archivedAt": now},
            },
        )


@delegated_write("projects.archive", "slug")
def archive_project(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Make the project read-only and hide it from the lists. One transaction, compare-and-swap on
    `projects.revision`.

    Refused with 409 `project_protected` for the Inbox, `project_archived` when it already is,
    `version_conflict` for a stale revision, `project_open_tickets {openTickets}` while a ticket
    is not Done and not archived (CL-542), `project_lead_live {lead}` while its lead agent runs
    (its lane seen running by the probe in the last minute, `agents.lane_running_now`) and leads
    no other live project (stopping it then costs nobody else its lead; a lead that leads another
    live project may lose this one: work on this project would show as an open ticket or work in
    flight, which refuse first), and
    `project_busy {deliveries, draftRelease}` while work is in flight. Tickets keep their
    status, assignee and waits: nothing but the project row changes."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True, authorization=authorization)
        row = get_project(tx, slug)
        check_archivable(tx, row, revision=revision)
        archive_in_tx(tx, row, actor_id, action=CREATE_ARCHIVE)
    return get_project(db, slug)


@delegated_write("projects.restore", "slug")
def restore_project(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Reopen an archived project for writes. Compare-and-swap on `projects.revision`; 409
    `conflict` when the project is not archived. Only the project row changes: no delivery is
    replayed or requeued and no ticket is reopened."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True, authorization=authorization)
        row = get_project(tx, slug)
        if row["archived_at"] is None:
            raise ApiError("conflict", "The project is not archived")
        if int(row["revision"]) != revision:
            raise revision_conflict("project", int(row["revision"]))
        if is_tutorial_project(row):  # O8a: a removed tutorial stays removed
            raise ApiError("tutorial_locked", "The tutorial project cannot be restored")
        tx.execute(
            "UPDATE projects SET archived_at = NULL, archived_by = NULL, revision = revision + 1,"
            " updated_at = ? WHERE id = ?",
            (now_iso(), row["id"]),
        )
        request_ends.project_switched(tx, str(row["id"]), on=True)
        _follow_lead_triage(tx, str(row["id"]), actor_id, "archive", CREATE_ARCHIVE)
        delegations.emit(
            tx,
            "project.restored",
            actor_id=actor_id,
            project_id=str(row["id"]),
            payload={
                "changed": ["archivedAt"],
                "old": {"archivedAt": row["archived_at"]},
                "new": {"archivedAt": None},
            },
        )
    return get_project(db, slug)


# -- the admin order -----------------------------------------------------------------------------


def order_revision(reader: Reader) -> int:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (ORDER_REVISION_KEY,))
    return int(row["value"]) if row is not None else 1


def reorder_projects(
    db: Database, bus: Bus | None, *, actor_id: str, revision: int, slugs: list[str]
) -> int:
    """Put the active projects in this order (each active slug exactly once). Compare-and-swap on
    the order revision.
    Returns the new revision. Archived projects keep their place in `sort`; the admin order is the
    default that each
    person's own order (favourites, T34) overrides."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id, admin=True)
        active = [
            str(r["slug"]) for r in tx.query("SELECT slug FROM projects WHERE archived_at IS NULL")
        ]
        if len(slugs) != len(active) or set(slugs) != set(active):
            raise ApiError(
                "validation_error", "Send every active project exactly once", {"field": "slugs"}
            )
        current = order_revision(tx)
        if revision != current:
            raise revision_conflict("project", current)
        for position, slug in enumerate(slugs, start=1):
            tx.execute("UPDATE projects SET sort = ? WHERE slug = ?", (position, slug))
        now = now_iso()
        tx.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (ORDER_REVISION_KEY, str(current + 1), now),
        )
        delegations.emit(tx, "project.reordered", actor_id=actor_id, payload={"slugs": slugs})
        return current + 1


# -- lead impact and the effective route -----------------------------------------------------------


def effective_route(reader: Reader, lead_id: str, project_session: str | None) -> dict[str, Any]:
    """Where a delivery to `lead_id` in this project goes: the agent's own herdr session first, the
    project's fallback
    session only when that is empty (postman resolves it the same way, `domain/deliveries.py`)."""
    agent = reader.query_one("SELECT herdr_session FROM agents WHERE principal_id = ?", (lead_id,))
    if agent is not None and agent["herdr_session"]:
        return {"agent": lead_id, "session": str(agent["herdr_session"]), "source": "agent"}
    if project_session:
        return {"agent": lead_id, "session": project_session, "source": "project"}
    return {"agent": lead_id, "session": None, "source": None}


def lead_impact(reader: Reader, slug: str, new_lead_id: str) -> dict[str, Any]:
    """What a lead change would (not) touch, for the admin's preview. The change is for future
    routing only."""
    project = get_project(reader, slug)
    require_lead_agent(reader, new_lead_id)
    pid, current = str(project["id"]), str(project["lead_id"])

    def count(sql: str, *params: object) -> int:
        row = reader.query_one(sql, params)
        return int(row["n"]) if row is not None else 0

    draft = reader.query_one(
        "SELECT id FROM releases WHERE project_id = ? AND state = 'draft' AND deleted_at IS NULL",
        (pid,),
    )
    return {
        "open_deliveries_to_current_lead": count(
            "SELECT count(*) AS n FROM deliveries d JOIN tickets t ON t.id = d.ticket_id"
            " WHERE t.project_id = ? AND d.recipient_id = ?"
            " AND d.state IN ('pending', 'claimed', 'uncertain')",
            pid,
            current,
        ),
        "unassigned_open_tickets": count(
            "SELECT count(*) AS n FROM tickets WHERE project_id = ? AND archived_at IS NULL"
            " AND status != 'done' AND assignee_id IS NULL",
            pid,
        ),
        "assigned_to_current_lead": count(
            "SELECT count(*) AS n FROM tickets WHERE project_id = ? AND archived_at IS NULL"
            " AND status != 'done' AND assignee_id = ?",
            pid,
            current,
        ),
        "release_draft": None if draft is None else str(draft["id"]),
        "effective_session": effective_route(reader, new_lead_id, project["herdr_session"]),
    }


# -- history (audit) -----------------------------------------------------------------------------

_HISTORY_TYPES = "(e.type GLOB 'project.*' OR e.type GLOB 'repo.*' OR e.type GLOB 'label.*')"


def project_history(
    reader: Reader, slug: str, *, limit: int = 20, before_seq: int | None = None
) -> tuple[list[sqlite3.Row], int | None]:
    """The project's audit events, newest first; the cursor is the last seq of the page."""
    project = get_project(reader, slug)
    clauses = ["e.project_id = ?", _HISTORY_TYPES]
    params: list[object] = [project["id"]]
    if before_seq is not None:
        clauses.append("e.seq < ?")
        params.append(before_seq)
    rows = reader.query(
        "SELECT e.seq, e.ts, e.type, e.actor_id, e.payload FROM events e"  # noqa: S608
        f" WHERE {' AND '.join(clauses)} ORDER BY e.seq DESC LIMIT ?",
        (*params, limit + 1),
    )
    more = len(rows) > limit
    page = rows[:limit]
    return page, (int(page[-1]["seq"]) if more and page else None)


def history_payload(row: sqlite3.Row) -> dict[str, Any]:
    data = json.loads(row["payload"])
    return data if isinstance(data, dict) else {}
