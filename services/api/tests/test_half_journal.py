"""CL-962: a `-journal` that a cut-off start left, beside the database it is of and beside another."""

import os
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest

from crewhub_loops import begin_anew, has_run, owner_lock, serve
from crewhub_loops.api.main import build_state
from crewhub_loops.auth.cli_common import open_db
from crewhub_loops.settings import Settings
from test_never_an_empty_database import _serve, journal, place  # noqa: F401


def _rows(database: Path) -> dict[str, list[tuple[object, ...]]]:
    conn = sqlite3.connect(f"file:{database}?mode=ro&immutable=1", uri=True)
    names = [n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    out = {n: conn.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}
    conn.close()
    return out


def _all(folder: Path) -> dict[str, bytes]:
    names = (p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(".owner"))
    return {str(p.relative_to(folder)): p.read_bytes() for p in names}


@pytest.fixture(scope="module")
def kept() -> list[bytes]:
    """The two copies, once made. They are bytes: a test writes files of its own from them."""
    return []


@pytest.fixture
def copies(place: Settings, kept: list[bytes]) -> tuple[bytes, bytes]:  # noqa: F811
    """Two copies of one database, as crewhub makes them. In the second there is more work.
    The first test that asks makes them in its own folder and leaves that empty."""
    if not kept:
        kept.extend(_two_copies(place))
    return kept[0], kept[1]


def _two_copies(place: Settings) -> list[bytes]:  # noqa: F811
    path, out = place.db_path, []
    build_state(place).db.close()
    for n in range(2):
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS work (words TEXT)")
            conn.executemany(
                "INSERT INTO work VALUES (?)", [(f"{n} {i} " * 40,) for i in range(60)]
            )
        conn.execute("VACUUM INTO ?", (str(copy := path.with_name("copy")),))
        conn.close()
        out.append(copy.read_bytes())
        copy.unlink()
    for left in path.parent.iterdir():
        left.unlink()
    return out


def _half_way(copy: bytes) -> bytes:
    """The first page as the change to the WAL mode writes it."""
    page = bytearray(copy)
    page[18:20], page[24:28] = b"\2\2", (int.from_bytes(copy[24:28], "big") + 1).to_bytes(4, "big")
    return bytes(page)


def _put(settings: Settings, database: bytes, of: bytes) -> None:
    settings.db_path.write_bytes(database)
    settings.db_path.with_name("crewhub.db-journal").write_bytes(journal(of))


LINKED = ("a file", "a link to a file", "a hard link", "a folder above it that is a link")


def _link(settings: Settings, how: str, database: bytes, of: bytes) -> str:
    """Put it there by this road. The name that SQLite gives the journal."""
    if how == "a folder above it that is a link":
        (disk := settings.state_dir.with_name("disk")).mkdir()
        settings.state_dir.rename(disk / "state")
        (above := settings.state_dir.with_name("above")).symlink_to(disk)
        settings.state_dir, settings.db_path = above / "state", above / "state/crewhub.db"
    if how == "a link to a file":  # under another name: SQLite puts the journal beside the file
        real = settings.uploads_dir / "work.db"
        real.write_bytes(database)
        settings.db_path.symlink_to(real)
        real.with_name("work.db-journal").write_bytes(journal(of))
        return "work.db"
    _put(settings, database, of)
    if how == "a hard link":
        (settings.uploads_dir / "work.db").hardlink_to(settings.db_path)
    return "crewhub.db"


@pytest.mark.parametrize("linked", LINKED)
@pytest.mark.parametrize("written", ["the page was written", "it was not yet"])
def test_its_own_journal_is_taken_back_and_nothing_is_lost(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    written: str,
    linked: str,
) -> None:
    copy = copies[1]
    name = _link(place, linked, copy, copy)
    want = _rows(place.db_path)
    place.db_path.write_bytes(_half_way(copy) if written == "the page was written" else copy)
    _serve(place, monkeypatch, "--migrate-only")
    assert _rows(place.db_path) == want
    assert not list(place.state_dir.parent.rglob("*half-journal-*"))
    assert not place.db_path.resolve().with_name(f"{name}-journal").exists()


FOREIGN = {  # what stands there, and of what the journal is
    "of a smaller copy": (1, 0),
    "of a larger copy": (0, 1),
    "of a first start": (1, None),
}


@pytest.mark.parametrize("of", FOREIGN)
@pytest.mark.parametrize("linked", LINKED)
@pytest.mark.parametrize("road", ["a start", "a command"])
def test_a_journal_of_another_database_is_never_taken_back(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    road: str,
    linked: str,
    of: str,
) -> None:
    there, its = FOREIGN[of]
    name = _link(place, linked, copies[there], b"" if its is None else copies[its])
    folder = place.state_dir.parent
    rows, before = _rows(place.db_path), _all(folder)
    with pytest.raises(SystemExit) as stopped:
        if road == "a start":
            _serve(place, monkeypatch, "--migrate-only")
        else:
            open_db(place)
    assert stopped.value.code != 0
    assert _rows(place.db_path) == rows
    assert _all(folder) == before
    if road == "a start":
        assert stopped.value.code == serve.EXIT_REFUSED
        assert f"{name}-journal lies beside" in caplog.text
        assert "Nothing was changed" in caplog.text


@pytest.mark.parametrize("fault", ["no room for a copy", "the copy is not the same"])
def test_without_a_good_copy_aside_nothing_is_touched(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
) -> None:
    from crewhub_loops import half_journal  # noqa: PLC0415 - not there before the change

    def copyfile(source: Path, target: Path) -> None:
        if fault == "no room for a copy":
            raise OSError(28, os.strerror(28))
        target.write_bytes(source.read_bytes()[:-1])

    _put(place, _half_way(copies[0]), copies[0])
    before = _all(place.state_dir)
    monkeypatch.setattr(half_journal.shutil, "copyfile", copyfile)
    with pytest.raises(SystemExit) as stopped:
        _serve(place, monkeypatch, "--migrate-only")
    assert stopped.value.code == serve.EXIT_REFUSED and "makes a copy of it" in caplog.text
    assert _all(place.state_dir) == before


@pytest.mark.parametrize("linked", LINKED)
def test_when_the_real_one_comes_out_other_than_its_copy_both_are_put_back(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    linked: str,
) -> None:
    from crewhub_loops import half_journal  # noqa: PLC0415 - not there before the change

    _link(place, linked, _half_way(copies[0]), copies[0])
    before, said = _all(place.state_dir.parent), iter((True, False))
    monkeypatch.setattr(half_journal, "_same", lambda *_: next(said))
    with pytest.raises(SystemExit) as stopped:
        _serve(place, monkeypatch, "--migrate-only")
    assert stopped.value.code == serve.EXIT_REFUSED
    assert _all(place.state_dir.parent) == before


def test_a_journal_that_may_not_be_read_gives_the_sentence(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from crewhub_loops import half_journal  # noqa: PLC0415 - not there before the change

    _put(place, copies[0], copies[0])
    before = _all(place.state_dir)
    held = half_journal.journal_of(place.db_path)
    monkeypatch.setattr(half_journal, "is_half", lambda _path: True)
    held.chmod(0)
    with pytest.raises(SystemExit) as stopped:
        _serve(place, monkeypatch, "--migrate-only")
    held.chmod(0o600)
    assert stopped.value.code == serve.EXIT_REFUSED and "read or write there" in caplog.text
    assert _all(place.state_dir) == before


def test_what_cannot_be_put_back_stays_and_is_named(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from crewhub_loops import half_journal  # noqa: PLC0415 - not there before the change

    copy = half_journal.shutil.copyfile

    def copyfile(source: Path, target: Path) -> None:
        if target == place.db_path:  # the journal is back already
            raise OSError(5, os.strerror(5))
        copy(source, target)

    _put(place, _half_way(copies[0]), copies[0])
    before, said = _all(place.state_dir), iter((True, False))
    monkeypatch.setattr(half_journal, "_same", lambda *_: next(said))
    monkeypatch.setattr(half_journal.shutil, "copyfile", copyfile)
    with pytest.raises(SystemExit) as stopped:
        _serve(place, monkeypatch, "--migrate-only")
    assert stopped.value.code == serve.EXIT_REFUSED
    (kept,) = place.state_dir.glob("half-journal-kept-*")
    assert _all(kept / "aside") == before and str(kept / "aside") in caplog.text


def test_a_folder_that_a_killed_start_left_is_named(
    place: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    build_state(place).db.close()
    left = [place.state_dir / name for name in (".half-journal-a", "half-journal-kept-b")]
    for folder in left:
        folder.mkdir()
    _serve(place, monkeypatch, "--migrate-only")
    assert all(str(folder) in caplog.text and folder.is_dir() for folder in left)


class Cut(BaseException):
    """The power goes away here."""


def _cut(settings: Settings, monkeypatch: pytest.MonkeyPatch, at: str) -> None:
    """A start that ends there. What was renamed and is not on the disk yet has its old name again,
    as after a power cut. From the first moment that the database is touched it can be damaged."""
    from crewhub_loops import half_journal  # noqa: PLC0415 - not there before the change

    here, waiting = settings.state_dir, {}
    rename, to_disk, change = Path.rename, half_journal._to_disk, half_journal._open_and_close

    def power_cut() -> None:
        for new, old in waiting.items():
            rename(new, old)
        raise Cut

    def renamed(old: Path, new: Path) -> Path:
        waiting[Path(new)] = old
        return rename(old, new)

    def on_the_disk(path: Path) -> None:
        if path == here and waiting and at == "before the name is on the disk":
            power_cut()
        to_disk(path)
        if path == here:
            waiting.clear()

    def changed(database: Path) -> None:
        if database.parent == here:
            database.write_bytes(b"damaged")
            power_cut()
        change(database)

    with monkeypatch.context() as cut:
        cut.setattr(Path, "rename", renamed)
        cut.setattr(half_journal, "_to_disk", on_the_disk)
        cut.setattr(half_journal, "_open_and_close", changed)
        cut.setattr(half_journal.shutil, "rmtree", lambda *_a, **_k: None)  # nobody tidies up
        with pytest.raises(Cut):
            _serve(settings, cut, "--migrate-only")


def test_cut_off_when_the_database_is_touched_the_only_good_copy_stays(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _put(place, _half_way(copies[0]), copies[0])
    before = _all(place.state_dir)
    _cut(place, monkeypatch, "when the database is touched")
    assert place.db_path.read_bytes() == b"damaged"
    with pytest.raises(SystemExit):
        _serve(place, monkeypatch, "--migrate-only")
    (kept,) = place.state_dir.glob("*half-journal-*")
    assert _all(kept / "aside") == before
    assert kept.name.startswith("half-journal-kept-") and str(kept / "aside") in caplog.text


def test_cut_off_before_that_the_next_start_takes_the_folder_away(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _put(place, _half_way(copies[0]), copies[0])
    want, before = _rows(place.db_path), _all(place.state_dir)
    _cut(place, monkeypatch, "before the name is on the disk")
    (left,) = place.state_dir.glob("*half-journal-*")
    assert left.name.startswith(".half-journal-")
    assert {n: b for n, b in _all(place.state_dir).items() if "half" not in n} == before
    _serve(place, monkeypatch, "--migrate-only")
    assert _rows(place.db_path) == want
    assert not list(place.state_dir.glob("*half-journal-*"))


def _gone(settings: Settings) -> None:
    settings.db_path.unlink()
    settings.db_path.with_name("crewhub.db-journal").unlink()


def _damaged(settings: Settings) -> None:
    with open(settings.db_path, "r+b") as handle:
        handle.seek(3 * 4096)
        handle.write(b"damaged")


def _begun_anew(settings: Settings) -> None:
    _gone(settings)
    has_run.write_note(settings.has_run_file, has_run.Note(str(settings.db_path), "2026-01-01"))
    assert begin_anew.begin_anew(settings, lambda _q: begin_anew.WORDS, lambda _line: None)


NEEDED: dict[str, Callable[[Settings], None]] = {
    "the database is damaged": _damaged,
    "its journal is gone": lambda s: s.db_path.with_name("crewhub.db-journal").unlink(),
    "the database is gone, and there is no note": _gone,
    "the database is gone, and it was begun anew": _begun_anew,
}


@pytest.mark.parametrize("what", ["an older copy is written over it", *NEEDED])
def test_a_copy_of_what_does_not_stand_there_any_more_stays_and_is_named(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    what: str,
) -> None:
    _put(place, _half_way(copies[1]), copies[1])
    before = _all(place.state_dir)
    _cut(place, monkeypatch, "before the name is on the disk")
    (left,) = place.state_dir.glob(".half-journal-*")
    if what in NEEDED:
        NEEDED[what](place)
    else:
        _put(place, copies[0], copies[0])
    caplog.clear()
    with suppress(SystemExit):  # it may start or not: the copy stays
        _serve(place, monkeypatch, "--migrate-only")
    assert _all(left / "aside") == before
    if "is gone, and there is no note" not in what:  # that start may stop before it looks here
        assert str(left) in caplog.text


@pytest.mark.parametrize("cut", ["before a copy", "in the first", "between the two", "in the last"])
def test_a_copy_that_was_cut_off_halfway_goes(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    cut: str,
) -> None:
    _put(place, _half_way(copies[0]), copies[0])
    want, before = _rows(place.db_path), _all(place.state_dir)
    (left := place.state_dir / ".half-journal-abcd1234").mkdir()
    if cut != "before a copy":
        (left / "aside").mkdir()
        half = "crewhub.db-journal" if cut == "in the last" else "crewhub.db"
        for name in ("crewhub.db", half) if cut == "in the last" else (half,):
            whole = cut == "between the two" or name != half
            (left / "aside" / name).write_bytes(before[name][: None if whole else 1000])
    _serve(place, monkeypatch, "--migrate-only")
    assert _rows(place.db_path) == want and not left.exists()


@pytest.mark.parametrize("why", ["it cannot be read", "only the trial is there", "it holds more"])
def test_a_folder_that_cannot_be_compared_stays_and_is_named(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    why: str,
) -> None:
    from crewhub_loops import half_journal  # noqa: PLC0415 - not there before the change

    _put(place, _half_way(copies[0]), copies[0])
    left = place.state_dir / ".half-journal-abcd1234"
    inside = left / ("trial" if why == "only the trial is there" else "aside")
    inside.mkdir(parents=True)
    (inside / "crewhub.db").write_bytes(place.db_path.read_bytes())
    if why == "it holds more":
        (left / "words").write_text("work")
    if why == "it cannot be read":

        def broken(*_a: object) -> bool:
            raise OSError(5, os.strerror(5))

        monkeypatch.setattr(half_journal, "_begins_with", broken, raising=False)
    _serve(place, monkeypatch, "--migrate-only")
    assert (inside / "crewhub.db").exists() and str(left) in caplog.text


NOT_OURS = (
    "half-journal-kept-abcd1234",
    ".half-journal-abcd123",
    ".half-journal-abcd12345",
    ".half-journal-ABCD1234",
    ".half-journal-abcd1234.old",
    "x.half-journal-abcd1234",
)


def test_only_a_real_folder_with_exactly_that_name_is_taken_away(
    place: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build_state(place).db.close()
    work = place.uploads_dir / "work"
    stay = [work, *(place.state_dir / name for name in NOT_OURS)]
    for folder in (*stay, ours := place.state_dir / ".half-journal-abcd_123"):
        folder.mkdir()
        (folder / "words").write_text("work")
    (ours / "words").unlink()
    (link := place.state_dir / ".half-journal-link1234").symlink_to(work)
    (file := place.state_dir / ".half-journal-file1234").write_text("work")
    _serve(place, monkeypatch, "--migrate-only")
    assert not ours.exists()
    assert link.is_symlink() and file.read_text() == "work"
    assert all((folder / "words").read_text() == "work" for folder in stay)


@pytest.mark.parametrize("why", ["another disk", "outside the lock", "somebody has the lock"])
def test_a_folder_that_is_not_surely_ours_stays(
    place: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    build_state(place).db.close()
    folder = place.state_dir
    if why == "outside the lock":  # another crewhub can be at work there
        folder = place.uploads_dir
        place.db_path.rename(folder / "work.db")
        place.db_path.symlink_to(folder / "work.db")
    (left := folder / ".half-journal-abcd1234").mkdir()
    if why == "another disk":
        lstat = Path.lstat

        def elsewhere(path: Path) -> os.stat_result:
            seen = list(lstat(path))
            seen[2] += path == left  # st_dev
            return os.stat_result(seen)

        monkeypatch.setattr(Path, "lstat", elsewhere)
    if why == "somebody has the lock":
        held = owner_lock.take_for(place)
        with pytest.raises(SystemExit):
            _serve(place, monkeypatch, "--migrate-only")
        held.release()
    else:
        _serve(place, monkeypatch, "--migrate-only")
    assert left.is_dir()


def test_a_data_folder_that_is_itself_a_link_is_refused_before_anything_is_opened(
    place: Settings,  # noqa: F811
    copies: tuple[bytes, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lock wants a real folder (from before CL-962)."""
    _put(place, copies[1], b"")
    place.state_dir.rename(real := place.state_dir.with_name("disk"))
    place.state_dir.symlink_to(real)
    before = _all(real)
    with pytest.raises(SystemExit) as stopped:
        _serve(place, monkeypatch, "--migrate-only")
    assert stopped.value.code == serve.EXIT_REFUSED and _all(real) == before
