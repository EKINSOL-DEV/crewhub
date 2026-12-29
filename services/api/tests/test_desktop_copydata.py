"""CL-297 S9b: `copy-data`, the verified copy of the data before an update (apps/desktop/sidecar/copydata.py). A clock and the free space are injected; the
data is a handful of bytes in the test's own folder (a real SQLite file: an online backup into a tar needs one; each test stays well under 50 ms). The
real-file proof with a concurrent writer is apps/desktop/scripts/prove-copy-data.py (outside the set)."""

import errno
import importlib.util
import json
import os
import sqlite3
import stat
import sys
import tarfile
from pathlib import Path

import pytest
import service_backup

ROOT = Path(__file__).resolve().parents[3]
SIDECAR = ROOT / "apps" / "desktop" / "sidecar"


def load(name: str, path: Path):  # noqa: ANN201
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


copydata = load("copydata", SIDECAR / "copydata.py")
entry = load("desktop_entry_for_copydata", SIDECAR / "entry.py")


def checked(archive: Path, work: Path, schema: int | None = None) -> dict:
    """The Linux format's own read-back (`service_backup.verify_archive`, CL-696) says yes (it raises otherwise), with the schema
    the row expects, else the one BACKUP.json names; then the two parts are unpacked into `work` for the row's own checks. It
    stands where `mac-backup.read_copy` stood before the Mac docker road was removed (CL-672)."""
    with tarfile.open(archive) as tar:
        meta = json.loads(tar.extractfile("BACKUP.json").read())  # type: ignore[union-attr]
    service_backup.verify_archive(
        archive, work, expect_schema=meta["user_version"] if schema is None else schema
    )
    with tarfile.open(archive) as tar:
        for name in ("crewhub.db", "uploads.tar"):
            tar.extract(name, work, filter="data")
    return meta


class NoSyncSqlite:
    """The sqlite3 module with every new connection told not to wait for the disk (nothing here tests durability: each wait is 5-15 ms on this disk)."""

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(sqlite3, name)

    def connect(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        conn = sqlite3.connect(*args, **kwargs)
        conn.execute("PRAGMA synchronous = OFF")
        return conn


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "fsync", lambda _fd: None)
    monkeypatch.setattr(copydata, "sqlite3", NoSyncSqlite())


class Clock:
    def __init__(self) -> None:
        self.t = 1_760_000_000.0

    def __call__(self) -> float:
        self.t += 1.0
        return self.t


def make_data(tmp: Path, name: str = "data") -> Path:
    data = tmp / name
    (data / "state").mkdir(parents=True, mode=0o700)
    (data / "uploads" / "sub").mkdir(parents=True, mode=0o700)
    db = NoSyncSqlite().connect(data / "state" / "crewhub.db")
    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    db.executemany("INSERT INTO t (v) VALUES (?)", [("one",), ("two",)])
    db.execute("CREATE TABLE principals (id TEXT, created_at TEXT)")
    db.execute("INSERT INTO principals VALUES ('system', '2026-01-05T08:00:00.000Z')")
    db.execute("PRAGMA user_version = 7")
    db.commit()
    db.close()
    (data / "uploads" / "a.txt").write_text("alpha")
    (data / "uploads" / "sub" / "b.bin").write_bytes(b"\x00\x01\x02")
    return data


def run(data: Path, clock: Clock, **kw):  # noqa: ANN003, ANN201
    return copydata.copy_data(data, version="0.1.0", now=clock, **kw)


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_a_copy_is_made_verified_by_the_other_reader_and_touches_nothing_else(tmp_path) -> None:
    data = make_data(tmp_path)
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in data.rglob("*") if p.is_file()}
    made, gone, warning = run(data, Clock())
    assert made is not None and gone == [] and warning == "" and made.parent == data / "backup"
    assert oct((data / "backup").stat().st_mode & 0o777) == "0o700"
    assert oct(made.stat().st_mode & 0o777) == "0o600"
    ident = data / "backup" / "install-id"
    assert oct(ident.stat().st_mode & 0o777) == "0o600" and len(ident.read_text().strip()) == 32
    assert names(data / "backup") == sorted([made.name, "install-id"])  # no work folder left behind
    with tarfile.open(made) as tar:
        assert sorted(tar.getnames()) == ["BACKUP.json", "crewhub.db", "uploads.tar"]
    work = tmp_path / "check"
    work.mkdir(mode=0o700)
    meta = checked(made, work, 7)  # the Linux format's own reader accepts it, at schema 7
    assert meta["user_version"] == 7 and meta["install_id"] == ident.read_text().strip()
    copy = sqlite3.connect(work / "crewhub.db")
    assert [r[0] for r in copy.execute("SELECT v FROM t ORDER BY id")] == ["one", "two"]
    copy.close()
    with tarfile.open(work / "uploads.tar") as uploads:
        assert len(uploads.getmembers()) == 3  # a.txt, sub, sub/b.bin
    cwd = os.getcwd()
    run(data, Clock())
    assert os.getcwd() == cwd  # the work folder was only entered for the copy
    assert ident.read_text().strip() == meta["install_id"]  # never rewritten
    after = {
        p: (p.stat().st_mtime_ns, p.stat().st_size)
        for p in data.rglob("*")
        if p.is_file() and "backup" not in p.parts
    }
    assert before == after  # the database and the uploads were only read


def test_a_damaged_copy_is_refused_and_a_copy_that_does_not_verify_is_not_kept(
    tmp_path, monkeypatch
) -> None:
    data = make_data(tmp_path)
    clock = Clock()
    good, _, _ = run(data, clock)
    raw = bytearray(good.read_bytes())
    raw[raw.index(b"SQLite format 3") + 200] ^= 0xFF  # one byte of the database part
    bad = tmp_path / "bad.tar"
    bad.write_bytes(bytes(raw))
    with pytest.raises(copydata.Failure):
        copydata.verify_file(bad)
    monkeypatch.setattr(
        copydata, "read_copy", lambda *_a: (_ for _ in ()).throw(copydata.Failure("damaged"))
    )
    with pytest.raises(copydata.Failure):
        run(data, clock)  # the new copy fails its read-back
    monkeypatch.undo()
    monkeypatch.setattr(copydata, "sqlite3", NoSyncSqlite())

    def folder_fsync_fails(fd: int) -> None:  # only the FOLDER's fsync, which is after the link
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(5, "I/O error")

    monkeypatch.setattr(os, "fsync", folder_fsync_fails)
    with pytest.raises(OSError, match="I/O error"):
        run(data, clock)  # a failure AFTER the link
    assert names(data / "backup") == sorted(
        [good.name, "install-id"]
    )  # both new copies were removed again; the older one is untouched


def test_too_little_room_a_strange_or_unreadable_upload_writes_nothing(tmp_path) -> None:
    data = make_data(tmp_path)
    with pytest.raises(copydata.Failure, match="not enough room"):
        run(data, Clock(), free_bytes=lambda _p: 1)
    tree = data / "uploads" / "a-long-name-" / ("n" * 120)
    tree.mkdir(parents=True)
    (tree / "ünïcode.txt").write_bytes(b"x")  # 1 byte: its headers cost more than its payload
    (tree / "empty").write_bytes(b"")
    estimate = copydata.uploads_stats(data / "uploads")
    work = tmp_path / "w"
    work.mkdir(mode=0o700)
    work_fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    with copydata.in_folder(work_fd):
        copydata.pack_uploads(data / "uploads")
    os.close(work_fd)
    assert (
        estimate >= (work / "uploads.tar").stat().st_size
    )  # the check counts what the format writes, never less
    with pytest.raises(
        copydata.Failure, match="not enough room"
    ):  # the archive headers count: many empty entries
        copydata.disk_check(1000, 400_000 * 2048, 2 * (1000 + 400_000 * 2048) + copydata.MARGIN - 1)
    (data / "uploads" / "a-long-name-").rename(tmp_path / "gone")
    assert not (data / "backup").exists()  # refused before anything was written
    os.symlink("/etc/hostname", data / "uploads" / "link")
    with pytest.raises(copydata.Failure, match="not a plain file"):
        run(data, Clock())
    os.unlink(data / "uploads" / "link")
    (data / "uploads" / "sub").chmod(0)
    try:
        if os.access(
            data / "uploads" / "sub", os.R_OK
        ):  # running as root: the folder stays readable, nothing to prove
            pytest.skip("permissions do not apply")
        with pytest.raises(copydata.Failure, match="cannot be read"):
            run(data, Clock())  # an unreadable folder is no copy that silently lacks its files
    finally:
        (data / "uploads" / "sub").chmod(0o700)
    root = data / "uploads"
    moved = data / "uploads-real"
    root.rename(moved)
    os.symlink(moved, root)
    with pytest.raises(copydata.Failure, match="link or not a folder"):
        run(data, Clock())  # an uploads folder that is a link is not copied as empty
    assert names(data / "backup") == [
        "install-id"
    ]  # no copy, no work folder: only the id of this install


def test_the_newest_verified_copies_of_this_install_are_kept_and_nothing_else_is_removed(
    tmp_path, monkeypatch
) -> None:
    assert copydata.KEEP == 5
    data = make_data(tmp_path)
    other = make_data(tmp_path, "other")
    clock = Clock()
    folder = data / "backup"
    first, _, _ = run(data, clock, keep=2)
    foreign, _, _ = run(
        other, clock
    )  # a valid copy of ANOTHER install, put in this folder with an older name
    foreign_name = "crewhub-backup-0.1.0-20200101T000001Z.tar"
    foreign.rename(folder / foreign_name)
    (folder / "crewhub-backup-0.1.0-20200101T000000Z.tar").write_bytes(
        b"not a copy"
    )  # damaged: never counted, never removed
    (folder / "notes.txt").write_text("not ours")
    second, _, _ = run(data, clock, keep=2)
    third, gone, warning = run(data, clock, keep=2)
    assert gone == [first.name] and warning == ""  # the oldest VERIFIED copy of this install
    keepers = sorted(
        [
            second.name,
            third.name,
            foreign_name,
            "crewhub-backup-0.1.0-20200101T000000Z.tar",
            "notes.txt",
            "install-id",
        ]
    )
    assert names(folder) == keepers
    real_unlink = os.unlink

    def refuse(path, *a, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
        if kw.get("dir_fd") is not None and str(path).startswith("crewhub-backup-"):
            raise OSError(1, "not permitted")
        return real_unlink(path, *a, **kw)

    monkeypatch.setattr(os, "unlink", refuse)
    fourth, gone, warning = run(
        data, clock, keep=2
    )  # removing an older copy fails AFTER the new one verified: a warning, the copy is kept
    assert (
        fourth is not None and gone == [] and "could not be removed" in warning and fourth.exists()
    )


def test_the_mode_copies_only_into_the_apps_own_folder_and_says_so_in_words(
    tmp_path, capsys
) -> None:
    args = type("A", (), {"data_dir": str(tmp_path / "none")})()
    assert entry.mode_copy_data(args) == 0 and "nothing to copy" in capsys.readouterr().out
    assert not (tmp_path / "none").exists()  # nothing was made for it
    data = tmp_path / "mine"
    data.mkdir(mode=0o700)
    entry.claim_data_dir(data)
    args = type("A", (), {"data_dir": str(data)})()
    assert entry.mode_copy_data(args) == 0 and "no database yet" in capsys.readouterr().out
    (data / "state").mkdir(mode=0o700)
    db = NoSyncSqlite().connect(data / "state" / "crewhub.db")
    db.execute("PRAGMA user_version = 3")
    db.execute("CREATE TABLE t (x)")
    db.commit()
    db.close()
    assert (
        entry.mode_copy_data(args) == 0
        and "copy-data ok: crewhub-backup-" in capsys.readouterr().out
    )
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    (foreign / "something").write_text("x")
    with pytest.raises(SystemExit) as refused:
        entry.mode_copy_data(type("A", (), {"data_dir": str(foreign)})())
    assert refused.value.code == 6 and names(foreign) == [
        "something"
    ]  # not ours: refused, nothing written


def test_a_work_folder_or_an_install_id_that_is_a_link_is_refused_and_nothing_is_touched(
    tmp_path,
) -> None:
    data = make_data(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "crewhub.db").write_text("somebody else's file")
    (data / "backup").mkdir(mode=0o700)
    os.symlink(outside, data / "backup" / ".work")
    with pytest.raises(copydata.Failure, match="not a folder of yours"):
        run(data, Clock())
    assert (outside / "crewhub.db").read_text() == "somebody else's file" and names(outside) == [
        "crewhub.db"
    ]
    os.unlink(data / "backup" / ".work")
    os.symlink(outside / "crewhub.db", data / "backup" / "install-id")
    with pytest.raises(copydata.Failure, match="install-id"):
        run(data, Clock())  # never a silent new value
    assert (
        names(data / "backup") == ["install-id"]
        and (outside / "crewhub.db").read_text() == "somebody else's file"
    )
    os.unlink(data / "backup" / "install-id")
    made, _, _ = run(data, Clock())  # a clean start: the id is made
    ident = data / "backup" / "install-id"
    value = ident.read_text()
    os.link(
        ident, data / "backup" / ".install-id.0123456789ab"
    )  # a run killed between the link and the removal of its temporary name
    run(data, Clock())
    assert (
        ident.read_text() == value and ident.stat().st_nlink == 1
    )  # only that orphan was removed; the value was never replaced
    assert not any(n.startswith(".install-id.") for n in names(data / "backup"))
    os.link(
        ident, data / "backup" / "somebody-elses-name"
    )  # another name for the file is not ours to remove
    with pytest.raises(copydata.Failure, match="another name"):
        run(data, Clock())
    assert (
        (data / "backup" / "somebody-elses-name").exists()
        and ident.read_text() == value
        and made is not None
    )


def test_a_closed_database_is_copied_as_a_file_and_a_live_one_through_sqlite_and_nothing_new_appears_next_to_it(
    tmp_path,
) -> None:
    data = make_data(tmp_path)
    live = NoSyncSqlite().connect(data / "state" / "crewhub.db")
    live.execute("PRAGMA journal_mode = WAL")
    live.close()  # the last connection leaves a WAL-mode file with no side files, as the API does when it stops
    state = data / "state"
    before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in state.iterdir()}
    assert list(before) == ["crewhub.db"]
    clock = Clock()
    closed, _, _ = run(data, clock)
    assert {
        p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in state.iterdir()
    } == before  # no -wal, no -shm, the file untouched
    work = tmp_path / "w"
    work.mkdir(mode=0o700)
    checked(closed, work)
    rows = lambda path: [r[0] for r in sqlite3.connect(path).execute("SELECT v FROM t ORDER BY id")]  # noqa: E731
    assert rows(work / "crewhub.db") == ["one", "two"]
    # a LIVE database: a connection is open and a committed row sits in the -wal, not yet in the main file
    writer = NoSyncSqlite().connect(state / "crewhub.db")
    writer.execute("PRAGMA journal_mode = WAL")
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("INSERT INTO t (v) VALUES ('three')")
    writer.commit()
    names_now = sorted(p.name for p in state.iterdir())
    assert "crewhub.db-wal" in names_now and "crewhub.db-shm" in names_now
    try:
        live_copy, _, _ = run(data, clock)
        assert sorted(p.name for p in state.iterdir()) == names_now  # nothing NEW next to it
        work2 = tmp_path / "w2"
        work2.mkdir(mode=0o700)
        checked(live_copy, work2)
        assert rows(work2 / "crewhub.db") == [
            "one",
            "two",
            "three",
        ]  # the frame in the -wal is in the copy
    finally:
        writer.close()


def test_the_file_copy_of_a_closed_database_is_kept_only_while_nothing_moves(
    tmp_path, monkeypatch
) -> None:
    whole = (
        (8192, 111, 7),
        (8192, 111, 7),
        True,
        False,
    )  # before, after, same file, a side file appeared
    assert copydata.bracket_holds(*whole) is True
    assert (
        copydata.bracket_holds((8192, 111, 7), (8193, 111, 7), True, False) is False
    )  # the size changed while it was read
    assert (
        copydata.bracket_holds((8192, 111, 7), (8192, 112, 7), True, False) is False
    )  # the mtime changed
    assert (
        copydata.bracket_holds((8192, 111, 7), (8192, 111, 8), True, False) is False
    )  # another inode
    assert (
        copydata.bracket_holds((8192, 111, 7), (8192, 111, 7), False, False) is False
    )  # the path leads somewhere else now
    assert (
        copydata.bracket_holds((8192, 111, 7), (8192, 111, 7), True, True) is False
    )  # a -wal or -shm appeared
    # the decision on a real folder, with the existence check faked: a side file "appears" while the file is copied -> the file copy is thrown away, no half copy is left
    data = make_data(tmp_path)
    source = data / "state" / "crewhub.db"
    calls = []

    def a_side_file_appeared(path) -> bool:  # noqa: ANN001
        calls.append(path)
        return False  # asked after the copy: "is it still closed?" - no

    monkeypatch.setattr(copydata, "source_is_closed", a_side_file_appeared)
    work = tmp_path / "w"
    work.mkdir(mode=0o700)
    fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with copydata.in_folder(fd):
            assert copydata.copy_closed_database(source) is False  # thrown away, said so
            assert not (work / "crewhub.db").exists()  # no half copy is left
    finally:
        os.close(fd)
    assert len(calls) == 1
    monkeypatch.undo()
    monkeypatch.setattr(os, "fsync", lambda _fd: None)
    monkeypatch.setattr(copydata, "sqlite3", NoSyncSqlite())
    made, _, _ = run(data, Clock())  # and the whole mode still gives a complete, verified copy
    assert made is not None and copydata.verify_file(made)["schema"] == 7


def claimed_data(tmp: Path) -> Path:
    """A data folder the app owns (the marker first, as the mode requires), then the same content as make_data."""
    data = tmp / "mine"
    data.mkdir(mode=0o700)
    entry.claim_data_dir(data)
    return make_data(tmp, "mine")


# ---- S9c, the copier stops with its parent (item 3 of TASK 3) ------------------------------------------------------------------------------------------


def test_the_mode_stops_clean_when_the_pipe_to_its_parent_closes(monkeypatch) -> None:
    """Deliver EOF during the copy. The real SIGTERM handler unwinds its cleanup."""
    import signal
    from types import SimpleNamespace

    events = []
    handlers = {}
    pending = []

    def watch(*, target, daemon, name):
        assert daemon and name == "parent-pipe"
        return SimpleNamespace(start=lambda: pending.append(target))

    def eof(fd, size):
        assert fd == 0 and size > 0
        events.append("eof")
        return b""

    def blocked_copy(_data, version="", without=0):
        events.append("started")
        try:
            pending.pop()()
            pytest.fail("the copy was never stopped")
        finally:
            events.append("cleaned")

    fake = SimpleNamespace(
        copy_data=blocked_copy,
        Failure=copydata.Failure,
        NoRoom=copydata.NoRoom,
        FilesGone=copydata.FilesGone,
        NoDatabase=copydata.NoDatabase,
        KEEP=5,
    )
    signals = SimpleNamespace(
        SIGTERM=signal.SIGTERM,
        SIG_IGN=signal.SIG_IGN,
        signal=handlers.__setitem__,
        raise_signal=lambda sig: handlers[sig](sig, None),
    )
    monkeypatch.setattr(entry, "signal", signals)
    monkeypatch.setattr(entry, "threading", SimpleNamespace(Thread=watch))
    monkeypatch.setattr(entry, "os", SimpleNamespace(read=eof))
    monkeypatch.setattr(entry, "require_own_folder", lambda *a, **kw: True)
    monkeypatch.setattr(entry, "sibling", lambda _name: fake)
    with pytest.raises(SystemExit) as stopped:
        entry.mode_copy_data(SimpleNamespace(data_dir="/data", parent_pipe=True, parent_pid=0))
    assert stopped.value.code == entry.EXIT_STOPPED == 7
    assert events == ["started", "eof", "cleaned"]
    assert handlers[signal.SIGTERM] == signal.SIG_IGN


def test_without_a_pipe_or_a_parent_pid_nothing_is_read_and_no_handler_is_installed() -> None:
    import signal

    before = signal.getsignal(signal.SIGTERM)
    entry.stop_with_parent(0, False)
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_stdout_the_shell_has_closed_after_the_copy_is_kept_is_not_a_failure(
    tmp_path, monkeypatch
) -> None:
    import builtins

    data = claimed_data(tmp_path)
    real_print = builtins.print
    gone: list[int] = []

    def broken(*a, **k):  # noqa: ANN002, ANN003, ANN202
        if a and str(a[0]).startswith("copy-data ok:"):
            raise BrokenPipeError
        return real_print(*a, **k)

    monkeypatch.setattr(builtins, "print", broken)
    monkeypatch.setattr(entry, "stdout_is_gone", lambda: gone.append(1))
    args = type("A", (), {"data_dir": str(data)})()
    assert entry.mode_copy_data(args) == 0
    assert gone == [1]
    kept = [p for p in (data / "backup").iterdir() if p.name.startswith("crewhub-backup-")]
    assert len(kept) == 1
    work = tmp_path / "check-kept"
    work.mkdir(mode=0o700)
    checked(
        kept[0], work
    )  # the kept copy is a whole, readable archive (this row checked nothing before: mac-backup.py has no `verify`)


def test_the_online_backup_runs_in_steps_so_a_signal_handler_can_run_between_them(
    tmp_path, monkeypatch
) -> None:
    steps: list[int] = []
    monkeypatch.setattr(copydata, "BACKUP_PAGES", 1)
    monkeypatch.setattr(
        copydata, "_between_pages", lambda status, remaining, total: steps.append(remaining)
    )
    data = make_data(tmp_path)
    live = sqlite3.connect(
        data / "state" / "crewhub.db"
    )  # held open in WAL mode: the live road (SQLite's online backup), not the file copy
    live.execute("PRAGMA journal_mode = WAL")
    live.executemany("INSERT INTO t (v) VALUES (?)", [("x" * 200,)] * 200)  # a few pages
    live.commit()
    try:
        made, _gone, _warn = run(data, Clock())
    finally:
        live.close()
    assert made is not None and len(steps) >= 2, steps


def test_only_copy_data_takes_the_parent_arguments() -> None:
    parse = entry.parser().parse_args
    args = parse(["copy-data", "--data-dir", "x", "--parent-pipe", "--parent-pid", "5"])
    assert args.parent_pipe is True and args.parent_pid == 5
    assert parse(["copy-data", "--data-dir", "x"]).parent_pipe is False
    for mode in ("check-schema", "backup", "setup-code"):
        with pytest.raises(SystemExit):
            parse([mode, "--data-dir", "x", "--parent-pipe"])


def claimed(tmp_path: Path) -> Path:
    """The app's own folder (an empty folder is claimed first), then the data in it."""
    (tmp_path / "data").mkdir(parents=True, mode=0o700)
    entry.claim_data_dir(tmp_path / "data")
    return make_data(tmp_path)


def mode_args(data: Path, **extra: object) -> object:
    return type("A", (), {"data_dir": str(data), **extra})()


def test_if_migrating_copies_only_when_this_program_will_migrate_older_data_and_never_guesses(
    tmp_path, capsys, monkeypatch
) -> None:
    """CL-248 step 2: the app's own copy before an update. The data is at schema 7 (make_data)."""
    data = claimed(tmp_path)
    ask = mode_args(data, if_migrating=True)
    monkeypatch.setattr(entry, "highest_migration", lambda: 7)  # a plain restart: nothing pending
    assert entry.mode_copy_data(ask) == 0
    assert "not needed (schema 7 is current)" in capsys.readouterr().out
    assert not (data / "backup").exists()  # not even the folder
    monkeypatch.setattr(
        entry, "highest_migration", lambda: 5
    )  # the data is NEWER than this program
    assert entry.mode_copy_data(ask) == entry.EXIT_NEWER
    assert "NEWER" in capsys.readouterr().err and not (data / "backup").exists()
    monkeypatch.setattr(
        entry, "highest_migration", lambda: 9
    )  # a migration is pending: the copy is made first
    assert entry.mode_copy_data(ask) == 0
    assert "copy-data ok: crewhub-backup-" in capsys.readouterr().out
    (made,) = [p for p in (data / "backup").iterdir() if p.name.endswith(".tar")]
    work = tmp_path / "check"
    work.mkdir(mode=0o700)
    assert checked(made, work, 7)["user_version"] == 7  # the OLD schema is what was kept
    monkeypatch.setattr(
        entry, "highest_migration", lambda: 7
    )  # the page's own line has no flag: it copies whatever the schema says
    assert entry.mode_copy_data(mode_args(data)) == 0
    assert "copy-data ok" in capsys.readouterr().out
    broken = claimed(tmp_path / "other")  # an unreadable database is never "not needed"
    (broken / "state" / "crewhub.db").write_bytes(b"this is not a database" * 50)
    assert entry.mode_copy_data(mode_args(broken, if_migrating=True)) == entry.EXIT_UNREADABLE
    assert "no copy was kept" in capsys.readouterr().err and not (broken / "backup").exists()
    parse = entry.parser().parse_args
    assert parse(["copy-data", "--data-dir", "x", "--if-migrating"]).if_migrating is True
    assert parse(["copy-data", "--data-dir", "x"]).if_migrating is False
    with pytest.raises(SystemExit):
        parse(["check-schema", "--data-dir", "x", "--if-migrating"])


def test_a_cut_off_copy_is_cleaned_by_exact_names_a_foreign_file_stops_it_and_keys_are_never_in_a_copy(
    tmp_path,
) -> None:
    data = make_data(tmp_path)
    (data / "secrets").mkdir(
        mode=0o700
    )  # the app's own keys live in the data folder (CL-335): a copy holds the data, never them
    (data / "secrets" / "agent-boing.key").write_text("not-a-real-key")
    (data / "keys.json").write_text('{"secrets": "secrets"}')
    (data / "backup").mkdir(mode=0o700)
    work = data / "backup" / ".work"
    work.mkdir(mode=0o700)
    for left in (
        "crewhub.db",
        "uploads.tar",
        "out.tar",
        "crewhub.db-wal",
    ):  # what a quit in the middle leaves
        (work / left).write_bytes(b"half")
    made, _gone, warning = run(data, Clock())
    assert made is not None and warning == "" and not work.exists()
    with tarfile.open(made) as tar:
        assert sorted(tar.getnames()) == ["BACKUP.json", "crewhub.db", "uploads.tar"]
        inner = tar.extractfile("uploads.tar")
        assert inner is not None
        with tarfile.open(fileobj=inner) as uploads:
            assert not [n for n in uploads.getnames() if "secrets" in n or n.endswith(".key")]
    work.mkdir(mode=0o700)
    (work / "notes.txt").write_text("somebody's")
    with pytest.raises(copydata.Failure, match="not ours"):
        run(data, Clock())
    assert (work / "notes.txt").read_text() == "somebody's"  # left alone, never removed


def test_a_full_disk_has_its_own_exit_and_says_how_many_bytes_in_one_fixed_line(
    tmp_path, capsys, monkeypatch
) -> None:
    data = claimed(tmp_path)
    monkeypatch.setattr(copydata.shutil, "disk_usage", lambda _p: type("U", (), {"free": 1})())
    assert entry.mode_copy_data(mode_args(data)) == entry.EXIT_NO_ROOM
    seen = capsys.readouterr()
    assert "not enough room" in seen.err and not (data / "backup").exists()
    line = [x for x in seen.out.splitlines() if x.startswith("copy-data: no room: need ")]
    assert len(line) == 1 and line[0].split()[-2].isdigit() and line[0].endswith(" bytes")
    assert int(line[0].split()[-2]) >= copydata.MARGIN


def test_if_migrating_on_a_foreign_folder_is_refused_before_anything_is_read(tmp_path) -> None:
    foreign = tmp_path / "foreign"
    (foreign / "state").mkdir(parents=True, mode=0o700)
    (foreign / "state" / "crewhub.db").write_bytes(b"not ours")
    with pytest.raises(SystemExit) as refused:
        entry.mode_copy_data(mode_args(foreign, if_migrating=True))
    assert refused.value.code == 6 and names(foreign) == ["state"]


def test_the_if_migrating_decision_follows_no_link_opens_no_sqlite_and_creates_nothing(
    tmp_path, capsys, monkeypatch
) -> None:
    """The outside review's round 1 on S2a: the decision is the header of a file reached by the copy's own walk, so a link to an outside database is never trusted, a read creates no
    `-wal`/`-shm`, and a side file beside the database (a stale header) means COPY."""
    monkeypatch.setattr(entry, "highest_migration", lambda: 7)  # the data is at 7: current
    data = claimed(tmp_path / "a")

    def tree() -> list[tuple[str, int, int]]:
        return sorted(
            (str(p.relative_to(data)), p.stat().st_mtime_ns, p.stat().st_size)
            for p in data.rglob("*")
        )

    before = tree()
    assert entry.mode_copy_data(mode_args(data, if_migrating=True)) == 0
    assert "not needed (schema 7 is current)" in capsys.readouterr().out
    assert (
        tree() == before
    )  # not a file made, changed or listed anew (no -wal, no -shm, no backup/)
    (data / "state" / "crewhub.db-wal").write_bytes(b"")  # a side file: the header can be stale
    assert entry.mode_copy_data(mode_args(data, if_migrating=True)) == 0
    assert "copy-data ok" in capsys.readouterr().out
    elsewhere = claimed(tmp_path / "b")  # state/ is a link to a folder with a current database
    os.rename(elsewhere / "state", tmp_path / "outside-state")
    os.symlink(tmp_path / "outside-state", elsewhere / "state")
    assert entry.mode_copy_data(mode_args(elsewhere, if_migrating=True)) == entry.EXIT_UNREADABLE
    assert not (elsewhere / "backup").exists() and "no copy was kept" in capsys.readouterr().err
    linked = claimed(tmp_path / "c")  # crewhub.db is a link to a database outside
    os.rename(linked / "state" / "crewhub.db", tmp_path / "outside.db")
    os.symlink(tmp_path / "outside.db", linked / "state" / "crewhub.db")
    assert entry.mode_copy_data(mode_args(linked, if_migrating=True)) == entry.EXIT_UNREADABLE
    assert not (linked / "backup").exists() and "no copy was kept" in capsys.readouterr().err
    short = claimed(
        tmp_path / "d"
    )  # a file that is too short to hold a header is never "not needed"
    (short / "state" / "crewhub.db").write_bytes(b"SQLite format 3\x00")
    assert entry.mode_copy_data(mode_args(short, if_migrating=True)) == entry.EXIT_UNREADABLE
    assert not (short / "backup").exists()
    (tmp_path / "e" / "data").mkdir(
        parents=True, mode=0o700
    )  # no state/ yet: no database, so nothing to decide
    assert copydata.stored_schema(tmp_path / "e" / "data") is None


def test_no_database_is_nothing_to_copy_only_on_a_truly_fresh_folder(tmp_path) -> None:
    """CL-430 (the outside review, S2a round 2): data that lost its database (uploads, a renamed file, an orphan -wal) is a failure, never a success that made no copy."""
    fresh = tmp_path / "fresh" / "data"
    (fresh / "state").mkdir(parents=True, mode=0o700)  # an empty state/ and no uploads/ at all
    (fresh / "uploads").mkdir(mode=0o700)  # an empty uploads/ is still fresh
    assert copydata.stored_schema(fresh) is None
    assert copydata.copy_data(fresh, version="0.1.0") == (None, [], "")
    cases = {
        "uploads": lambda d: (d / "uploads" / "a.txt").write_text("x"),
        "renamed": lambda d: (d / "state" / "crewhub.db.bak").write_bytes(b"x"),
        "orphan-wal": lambda d: (d / "state" / "crewhub.db-wal").write_bytes(b""),
    }
    for name, spoil in cases.items():
        data = tmp_path / name / "data"
        (data / "state").mkdir(parents=True, mode=0o700)
        (data / "uploads").mkdir(mode=0o700)
        spoil(data)
        with pytest.raises(copydata.Failure, match="holds data"):
            copydata.copy_data(data, version="0.1.0")
        with pytest.raises(copydata.Failure, match="holds data"):
            copydata.stored_schema(data)
        assert not (data / "backup").exists(), name  # nothing was made


def test_a_lone_wal_does_not_make_the_space_check_open_sqlite_and_leave_a_shm(tmp_path) -> None:
    data = make_data(tmp_path)
    wal = data / "state" / "crewhub.db-wal"
    wal.write_bytes(b"\x00" * 4096)  # a crash left ONE side file
    assert not (data / "state" / "crewhub.db-shm").exists()
    with pytest.raises(copydata.NoRoom):
        run(data, Clock(), free_bytes=lambda _p: 1)
    assert not (
        data / "state" / "crewhub.db-shm"
    ).exists()  # the refusal wrote nothing beside the database
    db = data / "state" / "crewhub.db"
    assert (
        copydata.database_size(db) == db.stat().st_size + 4096
    )  # an upper bound from file sizes alone


def test_a_disk_that_fills_while_the_copy_is_written_is_the_same_exit_with_the_same_line(
    tmp_path, capsys, monkeypatch
) -> None:
    data = claimed(tmp_path)

    def full_tar(_uploads: Path) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(copydata, "pack_uploads", full_tar)
    assert entry.mode_copy_data(mode_args(data)) == entry.EXIT_NO_ROOM
    seen = capsys.readouterr()
    assert "disk filled up" in seen.err and not (data / "backup" / ".work").exists()
    line = [x for x in seen.out.splitlines() if x.startswith("copy-data: no room: need ")]
    assert len(line) == 1 and line[0].split()[-2].isdigit() and int(line[0].split()[-2]) > 0
    assert [p for p in (data / "backup").iterdir() if p.name.endswith(".tar")] == []  # no half copy
    assert copydata.is_disk_full(sqlite3.OperationalError("database or disk is full"))
    assert copydata.is_disk_full(OSError(errno.EDQUOT, "quota")) and not copydata.is_disk_full(
        OSError(errno.EACCES, "no")
    )


def test_a_full_disk_on_the_inner_roads_is_the_same_exit_8_and_leaves_no_half_copy(
    tmp_path, capsys, monkeypatch
) -> None:
    """CL-430 (the outside review light on #807): the tar and the work folder wrap OS errors into a Failure; the original full-disk error must still give exit 8 with the line."""
    data = claimed(tmp_path)

    def full(*_a: object, **_k: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:  # road 1: writing a file into the uploads tar
        patch.setattr(tarfile.TarFile, "add", full)
        assert entry.mode_copy_data(mode_args(data)) == entry.EXIT_NO_ROOM
    seen = capsys.readouterr()
    assert "no room: need" in seen.out and "disk filled up" in seen.err
    assert not [p for p in (data / "backup").iterdir() if p.name.endswith(".tar")]
    real_mkdir = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):  # noqa: ANN001, ANN202
        if path == ".work":  # road 2: making the work folder
            raise OSError(errno.EDQUOT, "Disk quota exceeded")
        return real_mkdir(path, mode, dir_fd=dir_fd)

    other = claimed(tmp_path / "second")
    with monkeypatch.context() as patch:
        patch.setattr(os, "mkdir", mkdir)
        assert entry.mode_copy_data(mode_args(other)) == entry.EXIT_NO_ROOM
    seen = capsys.readouterr()
    assert "no room: need" in seen.out
    assert not [p for p in (other / "backup").iterdir() if p.name.endswith(".tar")]
    # anything that is not a full disk stays a plain failure (exit 4)
    with monkeypatch.context() as patch:
        patch.setattr(
            tarfile.TarFile,
            "add",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError(errno.EACCES, "no")),
        )
        assert entry.mode_copy_data(mode_args(data)) == entry.EXIT_UNREADABLE
    assert "no room" not in capsys.readouterr().out


def test_a_killed_copys_leftover_work_is_cleared_before_the_space_check(tmp_path) -> None:
    """CL-248 step 2b (the outside review): a big leftover in backup/.work must not make the space check say "no room" for a copy that would fit once it is gone."""
    data = make_data(tmp_path)
    (data / "backup").mkdir(mode=0o700)
    work = data / "backup" / ".work"
    work.mkdir(mode=0o700)
    (work / "out.tar").write_bytes(
        b"half"
    )  # stands for a big leftover: the injected free space below counts it
    free = lambda _p: 1 if (work / "out.tar").exists() else 10**12  # noqa: E731
    made, _gone, _warning = run(data, Clock(), free_bytes=free)
    assert made is not None and made.exists() and not work.exists()
    (data / "backup" / ".work").mkdir(
        mode=0o700
    )  # a name this program did not make still stops it, and is left alone
    (data / "backup" / ".work" / "notes.txt").write_text("somebody's")
    with pytest.raises(copydata.Failure, match="not ours"):
        run(data, Clock(), free_bytes=lambda _p: 10**12)
    assert (data / "backup" / ".work" / "notes.txt").read_text() == "somebody's"
    fresh = make_data(
        tmp_path / "other"
    )  # no backup/ at all: nothing is made by the clearing (the copy makes its own)
    copydata.clear_old_work(fresh)
    assert not (fresh / "backup").exists()


def test_the_newest_copy_of_each_schema_is_kept_outside_the_count_of_five(tmp_path) -> None:
    """CL-434: a crash loop after a migration makes one copy per start at the NEW schema; the last copy made BEFORE the migration must never be pushed out by them."""
    data = make_data(tmp_path)
    clock = Clock()

    def set_schema(version: int) -> None:
        conn = sqlite3.connect(data / "state" / "crewhub.db")
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
        conn.close()

    set_schema(5)
    old5, *_ = run(data, clock)
    set_schema(6)
    old6, *_ = run(data, clock)
    set_schema(
        7
    )  # the migration happened; then six starts that each copy (a WAL side file means copy)
    made = [run(data, clock)[0] for _ in range(6)]
    left = sorted(p.name for p in (data / "backup").iterdir() if p.name.endswith(".tar"))
    assert left == sorted([old5.name, old6.name] + [m.name for m in made[1:]])
    assert made[0].name not in left  # the count of 5 still bounds the copies of the current schema
    schemas = {copydata.verify_file(data / "backup" / n)["meta"]["user_version"] for n in left}
    assert schemas == {5, 6, 7}


def know_files(data: Path, *keys: str) -> None:
    """The database knows these uploaded files, and they are there."""
    db = NoSyncSqlite().connect(data / "state" / "crewhub.db")
    db.execute("CREATE TABLE IF NOT EXISTS attachments (storage_key TEXT, deleted_at TEXT)")
    db.executemany("INSERT INTO attachments VALUES (?, NULL)", [(key,) for key in keys])
    db.commit()
    db.close()
    for key in keys:
        (data / "uploads" / key).parent.mkdir(parents=True, exist_ok=True)
        (data / "uploads" / key).write_text(key)


def tars(data: Path) -> list[str]:
    return [n for n in names(data / "backup") if n.endswith(".tar")]


def test_a_copy_without_its_uploaded_files_never_takes_the_place_of_a_whole_one(tmp_path) -> None:
    data, clock = make_data(tmp_path), Clock()
    know_files(data, "ab/one", "ab/two")
    whole = [run(data, clock, keep=2)[0].name for _ in range(2)]
    (data / "uploads").rename(tmp_path / "away")
    bare = [run(data, clock, keep=2, without=2)[0].name for _ in range(3)]
    assert tars(data) == sorted(whole + bare[1:])  # each kind has its own newest two
    (tmp_path / "away").rename(data / "uploads")
    whole.append(run(data, clock, keep=2)[0].name)
    assert tars(data) == sorted(whole[1:] + bare[1:])


def test_copies_that_were_there_before_are_told_apart_by_what_is_in_them(tmp_path) -> None:
    data, clock = make_data(tmp_path), Clock()
    know_files(data, *(f"f{n}" for n in range(12)))
    old = [run(data, clock, keep=99)[0].name]
    (data / "uploads" / "f0").unlink()
    old.append(run(data, clock, keep=99)[0].name)  # one of many is gone: an ordinary copy
    (data / "uploads").rename(tmp_path / "away")
    bare = [run(data, clock, keep=99, without=12)[0].name for _ in range(3)]
    (tmp_path / "away").rename(data / "uploads")
    aside = data / "uploads" / ".aside" / "2026-12-26"
    aside.mkdir(parents=True)
    (data / "uploads" / "f1").rename(aside / "f1")  # crewhub puts it back itself: it is there
    new = run(data, clock, keep=2)[0].name
    assert tars(data) == sorted([*old, new, *bare[1:]])  # old[0]: the last with all of them


@pytest.fixture
def forty(tmp_path, monkeypatch, capsys):  # noqa: ANN001, ANN201
    """An app whose folder with 40 uploaded files is away, and `start(schema)`: (exit code, what it says)."""
    data = claimed(tmp_path)
    know_files(data, *(f"f{n:02}" for n in range(40)))
    (data / "uploads").rename(tmp_path / "away")
    (data / "uploads").mkdir(mode=0o700)

    def start(schema: int, **extra: object) -> tuple[int, str]:
        monkeypatch.setattr(entry, "highest_migration", lambda: schema)
        code = entry.mode_copy_data(mode_args(data, if_migrating=True, **extra))
        return code, capsys.readouterr().out.strip()

    return data, tmp_path / "away", start


def test_an_update_without_the_uploaded_files_stops_until_a_person_says_so(forty) -> None:  # noqa: ANN001
    data, _away, start = forty
    page = (9, "copy-data: files gone: 40 of 40")
    assert start(8) == page and start(8) == page  # opened again: it looks again
    assert tars(data) == []
    assert start(8, without_files=39) == page  # a yes for fewer is no yes for these
    assert start(8, without_files=40)[0] == 0 and len(tars(data)) == 1


def test_the_yes_holds_for_those_files_at_the_next_update_and_not_for_one_more(forty) -> None:  # noqa: ANN001
    data, _away, start = forty
    assert start(8, without_files=40)[0] == 0
    assert start(9)[0] == 0  # the next update: the same 40
    know_files(data, "new")
    assert start(10)[0] == 0
    (data / "uploads" / "new").unlink()
    assert start(11) == (9, "copy-data: files gone: 41 of 41")


@pytest.mark.parametrize("seen_at", ["an update", "an ordinary start"])
def test_files_that_came_back_and_go_once_more_are_asked_again(forty, seen_at: str) -> None:  # noqa: ANN001
    data, away, start = forty
    assert start(8, without_files=40)[0] == 0
    (data / "uploads").rename(away.with_name("empty"))
    away.rename(data / "uploads")
    assert start(8 if seen_at == "an update" else 7)[0] == 0
    (data / "uploads").rename(away)
    (data / "uploads").mkdir(mode=0o700)
    assert start(9) == (9, "copy-data: files gone: 40 of 40")


def lose(data: Path, *numbers: int) -> None:
    for n in numbers:
        (data / "uploads" / f"f{n:02}").unlink()


def test_the_last_copy_with_most_of_the_files_stays_after_a_second_yes(tmp_path) -> None:
    data, clock = make_data(tmp_path), Clock()
    know_files(data, *(f"f{n:02}" for n in range(100)))
    whole = run(data, clock, keep=2)[0].name
    lose(data, *range(12))
    most = [run(data, clock, keep=2, without=12)[0].name for _ in range(2)]
    lose(data, *range(12, 100))
    empty = [run(data, clock, keep=2, without=100)[0].name for _ in range(4)]
    assert tars(data) == sorted([whole, most[1], *empty[2:]])


def test_the_whole_copy_stays_when_nine_of_ten_files_are_gone(tmp_path) -> None:
    data, clock = make_data(tmp_path), Clock()
    know_files(data, *(f"f{n:02}" for n in range(10)))
    whole = [run(data, clock, keep=2)[0].name for _ in range(2)]
    lose(data, *range(9))
    after = [run(data, clock, keep=2)[0].name for _ in range(4)]
    assert tars(data) == sorted([whole[1], *after[2:]])


@pytest.mark.parametrize("known, lost_first, early", [(10, 1, 0), (100, 12, 5)])
def test_an_early_copy_of_few_files_does_not_take_the_place_of_the_one_with_most(
    tmp_path, known: int, lost_first: int, early: int
) -> None:
    """The early one misses fewer, or as good as none, only because there were few files then."""
    data, clock = make_data(tmp_path), Clock()
    know_files(data, *(f"f{n:02}" for n in range(early)))
    lose(data, *range(early))
    first = run(data, clock, keep=2, without=early)[0].name
    know_files(data, *(f"f{n:02}" for n in range(early, known)))
    for n in range(early):
        (data / "uploads" / f"f{n:02}").write_text("back")
    lose(data, *range(lost_first))
    most = [run(data, clock, keep=2, without=lost_first)[0].name for _ in range(3)]
    lose(data, *range(lost_first, known - 1))
    bare = [run(data, clock, keep=2, without=known)[0].name for _ in range(4)]
    assert most[2] in tars(data) and most[1] not in tars(data)
    assert tars(data) == sorted([first, most[2], *bare[2:]])


def test_a_copy_whose_missing_files_cannot_be_counted_takes_no_place_and_loses_none(
    tmp_path, monkeypatch
) -> None:
    data, clock = make_data(tmp_path), Clock()
    know_files(data, *(f"f{n:02}" for n in range(10)))
    whole = run(data, clock, keep=2)[0].name
    real, told = copydata.files_in_copy, {"unknown": False}
    lose(data, 0)
    one_gone = run(data, clock, keep=2)[0].name
    # the two older ones can be counted, every later one cannot
    monkeypatch.setattr(
        copydata, "files_in_copy", lambda: (None, False) if told["unknown"] else real()
    )
    told["unknown"] = True
    unknown = run(data, clock, keep=9)[0].name
    first = copydata._schema_of_mine

    def by_name(fd, name, work, install):  # noqa: ANN001, ANN202
        told["unknown"] = name > one_gone
        return first(fd, name, work, install)

    monkeypatch.setattr(copydata, "_schema_of_mine", by_name)
    last = run(data, clock, keep=2)[0].name
    assert tars(data) == sorted([whole, unknown, last])  # not one_gone: the newest two, as before


@pytest.mark.parametrize("files", [0, 12])
def test_with_all_files_there_no_copy_more_stays(tmp_path, files: int) -> None:
    data, clock = make_data(tmp_path), Clock()
    know_files(data, *(f"f{n:02}" for n in range(files)))
    made = [run(data, clock, keep=2)[0].name for _ in range(4)]
    assert tars(data) == made[2:]


def test_a_lost_database_beside_uploaded_files_is_said_as_such(tmp_path, capsys) -> None:
    data = claimed(tmp_path)
    (data / "state" / "crewhub.db").unlink()
    assert entry.mode_copy_data(mode_args(data, if_migrating=True)) == 10
    assert capsys.readouterr().out == "copy-data: no database\n"


def test_a_few_missing_files_stop_nobody_and_are_said(tmp_path) -> None:
    data = make_data(tmp_path)
    know_files(data, *(f"f{n:02}" for n in range(40)))
    for n in range(9):
        (data / "uploads" / f"f{n:02}").unlink()
    assert run(data, Clock())[2] == (
        "9 of the 40 uploaded files that the database knows are not there any more, "
        "so they are not in this copy"
    )
    (data / "uploads" / "f09").unlink()
    with pytest.raises(copydata.FilesGone):
        run(data, Clock())


def test_the_shells_list_of_work_names_is_copy_datas_own_list() -> None:
    """CL-434 part 4: `updateflow.rs` WORK_NAMES mirrors `copydata.WORK_NAMES` by hand; a drift could leave or remove the wrong files, so the two are compared as text."""
    import re

    rust = (ROOT / "apps" / "desktop" / "src-tauri" / "src" / "updateflow.rs").read_text()
    found = re.search(r"const WORK_NAMES: \[&str; (\d+)\] = \[([^\]]*)\];", rust)
    assert found, "updateflow.rs has no WORK_NAMES constant"
    names = re.findall(r'"([^"]+)"', found.group(2))
    assert int(found.group(1)) == len(names)
    assert sorted(names) == sorted(copydata.WORK_NAMES)
