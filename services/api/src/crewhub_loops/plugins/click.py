"""CL-854: the click that runs now. A plugin writes in a person's name only while that person's
click runs, and only the plugin that was clicked.

The server keeps the click, not the plugin: the guard before every plugin route (`loader._enforced`)
fills it in after its own checks. It ends when the route is done, before the answer goes out. Work
that a plugin started in a click and that goes on after it finds the click ended, also when the same
person clicks again meanwhile: every request has a click of its own.

This holds against honest mistakes. A plugin runs in the server itself: it is no wall against code
that means harm."""

import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import commit_guard

NO_CLICK = "A plugin can do this only while the click of a person runs."
OTHER_NAME = "A plugin can do this only in the name of the person who clicked."
ONLY_READ = "A plugin can comment only when the person changes something, not on opening a page."
OTHER_PROJECT = "A plugin can comment only in the project where the person clicked."
OTHER_REPOSITORY = (
    "A plugin can ask this only about a repository of the project where the person clicked."
)
CHANGES = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(eq=False, slots=True)
class Click:
    """ONE object per request, shared by every copy of the context, so its end reaches them all."""

    who: str | None = None
    plugin: str | None = None
    projects: tuple[str, ...] = ()
    method: str = ""
    path: str = ""  # of the route, inside the plugin: `/projects/{slug}/greeting`
    ended: bool = False


_current: ContextVar[Click | None] = ContextVar("plugin_click", default=None)
_timer: ContextVar[str | None] = ContextVar("plugin_timer", default=None)


async def keep() -> AsyncIterator[Click]:
    """A route dependency, empty until the guard fills it in. It is async on purpose, as
    `auth.deps.bound_principal`: what a sync one sets stays in a copy of the context, and the route
    never sees it. Use it with `scope="function"`: with the other scope a background task of the
    route still runs inside the click."""
    click = Click()
    _current.set(click)
    try:
        yield click
    finally:
        click.ended = True  # to clear the variable is not enough: a copy still holds the object


def running(plugin: str, actor_id: str) -> Click:
    """The click of `actor_id` on this plugin that runs now, or a refusal."""
    click = _current.get()
    if click is None or click.ended or click.plugin != plugin or not click.projects:
        raise ApiError("forbidden", NO_CLICK)
    if click.who != actor_id:
        raise ApiError("forbidden", OTHER_NAME)
    return click


@contextmanager
def until_saved(plugin: str, actor_id: str) -> Iterator[Click]:
    """Asked now, and once more right before each COMMIT in this block: a write that is still busy
    when the click ends is taken back."""
    click = running(plugin, actor_id)
    before = commit_guard.get()

    def again(conn: sqlite3.Connection) -> None:
        if before is not None:
            before(conn)
        running(plugin, actor_id)

    token = commit_guard.set(again)
    try:
        yield click
    finally:
        commit_guard.reset(token)


def run_timer(plugin: str, fn: Callable[[], None]) -> None:
    """Run a function of `ctx.every`, known as such. There is no click in it."""
    token = _timer.set(plugin)
    try:
        fn()
    finally:
        _timer.reset(token)


def in_timer(plugin: str) -> bool:
    return _timer.get() == plugin and _current.get() is None
