"""CL-969: finding a thread by its title or by a message in it.

It reads the texts as they stand at that moment and keeps nothing: an index or a copy would hold a
text that an admin erased. So every search reads what this reader may read, a small part at a time,
and others go first in between. That is work, so it is bounded for everybody (`Room`, `WORK_MAX`).
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
import unicodedata
import weakref
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import external_limits, threads

if TYPE_CHECKING:
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.db.connection import Database
    from crewhub_loops.domain.common import Reader

WORDS_MAX = 100
READ_MAX = 100_000_000  # characters of messages in one search; after that it says it stopped
WORK_MAX = 1.0  # seconds of work of the processor in one search; then too
AT_ONCE, STEP = 20, 50_000  # messages in one read, and about how many characters
PIECE = 8_000  # characters of a long text that are compared without letting others go first
TURN, REST = 0.002, 0.001  # seconds: after so much work a search waits so long for the others
TOGETHER = 2  # searches on the whole server
PER_MINUTE = 10  # searches of one outside agent; its writes in an hour are counted apart
# what does not count: spaces, dashes, and the accents that `NFKD` takes off their letters
_GONE = re.compile(r"[\s\-\u00ad\u0300-\u036f\u2010-\u2015\u2212]+")


@dataclass(frozen=True)
class Found:
    rows: list[sqlite3.Row]  # as `threads.list_threads` gives them
    messages: dict[str, int]  # per thread the newest message with the words; none: in its title
    more: bool
    complete: bool  # False: it stopped at `READ_MAX` or `WORK_MAX`


def _wait(sentence: str, seconds: int) -> ApiError:
    return ApiError(
        "too_many_requests",
        f"Not searched. {sentence}",
        {"retryAfterSeconds": seconds},
        headers={"Retry-After": str(seconds)},
    )


class Room:
    """Who searches now: one search of each reader, and `TOGETHER` on the server. The next one is
    refused and does not wait here, where it would keep a place from other requests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy: set[str] = set()
        self._minute: dict[str, deque[float]] = {}  # of outside agents only

    @contextmanager
    def one(self, reader_id: str, *, outside: bool) -> Iterator[None]:
        with self._lock:
            if reader_id in self._busy:
                raise _wait("Your last search is still running. Try again in a moment.", 1)
            if len(self._busy) >= TOGETHER:
                raise _wait("Others are searching now. Try again in a moment.", 1)
            if outside:
                self._count(reader_id)
            self._busy.add(reader_id)
        try:
            yield
        finally:
            with self._lock:
                self._busy.discard(reader_id)

    def _count(self, reader_id: str) -> None:
        now, before = time.monotonic(), self._minute.setdefault(reader_id, deque())
        while before and before[0] <= now - 60:
            before.popleft()
        if len(before) >= PER_MINUTE:
            left = min(60, int(before[0] + 60 - now) + 1)
            seconds = f"{left} {'second' if left == 1 else 'seconds'}"
            raise _wait(
                f"You may search {PER_MINUTE} times a minute. Try again in {seconds}.", left
            )
        before.append(now)


_rooms: weakref.WeakKeyDictionary[Database, Room] = weakref.WeakKeyDictionary()


def room_of(db: Database) -> Room:
    return _rooms.setdefault(db, Room())


def fold(text: str) -> str:
    """Without capitals, accents, dashes and spaces: "CL-969" and "cl 969" are the same."""
    if text.isascii():  # most of it, and ten times as fast
        return "".join(text.lower().replace("-", "").split())
    return _GONE.sub("", unicodedata.normalize("NFKD", text.casefold()))


def _starts(char: str) -> bool:
    """Whether a text may be cut before it: nothing in it moves over the cut in `NFKD`."""
    return unicodedata.combining(unicodedata.normalize("NFKD", char)[0]) == 0


def _pieces(text: str) -> Iterator[str]:
    at = 0
    while len(text) - at > PIECE:
        end = at + PIECE
        while end < len(text) and not _starts(text[end]):
            end += 1
        yield text[at:end]
        at = end
    yield text[at:]


def _wanted(words: str) -> list[str]:
    if len(words) > WORDS_MAX or not any(c.isalnum() for c in words):
        raise ApiError(
            "validation_error",
            f"Search for 1 to {WORDS_MAX} characters, with a letter or a digit.",
            {"field": "words"},
        )
    return [word for word in map(fold, words.split()) if word]


class _Work:
    """What one search may still do."""

    def __init__(self) -> None:
        self._read, self._until = 0, time.thread_time() + WORK_MAX
        self._turn = time.thread_time() + TURN

    def read(self, characters: int) -> None:
        self._read += characters

    def fold(self, text: str) -> str:
        """`fold`, and others go first between the pieces of a long text."""
        parts = []
        for piece in _pieces(text):
            parts.append(fold(piece))
            self.rest()
        return "".join(parts)

    def rest(self) -> None:
        if time.thread_time() >= self._turn:
            time.sleep(REST)
            self._turn = time.thread_time() + TURN

    @property
    def done(self) -> bool:
        return self._read >= READ_MAX or time.thread_time() >= self._until


def _in_messages(reader: Reader, thread_id: str, wanted: list[str], work: _Work) -> int | None:
    """The newest message of the thread that has every word."""
    before, many = 2**53, 1
    while not work.done:
        rows = reader.query(
            "SELECT number, spoken, longer FROM thread_messages WHERE thread_id = ? AND number < ?"
            " ORDER BY number DESC LIMIT ?",
            (thread_id, before, many),
        )
        for row in rows:
            if work.done:
                return None
            work.read(len(row["spoken"]) + len(row["longer"]))
            # no word runs over from one
            text = f"{work.fold(row['spoken'])}\n{work.fold(row['longer'])}"
            if all(word in text for word in wanted):
                return int(row["number"])
        if len(rows) < many:
            break
        # twice as many, unless the longest of these says that it would be too much text
        longest = max(len(row["spoken"]) + len(row["longer"]) for row in rows)
        many = max(1, min(AT_ONCE, 2 * many, STEP // max(longest, 1)))
        before = int(rows[-1]["number"])
    return None


def search(
    db: Database,
    principal: Principal,
    words: str,
    *,
    slug: str | None = None,
    unread: bool = False,
    limit: int = 20,
) -> Found:
    """The threads with every word in their title first, then those with every word in one message;
    in each the open ones first, then the last active."""
    wanted = _wanted(words)
    limit = min(max(limit, 1), threads.LIST_MAX)
    where, params = threads.of_reader(db, principal, slug=slug, unread=unread)
    outside = principal.kind == "agent" and external_limits.is_external(db, principal.id)
    with room_of(db).one(principal.id, outside=outside):
        ids, messages, complete = _look(db, where, params, wanted, limit)
    # asked again: somebody can be taken out of the project during the search
    where, params = threads.of_reader(db, principal, slug=slug, unread=unread)
    rows = db.query(f"SELECT t.id FROM threads t WHERE {where}", params)  # noqa: S608
    still = {str(row["id"]) for row in rows}
    ids = [i for i in ids if i in still]
    return Found(threads.rows_of(db, principal, ids[:limit]), messages, len(ids) > limit, complete)


def _look(
    reader: Reader, where: str, params: dict[str, Any], wanted: list[str], limit: int
) -> tuple[list[str], dict[str, int], bool]:
    """At most one thread more than `limit`, the best first; the messages; whether it saw all."""
    work = _Work()
    names = reader.query(
        "SELECT t.id, t.title FROM threads t"  # noqa: S608
        f" WHERE {where} ORDER BY t.closed_at IS NOT NULL, t.last_message_at DESC, t.id DESC",
        params,
    )
    titles = {str(row["id"]): work.fold(row["title"]) for row in names}
    ids = [i for i, title in titles.items() if all(word in title for word in wanted)]
    named, messages, complete = set(ids), dict[str, int](), True
    for thread_id in titles:
        if len(ids) > limit:
            break
        if thread_id in named:
            continue
        number = _in_messages(reader, thread_id, wanted, work)
        if number is not None:
            ids.append(thread_id)
            messages[thread_id] = number
        elif work.done:
            complete = False
            break
    return ids, messages, complete
