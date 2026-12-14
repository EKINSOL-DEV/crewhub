"""The stall watchdog's server task (CL-27): `Watchdog` runs `domain.watchdog.tick` on a thread."""

from crewhub_loops.watchdog.runner import Watchdog

__all__ = ["Watchdog"]
