"""CL-297 S2b: the image decode worker when the OS refuses RLIMIT_AS (macOS).
The parent handles a fake child's actual JSON protocol, memory readings and lifetime in memory.
"""

import asyncio
import hashlib
import json
import logging
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.uploads import decode_worker as dw
from crewhub_loops.uploads.intake import Received
from crewhub_loops.uploads.service import UploadService
from owner_id import OWNER_ID
from world_db import migrated


class Pipe:
    """An in-memory read end. None means no answer yet, empty bytes mean EOF."""

    def __init__(self, data: bytes) -> None:
        self.data: bytes | None = data

    def fileno(self) -> "Pipe":
        return self  # the fake select and read take this handle

    def read(self, size: int) -> bytes:
        assert self.data is not None
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def close(self) -> None:
        self.data = b""


class Child:
    def __init__(self, pid: int, limit: str, hang: bool, error: bytes) -> None:
        self.pid = pid
        self.hang = hang
        self.jobs = 0
        self.killed = False
        self.reaped = False
        self.stdin = SimpleNamespace(write=self.write, flush=lambda: None, close=lambda: None)
        greeting = json.dumps({"ready": True, "limit": limit}).encode() + b"\n"
        self.stdout = Pipe(b"" if error else greeting)
        self.stderr = Pipe(error)

    def write(self, line: bytes) -> None:
        self.jobs += 1
        pixels = json.loads(line)["max_pixels"]
        answer = {"ok": True, "width": pixels, "height": 1, "frames": 1}
        self.stdout.data = None if self.hang else json.dumps(answer).encode() + b"\n"

    def poll(self) -> int | None:
        return -9 if self.killed else None

    def kill(self) -> None:
        self.killed = True

    def wait(self) -> None:
        assert self.killed
        self.reaped = True


class Children:
    def __init__(self) -> None:
        self.started: list[Child] = []

    def worker(
        self, limit: str, *, hang: bool = False, error: bytes = b"", **kw: Any
    ) -> dw.DecodeWorker:
        def spawn(_command: list[str], **opts: Any) -> Child:
            assert opts["stdin"] == opts["stdout"] == opts["stderr"] == subprocess.PIPE
            child = Child(100 + len(self.started), limit, hang, error)
            self.started.append(child)
            return child

        return dw.DecodeWorker(spawn=spawn, **kw)  # type: ignore[arg-type]


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> Children:
    now = 0.0

    def select(
        readers: list[Pipe], _w: list, _x: list, timeout: float
    ) -> tuple[list[Pipe], list, list]:
        nonlocal now
        if readers[0].data is None:
            now += timeout
            return [], [], []
        return readers, [], []

    def inline(*, target: Any, args: tuple, daemon: bool) -> SimpleNamespace:
        return SimpleNamespace(start=lambda: target(*args), join=lambda timeout: None)

    # Replace only the decoder's view of these modules. Its real read loop and stderr drain run.
    monkeypatch.setattr(dw, "os", SimpleNamespace(read=Pipe.read, fspath=os.fspath))
    monkeypatch.setattr(dw, "select", SimpleNamespace(select=select))
    monkeypatch.setattr(dw, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(dw, "threading", SimpleNamespace(Thread=inline, Lock=threading.Lock))
    return Children()


def test_linux_sets_the_same_limit_and_macos_refusal_is_a_word_not_a_crash() -> None:
    calls: list[tuple[int, tuple[int, int]]] = []
    accepting = SimpleNamespace(
        RLIMIT_AS=9, setrlimit=lambda which, pair: calls.append((which, pair))
    )
    assert dw.apply_limit(accepting, dw.DECODE_RLIMIT_AS) == "as"
    assert calls == [(9, (1 << 30, 1 << 30))]  # exactly the call of before: soft = hard = 1 GiB

    def refuse(_which: int, _pair: tuple[int, int]) -> None:
        raise ValueError(
            "current limit exceeds maximum limit"
        )  # what CPython raises for macOS's EINVAL

    assert dw.apply_limit(SimpleNamespace(RLIMIT_AS=9, setrlimit=refuse), 1 << 30) == "none"


def test_without_an_os_limit_images_are_refused_and_nothing_else_is_spawned_again(
    children: Children,
) -> None:
    off = children.worker("none")  # the watchdog is off by default
    with pytest.raises(dw.DecodeRefusedError) as first:
        off.decode("/nope", "image/png")
    assert (
        first.value.reason == "cannot_bound" and off.pid is None
    )  # the process was killed, not kept
    assert children.started[0].killed
    generation = off.generation
    with pytest.raises(dw.DecodeRefusedError) as again:
        off.decode("/nope", "image/png")
    assert (
        again.value.reason == "cannot_bound" and off.generation == generation
    )  # known: no process per upload
    assert len(children.started) == 1
    on_unreadable = children.worker(
        "none", watchdog=True, rss_reader=lambda _pid: None
    )  # on, but it cannot read the size: closed too
    with pytest.raises(dw.DecodeRefusedError) as unreadable:
        on_unreadable.decode("/nope", "image/png")
    assert unreadable.value.reason == "cannot_bound"


def test_the_watchdog_kills_its_own_child_above_the_cap_caps_the_pixels_and_linux_never_reads_a_size(
    children: Children,
) -> None:
    sizes = iter(
        [100 << 20, 120 << 20, 5 << 30, 5 << 30, 5 << 30]
    )  # idle 100 MiB, then growing past idle + 1 GiB
    reads: list[int] = []

    def reader(pid: int) -> int:
        reads.append(pid)
        return next(sizes)

    watched = children.worker("none", hang=True, watchdog=True, rss_reader=reader)
    with pytest.raises(dw.DecodeRefusedError) as over:
        watched.decode("/nope", "image/png")
    assert over.value.reason == "resource_limit"
    killed, replacement = children.started
    assert set(reads) == {killed.pid} and killed.killed and killed.reaped
    assert watched.pid == replacement.pid != killed.pid
    watched.close()
    fine = children.worker("none", watchdog=True, rss_reader=lambda _pid: 50 << 20)
    assert (
        fine.decode("/nope", "image/png").width == dw.WATCHDOG_MAX_PIXELS
    )  # the 16 MP cap went into the job
    fine.close()
    linux = children.worker(
        "as",
        watchdog=True,
        rss_reader=lambda _pid: pytest.fail("a worker with its OS limit is never watched"),
    )
    assert (
        linux.decode("/nope", "image/png").width == dw.MAX_PIXELS
    )  # unchanged: the normal cap, no size read
    linux.close()


def test_a_worker_that_dies_at_start_leaves_its_last_words_in_the_log(
    children: Children,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dead = children.worker("none", error=b"Traceback: boom at line 425\n")
    with (
        caplog.at_level(logging.ERROR, logger=dw.log.name),
        pytest.raises(dw.DecodeRefusedError) as refused,
    ):
        dead.decode("/nope", "image/png")
    assert refused.value.reason == "worker_unavailable"
    assert any("boom at line 425" in r.getMessage() for r in caplog.records)  # no longer /dev/null


def test_the_api_answers_501_with_a_sentence_not_a_500(tmp_path: Path) -> None:
    class Refusing:
        def decode(self, *_a: object) -> None:
            raise dw.DecodeRefusedError("cannot_bound")

        def close(self) -> None: ...

    db = Database(":memory:")
    migrated(db)
    service = UploadService(db, tmp_path, worker=Refusing(), janitor=False)  # type: ignore[arg-type]
    png = tmp_path / "x.tmp"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    received = Received(
        tmp=png, size=png.stat().st_size, sha256=hashlib.sha256(b"").hexdigest(), filename="x.png"
    )
    principal = Principal(
        id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin"
    )
    with pytest.raises(ApiError) as refused:
        asyncio.run(service.store(principal, received))
    assert refused.value.code == "image_check_unavailable" and refused.value.status == 501
    assert (
        "cannot be checked on this system" in str(refused.value.message) and not png.exists()
    )  # the temp file is gone


def test_the_size_is_read_before_the_job_is_written_and_again_before_the_answer_counts(
    children: Children,
) -> None:
    answers: list[int | None] = [
        100 << 20,
        None,
    ]  # idle at the greeting, then the reader stops working
    dropped = children.worker(
        "none", watchdog=True, rss_reader=lambda _pid: answers.pop(0) if len(answers) > 1 else None
    )
    with pytest.raises(dw.DecodeRefusedError) as unreadable:
        dropped.decode(
            "/nope", "image/png"
        )  # the child would answer at once: that answer is never accepted
    assert unreadable.value.reason == "cannot_bound" and dropped.pid is None
    assert children.started[0].jobs == 0
    sizes = [
        100 << 20,
        100 << 20,
        5 << 30,
    ]  # idle, before the job, after an instant answer: over the cap
    late = children.worker("none", watchdog=True, rss_reader=lambda _pid: sizes.pop(0))
    with pytest.raises(dw.DecodeRefusedError) as over:
        late.decode("/nope", "image/png")
    assert over.value.reason == "resource_limit"  # a job that ended within one poll was still read
    late.close()


def test_stderr_is_drained_in_chunks_cut_and_escaped_never_held_whole() -> None:
    tail = dw._StderrTail()
    for _ in range(
        300
    ):  # 300 MiB-ish of a "line" without a newline, 1 MiB at a time would be the same: nothing grows
        tail.feed(b"A" * 4096)
    assert len(tail._current) <= dw._StderrTail.KEEP  # what the parent holds of the endless line
    tail.feed(b"\nline two\x1b[31mred\x00nul\nthird\r\n")
    tail.finish()
    lines = tail.lines()
    assert len(lines[0]) == dw.STDERR_LINE_CHARS  # cut
    assert (
        lines[1] == "line two\\x1b[31mred\\x00nul" and lines[2] == "third"
    )  # control characters escaped, none raw
    assert all(c.isprintable() for line in lines for c in line)
    many = dw._StderrTail()
    many.feed(b"".join(f"l{i}\n".encode() for i in range(50)))
    assert len(many.lines()) == dw.STDERR_LINES and many.lines()[-1] == "l49"  # the last 20 only


def test_the_polls_own_reads_follow_the_same_rule_a_zero_or_a_bool_size_closes_the_door(
    children: Children,
) -> None:
    for odd in (0, -5, True):
        sizes = [
            100 << 20,
            100 << 20,
        ]  # idle, before the job; then the poll reads something that is not a size
        seen = children.worker(
            "none",
            hang=True,
            watchdog=True,
            rss_reader=lambda _pid, s=sizes, o=odd: s.pop(0) if s else o,
        )
        with pytest.raises(dw.DecodeRefusedError) as refused:
            seen.decode("/nope", "image/png")
        assert refused.value.reason == "cannot_bound" and seen.pid is None, odd
