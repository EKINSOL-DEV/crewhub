"""CL-856: erasing the words of a request and removing a file: what is gone, what stays exactly the
same, who may do it, and that a stop halfway is finished. In memory, a throwaway folder."""

import json
import re
import sqlite3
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
from crewhub_loops.contracts.grill import QuestionIn
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    comments,
    erase_traces,
    grill,
    intake_erase,
    intake_files,
    intake_notices,
    intake_on_ticket,
    tickets,
    write_journal,
)
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.history import list_history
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
from test_intake_service import (
    ADMIN,
    BOTH,
    OTHER,
    PROJECT,
    REQUESTER,
    SECOND,
    TRIAGER,
    Host,
    prepare_intake,
)
from test_intake_service import world as world
from test_plugin_intake_host import app as app
from test_plugin_intake_host import change_roles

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
        jo.correct(jo.triage("r1").scope, frozenset({"database"}), "Wreden")
        jo.correct(jo.triage("r1").scope, frozenset({"ui"}), "Wreden")
        assert by(tx, SECOND).review_targets() == ["r1"]  # a second person has to decide
    erase(db, revision=7)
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
        with pytest.raises(ApiError, match="not_found"):
            by(tx, SECOND).confirm_correction(jo.triage("r1").scope)
        assert jo.decline(jo.triage("r1").scope, "Not for us") == 8


def _told(db: Database) -> list[tuple[str, str]]:
    """Who hears what of the erase. Each notice holds the number and none of the words."""
    with db.write() as conn:
        rows = conn.execute("SELECT * FROM events WHERE type='intake.notice'").fetchall()
        conn.execute("DELETE FROM events WHERE type='intake.notice'")
    for row in rows:
        payload = json.loads(row["payload"])
        assert set(payload) == {"recipientId", "what", "key"} and payload["key"] == "AL-1"
        assert row["actor_id"] == "system"  # not who erased it
    return sorted((p["recipientId"], p["what"]) for p in (json.loads(r["payload"]) for r in rows))


def _propose(db: Database, folder: Path, who: Any = TRIAGER) -> None:
    ask(db, folder)
    with write_tx(db) as tx:
        jo = by(tx, who)
        jo.correct(jo.triage("r1").scope, frozenset({"database"}), "Wreden")
        jo.correct(jo.triage("r1").scope, frozenset({"ui"}), "Wreden")


@pytest.mark.parametrize("proposer", [TRIAGER, BOTH], ids=["triager", "could-decide-too"])
def test_an_erase_tells_who_proposed_and_who_had_to_decide(
    db: Database, tmp_path: Path, proposer: Any
) -> None:
    _propose(db, tmp_path, proposer)
    waited = [who for who, what in _told(db) if what == "correction_waiting"]
    erase(db, revision=7)
    assert _told(db) == [
        (who, "correction_erased") for who in sorted({*waited, proposer.id})
    ]  # once each, and nobody else
    with write_tx(db) as tx, pytest.raises(ApiError, match="not_found"):
        by(tx, SECOND).review_correction("r1")  # where the earlier notice leads: nothing of it


def test_nobody_hears_of_a_proposal_they_may_not_see_any_more(db: Database, tmp_path: Path) -> None:
    _propose(db, tmp_path)
    with db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id=?", (BOTH.id,))
        conn.execute(
            "INSERT INTO restriction_events SELECT coalesce(max(seq),0)+1,?,'set','mark','ada','t'"
            " FROM restriction_events",
            (SECOND.id,),
        )
    _told(db)
    erase(db, revision=7)
    assert _told(db) == [(TRIAGER.id, "correction_erased")]


@pytest.mark.parametrize("where", ["number", "people", "event"])
def test_a_notice_that_fails_never_takes_the_erase_back(
    db: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    _propose(db, tmp_path)
    _told(db)
    if where == "number":  # what a damaged request gives
        monkeypatch.setattr(store, "reserved_number", lambda *_: None)
    elif where == "people":
        monkeypatch.setattr(intake_notices, "holders", Mock(side_effect=ValueError(*WORDS)))
    else:  # the second person: the first one's notice was written already
        with db.write() as conn:
            conn.execute(
                "CREATE TRIGGER no_news BEFORE INSERT ON events WHEN"
                " (SELECT count(*) FROM events WHERE type='intake.notice') > 0"
                " BEGIN SELECT RAISE(ABORT, 'Wtitel'); END"
            )
    erase(db, revision=7)
    assert left(db) == set()  # the words are gone
    assert _told(db) == []  # and no half of the news went out
    [said] = [r for r in caplog.records if "the erase goes on" in r.getMessage()]
    assert not said.exc_info and not any(word in caplog.text for word in WORDS)


def test_nothing_is_erased_when_the_database_gives_up_the_change_itself(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever is written after that would be saved at once, piece by piece."""
    write_journal.sandbox(db)
    _propose(db, tmp_path)
    before = left(db)
    with pytest.raises(sqlite3.OperationalError), write_tx(db) as tx:
        boss = by(tx)
        last = store.last_revision(tx, PROJECT, "r1")

        def gives_up(_: str) -> Any:
            tx.execute("ROLLBACK")
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(Intake, "_request", lambda _self, request: gives_up(request))
        intake_erase.erase_request(boss, "r1", last, files=True)
    assert left(db) == before


@pytest.mark.parametrize("why", ["none", "refused", "answered", "withdrawn", "only a file"])
def test_an_erase_without_an_open_proposal_tells_nobody(
    db: Database, tmp_path: Path, why: str
) -> None:
    if why == "none":
        ask(db, tmp_path)
    else:
        _propose(db, tmp_path)
    with write_tx(db) as tx:
        kim, second = by(tx, REQUESTER), by(tx, SECOND)
        if why == "refused":
            second.refuse_correction(second.review_correction("r1").scope, "Wreden")
        elif why == "answered":
            kim.reply(by(tx, TRIAGER).triage("r1").scope, "Wantwoord")
        elif why == "withdrawn":
            kim.withdraw("r1")
        revision = store.history(tx, PROJECT, "r1")[-1].revision
    _told(db)
    if why == "only a file":
        with write_tx(db) as tx:
            intake_erase.remove_from(by(tx), "r1", F1, revision)
            assert by(tx, SECOND).review_targets() == ["r1"]  # it still waits
    else:
        erase(db, revision=revision)
    assert _told(db) == []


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


def damage(db: Database, sql: str) -> None:
    """What the rules of the tables never let happen by themselves."""
    with db.exclusive("a test: something is damaged") as conn:
        rules = conn.execute(
            "SELECT name, sql FROM sqlite_schema WHERE type='trigger' AND tbl_name LIKE 'p_intake%'"
        ).fetchall()
        conn.execute("PRAGMA ignore_check_constraints=ON")
        for name, _ in rules:
            conn.execute(f'DROP TRIGGER "{name}"')
        assert conn.execute(sql).rowcount > 0
        for _, rule in rules:
            conn.execute(rule)
        conn.commit()
        conn.execute("PRAGMA ignore_check_constraints=OFF")


LOST = "DELETE FROM p_intake_history WHERE stream_id='r1' AND revision IN "
CHANGED = "UPDATE p_intake_history SET {} WHERE stream_id='r1' AND revision={}"
# The files came with messages 1 and 4, the words with 1 to 5. Then: the last message there is, the
# words that stay, the files that stay and whether a name is left of which nobody knows the request
DAMAGE: dict[str, tuple[str, int, set[str], set[str], bool]] = {
    "the first line": (LOST + "(1)", 5, set(), {F1}, False),
    "a middle line": (LOST + "(3)", 5, set(), set(), False),
    "the last line": (LOST + "(5)", 4, {"Wreden"}, set(), False),
    "the first and the last": (LOST + "(1, 5)", 4, {"Wreden"}, {F1}, False),
    "the last two": (LOST + "(4, 5)", 3, {"Wreden", "Wantwoord"}, {F2}, False),
    "no json": (CHANGED.format("payload='{'", 3), 5, set(), set(), False),
    "a list": (CHANGED.format("payload='[]'", 3), 5, set(), set(), False),
    "a strange start": (CHANGED.format("kind='x'", 1), 5, set(), set(), False),
    "no number at the end": (CHANGED.format("revision='x'", 5), 4, {"Wreden"}, set(), False),
    "no number": ("DELETE FROM p_intake_requests", 5, set(), set(), False),
    "a file": (
        f"UPDATE p_intake_files SET revision=NULL WHERE file_id='{F1}'", 5, set(), {F1}, False,
    ),
    "a line of a file": (
        f"DELETE FROM p_intake_files WHERE file_id='{F1}'", 5, set(), set(), True,
    ),
    "the name of a file": (
        f"DELETE FROM p_intake_file_names WHERE file_id='{F1}'", 5, set(), set(), False,
    ),
    "the place of a file": (
        f"UPDATE p_intake_files SET storage_key='../me' WHERE file_id='{F1}'",
        5, set(), set(), False,
    ),
}  # fmt: skip


MOVED = "UPDATE p_intake_texts SET request_id='{}' WHERE revision={} AND field='{}'"


@pytest.mark.parametrize(
    ("other", "revision", "field"),
    [
        *(("r2", *at) for at in ((1, "title"), (1, "body"), (2, "body"), (5, "reason"))),
        ("zz", 4, "body"),  # no such request
        ("zz", 6, "quotes"),
        ("r2", 6, "quotes"),
        ("", 6, "quotes"),  # the line is gone
    ],
)
def test_words_that_came_to_name_another_request_are_never_said_to_be_gone(
    desk: Desk,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
    revision: int,
    field: str,
) -> None:
    db = desk.app.db
    monkeypatch.setattr(desk.app.settings, "uploads_dir", tmp_path)
    ask(db, tmp_path)
    quote = {"classes": ["copy"], "policy_revision": 1, "prompt_revision": 0, "request_revision": 5}
    with write_tx(db) as tx:
        store.append(tx, PROJECT, "r1", 5, "assess", "leader", quote | {"evidence": {"copy": "Wq"}})
    if other == "r2":
        with write_tx(db) as tx:
            by(tx, REQUESTER).submit("r2", "Other", "Other text")
        damage(db, "DELETE FROM p_intake_texts WHERE request_id='r2'")
    damage(db, MOVED.format(other, revision, field))
    done = desk.call(ADMIN, "POST", "/requests/r1/erase", {"revision": 6, "files": True})
    assert (done.status_code, done.json()) == (200, {"text": True, "files": 0, "name": False})
    with write_tx(db) as tx:
        assert intake_erase.of_request(tx, PROJECT, "r1").stays.text  # and the page goes on


TO = "UPDATE p_intake_files SET request_id='{}' WHERE file_id='{}'"


OWN = "00000000-0000-4000-8000-0000000000aa"
EARLIER = "strftime('%Y-%m-%dT%H:%M:%fZ', {}, '-1 hour')"
ANOTHER_MOMENT = (
    f"UPDATE p_intake_history SET created_at={EARLIER.format('created_at')} WHERE stream_id='r2'",
    f"UPDATE p_intake_files SET sent_at={EARLIER.format('sent_at')} WHERE file_id='{OWN}'",
)
ANOTHER_PERSON = (
    f"UPDATE p_intake_history SET actor_id='{TRIAGER.id}' WHERE stream_id='r2'",
    f"UPDATE p_intake_files SET uploader_id='{TRIAGER.id}' WHERE file_id='{OWN}'",
)


@pytest.mark.parametrize(
    ("moved", "other"),
    [
        (TO.format("zz", F1), ()),  # no such request
        (TO.format("r2", F2), ()),  # it has no such message
        (TO.format("r2", F1), ANOTHER_PERSON),
        (TO.format("r2", F1), ANOTHER_MOMENT),
        (None, ()),
        (None, ANOTHER_MOMENT),
    ],
)
def test_a_file_that_came_to_name_another_request_is_said_without_which(
    desk: Desk,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moved: str | None,
    other: tuple[str, ...],
) -> None:
    db = desk.app.db
    monkeypatch.setattr(desk.app.settings, "uploads_dir", tmp_path)
    ask(db, tmp_path)
    with write_tx(db) as tx:
        kim = by(tx, REQUESTER)
        kim.add_file(keep(tmp_path, OWN))
        kim.submit("r2", "Other", "Other text", [OWN])
    for change in (*other, *([moved] if moved else [])):
        damage(db, change)
    done = desk.call(ADMIN, "POST", "/requests/r1/erase", {"revision": 5, "files": True})
    if moved:
        assert (done.status_code, done.json()) == (200, {"text": False, "files": 0, "name": True})
    else:  # the other request and its file are whole
        assert done.status_code == 204


def test_a_whole_request_with_every_kind_of_message_is_said_to_be_gone(
    db: Database, tmp_path: Path
) -> None:
    _propose(db, tmp_path)
    with write_tx(db) as tx:
        two = by(tx, SECOND)
        two.refuse_correction(two.review_correction("r1").scope, "Wreden")
        jo = by(tx, TRIAGER)
        jo.decline(jo.triage("r1").scope, "Wreden")
        last = store.last_revision(tx, PROJECT, "r1")
        assert intake_erase.erase_request(by(tx), "r1", last, files=True) == intake_erase.Stayed()
    assert left(db) == set()


def _healthy(db: Database, folder: Path) -> None:
    """Two people, five requests with every kind of message, files on the first and on later ones."""
    names = (f"00000000-0000-4000-8000-0000000000{n:02d}" for n in range(1, 99))

    def file(who: Any) -> str:
        name = next(names)
        by(tx, who).add_file(replace(keep(folder, name), uploader_id=who.id))
        return name

    def at(request: str) -> Any:
        return by(tx, TRIAGER).triage(request).scope

    with write_tx(db) as tx:
        jo, two = by(tx, TRIAGER), by(tx, SECOND)
        for n, who in enumerate((REQUESTER, OTHER, REQUESTER, OTHER, REQUESTER), 1):
            by(tx, who).submit(f"r{n}", "Title", "Text", [file(who), file(who)])
        for n, who in ((1, REQUESTER), (2, OTHER), (3, REQUESTER)):
            jo.ask(at(f"r{n}"), "Note", internal=True)
            jo.ask(at(f"r{n}"), "Question")
            by(tx, who).reply(at(f"r{n}"), "Answer", [file(who)])
            jo.clarify(at(f"r{n}"), frozenset({"database"}), "Reason")
            jo.correct(at(f"r{n}"), frozenset({"ui"}), "Reason")
        two.confirm_correction(two.review_correction("r1").scope)
        two.refuse_correction(two.review_correction("r2").scope, "Reason")
        jo.retract_correction(at("r3"))
        bound = {"policy_revision": 1, "prompt_revision": 0}
        for last, evidence in ((1, {}), (2, {"copy": "Quote"})):  # without a quote and with one
            lead = {"classes": ["copy"], "evidence": evidence, "request_revision": last, **bound}
            store.append(tx, PROJECT, "r4", last, "assess", "leader", lead)
        by(tx, BOTH).accept(at("r1"), "planned")  # it needs both roles
        later = by(tx, REQUESTER).reply(at("r1"), "Later", [file(REQUESTER)])
        jo.moderate(at("r1"), later)
        jo.decline(at("r2"), "Reason")
        by(tx, REQUESTER).withdraw("r5")
        file(REQUESTER)  # chosen and never sent
        [gone, *_] = tx.query("SELECT file_id FROM p_intake_files WHERE request_id='r3'")
        intake_erase.remove_file(tx, PROJECT, "r3", gone["file_id"], ADMIN.id)


@pytest.mark.parametrize("files", [True, False])
def test_in_a_healthy_project_every_erase_says_that_all_is_gone(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: bool
) -> None:
    db = desk.app.db
    monkeypatch.setattr(desk.app.settings, "uploads_dir", tmp_path)
    _healthy(db, tmp_path)
    requests = [r["request_id"] for r in db.query("SELECT request_id FROM p_intake_requests")]
    assert len(requests) == 5
    for one in requests:
        with write_tx(db) as tx:
            body = {"revision": store.last_revision(tx, PROJECT, one), "files": files}
        done = desk.call(ADMIN, "POST", f"/requests/{one}/erase", body)
        assert done.status_code == 204, (one, done.text)
        with write_tx(db) as tx:  # and the page warns for none of them, also of those before it
            for other in requests:
                gone = intake_erase.of_request(tx, PROJECT, other)
                gone = intake_erase.for_eraser(tx, PROJECT, other, gone)
                assert gone.stays == intake_erase.Stayed(), other
    kinds = {r["kind"] for r in db.query("SELECT DISTINCT kind FROM p_intake_history")}
    assert set(store.TEXTS) <= kinds  # every kind of message with words was in it


@pytest.mark.parametrize("what", DAMAGE)
def test_a_damaged_request_is_erased_from_beginning_to_end(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    db, folder = desk.app.db, tmp_path
    monkeypatch.setattr(desk.app.settings, "uploads_dir", folder)
    ask(db, folder)
    disk.mark_intake(disk.intake_root(folder))  # as the first upload does
    outside = disk.intake_root(folder).parent / "me"  # where a damaged place could point
    outside.write_text("mine")
    sql, last, words, files, name = DAMAGE[what]
    damage(db, sql)
    path, body = "/requests/r1/erase", {"revision": last, "files": True}
    assert desk.call(TRIAGER, "POST", path, body).status_code == 403
    assert desk.call(ADMIN, "POST", path, body | {"revision": last - 1}).status_code == 409
    done = desk.call(ADMIN, "POST", path, body)
    # The rules of the tables want the message itself: without it something stays, and that is said
    if words or files or name:
        assert done.status_code == 200
        assert done.json() == {"text": bool(words), "files": len(files), "name": name}
    else:
        assert done.status_code == 204
    assert left(db) == words | ({"Wbestand"} if files or name else set())
    lost = {F1} if name or what == "the place of a file" else set()
    assert {p.name for p in disk.intake_root(folder).rglob("at_*")} == files | lost
    assert outside.read_text() == "mine"
    assert erase_traces.of(db).files_gone((PROJECT, "r1")) == (what != "the place of a file")
    [line] = db.query("SELECT actor_id, through FROM p_intake_removals WHERE what='text'")
    assert tuple(line) == ("ada", last)
    # The page goes on saying it; a name without a request only to whoever may erase
    kinds = (bool(words), len(files), name)
    for eraser in (False, True):
        with write_tx(db) as tx:
            gone = intake_erase.of_request(tx, PROJECT, "r1")
            gone = intake_erase.for_eraser(tx, PROJECT, "r1", gone) if eraser else gone
        said = gone.stays
        assert (said.text, said.files, said.name) == (*kinds[:2], name and eraser)
    assert desk.call(TRIAGER, "GET", "/inbox").status_code == 200


def test_only_whoever_may_erase_hears_of_a_name_without_a_request(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desk.app.settings, "uploads_dir", tmp_path)
    ask(desk.app.db, tmp_path)
    damage(desk.app.db, DAMAGE["a line of a file"][0])
    desk.roles(ADMIN, "triager")
    body = {"revision": 5, "files": False}
    assert desk.call(ADMIN, "POST", "/requests/r1/erase", body).json()["name"]
    [own] = desk.ok(REQUESTER, "GET", "/requests")["requests"]
    assert own["gone"]["erased"] and not own["gone"]["stays"]["name"]
    assert not desk.item(TRIAGER)["request"]["gone"]["stays"]["name"]
    assert desk.item(ADMIN)["request"]["gone"]["stays"]["name"]


def test_when_nobody_can_look_what_stayed_the_answer_is_that_something_did(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(db, tmp_path)
    with write_tx(db) as tx:
        real = tx.query_one

        def fails(sql: str, *values: Any) -> Any:
            if "AS texts" in sql:
                raise sqlite3.DatabaseError("malformed")
            return real(sql, *values)

        monkeypatch.setattr(tx, "query_one", fails)
        assert intake_erase.erase_request(by(tx), "r1", 5, files=True).text
    assert left(db) == set()  # and the erase itself goes on


@pytest.mark.parametrize("may", [False, True])
def test_the_page_has_the_button_for_a_request_that_cannot_be_read(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, may: bool
) -> None:
    db = desk.app.db
    monkeypatch.setattr(desk.app.settings, "uploads_dir", tmp_path)
    who = ADMIN if may else TRIAGER
    desk.roles(ADMIN, "triager")
    ask(db, tmp_path)
    disk.mark_intake(disk.intake_root(tmp_path))
    damage(db, DAMAGE["no json"][0])
    page = desk.ok(who, "GET", "/inbox")
    assert (page["requests"], len(page["unreadable"])) == ([], 1)
    if not may:
        assert page["damaged"] == []
        return
    [one] = page["damaged"]
    at = one["erase"]
    assert one["key"] == page["unreadable"][0] and not one["ticket"]
    assert at == {
        "projectId": PROJECT,
        "requestId": "r1",
        "revision": 5,
        "files": 2,
        "became": [],
        "cameFrom": None,
    }
    assert not any(word in json.dumps(page) for word in WORDS)
    body = {"revision": at["revision"], "files": True}
    assert desk.call(who, "POST", f"/requests/{at['requestId']}/erase", body).status_code == 204
    [one] = desk.ok(who, "GET", "/inbox")["damaged"]
    assert one["erase"] is None and one["gone"]["erased"]["by"] == "ada"
    assert len(one["gone"]["files"]) == 2
    assert not one["gone"]["traces"]
    erase_traces.of(db).words_left = True  # as long as a copy can stand somewhere, it says so here
    assert desk.ok(who, "GET", "/inbox")["damaged"][0]["gone"]["traces"]


def test_the_settings_of_a_project_are_no_request(desk: Desk) -> None:
    body = {"revision": 1, "files": False}
    assert desk.call(ADMIN, "POST", "/requests/@policy/erase", body).status_code == 404


def test_an_erase_goes_on_when_the_emptying_cannot_be_planned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made, file = Mock(), _File()
    made.return_value.start.side_effect = [RuntimeError("no more threads"), None]
    monkeypatch.setattr(erase_traces.threading, "Timer", made)
    left = erase_traces.Traces(file)  # type: ignore[arg-type]
    left.words_left = False
    left.later("2026-12-23T10:00:00.000Z")
    assert not left.whole("2026-12-23T10:00:00.000Z")  # no page says that they are gone
    left.again(), left.again()  # every hour, and only when nothing is planned
    assert made.return_value.start.call_count == 2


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
    with write_tx(db) as tx:  # showing a reply on the ticket has no words of its own to miss
        done = intake_erase.erase_request(by(tx), "r1", 9, files=False)
        assert done == intake_erase.Stayed()
    assert not db.query("SELECT 1 FROM p_intake_texts WHERE text LIKE '%Later%'")


def holding(db: Database, word: str) -> set[str]:
    """Every column of every table that holds the word."""
    return {
        f"{table['name']}.{column}"
        for table in db.query("SELECT name FROM sqlite_schema WHERE type = 'table'")
        for row in db.query(f'SELECT * FROM "{table["name"]}"')  # noqa: S608
        for column in row.keys()  # noqa: SIM118 - a row gives its values
        if word in str(row[column])
    }


def accepted(db: Database, folder: Path) -> str:
    ask(db, folder)
    with write_tx(db) as tx:
        return by(tx, TRIAGER).accept(by(tx, TRIAGER).triage("r1").scope, "planned")


def test_a_comment_that_was_deleted_earlier_still_holds_the_words_after_an_erase(
    db: Database, tmp_path: Path
) -> None:
    """Deleting a comment only hides it. Whoever changes what stays here also looks at what the
    page says before an erase."""
    key = accepted(db, tmp_path)
    text = "A deleted secret: Wgeheim"
    body = {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": text}]}]}}  # fmt: skip
    row = comments.create_comment(db, None, key, actor_id=ADMIN.id, body=body, body_text=text)
    comments.delete_comment(db, None, str(row["id"]), actor_id=ADMIN.id)
    erase(db, revision=6)
    assert holding(db, "Wgeheim") == {
        "comments.body_json",
        "comments.body_text",
        "ticket_history.old",
    }
    newest = list_history(db, key)[1][0]
    assert newest == ({"commentId": row["id"], "text": text}, None)  # and the history gives it


def test_a_question_card_still_holds_its_words_after_an_erase(db: Database, tmp_path: Path) -> None:
    """The question, its choices and the answers, also when every comment of it was deleted."""
    key = accepted(db, tmp_path)
    with write_tx(db) as tx:
        change_roles(tx, "leader", "lead_agent")
    card = QuestionIn(question="Wask?", options=["Wpick", "Wleft"], multiple=True)
    grill.post_questions(
        db, None, key, actor_id="leader", questions=[card, "Else?"], addressee=ADMIN.id
    )
    grill.answer(db, None, key, 1, actor_id=ADMIN.id, chosen=["Wpick"])
    grill.answer(db, None, key, 2, actor_id=ADMIN.id, text="Wsaid")
    written = db.query("SELECT id FROM comments")
    assert len(written) == 5  # two questions, two answers, and the one that sums them up
    for row in written:
        comments.delete_comment(db, None, str(row["id"]), actor_id=ADMIN.id, is_admin=True)
    erase(db, revision=6)
    comment = {"comments.body_json", "comments.body_text", "ticket_history.old"}
    assert {word: holding(db, word) - comment for word in ("Wask", "Wpick", "Wleft", "Wsaid")} == {
        "Wask": {"ticket_grill.question"},
        "Wpick": {"ticket_grill.options", "ticket_grill.chosen"},
        "Wleft": {"ticket_grill.options"},
        "Wsaid": set(),
    }
    assert all(comment <= holding(db, word) for word in ("Wask", "Wpick", "Wleft", "Wsaid"))
    first = grill.read(db, key)["questions"][0]  # and the card on the ticket still shows them
    assert (first["question"], first["options"]) == ("Wask?", ["Wpick", "Wleft"])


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


def test_an_older_erase_counts_also_when_it_is_named_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """At a start the comments and Intake each name their first erase."""
    monkeypatch.setattr(erase_traces.threading, "Timer", lambda s, f: Mock(cancel=Mock()))
    file = _File()  # `Traces` does not keep it alive
    left = erase_traces.Traces(file)  # type: ignore[arg-type]
    left.words_left = False
    left.later("2026-12-23T10:00:00.000Z")
    left.later("2026-12-22T10:00:00.000Z")
    left.later()
    assert not left.whole("2026-12-22T10:00:00.000Z") and left.whole("2026-12-21T10:00:00.000Z")


def test_the_admins_hear_that_a_reader_is_in_the_way(db: Database, tmp_path: Path) -> None:
    ask(db, tmp_path)
    erase(db)
    intake_janitor._tell(db, "2026-01-01T00:00:00.000Z")  # noqa: SLF001
    [notice] = db.query("SELECT payload FROM events WHERE payload LIKE '%erase_waits%'")
    assert notice["payload"] == '{"recipientId":"ada","what":"erase_waits","key":null}'
