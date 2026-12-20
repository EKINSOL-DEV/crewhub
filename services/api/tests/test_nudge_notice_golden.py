"""CL-859 W2: the words of the watchdog's other notices (attention, unanswered escalation, the nudge's
own delivery alert, both Planned summaries), pinned byte for byte BEFORE they move into `nudge_text`.
The reads (`_payload`, `_tickets`, `_quiet`, `planned_members`) are replaced by fixed answers: what is
pinned is what is said from them. In memory, no database."""

from datetime import UTC, datetime
from typing import Any

import pytest

from crewhub_loops.domain import notification_lines as nl
from crewhub_loops.domain import watchdog

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
EM = "\u2014"


def _row(**more: Any) -> dict[str, Any]:
    return {
        "id": "n1",
        "ticket_key": "CL-1",
        "dedupe_key": "t:tid:3:attention",
        "created_at": "2026-12-19T11:30:00Z",
        "delivery_id": "d_1",
        "delivery_recipient_id": "lead-a",
        "delivery_reason": "stalled",
        "last_error": None,
        "code": "uncertain",
        "recipient_id": "r1",
        **more,
    }


def _fake(
    mp: pytest.MonkeyPatch,
    *,
    payload: dict[str, Any] | None = None,
    tickets: str = "CL-1,CL-2",
    quiet: tuple[object, object] = ("2026-12-19T10:29:00Z", 2),
) -> None:
    mp.setattr(nl, "_payload", lambda reader, sql, args: payload or {})
    mp.setattr(nl, "_tickets", lambda reader, row, state, by_delivery=False, track=False: tickets)
    mp.setattr(nl, "_quiet", lambda reader, row, payload, by_delivery=False: quiet)


def test_the_attention_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    named = {"members": [{"name": "lane-a", "status": "blocked"}, {"name": "b", "status": "idle"}]}
    _fake(monkeypatch, payload=named)
    assert nl._attention(None, _row(), NOW) == "postman: attention CL-1,CL-2: lane-a blocked 30 min"  # type: ignore[arg-type]
    _fake(monkeypatch, payload={"agent": "lead-z"})
    assert nl._attention(None, _row(), NOW) == "postman: attention CL-1,CL-2: lead-z blocked 30 min"  # type: ignore[arg-type]
    _fake(monkeypatch)
    assert nl._attention(None, _row(), NOW) == "postman: attention CL-1,CL-2: lane blocked 30 min"  # type: ignore[arg-type]
    assert nl._attention(None, _row(dedupe_key="x"), NOW) is None  # type: ignore[arg-type]


def test_the_unanswered_escalation_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch)
    assert nl._unanswered(None, _row(), NOW) == (  # type: ignore[arg-type]
        "postman: stalled CL-1,CL-2 unanswered: lead-a quiet 91 min (since 10:29 UTC), 2 nudges, d_1"
    )
    _fake(monkeypatch, quiet=("2026-12-19T10:29:00Z", 250))  # a count out of range reads 0
    assert nl._unanswered(None, _row(delivery_recipient_id=None), NOW) == (  # type: ignore[arg-type]
        "postman: stalled CL-1,CL-2 unanswered: lane quiet 91 min (since 10:29 UTC), 0 nudges, d_1"
    )
    _fake(monkeypatch, quiet=(None, 1))
    assert nl._unanswered(None, _row(), NOW) is None  # type: ignore[arg-type]
    _fake(monkeypatch, quiet=("not a time", 1))
    assert nl._unanswered(None, _row(), NOW) is None  # type: ignore[arg-type]


def test_the_alert_of_a_nudges_own_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch)
    assert nl._nudge_alert(None, _row(last_error="no_pane"), NOW) == (  # type: ignore[arg-type]
        "postman: stalled CL-1,CL-2 nudge uncertain: lead-a quiet 91 min (since 10:29 UTC),"
        " nudge 2, d_1 (no_pane)"
    )
    assert nl._nudge_alert(None, _row(code="unroutable"), NOW) == (  # type: ignore[arg-type]
        "postman: stalled CL-1,CL-2 nudge unroutable: lead-a quiet 91 min (since 10:29 UTC),"
        " nudge 2, d_1 (?)"
    )
    assert nl._nudge_alert(None, _row(delivery_reason="lane"), NOW) is None  # type: ignore[arg-type]


def _members(n: int, owners: int = 1) -> list[dict[str, str]]:
    return [{"key": f"CL-{i}", "assignee_id": f"agent{i % owners}"} for i in range(1, n + 1)]


def test_both_planned_summaries(monkeypatch: pytest.MonkeyPatch) -> None:
    shown = watchdog.PLANNED_SHOWN

    def with_members(members: list[dict[str, str]]) -> None:
        monkeypatch.setattr(watchdog, "planned_members", lambda reader, nid, rid: members)

    with_members(_members(1))
    assert nl._planned(None, _row(code="planned_stale"), NOW) == (  # type: ignore[arg-type]
        f"postman: planned: 1 ticket in Planned > {watchdog.PLANNED_AGENT_MIN} min: CL-1"
        f" {EM} start it or say why on the ticket"
    )
    with_members(_members(shown + 2))
    first = nl._planned(None, _row(code="planned_stale"), NOW)  # type: ignore[arg-type]
    assert first is not None and first.endswith(
        f" (+2 more) {EM} start each or say why on the ticket"
    )
    assert f"{shown + 2} tickets in Planned >" in first
    with_members(_members(4, owners=4))
    assert nl._planned(None, _row(code="planned_stale_late"), NOW) == (  # type: ignore[arg-type]
        f"postman: planned: 4 tickets in Planned > {watchdog.PLANNED_COORDINATOR_MIN} min:"
        " CL-1,CL-2,CL-3,CL-4, held by agent0,agent1,agent2,+1"
    )
    with_members([])
    assert nl._planned(None, _row(code="planned_stale"), NOW) is None  # type: ignore[arg-type]
