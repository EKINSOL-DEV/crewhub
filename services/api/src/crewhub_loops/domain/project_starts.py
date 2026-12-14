"""CL-500 S1: a project that starts from a GitHub repo (docs/notes/cl500-start-from-repo.md §5).

The server keeps ONE row per such project (`project_starts`): the repo and the optional branch an
admin named when the project was made, and what `crewhub lead new` reported after it cloned on its
computer. It never calls GitHub and holds no token, no path, no URL and no output.

* `set_start_tx` writes the row and the project's `project_repos` row, in the transaction of the
  project's INSERT (all or nothing). State `pending`.
* `report` is the owner's request from `lead new`: ONE closed word, and for `cloned` the branch and
  a 12-hex head id. `pending`, `stopped` and `failed` may go to any outcome; `cloned` is final. At
  most 3 reports per project per hour. The word decides the state, never the caller.
"""

import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.folders import validate_folder
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL, local_host, working_host
from crewhub_loops.domain.repos import (
    DEFAULT_BRANCH,
    adopt_default_branch,
    branch_ok,
    insert_repo,
    split_full_name,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins.host_tasks import CORE_PLUGIN
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

# The closed words of the report (§3.1), by the state each one means.
CLONED = "cloned"
STOPPED_WORDS = (
    "not_empty",
    "no_gh",
    "not_signed_in",
    "no_folder",
    "unsafe_folder",
    "exists_not_folder",
)
FAILED_WORDS = ("failed", "timeout", "too_big")
WORDS = (CLONED, *STOPPED_WORDS, *FAILED_WORDS)

REPORTS_PER_HOUR = 3
_HEAD_RE = re.compile(r"[0-9a-f]{12}", re.ASCII)


@dataclass(frozen=True)
class StartFrom:
    """What an admin asked for when the project was made: `owner/repo` (split and checked) and an
    optional branch (None = the repo's default)."""

    owner: str
    repo: str
    branch: str | None = None


def state_of(word: str) -> str:
    if word == CLONED:
        return "cloned"
    return "stopped" if word in STOPPED_WORDS else "failed"


def parse_start_from(full_name: str, branch: str | None) -> StartFrom:
    """The same rules as the repo administration (`split_full_name`, `branch_ok`): the values later
    become the arguments of a command on a computer, so nothing else is accepted."""
    owner, repo = split_full_name(full_name)
    if owner.startswith("-") or repo.startswith("-"):  # an option, not a name (T1)
        raise ApiError("validation_error", "Invalid repo", {"field": "startFrom.repo"})
    if branch is not None and not branch_ok(branch):
        raise ApiError("validation_error", "Invalid branch name", {"field": "startFrom.branch"})
    return StartFrom(owner, repo, branch)


def set_start_tx(tx: Tx, project_id: str, start: StartFrom, *, actor_id: str) -> None:
    """In the caller's transaction, right after the project's INSERT: the project's repo row (the
    one the releases and the Git tab use; not a release target) and the `pending` start row."""
    from crewhub_loops.domain import audit  # lazy: audit reaches projects, which imports this

    now = now_iso()
    insert_repo(
        tx,
        project_id,
        owner=start.owner,
        name=start.repo,
        now=now,
        default_branch=start.branch or DEFAULT_BRANCH,
    )
    tx.execute(
        "INSERT INTO project_starts (project_id, owner, repo, branch, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (project_id, start.owner, start.repo, start.branch, actor_id, now),
    )
    audit.record(
        tx,
        actor_id=actor_id,
        action="project.start.set",
        target_id=project_id,
        outcome="pending",
        evidence={"owner": start.owner, "repo": start.repo, "branch": start.branch},
    )


def view_of(row: sqlite3.Row) -> dict[str, Any]:
    """What a reader sees: no actor, no counters."""
    return {
        "owner": row["owner"],
        "repo": row["repo"],
        "branch": row["branch"],
        "state": row["state"],
        "word": row["word"],
        "branch_done": row["branch_done"],
        "head": row["head"],
        "reported_at": row["reported_at"],
    }


def get_start(reader: Reader, project_id: str) -> dict[str, Any] | None:
    row = reader.query_one("SELECT * FROM project_starts WHERE project_id = ?", (project_id,))
    return None if row is None else view_of(row)


def _project(reader: Reader, slug: str) -> sqlite3.Row:
    row = reader.query_one(
        "SELECT id, archived_at, root_folder FROM projects WHERE slug = ?", (slug,)
    )
    if row is None:
        raise ApiError("not_found", "Project not found")
    return row


def read_start(
    reader: Reader, slug: str, *, reader_id: str, human: bool = True, operator: bool = False
) -> dict[str, Any] | None:
    """The start of the project named by `slug`. A person reads any project; an agent only a
    project it is a member of or leads (or as the operator): anyone else gets the very 404 of a
    project that does not exist."""
    project = _project(reader, slug)
    if not human and not operator:
        member = reader.query_one(
            "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
            (reader_id, project["id"]),
        ) or reader.query_one(
            "SELECT 1 FROM projects WHERE id = ? AND lead_id = ?", (project["id"], reader_id)
        )
        if member is None:
            raise ApiError("not_found", "Project not found")
    found = get_start(reader, str(project["id"]))
    if found is None:
        return None
    return {
        **found,
        "root_folder": project["root_folder"],
        "clone": clone_task_state(reader, project, found),
    }


def by_root(reader: Reader, folder: str, real: str | None = None) -> dict[str, Any] | None:
    """CL-528: the ONE live project whose stored root folder is exactly `folder` or exactly
    `real` (the computer's resolved path of the same folder: a link, or `/tmp` vs `/private/tmp`).
    A plain string compare with the stored (normalised) root: the server touches no file system,
    it may run in a container that does not see the computer's folders. `{slug, start_state}`
    (None: not made from a repo); None when no project has either. NO list: two live projects
    (also one for each value) are 409 `ambiguous_root`. Both values are validated like a stored
    root, else 400 `validation_error`."""
    first = validate_folder(folder, "folder")
    second = first if real is None else validate_folder(real, "real")
    rows = reader.query(
        "SELECT id, slug FROM projects WHERE (root_folder = ? OR root_folder = ?)"
        " AND archived_at IS NULL LIMIT 2",
        (first, second),
    )
    if len(rows) > 1:
        raise ApiError("ambiguous_root", "More than one project has that root folder", status=409)
    if not rows:
        return None
    found = get_start(reader, str(rows[0]["id"]))
    return {"slug": rows[0]["slug"], "start_state": None if found is None else found["state"]}


def check_report(word: str, branch: str | None, head: str | None) -> None:
    """The closed shape: a known word; `cloned` carries a valid branch and a 12-hex head, every
    other word carries neither."""
    if word not in WORDS:
        raise ApiError("validation_error", "Unknown word", {"field": "word"})
    if word == CLONED:
        if branch is None or not branch_ok(branch):
            raise ApiError("validation_error", "Invalid branch name", {"field": "branch"})
        if head is None or not _HEAD_RE.fullmatch(head):
            raise ApiError("validation_error", "Invalid head id", {"field": "head"})
    elif branch is not None or head is not None:
        raise ApiError(
            "validation_error", "Only a cloned report names a branch and a head", {"field": "word"}
        )


def _count_report(row: sqlite3.Row, now: str) -> tuple[str, int]:
    """The rate window after one more report, or 429 `too_many_requests`: 3 in an hour."""
    opened = row["reports_window_at"]
    if opened is not None and (parse_iso(now) - parse_iso(opened)).total_seconds() < 3600:
        if int(row["reports_in_window"]) >= REPORTS_PER_HOUR:
            raise ApiError(
                "too_many_requests", "Too many start reports for this project; try in an hour"
            )
        return str(opened), int(row["reports_in_window"]) + 1
    return now, 1


def report(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    word: str,
    branch: str | None = None,
    head: str | None = None,
    owner_user_id: str | None = None,
) -> dict[str, Any]:
    """Store one report. The OWNER's act only (`actor_id` is the owner's id, whether the owner's
    web session or the owner's terminal login asked): any other person is 403 `owner_only`. 400
    `validation_error`, 404 `not_found` (no such project, or it has no start), 409
    `project_archived`, 409 `conflict` once `cloned`, 429 `too_many_requests`."""
    from crewhub_loops.domain.agent_access import require_owner

    check_report(word, branch, head)
    with write_tx(db, bus) as tx:
        owner = Settings().owner_user_id if owner_user_id is None else owner_user_id
        require_owner(tx, actor_id, owner)
        project = _project(tx, slug)
        if project["archived_at"] is not None:
            raise ApiError("project_archived", "This project is archived")
        row = tx.query_one("SELECT * FROM project_starts WHERE project_id = ?", (project["id"],))
        if row is None:
            raise ApiError("not_found", "This project does not start from a repo")
        if row["state"] == "cloned":
            raise ApiError("conflict", "The repo is already cloned")
        return _store_report(tx, project, row, actor_id, word, branch, head)


def _store_report(
    tx: Tx,
    project: sqlite3.Row,
    row: sqlite3.Row,
    actor_id: str,
    word: str,
    branch: str | None,
    head: str | None,
    *,
    count: bool = True,
) -> dict[str, Any]:
    """The one UPDATE of a report, its adopted branch and its audit row, in the caller's
    transaction. `count=False` (the host's answer to "Clone now", CL-529) leaves the rate window
    as it is: the click was counted when it was made."""
    from crewhub_loops.domain import audit  # lazy, as in `set_start_tx`

    now = now_iso()
    window_at, in_window = (
        _count_report(row, now)
        if count
        else (row["reports_window_at"], int(row["reports_in_window"]))
    )
    # one statement: a second report at the same moment finds `cloned` and changes nothing
    changed = tx.execute(
        "UPDATE project_starts SET state = ?, word = ?, branch_done = ?, head = ?,"
        " reported_by = ?, reported_at = ?, reports_window_at = ?, reports_in_window = ?"
        " WHERE project_id = ? AND state != 'cloned'",
        (
            state_of(word),
            word,
            branch,
            head,
            actor_id,
            now,
            window_at,
            in_window,
            project["id"],
        ),
    ).rowcount
    if changed != 1:
        raise ApiError("conflict", "The repo is already cloned")
    if word == CLONED and branch is not None:
        adopt_default_branch(tx, str(project["id"]), row["owner"], row["repo"], branch, now)
    audit.record(
        tx,
        actor_id=actor_id,
        action="project.start.report",
        target_id=str(project["id"]),
        outcome=word,
        evidence={
            "owner": row["owner"],
            "repo": row["repo"],
            "word": word,
            "branch": branch,
            "head": head,
        },
    )
    stored = tx.query_one("SELECT * FROM project_starts WHERE project_id = ?", (project["id"],))
    assert stored is not None
    return view_of(stored)


# -- CL-529: "Clone now" -----------------------------------------------------------------------
# The owner's click on the web asks the computer that holds the project's root folder, through the
# fixed host task `git.clone` (a name; the command lives in `clients/crewhub.py`). Its values are
# the start row's owner, repo and branch and the project's stored root folder: nothing from the
# request. The machine's answer is stored as a report (`settle_clone`).

CLONE_TASK = "git.clone"
CLONE_TASK_STATES = ("waiting", "expired")


def _clone_values(project: sqlite3.Row, start: sqlite3.Row | dict[str, Any]) -> dict[str, str]:
    values = {
        "owner": start["owner"],
        "repo": start["repo"],
        "folder": project["root_folder"],
        "project": project["id"],
        "slug": project["slug"],
    }
    if start["branch"] is not None:
        values["branch"] = start["branch"]
    return {k: str(v) for k, v in values.items()}


def clone_task_state(reader: Reader, project: sqlite3.Row, start: dict[str, Any]) -> str | None:
    """`waiting` while a `git.clone` task for this project's folder is open or claimed and still
    inside its time; `expired` when the newest one for it ran out without an answer AFTER the
    last report; else None. Read only: nothing is swept here."""
    from crewhub_loops.domain.host_tasks import CLAIMED_CLONE_TTL, OPEN_TTL, latest_clone

    if not project["root_folder"] or start["state"] == "cloned":
        return None
    row = latest_clone(reader, project["id"])
    if row is None:
        return None
    reported = start["reported_at"]
    if reported is not None and row["requested_at"] <= reported:
        return None  # the answer (or a CLI report) already settled this ask
    now = utcnow()
    if row["state"] == "answered":
        return "expired" if row["answer"] == "expired" else None
    claimed = row["state"] == "claimed" and row["claimed_at"]
    ttl = CLAIMED_CLONE_TTL if claimed else OPEN_TTL
    started = parse_iso(row["claimed_at"] if claimed else row["requested_at"])
    return "expired" if now - started >= ttl else "waiting"


def terminal_checkout_open(tx: Tx, slug: str, reported_at: str | None) -> bool:
    """One owner per request: a terminal or app checkout of this project is waiting for the owner's
    click, approved, or CONSUMED and so running on a computer (it has no end of its own: its report
    is the end, or the clone's own 12 minutes)."""
    from crewhub_loops.domain.host_tasks import CLAIMED_CLONE_TTL

    now = utcnow()
    return (
        tx.query_one(
            "SELECT 1 FROM owner_requests WHERE operation = 'project.checkout' AND target = ?"
            " AND ((state IN ('pending', 'approved') AND expires_at > ?)"
            " OR (state = 'consumed' AND consumed_at > ? AND (? IS NULL OR consumed_at > ?)))",
            (
                slug,
                to_iso(now),
                to_iso(now - CLAIMED_CLONE_TTL),
                reported_at,
                reported_at,
            ),
        )
        is not None
    )


def start_clone(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    owner_user_id: str | None = None,
) -> dict[str, Any]:
    """The owner's click: queue ONE `git.clone` for THIS install's computer (CL-768: the working
    host). 403 `owner_only`, 404 `not_found`, 409 `project_archived`, 409 `conflict` (already
    cloned; a clone for this folder is already open; the computer is busy with another project's),
    409 `conflict` reason `no_host` (this computer has no live key, or is switched off) or
    `folders_only` (this install's computer is the container road's folders-only key), 400 for a
    start without a root folder, 429 after 3 attempts in an hour."""
    from crewhub_loops.domain import audit, host_tasks
    from crewhub_loops.domain.agent_access import require_owner

    with write_tx(db, bus) as tx:
        owner = Settings().owner_user_id if owner_user_id is None else owner_user_id
        require_owner(tx, actor_id, owner)
        project = tx.query_one(
            "SELECT id, slug, archived_at, root_folder FROM projects WHERE slug = ?",
            (slug,),
        )
        if project is None:
            raise ApiError("not_found", "Project not found")
        if project["archived_at"] is not None:
            raise ApiError("project_archived", "This project is archived")
        row = tx.query_one("SELECT * FROM project_starts WHERE project_id = ?", (project["id"],))
        if row is None:
            raise ApiError("not_found", "This project does not start from a repo")
        if row["state"] == "cloned":
            raise ApiError("conflict", "The repo is already cloned")
        if not project["root_folder"]:
            raise ApiError(
                "validation_error",
                "The project has no root folder to clone into",
                {"field": "rootFolder"},
            )
        local = local_host(tx)
        working = working_host(tx)
        if working is None and local is not None and not local["disabled"]:
            if local["label"] == FOLDERS_ONLY_LABEL:  # until slice 6: the container road
                raise ApiError(
                    "conflict",
                    "This install's computer only reports folders (the container road): clone"
                    " from a terminal with crewhub project checkout",
                    {"reason": "folders_only"},
                )
        if working is None:
            raise ApiError(
                "conflict",
                "This computer has no live key for crewhub's background service: run crewhub"
                " service install again, then click Clone now",
                {"reason": "no_host"},
            )
        host = tx.query_one("SELECT id FROM hosts WHERE id = ?", (working,))
        assert host is not None
        report = tx.query_one("SELECT os FROM host_reports WHERE host_id = ?", (host["id"],))
        if report is not None and str(report["os"]).startswith("win"):
            # native Windows (WSL reports linux): herdr is not proven there
            raise ApiError(
                "conflict",
                "This computer runs Windows without WSL: run crewhub inside WSL, then try again",
                {"reason": "windows_native"},
            )
        host_tasks.sweep(tx)  # what nobody answered closes as `expired` before it is looked at
        if terminal_checkout_open(tx, slug, row["reported_at"]):
            raise ApiError(
                "conflict",
                "A checkout from a terminal or the app is waiting for this project",
                {"reason": "checkout_open"},
            )
        values = _clone_values(project, row)
        mine = host_tasks.unanswered_clones(tx, project["id"])  # on ANY computer
        if any(t["state"] == "claimed" for t in mine):  # a computer has it and may be writing
            raise ApiError("conflict", "The computer is cloning now", {"reason": "cloning_now"})
        if any(t["host_id"] == host["id"] for t in mine):
            raise ApiError(
                "conflict",
                "A clone of this project is already waiting",
                {"reason": "already_waiting"},
            )
        for (
            old
        ) in mine:  # CL-768: an unclaimed clone task of ANOTHER host (left from before) is void
            host_tasks.void_open(tx, old["id"])
        if host_tasks.host_cloning(tx, host["id"]):
            raise ApiError(
                "conflict",
                "The computer is busy cloning another project; try again in a minute",
                {"reason": "host_busy"},
            )
        now = now_iso()
        window_at, in_window = _count_report(row, now)
        tx.execute(
            "UPDATE project_starts SET reports_window_at = ?, reports_in_window = ?"
            " WHERE project_id = ?",
            (window_at, in_window, project["id"]),
        )
        host_tasks.ask_tx(
            tx,
            plugin=CORE_PLUGIN,
            task=CLONE_TASK,
            values=values,
            host_id=host["id"],
            asked_by=actor_id,
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="project.start.clone",
            target_id=str(project["id"]),
            outcome="asked",
            evidence={"owner": row["owner"], "repo": row["repo"], "branch": row["branch"]},
        )
        stored = tx.query_one("SELECT * FROM project_starts WHERE project_id = ?", (project["id"],))
        assert stored is not None
        return {**view_of(stored), "root_folder": project["root_folder"], "clone": "waiting"}


def settle_clone(
    tx: Tx,
    values: dict[str, str],
    host_id: str,
    asked_by: str,
    word: str,
    result: dict[str, Any] | None,
) -> None:
    """Called in the transaction in which the machine answers a `git.clone`: store the clone's own
    outcome as the start's report. A task word other than `ok` is `failed`. Nothing happens when
    the project no longer matches the task (its folder, its repo, or it is cloned by now)."""
    if not clone_still_valid(tx, values, host_id):
        return
    project = tx.query_one("SELECT id FROM projects WHERE id = ?", (values.get("project"),))
    row = tx.query_one(
        "SELECT * FROM project_starts WHERE project_id = ? AND state != 'cloned'",
        (values.get("project"),),
    )
    if project is None or row is None:
        return
    cloned = word == "ok" and result is not None
    outcome = str(result["word"]) if cloned and result is not None else "failed"
    branch = result.get("branch") if cloned and result is not None else None
    head = result.get("head") if cloned and result is not None else None
    try:
        check_report(outcome, branch, head)
    except ApiError:
        outcome, branch, head = "failed", None, None
    _store_report(tx, project, row, asked_by, outcome, branch, head, count=False)


def clone_still_valid(tx: Tx, values: dict[str, Any], host_id: str) -> bool:
    """The task still means what it said: the machine is STILL this install's working host (CL-768),
    the project it names is active, its folder and repo are the task's, and it is not cloned.
    Checked when the machine claims the task and again when it answers."""
    if host_id != working_host(tx):
        return False
    project = tx.query_one(
        "SELECT p.id FROM projects p JOIN project_starts s ON s.project_id = p.id"
        " WHERE p.id = ? AND p.archived_at IS NULL"
        " AND p.root_folder = ? AND s.owner = ? AND s.repo = ? AND s.state != 'cloned'",
        (
            values.get("project"),
            values.get("folder"),
            values.get("owner"),
            values.get("repo"),
        ),
    )
    return project is not None
