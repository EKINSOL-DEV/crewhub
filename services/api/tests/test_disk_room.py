"""CL-963: an admin is warned while there is still room on the disks with crewhub's data. No real disk is looked at."""

import asyncio
import errno
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops import disk_room, serve
from crewhub_loops.api.routers import health
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings

GB = 1 << 30
DATA, UPLOADS = Path("/data-disk/crewhub.db"), Path("/uploads-disk")


class World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.free, self.now, self.size = {DATA.parent: 9 * GB, UPLOADS: 9 * GB}, 0.0, 1 << 20
        self.room = disk_room.DiskRoom(DATA, UPLOADS, free_bytes=self.look, clock=lambda: self.now)
        monkeypatch.setattr(self.room, "_size", lambda _: self.size)

    def look(self, folder: Path) -> int:
        if self.free[folder] < 0:
            raise OSError("gone")
        return self.free[folder]

    def tick(self, *, data: int | None = None, uploads: int | None = None) -> disk_room.Low | None:
        self.now += disk_room.LOOK_S
        self.free[DATA.parent] = self.free[DATA.parent] if data is None else data
        self.free[UPLOADS] = self.free[UPLOADS] if uploads is None else uploads
        self.room.tick()
        return self.room.low


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


def test_it_warns_under_the_limit_of_an_upload_and_says_what_no_longer_works(world: World) -> None:
    assert world.tick() is None
    assert world.tick(data=GB, uploads=GB) is None
    assert world.tick(data=GB - 1, uploads=GB - 1) == disk_room.Low(GB - 1, True, True, False)
    assert world.tick(data=9 * GB, uploads=5) == disk_room.Low(5, False, True, False)


def test_a_large_database_warns_earlier_and_uploads_are_not_said_to_be_refused(
    world: World,
) -> None:
    world.size = 3 * GB
    assert world.tick(data=6 * GB, uploads=6 * GB) is None
    assert world.tick(data=6 * GB - 1, uploads=6 * GB - 1) == disk_room.Low(
        6 * GB - 1, True, False, True
    )


def test_it_is_over_only_with_a_fifth_more_and_the_log_says_it_once_a_day(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=disk_room.__name__)
    for _ in range(5):
        assert world.tick(data=GB // 2, uploads=GB // 2)
    assert world.tick(data=GB + 9, uploads=GB + 9) == disk_room.Low(GB + 9, True, False, False)
    assert caplog.text.count("almost full: 512 MB left") == 1
    world.now += disk_room.AGAIN_S
    assert world.tick()
    assert caplog.text.count("almost full") == 2
    assert world.tick(data=2 * GB, uploads=2 * GB) is None
    assert world.tick() is None
    assert caplog.text.count("There is room again") == 1


def test_a_disk_that_cannot_be_looked_at_takes_nothing_back(world: World) -> None:
    low = world.tick(data=5, uploads=5)
    assert low is not None and world.tick(uploads=-1) == low


def test_the_health_answer_tells_a_human_admin_only_and_stays_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for probe in ("_connects", "_socket_ok"):
        monkeypatch.setattr(health, probe, lambda *a: True)
    room = SimpleNamespace(low=disk_room.Low(5, True, True, False))
    db = Database(":memory:")
    state: Any = SimpleNamespace(
        settings=Settings(db_path=Path(":memory:")), db=db, services={"disk_room": room}
    )

    def body(**who: object) -> dict[str, Any]:
        base = {"id": "x", "kind": "user", "display_name": "X", "restricted": False}
        person = SimpleNamespace(**(base | {"is_human": True, "is_admin": True, "via": "s"} | who))
        return health.health(
            SimpleNamespace(state=SimpleNamespace(principal=person)),  # type: ignore[arg-type]
            state,
        )

    said = {"free": 5, "database": True, "uploadsRefused": True, "noRoomForCopy": False}
    assert (body()["diskLow"], body()["ok"]) == (said, True)
    assert "diskLow" not in body(is_admin=False)
    assert "diskLow" not in body(is_human=False, kind="agent")
    assert "diskLow" not in body(restricted=True)
    room.low = None
    assert "diskLow" not in body()
    db.close()


def test_a_start_names_the_folder_without_room_and_no_other_fault_does() -> None:
    free = {Path("/a"): 9 * GB, Path("/b"): 0}
    full = OSError(errno.ENOSPC, "No space left on device")
    broken = sqlite3.OperationalError("disk I/O error")  # what SQLite says with nothing left

    def why(fault: Exception) -> bool:
        return disk_room.is_why(fault, free, free_bytes=free.__getitem__)

    said = disk_room.sentence(list(free), unchanged=True, free_bytes=free.__getitem__)
    assert "there is no room left in /b. Nothing was changed." in said
    assert [why(full), why(broken), why(ValueError("x"))] == [True, True, False]
    free[Path("/b")] = GB
    assert [why(full), why(broken)] == [True, False]


@pytest.mark.parametrize("full", [True, False])
def test_a_start_that_fails_on_a_full_disk_ends_with_one_sentence(
    full: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        raise OSError(errno.ENOSPC if full else errno.EIO, "a start that fails")
        yield

    monkeypatch.setattr(disk_room, "of", lambda _: [Path("/data-disk")])
    sent: list[Any] = []

    async def receive() -> dict[str, str]:
        return {"type": "lifespan.startup"}

    async def send(message: Any) -> None:
        sent.append(message)

    app = serve.one_sentence_when_full(FastAPI(lifespan=lifespan), Settings())
    with pytest.raises(OSError):
        asyncio.run(app({"type": "lifespan"}, receive, send))  # type: ignore[arg-type]
    assert [m["type"] for m in sent] == ["lifespan.startup.failed"]
    assert ("Traceback" in sent[0]["message"]) is not full
    said = "crewhub does not start: there is no room left in /data-disk. Free some space there"
    assert (said in caplog.text) is full
    assert ("start again. (OSError)" in caplog.text) is full  # what it really was


def test_main_says_it_before_anything_listens_and_hides_no_other_fault(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("sys.argv", ["serve"])
    monkeypatch.setattr(disk_room, "of", lambda _: [Path("/data-disk")])

    def fails(number: int, started: bool = False) -> Any:
        def start(_settings: Settings, _args: list[str], servers: list[Any]) -> None:
            servers.append(SimpleNamespace(started=started))
            raise OSError(number, "x")

        return start

    monkeypatch.setattr(serve, "_start", fails(errno.ENOSPC))
    with pytest.raises(SystemExit) as ended:
        serve.main()
    assert ended.value.code == 1
    assert "no room left in /data-disk. Nothing was changed. Free some" in caplog.text
    for start in (fails(errno.EIO), fails(errno.ENOSPC, started=True)):
        monkeypatch.setattr(serve, "_start", start)
        with pytest.raises(OSError):
            serve.main()
