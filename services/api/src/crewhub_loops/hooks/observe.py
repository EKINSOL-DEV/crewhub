"""CL-852 (S1): what the dispatcher saw, in memory.

Observation mode records "feature F would have been called for hook H in project P" and calls
nothing. The record is bounded (a key limit and a sample of failures) and thread-safe, because
dispatch runs in the worker threads that own the transactions. Recording must never disturb the
caller: the dispatcher swallows an error of this class and counts it (`errors`)."""

import threading
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Failure:
    """What a hook implementation lost: one record, shared by the call's `Outcome` and by the
    observation's sample."""

    spec: str
    feature_id: str
    project_id: str | None
    kind: str  # "refusal" or "crash" (errors.classify)
    error: str  # the exception CLASS name only: a message may hold a person's data


class Observation:
    def __init__(self, max_keys: int = 10_000, max_failures: int = 50) -> None:
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self.calls: dict[tuple[str, str, str | None], int] = {}
        self.failures: deque[Failure] = deque(maxlen=max_failures)
        self.failure_count = 0
        self.dropped = 0  # a key beyond the limit: counted, not stored
        self.errors = 0  # a recording that itself failed

    def would_call(self, spec: str, feature_id: str, project_id: str | None) -> None:
        key = (spec, feature_id, project_id)
        with self._lock:
            if key in self.calls:
                self.calls[key] += 1
            elif len(self.calls) < self._max_keys:
                self.calls[key] = 1
            else:
                self.dropped += 1

    def failure(self, record: Failure) -> None:
        with self._lock:
            self.failure_count += 1
            self.failures.append(record)

    def error(self) -> None:
        with self._lock:
            self.errors += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "calls": dict(self.calls),
                "failures": list(self.failures),
                "failure_count": self.failure_count,
                "dropped": self.dropped,
                "errors": self.errors,
            }
