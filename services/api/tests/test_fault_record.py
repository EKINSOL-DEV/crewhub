"""When the server fails on a change it says whether something may have been saved. "Nothing was saved" is said only when that
is certain; a read keeps its old sentence. Everything in memory."""

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import crewhub_loops
from crewhub_loops import fault_record
from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.api.main import _RequestWorkers
from crewhub_loops.auth import setup_token
from crewhub_loops.auth.service import AuthService
from crewhub_loops.db.connection import Database, commit_guard, delegated_in_flight, plugin_writer
from crewhub_loops.domain import plugin_checks
from crewhub_loops.plugins.http import plugin_client
from crewhub_loops.shutdown import DatabaseWorkers, _request, run_daemon
from owner_id import OWNER_ID
from reaches_out import roads, unmarked
from test_desktop_sharing import _client

PACKAGE = Path(crewhub_loops.__file__).parent
NOTHING = "fault_nothing_saved"
MAYBE = "fault_maybe_saved"
ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture
def db() -> Iterator[Database]:
    database = Database(":memory:")
    with database.exclusive("a private in-memory database for this test") as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE links (note INTEGER REFERENCES notes DEFERRABLE INITIALLY DEFERRED)"
        )
    yield database
    database.close()


def before(db: Database) -> None:
    pass


def inside(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1)")
        raise RuntimeError("inside the write")


def after(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1)")


def at_the_commit(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO links VALUES (7)")  # there is no note 7: COMMIT refuses


def ended_by_sqlite(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO notes VALUES (1)")
        conn.execute("INSERT OR ROLLBACK INTO notes VALUES (1)")


def raw(db: Database) -> None:
    with db.exclusive("a test of the raw connection") as conn:
        conn.execute("INSERT INTO notes VALUES (1)")


def a_file(db: Database) -> None:
    fault_record.outside()


@pytest.mark.parametrize(
    ("work", "code", "kept"),
    [
        (before, NOTHING, 0),
        (inside, NOTHING, 0),
        (after, MAYBE, 1),
        (at_the_commit, MAYBE, 0),
        (ended_by_sqlite, MAYBE, 0),
        (raw, MAYBE, 1),
        (a_file, MAYBE, 0),
    ],
)
def test_a_fault_says_whether_something_may_be_saved(
    db: Database, work: Callable[[Database], None], code: str, kept: int
) -> None:
    app = FastAPI()
    app.state.chl = SimpleNamespace(db=db)
    install_error_handlers(app)
    app.add_middleware(_RequestWorkers)

    def route() -> None:  # not async: it runs in a thread of its own, as most routes do
        work(db)
        raise RuntimeError("after the work")

    app.add_api_route("/api/x", route, methods=["GET", "POST"])
    client = TestClient(app, raise_server_exceptions=False)
    answer = client.post("/api/x")
    assert (answer.status_code, answer.json()["error"]["code"]) == (500, code)
    assert len(db.query("SELECT id FROM notes")) == kept
    if work is before:
        assert client.get("/api/x").json()["error"]["code"] == "internal_error"


def test_a_note_that_fails_changes_no_write_and_makes_nothing_certain(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        def get(self) -> None:
            raise RuntimeError("the note failed")

    monkeypatch.setattr(fault_record, "_failed", [])
    monkeypatch.setattr(fault_record, "_current", Broken())
    after(db)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        after(db)
    assert len(db.query("SELECT id FROM notes")) == 1
    state = {fault_record.KEY: fault_record.Record()}
    assert fault_record.answer("POST", state)[0] == MAYBE
    monkeypatch.undo()
    assert fault_record.answer("POST", state)[0] == NOTHING
    assert fault_record.answer("POST", {})[0] == MAYBE  # no record: nobody watched


def test_a_note_that_belongs_to_nobody_makes_every_request_of_that_moment_doubt(
    db: Database,
) -> None:
    """A thread that lost its request cannot say whose change it was."""
    earlier, record = fault_record.Record(), fault_record.Record()
    assert fault_record.answer("POST", {fault_record.KEY: record})[0] == NOTHING
    worker = Thread(target=after, args=(db,))
    worker.start()
    worker.join()
    assert [r.certain() for r in (earlier, record, fault_record.Record())] == [False, False, True]


def test_a_fault_after_the_first_account_was_saved_does_not_say_that_nothing_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def late(*_: object) -> None:
        raise RuntimeError("after the save")

    app = _client(tmp_path, monkeypatch, True)
    client = TestClient(next(app).app, base_url=ORIGIN, raise_server_exceptions=False)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    monkeypatch.setattr(AuthService, "issue_device_token", late)
    account = {"id": OWNER_ID, "name": "Owner", "password": "a long enough password"}
    answer = client.post(
        "/api/setup/admin",
        json={"token": setup_token.issue(db)[0], **account},
        headers={"Origin": ORIGIN},
    )
    assert (answer.status_code, answer.json()["error"]["code"]) == (500, MAYBE)
    assert [row["principal_id"] for row in db.query("SELECT principal_id FROM users")] == [OWNER_ID]
    app.close()


CONTEXT = (commit_guard, delegated_in_flight, plugin_writer, _request)  # besides the record


def _submit(work: Callable[[], bool]) -> None:
    with ThreadPoolExecutor(1) as pool:
        DatabaseWorkers().submit(pool, work).result()
        assert pool.submit(fault_record._current.get).result() is None  # nothing stays behind


def _bounded(work: Callable[[], bool]) -> None:
    plugin_checks.bounded(work, plugin_checks.deadline() + 5)


@pytest.mark.parametrize(
    ("road", "whole"),
    [
        (_submit, False),
        (_bounded, False),
        (lambda work: asyncio.run(run_daemon(work)), True),
        (lambda work: asyncio.run(DatabaseWorkers().run_sync(work)), True),
        (lambda work: asyncio.run(DatabaseWorkers().run_in_threadpool(work)), True),
        (lambda work: asyncio.run(asyncio.to_thread(work)), True),
    ],
    ids=["submit", "bounded", "run_daemon", "run_sync", "in_threadpool", "to_thread"],
)
def test_the_record_goes_along_to_another_thread(
    road: Callable[[Callable[[], bool]], None], whole: bool
) -> None:
    """The two bare roads take the record only: their work can live longer than the request."""
    scope: dict[str, Any] = {"method": "POST"}
    seen: list[object] = []

    def work() -> bool:
        fault_record.unsure()
        seen.extend(value.get(None) for value in CONTEXT)
        return True

    def request() -> None:
        for value in CONTEXT:
            value.set("of the request")  # type: ignore[arg-type]
        with fault_record.recording(scope):
            road(work)

    copy_context().run(request)
    assert scope["state"][fault_record.KEY].unsure
    assert seen == ["of the request" if whole else None] * len(CONTEXT)


# Functions that reach past the database and do not say so themselves, with the reason. A new one needs a reason that holds.
START = "the start or the stop, or a command line: no request"
OWN = "a task or thread of the server itself, with its own counts or keys: no request"
READS = "it only reads"
SILENT = {
    "api/routers/health.py": {"_connects": READS},
    "auth/agents_cli.py": {"open_for_import": START},
    "auth/permission_observer.py": {
        "Observer._open": OWN,
        "Observer._open_reader": READS,
        "read_observed": READS,
    },
    "auth/role_counts.py": {"RoleCounts._open": OWN, "read_counts": READS},
    "auth/write_boundary_record.py": {
        "Recorder._open": OWN,
        "Recorder._open_windows": OWN,
        "read_record": READS,
    },
    "backup.py": {"backup": START},
    "backup_gate.py": {"migrate": START},
    "checked_copy.py": {"_remove_half": START, "born": READS, "copy": START, "read_only": READS},
    "db/connection.py": {"Database.__init__": "the database itself: `write` and `exclusive` note"},
    "db/drain.py": {"main": START},
    "domain/boundary_list.py": {"_beside": READS},
    "domain/journal_days.py": {"_sum": READS},
    "earlier_copies.py": {"_no_account": READS},
    "healthcheck.py": {"_UnixConnection.connect": READS, "check_tcp": READS},
    "logscrub.py": {"pump.writer": "the log of the process, a program of its own"},
    "migration_copy.py": dict.fromkeys(("_remove", "close_set", "make"), START) | {"_state": READS},
    "operations_check.py": {"main": START},
    "owner_lock.py": dict.fromkeys(
        ("_open_folder", "_write_marker", "_write_record", "take"), START
    ),
    "plugins/check.py": {"_open": START},
    "plugins/http.py": {"plugin_client": "asks nobody yet: its `guard` marks at each request"},
    "plugins/migration_trial.py": {"run": START},
    "seed/importer.py": {"plan_readonly": READS},
    "serve.py": dict.fromkeys(
        ("_take_lock", "bind_unix", "prepare_parent", "prepare_socket_path", "unlink_if_same"),
        START,
    )
    | {"refuse_newer_database": READS},
    "service_handoff.py": {"wait_for_launchd": START},
    "service_keys.py": dict.fromkeys(
        ("_install", "open_secrets", "pending_done", "remove_if_inode", "write_private"), OWN
    ),
    "service_provision.py": dict.fromkeys(
        ("clear_attention", "clear_ready", "write_attention", "write_ready"), OWN
    ),
    # this file also runs as a plain script, without the package. The picture it looks at is a file that `store.open_tmp` made
    "uploads/decode_worker.py": {
        "DecodeWorker.__init__": "after `store.open_tmp`, which marks",
        "_rss_ps": READS,
        "_write_thumb": "in the other program, in the file of `store.open_tmp`",
    },
    "uploads/janitor.py": {"_let_go_day": OWN, "sweep": OWN},
}
# Who takes `Database.exclusive`: the start, the stop, the command line and timers of the server itself. No request that changes something.
RAW_CONNECTION = {
    "api/main.py",
    "auth/agents_cli.py",
    "auth/cli_common.py",
    "auth/owner_name.py",
    "database_file.py",  # a timer of its own, outside any request: the copy of a database whose file is gone
    # a timer of its own that only empties the write-ahead file, outside any request
    "domain/erase_traces.py",
    "domain/export.py",  # a database in memory of its own
    "domain/journal_days.py",  # a timer of its own, the start and the stop: outside any request
    "migration_copy.py",
    "plugins/migration_trial.py",  # on a copy, from the command line
    "seed/config_loader.py",  # a database in memory of its own
    "seed/features.py",
    "serve.py",
}
# Every road to another thread or task, and why a fault still tells the truth. A new one needs a reason that holds.
TRIED = "the record goes along: tried below"
TASK = "a task gets a copy of the context, so the record goes along"
AFTER = "starts work only after something that marks"
ROADS = {
    "api/main.py": {"create_app.lifespan": START},
    "api/routers/auth.py": {"<module>": TRIED},
    "api/routers/desktop_sharing.py": {"_unsplit": TASK},
    "api/routers/reports.py": {"export_reports": "after the answer: it removes the sent file"},
    "api/routers/setup.py": {"<module>": TRIED},
    "api/routers/tickets.py": dict.fromkeys(
        ("add_ticket_link", "create_ticket", "get_ticket"), "after the answer: it asks for a title"
    ),
    "auth/permission_observer.py": {"Observer._start": OWN},
    "auth/role_counts.py": {"RoleCounts.start": OWN},
    "auth/write_boundary_record.py": {"Recorder.start": OWN},
    "domain/beside.py": {"Beside._started": OWN},
    "domain/claude_install.py": {
        "_Watchdog.__init__": "it only closes a connection",
        "start": AFTER,
    },
    "domain/desktop_assistant.py": {"start": AFTER},
    "domain/erase_traces.py": {"Traces._start": OWN},
    "domain/in_time.py": {"InTime.ask": OWN},
    "domain/plugin_checks.py": {"bounded": TRIED},
    "domain/reader_log.py": {"_count": OWN},
    "domain/watchdog_shadow.py": {"Shadow.start": OWN},
    "links/service.py": {"LinksService.kick": TASK},
    "logscrub.py": {"pump": "the log of the process, a program of its own"},
    "plugins/loader.py": {
        "_timer_worker": OWN,
        "_unload_worker": START,
        "start_plugin_timers": START,
    },
    "serve.py": {"close_sharing": START},
    "sharing_port.py": {"SharingPort._open": "the port's own server, after `outside()`"},
    "shutdown.py": {
        "DatabaseWorkers.start_daemon": "each caller has marked: it stands in this list itself",
        "process_pool": TRIED,
        "run_daemon": TRIED,
    },
    "uploads/decode_worker.py": {"DecodeWorker._spawn": "it only reads what the program says"},
    "uploads/janitor.py": {"Janitor.__init__": OWN},
    "uploads/service.py": {"UploadService.commit_file.abandoned": AFTER},
    "watchdog/runner.py": {"Watchdog.__init__": OWN},
}
ROOT = PACKAGE.parents[3]
GROUPS = 40  # the same work in parts: each stays short


@pytest.mark.parametrize("group", range(GROUPS))
def test_every_reach_past_the_database_and_every_road_to_another_thread_is_known(
    group: int,
) -> None:
    files = {p.relative_to(PACKAGE).as_posix(): p for p in PACKAGE.rglob("*.py")}
    files |= {p.relative_to(ROOT).as_posix(): p for p in (ROOT / "plugins").rglob("*.py")}
    assert set(SILENT) | set(ROADS) <= set(files) and any(
        name.startswith("plugins/git/") for name in files
    )
    raw = set()
    for name in sorted(files)[group::GROUPS]:
        source = files[name].read_bytes()
        assert unmarked(source) == set(SILENT.get(name, ())), name
        assert roads(source) == set(ROADS.get(name, ())), name
        if b".exclusive(" in source:
            raw.add(name)
    assert raw == RAW_CONNECTION & set(sorted(files)[group::GROUPS])


def test_a_plugins_own_request_marks_and_making_its_client_does_not() -> None:
    record = fault_record.Record()
    token = fault_record._current.set(record)
    try:
        answers = httpx.MockTransport(lambda request: httpx.Response(200))
        with plugin_client("a-plugin", ["example.com"], answers) as client:
            assert not record.unsure
            assert client.get("https://example.com/").status_code == 200
        assert record.unsure
    finally:
        fault_record._current.reset(token)


def test_one_forgotten_place_in_a_file_that_marks_others_is_seen() -> None:
    lines = (PACKAGE / "uploads" / "store.py").read_text(encoding="utf-8").splitlines()
    marks = [i for i, line in enumerate(lines) if line.strip() == "outside()"]
    forgotten = [unmarked("\n".join(lines[:i] + lines[i + 1 :]).encode()) for i in marks]
    assert sorted(name for names in forgotten for name in names) == [
        "_ensure_dir",
        "_move",
        "commit",
        "discard",
        "ensure_root",
        "mark_intake",
        "open_tmp",
        "prune_aside",
        "sweep_tmp",
    ]


REACHING = """asyncio.create_subprocess_exec("x") | shutil.copy(a, b) | shutil.move(a, b) | a.rename(b) | a.replace(b) | open(a, "w")
open(a, mode=m) | a.open("ab") | tempfile.mkstemp() | os.open(a, os.O_RDWR) | os.open(a, flags) | MADE(a) | urlopen(a) | a.touch()
hand(over=os.unlink) | run_sync(a.unlink) | HERE.unlink() | HERE.rename(b) | hand(a.touch) | hand(over=a.replace)
b = a.unlink | b = [a.touch] | return a.rename | hand(a.unlink if b else None)"""
QUIET = """open(a) | open(a, "rb") | a.open() | "a".replace("a", "b") | seen.touch(a) | hand(a.open) | b = a.touched"""


def test_the_search_knows_each_form() -> None:
    head = (
        "import asyncio, os, shutil, tempfile\nfrom subprocess import run\nfrom urllib.request import urlopen\nMADE = run\n"
        "from crewhub_loops.fault_record import outside\nfrom elsewhere import HERE\n"
    )

    def seen(*body: str) -> bool:
        return unmarked((head + "def f(a, b):\n    " + "\n    ".join(body)).encode()) == {"f"}

    forms = [form.strip() for form in REACHING.replace("\n", "|").split("|")]
    assert [form for form in forms if not seen(form)] == []
    assert [form for form in forms if seen("outside()", form)] == []
    assert seen("a.unlink()", "outside()")  # too late
    assert seen("def g():", "    outside()", "a.unlink()")  # only an inner function says it
    assert [form for form in QUIET.split(" | ") if seen(form)] == []
    assert not seen("os.open(a, os.O_RDONLY | os.O_CLOEXEC)")


def test_the_search_knows_each_road_to_another_thread_or_task() -> None:
    head = "import asyncio, threading\nfrom concurrent.futures import ThreadPoolExecutor as Pool\n"
    forms = (
        "threading.Thread(target=a) | threading.Timer(1, a) | Pool(2) | asyncio.create_task(a()) | asyncio.ensure_future(a())"
        " | loop.create_task(a()) | loop.run_in_executor(None, a) | group.start_soon(a) | jobs.add_task(a) | w.start_daemon('x', a)"
    ).split(" | ")
    assert (
        [f for f in forms if roads(f"{head}def f(a):\n    {f}".encode()) != {"f"}]
        == []
        == sorted(roads(f"{head}def f(a):\n    a.start(threading.Lock())".encode()))
    )


def test_the_other_database_files_hold_the_servers_own_counts() -> None:
    """Never somebody's change, so they are not outside. A new file in that list has to be judged."""
    listed = (ROOT / "scripts" / "write-other-databases.txt").read_text(encoding="utf-8")
    files = {line.split("|")[2].strip() for line in listed.splitlines() if line.count("|") == 2}
    assert files == {"permission-observer.db", "role-counts.db", "write-boundary.db"}
