"""Copies are kept by number, but of one database: beside a database that was made anew, the copies
of the one before it stay (two of them), and every night says so. The databases are tiny files."""

import json
import os
import sqlite3
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import crewhub_backup
import pytest
import service_backup as sb

from crewhub_loops import backup as command
from crewhub_loops import checked_copy, migration_copy
from test_desktop_copydata import Clock, copydata, make_data
from test_service_commands import fake_tools  # noqa: F401  (finds no real tool)
from test_service_status_probe import linux, run_status

WORK, ANEW = "2026-01-05T08:00:00.000Z", "2026-11-20T09:30:00.000Z"
START = datetime(2026, 11, 13, 2, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "fsync", lambda _fd: None)


def database(path: Path, born: str | None) -> bytes:
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA synchronous = OFF")
    if born:
        conn.execute("CREATE TABLE principals (id TEXT, created_at TEXT)")
        conn.execute("INSERT INTO principals VALUES ('system', ?)", (born,))
        conn.commit()
    conn.close()
    return path.read_bytes()


def born_in(copy: Path) -> str | None:
    conn = sqlite3.connect(f"file:{copy}?mode=ro&immutable=1", uri=True)
    try:
        return str(conn.execute("SELECT created_at FROM principals").fetchone()[0])
    except sqlite3.Error:
        return None
    finally:
        conn.close()


class Installed:
    """The signed installer: a folder a night."""

    def __init__(self, tmp: Path) -> None:
        self.folder = tmp / "backup"
        self.folder.mkdir(mode=0o700)

    def night(self, n: int, content: bytes) -> None:
        made = self.folder / f"state-{START + timedelta(days=n):%Y%m%d-%H%M%S}-daily"
        made.mkdir()
        (made / sb.DB).write_bytes(content)
        (made / "SHA256SUMS").write_text("x")
        sb.prune_daily(self.folder, made.name)

    def count(self, content: bytes) -> int:
        live = self.folder.parent / "asked.db"
        live.write_bytes(content)
        return sum(born_in(p) == born_in(live) for p in self.folder.glob("*-daily/crewhub.db"))


class ByCommand:
    """Source and Docker: a file each time the command runs."""

    def __init__(self, tmp: Path) -> None:
        self.folder, self.live = tmp / "backup", tmp / "crewhub.db"

    def night(self, n: int, content: bytes) -> None:
        self.live.write_bytes(content)
        command.backup(self.live, self.folder, now=START + timedelta(days=n))

    def count(self, content: bytes) -> int:
        self.live.write_bytes(content)
        return sum(born_in(p) == born_in(self.live) for p in self.folder.glob("crewhub-*.db"))


@pytest.mark.parametrize("way", [Installed, ByCommand])
@pytest.mark.parametrize("nights", [7, 30])
def test_the_last_two_copies_with_the_work_in_it_stay(tmp_path: Path, way, nights: int) -> None:  # noqa: ANN001
    place = way(tmp_path)
    work, anew = database(tmp_path / "a", WORK), database(tmp_path / "b", ANEW)
    for n in range(8):
        place.night(n, work)
    assert place.count(work) == 7  # one database: as ever
    left = []
    for n in range(8, 8 + nights):
        place.night(n, anew)
        left.append(place.count(work))
    assert left[:6] == [6, 5, 4, 3, 2, 2]  # one by one, never sooner than a new copy comes
    assert (place.count(work), place.count(anew)) == (2, 7)
    for n in range(8 + nights, 18 + nights):  # the right one is put back: as ever again
        place.night(n, work)
    assert (place.count(work), place.count(anew)) == (7, 2)


@pytest.mark.parametrize("way", [Installed, ByCommand])
def test_a_copy_that_does_not_say_which_database_it_is_stays(tmp_path: Path, way) -> None:  # noqa: ANN001
    place = way(tmp_path)
    strange, work = database(tmp_path / "a", None), database(tmp_path / "b", WORK)
    for n in range(3):
        place.night(n, strange)
    for n in range(3, 13):
        place.night(n, work)
    assert (place.count(strange), place.count(work)) == (3, 7)
    for n in range(13, 23):  # and beside such a database nothing goes
        place.night(n, strange)
    assert place.count(work) == 7


def crewhub_home(tmp: Path) -> tuple[Path, Path]:
    """A home of the signed installer, for the whole nightly job."""
    xs, xc = tmp / ".local/state/crewhub-loops", tmp / ".config/crewhub-loops"
    for folder in (xs / "state", xs / "uploads", xs / "backup", xc):
        folder.mkdir(parents=True, mode=0o700)
    (tmp / ".local/share/crewhub-loops/releases").mkdir(parents=True)
    (xc / "service.json").write_text(json.dumps({"uploads_backup": True}))
    return xs, xs / "backup"


def test_the_first_night_says_it_and_how_much_room_they_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(crewhub_backup, "answers", lambda _sock: True)
    xs, folder = crewhub_home(tmp_path)
    work, anew = database(tmp_path / "a", WORK), database(tmp_path / "b", ANEW)
    place = Installed.__new__(Installed)
    place.folder = folder
    for n in range(2):
        place.night(n, work)
    (xs / "state/crewhub.db").write_bytes(work)
    assert crewhub_backup.run(str(tmp_path)) == 0
    assert "another" not in capsys.readouterr().out
    database(xs / "state/crewhub.db", ANEW)
    monkeypatch.setattr(time, "gmtime", lambda *_a: (START + timedelta(days=400)).timetuple())
    assert crewhub_backup.run(str(tmp_path)) == 0
    said = capsys.readouterr().out
    line = sb.others_line(sb.read_last(folder) or {})
    assert line and line in said
    assert "older database" in line and "2026-11-20" in line and " MB" in line
    assert (place.count(work), place.count(anew)) == (3, 1)


def test_copies_that_do_not_say_their_database_are_not_called_another_one_s(tmp_path: Path) -> None:
    place = Installed(tmp_path)
    place.night(1, database(tmp_path / "a", None))
    place.night(2, database(tmp_path / "b", WORK))
    made = max(p.name for p in place.folder.glob("*-daily"))
    line = sb.others_line({"others": sb.others(place.folder, made)})
    assert line.startswith("1 backup file does not say which database it is of and is kept")


def test_the_status_says_it_too_and_is_not_red(tmp_path: Path) -> None:
    home, run, lay, manifest = linux(tmp_path)
    (lay.xs / "backup").mkdir(mode=0o700, exist_ok=True)
    others = {"n": 2, "bytes": 3_100_000, "older": "state-20261120-023000-daily", "born": ANEW}
    sb.write_last(lay.xs / "backup", {"ok": True, "others": None})
    before = run_status(home, run, manifest)
    sb.write_last(lay.xs / "backup", {"ok": True, "others": others})
    code, said = run_status(home, run, manifest)
    line = f"other backups: {sb.others_line({'others': others})}"
    assert (code, [s for s in said if s != line]) == before and line in said
    without = {"without_sums": {"n": 2, "bytes": 504_000_000}}
    sb.write_last(lay.xs / "backup", {"ok": True, **without})
    code, said = run_status(home, run, manifest)
    line = (
        "backups without a checksum file: 2 backup folders in "
        f"{lay.xs / 'backup'} have no checksum file (504.0 MB): crewhub does not remove them."
        " Look whether you still need them."
    )
    assert (code, [s for s in said if s != line]) == before and line in said


def test_the_archives_of_the_uploads_follow_the_same_rule(tmp_path: Path) -> None:
    xs = tmp_path
    (xs / "backup").mkdir(mode=0o700)
    (xs / "state").mkdir()
    (xs / "uploads").mkdir()
    folder, first = xs / "backup", START.timestamp()

    def night(n: int, born: str, size: int) -> None:
        database(xs / "state/crewhub.db", born)
        (xs / "uploads/f").write_bytes(b"x" * size)
        sb.prune_uploads(folder)
        sb.make_uploads(xs, now=first + n * 86400)
        sb.prune_uploads(folder)

    def sizes() -> list[bool]:
        return [p.stat().st_size > 50_000 for p in sorted(folder.glob("uploads-*.tar"))]

    for n in range(5):
        night(n, WORK, 100_000 + n)
    assert sizes() == [True] * 3
    for n in range(8, 14):
        night(n, ANEW, n)
    assert sizes() == [True, True, False, False, False]
    night(14, WORK, 14)  # the right database is back, its uploads are not there yet
    night(15, WORK, 15)
    assert True in sizes()
    night(16, WORK, 16)  # beside three small ones of the same database the big one stays
    night(17, WORK, 17)
    assert True in sizes()
    for n in range(18, 25):
        night(n, WORK, 100_000 + n)
    assert sizes() == [False, False, True, True, True]  # as ever; two of the other one


def archives(tmp: Path, born: str, sizes: list[int]) -> Path:
    """Archives of these sizes, a day apart, and a note that knows nothing of databases yet."""
    folder = tmp / "backup"
    folder.mkdir(mode=0o700)
    for name in ("state", "uploads"):
        (tmp / name).mkdir()
    database(tmp / "state/crewhub.db", born)
    for n, size in enumerate(sizes):
        (folder / f"uploads-{START + timedelta(days=n):%Y%m%d-%H%M%S}.tar").write_bytes(b"x" * size)
    return folder


def test_of_equally_big_archives_the_newest_stays_when_the_uploads_are_lost(tmp_path: Path) -> None:
    folder = archives(tmp_path, WORK, [20_480, 20_480, 20_480, 9_000, 9_000, 9_000])
    names = sorted(p.name for p in folder.glob("*.tar"))
    (folder / sb.LAST_UPLOADS).write_text(json.dumps({"listing": "x", "name": names[-1]}))
    (folder / names[-1]).write_bytes(b"small")
    while sb.prune_uploads(folder):
        pass
    assert sorted(p.name for p in folder.glob("*.tar")) == names[2:]


def test_an_archive_gets_its_database_once(tmp_path: Path) -> None:
    folder = archives(tmp_path, ANEW, [9, 9])  # made before ANEW: of an older one
    late = f"uploads-{START + timedelta(days=20):%Y%m%d-%H%M%S}.tar"
    (folder / late).write_bytes(b"x")
    sb.make_uploads(tmp_path, now=START.timestamp() + 21 * 86400)
    database(tmp_path / "state/crewhub.db", WORK)  # the older one is back
    births = dict(sb._uploads_births(folder))
    assert births[late] == ANEW and list(births.values())[:2] == ["before"] * 2
    (folder / "uploads-20270101-000000.tar").write_bytes(b"x")  # put there by a person
    assert dict(sb._uploads_births(folder))["uploads-20270101-000000.tar"] is None


def test_the_last_copy_of_the_uploads_is_one_of_this_database(tmp_path: Path) -> None:
    folder = archives(tmp_path, ANEW, [9, 9])  # made before ANEW: of an older one
    assert sb.uploads_copy(folder) is False
    late = f"uploads-{START + timedelta(days=20):%Y%m%d-%H%M%S}.tar"
    (folder / late).write_bytes(b"x")
    assert (sb.uploads_copy(folder) or ("",))[0] == late
    (tmp_path / "state/crewhub.db").unlink()
    assert sb.uploads_copy(folder) is None  # it cannot be known


def test_the_same_files_beside_another_database_are_copied_again(tmp_path: Path) -> None:
    folder = archives(tmp_path, WORK, [])
    (tmp_path / "uploads").mkdir(exist_ok=True)
    (tmp_path / "uploads/a.txt").write_text("hello")
    first = sb.make_uploads(tmp_path, now=START.timestamp() + 5 * 86400)
    assert first and sb.make_uploads(tmp_path, now=START.timestamp() + 6 * 86400) is None
    database(tmp_path / "state/crewhub.db", ANEW)  # somebody began anew, with the same files
    second = sb.make_uploads(tmp_path, now=START.timestamp() + 20 * 86400)
    assert second and dict(sb._uploads_births(folder)) == {first.name: WORK, second.name: ANEW}
    assert sb.make_uploads(tmp_path, now=START.timestamp() + 21 * 86400) is None


def test_a_night_that_fails_still_says_that_they_take_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _xs, folder = crewhub_home(tmp_path)  # no database: this night fails
    others = {"n": 2, "bytes": 3_100_000, "older": "state-x", "born": ANEW}
    sb.write_last(folder, {"ok": True, "others": others})
    assert [crewhub_backup.run(str(tmp_path)) for _ in range(2)] == [1, 1]
    last = sb.read_last(folder) or {}
    assert (last["ok"], last["others"]) == (False, others)


def test_of_another_database_the_copy_from_before_its_failed_update_stays(tmp_path: Path) -> None:
    live, folder = tmp_path / "crewhub.db", tmp_path / "backup"
    for version in (10, 11, 12):  # an update that failed twice
        database(live, WORK)
        with sqlite3.connect(live) as conn:
            conn.execute(f"PRAGMA user_version = {version}")
        conn.close()
        migration_copy.make(live, folder, f"v{version}")
    migration_copy.close_set(folder)
    for _ in range(4):
        database(live, ANEW)
        migration_copy.make(live, folder, "x")
        migration_copy.close_set(folder)
    left = sorted(p.name.split("-")[4] for p in folder.glob("kept-1-*.db"))
    assert left == ["v10", "v12"]


def test_the_copies_before_an_update(tmp_path: Path) -> None:
    live, folder = tmp_path / "crewhub.db", tmp_path / "backup"

    def update(born: str) -> None:
        database(live, born)
        migration_copy.make(live, folder, "x")
        migration_copy.close_set(folder)

    def births() -> list[str | None]:
        kept = sorted(folder.glob("kept-*.db"), key=lambda p: int(p.name.split("-")[1]))
        return [born_in(p) for p in kept]

    for _ in range(3):
        update(WORK)
    # the last set had three copies: they go one by one too
    kept = max(folder.glob("kept-*.db"), key=lambda p: int(p.name.split("-")[1]))
    for n in (2, 3):
        kept.with_name(kept.name.replace("before-1-", f"before-{n}-")).write_bytes(
            kept.read_bytes()
        )
    assert births() == [WORK] * 4
    update(WORK)
    assert births() == [WORK] * 4
    update(ANEW)
    assert births() == [WORK] * 3 + [ANEW]
    for _ in range(3):
        update(ANEW)
    assert births() == [WORK] * 2 + [ANEW] * 2
    for _ in range(3):
        update(WORK)
    assert births() == [ANEW] * 2 + [WORK] * 2


@pytest.mark.parametrize("now", [ANEW, WORK])
def test_a_damaged_copy_never_takes_the_place_of_a_good_one(
    tmp_path: Path, now: str, caplog: pytest.LogCaptureFixture
) -> None:
    live, folder = tmp_path / "crewhub.db", tmp_path / "backup"
    folder.mkdir()
    work = database(live, WORK)
    for number, damaged in enumerate(["", "", "", "damaged-", "damaged-", "damaged-"], 1):
        (folder / f"kept-{number}-{damaged}before-1-x-20260101T000000Z.db").write_bytes(work)
    for _ in range(4):
        database(live, now)
        migration_copy.make(live, folder, "x")
        migration_copy.close_set(folder)
    said = [r.getMessage() for r in caplog.records]
    assert not any("the newest is kept-6-damaged" in line for line in said)
    good = [p.name for p in folder.glob("kept-*.db") if "damaged" not in p.name]
    left = {int(name.split("-")[1]) for name in good}
    assert left == ({2, 3, 9, 10} if now == ANEW else {9, 10})
    assert len([*folder.glob("kept-*-damaged-*.db")]) == 3  # those are for a person to remove


def break_it(path: Path) -> None:
    """A database that SQLite still opens and that fails its check."""
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE t (x UNIQUE)")
        conn.execute("INSERT INTO t VALUES ('mine')")
    conn.close()
    data = path.read_bytes()
    path.write_bytes(data[::-1].replace(b"enim", b"sruo", 1)[::-1])  # only in the index


@pytest.mark.parametrize("way", ["installed", "by command", "mac"])
def test_a_damaged_database_makes_no_copy_and_costs_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    monkeypatch.setattr(crewhub_backup, "answers", lambda _sock: True)
    xs, folder = crewhub_home(tmp_path)
    live = xs / "state/crewhub.db"
    if way == "installed":  # with the archives of the uploads
        place = Installed.__new__(Installed)
        place.folder = folder
        for n in range(7):
            place.night(n, database(live, WORK))
            (folder / f"uploads-2026111{n}-023000.tar").write_bytes(b"x")
    elif way == "by command":
        for n in range(7):
            database(live, WORK)
            command.backup(live, folder, now=START + timedelta(days=n))
    else:
        clock = Clock()
        for _ in range(5):
            database(live, WORK)
            copydata.copy_data(xs, version="0.1.0", now=clock)
    database(live, ANEW)
    break_it(live)

    def copies() -> list[str]:
        return sorted(p.name for p in folder.iterdir() if p.suffix != ".json" and "." != p.name[0])

    before = copies()
    if way == "installed":
        assert crewhub_backup.run(str(tmp_path)) == 1
    elif way == "by command":
        with pytest.raises(sqlite3.DatabaseError):
            command.backup(live, folder)
    else:
        with pytest.raises(copydata.Failure):
            copydata.copy_data(xs, version="0.1.0", now=clock)
    assert copies() == before


def test_a_mac_copy_that_got_damaged_later_does_not_count(tmp_path: Path) -> None:
    data, clock = make_data(tmp_path), Clock()
    made = [copydata.copy_data(data, version="0.1.0", now=clock, keep=5)[0] for _ in range(4)]
    for path in made[2:]:  # the newest two
        path.write_bytes(path.read_bytes()[:-20_000])
    with sqlite3.connect(data / "state/crewhub.db") as conn:
        conn.execute("UPDATE principals SET created_at = ?", (ANEW,))
    conn.close()
    for _ in range(4):
        copydata.copy_data(data, version="0.1.0", now=clock, keep=2)
    assert all(path.exists() for path in made)


def test_one_update_on_a_damaged_database_keeps_the_last_good_copy(tmp_path: Path) -> None:
    folder = tmp_path / "backup"
    folder.mkdir()
    work = database(tmp_path / "crewhub.db", WORK)
    for name in ("kept-1-before", "kept-2-damaged-before", "damaged-before"):
        (folder / f"{name}-1-x-20260101T000000Z.db").write_bytes(work)
    migration_copy.close_set(folder)
    assert [p.name[:13] for p in folder.glob("kept-1-*")] == ["kept-1-before"]


def test_the_copies_of_the_mac_app(tmp_path: Path) -> None:
    data, clock = make_data(tmp_path), Clock()

    def update(born: str) -> str:
        with sqlite3.connect(data / "state/crewhub.db") as conn:
            conn.execute("UPDATE principals SET created_at = ?", (born,))
        conn.close()
        return copydata.copy_data(data, version="0.1.0", now=clock, keep=2)[2]

    def births() -> list[str]:
        out = []
        for path in sorted((data / "backup").glob("crewhub-*.tar")):
            with tarfile.open(path) as tar:
                tar.extract("crewhub.db", tmp_path, filter="data")
            out.append(str(born_in(tmp_path / "crewhub.db")))
        return out

    assert [update(WORK) for _ in range(3)] == [""] * 3
    assert births() == [WORK] * 2
    said = [update(ANEW) for _ in range(3)]
    assert births() == [WORK] * 2 + [ANEW] * 2
    assert all("older database" in line and " MB" in line for line in said)


def _said_by_the_mac_app(tmp: Path, births: list[str | None]) -> str:
    older = "x.tar" if births[0] == WORK else ""
    unknown = births[0] is None
    return copydata._about_others(len(births), 1_500_000, older, ANEW, unknown=unknown)


def _said_by_the_service(tmp: Path, births: list[str | None]) -> str:
    older = "x" if births[0] == WORK else None
    others = {"n": len(births), "bytes": 1_500_000, "older": older, "born": ANEW}
    return sb.others_line({"others": others | {"unknown": births[0] is None}})


def _said_by_the_server(tmp: Path, births: list[str | None]) -> str:
    copies = [(tmp / f"{n}.db", birth) for n, birth in enumerate(births)]
    for path, _ in copies:
        path.write_bytes(b"x")
    return checked_copy.about_others(copies, ANEW)


@pytest.mark.parametrize("birth", [WORK, "2027-01-01T00:00:00.000Z", None])
@pytest.mark.parametrize("say", [_said_by_the_mac_app, _said_by_the_service, _said_by_the_server])
def test_one_copy_is_said_as_one(tmp_path: Path, say: Any, birth: str | None) -> None:
    one, two = say(tmp_path, [birth]), say(tmp_path, [birth] * 2)
    file = "backup file" if say is _said_by_the_service else "cop"
    single, many = (file, file + "s") if file != "cop" else ("copy", "copies")
    assert one.startswith(f"1 {single} ") and " is kept (" in one
    assert "emove it" in one and one.endswith("when you no longer need it.")
    assert not any(word in one for word in (" them", " they", " are ", " do not", many))
    assert two.startswith(f"2 {many} ") and " are kept (" in two
    assert "emove them" in two and two.endswith("when you no longer need them.")
    if birth is None:
        assert one.startswith(f"1 {single} does not say which database it is of and is kept")
