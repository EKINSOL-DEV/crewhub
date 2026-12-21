"""Step through shutdown at the service provisioner's two suspension points."""

import asyncio
from types import coroutine
from unittest.mock import Mock

import pytest

from crewhub_loops import service_provision as provision


@coroutine
def _handoff(value):
    """Expose the submitted worker or requested interval to the test."""
    return (yield value)


@pytest.fixture
def provisioner(monkeypatch):
    work = provision.ProvisionWork()
    store = Mock()
    tick = Mock(return_value=provision.Tick())
    monkeypatch.setattr(provision, "tick", tick)
    monkeypatch.setattr(provision, "run_daemon", _handoff)
    task = provision.run(Mock(), lambda: store, "example", work=work, sleep=_handoff)
    try:
        yield work, task, tick, store
    finally:
        task.close()


def test_sleeping_provisioner_is_idle_before_cancellation(provisioner):
    work, task, tick, store = provisioner
    worker = task.send(None)
    assert task.send(worker()) == provision.TICK_SECONDS
    tick.assert_called_once()
    store.close.assert_called_once_with()
    assert work.idle()
    work.stop()
    with pytest.raises(asyncio.CancelledError):
        task.throw(asyncio.CancelledError())
    assert work.idle()


def test_stop_disarms_a_queued_tick_before_the_caller_is_cancelled(provisioner):
    work, task, tick, store = provisioner
    worker = task.send(None)
    assert not work.idle()
    work.stop()
    assert work.idle()
    with pytest.raises(asyncio.CancelledError):
        worker()
    with pytest.raises(asyncio.CancelledError):
        task.throw(asyncio.CancelledError())
    tick.assert_not_called()
    store.close.assert_called_once_with()


def test_running_tick_stays_busy_after_the_caller_is_cancelled(provisioner):
    work, task, tick, store = provisioner

    def cancel_during_tick(*args):
        work.stop()
        with pytest.raises(asyncio.CancelledError):
            task.throw(asyncio.CancelledError())
        assert not work.idle()
        store.close.assert_not_called()
        return provision.Tick()

    tick.side_effect = cancel_during_tick
    worker = task.send(None)
    worker()
    tick.assert_called_once()
    store.close.assert_called_once_with()
    assert work.idle()
