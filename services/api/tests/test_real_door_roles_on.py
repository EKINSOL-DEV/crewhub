"""CL-853: the owner puts the project roles on Log and turns them on. Over the real door. One thing
missing refuses, the answer says which, and then nothing at all is written."""

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import role_counts
from crewhub_loops.domain import (
    audit,
    features,
    journal_days,
    project_access,
    roles_open,
    roles_switch,
    write_journal,
)
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import fit
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID
from test_real_door_roles_off import _away, _events, _lines, _stored, _switch, _tables_back

BEFORE_THE_ROLES = "the switch is tried from every stand, also from before the first filling"
pytestmark = pytest.mark.usefixtures("full_schema")  # a 400 answer asks for the schema

__all__ = ["_tables_back"]  # the fixture that puts the tables back, for this module too

ON = "/api/project-access/enforcing"
BOUNDARY = "agent_write_boundary"
Turn = Callable[..., Any]
JUDGED = journal_days.judged
READ_COUNTS = role_counts.read_counts
REAL_LIST = roles_open.OPEN  # as it stands in the code; most tests here put another in its place


def _boundary(db: Any, stored: str | None) -> None:
    with db.write() as conn:
        conn.execute("DELETE FROM global_features WHERE key=?", (BOUNDARY,))
        if stored is not None:
            conn.execute(
                "INSERT INTO global_features (key,value,updated_at,updated_by) VALUES (?,?,'t',?)",
                (BOUNDARY, stored, OWNER_ID),
            )


def _first_versions(db: Any) -> None:
    with db.write() as conn:
        for project in project_access.without_history(db):
            conn.execute(
                "INSERT INTO project_access_revisions"
                " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
                " VALUES (?,1,'seed1','seed',?,'t')",
                (project, OWNER_ID),
            )


def _project(db: Any, slug: str) -> None:
    """As a program of before the project roles makes one."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES (?,?,?,?,'loop-lead','t','t')",
            (f"pr_{slug}", slug, slug[:3].upper(), slug),
        )


def _journal(monkeypatch: pytest.MonkeyPatch, **changed: Any) -> None:
    """What the write journal says about its days: all is well, but for `changed`."""
    found = {"good": 1, "uncovered": 0, "setup": 0, "last": None, "stopped": None, "why": None}
    found |= {"differs": None, "too_slow": False, "enough": not changed} | changed
    said = journal_days.Judged(**found)
    monkeypatch.setattr(roles_switch.journal_days, "judged", lambda _: said)


@pytest.fixture
def ready(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Everything is right for On: each test takes one thing away."""
    _switch(real_door.db, '"log"')
    _boundary(real_door.db, '"on"')
    _first_versions(real_door.db)
    monkeypatch.setattr(roles_open, "OPEN", ())
    monkeypatch.setattr(roles_switch, "days_on_log", lambda *_: 1)
    _journal(monkeypatch)
    return real_door


@pytest.fixture
def turn(real_door: Any) -> Turn:
    owner = real_door.session(OWNER_ID)

    def ask(to: str = "on", revision: int | None = None) -> Any:
        now = roles_switch.revision(real_door.db) if revision is None else revision
        body = {"to": to, "revision": now}
        return owner.post(ON, json=body, headers={"origin": real_door.origin})

    return ask


def _all(db: Any) -> tuple[Any, ...]:
    rows = db.query("SELECT * FROM global_features ORDER BY key")
    return ([tuple(r) for r in rows], _lines(db), _events(db))


def _refused(door: Any, turn: Turn, *ids: str, to: str = "on") -> str:
    before = _all(door.db)
    answer = turn(to)
    error = answer.json()["error"]
    assert (answer.status_code, error["code"]) == (409, "conflict"), error
    assert error["detail"]["reason"] == "roles_not_ready"
    assert [m["id"] for m in error["detail"]["missing"]] == list(ids)
    assert all(m["sentence"] in error["message"] for m in error["detail"]["missing"])
    assert _all(door.db) == before
    return str(error["message"])


def test_on_goes_through_when_nothing_is_missing(ready: Any, turn: Turn) -> None:
    db = ready.db
    before = roles_switch.revision(db)
    answer = turn()
    assert (answer.status_code, answer.json()) == (200, {"position": "on", "revision": before + 1})
    assert _stored(db) == "true" and project_access.position(db) == "on"
    assert _lines(db) == [
        {"by": OWNER_ID, "what": "log -> on", "revision": before + 1, "value": True}
    ]
    assert _events(db) == 1


def test_on_is_refused_to_everybody_but_the_owner_on_the_page(ready: Any) -> None:
    owner = ready.session(OWNER_ID)
    origin = {"origin": ready.origin}
    before = _all(ready.db)
    for to, tick in (("log", {}), ("on", {}), ("on", A_TICK)):
        body = {"to": to, "revision": roles_switch.revision(ready.db), **tick}
        said = {
            "nobody": ready.anonymous().post(ON, json=body, headers=origin),
            "another admin": ready.session("ann").post(ON, json=body, headers=origin),
            "a member": ready.session("mia", "member").post(ON, json=body, headers=origin),
            "the admin key": ready.key("x", scope="admin").post(ON, json=body),
            "an agent": ready.key("mate").post(ON, json=body),
            "a terminal login": ready.login(owner).post(ON, json=body),
            "without the page": owner.post(ON, json=body),
        }
        codes = {who: (r.status_code, r.json()["error"]["code"]) for who, r in said.items()}
        assert codes.pop("nobody") == (401, "unauthenticated")
        assert codes.pop("another admin") == (403, "owner_only")
        assert codes.pop("without the page") == (403, "origin_required")
        assert {status for status, _ in codes.values()} == {403}, codes
    assert _all(ready.db) == before


@pytest.mark.parametrize("operation", ["roles.on", "roles.log", "roles.off", "features.global"])
def test_neither_route_can_be_asked_for_on_a_card(ready: Any, operation: str) -> None:
    asked = ready.login(ready.session(OWNER_ID)).post(
        "/api/owner-requests", json={"operation": operation, "payload": {}}
    )
    assert asked.status_code == 400


def test_the_write_itself_asks_for_the_owner_too(ready: Any) -> None:
    ready.session("ann")
    for who, why in product(("ann", "loop-lead", "system"), (None, WHY)):
        with pytest.raises(ApiError) as no:
            roles_switch.turn(
                ready.db,
                None,
                "on",
                expected=roles_switch.revision(ready.db),
                actor_id=who,
                owner_user_id=OWNER_ID,
                without_day=why,
            )
        assert no.value.status == 403
    assert _stored(ready.db) == '"log"'


@pytest.mark.parametrize("to", ["log", "on"])
def test_on_is_refused_when_the_switch_changed_since_the_page_showed_it(
    ready: Any, turn: Turn, to: str
) -> None:
    before = _all(ready.db)
    answer = turn(to, revision=roles_switch.revision(ready.db) + 1)
    assert answer.json()["error"]["code"] == "version_conflict"
    assert _all(ready.db) == before


@pytest.mark.parametrize("stored", ['"loog"', "[1]"])
def test_on_is_refused_while_the_switch_cannot_be_read(ready: Any, turn: Turn, stored: str) -> None:
    _switch(ready.db, stored)
    said = _refused(ready, turn, "switch")
    assert "cannot read whether" in said and "loog" not in said


def test_on_is_refused_straight_from_off(ready: Any, turn: Turn) -> None:
    _switch(ready.db, "false")
    assert "Put them on Log first" in _refused(ready, turn, "on_log")


def test_on_is_refused_before_the_first_filling(real_door: Any, turn: Turn) -> None:
    said = turn().json()["error"]
    ids = [m["id"] for m in said["detail"]["missing"]]
    assert "filled" in ids and "have not been filled in yet" in said["message"]
    assert _lines(real_door.db) == []


def test_on_is_refused_and_names_each_project_without_a_first_version(
    ready: Any, turn: Turn
) -> None:
    _project(ready.db, "older")
    _project(ready.db, "newer")
    assert "newer, older." in _refused(ready, turn, "first_version")


@pytest.mark.parametrize("stored", ['"off"', '"log"', None])
def test_on_is_refused_unless_the_boundary_itself_says_on(
    ready: Any, turn: Turn, stored: str | None
) -> None:
    _boundary(ready.db, stored)
    assert "The agent write boundary is not On" in _refused(ready, turn, "boundary")


OTHERS = "A plugin that does not come with crewhub is on in a project. Switch it off first."
FIRST = "Switch it off first."
FROZEN = "Take the project out of the archive, and switch it off there first."


def _plugin(db: Any, name: str, enabled: bool, project: str = "pr_newer") -> None:
    """Its switch in a project, as it stays there when the plugin itself is not loaded."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_plugins VALUES (?,?,?,1,'t',?)"
            " ON CONFLICT DO UPDATE SET enabled=excluded.enabled",
            (project, name, int(enabled), OWNER_ID),
        )


@pytest.mark.parametrize("archived", [False, True])
def test_on_is_refused_only_while_a_plugin_of_somebody_else_is_on(
    ready: Any, turn: Turn, archived: bool
) -> None:
    for slug in ("older", "newer"):
        _project(ready.db, slug)
    _first_versions(ready.db)
    for name in (*fit.SHIPPED_PLUGINS, "intake"):
        _plugin(ready.db, name, True)
    _plugin(ready.db, "weather", False)
    _plugin(ready.db, "weather", True, "pr_older")
    if archived:
        with ready.db.write() as conn:
            conn.execute("UPDATE projects SET archived_at='t' WHERE id='pr_older'")
    named = "A plugin that does not come with crewhub is on: weather in older. " + (
        FROZEN if archived else FIRST
    )
    assert _refused(ready, turn, "other_plugins").endswith(named)
    page = ready.session("ann").get(STATE, params={"missing": "true"}).json()["missing"]
    assert page == [{"id": "other_plugins", "sentence": OTHERS, "holds": "on", "people": False}]
    _plugin(ready.db, "weather", False, "pr_older")
    assert turn().status_code == 200


def test_the_owner_reads_the_first_five_plugins_and_the_number_of_the_rest(
    ready: Any, turn: Turn
) -> None:
    for slug in ("older", "newer"):
        _project(ready.db, slug)
    _first_versions(ready.db)
    with ready.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at='t' WHERE id='pr_older'")
    _plugin(ready.db, "weather", True, "pr_older")
    names = [f"extra-{n}" for n in range(1, 8)]
    for name in names[:5]:
        _plugin(ready.db, name, True)
    five = ", ".join(f"{name} in newer" for name in names[:5])
    frozen = f"A plugin that does not come with crewhub is on: weather in older. {FROZEN}"
    said = _refused(ready, turn, "other_plugins")
    assert said.endswith(
        f"A plugin that does not come with crewhub is on: {five}. {FIRST} {frozen}"
    )
    for name in names[5:]:
        _plugin(ready.db, name, True)
    named = f"A plugin that does not come with crewhub is on: {five} and 2 more. {FIRST} {frozen}"
    assert _refused(ready, turn, "other_plugins").endswith(named)
    for who, sentence in ((OWNER_ID, named), ("ann", OTHERS)):  # another admin reads no name
        page = ready.session(who).get(STATE, params={"missing": "true"}).json()["missing"]
        assert [m["sentence"] for m in page] == [sentence]


def test_a_plugin_of_somebody_else_does_not_hold_back_log(ready: Any, turn: Turn) -> None:
    _switch(ready.db, "false")
    _project(ready.db, "newer")
    _first_versions(ready.db)
    _plugin(ready.db, "weather", True)
    assert turn("log").status_code == 200


def test_on_is_refused_while_the_switches_of_the_plugins_cannot_be_read(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    _away("project_plugins")(ready, monkeypatch)
    assert "could not look at everything" in _refused(ready, turn, "other_plugins")


@pytest.mark.parametrize(
    "tables", [("project_own_roles", "project_own_role_actions"), ("agent_rights",)]
)
def test_on_is_refused_while_the_roles_cannot_be_read(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch, tables: tuple[str, ...]
) -> None:
    _away(*tables)(ready, monkeypatch)
    said = _refused(ready, turn, "readable")
    assert "cannot be read now" in said and not any(t in said for t in tables)


NO_LOG_DAY = "Log has not counted a whole day yet."
NO_GOOD_DAY = "The write journal has no good day yet."


def test_on_is_refused_before_one_whole_day(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as mp:
        mp.setattr(roles_switch, "days_on_log", lambda *_: 0)
        assert NO_LOG_DAY in _refused(ready, turn, "log_days")
    with monkeypatch.context() as mp:
        _journal(mp, good=0)
        assert NO_GOOD_DAY in _refused(ready, turn, "journal_days")


def _keep_days(db: Any, days: range = range(1, 8), **changed: Any) -> None:
    """Stored days of the write journal, as its watch keeps them: `days` ago, all good."""
    today = datetime.now(UTC).date()
    with db.write() as conn:
        for n in days:
            day = today - timedelta(days=n)
            at, end = (f"{day + timedelta(days=x)}T00:00:00Z" for x in (0, 1))
            stretch = {"from": at, "to": end, "covered": 5, "setup": 0, "uncovered": 0}
            row = {"v": 1, "lists": journal_days.lists(), "stretches": [stretch], "broken": []}
            row["broken"] = changed.get("broken", [])
            stretch["uncovered"] = changed.get("uncovered", 0)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, 't')",
                (f"{journal_days.DAY}{day}", json.dumps(row)),
            )


COUNTS = "/api/permissions/role-counts"
DAYS_ON_LOG = roles_switch.days_on_log


class Counted:
    """Days that the counter of the roles kept, in a file in memory, and the owner's click before
    them. `live` is what the counter says of itself now."""

    def __init__(self, door: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db, self.live = door.db, {"counting": True, "why": None}
        self.counter = door.app.state.chl.services["role_counts"]
        self.file = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        role_counts._prepare(self.file)
        monkeypatch.setattr(roles_switch, "days_on_log", DAYS_ON_LOG)  # the real one
        monkeypatch.setattr(self.counter, "live", lambda: self.live)
        monkeypatch.setattr(
            role_counts,
            "read_counts",
            lambda _, since, **more: role_counts.read_from(self.file, since, **more),
        )
        _keep_days(self.db)

    def click(self, days: int = 9, at: str = "12:00:00.000") -> None:
        """The owner's click of so many days ago (UTC), for the value that stands there now."""
        said = {"revision": roles_switch.revision(self.db), "value": "log"}
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, outcome)"
                " VALUES (?, ?, ?, ?, ?, 'set')",
                (
                    f"{datetime.now(UTC).date() - timedelta(days=days)}T{at}Z",
                    OWNER_ID,
                    audit.GLOBAL_FEATURE_SET,
                    project_access.ENFORCED_KEY,
                    json.dumps(said),
                ),
            )

    def keep(self, days: int, why: str = "") -> None:
        """So many whole days up to last midnight, each with enough questions of an agent."""
        today = datetime.now(UTC).date()
        for n in range(days, 0, -1):
            day = today - timedelta(days=n)
            at, end = (f"{day + timedelta(days=x)}T00:00:00Z" for x in (0, 1))
            self.file.execute(
                "INSERT INTO role_count_days VALUES (NULL,?,?,?,150,150,?,1,'t',1,'t')",
                (str(day), at, end, why),
            )
            for action, asked in (("ticket.create", 100), ("ticket.move", 50)):
                self.file.execute(
                    "INSERT INTO role_counts VALUES (?,'p',?,'agent','','yes','role','','','','',?)",
                    (str(day), action, asked),
                )

    def older_copy(self) -> None:
        """What the counter writes when it finds an older copy of the database."""
        now = datetime.now(UTC)
        self.file.execute(
            "INSERT INTO role_count_days VALUES (NULL,?,?,?,0,0,'older_copy',1,'t',1,'t')",
            (str(now.date()), role_counts.iso(now), role_counts.iso(now)),
        )


@pytest.fixture
def counted(ready: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Counted]:
    made = Counted(ready, monkeypatch)
    yield made
    made.file.close()


def _same_on_the_page(door: Any, good: int) -> None:
    """The page that shows the days and the switch say the same number."""
    page = door.session("ann")
    assert page.get(COUNTS).json()["good"] == good
    said = {
        m["id"]: m["sentence"]
        for m in page.get(STATE, params={"missing": "true"}).json()["missing"]
    }
    assert said.get("log_days") == (None if good else NO_LOG_DAY)


def test_the_switch_asks_the_days_that_were_counted_on_log(
    ready: Any, turn: Turn, counted: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted.click()
    assert NO_LOG_DAY in _refused(ready, turn, "log_days")
    _same_on_the_page(ready, 0)
    counted.keep(1)
    _same_on_the_page(ready, 1)
    # the days are there now; what only people can say still holds it back
    monkeypatch.setattr(roles_open, "OPEN", (roles_open.Line("x", "on", "This is not done."),))
    _refused(ready, turn, "x")


def test_back_from_on_to_log_keeps_the_day_and_a_new_log_after_off_does_not(
    ready: Any, turn: Turn, counted: Counted
) -> None:
    counted.click()
    counted.keep(1)
    assert turn("on").status_code == 200
    assert turn("log").status_code == 200 and _stored(ready.db) == '"log"'
    assert _lines(ready.db)[-1]["what"] == "on -> log"
    mode = features.write_boundary_mode(ready.db, owner_user_id=OWNER_ID)
    assert mode == "on"  # its own setting
    assert turn("on").status_code == 200  # the counted day is still there
    roles_switch.turn_off(ready.db, None, actor_id=OWNER_ID, owner_user_id=OWNER_ID)
    assert turn("log").status_code == 200
    assert NO_LOG_DAY in _refused(ready, turn, "log_days")


@pytest.mark.parametrize(
    ("days", "at", "counts"),
    [(2, "23:59:59.999", True), (1, "00:00:00.000", False), (1, "00:00:00.001", False)],
)
def test_the_day_after_a_click_just_before_midnight_counts(
    ready: Any, turn: Turn, counted: Counted, days: int, at: str, counts: bool
) -> None:
    """Yesterday (UTC) was whole. Log went on in the last moment before it, or as it began."""
    counted.click(days, at)
    counted.keep(1)
    _same_on_the_page(ready, int(counts))
    if counts:
        assert turn().status_code == 200
        assert project_access.position_or_none(ready.db) == "on"
    else:
        assert NO_LOG_DAY in _refused(ready, turn, "log_days")


@pytest.mark.parametrize(
    "case",
    ["by hand", "another click", "older copy", "off", "none", "not now", "first look", "today"],
)
def test_days_without_proof_are_none(
    ready: Any, turn: Turn, counted: Counted, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    counted.keep(7)
    if case != "by hand":  # Log written into the database: no click of the owner
        counted.click()
        _same_on_the_page(ready, 1)
    if case == "another click":  # the same value written once more, past the owner
        with ready.db.write() as conn:
            conn.execute(
                "UPDATE global_features SET revision = revision + 1 WHERE key = ?",
                (project_access.ENFORCED_KEY,),
            )
    elif case == "older copy":
        counted.older_copy()
    elif case == "off":  # the write journal did not watch one of the days
        _keep_days(ready.db, range(1, 2), broken=[{"at": "2026-12-24T01:00:00Z", "why": "hole"}])
    elif case == "none":  # this server has no counter
        monkeypatch.setitem(ready.app.state.chl.services, "role_counts", None)
    elif case == "not now":
        counted.live = {"counting": False, "why": None}
    elif case == "first look":  # it did not look for an older copy yet
        counted.live = None
    elif case == "today":
        counted.live = {"counting": True, "why": "queue"}
    assert NO_LOG_DAY in _refused(ready, turn, "log_days")
    _same_on_the_page(ready, 0)


@pytest.mark.parametrize("ago", [1, 2, 3, 4])
def test_no_write_since_the_day_that_log_counts_may_be_uncovered(
    ready: Any, turn: Turn, counted: Counted, ago: int
) -> None:
    """Log counts the day of three days ago; the two after it were quiet, so it passes over them."""
    counted.click()
    counted.keep(3)
    day = datetime.now(UTC).date() - timedelta(days=3)
    counted.file.execute("UPDATE role_counts SET n = 1 WHERE day > ?", (str(day),))
    _same_on_the_page(ready, 1)
    _keep_days(ready.db, range(ago, ago + 1), uncovered=2)
    if ago == 4:  # before it
        assert turn().status_code == 200
    else:
        words = f"Writes since {day}, the day that Log counts, were not covered: 2."
        assert words in _refused(ready, turn, "covered")
        _keep_days(ready.db, range(ago, ago + 1))
        with ready.db.write() as conn:  # a sum of commands that nobody can read
            key = f"{journal_days.COMMAND}{day}"
            conn.execute("INSERT INTO meta (key, value, updated_at) VALUES (?, '?', 't')", (key,))
        assert NO_LOG_DAY in _refused(ready, turn, "log_days")  # then that day counts no more


@pytest.mark.parametrize("ago", [1, 2, 3])
@pytest.mark.parametrize("why", ["no row", "off"])
def test_a_day_that_the_journal_did_not_watch_ends_the_day_of_log_before_it(
    ready: Any, turn: Turn, counted: Counted, ago: int, why: str
) -> None:
    """Such a day has no uncovered write to show. It is no proof either, so Log's day goes."""
    counted.click()
    counted.keep(3)
    today = datetime.now(UTC).date()
    counted.file.execute(
        "UPDATE role_counts SET n = 1 WHERE day > ?", (str(today - timedelta(days=3)),)
    )
    _same_on_the_page(ready, 1)
    if why == "off":
        mark = {"at": f"{today - timedelta(days=ago)}T01:00:00Z", "why": "off"}
        _keep_days(ready.db, range(ago, ago + 1), broken=[mark])
    else:
        key = f"{journal_days.DAY}{today - timedelta(days=ago)}"
        with ready.db.write() as conn:
            assert conn.execute("DELETE FROM meta WHERE key = ?", (key,)).rowcount == 1
    assert NO_LOG_DAY in _refused(ready, turn, "log_days")
    _same_on_the_page(ready, 0)


@pytest.mark.parametrize("file", ["missing", "damaged"])
def test_a_file_of_the_counts_that_cannot_be_read_holds_no_day(
    ready: Any,
    turn: Turn,
    counted: Counted,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    file: str,
) -> None:
    counted.click()
    counted.keep(7)
    _same_on_the_page(ready, 1)
    path = tmp_path / "counts"
    if file == "damaged":
        path.write_bytes(b"this is no database" * 100)
    monkeypatch.setattr(role_counts, "read_counts", lambda _, *a, **k: READ_COUNTS(path, *a, **k))
    assert NO_LOG_DAY in _refused(ready, turn, "log_days")
    _same_on_the_page(ready, 0)


def test_a_fault_while_the_days_are_judged_holds_on_back(
    ready: Any, turn: Turn, counted: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted.click()
    counted.keep(7)
    _same_on_the_page(ready, 1)

    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("secret-cause")

    monkeypatch.setattr(roles_switch.role_count_days, "judge", broken)
    said = _refused(ready, turn, "log_days", "covered")
    assert "could not look at everything" in said and "secret-cause" not in said


def test_the_switch_asks_the_days_that_the_write_journal_kept(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(roles_switch.journal_days, "judged", JUDGED)  # the real one
    monkeypatch.setattr(write_journal, "whole", lambda: "on")
    now = datetime.now(UTC)
    since = now.replace(hour=0, minute=0, second=0, microsecond=0)
    watch = SimpleNamespace(_since=since, _pending=[], _base={"uncovered": 0})
    monkeypatch.setattr(journal_days, "_watching", [lambda: watch])
    monkeypatch.setattr(write_journal, "counts", dict)
    assert NO_GOOD_DAY in _refused(ready, turn, "journal_days")

    _keep_days(ready.db)
    _keep_days(ready.db, range(1, 2), uncovered=2)
    assert "good day of the write journal were not covered: 2." in _refused(
        ready, turn, "journal_days"
    )
    mark = {"at": "2026-12-24T01:00:00Z", "why": "hole"}
    _keep_days(ready.db, range(1, 2), broken=[mark])
    said = _refused(ready, turn, "journal_days")
    day = datetime.now(UTC).date() - timedelta(days=1)
    assert f"{NO_GOOD_DAY} {day} does not count, so a new whole day is needed." in said

    _keep_days(ready.db)
    _keep_days(ready.db, range(1), uncovered=2)
    said = _refused(ready, turn, "journal_days")
    assert "Writes of today were not covered in the write journal: 2." in said
    with ready.db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (f"{journal_days.DAY}{now.date()}",))
    watch._since = now
    said = _refused(ready, turn, "journal_days")
    assert (
        "The write journal did not watch today without a gap since midnight,"
        " or what it kept of today cannot be read."
    ) in said
    watch._since = since
    with monkeypatch.context() as mp:
        mp.setattr(write_journal, "whole", lambda: "off")
        assert "The write journal does not watch" in _refused(ready, turn, "journal_days")
    with monkeypatch.context() as mp:
        mp.setattr(write_journal, "unknown_words", lambda: ["odd.word"])
        assert "The write journal does not watch" in _refused(ready, turn, "journal_days")
    assert turn("on").status_code == 200


WHY = "The owner does not wait for Sunday"
A_TICK = {"withoutWholeDay": True, "reason": WHY}


@pytest.fixture
def no_day(ready: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """On Log since five minutes, no whole day anywhere, and a journal that watched all of it."""
    now = datetime.now(UTC).replace(microsecond=0)
    click = now - timedelta(minutes=5)
    watch = SimpleNamespace(_since=click - timedelta(hours=1), _pending=[], _base={"uncovered": 0})
    monkeypatch.setattr(roles_switch, "days_on_log", lambda *_: 0)
    monkeypatch.setattr(roles_switch.journal_days, "judged", JUDGED)
    monkeypatch.setattr(roles_switch.role_count_days, "on_log_since", lambda _: click)
    monkeypatch.setattr(journal_days, "_watching", [lambda: watch])
    monkeypatch.setattr(write_journal, "whole", lambda: "on")
    monkeypatch.setattr(write_journal, "unknown_words", list)
    counted: dict[tuple[str, str, str], int] = {}
    monkeypatch.setattr(write_journal, "counts", lambda: counted)
    return SimpleNamespace(watch=watch, counted=counted, click=click, now=now)


def _ask(door: Any, page: Any, **more: Any) -> Any:
    body = {"to": "on", "revision": roles_switch.revision(door.db), **more}
    return page.post(ON, json=body, headers={"origin": door.origin})


def test_with_the_tick_and_a_reason_the_owner_does_not_wait_for_a_day(
    ready: Any, turn: Turn, no_day: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _refused(ready, turn, "log_days", "journal_days")  # an older page, or no tick
    owner = ready.session(OWNER_ID)
    said = owner.get(STATE, params={"missing": "true"}).json()
    assert [m["id"] for m in said["missing"]] == ["log_days", "journal_days"]
    since = role_counts.iso(no_day.click)
    assert said["withoutDay"] == {"missing": [], "watchedSince": since}
    assert _ask(ready, owner, withoutWholeDay=True, reason=f"  {WHY}\n").status_code == 200
    assert _stored(ready.db) == "true"
    row = ready.db.query_one("SELECT * FROM audit_entries ORDER BY id DESC LIMIT 1")
    after = roles_switch.revision(ready.db)
    assert json.loads(row["evidence"]) == {"revision": after, "value": True, **A_TICK}
    assert (row["actor_id"], row["transition"]) == (OWNER_ID, "log -> on")
    told = ready.db.query("SELECT payload FROM events WHERE type = 'feature.updated'")
    assert WHY not in caplog.text + "".join(str(r["payload"]) for r in told)


@pytest.mark.parametrize(
    "more",
    [
        {"withoutWholeDay": True},
        {"withoutWholeDay": True, "reason": " \n "},
        {"withoutWholeDay": True, "reason": "\u200b"},
        {"withoutWholeDay": True, "reason": "x" * 201},
        {"withoutWholeDay": "true", "reason": WHY},
        {"withoutWholeDay": 1, "reason": WHY},
        {"reason": WHY},
        {"to": "log", **A_TICK},
    ],
)
def test_a_tick_without_a_reason_or_in_the_wrong_place_is_refused(
    ready: Any, no_day: Any, more: dict[str, Any]
) -> None:
    before = _all(ready.db)
    assert _ask(ready, ready.session(OWNER_ID), **more).status_code in (400, 422)
    assert _all(ready.db) == before


OFF_AND_LOG = "Turn the roles off and put them on Log again"


@pytest.mark.parametrize(
    ("case", "words"),
    [
        ("uncovered", "were not covered: 1."),
        ("unknown", "an action that crewhub does not know"),
        ("off", "does not watch now"),
        ("no watch", "does not watch now"),
        ("not kept yet", "does not watch now"),
        ("hard stop", OFF_AND_LOG),
        ("clock", "The clock of this computer jumped"),
        ("no click", OFF_AND_LOG),
        ("unreadable", "could not look at everything"),
        ("boundary", "The agent write boundary is not On."),
    ],
)
def test_the_tick_opens_nothing_but_the_day(
    ready: Any, no_day: Any, monkeypatch: pytest.MonkeyPatch, case: str, words: str
) -> None:
    today = f"{journal_days.DAY}{no_day.click.date()}"
    row = {"v": 1, "lists": journal_days.lists(), "stretches": [], "broken": []}
    if case == "uncovered":
        no_day.counted["tickets", "update", "uncovered"] = 1
    elif case == "unknown":
        monkeypatch.setattr(write_journal, "unknown_words", lambda: ["odd.word"])
    elif case == "off":
        monkeypatch.setattr(write_journal, "whole", lambda: "off")
    elif case == "no watch":
        monkeypatch.setattr(journal_days, "_watching", [])
    elif case == "not kept yet":
        no_day.watch._pending = [(no_day.now, "clock")]
    elif case == "hard stop":
        no_day.watch._since = no_day.now
    elif case == "no click":
        monkeypatch.setattr(roles_switch.role_count_days, "on_log_since", lambda _: None)
    elif case == "boundary":
        _boundary(ready.db, '"log"')
    if case == "clock":
        row["broken"] = [{"at": role_counts.iso(no_day.now), "why": "clock"}]
    if case in ("clock", "unreadable"):
        with ready.db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, 't')",
                (today, json.dumps(row) if case == "clock" else "?"),
            )
    before, owner = _all(ready.db), ready.session(OWNER_ID)
    error = _ask(ready, owner, **A_TICK).json()["error"]
    assert (error["code"], error["detail"]["reason"]) == ("conflict", "roles_not_ready")
    (one,) = error["detail"]["missing"]
    assert words in one["sentence"] and WHY not in json.dumps(error)
    assert _all(ready.db) == before
    page = owner.get(STATE, params={"missing": "true"}).json()["withoutDay"]["missing"]
    assert [m["sentence"] for m in page] == [one["sentence"]]


def test_on_names_everything_that_is_missing_at_once(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(ready.db, "false")
    _boundary(ready.db, '"log"')
    monkeypatch.setattr(roles_switch, "days_on_log", lambda *_: 0)
    monkeypatch.setattr(roles_open, "OPEN", (roles_open.Line("x", "on", "Something is open."),))
    _refused(ready, turn, "on_log", "boundary", "log_days", "x")


def test_what_cannot_be_looked_at_is_missing_and_says_nothing_of_the_cause(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: Any) -> int:
        raise RuntimeError("secret-cause")

    monkeypatch.setattr(roles_switch.journal_days, "judged", broken)
    said = _refused(ready, turn, "journal_days")
    assert "could not look at everything" in said and "secret-cause" not in said


@pytest.mark.parametrize(
    ("holds", "to", "refused"),
    [("log", "log", True), ("log", "on", True), ("on", "on", True), ("on", "log", False)],
)
def test_a_line_of_the_list_that_is_left_holds_it_back_and_is_said(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch, holds: Any, to: str, refused: bool
) -> None:
    _switch(ready.db, '"log"' if to == "on" else "false")
    monkeypatch.setattr(roles_open, "OPEN", (roles_open.Line("x", holds, "This is not done."),))
    if refused:
        assert "This is not done." in _refused(ready, turn, "x", to=to)
    else:
        assert turn(to).status_code == 200


def _guide_should_say(lines: tuple[roles_open.Line, ...]) -> str | None:
    """What the guide says about today, from what still holds something back."""
    holds = {line.holds for line in lines}
    if "log" in holds:
        return "As it is now, neither Log nor On can be reached."
    return "As it is now, On cannot be reached." if holds else None


def test_the_guide_says_what_cannot_be_reached_as_long_as_that_is_so(ready: Any) -> None:
    guide = (Path(__file__).parents[3] / "docs/permissions.md").read_text(encoding="utf-8")
    said = [s for s in re.findall(r"As it is now, [^.]*\.", guide) if "reached" in s]
    wanted = _guide_should_say(REAL_LIST)
    assert said == ([] if wanted is None else [wanted])
    on = (roles_open.Line("x", "on", "This is not done."),)
    assert _guide_should_say(on) == "As it is now, On cannot be reached."
    assert _guide_should_say(()) is None


def test_as_it_is_now_only_what_the_server_sees_itself_holds_on_back(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list as it stands in the code. Whoever adds a line does it here too, on purpose."""
    monkeypatch.undo()
    assert not roles_open.OPEN
    _switch(ready.db, "false")
    assert turn("log").status_code == 200 and _stored(ready.db) == '"log"'
    answer = turn("on")
    missing = answer.json()["error"]["detail"]["missing"]
    assert answer.status_code == 409 and "log_days" in [m["id"] for m in missing]
    assert _stored(ready.db) == '"log"'


def test_log_asks_neither_the_boundary_nor_an_earlier_log_nor_the_days(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(ready.db, "false")
    _boundary(ready.db, '"off"')
    for name in ("days_on_log", "_journal", "_boundary_on"):  # not even looked at
        monkeypatch.setattr(roles_switch, name, lambda *_: pytest.fail("Log asked it"))
    before = roles_switch.revision(ready.db)
    assert turn("log").json() == {"position": "log", "revision": before + 1}
    assert _stored(ready.db) == '"log"' and project_access.position(ready.db) == "log"
    assert [(x["what"], x["value"]) for x in _lines(ready.db)] == [("off -> log", "log")]
    assert _events(ready.db) == 1
    # once more changes nothing: the days that are counted on Log go on
    assert turn("log").json() == {"position": "log", "revision": before + 1}
    assert len(_lines(ready.db)) == 1 and _events(ready.db) == 1


@pytest.mark.parametrize(
    ("ids", "take"),
    [
        (("first_version",), None),
        (("readable",), _away("project_own_roles", "project_own_role_actions")),
    ],
)
def test_log_is_refused_for_what_it_does_ask(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch, ids: tuple[str, ...], take: Any
) -> None:
    _switch(ready.db, "false")
    if take is None:
        _project(ready.db, "older")
    else:
        take(ready, monkeypatch)
    _refused(ready, turn, *ids, to="log")


@pytest.mark.parametrize("what", ["the audit line", "the event"])
def test_a_failure_leaves_the_switch_as_it_was(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    before = _all(ready.db)
    if what == "the event":
        monkeypatch.setattr(Tx, "emit", lambda *_, **__: 1 / 0)
    else:
        monkeypatch.setattr(roles_switch.audit, "record", lambda *_, **__: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        turn()
    assert _all(ready.db) == before


@pytest.mark.parametrize(
    "body",
    [{"to": "off", "revision": 1}, {"to": "on"}, {"to": "on", "revision": "1"}, {"revision": 1}],
)
def test_a_wrong_question_is_refused(ready: Any, body: dict[str, Any]) -> None:
    owner = ready.session(OWNER_ID)
    answer = owner.post(ON, json=body, headers={"origin": ready.origin})
    assert answer.status_code in (400, 422) and _stored(ready.db) == '"log"'


STATE = "/api/access/state"


def test_the_page_of_on_reads_the_revision_and_what_is_missing(
    ready: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = ready.session("ann")
    said = page.get(STATE, params={"missing": "true"}).json()
    assert (said["revision"], said["missing"]) == (roles_switch.revision(ready.db), [])
    _boundary(ready.db, '"log"')
    line = roles_open.Line("x", "log", "This is not done.")
    monkeypatch.setattr(roles_open, "OPEN", (line,))
    said = page.get(STATE, params={"missing": "true"}).json()["missing"]
    assert [(m["id"], m["holds"], m["people"]) for m in said] == [
        ("boundary", "on", False),
        ("x", "log", True),
    ]
    assert said[1]["sentence"] == "This is not done."


def test_the_page_of_off_waits_for_none_of_it(ready: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    page = ready.session(OWNER_ID)
    monkeypatch.setattr(roles_switch, "missing", lambda *_, **__: 1 / 0)
    said = page.get(STATE).json()
    assert said["position"] == "log" and not {"missing", "revision"} & set(said)
    with pytest.raises(ZeroDivisionError):
        page.get(STATE, params={"missing": "true"})


def test_every_project_is_looked_at_once_for_the_page(
    ready: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = []
    monkeypatch.setattr(
        roles_switch.held_roles, "all_readable", lambda reader: looks.append(reader) or True
    )
    ready.session("ann").get(STATE, params={"missing": "true"})
    assert len(looks) == 1


def test_the_page_gets_an_answer_when_the_table_of_the_settings_is_gone(
    ready: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = ready.session("ann")
    _away("global_features")(ready, monkeypatch)
    assert page.get(STATE).json()["position"] is None
    said = page.get(STATE, params={"missing": "true"})
    assert said.status_code == 200 and said.json()["revision"] is None
    assert {"switch", "boundary"} <= {m["id"] for m in said.json()["missing"]}


def test_only_a_human_admin_in_their_own_browser_reads_the_names_of_projects(ready: Any) -> None:
    _project(ready.db, "secret-plan")
    asked = {"missing": "true"}
    assert "secret-plan" in ready.session("ann").get(STATE, params=asked).text
    owner = ready.session(OWNER_ID)
    for who, caller in {
        "nobody": ready.anonymous(),
        "a member": ready.session("mia", "member"),
        "the admin key": ready.key("x", scope="admin"),
        "an agent": ready.key("mate"),
        "a terminal login": ready.login(owner),
    }.items():
        said = caller.get(STATE, params=asked)
        assert said.status_code in (401, 403) and "secret-plan" not in said.text, who
    body = {"to": "on", "revision": roles_switch.revision(ready.db)}
    headers = {"origin": ready.origin}
    assert "secret-plan" in owner.post(ON, json=body, headers=headers).text
    for caller in (ready.session("ann"), ready.session("mia", "member")):
        assert "secret-plan" not in caller.post(ON, json=body, headers=headers).text


@pytest.mark.parametrize("to", ["log", "on"])
def test_neither_goes_on_while_an_identity_migration_runs(ready: Any, turn: Turn, to: str) -> None:
    _switch(ready.db, '"log"' if to == "on" else "false")
    with ready.db.write() as conn:
        conn.execute(
            """INSERT INTO meta (key,value,updated_at)
            VALUES ('identity_freeze','{"ids":["loop-lead","mate"]}','t')"""
        )
    assert "An identity migration runs now" in _refused(ready, turn, "migration", to=to)


def test_on_while_they_are_on_changes_nothing_and_gives_no_advice(
    ready: Any, turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert turn().status_code == 200
    monkeypatch.setattr(roles_open, "OPEN", (roles_open.Line("x", "on", "This is not done."),))
    before = _all(ready.db)
    again = turn()
    assert (again.status_code, again.json()["position"]) == (200, "on")
    assert _all(ready.db) == before
    said = ready.session("ann").get(STATE, params={"missing": "true"}).json()["missing"]
    assert [m["id"] for m in said] == ["x"]


@pytest.mark.parametrize("to", ["log", "on"])
def test_of_clicks_at_the_same_moment_one_counts(ready: Any, turn: Turn, to: str) -> None:
    _switch(ready.db, '"log"' if to == "on" else "false")
    now = roles_switch.revision(ready.db)
    together = Barrier(4)

    def click(_: int) -> int:
        together.wait(5)
        try:
            return roles_switch.turn(
                ready.db, None, to, expected=now, actor_id=OWNER_ID, owner_user_id=OWNER_ID
            )
        except ApiError as no:
            return no.status

    with ThreadPoolExecutor(4) as four:
        assert sorted(four.map(click, range(4))) == [now + 1, 409, 409, 409]
    assert project_access.position(ready.db) == to and len(_lines(ready.db)) == 1
