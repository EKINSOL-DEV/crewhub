"""Deploy requests (CL-128). The OWNER presses Deploy; the OPERATOR AGENT executes on the machine.

The server only keeps the request.

Nothing here touches a host, and a request carries no command: it pins one commit (the sha of the
release repo's branch at the moment of the press, read from GitHub by the server; the commit the
owner saw is only compared with it, and another one is 409 `head_moved`) and a snapshot of the
tickets that are Ready for deploy (others than the owner saw: 409 `tickets_changed`). The operator
claims the request (`requested -> running`), may add progress notes while `running`, and ends it as
`done` (the gate was green, the pinned sha is live and healthy: a `done` must name that sha),
`failed` (red, or the deploy or its smoke failed) or `refused` (a drain, a sha it will not deploy);
the owner may cancel an open one so it never blocks for good. One request is open per project (a
unique index): a second press is 409 `deploy_in_flight`. On `done`, in the same transaction, every
snapshot ticket that is STILL In progress with the label moves to Review, as the owner who pressed
(the lead hears it like any move); the others are counted as skipped. Every write is one `write_tx`
with a compare-and-swap on `revision`; events and audit carry ids and states only."""

import json
import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, version_conflict
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.deploys import (
    FORCE_PHRASE,
    Deploy,
    DeployCommit,
    DeployNext,
    DeployTicket,
    PressRequest,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, lifecycle, outside, role_asks
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.board import move_ticket_in_tx
from crewhub_loops.domain.common import Reader, principal_ref
from crewhub_loops.domain.deploy_changes import age_of, change_since, last_live
from crewhub_loops.domain.deploy_head import SHA_RE, resolver
from crewhub_loops.domain.features import DEPLOY, open_deploy, require_feature
from crewhub_loops.domain.projects import get_project, get_project_by_id, require_active_project
from crewhub_loops.domain.ready_for_deploy import ready_ids, ready_tickets
from crewhub_loops.domain.repos import release_target_of
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import iso_after, now_iso

OPEN = ("requested", "running", "cancelling")
HELD = ("running", "cancelling")  # an executor holds the request
# An operator reports every 5 minutes at most; 15 minutes of silence and the owner may release it.
LEASE_S = 900.0
TICKET_CAP = 200
FAILING_MAX = 20
_ENDS: dict[str, frozenset[str | None]] = {
    "done": frozenset({"check_ok"}),
    "failed": frozenset({"check_red", "deploy_failed", "smoke_failed", "other"}),
    "refused": frozenset({"drain", "sha_mismatch", "deploy_in_progress_on_host", "other"}),
    "cancelled": frozenset({"cancelled"}),
    "running": frozenset({None, "check_ok"}),
}


def get_deploy(reader: Reader, ident: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM deploys WHERE id = ?", (ident,))
    if row is None:
        raise ApiError("not_found", "Deploy not found")
    return row


def deploy_out(reader: Reader, row: sqlite3.Row) -> Deploy:
    tickets = reader.query(
        "SELECT ticket_id, key, title FROM deploy_tickets WHERE deploy_id = ? ORDER BY position",
        (row["id"],),
    )
    marked = outside.tickets(reader, (t["ticket_id"] for t in tickets))
    project = get_project_by_id(reader, str(row["project_id"]))
    return Deploy(
        id=row["id"],
        project=project["slug"],
        state=row["state"],
        repo=row["repo"],
        branch=row["branch"],
        sha=row["sha"],
        requested_by=principal_ref(reader, row["requested_by"]),
        requested_at=row["requested_at"],
        claimed_by=principal_ref(reader, row["claimed_by"]),
        claimed_at=row["claimed_at"],
        lease_expires_at=row["lease_expires_at"],
        finished_at=row["finished_at"],
        outcome=row["outcome"],
        report=row["report"],
        failing=json.loads(row["failing_json"]),
        passed=row["passed_count"],
        failed=row["failed_count"],
        tickets=[
            DeployTicket(
                ticket_id=t["ticket_id"],
                key=t["key"],
                title=t["title"],
                from_outside=t["ticket_id"] in marked,
            )
            for t in tickets
        ],
        moved=row["moved_count"],
        skipped=row["skipped_count"],
        revision=int(row["revision"]),
    )


def list_deploys(
    reader: Reader, *, slug: str | None = None, open_only: bool = False, limit: int = 20
) -> list[sqlite3.Row]:
    clauses, params = ["1 = 1"], []
    if slug is not None:
        clauses.append("project_id = ?")
        params.append(str(get_project(reader, slug)["id"]))
    if open_only:
        clauses.append("state IN ('requested', 'running', 'cancelling')")
    return reader.query(
        f"SELECT * FROM deploys WHERE {' AND '.join(clauses)}"  # noqa: S608
        " ORDER BY requested_at DESC, id DESC LIMIT ?",
        (*params, max(1, min(limit, 50))),
    )


def _announce(tx: Tx, actor_id: str, row: sqlite3.Row, code: str) -> None:
    tx.emit(
        "deploy.updated",
        actor_id=actor_id,
        project_id=str(row["project_id"]),
        payload={"deployId": row["id"], "state": row["state"], "code": code},
    )


def _audit(tx: Tx, actor_id: str, row: sqlite3.Row, action: str) -> None:
    audit.record(
        tx,
        actor_id=actor_id,
        action=action,
        target_id=str(row["id"]),
        outcome=str(row["state"]),
        evidence={
            "revision": int(row["revision"]),
            "changed": {"state": row["state"], "outcome": row["outcome"]},
        },
    )


def _target_changed() -> ApiError:
    return ApiError(
        "target_changed",
        "The release repo or its branch changed: look at it, then press again",
        status=409,
    )


def _require_owner(tx: Reader, actor_id: str, owner_user_id: str) -> None:
    if not is_owner(tx, actor_id, owner_user_id):
        raise ApiError("owner_only", "Only the owner does this", status=403)


def _precheck(reader: Reader, slug: str) -> tuple[sqlite3.Row, Any]:
    project = get_project(reader, slug)
    require_active_project(reader, str(project["id"]))
    require_feature(reader, str(project["id"]), DEPLOY)
    repo = release_target_of(reader, str(project["id"]))
    if repo is None:
        raise ApiError("no_repo", "The project has no release repo to deploy from", status=409)
    if open_deploy(reader, str(project["id"])):
        raise ApiError("deploy_in_flight", "A deploy of this project is already open", status=409)
    if not ready_tickets(reader, str(project["id"])):
        raise ApiError("empty", "No ticket is ready to put live", status=409)
    return project, repo


def next_deploy(state: AppState, slug: str, *, actor_id: str, owner_user_id: str) -> DeployNext:
    """What a press would put live now, for the owner's confirmation; nothing is recorded."""
    db = state.db
    _require_owner(db, actor_id, owner_user_id)
    _, repo = _precheck(db, slug)
    tickets = ready_tickets(db, repo.project_id)[:TICKET_CAP]
    last = last_live(db, repo.project_id)
    read = resolver(state)
    commit = age = None
    try:
        head = read(repo.owner, repo.name, repo.default_branch)
        commit = DeployCommit(sha=head.sha, title=head.title, committed_at=head.committed_at)
        age = None if last is None else age_of(head, last, repo, read)
    except ApiError as exc:
        if exc.code != "sha_unavailable":
            raise
    marked = outside.tickets(db, (t["id"] for t in tickets))
    return DeployNext(
        repo=repo.full_name,
        branch=repo.default_branch,
        commit=commit,
        first=last is None,
        change=None if last is None else change_since(db, last, repo),
        age=age,
        tickets=[
            DeployTicket(
                ticket_id=t["id"], key=t["key"], title=t["title"], from_outside=t["id"] in marked
            )
            for t in tickets
        ],
    )


def request_deploy(
    state: AppState, slug: str, seen: PressRequest, *, actor_id: str, owner_user_id: str
) -> sqlite3.Row:
    """The owner's press. The sha is read BEFORE the write transaction (a network call never holds
    the write lock) and every precondition is checked again inside it. `seen` is what the owner
    looked at: it is only compared, and anything else than what is there now is refused."""
    db, bus = state.db, state.bus
    _require_owner(db, actor_id, owner_user_id)
    project, repo = _precheck(db, slug)
    if lifecycle.unavailable(state.services, "deploy"):
        with write_tx(db, bus) as tx:  # it saves nothing: who may not press hears that instead
            role_asks.ask(tx, actor_id, "deploy.manage", str(project["id"]))
            lifecycle.require_new(state.services, "deploy")
    if None in (seen.repo, seen.branch, seen.sha, seen.tickets):
        raise ApiError(
            "page_outdated",
            "crewhub was updated while this page was open. Reload the page, then press again",
            status=409,
        )
    if (seen.repo, seen.branch) != (repo.full_name, repo.default_branch):
        raise _target_changed()
    asked = (repo.owner, repo.name, repo.default_branch)
    sha = resolver(state)(*asked).sha
    if SHA_RE.fullmatch(sha) is None:
        raise ApiError("sha_unavailable", "The branch has no readable commit", status=503)
    if sha != seen.sha:
        raise ApiError(
            "head_moved",
            "The branch has another commit now: look at it, then press again",
            status=409,
        )
    with write_tx(db, bus) as tx:
        _require_owner(tx, actor_id, owner_user_id)
        project, repo = _precheck(tx, slug)
        if (repo.owner, repo.name, repo.default_branch) != asked:
            # the repo or its branch changed while the commit was read: that sha is the OLD target's
            raise _target_changed()
        tickets = ready_tickets(tx, str(project["id"]))[:TICKET_CAP]
        if {str(t["id"]) for t in tickets} != set(seen.tickets or ()):
            raise ApiError(
                "tickets_changed",
                "Other tickets are ready to put live now: look at them, then press again",
                status=409,
            )
        role_asks.ask(tx, actor_id, "deploy.manage", str(project["id"]))
        ident = new_id(PREFIXES["deploy"])
        now = now_iso()
        try:
            tx.execute(
                "INSERT INTO deploys (id, project_id, state, repo, branch, sha, requested_by,"
                " requested_at)"
                " VALUES (?, ?, 'requested', ?, ?, ?, ?, ?)",
                (ident, project["id"], repo.full_name, repo.default_branch, sha, actor_id, now),
            )
        except sqlite3.IntegrityError:
            raise ApiError(
                "deploy_in_flight", "A deploy of this project is already open", status=409
            ) from None
        for position, ticket in enumerate(tickets):
            tx.execute(
                "INSERT INTO deploy_tickets (deploy_id, ticket_id, key, title, position)"
                " VALUES (?, ?, ?, ?, ?)",
                (ident, ticket["id"], ticket["key"], ticket["title"], position),
            )
        row = get_deploy(tx, ident)
        _announce(tx, actor_id, row, "requested")
        _audit(tx, actor_id, row, "deploy.request")
        return row


def _cas(row: sqlite3.Row, revision: int) -> None:
    if int(row["revision"]) != revision:
        raise version_conflict(int(row["revision"]))


def deploy_facts(
    row: sqlite3.Row,
    operation: str,
    *,
    actor_id: str = "",
    state: str = "",
    outcome: str | None = None,
    deployed_sha: str | None = None,
) -> dict[str, object]:
    """What decides one step of a deploy (`DeployFacts`): states and yes or no, never a commit id or
    a person."""
    return {
        "operation": operation,
        "current": str(row["state"]),
        "report_state": state,
        "outcome": outcome,
        "claimed_by_actor": row["claimed_by"] is not None and row["claimed_by"] == actor_id,
        "matches_pin": deployed_sha is not None and deployed_sha == row["sha"],
    }


def deploy_choices(facts: Mapping[str, Any]) -> lifecycle.Choices:
    """Core's own rules for one step, the first refusal first. What a person cancelled or an
    operator reports is work under way: it never waits for the package."""
    current, target = facts["current"], facts["report_state"]
    if facts["operation"] == "claim":
        return lifecycle.Choices("running", () if current == "requested" else ("not_requested",))
    if current not in OPEN:
        return lifecycle.Choices("", ("deploy_closed",))
    if facts["operation"] == "cancel":
        if current == "cancelling":
            return lifecycle.Choices("", ("deploy_cancelling",))
        return lifecycle.Choices("cancelled" if current == "requested" else "cancelling")
    refusals = []
    unclaimed_refusal = current == "requested" and target == "refused"
    if not unclaimed_refusal and (current not in HELD or not facts["claimed_by_actor"]):
        refusals.append("not_claimer")
    if current == "cancelling" and target == "running":
        refusals.append("deploy_cancelling")
    if target == "cancelled" and current != "cancelling":
        refusals.append("not_cancelling")
    if target == "done" and not facts["matches_pin"]:
        refusals.append("sha_mismatch")
    return lifecycle.Choices(target, tuple(refusals))


def _decide(
    db: Database,
    tx: Tx,
    row: sqlite3.Row,
    facts: dict[str, object],
    words: Mapping[str, str],
) -> str:
    """The deploy's next state, or the refusal in the words of this step."""
    own = deploy_choices(facts)
    refusal = lifecycle.decide(db, tx, "deploy", str(row["project_id"]), facts, own, new_work=False)
    if refusal is not None:
        raise ApiError(refusal, words[refusal], status=409)
    return own.action


def claim_deploy(
    db: Database, bus: Bus | None, ident: str, *, actor_id: str, revision: int
) -> sqlite3.Row:
    """The operator agent takes a `requested` deploy: `running`. Anything else is 409
    `not_requested`."""
    with write_tx(db, bus) as tx:
        row = get_deploy(tx, ident)
        _cas(row, revision)
        state = _decide(
            db,
            tx,
            row,
            deploy_facts(row, "claim", actor_id=actor_id),
            {"not_requested": "This deploy is not waiting to be claimed"},
        )
        tx.execute(
            "UPDATE deploys SET state = ?, claimed_by = ?, claimed_at = ?,"
            " lease_expires_at = ?, revision = revision + 1 WHERE id = ?",
            (state, actor_id, now_iso(), iso_after(LEASE_S), ident),
        )
        row = get_deploy(tx, ident)
        _announce(tx, actor_id, row, "claimed")
        _audit(tx, actor_id, row, "deploy.claim")
        return row


# What a report may carry is an ALLOWLIST (a deny-list of token shapes is never enough): the
# contract already holds a test name to a
# node-id pattern and the note to lower-case words; here the server adds what a pattern cannot say,
# a bound on any run of letters and
# digits (a token, a digest or a key is one long run), and the count of names.
_RUN = re.compile(r"[A-Za-z0-9]+")
NOTE_RUN_MAX = 16  # a word of a note
# a part of a test name (a class, a function): longer is a digest or a token, not a name
NAME_RUN_MAX = 32


def _longest_run(text: str) -> int:
    return max((len(run) for run in _RUN.findall(text)), default=0)


# Defence in depth on top of the allowlist (never instead of it): a credential's well-known prefix
# at the start of a word is refused even
# where the allowlist would let its characters through (a node id may hold letters, digits, `_`
# and `-`).
_SECRET_START = re.compile(
    r"(?<![A-Za-z0-9])(?:gh[pousr]_|github[_]pat[_]|glpat-|sk-|xox[abprs]-|AKIA[0-9A-Z]{8}"
    r"|AIza|eyJ|chl_|chh_|cxt_|chs_|bearer(?![A-Za-z0-9]))",
    re.IGNORECASE,
)


def _refuse(field: str, why: str) -> ApiError:
    return ApiError("validation_error", why, {"field": field})


def _clean_report(text: str) -> str:
    """The short note: [a-z0-9 _.-] (the contract), no run of 17+ letters or digits, no credential
    prefix; spaces collapsed."""
    note = " ".join(text.split())
    if _longest_run(note) > NOTE_RUN_MAX or _SECRET_START.search(note):
        raise _refuse("report", "A note holds short plain words only: not kept")
    return note


def _clean_failing(names: list[str]) -> list[str]:
    """Test NAMES only: the contract's node-id pattern, at most 20, no `..` or rooted path, no part
    longer than 32 letters or digits, no credential prefix."""
    out = []
    for name in names[:FAILING_MAX]:
        if (
            _longest_run(name) > NAME_RUN_MAX
            or _SECRET_START.search(name)
            or ".." in name
            or name.startswith("/")
            or "//" in name
        ):
            raise _refuse("failing", "This is not a plain test name: not kept")
        out.append(name)
    return out


def _move_snapshot(tx: Tx, row: sqlite3.Row) -> tuple[int, int]:
    """The tickets of the snapshot that are still In progress with the label go to Review, as the
    owner who pressed. A ticket that cannot move (it moved on, is archived, or the move is refused)
    is skipped, never an error for the report."""
    owner = str(row["requested_by"])
    snapshot = tx.query(
        "SELECT ticket_id, key FROM deploy_tickets WHERE deploy_id = ? ORDER BY position",
        (row["id"],),
    )
    still = ready_ids(tx, [str(t["ticket_id"]) for t in snapshot])
    moved = skipped = 0
    for item in snapshot:
        ticket = tx.query_one("SELECT * FROM tickets WHERE id = ?", (item["ticket_id"],))
        if (
            ticket is None
            or ticket["archived_at"] is not None
            or str(item["ticket_id"]) not in still
        ):
            skipped += 1
            continue
        try:
            with tx.savepoint():  # Tx's own road: a refused move leaves nothing of itself behind
                move_ticket_in_tx(
                    tx,
                    str(ticket["id"]),
                    actor_id=owner,
                    version=int(ticket["version"]),
                    status="review",
                    after_id=None,
                    extra={"code": "deployed", "deployId": str(row["id"])},
                )
        except ApiError:
            skipped += 1
        else:
            moved += 1
    return moved, skipped


_REPORT_REFUSED = {
    "deploy_closed": "This deploy has ended",
    "not_claimer": "Only the operator that claimed this deploy reports on it",
    "deploy_cancelling": "The owner cancelled this deploy: stop, and report `cancelled`",
    "not_cancelling": "Only a deploy the owner cancelled ends as cancelled",
    "sha_mismatch": "A deploy is done only for the sha the request pinned",
}


def report_deploy(
    db: Database,
    bus: Bus | None,
    ident: str,
    *,
    actor_id: str,
    revision: int,
    state: str,
    outcome: str | None,
    report: str,
    failing: list[str],
    deployed_sha: str | None,
    passed: int | None = None,
    failed: int | None = None,
) -> sqlite3.Row:
    """The operator's report. The claimer reports (progress `running` renews the lease, and the
    ends `done`, `failed`, `refused`), except that any operator may refuse a request nobody
    claimed. A request the owner cancelled while it ran is `cancelling`: the claimer may only END
    it (`cancelled`: I stopped; or `done`/`failed` if it finished anyway), never carry on (409
    `deploy_cancelling`), and the slot stays held until it does. A `done` needs `check_ok` and the
    pinned sha. The gate's output is kept as counts plus test names only."""
    if outcome not in _ENDS[state]:
        raise ApiError(
            "validation_error", "This outcome does not go with this state", {"field": "outcome"}
        )
    with write_tx(db, bus) as tx:
        row = get_deploy(tx, ident)
        _cas(row, revision)
        facts = deploy_facts(
            row,
            "report",
            actor_id=actor_id,
            state=state,
            outcome=outcome,
            deployed_sha=deployed_sha,
        )
        _decide(db, tx, row, facts, _REPORT_REFUSED)
        unclaimed_refusal = row["state"] == "requested"  # only a refusal comes this far unclaimed
        text, names = _clean_report(report), _clean_failing(failing)
        ended = state != "running"
        now = now_iso()
        tx.execute(
            "UPDATE deploys SET state = ?, outcome = ?, report = ?, failing_json = ?,"
            " passed_count = ?, failed_count = ?, finished_at = ?,"
            " lease_expires_at = ?,"
            " claimed_by = COALESCE(claimed_by, ?), claimed_at = COALESCE(claimed_at, ?),"
            " revision = revision + 1 WHERE id = ?",
            (
                state,
                outcome,
                text,
                json.dumps(names),
                passed,
                failed,
                now if ended else None,
                None if ended else iso_after(LEASE_S),
                actor_id if unclaimed_refusal else None,
                now if unclaimed_refusal else None,
                ident,
            ),
        )
        if state == "done":
            moved, skipped = _move_snapshot(tx, get_deploy(tx, ident))
            tx.execute(
                "UPDATE deploys SET moved_count = ?, skipped_count = ? WHERE id = ?",
                (moved, skipped, ident),
            )
        row = get_deploy(tx, ident)
        _announce(tx, actor_id, row, state)
        _audit(tx, actor_id, row, "deploy.report")
        return row


def cancel_deploy(
    db: Database, bus: Bus | None, ident: str, *, actor_id: str, owner_user_id: str, revision: int
) -> sqlite3.Row:
    """The owner cancels. A request nobody has taken ends at once. One that RUNS goes to
    `cancelling`
    and KEEPS its slot: the executor may be deploying right now, so a second deploy must not start
    beside it; the operator ends it (`cancelled`) when it has stopped. Nothing here ever frees the
    slot of a deploy an operator holds, and neither does time: an expired lease proves silence,
    not that the process stopped (see `force_release_deploy`)."""
    with write_tx(db, bus) as tx:
        _require_owner(tx, actor_id, owner_user_id)
        row = get_deploy(tx, ident)
        _cas(row, revision)
        role_asks.ask(tx, actor_id, "deploy.manage", str(row["project_id"]))
        code = _decide(
            db,
            tx,
            row,
            deploy_facts(row, "cancel", actor_id=actor_id),
            {
                "deploy_closed": "This deploy has ended",
                "deploy_cancelling": "Already cancelling: waiting for the operator to stop",
            },
        )
        if code == "cancelled":  # nobody has taken it
            tx.execute(
                "UPDATE deploys SET state = 'cancelled', outcome = 'cancelled', finished_at = ?,"
                " lease_expires_at = NULL, revision = revision + 1 WHERE id = ?",
                (now_iso(), ident),
            )
        else:
            tx.execute(
                "UPDATE deploys SET state = 'cancelling', revision = revision + 1 WHERE id = ?",
                (ident,),
            )
        row = get_deploy(tx, ident)
        _announce(tx, actor_id, row, code)
        _audit(tx, actor_id, row, "deploy.cancel")
        return row


def force_release_deploy(
    db: Database,
    bus: Bus | None,
    ident: str,
    *,
    actor_id: str,
    owner_user_id: str,
    revision: int,
    confirm: str,
) -> sqlite3.Row:
    """The owner's way out when the operator is gone: free the slot of a running or cancelling
    deploy. It needs (1) the typed sentence that names the risk, `the deploy may still be running`
    (a deploy this releases may still be deploying: a second one can then run beside it, and the
    only real fence is the host's own lock), and (2) an operator that has been silent past its
    lease (a live one is asked to stop instead: 409 `lease_alive`). The state is a terminal
    `cancelled` with the outcome `released`, audited as `deploy.force_release`, and every later
    report of that run is refused (the request is closed)."""
    if " ".join(confirm.lower().split()) != FORCE_PHRASE:
        raise ApiError(
            "validation_error",
            f"Type: {FORCE_PHRASE}",
            {"field": "confirm"},
        )
    with write_tx(db, bus) as tx:
        _require_owner(tx, actor_id, owner_user_id)
        row = get_deploy(tx, ident)
        _cas(row, revision)
        if str(row["state"]) not in HELD:
            raise ApiError(
                "not_held", "Only a running or cancelling deploy can be released", status=409
            )
        lease = row["lease_expires_at"]
        if lease is None or str(lease) > now_iso():
            raise ApiError(
                "lease_alive",
                "The operator reported within its lease: ask it to stop (cancel) instead",
                status=409,
            )
        role_asks.ask(tx, actor_id, "deploy.manage", str(row["project_id"]))
        tx.execute(
            "UPDATE deploys SET state = 'cancelled', outcome = 'released', report = ?,"
            " finished_at = ?, lease_expires_at = NULL, revision = revision + 1 WHERE id = ?",
            ("released by the owner", now_iso(), ident),
        )
        row = get_deploy(tx, ident)
        _announce(tx, actor_id, row, "released")
        _audit(tx, actor_id, row, "deploy.force_release")
        return row
