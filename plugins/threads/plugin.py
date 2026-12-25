"""Threads (CL-969): the switch of each project, off until a person turns it on, and its page. The
tables, the rules and the routes are the server's own (`domain/threads.py`), so this registers
nothing."""

from typing import Any


def register(ctx: Any) -> None:
    """Nothing: see above."""
