"""`GET /api/lane-watch/{state,alerts,alerts/{id}}` (CL-82 K2c; PLAN-crewhub-loops-wake §4.2) and
`POST /api/lane-watch/{ack,quiet}` (CL-107 K3b; §3f): the lane's lead, an admin or the coordinator.

Who may read what is `domain/lane_reads.scope_of`; nothing here carries screen text.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.lanes import (
    AlertState,
    LaneAlertResponse,
    LaneAlertsResponse,
    LaneMarkRequest,
    LaneMarkResponse,
    LaneQuietRequest,
    LaneStateResponse,
)
from crewhub_loops.domain import lane_marks, lane_reads
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import utcnow

MOUNT_ORDER = 550  # CL-592.1: where create_app mounts this router (today's order)
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "system_role": [
        ("POST", "/api/lane-watch/ack"),
        ("POST", "/api/lane-watch/prompted"),
        ("POST", "/api/lane-watch/quiet"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "probe_read": [
        ("GET", "/api/lane-watch/alerts", "lane-watch"),
        ("GET", "/api/lane-watch/alerts/{ident}", "lane-watch"),
        ("GET", "/api/lane-watch/state", "lane-watch"),
    ],
}
router = APIRouter(prefix="/api")


@router.get("/lane-watch/state")
def lane_state(
    principal: PrincipalDep,
    state: StateDep,
    lead: Annotated[str | None, Query(max_length=64)] = None,
    host: Annotated[str | None, Query(max_length=63)] = None,
) -> LaneStateResponse:
    scope = lane_reads.scope_of(state.db, principal)
    lanes, age = lane_reads.lane_state(state.db, scope, now=utcnow(), lead=lead, host=host)
    return LaneStateResponse.model_validate({"lanes": lanes, "watcher_age_s": age})


@router.get("/lane-watch/alerts")
def lane_alerts(
    principal: PrincipalDep,
    state: StateDep,
    lead: Annotated[str | None, Query(max_length=64)] = None,
    lane: Annotated[str | None, Query(max_length=64)] = None,
    alert_state: Annotated[AlertState | None, Query(alias="state")] = None,
    since: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=lane_reads.MAX_LIMIT)] = 50,
) -> LaneAlertsResponse:
    scope = lane_reads.scope_of(state.db, principal)
    rows = lane_reads.list_alerts(
        state.db, scope, lead=lead, lane=lane, state=alert_state, since=since, limit=limit
    )
    return LaneAlertsResponse.model_validate({"alerts": rows})


@router.get("/lane-watch/alerts/{ident}")
def lane_alert(ident: str, principal: PrincipalDep, state: StateDep) -> LaneAlertResponse:
    scope = lane_reads.scope_of(state.db, principal)
    return LaneAlertResponse.model_validate({"alert": lane_reads.get_alert(state.db, scope, ident)})


@router.post("/lane-watch/ack")
def lane_ack(body: LaneMarkRequest, principal: PrincipalDep, state: StateDep) -> LaneMarkResponse:
    with write_tx(state.db, state.bus) as tx:
        host, session, name, _ = lane_marks.mark(
            tx,
            principal,
            kind="ack",
            name=body.name,
            session=body.session,
            host=body.host,
            now=utcnow(),
        )
    return LaneMarkResponse(kind="ack", host=host, session=session, name=name)


@router.post("/lane-watch/quiet")
def lane_quiet(
    body: LaneQuietRequest, principal: PrincipalDep, state: StateDep
) -> LaneMarkResponse:
    with write_tx(state.db, state.bus) as tx:
        host, session, name, until = lane_marks.mark(
            tx,
            principal,
            kind="quiet",
            name=body.name,
            session=body.session,
            host=body.host,
            minutes=body.minutes,
            now=utcnow(),
        )
    return LaneMarkResponse(kind="quiet", host=host, session=session, name=name, until=until)


@router.post("/lane-watch/prompted")
def lane_prompted(
    body: LaneMarkRequest, principal: PrincipalDep, state: StateDep
) -> LaneMarkResponse:
    """`crewhub lane prompt` (CL-173): the lane's lead gave it input, so the quiet that follows is
    expected: hold its quiet wake for `lane_marks.HOLD_MINUTES`."""
    with write_tx(state.db, state.bus) as tx:
        host, session, name, until = lane_marks.mark(
            tx,
            principal,
            kind="hold",
            name=body.name,
            session=body.session,
            host=body.host,
            now=utcnow(),
        )
    return LaneMarkResponse(kind="quiet", host=host, session=session, name=name, until=until)
