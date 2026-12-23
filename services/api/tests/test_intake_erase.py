"""CL-856: erasing the words of a request and removing a file: what is gone, what stays exactly the
same, who may do it, and that a stop halfway is finished. In memory, a throwaway folder."""

import re
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import anyio
import pytest

from crewhub_loops.api import intake as intake_routes
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import removals_out
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import erase_traces, intake_erase, intake_files, intake_on_ticket, tickets
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_history import InvalidDecisionError
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.context import PluginReader
from crewhub_loops.uploads import intake_janitor, janitor
from crewhub_loops.uploads import store as disk
from crewhub_loops.uploads.intake import Received
from crewhub_loops.uploads.service import UploadService
from test_intake_files import keep
from test_intake_kept_check import Desk
from test_intake_kept_check import desk as desk
from test_intake_lead import COPY
from test_intake_lead import job as job
from test_intake_service import ADMIN, PROJECT, REQUESTER, SECOND, TRIAGER, Host, prepare_intake
from test_intake_service import world as world
from test_plugin_intake_host import app as app

WORDS = "Wtitel Wtekst Wnotitie Wvraag Wantwoord Wreden Wbestand".split()
F1, F2 = "at_0000000000F1", "at_0000000000F2"


@pytest.fixture
def db(project_db: Database) -> Database:
    prepare_intake(project_db)
    return project_db


def by(tx: Any, who: Any = ADMIN) -> Intake:
    return Intake(tx, who, PROJECT, Host())


def ask(db: Database, folder: Path) -> None:
    """Kim's request with emoji, a file, a note, a question, an answer and named classes."""
    with write_tx(db) as tx:
        kim, jo = by(tx, REQUESTER), by(tx, TRIAGER)
        for name in (F1, F2):  # two files with the same content
            row = replace(keep(folder, name), filename="Wbestand één.txt")
            kim.add_file(row)
        kim.submit("r1", "Wtitel 🧾", "Wtekst één 👩\u200d👩\u200d👧 " * 9, [F1])
        jo.ask(jo.triage("r1").scope, "Wnotitie", internal=True)
        jo.ask(jo.triage("r1").scope, "Wvraag")
        kim.reply(jo.triage("r1").scope, "Wantwoord", [F2])
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "Wreden")


def left(db: Database) -> set[str]:
    """Which of the words stand in any column of any table."""
    found: set[str] = set()
    for table in db.query("SELECT name FROM sqlite_schema WHERE type = 'table'"):
        for row in db.query(f'SELECT * FROM "{table["name"]}"'):  # noqa: S608
            found |= set(re.findall("|".join(WORDS), " ".join(map(str, tuple(row)))))
    return found


def history(db: Database) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in db.query("SELECT * FROM p_intake_history ORDER BY revision")]


def erase(db: Database, who: Any = ADMIN, revision: int = 5, *, files: bool = True) -> None:
    with write_tx(db) as tx:
        intake_erase.erase_request(by(tx, who), "r1", revision, files=files)


def test_no_checksum_of_a_file_is_kept(db: Database, tmp_path: Path) -> None:
    """It says what was in a file that somebody else has too, and nothing asks for it."""
    ask(db, tmp_path)
    assert {r["sha256"] for r in db.query("SELECT sha256 FROM p_intake_files")} == {"-"}
    columns = {r["name"] for r in db.query("PRAGMA table_info(p_intake_file_names)")}
    assert columns == {"id", "project_id", "file_id", "filename"}


def test_every_word_goes_and_the_history_does_not_move(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    assert left(db) == {*WORDS}
    before, size = history(db), "SELECT id, length(CAST(text AS BLOB)) AS n FROM p_intake_texts"
    sizes = [tuple(r) for r in db.query(size)]
    erase(db)
    assert left(db) == set()
    assert history(db) == before
    assert [tuple(r) for r in db.query(size)] == sizes  # in bytes, so no row moved
    with write_tx(db) as tx:
        item = by(tx, TRIAGER).triage("r1")
        assert item.request.view.title == item.request.body == ""
        assert item.request.gone.erased and item.request.gone.erased.by == "ada"
        assert len(item.request.gone.files) == 2 and not item.request.files


def test_an_open_request_without_its_words_can_only_be_closed(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    with write_tx(db) as tx:
        jo = by(tx, TRIAGER)
        jo.correct(jo.triage("r1").scope, frozenset({"ui"}), "Wreden")
    erase(db, revision=6)
    for step in (
        lambda s, scope: s.accept(scope, "planned"),
        lambda s, scope: s.clarify(scope, frozenset({"copy"}), "Again"),
        lambda s, scope: s.correct(scope, frozenset({"copy"}), "Again"),
        lambda s, scope: s.ask(scope, "What was it?"),
        lambda s, scope: by(s.tx, REQUESTER).reply(scope, "It was"),
    ):
        with write_tx(db) as tx, pytest.raises((store.ConflictError, InvalidDecisionError)):
            step(by(tx, TRIAGER), by(tx, TRIAGER).triage("r1").scope)
    with write_tx(db) as tx, tx.savepoint():
        assert by(tx, SECOND).review_targets() == []  # the open proposal has lapsed
        jo = by(tx, TRIAGER)
        assert jo.decline(jo.triage("r1").scope, "Not for us") == 7


def test_the_requester_can_still_take_it_back(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    erase(db)
    with write_tx(db) as tx:
        by(tx, REQUESTER).withdraw("r1")


def test_a_lead_that_was_reading_saves_nothing_any_more(job: Any) -> None:
    """Its quotes would bring the words back."""
    assert job.input()
    intake_erase.erase_request(by(job.tx), "r1", 1, files=False)
    with pytest.raises((ApiError, store.ConflictError)):
        job.record(COPY)
    assert len(store.history(job.tx, PROJECT, "r1")) == 1


@pytest.mark.parametrize("second", [False, True])
def test_the_kept_check_and_the_second_person_answer_the_same(desk: Desk, second: bool) -> None:
    """Accepted by one, or after a second person: who, when and which classes stay what they were."""
    desk.submit()
    desk.lead("billing")
    if second:
        assert desk.name("/corrections", "copy").status_code == 200
        assert desk.confirm()
        assert desk.accept()
    else:
        desk.publish({"billing": "allow", "copy": "allow"})
        assert not desk.accept()  # kept: today's rule does not count
        desk.ok(TRIAGER, "POST", "/declines", {"scope": desk.item()["scope"], "reason": "No"})

    def ended() -> Any:
        [item] = desk.ok(TRIAGER, "GET", "/inbox?closed=true")["requests"]
        return item

    before = ended()
    scope = before["scope"]
    path = f"/requests/{scope['requestId']}/erase"
    assert desk.call(ADMIN, "POST", path, {"revision": scope["revision"]}).status_code == 204
    after = ended()
    assert after["request"]["gone"]["erased"]["by"] == "ada"
    for words in ("request", "answer", "evidence"):
        before.pop(words), after.pop(words)
    assert after == before


def test_only_the_version_that_was_read_and_only_once(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    with pytest.raises(store.ConflictError):
        erase(db, revision=4)  # a message came in between
    assert left(db) == {*WORDS}
    erase(db, files=False)
    with pytest.raises(store.ConflictError):
        erase(db, files=False)  # the second of two admins
    with write_tx(db) as tx:
        assert len(tx.query("SELECT 1 FROM p_intake_removals")) == 1


@pytest.mark.parametrize(
    "who",
    [
        TRIAGER,
        replace(ADMIN, restricted=True),
        replace(ADMIN, via="key"),
        replace(ADMIN, bound_user="ada"),
        replace(ADMIN, kind="agent", via="key", agent_role="operator"),
    ],
    ids=["triager", "restricted", "key", "terminal", "agent"],
)
def test_nobody_else_erases(db: Database, tmp_path: Path, who: Any) -> None:
    ask(db, tmp_path)
    with pytest.raises((ApiError, store.UnavailableError)):
        erase(db, who)
    assert left(db) == {*WORDS}


def test_a_removed_file_is_gone_and_another_with_the_same_content_stays(
    db: Database, tmp_path: Path
) -> None:
    ask(db, tmp_path)
    disk.set_aside(disk.intake_root(tmp_path), f"2026/12/{F1}", date(2026, 12, 1))
    with write_tx(db) as tx:
        intake_erase.remove_from(by(tx), "r1", F1, 5)
    # The server stopped here: the bytes are there still, and nobody can open them
    assert intake_files.stored(db, PROJECT, F1) is None
    with write_tx(db) as tx, pytest.raises(ApiError, match="not found"):
        by(tx, TRIAGER).file("r1", F1)
    with write_tx(db) as tx, pytest.raises(ApiError, match="not found"):
        intake_erase.remove_from(by(tx), "r1", F1, 5)
    intake_janitor.start(db, tmp_path)
    assert {p.name for p in tmp_path.rglob("at_*")} == {F2}
    assert intake_files.stored(db, PROJECT, F2)


def test_a_save_that_is_refused_erases_nothing_and_touches_no_file(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.submit()
    scope, path = desk.item()["scope"], "/requests/{}/erase"
    path, body = path.format(scope["requestId"]), {"revision": 1, "files": True}
    after = Mock()
    with monkeypatch.context() as broken:
        broken.setattr(intake_janitor, "finish", after)
        broken.setattr(intake_erase, "blank", Mock(side_effect=store.UnavailableError))
        assert desk.call(ADMIN, "POST", path, body).status_code == 404
    assert not after.called and desk.item()["request"]["body"] == "Text"
    assert desk.item()["request"]["gone"]["erased"] is None
    # and once saved, a disk that does not work is no failed erase: it is not finished yet
    monkeypatch.setattr(intake_erase, "unfinished", Mock(side_effect=OSError))
    assert desk.call(ADMIN, "POST", path, body).status_code == 204
    gone = desk.item()["request"]["gone"]
    assert gone["traces"] and gone["failed"] == "words"


def test_an_erase_that_the_last_look_refuses_leaves_what_was_gone_before(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.submit()
    scope = desk.item()["scope"]
    path, body = f"/requests/{scope['requestId']}/erase", {"revision": 1, "files": True}
    looked = Mock(side_effect=[None, store.UnavailableError])  # after the change, and at the save
    done = Mock(wraps=intake_janitor.finish)
    with monkeypatch.context() as stops:
        stops.setattr(intake_routes, "_recorded", looked)
        stops.setattr(intake_janitor, "finish", done)
        assert desk.call(ADMIN, "POST", path, body).status_code in (404, 503)
    assert looked.call_count == 2 and desk.item()["request"]["body"] == "Text"
    # It looked at the disk again, so an older removed file does not wait an hour to be "removed"
    [((db, _), _)] = done.call_args_list
    assert erase_traces.of(db).files_left == frozenset()


def _said(db: Database) -> tuple[bool, str | None]:
    """What the page says of the request: not finished yet, and what somebody has to act on."""
    with write_tx(db) as tx:
        out = removals_out(db, intake_erase.of_request(tx, PROJECT, "r1"), (PROJECT, "r1"))
    return out.traces, out.failed


@pytest.mark.parametrize(
    "way", ["fails", "not verified", "away", "empty place", "alone", "refused", "just then"]
)
def test_removed_is_said_only_after_a_look_at_the_disk(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    ask(db, tmp_path)
    folder, moved = disk.intake_root(tmp_path), tmp_path / "moved"
    other = set() if way == "alone" else {"at_0000000000F3"}
    for name in other:  # another file, that stays: it says which folder is the real one
        with write_tx(db) as tx:
            by(tx, REQUESTER).add_file(keep(tmp_path, name))
    if not other:  # then only the mark says it
        disk.mark_intake(folder)
    erase(db)
    assert _said(db) == (True, None)  # nobody looked yet
    with monkeypatch.context() as broken:
        if way == "fails":
            broken.setattr(intake_erase, "unfinished", Mock(side_effect=OSError))
        elif way == "not verified":
            broken.setattr(intake_janitor, "verified_storage", lambda _db: frozenset())
        elif way == "refused":
            broken.setattr(disk, "discard", Mock(side_effect=PermissionError))
        elif way == "just then":  # the right folder at the first look, and lost at the first file

            def lost(_path: Path) -> None:
                if not moved.exists():
                    folder.rename(moved)
                    folder.mkdir()

            broken.setattr(disk, "discard", lost)
        else:  # the disk is not connected: nothing, or an empty folder in its place
            folder.rename(moved)
            if way != "away":
                folder.mkdir()
        intake_janitor.start(db, tmp_path)
        assert _said(db) == (True, "files")
        assert {p.name for p in tmp_path.rglob("at_*")} >= {F1, F2}
    if moved.exists():
        if folder.exists():
            folder.rmdir()
        moved.rename(folder)
    intake_janitor.clean(db, tmp_path)  # the next round
    assert _said(db) == (False, None)
    assert {p.name for p in tmp_path.rglob("at_*")} == other
    assert (folder / disk.INTAKE_MARK).is_file()  # put back when it was missing


def test_each_sentence_only_with_its_own_cause(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(db, tmp_path)
    erase(db)
    left, at = erase_traces.of(db), "2026-01-01T00:00:00.000Z"
    mine, other = frozenset({(PROJECT, "r1")}), frozenset({(PROJECT, "r2")})
    for files, since, late, says in (
        (frozenset(), None, False, (False, None)),
        (mine, None, False, (True, "files")),
        (other, None, False, (False, None)),  # a file of another request says nothing here
        (frozenset(), at, False, (True, None)),
        (frozenset(), at, True, (True, "words")),
        (other, at, True, (True, "words")),
        (mine, at, True, (True, "files")),  # both: the files first, and then the text
    ):
        monkeypatch.setattr(left, "words_left", False)
        monkeypatch.setattr(left, "failed", bool(files))
        monkeypatch.setattr(left, "files_left", files)
        monkeypatch.setattr(left, "since", since)
        monkeypatch.setattr(left, "late", late)
        assert _said(db) == says


def test_the_mark_is_never_made_in_doubt(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    folder, moved = disk.intake_root(tmp_path), tmp_path / "moved"
    kept = intake_files.known(db)
    assert kept and disk.is_intake_root(folder, kept)
    folder.rename(moved)
    other = folder / f"2026/12/{F1}"  # another disk: a file of that name, not of that size
    other.parent.mkdir(parents=True)
    other.write_text("something else")
    with write_tx(db) as tx:
        intake_erase.remove_from(by(tx), "r1", F2, 5)
    for step in (intake_janitor.start, intake_janitor.clean):
        step(db, tmp_path)
        assert _said(db) == (True, "files") and not (folder / disk.INTAKE_MARK).exists()
    # Also not with one file that came after the disk went, while another one is missing
    with write_tx(db) as tx:
        by(tx, REQUESTER).add_file(keep(tmp_path, "at_0000000000F4"))
    intake_janitor.clean(db, tmp_path)
    assert _said(db) == (True, "files") and not (folder / disk.INTAKE_MARK).exists()


def test_an_upload_does_not_make_an_empty_place_the_real_folder(
    db: Database, tmp_path: Path
) -> None:
    """The disk is away and an empty folder stands in its place: no file is taken there, or the
    place would count as the disk and the page would say removed."""
    ask(db, tmp_path)
    erase(db)
    folder = disk.intake_root(tmp_path)
    folder.rename(tmp_path / "disk")
    folder.mkdir()
    service = UploadService(db, tmp_path, worker=Mock(), janitor=False)

    def send(name: str) -> None:
        tmp = disk.tmp_dir(tmp_path) / f"{name}.part"
        tmp.write_text("data")
        sent, add = Received(tmp, 4, "0" * 64, name), Mock()
        anyio.run(
            lambda: service.store_intake(sent, add, "kim", known=lambda: intake_files.known(db))
        )
        assert add.called

    with pytest.raises(ApiError) as no:
        send("week.txt")
    assert no.value.code == "unavailable" and not list(folder.iterdir())
    intake_janitor.start(db, tmp_path)
    assert _said(db) == (True, "files")
    folder.rmdir()
    (tmp_path / "disk").rename(folder)
    disk.mark_intake(folder)
    send("week.txt")  # the real folder takes it, and then the others go
    intake_janitor.clean(db, tmp_path)
    assert _said(db) == (False, None) and len(list(tmp_path.rglob("at_*"))) == 1


def test_the_sentence_after_a_failure_is_true(
    db: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ask(db, tmp_path)
    disk.mark_intake(disk.intake_root(tmp_path))
    erase(db)
    with monkeypatch.context() as broken:
        broken.setattr(disk, "discard", Mock(side_effect=PermissionError(13, "no", "/x/week")))
        intake_janitor.start(db, tmp_path)
    assert _said(db) == (True, "files")
    # Nobody can open it any more, also not along an old link
    for file in (F1, F2):
        with write_tx(db) as tx, pytest.raises(ApiError, match="not found"):
            by(tx, TRIAGER).file("r1", file)
        assert intake_files.stored(db, PROJECT, file) is None
    # The log says what went wrong, and neither which file it was nor whose
    assert "are still there (EACCES)" in caplog.text
    assert not [w for w in (*WORDS, F1, F2, "/x/week", "kim", "r1") if w in caplog.text]
    # And it is tried again every hour, without a restart
    round_ = janitor.Janitor(db, tmp_path)
    waits = Mock(side_effect=[False, True])
    monkeypatch.setattr(round_, "_stop", Mock(wait=waits))
    round_._run()  # noqa: SLF001
    assert waits.call_args.args == (3600,) and _said(db) == (False, None)
    assert not list(tmp_path.rglob("at_*"))


def test_words_that_could_not_be_finished_say_nothing_of_the_files(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(db, tmp_path)
    erase(db, files=False)
    with monkeypatch.context() as broken:
        broken.setattr(intake_erase, "unfinished", Mock(side_effect=OSError))
        intake_janitor.start(db, tmp_path)
    assert _said(db) == (True, "words")
    intake_janitor.start(db, tmp_path)
    assert _said(db) == (False, None)
    left = erase_traces.of(db)  # the text is overwritten, and a reader keeps the old copy a day
    monkeypatch.setattr(left, "since", "2026-01-01T00:00:00.000Z")
    assert _said(db) == (True, None)
    monkeypatch.setattr(left, "late", True)
    assert _said(db) == (True, "words")


@pytest.mark.parametrize("what", ["text", "text and files", "one file"])
def test_a_record_that_stops_halfway_takes_the_erase_back(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    ask(db, tmp_path)
    with pytest.raises(ApiError) as no, write_tx(db) as tx:
        real = tx.execute

        def stops(sql: str, *values: Any) -> Any:
            out = real(sql, *values)
            if sql.startswith(("UPDATE p_intake_texts", "UPDATE p_intake_file_names")):
                tx.write_journal_on = False
            return out

        monkeypatch.setattr(tx, "execute", stops)
        if what == "one file":
            intake_erase.remove_from(by(tx), "r1", F1, 5)
        else:
            intake_erase.erase_request(by(tx), "r1", 5, files=what != "text")
    assert no.value.code == "unavailable" and left(db) == {*WORDS}
    assert not db.query("SELECT 1 FROM p_intake_removals")


def test_only_the_first_file_ever_may_make_the_folder(db: Database, tmp_path: Path) -> None:
    assert intake_files.known(db) is None
    ask(db, tmp_path)
    assert intake_files.known(db) == {f"2026/12/{F1}": 4, f"2026/12/{F2}": 4}
    erase(db)
    assert intake_files.known(db) == {}  # those that have to go count too


def test_a_decline_keeps_the_classes(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    erase(db)
    with write_tx(db) as tx:
        by(tx, TRIAGER).decline(by(tx, TRIAGER).triage("r1").scope, "Not for us")
        assert store.history(tx, PROJECT, "r1")[-1].payload["classes"] == ["copy"]


def test_while_changes_are_not_recorded_erasing_waits(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    with write_tx(db) as tx, pytest.raises(ApiError) as no:
        tx.write_journal_on = False
        intake_erase.erase_request(by(tx), "r1", 5, files=True)
    assert no.value.code == "unavailable" and left(db) == {*WORDS}


def test_a_start_finishes_words_that_are_still_there(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(db, tmp_path)
    with monkeypatch.context() as stopped:
        stopped.setattr(intake_erase, "blank", Mock())
        erase(db, files=False)
    assert "Wtitel" in left(db)
    intake_janitor.start(db, tmp_path)
    assert left(db) == {"Wbestand"}


def test_the_ticket_says_it_and_offers_what_is_written_later(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    with write_tx(db) as tx:
        key = by(tx, TRIAGER).accept(by(tx, TRIAGER).triage("r1").scope, "planned")
        by(tx, REQUESTER).reply(by(tx, TRIAGER).triage("r1").scope, "Wantwoord")
    erase(db, revision=7)
    with write_tx(db) as tx:
        by(tx, REQUESTER).reply(by(tx, TRIAGER).triage("r1").scope, "Later")
        by(tx, TRIAGER).moderate(by(tx, TRIAGER).triage("r1").scope, 8)
        shown = intake_on_ticket.of_ticket(tx, tickets.get_ticket(tx, key), names=False)
        assert shown.title is None and not shown.unchanged
        assert [m.body for m in shown.messages] == ["", "", "", "Later"]
        assert shown.gone.erased and shown.gone.erased.by is None  # an agent reads "a person"
        assert shown.source == ("r1", 9)
    erase(db, revision=9, files=False)
    assert not db.query("SELECT 1 FROM p_intake_texts WHERE text LIKE '%Later%'")


ROLE = (PROJECT, ADMIN.id)
COMMENT = (
    "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json, body_text,"
    " created_at, deleted_at) VALUES ('c1', ?, 'c1', ?, 'normal', '{}', 'Hello', 't', ?)"
)


@pytest.mark.parametrize(
    ("before", "told"),
    [
        (None, False),
        ("note", False),
        ("question", True),
        ("comment", True),
        ("deleted comment", False),
        ("comment, outcome only", False),
    ],
)
def test_a_requester_reads_who_erased_only_when_they_met_before(
    db: Database, tmp_path: Path, before: str | None, told: bool
) -> None:
    ask(db, tmp_path)
    with write_tx(db) as tx:
        if before in ("note", "question"):
            tx.execute("INSERT INTO project_roles VALUES (?,?,'triager','admin',1,NULL)", ROLE)
            boss = by(tx, ADMIN)
            boss.ask(boss.triage("r1").scope, "Hello", internal=before == "note")
            if before == "question":  # after one the classes are named again
                boss.clarify(boss.triage("r1").scope, frozenset({"copy"}), "Again")
        by(tx, TRIAGER).accept(by(tx, TRIAGER).triage("r1").scope, "planned")
        if before and "comment" in before:
            ticket = tx.query_one("SELECT id FROM tickets ORDER BY rowid DESC LIMIT 1")
            assert ticket
            gone = "t" if before == "deleted comment" else None
            tx.execute(COMMENT, (ticket["id"], ADMIN.id, gone))
            if "outcome" in before:
                by(tx, ADMIN).set_visibility("outcome", 0)
        intake_erase.erase_request(
            by(tx), "r1", store.history(tx, PROJECT, "r1")[-1].revision, files=True
        )
        kim, team = (
            by(tx, REQUESTER).requester("r1").gone,
            by(tx, TRIAGER).triage("r1").request.gone,
        )
    assert [r.by for r in (team.erased, *team.files) if r] == ["ada"] * 3
    assert [r.by for r in (kim.erased, *kim.files) if r] == ["ada" if told else None] * 3


def test_no_plugin_reads_the_words(db: Database) -> None:
    for table in ("p_intake_texts", "p_intake_file_names", "p_intake_removals"):
        with pytest.raises(Exception, match="private plugin data"):
            PluginReader(db, "other").query(f"SELECT * FROM {table}")  # noqa: S608


class _File:
    """A database on disk whose WAL can be emptied only while nobody reads it."""

    path, closed = "crewhub.db", False

    def __init__(self) -> None:
        self.read, self.tried, self.waits, self.in_transaction = True, 0, 5000, False

    @contextmanager
    def exclusive(self, _reason: str) -> Any:
        yield self

    def execute(self, sql: str) -> Any:
        if "wal_checkpoint" in sql:
            assert self.waits == 100  # everybody else waits as long
            self.tried += 1
        elif "=" in sql:
            self.waits = int(sql.split("=")[1])
        row = (int(self.read), 9, 0) if self.read and "wal" in sql else (0, 0, 0)
        return Mock(fetchone=lambda: row if "wal" in sql else (self.waits,))


def test_a_series_is_emptied_once_and_a_reader_of_a_day_is_told_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, waits = [0.0], []
    monkeypatch.setattr(erase_traces, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(
        erase_traces.threading, "Timer", lambda s, f: waits.append(s) or Mock(cancel=Mock())
    )
    file, told = _File(), Mock()
    left = erase_traces.Traces(file)  # type: ignore[arg-type]
    left.tell, left.words_left = told, False
    for _ in range(100):
        left.later("2026-12-23T10:00:00.000Z")
        now[0] += 0.5
    assert (waits[0], waits[-1], file.tried) == (2.0, 0.0, 0)  # at the latest after half a minute
    assert not left.whole("2026-12-23T10:00:00.000Z") and left.whole("2026-12-23T09:00:00.000Z")
    left.empty()
    assert (waits[-1], told.call_count) == (60.0, 0)
    now[0] += 86_400
    left.empty(), left.empty()
    assert left.late and told.call_count == 1 and not left.whole("2026-12-23T10:00:00.000Z")
    file.read = False
    left.empty()
    assert not left.late and left.whole("2026-12-23T10:00:00.000Z")


def test_the_admins_hear_that_a_reader_is_in_the_way(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    erase(db)
    intake_janitor._tell(db, "2026-01-01T00:00:00.000Z")  # noqa: SLF001
    [notice] = db.query("SELECT payload FROM events WHERE payload LIKE '%erase_waits%'")
    assert notice["payload"] == '{"recipientId":"ada","what":"erase_waits","key":null}'
