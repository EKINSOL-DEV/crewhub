"""Bound the time a host writer can spend waiting for trusted, pure veto checks.

The worker receives an immutable change and a callable only. No transaction, writer or
principal is handed to it. A stuck callback cannot be killed safely, so its slot stays
occupied until it returns. Saturation fails closed without queuing more work.
"""

import asyncio
from collections.abc import Callable
from concurrent.futures import Future
from threading import BoundedSemaphore, Thread
from time import monotonic

from crewhub_loops import fault_record

_MAX_SECONDS = 0.1
_slots = BoundedSemaphore(4)


def deadline() -> float:
    return monotonic() + _MAX_SECONDS


def bounded(check: Callable[[], bool], until: float) -> bool:
    result: Future[bool] = Future()
    slots = _slots
    if monotonic() >= until or not slots.acquire(blocking=False):
        raise TimeoutError

    def execute() -> None:
        try:
            try:
                if monotonic() >= until:
                    raise TimeoutError
                answer = check()
            finally:
                # A completed decision must never consume the next guard's last slot.
                slots.release()
        except (Exception, asyncio.CancelledError) as error:
            result.set_exception(error)
        except BaseException:  # noqa: BLE001 - never publish a worker traceback or plugin text
            result.set_exception(RuntimeError("Plugin check stopped"))
        else:
            result.set_result(answer)

    try:
        Thread(target=fault_record.carried(execute), daemon=True).start()
    except Exception as error:
        slots.release()
        raise TimeoutError from error
    try:
        answer = result.result(timeout=max(0.0, until - monotonic()))
    except (Exception, asyncio.CancelledError):
        # A late error must not be interpreted as a timely crash on switch-off.
        if monotonic() >= until:
            raise TimeoutError from None
        raise
    if monotonic() >= until:
        raise TimeoutError
    return answer
