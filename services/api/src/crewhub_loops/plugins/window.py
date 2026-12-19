"""CL-858 (S3): the registration window of one plugin context, as ONE state with ONE owner.

The state moves forward only: BUILT, then REGISTERING (inside `register(ctx)`), then REGISTERED
(it returned) or FAILED (it raised), then OPEN (the loader opened the database, after the whole
registry was validated and the plugin's migrations ran). Only the loader holds the control: the
context shows the state read-only, and a test fails when any module besides the loader's own names
the control, the state or the policy."""

import enum
from collections.abc import Iterator
from contextlib import contextmanager


class Window(enum.Enum):
    BUILT = "built"
    REGISTERING = "registering"
    REGISTERED = "registered"
    FAILED = "failed"
    OPEN = "open"


class WindowControl:
    def __init__(self) -> None:
        self._state = Window.BUILT
        self._refusals: list[Exception] = []

    def record(self, refusal: Exception) -> None:
        """Core's own refusal of a registration step (a timer under the minimum, a command it did
        not declare, a host it did not name, the database used too early), noted on THIS window the
        moment core makes it, from whatever thread. The loader reads it after `register(ctx)`: a
        plugin cannot hide it behind its own error (CL-859 R1a)."""
        if self._state is Window.REGISTERING:  # only the registration is judged: no accumulation
            self._refusals.append(refusal)

    @property
    def refusals(self) -> tuple[Exception, ...]:
        return tuple(self._refusals)

    @property
    def state(self) -> Window:
        return self._state

    @contextmanager
    def register(self) -> Iterator[None]:
        """Open for exactly the call of `register(ctx)`, once; closed in a `finally` whatever
        happens inside (a failure leaves FAILED, which refuses to open)."""
        if self._state is not Window.BUILT:
            raise RuntimeError("the registration window opens once, and only the loader opens it")
        self._state = Window.REGISTERING
        try:
            yield
        except BaseException:
            self._state = Window.FAILED
            raise
        self._state = Window.REGISTERED

    def open(self) -> None:
        """The database opens only from REGISTERED: a plugin that failed, or never registered,
        stays shut."""
        if self._state is not Window.REGISTERED:
            raise RuntimeError("the database opens once, after a registration that succeeded")
        self._state = Window.OPEN
