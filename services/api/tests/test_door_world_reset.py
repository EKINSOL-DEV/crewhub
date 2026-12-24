"""CL-638: `reset` between two door tests clears the pacing kept in process memory on `app.state` (the database snapshot does not reach it): a test that paces a person must not leave the next one
of its module paced. Every limiter of the app is dirtied through its own API, then the world's reset runs."""

from collections import deque

import pytest


def test_the_reset_of_a_world_clears_every_limiter_on_app_state(real_door) -> None:
    services = real_door.services
    auth, setup, uploads = services["auth"], services["setup"], services["uploads"]
    real_door.app.state.__dict__["import_pace"] = {"person": deque([1.0] * 10)}
    assert uploads.rate.charge("person")
    for _ in range(25):
        auth.bearer_limiter.record_failure()
    for _ in range(3):  # the reader window of one key: the second request is refused
        auth.keys.reader_pacer.take("fingerprint", 1)
    pacers = [auth._pacer, auth._device_pacer, auth._change_pacer, setup._pacer]  # noqa: SLF001
    for pacer in pacers:
        pacer.try_begin("someone")
        pacer.end("someone", ok=False)
    assert auth.bearer_limiter.blocked()
    assert auth.keys.reader_pacer.take("fingerprint", 1) is not None
    assert all(pacer._fresh for pacer in pacers)  # noqa: SLF001

    real_door.reset()

    assert real_door.app.state.import_pace == {}
    assert uploads.rate._attempts == {}  # noqa: SLF001
    assert not auth.bearer_limiter.blocked()
    assert auth.keys.reader_pacer.take("fingerprint", 1) is None
    assert not any(pacer._fresh or pacer._paced or pacer._inflight for pacer in pacers)  # noqa: SLF001


def test_a_limiter_made_on_first_use_is_cleared_and_a_limiter_shaped_type_nobody_clears_fails_the_reset(
    real_door,
) -> None:
    """Outside review r1 on #1323: `StreamLimiter` is made by the events route on its first use, so it is not there when the world is built; every reset finds the limiters again."""
    from crewhub_loops.api.stream import StreamLimiter

    streams = real_door.services.setdefault("streams", StreamLimiter())
    assert streams.acquire("person")
    real_door.reset()
    assert streams.total == 0 and streams.by_principal == {}

    class SlidingWindow:  # a new limiter that tests/conftest.py does not know: by what it can do (`acquire`), not by its name
        __module__ = "crewhub_loops.api.fake"

        def acquire(self) -> bool:
            return True

    real_door.services["window"] = SlidingWindow()
    try:
        with pytest.raises(AssertionError, match="SlidingWindow"):
            real_door.reset()
    finally:
        del real_door.services["window"]


def test_a_limiter_in_a_global_of_the_api_is_found_whenever_it_is_made(
    real_door, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-923: the scan keeps which names of a module to look at. Made later in a name that was None, in a new name, or of a type nobody clears: it is found all the same."""
    from collections import Counter

    from crewhub_loops.api import origin_watch, stream

    real_door.reset()  # the names are kept from here on
    monkeypatch.setattr(stream, "_made_on_first_use", None, raising=False)
    real_door.reset()
    first, second = stream.StreamLimiter(), stream.StreamLimiter()
    monkeypatch.setattr(stream, "_made_on_first_use", first)
    monkeypatch.setattr(origin_watch, "_a_new_name", {"one": second}, raising=False)
    assert first.acquire("person") and second.acquire("person")
    real_door.reset()
    assert (first.total, second.total) == (0, 0)

    class Throttle(Counter):  # callable things and classes are left out; an object of one is not
        __module__ = "crewhub_loops.api.fake"

        def charge(self) -> None: ...

    monkeypatch.setattr(stream, "_made_on_first_use", Throttle())
    with pytest.raises(AssertionError, match="Throttle"):
        real_door.reset()


def test_reset_cannot_discard_a_held_database_lock(real_door) -> None:
    from conftest import clear_limiters

    with real_door.db.lock:
        with pytest.raises(AssertionError, match="database lock still owned"):
            clear_limiters(real_door.app)
        assert real_door.db.lock_held()
    clear_limiters(real_door.app)


def test_the_reset_of_a_world_drops_the_agent_terminals_views(real_door) -> None:
    """The views of the agent terminal (leases, queued items, read counts) live in a channel in process memory, made on first use; `reset` drops it, so a test never sees another's."""
    from crewhub_loops.domain import pane_service

    pane_service.channel(real_door.state)
    assert real_door.services.get("pane_channel") is not None
    real_door.reset()
    assert real_door.services.get("pane_channel") is None


def test_a_pane_sweep_in_flight_finishes_before_a_reset_restores_the_database(
    real_door, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside review r1 on #1326: the pane sweeper runs `pane_service.sweep` in a worker thread of the world's loop; a sweep holding the OLD channel could write its audit rows into the NEXT test's
    database after the restore. Here a sweep is in flight (its first act is to wait) and writes a row of 'the old test' when released; the reset must wait for it and then restore, so the
    row is gone. Without the gate the reset restores first and the row lands in the new database."""
    import threading

    import conftest
    from crewhub_loops.domain import pane_service

    started, release = threading.Event(), threading.Event()

    def slow_sweep(state) -> None:  # type: ignore[no-untyped-def]
        started.set()
        assert release.wait(5)
        with state.db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('old-test-sweep', '1', '2026-01-01T00:00:00.000Z')"
            )

    monkeypatch.setattr(conftest, "_real_sweep", slow_sweep)
    conftest._sweep_blocked.clear()  # noqa: SLF001
    reset_done, seen = threading.Event(), []

    def release_once_the_reset_is_blocked() -> None:
        # `_sweep_blocked` is set by the reset ONLY when its non-blocking try on the gate failed, that is when the sweep (which holds the gate) is in flight: no spin, no guess
        blocked = conftest._sweep_blocked.wait(2)  # noqa: SLF001
        seen.append(
            (blocked, reset_done.is_set())
        )  # blocked on the gate, and not finished (nothing restored) while the sweep is in flight
        release.set()

    sweeping = threading.Thread(target=pane_service.sweep, args=(real_door.state,))
    releasing = threading.Thread(target=release_once_the_reset_is_blocked)
    sweeping.start()
    assert started.wait(5)
    releasing.start()
    real_door.reset()  # on this thread: the snapshot's sqlite connection belongs to it
    reset_done.set()
    sweeping.join(5)
    releasing.join(5)
    assert not sweeping.is_alive() and not releasing.is_alive()
    assert seen == [(True, False)], "the reset did not block on a sweep in flight"
    row = real_door.db.query_one("SELECT 1 FROM meta WHERE key = 'old-test-sweep'")
    assert row is None, "a sweep of the old test wrote into the new test's database"


def test_the_sweep_gate_exists_only_while_a_door_world_does(real_door) -> None:  # type: ignore[no-untyped-def]
    """CL-641: `pane_service.sweep` is the product's own whenever no door world exists, and the gated wrapper while one does (counted: two worlds, one closing, keep it). A world is
    alive here (the fixture); the helpers are called by hand and put back."""
    import conftest
    from crewhub_loops.domain import pane_service

    assert pane_service.sweep is conftest._gated_sweep  # noqa: SLF001  (this world is alive)
    conftest._gate_sweeps()  # noqa: SLF001  (a second world)
    conftest._ungate_sweeps()  # noqa: SLF001  (the second closes: the first still needs it)
    assert pane_service.sweep is conftest._gated_sweep  # noqa: SLF001
    conftest._ungate_sweeps()  # noqa: SLF001  (the last one closes: the product's own is back)
    try:
        assert pane_service.sweep is conftest._original_sweep  # noqa: SLF001
    finally:
        conftest._gate_sweeps()  # noqa: SLF001  (this test's world is alive again for its own close)
    assert pane_service.sweep is conftest._gated_sweep  # noqa: SLF001
