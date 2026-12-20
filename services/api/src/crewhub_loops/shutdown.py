"""One monotonic deadline per server, from the first stop signal through lifespan."""

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class ShutdownClock:
    now: Callable[[], float] = time.monotonic
    deadline: float | None = None
    sharing_timed_out: bool = False

    def begin(self) -> float:
        if self.deadline is None:
            self.deadline = self.now() + 4.0
        return self.deadline

    def remaining(self) -> float:
        return max(0.0, self.begin() - self.now())
