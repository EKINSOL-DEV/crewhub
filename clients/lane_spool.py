#!/usr/bin/env python3
"""The lane watch's durable spool (CL-97 K3a; PLAN-crewhub-loops-wake 3g).

Every batch is appended to this file and fsynced BEFORE the watcher advances its in-memory state, and is removed
only after the server answered 2xx. A crash between the two, or a lost response, re-posts the batch on restart; the
server's ordering check (`stale`) makes that harmless. JSON lines, mode 0600, one writer (an exclusive `flock` on the
spool's own folder, and on `<spool>.lock` as before; CL-843: the folder is the object every writer shares, so a lock
file that is replaced under a running writer never lets a second one in. One spool per folder):

    {"id": 7, "batch": {...the PUT body...}}
    {"ack": 7}

OVERFLOW. More than `max_rows` lane rows or `max_bytes` in the file: UNCHANGED rows are compacted away, and nothing else.
A row is unchanged when it is not alerting (blocked or unknown, or showing a signal), is no read (`signalRead` false),
sits in no `full` batch, and the NEXT row of the same lane has the same status, pane and agent session: dropping it
changes nothing the server could tell (a transition, a read, a clearing read and any `seqGap` all stay). A batch
that tells something besides its lanes (`full`, a failed session in its coverage, `skippedReads`, `overflow`) stays
WHOLE: none of its rows is compacted. The spool counts what it merged (`compacted_rows`); the watcher says the count in the
journal. Compaction is planned on a
copy and applied only if the batch then fits. If it does not, `append` raises `SpoolFull`, nothing was dropped, and the
watcher stops sweeping and says `overflow` in its health. What is dropped is counted (`compacted_rows`, `corrupt_lines`). The count the server shows is a lower bound (a crash
or out-of-order delivery may undercount it); the exact count is the watcher's journal line per compaction.

A torn last line (a crash in the middle of a write) is cut off on open. A corrupt line elsewhere is skipped and
counted. The spool holds only what the PUT body holds: states, ids, counts, a signal kind and rule. No screen text.
"""

import errno
import fcntl
import json
import os
import stat
import time
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

MAX_ROWS = 5000
MAX_BYTES = 8 * 1024 * 1024
MAX_COMPACTED = 10_000_000  # the server's Count limit: a batch carries at most this many
REWRITE_MIN_LINES = 100
LOCK_WAIT_S = 5.0
LOCK_POLL_S = 0.1


class SpoolFull(Exception):
    """The spool cannot take another batch even after compaction."""


class SpoolDirError(OSError):
    """The spool directory is not a private directory of ours: refused, never fixed up."""


class SpoolLocked(Exception):
    """Another watcher holds the spool."""


class SpoolLockUnsupported(SpoolDirError):
    """The spool folder's filesystem has no `flock` (a network filesystem?): refused, the spool is never used unlocked."""


_UNSUPPORTED = (errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP)


def _rows(batch: dict[str, Any]) -> int:
    lanes = batch.get("lanes")
    return len(lanes) if isinstance(lanes, list) else 0


def _carries_evidence(batch: dict[str, Any]) -> bool:
    """What a batch tells apart from its lanes: a full batch, a session that failed, reads that were skipped, a
    spool that overflowed. A batch with any of it is never compacted away (its lanes may go, it stays)."""
    sessions = batch.get("sessions")
    failed = isinstance(sessions, list) and any(isinstance(s, dict) and s.get("ok") is False for s in sessions)
    return bool(batch.get("full") or failed or batch.get("skippedReads") or batch.get("overflow"))


def _alerting(lane: dict[str, Any]) -> bool:
    return lane.get("status") in ("blocked", "unknown") or lane.get("signal") is not None or bool(lane.get("signalRead")) or bool(lane.get("seqGap"))


def _state(lane: dict[str, Any]) -> tuple[Any, Any, Any]:
    return (lane.get("status"), lane.get("pane"), lane.get("agentSession"))


def _count_only(base: dict[str, Any], count: int, step: int) -> dict[str, Any]:
    """A batch of its own that only carries a count: no lane, no session, a sweep time `step` ms after
    `base`'s (the server takes batches in order and counts each once)."""
    try:
        start = datetime.fromisoformat(str(base["sweepAt"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        start = datetime.fromtimestamp(0, UTC)  # a batch without a time (never a real one)
    when = start + timedelta(milliseconds=step)
    out: dict[str, Any] = {
        "host": base.get("host", ""),
        "sweepAt": when.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "sweepMs": 0,
        "full": False,
        "sessions": [],
        "skippedReads": 0,
        "spoolRows": int(base.get("spoolRows") or 0),
        "overflow": bool(base.get("overflow")),  # as the batch it follows says: it never reads as "ok"
        "lanes": [],
        "compactedRows": count,
    }
    if base.get("parserVersion"):
        out["parserVersion"] = base["parserVersion"]
    return out


def _line(ident: int, batch: dict[str, Any]) -> bytes:
    return (json.dumps({"id": ident, "batch": batch}, separators=(",", ":")) + "\n").encode("utf-8")


class Spool:
    def __init__(
        self,
        path: Path | str,
        *,
        max_rows: int = MAX_ROWS,
        max_bytes: int = MAX_BYTES,
        max_compacted: int = MAX_COMPACTED,
        wait_for_lock: bool = False,
        on_wait: Callable[[], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self._on_wait = on_wait  # called once, at the first contention of a waiting start (the watcher's one log line)
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.max_compacted = max_compacted
        self.compacted_rows = 0  # what this process merged away (the journal); the batches hold the truth
        self.corrupt_lines = 0
        self.overflow = False
        self._pending: dict[int, dict[str, Any]] = {}
        self._next = 1
        self._lines = 0
        self._open(wait_for_lock)

    # -- the file ---------------------------------------------------------------------------------

    def _secure_dir(self) -> int:
        """An open descriptor of the spool directory, or `SpoolDirError`. The path is walked one component at a time
        through directory descriptors, each opened with `O_NOFOLLOW` relative to the one before: a symlink anywhere in
        it, swapped in at any moment, is refused (there is no check-then-open gap to race). The last directory must be
        owned by us with mode exactly 0700; one that is not is refused and never fixed up. Components that do not
        exist are created with mode 0700 (the umask can only make that stricter) and are checked like the rest: there is no
        chmod anywhere in this module. Every file is then opened relative to the returned descriptor."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        leaf = os.path.abspath(self.path.parent)
        names = [part for part in leaf.split(os.sep) if part]
        fd = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for name in names:
                try:
                    child = os.open(name, flags, dir_fd=fd)
                except FileNotFoundError:
                    os.mkdir(name, 0o700, dir_fd=fd)
                    child = os.open(name, flags, dir_fd=fd)
                except OSError as exc:
                    raise SpoolDirError(
                        f"{name!r} in the spool directory path {leaf} is not a plain directory"
                        f" (a symlink, or not a directory): refused ({type(exc).__name__})"
                    ) from None
                fd, parent = child, fd  # the handler below closes `fd`: never the child leaked when closing the parent fails
                os.close(parent)
            info = os.fstat(fd)
            if info.st_uid != os.getuid():
                raise SpoolDirError(f"the spool directory {leaf} is not owned by this user: refused")
            if stat.S_IMODE(info.st_mode) != 0o700:  # always, created by us or not: nothing is ever chmod-ed
                raise SpoolDirError(
                    f"the spool directory {leaf} has mode {stat.S_IMODE(info.st_mode):04o}, not 0700:"
                    " refused (fix it yourself)"
                )
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _claim(self, fd: int, deadline: float | None) -> None:
        """One exclusive flock on `fd`. Without a deadline exactly one attempt; with one (a macOS service start: a retiring
        watcher can hold the lock briefly after launchd unloads its job) retried on contention only, until the deadline."""
        while deadline is None or time.monotonic() < deadline:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in _UNSUPPORTED:
                    raise SpoolLockUnsupported("exclusive locking is unavailable for the lane spool folder: refused") from None
                if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                if deadline is None:  # standalone watches still make exactly one attempt
                    raise SpoolLocked("the lane spool is already locked") from None
                if self._on_wait is not None:
                    self._on_wait()
                    self._on_wait = None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(LOCK_POLL_S, remaining))
            else:
                if deadline is None or time.monotonic() < deadline:
                    return
                break
        raise SpoolLocked(f"could not acquire the lane spool lock within {LOCK_WAIT_S:g} seconds")

    def _open(self, wait_for_lock: bool) -> None:
        # A rewrite replaces the data inode, so the data file is never the lock. CL-843: the stable lock is the spool's
        # folder (the descriptor `_secure_dir` walked to); `<spool>.lock` is still taken too, so a writer of an older
        # release that knows only that file is kept out as well. Both are held throughout, including recovery, and
        # share one deadline.
        with ExitStack() as opened:
            self._dir = self._secure_dir()
            opened.callback(os.close, self._dir)
            deadline = time.monotonic() + LOCK_WAIT_S if wait_for_lock else None
            self._claim(self._dir, deadline)
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
            name = self.path.name + ".lock"
            self._lock = os.open(name, flags, 0o600, dir_fd=self._dir)
            opened.callback(os.close, self._lock)
            info = os.fstat(self._lock)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise SpoolDirError(f"the spool lock {name} is not a private, single-linked file of ours: refused")
            self._claim(self._lock, deadline)
            try:  # on every path: the name must still be the file that was locked
                named = os.stat(name, dir_fd=self._dir, follow_symlinks=False)
            except FileNotFoundError:
                named = None
            if named is None or not os.path.samestat(info, named):
                raise SpoolDirError("the spool lock changed while it was taken: refused")
            self._fd = os.open(self.path.name, flags, 0o600, dir_fd=self._dir)
            opened.callback(os.close, self._fd)
            info = os.fstat(self._fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise SpoolDirError(f"the spool file {self.path.name} is not ours or is readable by others: refused")
            self._recover()
            opened.pop_all()  # close() owns the three descriptors from here

    def _recover(self) -> None:
        data = self._read_all()
        keep = data
        if data and not data.endswith(b"\n"):  # a torn last line: cut it off
            keep = data[: data.rfind(b"\n") + 1]
            os.ftruncate(self._fd, len(keep))
            os.fsync(self._fd)
        acked: set[int] = set()
        for line in keep.splitlines():
            self._lines += 1
            try:
                row = json.loads(line)
                if "ack" in row:
                    acked.add(int(row["ack"]))
                else:
                    ident = int(row["id"])
                    batch = row["batch"]
                    if not isinstance(batch, dict):
                        raise TypeError("a batch is an object")
                    self._pending[ident] = batch
                    self._next = max(self._next, ident + 1)
            except (ValueError, KeyError, TypeError):
                self.corrupt_lines += 1
        for ident in acked:
            self._pending.pop(ident, None)
            self._next = max(self._next, ident + 1)
        os.lseek(self._fd, 0, os.SEEK_END)

    def _read_all(self) -> bytes:
        os.lseek(self._fd, 0, os.SEEK_SET)
        chunks = []
        while chunk := os.read(self._fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)

    def _write(self, row: dict[str, Any]) -> None:
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")
        view = memoryview(line)
        while view:  # a short write is finished, never left half a line
            view = view[os.write(self._fd, view) :]
        os.fsync(self._fd)
        self._lines += 1

    def _size(self) -> int:
        return os.fstat(self._fd).st_size

    def _rewrite(self) -> None:
        """Replace the file with the pending batches only, atomically."""
        extra = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        tmp = self.path.name + ".tmp"
        try:
            os.unlink(tmp, dir_fd=self._dir)  # a leftover is never reused: its mode and owner are not ours to trust
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | extra, 0o600, dir_fd=self._dir)
        try:
            for ident in sorted(self._pending):
                view = memoryview(_line(ident, self._pending[ident]))
                while view:
                    view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.path.name, src_dir_fd=self._dir, dst_dir_fd=self._dir)
        os.fsync(self._dir)
        os.close(self._fd)
        self._fd = os.open(self.path.name, os.O_RDWR | extra, dir_fd=self._dir)
        os.lseek(self._fd, 0, os.SEEK_END)
        self._lines = len(self._pending)

    # -- the API ----------------------------------------------------------------------------------

    @property
    def rows(self) -> int:
        return sum(_rows(batch) for batch in self._pending.values())

    def pending(self) -> list[tuple[int, dict[str, Any]]]:
        """The batches not yet acknowledged, oldest first."""
        return [(ident, self._pending[ident]) for ident in sorted(self._pending)]

    def _fits(self, extra_rows: int, extra_bytes: int) -> bool:
        return self.rows + extra_rows <= self.max_rows and self._size() + extra_bytes <= self.max_bytes

    def has_room(self, rows: int, extra_bytes: int = 64 * 1024) -> bool:
        """Would a batch of about this size fit now (without compacting)?"""
        return self._fits(rows, extra_bytes)

    def append(self, batch: dict[str, Any]) -> int:
        """Write the batch and fsync it. Raises `SpoolFull` when it does not fit even after compaction, and then
        nothing has been changed or dropped."""
        size = len(_line(self._next, batch))
        if not self._fits(_rows(batch), size):
            plan, dropped = self._plan(batch)
            plan_rows = sum(_rows(b) for b in plan.values())
            plan_bytes = sum(len(_line(i, b)) for i, b in plan.items())
            if plan_rows + _rows(batch) > self.max_rows or plan_bytes + size > self.max_bytes:
                self.overflow = True
                raise SpoolFull(f"{self.rows} rows, {self._size()} bytes")
            self._pending = plan
            self.compacted_rows += dropped
            batch, extras = self._freeze(batch, dropped)
            self._rewrite()
        else:
            extras = []
        self.overflow = False
        ident = self._next
        self._next += 1
        self._write({"id": ident, "batch": batch})
        self._pending[ident] = batch
        for extra in extras:  # a count that did not fit the batches: small batches of their own
            self._pending[self._next] = extra
            self._write({"id": self._next, "batch": extra})
            self._next += 1
        return ident

    def ack(self, ident: int) -> None:
        """The server answered 2xx for this batch: it is not pending any more."""
        if self._pending.pop(ident, None) is None:
            return
        if not self._pending:  # nothing left: start over (cheap, keeps the file small)
            os.ftruncate(self._fd, 0)
            os.fsync(self._fd)
            os.lseek(self._fd, 0, os.SEEK_SET)
            self._lines = 0
            return
        self._write({"ack": ident})
        if self._lines >= REWRITE_MIN_LINES and self._lines >= 2 * len(self._pending):
            self._rewrite()

    def _plan(self, incoming: dict[str, Any] | None) -> tuple[dict[int, dict[str, Any]], int]:
        """The pending batches with the unchanged rows dropped, and how many rows that is. Nothing is changed."""
        order = sorted(self._pending)
        later: dict[tuple[Any, Any], tuple[Any, Any, Any]] = {}  # lane -> the state of its next row, walking back
        for lane in reversed((incoming or {}).get("lanes") or []):  # the earliest row of a lane ends up in `later`
            later[(lane.get("session"), lane.get("name"))] = _state(lane)
        plan: dict[int, dict[str, Any]] = {}
        dropped = 0
        for ident in reversed(order):
            batch = self._pending[ident]
            lanes = batch.get("lanes") or []
            keep_flags = [True] * len(lanes)
            for index in range(len(lanes) - 1, -1, -1):
                lane = lanes[index]
                key = (lane.get("session"), lane.get("name"))
                if (
                    not _carries_evidence(batch)  # a batch that tells more than its lanes stays whole
                    and not _alerting(lane)
                    and later.get(key) == _state(lane)
                ):
                    keep_flags[index] = False
                later[key] = _state(lane)
            kept = [lane for lane, flag in zip(lanes, keep_flags, strict=True) if flag]
            dropped += len(lanes) - len(kept)
            # a count frozen into a batch keeps the batch (its rows may go, the count never does)
            if kept or _carries_evidence(batch) or not lanes or batch.get("compactedRows"):
                plan[ident] = {**batch, "lanes": kept} if lanes else batch
        return dict(sorted(plan.items())), dropped

    def _freeze(
        self,
        incoming: dict[str, Any] | None,
        dropped: int,
        template: dict[str, Any] | None = None,
        *,
        own_only: bool = False,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Write the count of the rows compaction just merged away INTO the batches: the incoming one
        first, then the pending ones from the newest back, at most `max_compacted` (the server's Count
        limit) per batch; what is left goes into small batches of their own. The count is then part of
        the batch for good: a replay carries the same number (the server counts a batch once), a
        restart reads it back from the file, and no 2xx has anything to reset."""
        remaining = dropped
        if incoming is not None and remaining:
            take = min(self.max_compacted - int(incoming.get("compactedRows") or 0), remaining)
            if take > 0:
                incoming = {**incoming, "compactedRows": int(incoming.get("compactedRows") or 0) + take}
                remaining -= take
        for ident in sorted(self._pending, reverse=True):
            if not remaining or own_only:  # `own_only`: never into a batch the server may already have
                break
            batch = self._pending[ident]
            take = min(self.max_compacted - int(batch.get("compactedRows") or 0), remaining)
            if take > 0:
                self._pending[ident] = {**batch, "compactedRows": int(batch.get("compactedRows") or 0) + take}
                remaining -= take
        extras: list[dict[str, Any]] = []
        base = incoming or template or (self._pending[max(self._pending)] if self._pending else None)
        while remaining and base is not None:
            take = min(self.max_compacted, remaining)
            extras.append(_count_only(base, take, len(extras) + 1))
            remaining -= take
        return incoming, extras

    def compact(self) -> int:
        """Drop the unchanged rows now. Returns how many (counted in `compacted_rows`)."""
        template = self._pending[max(self._pending)] if self._pending else None
        plan, dropped = self._plan(None)
        if dropped or len(plan) != len(self._pending):
            self._pending = plan
            self.compacted_rows += dropped
            _, extras = self._freeze(None, dropped, template, own_only=True)
            for extra in extras:
                self._pending[self._next] = extra
                self._next += 1
            self._rewrite()
        return dropped

    def drop_rejected(self, ident: int) -> None:
        """The server will never take this batch (malformed): it is dropped, but the compacted count
        it carried is not: it moves into a batch of its own after the newest one."""
        batch = self._pending.get(ident)
        carried = int((batch or {}).get("compactedRows") or 0)
        self.ack(ident)
        if batch is None or not carried:
            return
        newest = self._pending[max(self._pending)] if self._pending else batch
        template = {**newest, "sweepAt": max(str(newest["sweepAt"]), str(batch["sweepAt"]))}
        _, extras = self._freeze(None, carried, template, own_only=True)
        for extra in extras:
            self._pending[self._next] = extra
            self._write({"id": self._next, "batch": extra})
            self._next += 1

    def close(self) -> None:
        os.close(self._fd)
        os.close(self._lock)
        os.close(self._dir)
