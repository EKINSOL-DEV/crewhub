"""A copy of the uploaded files that misses a file its own database knows is never called good. A
file that was gone before is counted, and the newest older copy that still holds it stays."""

import fcntl
import json
import os
import shutil
import sqlite3
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import crewhub_backup
import crewhub_launch
import pytest
import service_backup as sb
import service_cmd

from test_copies_of_another_database import ANEW, WORK, crewhub_home, database
from test_service_commands import fake_tools  # noqa: F401  (finds no real tool)
from test_service_status_probe import linux, run_status
from test_the_launcher_opens_no_database import in_this_process

DAY = 86_400


class Nights:
    """An install with files in three months, and the real nightly job with a clock of its own."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, files: int = 30) -> None:
        self.home, self.now = tmp, 1_800_000_000
        self.xs, self.backup = crewhub_home(tmp)
        self.uploads, self.live = self.xs / "uploads", self.xs / "state/crewhub.db"
        database(self.live, WORK)
        self.sql("CREATE TABLE attachments (storage_key TEXT, deleted_at TEXT)")
        for n in range(files):
            self.upload(n)
        daily, uploads = sb.make_daily, sb.make_uploads
        monkeypatch.setattr(os, "fsync", lambda _fd: None)
        monkeypatch.setattr(crewhub_backup, "answers", lambda _sock: True)
        monkeypatch.setattr(sb, "make_daily", lambda xs: daily(xs, now=self.now))
        monkeypatch.setattr(sb, "make_uploads", lambda xs, **kw: uploads(xs, now=self.now, **kw))

    def sql(self, said: str, *values: str) -> None:
        conn = sqlite3.connect(self.live)
        conn.execute(said, values)
        conn.commit()
        conn.close()

    def upload(self, n: int) -> str:
        key = f"2026/{10 + n % 3}/at_{n:012d}"
        (self.uploads / key).parent.mkdir(parents=True, exist_ok=True)
        (self.uploads / key).write_bytes(b"x" * (n + 1))
        self.sql("INSERT INTO attachments VALUES (?, NULL)", key)
        return key

    def night(self, *, once: bool = False) -> dict:
        self.now += DAY
        rc = crewhub_backup.run(str(self.home), uploads_once=once)
        last = sb.read_last(self.backup) or {}
        assert rc == (0 if last["ok"] else 1)
        return last

    def archives(self) -> list[str]:
        return sorted(p.name for p in self.backup.glob("uploads-*.tar"))

    def daily(self) -> int:
        return len(list(self.backup.glob("state-*-daily/crewhub.db")))

    def update(self) -> Path:
        self.now += DAY
        return sb.make_archive(self.xs, version="v2", commit="0" * 40, install_id="i", now=self.now)[0]  # fmt: skip


@pytest.fixture
def nights(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Nights:
    return Nights(tmp_path, monkeypatch)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("mode", [0o300, 0o000])
def test_a_folder_that_cannot_be_read_is_red_and_costs_no_older_copy(
    nights: Nights, mode: int
) -> None:
    for n in range(3):
        nights.upload(100 + n)
        assert nights.night()["ok"]
    for n in range(1, 6):  # older ones that wait for the clean-up
        shutil.copyfile(
            nights.backup / nights.archives()[-1], nights.backup / f"uploads-2026010{n}-023000.tar"
        )
    record = json.loads((nights.backup / sb.LAST_UPLOADS).read_text())
    record["born"] |= {f"uploads-2026010{n}-023000.tar": WORK for n in range(1, 6)}
    (nights.backup / sb.LAST_UPLOADS).write_text(json.dumps(record))
    before, month = nights.archives(), nights.uploads / "2026/11"
    month.chmod(mode)
    try:
        for n in range(8):
            nights.upload(3 * n + 201)  # in another month: the database changes every night
            last = nights.night()
            assert last["ok"] is False and f"the folder {month} cannot be read" in last["error"]
            assert (nights.backup / last["name"] / "crewhub.db").is_file()  # this night's own
        assert nights.archives() == before and nights.daily() == 3 + 8
        with pytest.raises(sb.BackupFailed, match="2026/11 cannot be read"):
            nights.update()
        assert not list(nights.backup.glob("crewhub-backup-*")) and not hidden(nights)
    finally:
        month.chmod(0o700)
    assert nights.night()["ok"] and len(nights.archives()) == len(before) + 1 - 2


def hidden(nights: Nights) -> list[str]:
    return [p.name for p in nights.backup.iterdir() if p.name.startswith((".work", ".uploads"))]


def test_the_uploads_folder_itself_may_be_a_link_to_another_disk(nights: Nights) -> None:
    disk = nights.home / "bigger-disk"
    nights.uploads.rename(disk)
    nights.uploads.symlink_to(disk)
    assert nights.night()["ok"] and nights.night()["ok"] and len(nights.archives()) == 1
    whole = sb.in_archive(nights.backup / nights.archives()[0])
    assert len(whole) == 30 and nights.update().is_file()
    disk.rename(nights.home / "unplugged")
    assert "Is the disk with" in nights.night()["error"]  # the link points to nothing
    disk.mkdir()
    assert "Is the disk with" in nights.night()["error"]  # an empty place for the disk
    with pytest.raises(sb.ManyGone):
        nights.update()
    disk.rmdir()
    (nights.home / "unplugged").rename(disk)
    assert nights.night()["ok"]


def test_a_link_inside_the_uploads_folder_is_red(nights: Nights) -> None:
    month, aside = nights.uploads / "2026/11", nights.home / "elsewhere"
    month.rename(aside)
    month.symlink_to(aside)
    assert "behind a link" in nights.night()["error"]


@pytest.mark.parametrize("intake", [False, True])
def test_a_file_removed_while_the_copy_is_made(
    nights: Nights, monkeypatch: pytest.MonkeyPatch, intake: bool
) -> None:
    key, real = nights.upload(7_000), sb._uploads_tar
    path = nights.uploads / key
    if intake:
        nights.sql("DELETE FROM attachments WHERE storage_key = ?", key)
        nights.sql("CREATE TABLE p_intake_files (storage_key TEXT)")
        nights.sql("INSERT INTO p_intake_files VALUES (?)", key)
        (nights.uploads / "intake" / key).parent.mkdir(parents=True)
        path = path.rename(nights.uploads / "intake" / key)

    def removed_first(uploads: Path, out: Path) -> int:
        nights.sql("DELETE FROM p_intake_files" if intake else "UPDATE attachments SET deleted_at = 'x' WHERE storage_key = '" + key + "'")  # fmt: skip
        path.unlink(missing_ok=True)
        return real(uploads, out)

    monkeypatch.setattr(sb, "_uploads_tar", removed_first)
    assert "removed while the copy was made" in nights.night()["error"]
    assert nights.archives() == [] and not hidden(nights)
    monkeypatch.setattr(sb, "_uploads_tar", real)
    last = nights.night()
    assert last["ok"] and last["gone"] is None


def test_a_file_that_is_gone_is_counted_and_the_newest_copy_with_it_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    nights = Nights(tmp_path, monkeypatch, files=4)  # 25 nights: each copy is read again and again
    keys = [nights.upload(300 + n) for n in range(3)]
    first = nights.night() and nights.archives()[-1]
    keys.append(nights.upload(303))
    second = nights.night() and nights.archives()[-1]
    for key in keys[:2]:
        (nights.uploads / key).unlink()
    for n in range(12):
        nights.upload(400 + n)
        last = nights.night()
        assert last["ok"] and last["gone"] == {"n": 2, "stays": [second]}
    assert first not in nights.archives() and len(nights.archives()) == 1 + 3
    line = (
        "Uploaded files that crewhub knows and that are not there any more: 2. No new copy holds"
        f" them. Kept because it still holds some of them: {second}."
    )
    assert sb.gone_line(last) == line and f"crewhub-backup: {line}\n" in capsys.readouterr().out
    held = nights.archives()[-1]
    (nights.uploads / keys[3]).unlink()  # later, another one: each has its own newest copy
    for n in range(8):
        nights.upload(500 + n)
        last = nights.night()
        assert last["gone"] == {"n": 3, "stays": [held, second]}
    assert len(nights.archives()) == 2 + 3
    assert nights.update().is_file()  # counted, so an update goes on
    assert "that are not there any more: 3." in capsys.readouterr().out
    with tarfile.open(nights.backup / second) as tar:
        tar.extractall(nights.uploads, filter="data")
    for n in range(3):
        nights.upload(600 + n)
        last = nights.night()
    assert last["gone"] is None and len(nights.archives()) == 3


def a_disk_that_is_away(nights: Nights) -> None:
    nights.uploads.rename(nights.home / "disk")


def an_empty_folder(nights: Nights) -> None:
    a_disk_that_is_away(nights)
    nights.uploads.mkdir()


def ten_files(nights: Nights) -> None:
    for path in sorted(nights.uploads.rglob("at_*"))[:10]:
        path.unlink()


@pytest.mark.parametrize("lost", [a_disk_that_is_away, an_empty_folder, ten_files])
def test_many_at_once_are_red_until_a_person_says_that_they_are_gone(
    nights: Nights, lost: Callable[[Nights], None]
) -> None:
    assert nights.night()["ok"]
    before = nights.archives()
    lost(nights)
    for _ in range(5):
        last = nights.night()
        assert "Is the disk with" in last["error"] and "--uploads-backup once" in last["error"]
    with pytest.raises(sb.ManyGone):
        nights.update()
    assert nights.archives() == before
    asked, said = [], []

    def answer(word: str, terminal: bool = True) -> int:
        deps = SimpleNamespace(
            out=said.append,
            isatty=lambda: terminal,
            typed=lambda text: asked.append(text) or word,
            run=lambda *_a, **_kw: SimpleNamespace(
                stdout="", stderr="", returncode=0 if nights.night(once=True)["ok"] else 1
            ),
        )
        args = SimpleNamespace(list_names=False, uploads_backup="once")
        lay = SimpleNamespace(xs=nights.xs, xd=nights.home)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(service_cmd, "_installed", lambda _deps: (lay, {}))
            patch.setattr("service_update.running", lambda *_a: False)
            return service_cmd.cmd_backup(deps, args)

    assert answer("", terminal=False) == service_cmd.EXIT_RED and not asked  # never by itself
    with pytest.raises(service_cmd.Refused, match="nothing was changed"):
        answer("yes")
    assert not nights.night()["ok"]
    assert answer("FILES ARE GONE\n") == 0 and len(asked) == 2 and "Is the disk with" in said[-2]
    n = 10 if lost is ten_files else 30
    last = nights.night()
    assert last["ok"] and last["gone"] == {"n": n, "stays": [before[0]]}
    assert nights.update().is_file() and before[0] in nights.archives()
    assert answer("") == 0 and len(asked) == 2  # asked once
    for n in range(10):  # and what goes later counts from here
        nights.upload(800 + n)
    assert nights.night()["ok"]
    for n in range(10):
        (nights.uploads / f"2026/{10 + (800 + n) % 3}/at_{800 + n:012d}").unlink()
    assert "Is the disk with" in nights.night()["error"]


def test_nine_more_are_counted_and_ten_are_not(nights: Nights) -> None:
    assert nights.night()["ok"]
    files = sorted(nights.uploads.rglob("at_*"))
    for path in files[:9]:
        path.unlink()
    assert nights.night()["gone"]["n"] == 9
    for path in files[9:18]:
        path.unlink()
    assert nights.night()["gone"]["n"] == 18  # nine more than the night before
    for path in files[18:28]:
        path.unlink()
    said = nights.night()["error"]
    assert "crewhub knows (30), 28 are not there; at the last good copy that was 18" in said


def test_a_copy_that_is_damaged_is_made_again(nights: Nights) -> None:
    def cut(archive: Path) -> None:
        archive.write_bytes(archive.read_bytes()[: archive.stat().st_size // 2])

    def no_check_file(archive: Path) -> None:
        archive.with_name(archive.name + ".sha256").unlink()

    def empty(archive: Path) -> None:
        archive.write_bytes(b"")

    assert nights.night()["ok"]
    assert nights.night()["ok"] and len(nights.archives()) == 1  # good and unchanged: no new one
    for n, damage in enumerate((cut, no_check_file, empty), start=2):
        damage(nights.backup / nights.archives()[-1])
        assert nights.night()["ok"] and len(nights.archives()) == min(n, 3)
        assert len(sb.in_archive(nights.backup / nights.archives()[-1])) == 30
        assert nights.night()["ok"] and len(nights.archives()) == min(n, 3)


def test_status_counts_them_names_the_copy_and_is_not_red(tmp_path: Path) -> None:
    home, run, lay, manifest = linux(tmp_path)
    backup = lay.xs / "backup"
    backup.mkdir(mode=0o700, exist_ok=True)
    sb.write_last(backup, {"ok": True})
    code, before = run_status(home, run, manifest)
    for gone, line in (
        ({"n": 1, "stays": ["uploads-x.tar"]}, "Uploaded files that crewhub knows and that are not there any more: 1. No new copy holds them. Kept because it still holds some of them: uploads-x.tar."),
        ({"n": 4, "stays": []}, "Uploaded files that crewhub knows and that are not there any more: 4. No new copy holds them. No older copy of the uploads holds them."),
    ):  # fmt: skip
        sb.write_last(backup, {"ok": True, "gone": gone})
        now, said = run_status(home, run, manifest)
        line = f"uploaded files that are gone: {line}"
        assert now == code and line in said and [s for s in said if s != line] == before


def test_a_second_copy_of_the_same_second_never_costs_the_first(nights: Nights) -> None:
    assert nights.night()["ok"]
    archive = nights.backup / nights.archives()[0]
    side = archive.with_name(archive.name + ".sha256")
    before = archive.read_bytes(), side.read_text()
    for name in ("new.txt", "a name with a (bracket).txt"):  # one that is good, one that is refused
        (nights.uploads / name).write_text("later")
        with pytest.raises(sb.BackupFailed, match="of this second already exists"):
            sb.make_uploads(nights.xs)  # the clock stands where it stood
        assert (archive.read_bytes(), side.read_text()) == before and not hidden(nights)
    archive.unlink()  # its check file alone holds the place as well
    with pytest.raises(sb.BackupFailed, match="of this second already exists"):
        sb.make_uploads(nights.xs)


def test_the_room_that_is_asked_for_is_that_of_the_disk_with_the_copies(
    nights: Nights, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk, asked = nights.home / "bigger-disk", []
    nights.uploads.rename(disk)
    nights.uploads.symlink_to(disk)
    (disk / "large.bin").write_bytes(b"x" * 3_000_000)
    room = SimpleNamespace(free=7_000_000)
    monkeypatch.setattr(sb.shutil, "disk_usage", lambda path: asked.append(path) or room)
    assert "not twice the uploads' size free" in nights.night()["error"]  # 2 x what is behind it
    room.free = 7_200_000
    assert nights.night()["ok"] and set(asked) == {nights.backup}


def gone_before_this_computer(nights: Nights) -> None:
    shutil.rmtree(nights.uploads)
    nights.uploads.mkdir()


def a_month_behind_a_link(nights: Nights) -> None:
    (nights.uploads / "2026/11").rename(nights.home / "elsewhere")
    (nights.uploads / "2026/11").symlink_to(nights.home / "elsewhere")


def another_disk_with_a_name_it_refuses(nights: Nights) -> None:
    nights.uploads.rename(nights.home / "disk")
    nights.uploads.symlink_to(nights.home / "disk")
    (nights.uploads / "a name with a (bracket).txt").write_text("x")


@pytest.mark.parametrize(
    ("lost", "n"),
    [
        (gone_before_this_computer, 30),
        (ten_files, 10),
        (a_month_behind_a_link, 10),
        (another_disk_with_a_name_it_refuses, 30),
    ],
)
def test_a_start_that_migrates_an_older_database_goes_on_without_the_files(
    nights: Nights,
    lost: Callable[[Nights], None],
    n: int,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backup of an older version was put back where the files are not. The start only changes the
    database, so that one is copied whole and the files that miss are said. An update refuses."""
    nights.sql("PRAGMA user_version = 1")
    release = nights.home / "release"
    migrations = release / "services/api/src/crewhub_loops/db/migrations"
    migrations.mkdir(parents=True)
    for name in ("001_first.sql", "002_more.sql"):
        (migrations / name).write_text("SELECT 1;")
    (release / "RELEASE").write_text("version=v2\ncommit=" + "a" * 40 + "\n")
    lost(nights)
    with pytest.raises(sb.BackupFailed):
        nights.update()
    capsys.readouterr()
    monkeypatch.setattr(crewhub_launch, "run_helper", in_this_process)
    proof = crewhub_launch.backup_gate(nights.xs, release, "i" * 20)
    assert proof is not None and proof.is_file()
    said = capsys.readouterr().out
    assert f"Uploaded files that crewhub knows and that are not in it: {n}." in said
    archive = nights.backup / json.loads(proof.read_text())["archive"]
    with tarfile.open(archive) as tar:
        tar.extract("crewhub.db", nights.home / "out", filter="data")
    assert len(sb.known_files(nights.home / "out/crewhub.db")) == 30
    assert not hidden(nights)
    assert not nights.night()["ok"]  # the night still says it


def test_a_start_still_refuses_when_the_database_cannot_be_copied(nights: Nights) -> None:
    nights.live.write_bytes(nights.live.read_bytes()[:5000])
    with pytest.raises((sb.BackupFailed, sqlite3.Error)):
        sb.make_archive(nights.xs, version="v2", commit="0" * 40, install_id="i", whole=False)
    assert not list(nights.backup.glob("crewhub-backup-*")) and not hidden(nights)


def test_the_whole_copy_of_an_earlier_database_stays_when_nine_of_ten_files_are_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nights = Nights(tmp_path, monkeypatch, files=10)
    assert nights.night()["ok"]
    whole = nights.archives()[0]
    for path in sorted(nights.uploads.rglob("at_*"))[:9]:
        path.unlink()
    for n in range(3):
        nights.upload(100 + n)
        assert nights.night()["gone"]["n"] == 9
    for path in nights.uploads.rglob("at_*"):
        path.unlink()
    database(nights.live, ANEW)  # somebody began anew: the database of now knows none of them
    for n in range(8):
        (nights.uploads / "new").write_bytes(b"x" * n)
        assert nights.night()["ok"]
    names = nights.archives()
    assert whole in names and len(sb.in_archive(nights.backup / whole)) == 10
    assert len(names) == 1 + 2 + 3


def left(tmp: Path, copies: list[tuple[int | None, int]], ours: str = ANEW) -> list[int]:
    """Which copies of WORK are left (0 is the oldest) after every clean-up. Each copy: how many
    files it misses (None: that is not written down) and how many it holds."""
    folder = tmp / "backup"
    folder.mkdir(mode=0o700)
    (tmp / "state").mkdir()
    (tmp / "uploads").mkdir()
    database(tmp / "state/crewhub.db", ours)
    names = [f"uploads-202601{n + 10}-023000.tar" for n in range(len(copies))]
    later = [f"uploads-202612{n + 10}-023000.tar" for n in range(3)] if ours == ANEW else []
    for name, (_, files) in zip(names + later, copies + [(0, 1)] * len(later), strict=True):
        with tarfile.open(folder / name, "w") as tar:
            for n in range(files):
                tar.addfile(tarfile.TarInfo(f"at_{n}"))
    born = dict.fromkeys(names, WORK) | dict.fromkeys(later, ANEW)
    missing = {n: m for n, (m, _) in zip(names, copies, strict=True) if m is not None}
    record = {"listing": "x", "name": (names + later)[-1], "born": born, "missing": missing}
    (folder / sb.LAST_UPLOADS).write_text(json.dumps(record))
    while sb.prune_uploads(folder):
        pass
    assert all((folder / name).is_file() for name in later)
    return [n for n, name in enumerate(names) if (folder / name).is_file()]


@pytest.mark.parametrize(
    ("copies", "stay"),
    [
        ([(0, 10), (0, 10), (9, 1)], [1, 2]),  # the newest whole one, and the newest
        ([(0, 10), (9, 1), (9, 1)], [0, 1, 2]),
        ([(0, 100), (12, 88), (100, 0), (100, 0), (100, 0)], [0, 3, 4]),
        ([(0, 5), (12, 88), (100, 0), (100, 0)], [0, 1, 2, 3]),  # few files, but whole; and most
        ([(None, 10), (9, 1), (9, 1), (9, 1)], [0, 2, 3]),  # not known: it holds the most
        ([(0, 10), (None, 1), (9, 1), (9, 1)], [0, 2, 3]),  # not known is not whole
        ([(0, 10), (0, 11), (0, 12), (0, 3)], [2, 3]),  # nothing is missing: as ever
        ([(None, 10), (None, 11), (None, 3), (None, 4)], [2, 3]),
    ],
)
def test_the_newest_copy_with_the_fewest_missing_files_stays_and_the_one_with_the_most(
    tmp_path: Path, copies: list[tuple[int | None, int]], stay: list[int]
) -> None:
    assert left(tmp_path, copies) == stay


def test_of_the_database_of_now_only_the_newest_three_stay(tmp_path: Path) -> None:
    """There each file that is gone keeps the newest copy that holds it, and nothing else does."""
    copies: list[tuple[int | None, int]] = [(0, 9), (0, 10), (9, 1), (9, 2), (9, 3), (9, 4)]
    assert left(tmp_path, copies, WORK) == [3, 4, 5]


def test_a_damaged_copy_does_not_take_the_place_of_a_whole_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, damaged = sb.in_archive, "uploads-20260111-023000.tar"

    def read(archive: Path) -> set[str]:
        if archive.name == damaged:
            raise tarfile.ReadError
        return real(archive)

    monkeypatch.setattr(sb, "in_archive", read)
    assert left(tmp_path, [(0, 10), (0, 10), (9, 1), (9, 1)]) == [0, 2, 3]


def test_an_unchanged_night_writes_down_what_an_older_copy_misses(nights: Nights) -> None:
    assert nights.night()["ok"]
    note = nights.backup / sb.LAST_UPLOADS
    record = json.loads(note.read_text())
    name = record["name"]
    assert record.pop("missing") == {name: 0}
    note.write_text(json.dumps(record))  # as an older version of this program left it
    assert nights.night()["ok"] and nights.archives() == [name]
    assert json.loads(note.read_text()) == record | {"missing": {name: 0}}


def test_the_half_copy_of_a_killed_night_goes_and_nothing_else(
    nights: Nights, monkeypatch: pytest.MonkeyPatch
) -> None:
    half, old = nights.backup / ".uploads-0123456789ab.tmp", time.time() - 2 * 3600
    others = [
        nights.backup / name
        for name in (
            ".uploads-0123456789a.tmp",  # not our name
            ".uploads-0123456789AB.tmp",
            ".uploads-0123456789ab.tmp.txt",
            "uploads-0123456789ab.tmp",
        )
    ]
    for path in (half, *others):
        path.write_bytes(b"half")
        os.utime(path, (old, old))
    fresh = nights.backup / ".uploads-00000000000a.tmp"
    fresh.write_bytes(b"half")  # written to a moment ago
    folder, link = (nights.backup / f".uploads-00000000000{n}.tmp" for n in "bc")
    folder.mkdir()
    os.utime(folder, (old, old))
    link.symlink_to(nights.live)
    os.utime(link, (old, old), follow_symlinks=False)
    twice = nights.backup / ".uploads-00000000000d.tmp"
    os.link(others[0], twice)  # the same file has another name too
    real = crewhub_backup.hold

    def not_to_lock(folder: Path, *, alone: bool = False) -> int | None:
        return None if alone else real(folder)

    monkeypatch.setattr(crewhub_backup, "hold", not_to_lock)
    assert nights.night()["ok"] and half.exists()  # perhaps another backup writes it
    monkeypatch.setattr(crewhub_backup, "hold", real)
    busy = os.open(nights.backup, os.O_RDONLY)
    fcntl.flock(busy, fcntl.LOCK_EX)
    assert crewhub_backup.run(str(nights.home)) == 0 and half.exists()  # another backup runs
    os.close(busy)
    update = os.open(nights.home / ".local/share/crewhub-loops/releases", os.O_RDONLY)

    def begins(folder: Path, *, alone: bool = False) -> int | None:
        if alone:  # an update begins right after this backup waited for the last one
            fcntl.flock(update, fcntl.LOCK_EX)
        return real(folder, alone=alone)

    monkeypatch.setattr(crewhub_backup, "hold", begins)
    assert nights.night()["ok"] and half.exists()
    os.close(update)
    monkeypatch.setattr(crewhub_backup, "hold", real)
    assert nights.night()["ok"] and not half.exists()
    assert all(os.path.lexists(p) for p in (*others, fresh, folder, link, twice))


@pytest.mark.parametrize("intake", [False, True])
def test_a_file_erased_on_purpose_is_not_missing_and_holds_no_older_copy(
    nights: Nights, intake: bool
) -> None:
    keys = sorted(p.relative_to(nights.uploads).as_posix() for p in nights.uploads.rglob("at_*"))
    if intake:
        nights.sql("CREATE TABLE p_intake_files (storage_key TEXT)")
        nights.sql("CREATE TABLE p_intake_removals (storage_key TEXT)")
        nights.sql("INSERT INTO p_intake_files SELECT storage_key FROM attachments")
        nights.sql("DELETE FROM attachments")
        (nights.uploads / "2026").rename(nights.home / "2026")
        (nights.uploads / "intake").mkdir()
        (nights.home / "2026").rename(nights.uploads / "intake/2026")
    assert nights.night()["ok"]
    before = nights.archives()[0]
    for key in keys[:12]:  # the row first, then the file, as crewhub does it
        if intake:
            nights.sql("INSERT INTO p_intake_removals VALUES (?)", key)
            nights.sql("DELETE FROM p_intake_files WHERE storage_key = ?", key)
        else:
            nights.sql("UPDATE attachments SET deleted_at = 'x' WHERE storage_key = ?", key)
        (nights.uploads / ("intake" if intake else "") / key).unlink()
    for n in range(3):
        last = nights.night()
        assert last["ok"] and last["gone"] is None
        nights.upload(100 + n)
    assert nights.night()["ok"] and before not in nights.archives()
    record = json.loads((nights.backup / sb.LAST_UPLOADS).read_text())
    assert [record["missing"][name] for name in nights.archives()] == [0, 0, 0]


@pytest.mark.parametrize("erased", [1, 50])
def test_a_file_erased_after_another_was_lost_is_in_no_copy_any_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, erased: int
) -> None:
    nights = Nights(tmp_path, monkeypatch, files=2 * erased + 5)
    keys = sorted(p.relative_to(nights.uploads).as_posix() for p in nights.uploads.rglob("at_*"))
    (nights.uploads / keys[0]).unlink()  # lost: crewhub still knows it
    assert nights.night()["gone"]["n"] == 1
    for key in keys[1 : 1 + erased]:
        nights.sql("UPDATE attachments SET deleted_at = 'x' WHERE storage_key = ?", key)
        (nights.uploads / key).unlink()
    for n in range(4):
        os.utime(nights.uploads / "2026", (n, n))  # a new copy, without a file more
        assert nights.night()["ok"]
    assert len(nights.archives()) == 3
    assert not [n for n in nights.archives() if keys[1] in sb.in_archive(nights.backup / n)]
