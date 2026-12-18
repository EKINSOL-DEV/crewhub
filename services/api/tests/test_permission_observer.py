"""CL-865: the roles shadow. Two behaviours, in memory, no file, no process, no waiting."""

import asyncio

from crewhub_loops.api.permission_observer_mw import PermissionObserver
from crewhub_loops.auth.permission_observer import (
    QUEUE_MAX,
    UNKNOWN,
    Event,
    Observer,
    Standing,
    Who,
    judge,
)

AGENT = Who("ag_1", "agent", None, "lead", "agent", False, False, False, False)


def event(method: str, template: str, status: int, who: Who = AGENT) -> Event:
    return Event("2026-12-18", method, template, status, who, None, None)


def test_an_outside_agent_loses_and_a_create_without_a_project_is_never_a_loss() -> None:
    outside = judge(event("POST", "/api/tickets/{ref}/comments", 403), Standing("p", False, False))
    assert [(r.guard, r.catalogue, r.proposed, r.problem) for r in outside] == [
        ("refused", "allow", "deny", None)
    ]
    unresolved = judge(event("POST", "/api/tickets", 201), UNKNOWN)
    assert unresolved  # a create names several actions: every one is undetermined, none a loss
    assert {(r.kind, r.catalogue, r.proposed) for r in unresolved} == {
        ("agent?", "unknown", "unknown")
    }
    member = judge(event("POST", "/api/tickets/{ref}/comments", 201), Standing("p", True, False))
    assert [(r.guard, r.proposed) for r in member] == [("allowed", "allow")]


def test_a_full_queue_drops_and_a_failing_observer_never_touches_the_request() -> None:
    observer = Observer(path=None)  # type: ignore[arg-type]  # never started: no file is opened
    for _ in range(QUEUE_MAX + 1):
        observer.submit(event("POST", "/api/tickets", 201))
    assert observer.health()["droppedQueueFull"] == 1

    def broken(_: Event) -> None:
        raise RuntimeError("the sink fails")

    class Route:
        path = "/api/tickets"

    sent: list[dict[str, object]] = []

    async def app(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
        scope["route"] = Route()
        scope["state"] = {"principal": AGENT}
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def receive() -> dict[str, object]:
        return {"type": "http.request"}

    asyncio.run(
        PermissionObserver(app, sink=broken)({"type": "http", "method": "POST"}, receive, send)  # type: ignore[arg-type]
    )
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]
    assert sent[0]["status"] == 201
