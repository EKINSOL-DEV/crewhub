"""CL-536 slice 6 (design note 6b step 0): the keys of a service install are made INSIDE the API process, by `service_provision.tick`. In memory: the database is
`:memory:`, the folder of key files is a fake that keeps the files in a dict, and nothing touches the disk. What is proven: the first tick makes the host key (with
its local enrolment and `host.id`) and the three agents' keys and waits for the lead; once the lead is named and the owner has an account the lead's agent key and
ADMIN key follow and the round is complete; a finished install does nothing; a key without a registration is never deleted by a later round and is `attention`; a
failed registration takes the key it made away again; the sweep the API runs ends when every key exists."""

import asyncio
import hashlib
import sqlite3
from pathlib import Path

import pytest

from crewhub_loops import service_provision as sp
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


class FakeStore:
    """`Keystore` over a dict: file name -> (bytes, mode, inode)."""

    def __init__(self) -> None:
        self.files: dict[str, tuple[bytes, int, int]] = {}
        self.notes: set[str] = set()
        self.inode = 100
        self.fail_after_make = False

    def key_state(self, filename: str) -> str:
        if filename not in self.files:
            return "absent"
        return "ok" if self.files[filename][1] == 0o400 else "bad"

    def exists(self, filename: str) -> bool:
        return filename in self.files

    def pending_exists(self, scope: str, name: str) -> bool:
        return f"{scope}-{name}" in self.notes

    def pending_start(self, scope: str, name: str) -> None:
        self.notes.add(f"{scope}-{name}")

    def pending_done(self, scope: str, name: str) -> None:
        self.notes.discard(f"{scope}-{name}")

    def make_key(self, scope: str, name: str) -> tuple[str, int]:
        filename = f"{scope}-{name}.key"
        if filename in self.files:
            raise FileExistsError(filename)
        body = (
            ("chh_" if scope == "host" else "chl_") + "k" * 43 + str(len(self.files))[:0]
        ).encode()
        body = body[:47] + f"{self.inode:04d}".encode()[:0]
        self.inode += 1
        self.files[filename] = (body, 0o400, self.inode)
        return hashlib.sha256(body + str(self.inode).encode()).hexdigest(), self.inode

    def remove_if_inode(self, filename: str, inode: int) -> str:
        if filename not in self.files:
            return "gone"
        if self.files[filename][2] != inode:
            return "other"
        del self.files[filename]
        return "removed"

    def write_private(self, filename: str, text: str) -> None:
        self.files[filename] = (text.encode(), 0o600, 0)

    def host_id(self) -> str | None:  # CL-725: the first line of `host.id` (never a key file)
        found = self.files.get("host.id")
        return None if found is None else found[0].decode().split("\n", 1)[0] or None


def database(*, lead: bool, owner: bool) -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        names = ["builder", "postman", "team-probe"] + (["crewhub-lead"] if lead else [])
        for name in names:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES (?, 's', 'lead', ?)",
                (name, 1 if name == "crewhub-lead" else 0),
            )
        if owner:
            conn.execute(
                f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
                (now,),
            )
            conn.execute(
                f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
                (now,),
            )
    return db


@pytest.fixture(autouse=True)
def the_owner_is_owner_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CHL_OWNER_USER_ID", OWNER_ID
    )  # `register_digest` reads the owner from a fresh Settings()


def live_scopes(db: Database, agent: str) -> set[str]:
    return {
        str(r["scope"])
        for r in db.query(
            "SELECT scope FROM agent_keys WHERE agent_id = ? AND revoked_at IS NULL", (agent,)
        )
    }


def test_the_first_round_makes_the_machine_and_the_agents_keys_and_waits_for_the_lead() -> None:
    db, store = database(lead=False, owner=False), FakeStore()
    first = sp.tick(db, store, "box")
    assert first.words == {
        "agent-builder.key": "made",
        "agent-postman.key": "made",
        "agent-team-probe.key": "made",
        "host-box.key": "made",
        "agent-lane-watch.key": "made",
        "the lead (not named yet)": "waiting",
    }
    assert first.waiting and not first.complete
    assert "host.id" in store.files and store.files["host.id"][0].decode().endswith("label=box\n")
    assert all(live_scopes(db, n) == {"agent"} for n in ("builder", "postman", "team-probe"))
    assert db.query_one("SELECT is_local FROM hosts WHERE label = 'box'")["is_local"] == 1
    assert not store.notes, "every note of an interrupted run is gone once the digest is registered"


def test_the_leads_keys_follow_when_the_lead_and_the_owner_exist_and_a_finished_install_does_nothing() -> (
    None
):
    db, store = database(lead=True, owner=False), FakeStore()
    waiting = sp.tick(db, store, "box")
    assert waiting.words["agent-crewhub-lead.key"] == "made"
    assert waiting.words["admin-crewhub-lead.key"] == "waiting", (
        "no owner account yet: the admin key is not made"
    )
    assert "admin-crewhub-lead.key" not in store.files, "the file that was made is taken away again"
    assert live_scopes(db, "crewhub-lead") == {"agent"}
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
    done = sp.tick(db, store, "box")
    assert done.words["admin-crewhub-lead.key"] == "made" and done.complete
    assert live_scopes(db, "crewhub-lead") == {"agent", "admin"}
    again = sp.tick(db, store, "box")
    assert again.idle, "every key is there: a round does nothing"
    assert (
        len(store.files) == 8
    )  # host key + host.id + builder, postman, team-probe, lane-watch, the lead's two


def test_a_key_that_is_not_known_to_the_api_is_attention_and_never_deleted() -> None:
    db, store = database(lead=False, owner=False), FakeStore()
    store.files["agent-postman.key"] = (
        b"x",
        0o400,
        7,
    )  # a key file whose registration this API does not hold
    result = sp.tick(db, store, "box")
    assert result.words["agent-postman.key"] == "attention" and result.attention
    assert "agent-postman.key" in store.files and live_scopes(db, "postman") == set()
    store.files["agent-team-probe.key"] = (b"x", 0o640, 8)  # wrong mode
    del store.files["agent-builder.key"]
    with db.write() as conn:
        conn.execute("DELETE FROM agent_keys WHERE agent_id = 'builder'")
    store.notes.add("agent-builder")  # a run that was cut after the note and before the key
    again = sp.tick(db, store, "box")
    assert (
        again.words["agent-team-probe.key"] == "attention" and "agent-team-probe.key" in store.files
    )
    assert "agent-builder.key" in store.files, (
        "the note belonged to no key file: it was cleared and the key made"
    )
    assert "agent-builder" not in store.notes


def test_a_registration_that_fails_takes_the_key_it_made_away_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, store = database(lead=False, owner=False), FakeStore()

    def refuse(self, name, digest, *, scope="agent", **_k):  # noqa: ANN001, ANN202
        raise sp.AgentKeyError("refused")

    monkeypatch.setattr(sp.AgentKeys, "register_digest", refuse)
    result = sp.tick(db, store, "box")
    assert result.words["agent-builder.key"] == "attention"
    assert not [f for f in store.files if f.startswith("agent-")], (
        "no key file stays without its registration"
    )
    assert not store.notes


def test_the_database_error_is_a_word_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    db, store = database(lead=False, owner=False), FakeStore()

    def broken(self, name, digest, **_k):  # noqa: ANN001, ANN202
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sp.AgentKeys, "register_digest", broken)
    assert sp.tick(db, store, "box").words["agent-postman.key"] == "attention"


def test_the_task_ticks_until_every_key_exists_then_ends() -> None:
    db, store = database(lead=True, owner=False), FakeStore()
    naps: list[float] = []

    async def nap(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 1:  # the owner makes the account between the first and the second round
            now = now_iso()
            with db.write() as conn:
                conn.execute(
                    f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
                    (now,),
                )
                conn.execute(
                    f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
                    (now,),
                )

    result = asyncio.run(sp.run(db, lambda: store, "box", interval=5.0, sleep=nap))
    assert result.complete and naps == [5.0], "one wait for the account, then the task is over"
    assert live_scopes(db, "crewhub-lead") == {"agent", "admin"}


def test_the_jobs_are_told_to_start_only_when_the_machines_and_the_agents_keys_exist(
    tmp_path,
) -> None:  # noqa: ANN001
    """First install: the job units wait for `run/keys-ready`, which the API puts in place after the round in which the host key and the three agents' keys exist; not before, and not
    for the lead's keys (those wait for the owner). A restart of the API drops a file of an earlier run."""
    db, store = database(lead=False, owner=False), FakeStore()
    seen: list[bool] = []
    naps = {"n": 0}

    async def nap(_s: float) -> None:
        naps["n"] += 1
        if naps["n"] == 1:
            store.files["agent-builder.key"] = (
                b"x",
                0o640,
                1,
            )  # a key that is not fit: the round says `attention`
        if naps["n"] == 2:
            del store.files["agent-builder.key"]
            with db.write() as conn:
                conn.execute("DELETE FROM agent_keys WHERE agent_id = 'builder'")
        if naps["n"] > 4:
            raise RuntimeError("the task must have ended")

    def on_tick(result: sp.Tick) -> None:
        seen.append(sp.jobs_ready(result, "box"))
        if seen[-1]:
            sp.write_ready(tmp_path)

    # no lead is named, so the task would tick for ever: the fourth wait ends the test
    with pytest.raises(RuntimeError):
        asyncio.run(sp.run(db, lambda: store, "box", interval=5.0, sleep=nap, on_tick=on_tick))
    assert seen[0] is True, (
        "the first round made them all: the jobs may start while the lead is still not named"
    )
    first = sp.tick(db, FakeStore(), "box")
    assert sp.jobs_ready(first, "box")
    assert not sp.jobs_ready(
        sp.Tick(words={**first.words, "agent-postman.key": "attention"}), "box"
    )
    assert not sp.jobs_ready(sp.Tick(words={**first.words, "host-box.key": "waiting"}), "box")
    assert not sp.jobs_ready(sp.Tick(words={}), "box")
    ready = tmp_path / sp.READY_FILE
    assert ready.is_file() and ready.stat().st_mode & 0o777 == 0o600
    sp.clear_ready(tmp_path)
    sp.clear_ready(tmp_path)  # nothing there: no error
    assert not ready.exists()


def test_after_a_restore_into_another_database_the_host_key_is_attention_and_the_jobs_wait() -> (
    None
):
    """CL-725: the service enrolled its host in its own database; a restore put ANOTHER database in place (a backup of another install, which
    may hold a host of the SAME label with another key). The host key is then `attention`, not `kept`, and the jobs wait; nothing is made,
    replaced or removed. A host key the owner revoked is `attention` too (it was `kept`, and the host watch got 401)."""
    first_db, store = database(lead=False, owner=False), FakeStore()
    assert sp.tick(first_db, store, "box").words["host-box.key"] == "made"
    files_before = dict(store.files)
    restored = database(lead=False, owner=False)
    sp.HostKeys(restored).enroll(
        "box", "a" * 64, local=True
    )  # the other install's host, same label
    after = sp.tick(restored, store, "box")
    assert after.words["host-box.key"] == "attention"
    assert not sp.jobs_ready(after, "box")
    assert all(store.files[k] == v for k, v in files_before.items()), (
        "no key file was replaced or removed"
    )

    with first_db.write() as conn:
        conn.execute("UPDATE host_keys SET revoked_at = ?", (now_iso(),))
    assert sp.tick(first_db, store, "box").words["host-box.key"] == "attention"


INSTALL = "0123456789abcdef0123"  # the service's install id (its manifest's), as the API passes it to the key task


def test_each_file_the_service_makes_is_recorded_with_the_digest_it_registered_and_nothing_else_is() -> (
    None
):
    """CL-762 (second half): the record the purge reads. Every key file this round MAKES gets one row with the digest the round registered (the sha256 of
    the bytes the store wrote) and THIS install's id, `host.id` with the sha256 of its text; a key file that was already there and is not known
    (`attention`) gets none; a later round that only keeps the keys changes no row; without an install id (no service install) nothing is recorded."""
    db, store = database(lead=False, owner=False), FakeStore()
    store.files["agent-postman.key"] = (
        b"x",
        0o400,
        7,
    )  # not this service's: attention, never recorded
    sp.tick(db, store, "box", INSTALL)
    rows = {
        str(r["file_name"]): (str(r["sha256"]), str(r["install_id"]))
        for r in db.query("SELECT file_name, sha256, install_id FROM service_key_files")
    }
    registered = {
        f"agent-{r['agent_id']}.key": str(r["digest"])
        for r in db.query(
            "SELECT agent_id, digest FROM agent_keys WHERE scope = 'agent' AND revoked_at IS NULL"
        )
    }
    host = db.query_one(
        "SELECT k.digest FROM host_keys k JOIN hosts h ON h.id = k.host_id WHERE h.label = 'box'"
    )
    assert set(registered) == {"agent-builder.key", "agent-team-probe.key", "agent-lane-watch.key"}
    assert rows == {
        name: (digest, INSTALL)
        for name, digest in {
            **registered,
            "host-box.key": str(host["digest"]),
            "host.id": hashlib.sha256(store.files["host.id"][0]).hexdigest(),
        }.items()
    }
    before = db.query(
        "SELECT file_name, sha256, install_id, made_at FROM service_key_files ORDER BY file_name"
    )
    sp.tick(db, store, "box", INSTALL)
    assert (
        db.query(
            "SELECT file_name, sha256, install_id, made_at FROM service_key_files ORDER BY file_name"
        )
        == before
    )
    bare, bare_store = database(lead=False, owner=False), FakeStore()
    sp.tick(bare, bare_store, "box")
    assert bare.query("SELECT 1 FROM service_key_files") == []


def test_a_key_whose_record_fails_is_not_made_keeps_its_note_and_is_made_again_next_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outside review round 1 on #1669 (P2): the row is written right after the file is made and BEFORE the key is registered. A row that cannot be written: the key
    is not registered, the file this round made goes again (by its inode), the run's note STAYS, and the word is `attention`; the next round clears the
    note and makes the key, now recorded. No registered key of this service is ever unrecorded."""
    db, store = database(lead=False, owner=False), FakeStore()
    real = sp.record_made
    monkeypatch.setattr(
        sp,
        "record_made",
        lambda db_, name, digest, install: (
            False if name == "agent-builder.key" else real(db_, name, digest, install)
        ),
    )
    first = sp.tick(db, store, "box", INSTALL)
    assert first.words["agent-builder.key"] == "attention"
    assert (
        "agent-builder.key" not in store.files and "agent-builder" in store.notes
    )  # the note stays
    assert live_scopes(db, "builder") == set()  # never registered
    monkeypatch.setattr(sp, "record_made", real)
    again = sp.tick(db, store, "box", INSTALL)
    assert again.words["agent-builder.key"] == "made" and "agent-builder" not in store.notes
    assert live_scopes(db, "builder") == {"agent"}
    assert (
        db.query_one(
            "SELECT install_id FROM service_key_files WHERE file_name = 'agent-builder.key'"
        )["install_id"]
        == INSTALL
    )


def test_the_lane_watch_gets_its_agent_and_key_and_never_holds_the_jobs_back(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """CL-776 (trap 1 of the plan note; outside review round 1 on #1694): a service database has no `lane-watch` agent (the generic profile is read only on a
    fresh database). The round makes the row (role `probe`) and then the key. A principal of that name the task did not make (a person, or an
    agent made by hand as on production) is LEFT: no key, no change, and the round can still complete. ANY error of the lane watch's step (the row,
    a file of its key) is `attention`, warned once per change, and the jobs' readiness (`keys-ready`: the host watch and the postman) is judged as
    without it."""
    db, store = database(lead=False, owner=False), FakeStore()
    first = sp.tick(db, store, "box")
    assert first.words["agent-lane-watch.key"] == "made"
    assert live_scopes(db, "lane-watch") == {"agent"}
    row = db.query_one(
        "SELECT role, herdr_session, external FROM agents WHERE principal_id = 'lane-watch'"
    )
    assert (row["role"], row["herdr_session"], row["external"]) == ("probe", "default", 0)
    assert sp.tick(db, store, "box").words["agent-lane-watch.key"] == "kept"

    now = now_iso()
    for kind in ("user", "agent"):  # a person of that name; an enabled probe agent made by hand
        theirs, theirs_store = database(lead=False, owner=False), FakeStore()
        with theirs.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('lane-watch', ?, 'Someone', ?)",
                (kind, now),
            )
            if kind == "agent":
                conn.execute(
                    "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lane-watch', 'acme', 'probe')"
                )
        result = sp.tick(theirs, theirs_store, "box")
        assert result.words["agent-lane-watch.key"] == "left", kind
        assert (
            "agent-lane-watch.key" not in theirs_store.files
            and live_scopes(theirs, "lane-watch") == set()
        )
        assert not result.attention and sp.jobs_ready(result, "box")

    class NoNoteForLaneWatch(FakeStore):
        def pending_start(self, scope: str, name: str) -> None:
            if name == "lane-watch":
                raise PermissionError("the secrets folder refused the note")
            super().pending_start(scope, name)

    broken_file = sp.tick(database(lead=False, owner=False), NoNoteForLaneWatch(), "box")
    assert broken_file.words["agent-lane-watch.key"] == "attention"
    assert sp.jobs_ready(broken_file, "box") and sp.jobs_attention(broken_file, "box") == []

    def broken(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("crewhub_loops.domain.agent_admin.create_agent_rows", broken)
    caplog.set_level("WARNING", logger=sp.log.name)
    caplog.clear()  # the file error above was said once already; this is a new failure
    locked = database(lead=False, owner=False)
    for _ in range(3):
        failed = sp.tick(locked, FakeStore(), "box")
        assert failed.words["agent-lane-watch.key"] == "attention"
        assert sp.jobs_ready(failed, "box") and sp.jobs_attention(failed, "box") == []
    said = [r for r in caplog.records if "lane watch" in r.getMessage()]
    assert len(said) == 1, "a failure that lasts is warned once, not every round"


LANE_KEY = f"agent-{sp.LANE_WATCH_AGENT}.key"


@pytest.fixture
def run_folder(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """CL-843: the run folder's readiness files, in a dict (name -> text)."""
    files: dict[str, str] = {}
    monkeypatch.setattr(
        sp, "_put_marker", lambda _folder, name, text: files.__setitem__(name, text)
    )
    monkeypatch.setattr(sp, "clear_lane_ready", lambda _folder: files.pop(sp.LANE_READY_FILE, None))
    return files


def test_lane_ready_says_only_a_key_this_api_knows_and_is_withdrawn_when_it_no_longer_is(
    run_folder: dict[str, str],
) -> None:
    lane = sp.LaneReadiness(Path("/run"), "run-7")
    seen = []
    for word in ("attention", "left", "made", "attention", "kept"):
        assert lane.update(sp.Tick(words={LANE_KEY: word}))
        seen.append(run_folder.get(sp.LANE_READY_FILE))
    assert seen == [None, None, "run-7", None, "run-7"]
    assert lane.update(sp.Tick(words={"agent-builder.key": "made"}))  # a round with no lane word
    assert sp.LANE_READY_FILE not in run_folder


def test_a_failed_lane_ready_write_is_said_once_and_tried_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    written: list[str] = []
    failures = [OSError(28, "no space"), OSError(28, "no space")]

    def put(_folder: Path, name: str, text: str) -> None:
        if failures:
            raise failures.pop()
        written.append(f"{name}={text}")

    monkeypatch.setattr(sp, "_put_marker", put)
    lane = sp.LaneReadiness(Path("/run"), "run-7")
    made = sp.Tick(words={LANE_KEY: "made"})
    assert [lane.update(made) for _ in range(3)] == [False, False, True]
    assert written == [f"{sp.LANE_READY_FILE}=run-7"]
    warnings = [
        r.getMessage() for r in caplog.records if "lane watcher's readiness" in r.getMessage()
    ]
    assert warnings == ["provision: the lane watcher's readiness could not be written (OSError)"]
