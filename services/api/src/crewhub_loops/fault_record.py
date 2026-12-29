"""What one request changed, for the answer when the server fails on it.

A fault may say "nothing was saved" only when that is certain. So every request that can change
something carries ONE record, and `unsure()` is called where a change may be in: right before a
COMMIT, when a ROLLBACK did not end the transaction, on the raw connection (`Database.exclusive`),
and before a file, a program or a call outside the database (`outside()`). A record that nobody
touched is certain. No record at all is not.

The record is one shared object: a route's own thread gets a copy of the context and writes in the
same record. A note without a record is nobody's: the server's own work, or a thread that lost its
request. Which one cannot be told, so every request that was going on then is in doubt as well."""

import errno
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final

# in the request's own state: the error handler runs outside the context
KEY: Final = "fault_record"
READS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
NOTHING_SAVED: Final = (
    "fault_nothing_saved",
    "Something went wrong in crewhub, so nothing was saved. Try again in a moment."
    " If it stays, tell an admin of crewhub.",
)
MAYBE_SAVED: Final = (
    "fault_maybe_saved",
    "Something went wrong in crewhub. Look whether your change was saved before you try again.",
)
# CL-963. A full folder for temporary files gives the same fault, so none of these says which disk:
# the log does, and what an admin reads (`disk_room.py`).
FULL_NOTHING_SAVED: Final = (
    "disk_full",
    "There is no room left on the computer that runs crewhub, so nothing was saved. Trying again"
    " does not help until there is room. Tell an admin of crewhub.",
)
FULL_MAYBE_SAVED: Final = (
    "disk_full_maybe_saved",
    "There is no room left on the computer that runs crewhub. Look whether your change was saved"
    " before you try again.",
)
FULL_SIGN_IN: Final = (
    "disk_full_sign_in",
    "You cannot sign in now: there is no room left on the computer that runs crewhub. Somebody who"
    " can work on that computer must free some space.",
)
# Added when the change would have ended somebody's access and the database had no room for it.
ACCESS_STAYS: Final = (
    " The access has not ended. Stopping crewhub is the sure brake until there is room again."
)
STILL_IN: Final = (
    " The agent is still in the project. If it must stop at once, switch the agent off."
)
NOT_IN_HISTORY: Final = b"x-crewhub-not-in-history"  # on the answer: done, without a history line
SIGN_IN: Final = "/api/auth/login"  # it writes only after the right password
A_READ: Final = ("internal_error", "Internal server error")


_nobodys: list[object] = [object()]  # another object at every note without a record


class Record:
    __slots__ = ("_before", "ends_access", "marks", "not_in_history", "otherwise")

    def __init__(self) -> None:
        self.marks: list[object] = []  # one for each change that may be in
        self._before = _nobodys[0]
        self.ends_access = self.not_in_history = False
        self.otherwise: str | None = None

    @property
    def unsure(self) -> bool:
        return bool(self.marks)

    def certain(self) -> bool:
        return not self.marks and _nobodys[0] is self._before


_current: ContextVar[Record | None] = ContextVar("fault_record", default=None)
_failed: list[bool] = []  # a note could not be made: from then on nothing is certain


@contextmanager
def recording(scope: Any) -> Iterator[None]:
    """One record for this request. It stays in the request's state after this block: the error
    handler reads it there."""
    if scope.get("method") in READS:
        yield
        return
    record = Record()
    scope.setdefault("state", {})[KEY] = record
    token = _current.set(record)
    try:
        yield
    finally:
        _current.reset(token)


def unsure() -> object:
    """A change of this request may be in. Never raises: it stands inside a write, and a write ends
    the same with it as without it. Gives the mark, for `not_saved`."""
    mark = object()
    try:
        record = _current.get()
        if record is None:
            _nobodys[0] = object()
        else:
            record.marks.append(mark)
    except Exception:  # noqa: BLE001
        _failed.append(True)
    return mark


def not_saved(mark: object) -> None:
    """The change of this ONE mark is certainly not in. Any other mark stays, and so does one that
    was made without a record. For a COMMIT that found no room this is only true while the
    temporary database stays in memory (`Database.__init__`)."""
    record = _current.get()
    if record is not None and mark in record.marks:
        record.marks.remove(mark)


def ends_access(otherwise: str | None = None) -> None:
    """This request ends somebody's access and does nothing else. Said before its write.
    `otherwise`: what a person can do when it fails on something else than a full disk."""
    if (record := _current.get()) is not None:
        record.ends_access, record.otherwise = True, otherwise


def not_in_history() -> None:
    """It is saved, but its history line could not be written. Said after the COMMIT."""
    if (record := _current.get()) is not None:
        record.not_in_history = True


def telling(scope: Any, send: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """`send`, that also says on a good answer that the change is not in the history."""

    async def tell(message: Any) -> None:
        record = (scope.get("state") or {}).get(KEY)
        if (
            message["type"] == "http.response.start"
            and message["status"] < 400
            and isinstance(record, Record)
            and record.not_in_history
        ):
            message = {**message, "headers": [*message.get("headers", ()), (NOT_IN_HISTORY, b"1")]}
        await send(message)

    return tell


def what_stays(state: Mapping[str, Any], fault: BaseException, code: str) -> str | None:
    """What to add when somebody's access should have ended and certainly has not: one sentence when
    the DATABASE said that there is no room, `otherwise` at another fault."""
    record = state.get(KEY)
    if not isinstance(record, Record) or not record.ends_access:
        return None
    if code == FULL_NOTHING_SAVED[0] and isinstance(fault, sqlite3.Error):
        return ACCESS_STAYS
    return record.otherwise if code == NOTHING_SAVED[0] else None


def carried[T](work: Callable[[], T]) -> Callable[[], T]:
    """`work` for a bare thread, which gets no context: only this request's record goes along. No
    commit guard, confirmed request, plugin or database marker: the work may outlive the request."""
    record = _current.get()
    if record is None:
        return work

    def run() -> T:
        token = _current.set(record)
        try:
            return work()
        finally:
            _current.reset(token)

    return run


def outside() -> None:
    """Call it right before a file is made, moved or removed, a program is started or another
    computer is asked. A rollback does not take that back."""
    unsure()


def is_full(fault: BaseException) -> bool:
    """Whether the fault itself says that there is no room. The write journal has a small memory of
    its own that can be full too (`write_journal.make_room` marks that): not a disk."""
    if getattr(fault, "journal_memory", False):
        return False
    return (
        getattr(fault, "errno", None) in (errno.ENOSPC, errno.EDQUOT)
        or getattr(fault, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
    )


def answer(
    method: str, state: Mapping[str, Any], fault: BaseException | None = None, path: str = ""
) -> tuple[str, str]:
    """The code and the sentence for a fault nobody caught."""
    if method in READS:
        return A_READ
    full = fault is not None and is_full(fault)
    if full and path == SIGN_IN:
        return FULL_SIGN_IN
    record = state.get(KEY)
    if isinstance(record, Record) and record.certain() and not _failed:
        return FULL_NOTHING_SAVED if full else NOTHING_SAVED
    return FULL_MAYBE_SAVED if full else MAYBE_SAVED
