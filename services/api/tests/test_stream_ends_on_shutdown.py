"""At the stop signal the open event streams end at once (CL-274), so the api does not refuse new calls while it waits for a stream that never ends.

No real server: the stream generator over an in-memory database, its bus closed the way `serve.Server.shutdown` does it (`close_all`).
"""

import asyncio
from base64 import urlsafe_b64encode
from pathlib import Path

import pytest

from crewhub_loops.api.bus import Bus, close_all
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.stream import EventFilter, stream_events
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate


async def drain(stream: object) -> list[bytes]:
    lines: list[bytes] = []
    async for line in stream:  # type: ignore[attr-defined]
        lines.append(line)
    return lines


def test_a_waiting_stream_ends_when_the_buses_are_closed_and_close_all_is_safe_twice() -> None:
    close_all()  # no bus of this test yet: nothing to close, no error
    db = Database(":memory:")
    migrate(db.conn)
    bus = Bus()

    async def scenario() -> tuple[list[bytes], float]:
        loop = asyncio.get_running_loop()
        stream = stream_events(
            db, bus, after=0, flt=EventFilter(viewer_id="nobody", operator=True), revalidate=None
        )
        task = asyncio.create_task(drain(stream))
        for _ in range(
            50
        ):  # let the stream reach its wait (its first read is synchronous): yields, not a 0.3 s sleep
            await asyncio.sleep(0)
        await asyncio.sleep(
            0.02
        )  # the stream is now waiting for a change (heartbeat 15 s, recheck 5 s away)
        assert not task.done()
        started = loop.time()
        close_all()
        close_all()  # twice
        lines = await asyncio.wait_for(task, timeout=2.0)
        return lines, loop.time() - started

    lines, took = asyncio.run(scenario())
    assert took < 1.0  # at once, not after the 5 s recheck or the 15 s heartbeat
    assert lines == []  # it just ends: no error line a client would show
    assert bus.closing


def test_a_stream_opened_after_the_close_ends_without_waiting() -> None:
    db = Database(":memory:")
    migrate(db.conn)
    bus = Bus()
    bus.close()

    async def scenario() -> list[bytes]:
        stream = stream_events(
            db, bus, after=0, flt=EventFilter(viewer_id="nobody", operator=True), revalidate=None
        )
        return await asyncio.wait_for(drain(stream), timeout=1.0)

    assert asyncio.run(scenario()) == []


def test_a_reconnect_with_only_last_event_id_resumes_there_and_never_goes_live_by_mistake() -> None:
    """CL-403 (the outside review on #761): a client that reconnects with just the Last-Event-ID header must not open a live stream and silently skip what was committed while it was away. CL-406: anything that is not an integer is judged as a cursor and is the one 410."""
    from crewhub_loops.api.cursor import CursorBox, derive_key
    from crewhub_loops.api.routers.events import open_cursor, resolve_resume

    assert resolve_resume(None, None, "41") == (41, None)  # the header is `after`
    assert resolve_resume(7, None, "41") == (7, None)  # the query wins when both are given
    assert resolve_resume(None, None, None) == (None, None)  # neither: live, as documented
    assert resolve_resume(0, None, None) == (0, None)
    with pytest.raises(ApiError) as both:  # only a malformed REQUEST is a 400
        resolve_resume(1, "x", None)
    assert both.value.status == 400
    db = Database(":memory:")
    migrate(db.conn)
    box = CursorBox(derive_key(b"k" * 32))
    mine = EventFilter(viewer_id="me")
    real = box.seal(mine, 0, 0)
    cut = real[:30]  # a truncated token, and a cursor longer than 128 characters
    for bad in ("", "abc", "-1", "4.5", "1e3", "４１", str(2**62 + 1), cut, "A" * 129, "A" * 500):
        after, token = resolve_resume(None, None, bad)
        assert after is None and token is not None  # never a silent live stream, never a 400
        with pytest.raises(ApiError) as caught:
            open_cursor(box, token, mine, db)
        assert (caught.value.status, caught.value.code) == (410, "cursor_expired")


def test_every_cursor_failure_runs_the_same_steps() -> None:
    """The outside review on #818: the tail is read first, whatever the token; forged, foreign, old-key and too-new differ in nothing."""
    from crewhub_loops.api.cursor import CursorBox, derive_key
    from crewhub_loops.api.routers import events as route

    db = Database(":memory:")
    migrate(db.conn)
    box = CursorBox(derive_key(b"k" * 32))
    mine = EventFilter(viewer_id="me")
    reads = []
    real_tail = route.current_tail
    route.current_tail = lambda d: reads.append(1) or real_tail(d)  # type: ignore[assignment]
    try:
        for token, flt in (
            (box.seal(mine, 0, 99), mine),  # a valid token, too new
            ("forged", mine),
            (box.seal(EventFilter(viewer_id="you"), 0, 0), mine),  # another caller's
            (CursorBox(derive_key(b"j" * 32)).seal(mine, 0, 0), mine),  # an old key
        ):
            before = len(reads)
            with pytest.raises(ApiError):
                route.open_cursor(box, token, flt, db)
            assert len(reads) - before == 1  # one tail read each, the same road
    finally:
        route.current_tail = real_tail  # type: ignore[assignment]


def test_a_sealed_cursor_opens_only_for_its_caller_and_filter_and_every_failure_is_one_410() -> (
    None
):
    """CL-406: the token hides W; a forged, foreign, re-filtered, damaged or too-new token is the SAME 410."""
    from crewhub_loops.api.cursor import CursorBox, derive_key
    from crewhub_loops.api.routers.events import open_cursor

    key = b"k" * 32
    assert derive_key(key) != key and derive_key(key) != derive_key(
        b"j" * 32
    )  # a labelled derivation
    box = CursorBox(derive_key(key))
    mine, other = EventFilter(viewer_id="me"), EventFilter(viewer_id="you")
    token = box.seal(mine, 5, 9)
    assert box.open(token, mine) == (5, 9)
    assert box.seal(mine, 5, 9) != token and len(box.seal(mine, 1, 2)) == len(
        token
    )  # no hint in it
    assert box.seal(mine, 7, 3) and box.open(box.seal(mine, 7, 3), mine) == (
        7,
        7,
    )  # W never below S
    damaged = token[:-1] + ("A" if token[-1] != "A" else "B")
    failures = []
    for bad, flt in (
        (token, other),  # another caller's token
        (token, EventFilter(viewer_id="me", project="p")),  # the same caller, another filter
        (damaged, mine),  # forged / damaged
        ("x", mine),
        ("é" * 10, mine),
        ("A" * 400, mine),
        (CursorBox(derive_key(b"j" * 32)).seal(mine, 5, 9), mine),  # an old key (a rotation)
    ):
        with pytest.raises(ApiError) as caught:
            box.open(bad, flt)
        failures.append((caught.value.status, caught.value.code, str(caught.value)))
    assert len(set(failures)) == 1 and failures[0][:2] == (410, "cursor_expired")
    db = Database(":memory:")
    migrate(db.conn)  # the log is empty: a W above its tail is a restored backup
    with pytest.raises(ApiError) as restored:
        open_cursor(box, box.seal(mine, 0, 5), mine, db)
    assert (restored.value.status, restored.value.code, str(restored.value)) == failures[0]
    assert open_cursor(box, box.seal(mine, 0, 0), mine, db) == (0, 0)


def test_the_stream_heartbeat_is_the_last_visible_seq_and_a_cursor_resumes_after_w_skipping_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from crewhub_loops.api import stream as streams
    from crewhub_loops.api.cursor import CursorBox, derive_key
    from crewhub_loops.domain.tx import Tx

    db = Database(":memory:")
    migrate(db.conn)
    bus = Bus()
    box = CursorBox(derive_key(b"k" * 32))
    watcher = EventFilter(viewer_id="nobody")
    monkeypatch.setattr(streams.TIMING, "heartbeat", 0.0)  # a heartbeat as soon as the stream idles
    with db.write() as conn:
        for _ in range(12):  # events the watcher may not see
            Tx(conn).emit("owner-request.updated", actor_id="system", payload={"userId": "o"})

    async def first_line(after: int, scan_from: int | None) -> dict:
        stream = stream_events(
            db, bus, after=after, flt=watcher, revalidate=None, scan_from=scan_from, box=box
        )
        try:
            return json.loads(await asyncio.wait_for(stream.__anext__(), timeout=2.0))
        finally:
            await stream.aclose()

    beat = asyncio.run(first_line(0, None))
    assert beat["type"] == "heartbeat" and beat["seq"] == 0  # never the tail: nothing visible yet
    seen, checked = box.open(beat["cursor"], watcher)
    assert (seen, checked) == (0, 12)  # W is the tail it judged, and nobody can read it
    with db.write() as conn:
        visible = Tx(conn).emit("ticket.created", actor_id="system", payload={})
    resumed = asyncio.run(first_line(seen, checked))  # scans seq > W only
    assert resumed["seq"] == visible > checked  # the visible event after the token is delivered
    again = asyncio.run(first_line(visible, None))
    assert (
        again["type"] == "heartbeat" and again["seq"] == visible
    )  # the last visible, not the tail


def test_crewhub_watch_sends_the_sealed_cursor_back_instead_of_after_and_falls_back_on_410(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-406 (clients): `crewhub watch` stores the newest sealed `cursor` of a heartbeat next to its integer cursor, sends it back as `cursor=` (NOT with `after`) while no event came after it, goes back to `after=` once one did,
    and on a 410 cursor_expired forgets the token and goes on without one."""
    import argparse
    import importlib.util
    import json as _json
    import sys as _sys

    spec = importlib.util.spec_from_file_location(
        "crewhub_watch", Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    )
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    _sys.modules["crewhub_watch"] = cli
    spec.loader.exec_module(cli)
    monkeypatch.setenv("CREWHUB_CACHE_DIR", str(tmp_path))
    token = urlsafe_b64encode(b"foobarbazqux1234567890-_abc").decode("ascii")
    beat = _json.dumps({"v": 1, "type": "heartbeat", "seq": 5, "ts": "t", "cursor": token})
    event = _json.dumps(
        {
            "v": 1,
            "type": "ticket.updated",
            "seq": 9,
            "ts": "t",
            "payload": {},
            "recipientIds": [],
            "project": None,
            "ticket": None,
            "actor": {"id": "a", "kind": "user"},
        }
    )

    class FakeApi:
        agent = "reach-lead"

        def __init__(self, script: list) -> None:
            self.script, self.paths = script, []

        def stream_lines(self, path: str):  # noqa: ANN201
            self.paths.append(path)
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            yield from step

    args = argparse.Namespace(
        label="t", for_=None, types=None, project=None, limit=1, no_reconnect=False, json=True
    )
    heartbeat_then_event = FakeApi(
        [[beat], [event]]
    )  # the heartbeat is the newest thing: its cursor goes back; the event ends the run (limit 1)
    cli.cmd_watch(heartbeat_then_event, args, sleep=lambda _s: None)
    assert heartbeat_then_event.paths == [
        "/api/events/stream",
        f"/api/events/stream?cursor={token}",
    ]
    assert (tmp_path / "reach-lead.t.cursor").read_text().split() == [
        "5",
        token,
    ]  # the token and the integer cursor it belongs to
    assert (tmp_path / "reach-lead.t.cursor").stat().st_mode & 0o777 == 0o600
    cli.write_cursor(
        tmp_path / "reach-lead.t.seq", 8
    )  # an event came after the token (the integer cursor moved): `after` is the exact position
    later = FakeApi([[event]])
    cli.cmd_watch(later, args, sleep=lambda _s: None)
    assert later.paths == ["/api/events/stream?after=8"]
    cli.write_cursor(
        tmp_path / "reach-lead.t.seq", 5
    )  # back at the token's point: the token is sent, the server says 410
    waits: list[float] = []
    expired = FakeApi([cli.CliError("cursor_expired", status=410), [event]])
    cli.cmd_watch(expired, args, sleep=waits.append)
    # CL-406 (the outside review): a 410 clears BOTH the sealed cursor and the integer position and goes live from the tail (no `after`, no `cursor`), says so on stderr, and backs off before it reconnects
    assert expired.paths == [f"/api/events/stream?cursor={token}", "/api/events/stream"]
    assert (
        not (tmp_path / "reach-lead.t.cursor").exists()
        and cli.read_cursor(tmp_path / "reach-lead.t.seq") == 9
    )  # the old position is gone; the new event wrote its own
    assert "resynced from the current tail" in capsys.readouterr().err and waits == [1.0]
    # a token the server refused is never sent again in this run, even when its file cannot be deleted
    cli.write_cursor(tmp_path / "reach-lead.t.seq", 5)
    cli.write_token(tmp_path / "reach-lead.t.cursor", 5, token)
    real_unlink = Path.unlink

    def stuck(self: Path, *a: object, **k: object) -> None:  # the cache folder refuses every delete
        if self.name.startswith("reach-lead.t."):
            raise PermissionError("no")
        real_unlink(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "unlink", stuck)
    waits.clear()
    token2 = urlsafe_b64encode(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ01234").decode("ascii").rstrip("=")
    beat2 = _json.dumps({"v": 1, "type": "heartbeat", "seq": 11, "ts": "t", "cursor": token2})
    event12 = event.replace('"seq": 9', '"seq": 12')
    stuck_run = FakeApi([cli.CliError("cursor_expired", status=410), [beat2], [event12]])
    cli.cmd_watch(stuck_run, args, sleep=waits.append)
    assert stuck_run.paths[0] == f"/api/events/stream?cursor={token}"
    assert all(
        token not in p and "after=5" not in p for p in stuck_run.paths[1:]
    )  # never resent, and no stale integer position either
    assert (
        stuck_run.paths[1] == "/api/events/stream"
        and stuck_run.paths[2] == f"/api/events/stream?cursor={token2}"
    )  # live from the tail, then the NEW cursor
    assert waits[0] == 1.0  # it backed off before the next connect
