"""CL-532 slice B: the glue between the in-memory pane channel (`pane_channel.py`) and the
database it reads and
audits (docs/notes/cl532-agent-pane-in-the-web.md §2, §6, §7).

Reads from the database: the agent's lane row (session, pane, revision, and the computer that
holds it: `host_id`,
checked by `lane_host.require_lane_host`) and whether the owner's web session is still valid.
Writes to it: ONLY the
audit rows of §7, one when a view is opened and one when it ends, with the count of reads and
never a screen.
"""

import os
import re
import threading
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import ended_sessions
from crewhub_loops.domain import audit, lane_host
from crewhub_loops.domain.hosts import working_host
from crewhub_loops.domain.pane_channel import READ_TTL_S, SEND_TTL_S, Lease, PaneChannel
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")


_MAKE = threading.Lock()


def channel(state: AppState) -> PaneChannel:
    """The ONE channel of this process. A server run with more than one API process would keep a
    lease in one and
    poll another: it refuses (fail closed)."""
    for variable in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = os.environ.get(variable, "1") or "1"
        if raw.isdigit() and int(raw) > 1:
            raise ApiError(
                "channel_off", "The terminal view needs a single API process", status=503
            )
    with _MAKE:  # two first calls make ONE channel
        found = state.services.get("pane_channel")
        if found is None:
            found = PaneChannel()
            state.services["pane_channel"] = found
    if found.host_alive is None:
        db_h = state.db
        # CL-768 (one device): alive = THIS install's working host (enabled, a live key, not the
        # folders-only key)
        found.host_alive = lambda host: host is not None and host == working_host(db_h)
    if found.session_alive is None:
        db = state.db
        found.session_alive = lambda th: (
            not ended_sessions.is_ended(th)
            and db.query_one(
                "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?", (th, now_iso())
            )
            is not None
        )
    assert isinstance(found, PaneChannel)
    return found


def _flush(state: AppState, chan: PaneChannel) -> None:
    """One audit row for every view that ended (who, which agent, how it ended, how many reads) and
    for every send that finished (the kind, the key word or the text's LENGTH). Never a screen,
    never the text. A record leaves the channel only AFTER its row committed: a failed write
    leaves it (and the rest) for the next flush."""
    with chan.lock:
        for done in chan.pending_sends():
            with write_tx(state.db, None) as tx:
                audit.record(
                    tx,
                    actor_id=done.owner,
                    action=f"terminal.{done.kind}",
                    target_id=done.agent,
                    outcome=done.outcome,
                    evidence=(
                        {"word": done.size}
                        if done.kind == "key"
                        else {"outcome": done.outcome}  # a trust answer: the outcome, no screen
                        if done.kind == "trust"
                        else {"length": int(done.size)}
                    ),
                    transition=f"host {done.host}",
                )
            chan.done_sends(done)
        for end in chan.pending_ended():
            with write_tx(state.db, None) as tx:
                audit.record(
                    tx,
                    actor_id=end.owner,
                    action="terminal.close",
                    target_id=end.agent,
                    outcome=end.reason,
                    evidence={"reads": end.reads},
                    transition=f"host {end.host}",
                )
            chan.done_ended(end)


def _lane(state: AppState, agent: str) -> dict[str, Any]:
    row = state.db.query_one("SELECT host_id FROM agent_lanes WHERE agent_id = ?", (agent,))
    if row is None or row["host_id"] is None:
        raise ApiError("no_host", "This computer does not hold that agent's terminal", status=409)
    return lane_host.require_lane_host(state.db, agent, row["host_id"])


def sweep(state: AppState) -> None:
    """The API's own timer calls this every few seconds: an expired or idle lease, a signed-out
    owner, a
    disabled or revoked computer end their views and drop the snapshots without anybody calling.
    Nothing
    is made when no view was ever opened."""
    if state.services.get("pane_channel") is None:
        return
    try:
        chan = channel(state)
    except ApiError:
        return
    chan.sweep()
    _flush(state, chan)


def open_view(
    state: AppState, owner: str, owner_session: str, agent: str, take_over: bool = False
) -> Lease:
    chan = channel(state)
    if state.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (agent,)) is None:
        raise ApiError("not_found", "No such agent")
    lane = _lane(state, agent)  # refused (`no_host`) unless the polling host IS the lane's host
    try:
        lease = chan.open(
            owner,
            owner_session,
            agent,
            lane["host_id"],
            lane["session"],
            lane["pane"],
            lane["revision"],
            take_over,
            lane["kind"],
        )
    finally:
        _flush(state, chan)  # a view that was taken over leaves its audit row
    with write_tx(state.db, None) as tx:
        audit.record(
            tx,
            actor_id=owner,
            action="terminal.open",
            target_id=agent,
            outcome="opened",
            evidence={},
            transition=f"host {lease.host}",
        )
    _flush(state, chan)
    return lease


def _live(
    state: AppState, owner_session: str, agent: str, lease_id: str
) -> tuple[PaneChannel, Lease]:
    chan = channel(state)
    try:
        found = chan.lease_of(lease_id, owner_session, agent)
    finally:
        _flush(state, chan)
    _revalidate(state, chan, found)
    if found.ended is not None:
        _flush(state, chan)
        raise ApiError("view_closed", "This view is closed", status=410)
    return chan, found


def _revalidate(state: AppState, chan: PaneChannel, lease: Lease) -> None:
    """The lane row still says what the lease was bound to (pane, session, revision) and this
    host still holds it."""
    try:
        now = _lane(state, lease.agent)
    except ApiError:
        chan.close(lease, "binding_changed")
        return
    chan.change(lease.id, now["session"], now["pane"], now["revision"], now["host_id"])


def read_view(
    state: AppState, owner_session: str, agent: str, lease_id: str
) -> tuple[dict[str, Any] | None, bool]:
    """(the newest snapshot, whether input is on in this view)."""
    chan = channel(state)
    with chan.lock:
        chan, lease = _live(state, owner_session, agent, lease_id)
        try:
            return chan.read(lease), lease.input
        finally:
            _flush(state, chan)


def enable_input(
    state: AppState, owner: str, owner_session: str, agent: str, lease_id: str
) -> None:
    """The owner's ONE tap, for this view session. Logged; ends with the view."""
    chan = channel(state)
    with chan.lock:
        chan, lease = _live(state, owner_session, agent, lease_id)
        if not lease.input:
            with write_tx(
                state.db, None
            ) as tx:  # the row commits FIRST; a failure leaves input off
                audit.record(
                    tx,
                    actor_id=owner,
                    action="terminal.input_on",
                    target_id=agent,
                    outcome="enabled",
                    evidence={},
                    transition=f"host {lease.host}",
                )
            chan.enable_input(lease)


def send(
    state: AppState, owner_session: str, agent: str, lease_id: str, kind: str, value: str
) -> None:
    """Queue ONE key or text line (the model checked the values; the channel checks the rest)."""
    chan = channel(state)
    with chan.lock:
        chan, lease = _live(state, owner_session, agent, lease_id)
        try:
            chan.send(lease, kind, value)
        finally:
            _flush(state, chan)


def touch_view(
    state: AppState, owner_session: str, agent: str, lease_id: str, activity: bool
) -> None:
    chan = channel(state)
    with chan.lock:
        chan, lease = _live(state, owner_session, agent, lease_id)
        if activity:
            chan.activity(lease)
        else:
            chan.heartbeat(lease)


def close_view(state: AppState, owner_session: str, agent: str, lease_id: str) -> None:
    chan = channel(state)
    try:
        chan.close(chan.lease_of(lease_id, owner_session, agent))
    except ApiError:
        pass  # already gone: closing twice is fine
    _flush(state, chan)


def poll(state: AppState, host: str, boot: str | None = None) -> tuple[int, list[dict[str, Any]]]:
    chan = channel(state)
    with chan.lock:
        for lease in [x for x in chan.leases.values() if x.host == host]:
            _revalidate(
                state, chan, lease
            )  # a changed binding ends the lease BEFORE the host is handed anything
        count, items = chan.poll(host, boot)
        _flush(state, chan)
        ages = [chan.work_age_ms(work) for work, _ in items]
    return count, [
        {
            "id": work.id,
            "kind": work.kind,
            "seq": work.seq,
            "lease": lease.id,
            "agent": lease.agent,
            "host": lease.host,
            "session": lease.session,
            "pane": lease.pane,
            "revision": lease.revision,
            "program": lease.program,
            "instance": lease.instance,
            "key": work.value if work.kind == "key" else None,
            "text": work.value if work.kind == "text" else None,
            "age_ms": age,
            "ttl_ms": (READ_TTL_S if work.kind == "read" else SEND_TTL_S) * 1000,
        }
        for (work, lease), age in zip(items, ages, strict=True)
    ]


def answer(
    state: AppState,
    host: str,
    work_id: str,
    binding: dict[str, Any],
    word: str,
    lines: list[str],
    hint: str = "none",
) -> None:
    chan = channel(state)
    clean = [_CONTROL.sub(" ", line) for line in lines]
    with chan.lock:
        found = chan.lease_for_work(work_id)
        if found is not None and found.host == host:
            _revalidate(
                state, chan, found
            )  # the lane may have changed since the check: a stale answer is dropped
        try:
            chan.answer(host, work_id, binding, word, clean, now_iso(), hint)
        finally:
            _flush(state, chan)


def check(state: AppState, host: str, lease_id: str, work_id: str | None = None) -> bool:
    chan = channel(state)
    with chan.lock:
        found = chan.leases.get(lease_id)
        if found is not None:
            _revalidate(state, chan, found)
        ok = chan.check(host, lease_id, work_id)
        _flush(state, chan)
    return ok
