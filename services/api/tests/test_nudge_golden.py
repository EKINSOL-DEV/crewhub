"""CL-859 W2: today's nudge decisions and nudge texts, pinned byte for byte BEFORE they move into the
pure `nudge_policy` and `nudge_text` (a refactor changes nothing a person sees). In memory, no database."""

import hashlib
import itertools
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from crewhub_loops.domain import delivery_kinds
from crewhub_loops.domain.watchdog import Facts, Verdict, WatchdogConfig, decide, send_block_reasons

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def _minutes(m: int | None) -> datetime | None:
    return None if m is None else NOW - timedelta(minutes=m)


def _grid() -> list[tuple[Any, ...]]:
    """Every combination of the facts that change a decision (the thresholds are the defaults)."""
    rows = []
    axes = itertools.product(
        ("off", "observe", "nudge"),  # mode
        (None, "stalled", "attention"),  # state
        ("unavailable", "attended", "attention", "unattended"),  # verdict
        (None, "x"),  # excluded
        (False, True),  # reassigned
        (None, 5, 40),  # unattended for (min)
        (3, 25),  # quiet for (min)
        (None, 60),  # detected at (min ago)
        (0, 1, 2),  # nudges so far (2 = the budget is spent)
        (None, 10, 45),  # last nudge (min ago)
        (False, True),  # send blocked
        (None, "forwarded", "queued"),  # delivery state
        (False, True),  # escalated
    )
    for mode, state, kind, excl, re, un, quiet, det, n, last, blocked, dstate, esc in axes:
        if mode != "nudge" and (n or last or dstate or esc or blocked):
            continue  # those facts only matter in mode nudge
        if state is None and (det or n or last or dstate or esc):
            continue  # no open episode: no episode facts
        if state != "stalled" and (det or n or last or dstate or esc):
            continue  # only a stalled episode has them
        if state is not None and un is not None:
            continue  # the unattended time only decides an onset
        rows.append((mode, state, kind, excl, re, un, quiet, det, n, last, blocked, dstate, esc))
    return rows


def _decisions() -> list[str]:
    out = []
    for mode, state, kind, excl, re, un, quiet, det, n, last, blocked, dstate, esc in _grid():
        f = Facts(
            now=NOW,
            cfg=WatchdogConfig(mode=mode),
            verdict=Verdict(kind),
            last_activity=NOW - timedelta(minutes=quiet),
            state=state,
            excluded=excl,
            reassigned=re,
            unattended_since=_minutes(un),
            detected_at=_minutes(det),
            nudges=n,
            last_nudge_at=_minutes(last),
            nudge_delivery_state=dstate,
            nudge_delivery_updated_at=_minutes(20) if dstate else None,
            escalated=esc,
            send_blocked=blocked,
        )
        d = decide(f)
        out.append(f"{d.action}|{d.resolution}|{int(d.nudge)}")
    return out


def test_every_decision_of_today_is_pinned() -> None:
    decisions = _decisions()
    digest = hashlib.sha256("\n".join(decisions).encode()).hexdigest()
    counts = {k: decisions.count(k) for k in sorted(set(decisions))}
    assert (len(decisions), digest) == GOLDEN_DECISIONS, counts


def _blocks() -> list[str]:
    out = []
    cfg = WatchdogConfig()
    for open_delivery, last, agent_n, tick_n, joins, full in itertools.product(
        (False, True), (None, 5, 31), (0, 2, 3), (0, 4, 5), (False, True), (False, True)
    ):
        out.append(
            "|".join(
                send_block_reasons(
                    open_delivery=open_delivery,
                    last_stall_nudge_at=_minutes(last),
                    agent_nudges_last_hour=agent_n,
                    tick_nudges=tick_n,
                    now=NOW,
                    cfg=cfg,
                    joins_group=joins,
                    group_full=full,
                )
            )
        )
    return out


def test_every_send_gate_of_today_is_pinned() -> None:
    blocks = _blocks()
    digest = hashlib.sha256("\n".join(blocks).encode()).hexdigest()
    assert (len(blocks), digest) == GOLDEN_BLOCKS, {k: blocks.count(k) for k in sorted(set(blocks))}


class FakeReader:
    """The one query the stall lines make of the reader: the nudge event's payload."""

    def __init__(self, payload: dict[str, Any] | None) -> None:
        self.payload = payload

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> dict[str, Any] | None:
        assert "FROM events" in sql
        return None if self.payload is None else {"payload": json.dumps(self.payload)}


def _text(
    monkeypatch: pytest.MonkeyPatch,
    members: list[dict[str, Any]],
    kids: dict[str, str],
    payload: dict[str, Any] | None,
    row_extra: dict[str, Any] | None = None,
) -> str:
    monkeypatch.setattr(delivery_kinds, "stall_live_members", lambda *a, **k: members)
    monkeypatch.setattr(delivery_kinds, "open_children_text", lambda reader, ids: kids)
    row = {
        "ticket_id": "t1",
        "event_seq": 7,
        "created_at": "2026-12-19T12:00:00Z",
        **(row_extra or {}),
    }
    return delivery_kinds._stalled_message(  # type: ignore[arg-type]
        FakeReader(payload),
        row,
        "postman: [ev 7]",
        "https://h.example/p/acme/tickets/CL-21",  # type: ignore[arg-type]
    )


def member(i: str, key: str, quiet: str, nudges: int) -> dict[str, Any]:
    return {"id": i, "key": key, "quiet_since": quiet, "nudges": nudges}


def test_the_stall_lines_of_today_are_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "ticket": "CL-21",
        "quietMinutes": 47,
        "quietSince": "2026-12-19T10:29:00Z",
        "nudge": 1,
    }
    lone = [member("t1", "CL-21", "2026-12-19T10:29:00Z", 1)]
    assert _text(monkeypatch, lone, {}, payload) == (
        "postman: [ev 7] stalled CL-21: quiet 47 min (since 10:29 UTC), no one on it"
        " \u2014 reply on the ticket or move it: https://h.example/p/acme/tickets/CL-21"
    )
    assert _text(monkeypatch, [], {"t1": "2 of 5"}, {**payload, "nudge": 2}) == (
        "postman: [ev 7] stalled CL-21: quiet 47 min (since 10:29 UTC), no one on it"
        " \u2014 reply on the ticket or move it (CL-21: open subtasks 2 of 5) (reminder 2)"
        ": https://h.example/p/acme/tickets/CL-21"
    )
    assert _text(monkeypatch, [], {}, None).startswith(
        "postman: [ev 7] stalled : quiet 0 min (since ? UTC)"
    )
    many = [
        member("t1", "CL-21", "2026-12-19T11:13:00Z", 1),
        member("t2", "CL-41", "2026-12-19T10:29:00Z", 3),
    ]
    assert _text(monkeypatch, many, {"t2": "1 open"}, payload) == (
        "postman: [ev 7] stalled CL-21,CL-41: quiet 91 min (since 10:29 UTC) for the longest,"
        " no one on them \u2014 reply on each ticket or move it (CL-41: open subtasks 1 open)"
        " (reminder 3): https://h.example/p/acme/tickets/CL-21"
    )
    pair = [
        member("t1", "CL-21", "2026-12-19T11:13:00Z", 2),
        member("t2", "CL-41", "2026-12-19T10:29:00Z", 1),
    ]
    assert _text(monkeypatch, pair, {}, payload).endswith(
        " (reminder 2): https://h.example/p/acme/tickets/CL-21"
    )
    pair[0]["nudges"] = 1  # the highest of the group is 1: no reminder
    assert "reminder" not in _text(monkeypatch, pair, {}, payload)
    assert _text(monkeypatch, [], {}, None) == (
        "postman: [ev 7] stalled : quiet 0 min (since ? UTC), no one on it"
        " \u2014 reply on the ticket or move it: https://h.example/p/acme/tickets/CL-21"
    )
    other = [member("t9", "CL-9", "2026-12-19T11:00:00Z", 1)]  # the ticket it sits on has resumed
    assert _text(monkeypatch, other, {}, payload) == (
        "postman: [ev 7] stalled CL-9: quiet 60 min (since 11:00 UTC), no one on it"
        " \u2014 reply on the ticket or move it: https://h.example/p/acme/tickets/CL-9"
    )


GOLDEN_DECISIONS: tuple[int, str] = (
    7552,
    "00accbd4fc62c1193d0d387ba46340b2fe8eedb40935869b73ec5525f227d316",
)
GOLDEN_BLOCKS: tuple[int, str] = (
    216,
    "0eae1520a3d35c99845f2a0f62e15d961aef9269a7178f044030c09eedf30e42",
)


def test_a_rule_that_is_settled_never_asks_whether_one_more_nudge_may_go() -> None:
    """Rule 8 asks `may_nudge` only for an unattended ticket with budget left, rule 9 never: an
    attention verdict, or a spent budget, with a stored time of the wrong kind (naive, against the
    tick's aware clock) is still `none`, not a TypeError."""
    naive = datetime(2026, 12, 19, 11, 0)
    base = {
        "now": NOW,
        "cfg": WatchdogConfig(mode="nudge"),
        "last_activity": NOW,
        "state": "stalled",
        "last_nudge_at": naive,
    }
    assert decide(Facts(verdict=Verdict("attention"), nudges=1, **base)).action == "none"  # type: ignore[arg-type]
    assert decide(Facts(verdict=Verdict("unattended"), nudges=2, **base)).action == "none"  # type: ignore[arg-type]


def _stalled(**more: Any) -> Any:
    facts: dict[str, Any] = {
        "now": NOW,
        "cfg": WatchdogConfig(mode="nudge"),
        "verdict": Verdict("unattended"),
        "last_activity": NOW - timedelta(minutes=90),
        "state": "stalled",
        "detected_at": _minutes(60),
        "nudges": 1,
        "last_nudge_at": _minutes(30),
        **more,
    }
    return decide(Facts(**facts)).action


def test_the_boundaries_of_the_waits_are_pinned() -> None:
    """The exact minute of each wait (a `<` that became `<=` would pass the grid above)."""
    assert _stalled() == "nudge" and _stalled(last_nudge_at=_minutes(29)) == "none"  # re-nudge 30
    spent = {"nudges": 2, "nudge_delivery_state": "forwarded"}
    assert _stalled(**spent, nudge_delivery_updated_at=_minutes(15)) == "escalate"  # escalate 15
    assert _stalled(**spent, nudge_delivery_updated_at=_minutes(14)) == "none"
    assert _stalled(**spent, nudge_delivery_updated_at=None) == "none"  # no time: never
    assert _stalled(**spent, nudge_delivery_updated_at=_minutes(15), escalated=True) == "none"
    # activity must be AFTER the detection to resume the episode, not at it
    assert _stalled(last_activity=_minutes(60)) == "nudge"
    assert _stalled(last_activity=_minutes(59)) == "resume"
    assert _stalled(last_activity=_minutes(61)) == "nudge"
    cfg = WatchdogConfig()

    def blocked(last: int | None) -> tuple[str, ...]:
        return send_block_reasons(
            open_delivery=False,
            last_stall_nudge_at=_minutes(last),
            agent_nudges_last_hour=0,
            tick_nudges=0,
            now=NOW,
            cfg=cfg,
        )

    assert blocked(30) == () and blocked(29) == ("ticket_cooldown",)  # cooldown 30
