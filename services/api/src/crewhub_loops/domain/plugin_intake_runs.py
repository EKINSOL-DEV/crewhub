"""One private lead invitation per request, available only to an offline in-memory host.

The caller supplies the authenticated lead at both boundaries. Only the immutable
brief may be handed to the advisor. There is no model, task, timer or live registration
here. Every response is rechecked in a fresh transaction before the lead can record it.
"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Final
from weakref import ReferenceType, ref

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import plugin_receipts, plugins
from crewhub_loops.domain.intake_history import Scope
from crewhub_loops.domain.intake_lead import Lead, Run, _lead
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins import intake_guard
from crewhub_loops.timeutil import parse_iso, utcnow

_MAX_IN_FLIGHT: Final = 8
_SERVICE: Final = "intake_offline_runs"


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class Invitation:
    """Identity stays inside core. Reconstructing the same brief cannot redeem it."""

    brief: advice.Brief = field(repr=False)


@dataclass(frozen=True, slots=True)
class _Pending:
    run: Run
    # Never retain private text after the host lets its invitation go.
    invitation: ReferenceType[Invitation]
    expires: datetime
    versions: tuple[str, int, int, int]


def _scope(tx: Tx, project: str, request_id: str) -> tuple[Scope, datetime]:
    if not request_id or request_id.startswith("@"):
        raise ApiError("not_found", "Intake request not found")
    rows = tx.query(
        "SELECT stream_id, max(revision) AS revision FROM p_intake_history"
        " WHERE project_id=? AND stream_id IN (?,'@policy','@prompt') GROUP BY stream_id",
        (project, request_id),
    )
    versions = {row["stream_id"]: row["revision"] for row in rows}
    sent = tx.query_one(
        "SELECT created_at FROM p_intake_history WHERE project_id=? AND stream_id=?"
        " AND kind IN ('submit','reply') ORDER BY revision DESC LIMIT 1",
        (project, request_id),
    )
    if sent is None:
        raise ApiError("not_found", "Intake request not found")
    scope = Scope(
        project,
        request_id,
        versions[request_id],
        versions.get("@policy", 0),
        versions.get("@prompt", 0),
    )
    return scope, parse_iso(sent["created_at"]) + advice.TIMEOUT


def _agent(actor: Principal) -> None:
    if (
        actor.kind != "agent"
        or actor.agent_role != "lead"
        or actor.via != "key"
        or actor.key_scope != "agent"
        or actor.bound_user is not None
        or actor.restricted
        or actor.reader
        or actor.builder_reader
        or actor.viewer
    ):
        raise ApiError("forbidden", "A restricted Intake lead run is required")


class OfflineRuns:
    """Opt in explicitly for one isolated host. No provider gets a database or actor."""

    def __init__(self, host: IntakeHost) -> None:
        if host.app.db.path != ":memory:" or host.resolve_run is not None:
            raise store.UnavailableError("An isolated Intake host is required")
        self._host = host
        self._pending: dict[tuple[str, str], _Pending] = {}
        with host.app.db.lock:
            if host.app.services.setdefault(_SERVICE, self) is not self:
                raise store.ConflictError("An Intake run service is already registered")

    def close(self) -> None:
        app = self._host.app
        with app.db.lock:
            if app.services.get(_SERVICE) is self:
                del app.services[_SERVICE]
            self._pending.clear()

    def _active(self) -> None:
        app = self._host.app
        if app.db.path != ":memory:" or app.services.get(_SERVICE) is not self:
            raise store.UnavailableError("The offline Intake service is unavailable")
        now = utcnow()
        self._pending = {
            k: v for k, v in self._pending.items() if now < v.expires and v.invitation() is not None
        }

    def _versions(self, tx: Tx, actor: Principal, project: str) -> tuple[str, int, int, int]:
        if _lead(tx, project) != actor.id:
            raise ApiError("forbidden", "Current project lead required")
        active = self._host._active(tx, project)
        if active is None:
            raise store.UnavailableError("Intake is not active in this project")
        channel = active[2].plugin.channel
        revision = tx.query_one(
            "SELECT revision FROM project_access_revisions WHERE project_id=?"
            " ORDER BY revision DESC LIMIT 1",
            (project,),
        )
        if revision is None:
            raise store.UnavailableError("Intake needs a reviewed project")
        return (
            channel,
            plugin_receipts.revision_of(tx, project, intake_guard.ID, channel),
            plugins.state_of(tx, project, intake_guard.ID)[1],
            revision["revision"],
        )

    def _bound(self, tx: Tx, actor: Principal, run: Run) -> Lead:
        def resolve(current: Tx, project: str, request_id: str) -> Run | None:
            if (
                current is tx
                and not tx.ended
                and (project, request_id) == (run.scope.project_id, run.scope.request_id)
            ):
                return run
            return None

        return Lead(tx, actor, run, replace(self._host, resolve_run=resolve))

    def offer(self, actor: Principal, project: str, request_id: str) -> Invitation:
        _agent(actor)
        app = self._host.app
        key = project, request_id
        committed: list[Invitation] = []
        # Keep reservation and commit together, with no external operation under the lock.
        with app.db.lock:
            self._active()
            with write_tx(app.db, after_commit=lambda: committed.append(invitation)) as tx:
                versions = self._versions(tx, actor, project)
                scope, expires = _scope(tx, project, request_id)
                old = self._pending.get(key)
                if (
                    old
                    and old.run.scope == scope
                    and old.versions == versions
                    and old.run.lead_id == actor.id
                ):
                    raise store.ConflictError("A lead is already reviewing this request")
                if old is None and len(self._pending) >= _MAX_IN_FLIGHT:
                    raise store.UnavailableError("All Intake review slots are occupied")
                run = Run(scope, actor.id)
                invitation = Invitation(self._bound(tx, actor, run).input())
            if not committed or utcnow() >= expires:
                raise store.ConflictError("This Intake invitation is no longer current")
            self._pending[key] = _Pending(run, ref(invitation), expires, versions)
            return invitation

    def record(self, actor: Principal, invitation: Invitation, answer: object) -> int:
        return self._finish(actor, invitation, answer, failed=False)

    def failed(self, actor: Principal, invitation: Invitation) -> int:
        return self._finish(actor, invitation, None, failed=True)

    def _finish(
        self, actor: Principal, invitation: Invitation, answer: object, *, failed: bool
    ) -> int:
        _agent(actor)
        app = self._host.app
        committed: list[int] = []
        with app.db.lock:
            self._active()
            if type(invitation) is not Invitation:
                raise store.ConflictError("This Intake invitation is no longer current")
            pending = next(
                (p for p in self._pending.values() if p.invitation() is invitation), None
            )
            if pending is None:
                raise store.ConflictError("This Intake invitation is no longer current")
            if pending.run.lead_id != actor.id:
                raise ApiError("forbidden", "Current project lead required")
            scope = pending.run.scope
            # A matching attempt consumes the invitation, even on a refusal.
            del self._pending[scope.project_id, scope.request_id]
            with write_tx(app.db, after_commit=lambda: committed.append(revision)) as tx:
                if self._versions(tx, actor, scope.project_id) != pending.versions:
                    raise store.ConflictError("The Intake permissions changed")
                lead = self._bound(tx, actor, pending.run)
                revision = lead.failed() if failed else lead.record(answer)
            if not committed:
                raise store.ConflictError("Intake did not save this response")
            return revision
