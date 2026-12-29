"""CL-439: the scrub at the WRITER of the desktop engine's log (never at a reader).

Every byte the sidecar writes to stderr (a `print`, a logged record, a traceback, uvicorn's own
lines) passes `ScrubbedStream`, the last step before the file descriptor, so one place covers
every line. What it does, and nothing else:

  * the person's home folder becomes `~`, any `/Users/<name>` or `/home/<name>` becomes
    `/Users/<user>` / `/home/<user>`, any macOS temp folder `<tmp>`: a log never carries the
    account name;
  * a line longer than `LINE_MAX` characters is cut (with an ellipsis): a long exception message
    cannot carry a pasted text;
  * a traceback keeps its frames (`File ..., line N, in f`: where, not what) but the exception's
    MESSAGE never: just the class name, ours included (a `PluginError` embeds the text of the
    foreign error behind it). Whoever logged it: `ScrubFormatter` (the root handler's and, while
    `installed()`, every `logging.Formatter`'s), `ScrubbedStream` (a traceback that arrives as a
    plain message, as Starlette's failed lifespan does) and the byte scrub of the jobs' logs. Our
    own sentences travel in the fixed log lines we write ourselves.

It is installed only when stderr is NOT a terminal (a log file or a pipe: the shell's
`sidecar.log`, a job's log): a person or an agent running `crewhub` in a terminal sees their own
paths. stdout is never touched: helper answers and the setup code travel on it. The level is NOT
touched here: the root logger stays at WARNING (INFO would let httpx write full URLs; a test pins
it).
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import queue
import re
import sys
import threading
import traceback
import warnings
from collections.abc import Iterator
from typing import IO, Any

LINE_MAX = 400
UNREPORTABLE = "an exception was raised; its report could not be written"
_USER_PATH = re.compile(r"/(Users|home)/[^/\s'\"\\:()\[\]<>]+")
_TEMP_PATH = re.compile(r"(?:/private)?/var/folders/[^/\s'\"]+/[^/\s'\"]+/[TC0](?=/|\b)")
# the home folder is matched on a PATH BOUNDARY: followed by `/`, a delimiter or the end
# (`/Users/pat` is not `/Users/patrick`)
_TEXT_BOUNDARY = r"(?=[/\s'\"\\:()\[\]<>]|$)"


def _home_prefixes() -> list[str]:
    seen: list[str] = []
    for raw in (os.environ.get("HOME", ""), os.path.expanduser("~")):
        for candidate in (raw, os.path.realpath(raw) if raw else ""):
            if len(candidate) > 1 and candidate != "/" and candidate not in seen:
                seen.append(candidate.rstrip("/"))
    return sorted(seen, key=len, reverse=True)


def scrub(text: str, homes: list[str] | None = None) -> str:
    """A line (or block) scrubbed: home and account names out, temp folders named, lines cut."""
    for home in _home_prefixes() if homes is None else homes:
        text = re.sub(re.escape(home) + _TEXT_BOUNDARY, "~", text)
    text = _TEMP_PATH.sub("<tmp>", text)
    text = _USER_PATH.sub(lambda found: f"/{found.group(1)}/<user>", text)
    lines = text.split("\n")
    return "\n".join(line if len(line) <= LINE_MAX else line[:LINE_MAX] + "..." for line in lines)


class ScrubbedStream(io.TextIOBase):
    """A text stream that scrubs what is written to it a whole line at a time.

    A `print` writes the text and the newline apart; the rest (`fileno`, ...) passes through.
    """

    def __init__(self, inner: IO[str]) -> None:
        self._inner = inner
        self._pending = ""
        self._homes = _home_prefixes()
        self._rule = _ExceptionText(strict=False)

    def _emit(self, block: str, newline: bool) -> None:
        """A scrubbed block, line by line, through the traceback-block rule (the writer's last word
        on exception text, whatever logged it)."""
        out = []
        for line in block.split("\n"):
            kept = self._rule.apply(line.encode("utf-8", "surrogateescape"))
            if kept is not None:
                out.append(kept.decode("utf-8", "replace"))
        if out:
            self._inner.write("\n".join(out) + ("\n" if newline else ""))

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self._pending += text
        if "\n" in self._pending:
            head, _, self._pending = self._pending.rpartition("\n")
            self._emit(scrub(head, self._homes), True)
        return len(text)

    def flush(self) -> None:
        """Complete lines are already written; a partial line WAITS for its newline (a flush in
        the middle of a traceback header must not split it past the rule), `finish` writes it."""
        try:
            self._inner.flush()
        except ValueError:  # the file behind it is already closed (the stream is dropped late)
            self._pending = ""

    def finish(self) -> None:
        """The end of the run: a partial last line is scrubbed and written."""
        try:
            if self._pending:
                self._emit(scrub(self._pending, self._homes), False)
                self._pending = ""
            self._inner.flush()
        except ValueError:
            self._pending = ""

    def fileno(self) -> int:
        return self._inner.fileno()

    def isatty(self) -> bool:
        return self._inner.isatty()

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return str(getattr(self._inner, "encoding", "utf-8"))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return list(reversed(chain))


class ScrubFormatter(logging.Formatter):
    """`%(message)s` (what the last-resort handler prints), with a safe traceback.

    The frames are kept; the message of EVERY exception is dropped (the class name stays).
    """

    def __init__(self) -> None:
        super().__init__("%(message)s")

    def formatException(self, ei: Any) -> str:  # noqa: N802 - the logging API's name
        _type, exc, tb = ei
        if exc is None:
            return ""
        parts: list[str] = []
        for item in _chain(exc):
            frames = "".join(traceback.format_list(traceback.extract_tb(item.__traceback__)))
            name = f"{type(item).__module__}.{type(item).__qualname__}"
            parts.append("Traceback (most recent call last):\n" + frames + name)
        return "\n".join(parts)


def safe_traceback(exc: BaseException) -> str:
    """The traceback of an uncaught exception, as the log may carry it: frames and the class name,
    never a message (see `ScrubFormatter`). Never raises: on any error ONE fixed line."""
    try:
        return ScrubFormatter().formatException((type(exc), exc, exc.__traceback__))
    except BaseException:  # noqa: BLE001 - the report of a failure must not become a second failure
        return UNREPORTABLE


# -- the traceback module at the SOURCE (the outside review, last read)
# --------------------------------------- Recognising a traceback in written TEXT cannot be made
# complete (prefixes, flushes, messages that look like records), so while `installed()` is active
# the `traceback` module itself gives the class-only form: frames kept, every exception line its
# class name, chains included. Starlette's failed lifespan (`format_exc()`), uvicorn, logging's
# `formatException` and any `print_exc()` go through these; the writer's rule stays as a second net.
_CAUSE = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXT = "\nDuring handling of the above exception, another exception occurred:\n\n"


def _class_name(kind: type) -> str:
    return f"{kind.__module__}.{kind.__qualname__}"


def _te_name(item: Any) -> str:
    """The class of a `TracebackException` (its `exc_type_str`: no module for a builtin)."""
    text = str(item.exc_type_str)
    return text if "." in text else f"builtins.{text}"


def _class_only(exc: BaseException | None, tb: Any = None, chain: bool = True) -> list[str]:
    """The lines of a traceback with frames and the class only; chained exceptions first."""
    if exc is None:
        return ["NoneType\n"]
    seen: set[int] = set()

    def lines(item: BaseException, trace: Any) -> list[str]:
        seen.add(id(item))
        out: list[str] = []
        if chain:
            before = item.__cause__ or (None if item.__suppress_context__ else item.__context__)
            if before is not None and id(before) not in seen:
                out += lines(before, before.__traceback__)
                out.append(_CAUSE if item.__cause__ is not None else _CONTEXT)
        out.append("Traceback (most recent call last):\n")
        out += traceback.format_list(traceback.extract_tb(trace))
        out.append(_class_name(type(item)) + "\n")
        return out

    return lines(exc, tb if tb is not None else exc.__traceback__)


def _exception_of(
    args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[BaseException | None, Any]:
    """`(exc, tb)` from the old (type, value, tb) and the new (exc) calling forms."""
    names = ("exc", "value", "tb")
    values = list(args) + [kwargs[n] for n in names if n in kwargs and n not in names[: len(args)]]
    if values and isinstance(values[0], BaseException):
        return values[0], (values[2] if len(values) > 2 else None)
    value = values[1] if len(values) > 1 else None
    return (value if isinstance(value, BaseException) else None), (
        values[2] if len(values) > 2 else None
    )


def _patched_traceback() -> list[tuple[Any, str, Any]]:
    """Replace the formatting functions of `traceback`; returns (owner, name, original)."""
    kind = traceback.TracebackException

    def format_exception(*args: Any, **kwargs: Any) -> list[str]:
        exc, tb = _exception_of(args, kwargs)
        return _class_only(exc, tb, kwargs.get("chain", True))

    def format_exception_only(*args: Any, **kwargs: Any) -> list[str]:
        exc, _tb = _exception_of(args, kwargs)
        return [_class_name(type(exc)) + "\n" if exc is not None else "NoneType\n"]

    def format_exc(limit: Any = None, chain: bool = True) -> str:
        return "".join(_class_only(sys.exc_info()[1], None, chain))

    def print_exception(*args: Any, **kwargs: Any) -> None:
        exc, tb = _exception_of(args, kwargs)
        out = kwargs.get("file") or sys.stderr
        out.write("".join(_class_only(exc, tb, kwargs.get("chain", True))))

    def print_exc(limit: Any = None, file: Any = None, chain: bool = True) -> None:
        (file or sys.stderr).write("".join(_class_only(sys.exc_info()[1], None, chain)))

    def te_format(self: Any, *, chain: bool = True, _ctx: Any = None) -> Iterator[str]:
        def one(item: Any) -> Iterator[str]:
            if chain:
                before = item.__cause__ or (None if item.__suppress_context__ else item.__context__)
                if before is not None:
                    yield from one(before)
                    yield _CAUSE if item.__cause__ is not None else _CONTEXT
            yield "Traceback (most recent call last):\n"
            yield from item.stack.format()
            yield _te_name(item) + "\n"

        yield from one(self)

    def te_format_only(self: Any, **kwargs: Any) -> Iterator[str]:
        yield _te_name(self) + "\n"

    plan: list[tuple[Any, str, Any]] = [
        (traceback, "format_exception", format_exception),
        (traceback, "format_exception_only", format_exception_only),
        (traceback, "format_exc", format_exc),
        (traceback, "print_exception", print_exception),
        (traceback, "print_exc", print_exc),
        (kind, "format", te_format),
        (kind, "format_exception_only", te_format_only),
    ]
    saved = [(owner, name, getattr(owner, name)) for owner, name, _new in plan]
    for owner, name, new in plan:
        setattr(owner, name, new)
    return saved


def _warning_without_message(
    message: Any, category: type, filename: str, lineno: int, line: Any = None
) -> str:
    """A warning as `<file>:<line>: <Class>`: where and what kind, never the text (it can carry a
    value). `warnings.showwarning` and `logging.captureWarnings` both format through
    `warnings.formatwarning`, so this one place covers both."""
    return f"{filename}:{lineno}: {category.__name__}\n"


def stream_is_a_log(stream: Any) -> bool:
    """True for a file or a pipe (not a terminal) with a descriptor: where it is installed."""
    try:
        return not stream.isatty() and stream.fileno() >= 0
    except (AttributeError, OSError, ValueError):
        return False


@contextlib.contextmanager
def installed() -> Iterator[bool]:
    """For the sidecar's run: stderr goes through `ScrubbedStream`; root gets one handler.

    The handler is WARNING-level with `ScrubFormatter` (the level stays WARNING); both are put back
    on exit. Nothing happens (False) when stderr is a terminal or has no descriptor.
    """
    original = sys.stderr
    if isinstance(original, ScrubbedStream) or not stream_is_a_log(original):
        yield False
        return
    wrapped = ScrubbedStream(original)
    # uvicorn builds its OWN handlers (its lifespan failure is logged with a traceback), so the safe
    # traceback is put into `Formatter` itself for the run: no handler can write a foreign message
    format_exception = logging.Formatter.formatException
    logging.Formatter.formatException = ScrubFormatter.formatException  # type: ignore[method-assign,assignment]
    saved_traceback = _patched_traceback()
    format_warning = warnings.formatwarning
    warnings.formatwarning = _warning_without_message
    root = logging.getLogger()
    handler = logging.StreamHandler(wrapped)
    handler.setLevel(logging.WARNING)
    handler.setFormatter(ScrubFormatter())
    had_handlers = bool(root.handlers)
    sys.stderr = wrapped
    if not had_handlers:
        root.addHandler(handler)
    try:
        yield True
    finally:
        with contextlib.suppress(Exception):
            wrapped.finish()
        warnings.formatwarning = format_warning
        for owner, name, original_function in reversed(saved_traceback):
            setattr(owner, name, original_function)
        if not had_handlers:
            root.removeHandler(handler)
        logging.Formatter.formatException = format_exception  # type: ignore[method-assign]
        sys.stderr = original


# -- the BYTE scrub (CL-439, the outside review round 2): in front of a job's log file
# --------------------- The jobs (host-watch, postman-watch, team-probe) are started with PIPES,
# never their log files. The supervisor (another process) reads each pipe as BYTES through
# `LineScrubber` and writes the scrubbed lines to the log from `pump`'s writer thread. The rules are
# those of the shell's `logscrub.rs`: the home folder on a path boundary, account names (any bytes),
# temp folders, a cut line, ONE fixed text for a line that cannot be checked; and, here only, a
# job's uncaught traceback keeps its frames but a FOREIGN exception's message becomes its class
# name.
LINE_MAX_BYTES = 1600
PENDING_MAX = 8192
REMOVED = b"log line removed: it could not be checked"
QUEUE_CHUNKS = 256
TAIL_BOUND_S = 2.0  # the same bound as the supervisor's join of a job's pumps
_BYTE_BOUNDARY = rb"(?=[/\s'\"\\:()\[\]<>]|$)"
_USER_PATH_B = re.compile(rb"/(Users|home)/[^/\s'\"\\:()\[\]<>]+")
_TEMP_PATH_B = re.compile(rb"(?:/private)?/var/folders/[^/\s'\"]+/[^/\s'\"]+/[TC0](?=/|\b)")
_EXCEPTION_LINE = re.compile(rb"^([A-Za-z_][\w.]*)(?:: .*)?$")
# what ends a foreign exception's multi-line message: the start of a new log record or traceback
_RECORD_START = re.compile(
    rb"^(Traceback \(most recent call last\):|During handling of|The above exception|\d{9,}\s"
    rb"|(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\b|(?:postman-watch|crewhub host watch"
    rb"|team-probe|crewhub|sidecar|serve|schema|copy-data|provision|install-command|setup|supervisor):"
    rb"|\[PYI-)"  # the PyInstaller bootloader's own line after an uncaught exception
)


_TRACEBACK_START = re.compile(
    rb"^(?:(?:DEBUG|INFO|WARNING|ERROR|CRITICAL):(?:\s*|[\w.]+:))?"
    rb"Traceback \(most recent call last\):"
)


class _ExceptionText:
    """The traceback-block rule: after a `Traceback (most recent call last):` line (also behind a
    level prefix such as uvicorn's `ERROR:    `) the exception line keeps only its class name, for
    EVERY class, and the lines of a multi-line message are dropped until the next log record or
    traceback starts. `strict=False` (the text stream, where a record may carry no prefix) drops
    them only when the header had a message; the byte scrub of a job's log always does."""

    def __init__(self, strict: bool = True) -> None:
        self.strict = strict
        self.in_traceback = False
        self.in_message = False

    def apply(self, line: bytes) -> bytes | None:
        """The line to write (no newline), or None when it belongs to a message."""
        if self.in_message:
            if _RECORD_START.match(line) is None:
                return None
            self.in_message = False
        if _TRACEBACK_START.match(line):
            self.in_traceback = True
        elif self.in_traceback and not line.startswith((b" ", b"\t")):
            self.in_traceback = False
            found = _EXCEPTION_LINE.match(line)
            if found is not None:
                had_message = found.end(1) < len(line)
                line = found.group(1)
                self.in_message = had_message or self.strict
        return line


def _home_bytes() -> list[bytes]:
    return [os.fsencode(home) for home in _home_prefixes()]


def scrub_bytes(data: bytes, homes: list[bytes] | None = None) -> bytes:
    """Bytes in, bytes out: the home folder (on a path boundary), account names of any bytes, temp
    folders, each line cut at `LINE_MAX_BYTES` at a UTF-8 boundary."""
    for home in _home_bytes() if homes is None else homes:
        if len(home) > 1:
            data = re.sub(re.escape(home) + _BYTE_BOUNDARY, b"~", data)
    data = _TEMP_PATH_B.sub(b"<tmp>", data)
    data = _USER_PATH_B.sub(lambda found: b"/" + found.group(1) + b"/<user>", data)
    lines = []
    for line in data.split(b"\n"):
        if len(line) > LINE_MAX_BYTES:
            end = LINE_MAX_BYTES
            while end > 0 and (line[end] & 0xC0) == 0x80:
                end -= 1
            line = line[:end] + b"..."
        lines.append(line)
    return b"\n".join(lines)


class LineScrubber:
    """A stream of bytes scrubbed a whole line at a time: complete lines come out, a partial line
    waits for its newline (or `finish`), a line over `PENDING_MAX` becomes ONE `REMOVED` line and
    the rest of it is discarded to its newline, any error on a line is the same `REMOVED`. After a
    `Traceback (most recent call last):` block the exception line keeps only its class name."""

    def __init__(self, homes: list[bytes] | None = None) -> None:
        self._pending = bytearray()
        self._discarding = False
        self._rule = _ExceptionText()
        self._homes = _home_bytes() if homes is None else homes

    def _line(self, raw: bytes) -> bytes:
        try:
            kept = self._rule.apply(scrub_bytes(raw, self._homes))
            if kept is None:
                return b""  # the rest of a foreign exception's MULTI-LINE message
            line = kept
            return line + b"\n"
        except Exception:  # noqa: BLE001 - a line that could not be checked is never written raw
            return REMOVED + b"\n"

    def feed(self, chunk: bytes) -> bytes:
        out = bytearray()
        for byte in chunk:
            if self._discarding:
                if byte == 0x0A:
                    self._discarding = False
                continue
            if byte == 0x0A:
                out += self._line(bytes(self._pending))
                self._pending.clear()
            elif len(self._pending) >= PENDING_MAX:
                self._pending.clear()
                self._discarding = True
                out += REMOVED + b"\n"
            else:
                self._pending.append(byte)
        return bytes(out)

    def finish(self) -> bytes:
        out = b""
        if self._pending and not self._discarding:
            out = self._line(bytes(self._pending))
        self._pending.clear()
        self._discarding = False
        return out


def _dropped_line(count: int) -> bytes:
    return f"{count} log lines dropped: the disk was slow\n".encode()


def pump(read_fd: int, sink_fd: int, queue_chunks: int = QUEUE_CHUNKS) -> list[threading.Thread]:
    """Move a job's pipe to its log file through the scrub, never blocking the job: a READER thread
    drains `read_fd` as fast as the job writes, scrubs, and `put_nowait`s into a bounded queue; a
    WRITER thread
    writes the queue to `sink_fd`. When the queue is full (a slow disk) the reader keeps draining
    the pipe, counts what it cannot queue, and writes ONE line `N log lines dropped: the disk was
    slow` as soon
    as there is room again; lines already queued are never dropped. Both fds are closed by the
    threads, or by this function when a thread cannot start (the error is raised to the caller).
    Returns the two threads (join them with a bound at shutdown)."""
    chunks: queue.Queue[bytes | None] = queue.Queue(maxsize=queue_chunks)

    def offer(out: bytes, dropped: int) -> int:
        if dropped:
            try:
                chunks.put_nowait(_dropped_line(dropped))
                dropped = 0
            except queue.Full:
                return dropped + max(1, out.count(b"\n"))
        try:
            chunks.put_nowait(out)
        except queue.Full:
            dropped += max(1, out.count(b"\n"))
        return dropped

    def reader() -> None:
        scrubber, dropped = LineScrubber(), 0
        try:
            while chunk := os.read(read_fd, 8192):
                out = scrubber.feed(chunk)
                if out:
                    dropped = offer(out, dropped)
        except OSError:
            pass
        finally:
            tail = scrubber.finish()  # a partial last line, scrubbed
            for _ in range(
                int(TAIL_BOUND_S / 0.01)
            ):  # the last words and the dropped count get TAIL_BOUND_S to find room
                try:
                    if dropped:
                        chunks.put_nowait(_dropped_line(dropped))
                        dropped = 0
                    if tail:
                        chunks.put_nowait(tail)
                        tail = b""
                    break
                except queue.Full:
                    threading.Event().wait(0.01)
            with contextlib.suppress(OSError):
                os.close(read_fd)
            for _ in range(200):
                try:
                    chunks.put(None, timeout=0.01)
                    break
                except queue.Full:
                    continue

    def writer() -> None:
        try:
            while (item := chunks.get()) is not None:
                view = memoryview(item)
                while view:
                    view = view[os.write(sink_fd, view) :]
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(sink_fd)

    reader_thread = threading.Thread(target=reader, daemon=True)
    writer_thread = threading.Thread(target=writer, daemon=True)
    try:
        writer_thread.start()
    except BaseException:
        # nothing runs: the caller handed both fds to us, so we close both
        for fd in (read_fd, sink_fd):
            with contextlib.suppress(OSError):
                os.close(fd)
        raise
    try:
        reader_thread.start()
    except BaseException:
        # the writer runs and owns `sink_fd`: end it through the queue; `read_fd` is ours
        with contextlib.suppress(OSError):
            os.close(read_fd)
        chunks.put(None)
        raise
    return [reader_thread, writer_thread]


__all__ = [
    "LINE_MAX",
    "LineScrubber",
    "ScrubFormatter",
    "ScrubbedStream",
    "installed",
    "pump",
    "scrub",
    "scrub_bytes",
    "stream_is_a_log",
]
