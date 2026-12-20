"""Full image decode in a separate, resource-limited process (PLAN §2a).

Two halves in one file, so the worker can run as a plain script (`python -I decode_worker.py`)
without importing the application (no secrets, no framework, only stdlib + Pillow):

- `DecodeWorker` (parent side): one long-lived worker process, one job at a time. A job that
  exceeds the wall-clock bound, or a worker that dies, gets the process KILLED and replaced; the
  caller never just stops waiting. The worker gets `RLIMIT_AS` and a minimal environment.
  Where the OS refuses `RLIMIT_AS` (macOS answers EINVAL), the worker says so in its greeting
  (`"limit": "none"`) and the parent FAILS CLOSED: images are refused with `cannot_bound`, unless
  the memory watchdog is switched on (`CHL_DECODE_WATCHDOG`, default off): then the parent reads the
  worker's resident size while a job runs and kills the worker by its pid above the limit.
- `serve()` (worker side): reads one JSON job per line on stdin, answers one JSON line on the
  original stdout. It decodes every frame (Pillow's `verify()` can miss malformed files)
  and refuses bytes after the structural end of the image (trailing payloads).
"""

import collections
import json
import logging
import os
import re
import select
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_PIXELS = 50_000_000
WATCHDOG_MAX_PIXELS = (
    16_000_000  # the pixel cap on the watchdog path: 4000x4000, under 250 MB for a decode
)
WATCHDOG_POLL = (
    0.025  # seconds between two reads of the worker's resident size, only while a job runs
)
STDERR_LINES = 20  # the last lines of the worker's stderr kept for the log
STDERR_LINE_CHARS = 300
MAX_FRAMES = 100
DECODE_TIMEOUT = 5.0
DECODE_RLIMIT_AS = 1 << 30
STARTUP_TIMEOUT = 30.0
_MAX_LINE = 1 << 16

# sniffed mime -> Pillow format name
FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WEBP"}


class DecodeRefusedError(Exception):
    """The file is not an acceptable image. `reason` is a short machine code:
    `truncated`, `trailing_payload`, `undecodable`, `format_mismatch`, `too_many_pixels`,
    `too_many_frames`, `frame_mismatch`, `bad_frame`, `resource_limit`, `decode_timeout`,
    `worker_crashed`, `worker_unavailable`, `cannot_bound` (this system cannot limit the worker's
    memory and the watchdog is off or cannot read it: nothing is decoded)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class DecodeResult:
    width: int
    height: int
    frames: int


def _escaped(raw: bytes) -> str:
    """Printable text only: a control character (a newline inside, ANSI, NUL) or a byte that is
    not UTF-8 is written as an escape, then cut to `STDERR_LINE_CHARS`."""
    text = raw.decode("utf-8", "replace")
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text
    )[:STDERR_LINE_CHARS]


class _StderrTail:
    """The last `STDERR_LINES` lines of a worker's stderr, fed in fixed-size chunks. What is kept
    of a line is at most `4 * STDERR_LINE_CHARS` raw bytes (the rest is thrown away while the
    pipe is still drained), so a worker that writes forever without a newline cannot make the
    parent hold it."""

    KEEP = 4 * STDERR_LINE_CHARS

    def __init__(self) -> None:
        self._lines: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
        self._current = bytearray()

    def feed(self, chunk: bytes) -> None:
        for i, part in enumerate(chunk.split(b"\n")):
            if i > 0:  # a newline ended the line before this part
                self._end_line()
            room = self.KEEP - len(self._current)
            if room > 0:
                self._current += part[:room]

    def _end_line(self) -> None:
        text = _escaped(bytes(self._current).rstrip(b"\r ")).rstrip()
        if text:
            self._lines.append(text)
        self._current = bytearray()

    def finish(self) -> None:
        self._end_line()

    def lines(self) -> list[str]:
        return list(self._lines)


class _WorkerGoneError(Exception):
    pass


class _OverLimitError(Exception):
    pass


class _CannotBoundError(Exception):
    pass


# -- the resident size of a process (the watchdog only) ----------------------------------------
def _rss_libproc(pid: int) -> int | None:  # pragma: no cover - macOS only
    """`proc_pidinfo(PROC_PIDTASKINFO)`: `pti_resident_size`, bytes."""
    import ctypes

    class TaskInfo(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in ("virtual", "resident", "user", "system", "tuser", "tsystem")
        ] + [
            (name, ctypes.c_int32)
            for name in (
                "policy",
                "faults",
                "pageins",
                "cow",
                "sent",
                "received",
                "mach",
                "unix",
                "csw",
                "threads",
                "running",
                "priority",
            )
        ]

    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    info = TaskInfo()
    got = libproc.proc_pidinfo(
        pid, 4, 0, ctypes.byref(info), ctypes.sizeof(info)
    )  # 4 = PROC_PIDTASKINFO
    return int(info.resident) if got == ctypes.sizeof(info) else None


def _rss_proc(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/statm", encoding="ascii") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _rss_ps(pid: int) -> int | None:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, the pid is an int of ours
            ["/bin/ps", "-o", "rss=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        return int(done.stdout.strip()) * 1024 if done.returncode == 0 else None  # ps prints KiB
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def rss_of(pid: int) -> int | None:
    """The resident size of `pid` in bytes, or None when it cannot be read: libproc on macOS,
    /proc on Linux, `ps` as the fallback."""
    readers: list[Callable[[int], int | None]] = []
    if sys.platform == "darwin":
        readers.append(_rss_libproc)
    if os.path.isdir("/proc/self"):
        readers.append(_rss_proc)
    readers.append(_rss_ps)
    for read in readers:
        try:
            got = read(pid)
        except Exception:  # noqa: BLE001 - a reader that cannot work is a reader that answers None
            got = None
        if got is not None:
            return got
    return None


class DecodeWorker:
    """Parent side. `decode` blocks: call it from a thread. Thread-safe (jobs are serialised)."""

    def __init__(
        self,
        *,
        timeout: float = DECODE_TIMEOUT,
        rlimit_as: int = DECODE_RLIMIT_AS,
        max_pixels: int = MAX_PIXELS,
        max_frames: int = MAX_FRAMES,
        command: Sequence[str] | None = None,
        watchdog: bool = False,
        rss_reader: Callable[[int], int | None] | None = None,
        rss_growth: int = DECODE_RLIMIT_AS,
        poll: float = WATCHDOG_POLL,
        spawn: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self._spawn_child = spawn
        self.timeout = timeout
        self.max_pixels = max_pixels
        self.max_frames = max_frames
        # CL-297 S2b: only used where the OS refused RLIMIT_AS (greeting `limit` = `none`), and
        # only when switched on (`CHL_DECODE_WATCHDOG`, default off): the worker may grow
        # `rss_growth` bytes above
        # its own idle resident size (in the frozen Mac app that size is the whole bundle).
        self.watchdog = watchdog
        self._rss_of = rss_reader or rss_of
        self._rss_growth = rss_growth
        self._poll = poll
        self._limit = "as"  # what the worker's greeting said: "as" (set) or "none" (the OS refused)
        self._rss_cap: int | None = None
        self._stderr = _StderrTail()
        self._unbounded_logged = False
        self._refuse_all = False
        self._stderr_thread: threading.Thread | None = None
        self._command = list(command) if command is not None else [
            sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(rlimit_as),
        ]  # fmt: skip
        self._lock = threading.Lock()
        self._shutdown_deadline: float | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._ready = False
        self._buf = b""
        self.generation = 0  # +1 per spawned process: a replaced worker is observable

    @property
    def pid(self) -> int | None:
        proc = self._proc
        return None if proc is None else proc.pid

    def decode(
        self,
        path: str | os.PathLike[str],
        mime: str,
        thumb: str | os.PathLike[str] | None = None,
        thumb_size: int = 128,
    ) -> DecodeResult:
        """Decode and check every frame. With `thumb` (CL-583/584) the worker also writes the
        first frame as a
        square PNG of `thumb_size` pixels (a centre crop, orientation applied, every piece of
        metadata
        dropped) to that path, which the caller made (an exclusive temp file); the API process never
        calls Pillow itself."""
        job: dict[str, object] = {
            "path": os.fspath(path),
            "mime": mime,
            "max_pixels": self.max_pixels,
            "max_frames": self.max_frames,
        }
        if thumb is not None:
            job["thumb_out"] = os.fspath(thumb)
            job["thumb_size"] = thumb_size
        with self._lock:
            if self._shutdown_deadline is not None:
                raise DecodeRefusedError("worker_unavailable")
            if (
                self._refuse_all
            ):  # known since the first greeting: no process is spawned for every upload
                raise DecodeRefusedError("cannot_bound")
            try:
                proc = self._ensure_ready()
            except _WorkerGoneError:
                self._log_worker_stderr("the decode worker did not start")
                self._kill()
                raise DecodeRefusedError("worker_unavailable") from None
            except _CannotBoundError:
                self._refuse_all = (
                    not self.watchdog
                )  # watchdog off: the answer never changes on this system
                self._kill()
                raise DecodeRefusedError("cannot_bound") from None
            watching = self._limit == "none"  # the watchdog is on and the worker has no OS limit
            if watching:
                job["max_pixels"] = min(self.max_pixels, WATCHDOG_MAX_PIXELS)
            try:
                if watching:  # the size is read and validated BEFORE the job is written
                    self._check_size(proc.pid)
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(job).encode() + b"\n")
                proc.stdin.flush()
                answer = self._read_line(time.monotonic() + self.timeout, watch=watching)
                if watching:  # and once more before an answer counts (a job within one poll)
                    self._check_size(proc.pid)
            except TimeoutError:
                self._replace()
                raise DecodeRefusedError("decode_timeout") from None
            except _OverLimitError:
                self._replace()
                raise DecodeRefusedError("resource_limit") from None
            except _CannotBoundError:
                self._kill()
                raise DecodeRefusedError("cannot_bound") from None
            except (_WorkerGoneError, OSError):
                self._log_worker_stderr("the decode worker died during a job")
                self._replace()
                raise DecodeRefusedError("worker_crashed") from None
        if answer.get("ok") is True:
            return DecodeResult(int(answer["width"]), int(answer["height"]), int(answer["frames"]))
        raise DecodeRefusedError(str(answer.get("reason", "undecodable")))

    def close(self, deadline: float | None = None) -> bool:
        """A server shutdown also prevents queued jobs and replacements from starting."""
        if deadline is None:
            with self._lock:
                return self._kill()
        self._shutdown_deadline = deadline
        if not self._lock.acquire(blocking=False):
            # A decode owns the lock while it reads from the child. Signal that exact process
            # now, leaving pipe cleanup to the lock holder. A racing spawn checks the flag too.
            proc = self._proc
            if proc is not None:
                proc.kill()
            left = deadline - time.monotonic()
            if left <= 0 or not self._lock.acquire(timeout=left):
                return False
        try:
            return self._kill()
        finally:
            self._lock.release()

    # -- process management (call with the lock held) ----------------------------------------
    def _spawn(self) -> subprocess.Popen[bytes]:
        if self._shutdown_deadline is not None:
            raise DecodeRefusedError("worker_unavailable")
        self.generation += 1
        self._buf = b""
        self._ready = False
        self._proc = self._spawn_child(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,  # only its last lines are kept, drained so it never blocks
            env={"PYTHONDONTWRITEBYTECODE": "1"},  # nothing of ours leaks into the decoder
            cwd="/",
            close_fds=True,
            start_new_session=True,
        )
        if self._shutdown_deadline is not None:  # stop arrived while Popen was starting
            self._kill()
            raise DecodeRefusedError("worker_unavailable")
        self._stderr = _StderrTail()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, args=(self._proc, self._stderr), daemon=True
        )
        self._stderr_thread.start()
        return self._proc

    @staticmethod
    def _drain_stderr(proc: subprocess.Popen[bytes], tail: _StderrTail) -> None:
        """Drain the worker's stderr in 4 KiB chunks into `tail` (which keeps little of it); ends
        when the pipe closes."""
        stream = proc.stderr
        if stream is None:
            return
        try:
            fd = stream.fileno()
            while chunk := os.read(fd, 4096):
                tail.feed(chunk)
        except (OSError, ValueError):
            pass
        tail.finish()

    def _log_worker_stderr(self, what: str) -> None:
        """One log line with the worker's own last words: a traceback of the worker script, never
        a file's content (the worker prints none)."""
        thread = self._stderr_thread
        if thread is not None:
            thread.join(0.2)  # the pipe is closed when the worker is gone: the last line is read
        lines = self._stderr.lines()
        # CL-439: the FIRST line only, every path-shaped word named `<path>`: what failed,
        # never which file
        first = " ".join(
            "<path>" if "/" in word else word for word in (lines[0].split() if lines else [])
        )
        log.error(
            "uploads: %s%s", what, f"; its stderr: {first}" if first else " (it printed nothing)"
        )

    def _ensure_ready(self) -> subprocess.Popen[bytes]:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            proc = self._spawn()
        if not self._ready:
            try:
                greeting = self._read_line(time.monotonic() + STARTUP_TIMEOUT)
            except TimeoutError:
                raise _WorkerGoneError from None
            if greeting.get("ready") is not True:
                raise _WorkerGoneError
            self._limit = "none" if greeting.get("limit") == "none" else "as"
            if self._limit == "none":
                self._prepare_unbounded(proc)
            self._ready = True
        elif self._limit == "none" and self._rss_cap is None:
            raise _CannotBoundError
        return proc

    def _check_size(self, pid: int) -> None:
        """The worker's resident size now: a positive int at or under the cap, or the worker is
        refused (`_CannotBoundError`: unreadable or not a size; `_OverLimitError`: over the cap)."""
        size = self._rss_of(pid)
        if (
            self._rss_cap is None
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size <= 0
        ):
            raise _CannotBoundError
        if size > self._rss_cap:
            raise _OverLimitError

    def _prepare_unbounded(self, proc: subprocess.Popen[bytes]) -> None:
        """The OS refused the address-space limit. Fail closed, unless the watchdog is on AND can
        read this worker's resident size now (its idle size is the base)."""
        if not self.watchdog:
            self._say_unbounded(
                "the OS refused the worker's memory limit (RLIMIT_AS) and the memory"
                " watchdog is off (CHL_DECODE_WATCHDOG): images are refused"
            )
            raise _CannotBoundError
        idle = self._rss_of(proc.pid)
        if idle is None:
            self._say_unbounded(
                "the OS refused the worker's memory limit and its resident size cannot be read:"
                " images are refused"
            )
            raise _CannotBoundError
        self._rss_cap = idle + self._rss_growth
        log.info(
            "uploads: no OS memory limit for the decode worker; watching its resident size"
            " (idle %d MiB, killed above %d MiB)",
            idle >> 20,
            self._rss_cap >> 20,
        )

    def _say_unbounded(self, why: str) -> None:
        if not self._unbounded_logged:
            self._unbounded_logged = True
            log.error("uploads: %s", why)

    def _kill(self) -> bool:
        proc, self._ready = self._proc, False
        self._rss_cap = None
        if proc is None:
            return True
        proc.kill()
        deadline = self._shutdown_deadline
        if deadline is None:
            proc.wait()
        else:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                return False  # keep the handle for a later non-blocking reap
        self._proc = None
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                pipe.close()
        return True

    def _replace(self) -> None:
        """Kill the current process and start its successor (ready in the background of the
        next job: `_ensure_ready` waits for its greeting outside the decode clock)."""
        self._kill()
        if self._shutdown_deadline is None:
            self._spawn()

    def _read_line(self, deadline: float, watch: bool = False) -> dict[str, Any]:
        """One line of the worker's stdout. `watch`: while waiting, read the worker's resident
        size every `poll` seconds (in this thread, no extra one) and raise `_OverLimitError`
        above the cap, `_CannotBoundError` when it cannot be read."""
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        fd = proc.stdout.fileno()
        while b"\n" not in self._buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            readable, _, _ = select.select(
                [fd], [], [], min(remaining, self._poll) if watch else remaining
            )
            if not readable:
                if watch:
                    self._check_size(proc.pid)  # the one rule of every read on this path
                    continue
                raise TimeoutError
            chunk = os.read(fd, 65536)
            if not chunk:
                raise _WorkerGoneError
            self._buf += chunk
            if len(self._buf) > _MAX_LINE and b"\n" not in self._buf:
                raise _WorkerGoneError
        line, _, self._buf = self._buf.partition(b"\n")
        try:
            value = json.loads(line)
        except ValueError:
            raise _WorkerGoneError from None
        if not isinstance(value, dict):
            raise _WorkerGoneError
        return value


# -- worker side --------------------------------------------------------------------------------
_SOS_END = re.compile(rb"\xff[^\x00\xd0-\xd7]")  # next real marker inside entropy-coded data


@dataclass
class _Scan:
    """What the file itself says about its structure, independent of the decoder's opinion."""

    end: int | None  # offset just past the structural end; None = truncated or malformed
    frames: list[tuple[int, int]]  # (width, height) of every frame the container holds
    declared: int | None = None  # frame count the header claims, when it claims one
    bad_frame: bool = False  # a frame lies outside the canvas


def _jpeg_scan(d: bytes) -> _Scan:
    n = len(d)
    i = 2  # after SOI
    while True:
        if i >= n or d[i] != 0xFF:
            return _Scan(None, [])
        while i < n and d[i] == 0xFF:  # fill bytes
            i += 1
        if i >= n:
            return _Scan(None, [])
        marker = d[i]
        i += 1
        if marker == 0xD9:
            return _Scan(i, [])
        if marker == 0x00:
            return _Scan(None, [])
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            continue
        if i + 2 > n:
            return _Scan(None, [])
        length = (d[i] << 8) | d[i + 1]
        if length < 2:
            return _Scan(None, [])
        i += length
        if marker == 0xDA:
            found = _SOS_END.search(d, i)
            if found is None:
                return _Scan(None, [])
            i = found.start()


def _png_scan(d: bytes) -> _Scan:
    """Walk the chunks: `IHDR` canvas, `acTL` declared count, one `fcTL` per animation frame."""
    n = len(d)
    i = 8
    canvas = (0, 0)
    declared: int | None = None
    frames: list[tuple[int, int]] = []
    bad = False
    while i + 8 <= n:
        length = int.from_bytes(d[i : i + 4], "big")
        end = i + 12 + length
        if end > n:
            return _Scan(None, frames, declared, bad)
        kind, body = d[i + 4 : i + 8], d[i + 8 : i + 8 + length]
        if kind == b"IHDR" and length >= 8:
            canvas = (int.from_bytes(body[0:4], "big"), int.from_bytes(body[4:8], "big"))
        elif kind == b"acTL" and length >= 8:
            declared = int.from_bytes(body[0:4], "big")
        elif kind == b"fcTL" and length >= 26:
            w, h = int.from_bytes(body[4:8], "big"), int.from_bytes(body[8:12], "big")
            x, y = int.from_bytes(body[12:16], "big"), int.from_bytes(body[16:20], "big")
            frames.append((w, h))
            if w < 1 or h < 1 or x + w > canvas[0] or y + h > canvas[1]:
                bad = True
        elif kind == b"IEND":
            return _Scan(end, frames or [canvas], declared, bad)
        i = end
    return _Scan(None, frames, declared, bad)


def _skip_sub_blocks(d: bytes, i: int) -> int | None:
    n = len(d)
    while True:
        if i >= n:
            return None
        length = d[i]
        i += 1
        if length == 0:
            return i
        i += length


def _gif_scan(d: bytes) -> _Scan:
    n = len(d)
    if n < 13:
        return _Scan(None, [])
    flags = d[10]
    i = 13 + (3 * (2 << (flags & 7)) if flags & 0x80 else 0)
    canvas = (int.from_bytes(d[6:8], "little"), int.from_bytes(d[8:10], "little"))
    frames: list[tuple[int, int]] = []
    bad = False
    while i < n:
        block = d[i]
        if block == 0x3B:
            return _Scan(i + 1, frames, None, bad)
        if block == 0x21:
            nxt = _skip_sub_blocks(d, i + 2)
        elif block == 0x2C:
            if i + 10 > n:
                return _Scan(None, frames, None, bad)
            x, y = (
                int.from_bytes(d[i + 1 : i + 3], "little"),
                int.from_bytes(d[i + 3 : i + 5], "little"),
            )
            w, h = (
                int.from_bytes(d[i + 5 : i + 7], "little"),
                int.from_bytes(d[i + 7 : i + 9], "little"),
            )
            frames.append((w, h))
            if w < 1 or h < 1 or x + w > canvas[0] or y + h > canvas[1]:
                bad = True  # a frame outside the logical screen (Pillow would grow the canvas)
            local = d[i + 9]
            i += 10 + (3 * (2 << (local & 7)) if local & 0x80 else 0) + 1  # + LZW min code size
            nxt = _skip_sub_blocks(d, i)
        else:
            return _Scan(None, frames, None, bad)
        if nxt is None:
            return _Scan(None, frames, None, bad)
        i = nxt
    return _Scan(None, frames, None, bad)


def _webp_scan(d: bytes) -> _Scan:
    end = 8 + int.from_bytes(d[4:8], "little")
    if end > len(d):
        return _Scan(None, [])
    i = 12
    canvas = (0, 0)
    animated = False
    frames: list[tuple[int, int]] = []
    bad = False
    while i + 8 <= end:
        kind = d[i : i + 4]
        size = int.from_bytes(d[i + 4 : i + 8], "little")
        body = d[i + 8 : i + 8 + size]
        nxt = i + 8 + size + (size & 1)
        if i + 8 + size > end:
            return _Scan(None, frames, None, bad)
        if kind == b"VP8X" and size >= 10:
            animated = bool(body[0] & 0x02)
            canvas = (
                1 + int.from_bytes(body[4:7], "little"),
                1 + int.from_bytes(body[7:10], "little"),
            )
        elif kind == b"ANMF" and size >= 16:
            x, y = 2 * int.from_bytes(body[0:3], "little"), 2 * int.from_bytes(body[3:6], "little")
            w = 1 + int.from_bytes(body[6:9], "little")
            h = 1 + int.from_bytes(body[9:12], "little")
            frames.append((w, h))
            if x + w > canvas[0] or y + h > canvas[1]:
                bad = True
        i = nxt
    if frames and not animated:
        bad = True  # animation frames without the animation flag: a forged container
    return _Scan(end, frames, None, bad)


_SCANS = {"JPEG": _jpeg_scan, "PNG": _png_scan, "GIF": _gif_scan, "WEBP": _webp_scan}


class _RefuseError(Exception):
    pass


def _decode_file(job: dict[str, object]) -> dict[str, object]:
    import io
    import warnings

    from PIL import Image

    warnings.simplefilter("error")  # a DecompressionBombWarning is a refusal too
    expected = FORMATS.get(str(job["mime"]))
    max_pixels = int(job["max_pixels"])  # type: ignore[call-overload]
    max_frames = int(job["max_frames"])  # type: ignore[call-overload]
    with open(str(job["path"]), "rb") as fh:
        data = fh.read()
    try:
        img = Image.open(io.BytesIO(data))
        if expected is None or img.format != expected:
            raise _RefuseError("format_mismatch")
        width, height = img.size
        if width * height > max_pixels:
            raise _RefuseError("too_many_pixels")
        # Count the frames from the file's own structure BEFORE any full decode: the header's
        # claim (APNG `acTL`, Pillow's `n_frames`) is attacker-controlled.
        scan = _SCANS[expected](data)
        if len(scan.frames) > max_frames:
            raise _RefuseError("too_many_frames")
        if scan.declared is not None and scan.declared > max_frames:
            raise _RefuseError("too_many_frames")
        if scan.bad_frame:
            raise _RefuseError("bad_frame")
        if sum(w * h for w, h in scan.frames) > max_pixels:
            raise _RefuseError("too_many_pixels")
        counted = max(len(scan.frames), 1)
        frames = int(getattr(img, "n_frames", 1))
        if frames != counted or (scan.declared is not None and scan.declared != counted):
            raise _RefuseError("frame_mismatch")
        for index in range(frames):
            img.seek(index)
            if img.size[0] * img.size[1] > max_pixels:
                raise _RefuseError("too_many_pixels")
            img.load()
    except _RefuseError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise _RefuseError("too_many_pixels") from None
    except MemoryError:
        raise _RefuseError("resource_limit") from None
    except Exception:  # noqa: BLE001 - any decoder failure is a refusal
        raise _RefuseError("undecodable") from None
    if scan.end is None:
        raise _RefuseError("truncated")
    if data[scan.end :].strip(b"\x00"):
        raise _RefuseError("trailing_payload")
    if job.get("thumb_out") is not None:
        _write_thumb(img, str(job["thumb_out"]), int(job["thumb_size"]))  # type: ignore[call-overload]
    return {"ok": True, "width": width, "height": height, "frames": frames}


def _write_thumb(img: Any, out: str, size: int) -> None:
    """The picture of an owner's upload: the FIRST frame, turned upright by its orientation tag,
    cropped to a centred
    square, scaled to `size` pixels and saved as a PNG built from the pixels alone: no EXIF, no
    text chunk, no
    colour profile, nothing the source carried besides the pixels."""
    from PIL import Image, ImageOps

    try:
        img.seek(0)
        img.load()
        frame = ImageOps.exif_transpose(img)
        alpha = "A" in frame.getbands() or "transparency" in frame.info
        mode = "RGBA" if alpha else "RGB"
        frame = frame.convert(mode)
        width, height = frame.size
        side = min(width, height)
        left, top = (width - side) // 2, (height - side) // 2
        frame = frame.crop((left, top, left + side, top + side)).resize(
            (size, size), Image.Resampling.LANCZOS
        )
        clean = Image.frombytes(mode, frame.size, frame.tobytes())
        with open(out, "wb") as fh:
            clean.save(fh, format="PNG", optimize=True)
    except MemoryError:
        raise _RefuseError("resource_limit") from None
    except _RefuseError:
        raise
    except Exception:  # noqa: BLE001 - a picture that cannot be made is a refusal
        raise _RefuseError("undecodable") from None


def apply_limit(resource_module: Any, rlimit_as: int) -> str:
    """Set the address-space limit exactly as before; `"as"` when it is set, `"none"` when the OS
    refuses it (macOS answers EINVAL: CPython words it `ValueError: current limit exceeds maximum
    limit`). The parent decides what a worker without a limit may do."""
    try:
        resource_module.setrlimit(resource_module.RLIMIT_AS, (rlimit_as, rlimit_as))
    except (ValueError, OSError):
        return "none"
    return "as"


def serve(rlimit_as: int) -> None:
    import resource

    out = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)  # stray prints from a library must not corrupt the protocol channel
    import PIL.Image  # noqa: F401 - loaded before the limit so the limit is for decoding

    limit = apply_limit(resource, rlimit_as)
    if limit == "none":
        print(
            "decode worker: the OS refused RLIMIT_AS; running without it",
            file=sys.stderr,
            flush=True,
        )
    out.write(json.dumps({"ready": True, "limit": limit}) + "\n")
    for line in sys.stdin:
        try:
            answer = _decode_file(json.loads(line))
        except _RefuseError as exc:
            answer = {"ok": False, "reason": str(exc)}
        except MemoryError:
            answer = {"ok": False, "reason": "resource_limit"}
        except Exception:  # noqa: BLE001
            answer = {"ok": False, "reason": "undecodable"}
        out.write(json.dumps(answer) + "\n")


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else DECODE_RLIMIT_AS)
