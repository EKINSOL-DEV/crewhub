"""CL-856: a project admin who is no triager opens the Intake page, only to remove a file or to
erase. Over the real routes: what they read, that they decide nothing, and that nobody counts them."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.attachments import uploads_service
from crewhub_loops.auth import permission_catalogue
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.domain import intake_notices, intake_views
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_history import Scope
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.plugin_permissions import PluginPolicy
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.uploads.service import UploadService
from starting_point import StartingPoint
from test_intake_erase import F1, F2, _propose, by
from test_intake_files import keep
from test_intake_kept_check import Desk
from test_intake_kept_check import desk as desk
from test_intake_service import ADMIN, OTHER, PROJECT, REQUESTER, SECOND, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_permissions import _switch

LEE = replace(TRIAGER, id="lee")
PROPOSED = StartingPoint[None]()


@pytest.fixture
def lee(desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    """A request on which everything was said, with a proposal that waits for its second person."""
    monkeypatch.setattr(desk.app.settings, "uploads_dir", tmp_path)
    PROPOSED.reach(desk.app.db, lambda: _proposed(desk, tmp_path))
    for name in (F1, F2):
        keep(tmp_path, name)  # the files are this test's own, also when the rows are a copy
    uploads = UploadService(desk.app.db, tmp_path, worker=Mock(), janitor=False)
    desk.web.dependency_overrides[uploads_service] = lambda: uploads
    return desk


def _proposed(desk: Desk, folder: Path) -> None:
    with desk.app.db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at)"
            " VALUES ('lee','user','Lee','t')"
        )
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('lee','member','t')")
    desk.roles(LEE, "project_admin")
    _propose(desk.app.db, folder)


# Each field on its own: a new field of the page is red here until somebody decides about it
EMPTY = {
    "classes": [],
    "refused": [],
    "needsSensitive": [],
    "own": False,
    "needsOther": False,
    "kept": {},
    "nobody": False,
    "nobodyAfter": False,
    "accepted": None,
    "pending": None,
    "proposal": None,
    "answer": None,
    "waitingModeration": [],
    "leadState": None,
    "answered": False,
    "evidence": [],
}
READ = {"request", "scope", "requester", "notes", "erase", "eraseOnly"}


@pytest.mark.parametrize("field", EMPTY)
def test_the_server_sends_nothing_about_how_it_is_judged(field: str) -> None:
    """Every field filled in first, so that none is empty by accident."""
    full: Any = intake_views.Triage(
        request=intake_views.Request("r1", None, "", (), (), "Why", None, None),  # type: ignore[arg-type]
        scope=Scope(PROJECT, "r1", 3, 7, 8),
        requester="Kim",
        classes=frozenset({"billing"}),
        refused=("billing",),
        needs_sensitive=("billing",),
        own=True,
        needs_other=True,
        kept={"billing": "needs_human"},
        nobody=True,
        nobody_after=True,
        accepted=object(),  # type: ignore[arg-type]
        pending=frozenset({"copy"}),
        proposal=object(),  # type: ignore[arg-type]
        answer=object(),  # type: ignore[arg-type]
        notes=(),
        waiting_moderation=(4,),
        lead_state="review",
        answered=True,
        evidence=(object(),),  # type: ignore[arg-type]
        erase=None,
    )
    name = "".join("_" + c.lower() if c.isupper() else c for c in field)
    assert getattr(full, name) not in (None, False, (), {}, frozenset())
    bare = getattr(intake_views.to_erase(full), name)
    assert (list(bare) if isinstance(bare, (tuple, frozenset)) else bare) == EMPTY[field]


def test_what_a_project_admin_reads_to_choose_what_goes(lee: Desk) -> None:
    item, whole = lee.item(LEE), lee.item(TRIAGER)
    assert set(item) == READ | set(EMPTY)
    assert {field: item[field] for field in EMPTY} == EMPTY
    assert whole["proposal"] and not whole["eraseOnly"]
    for field in ("requester", "notes", "request"):
        assert item[field] == whole[field]
    assert item["eraseOnly"] and item["erase"]["files"] == 2
    assert item["scope"] == whole["scope"] | {"policyRevision": 0, "promptRevision": 0}
    assert "Wnotitie" in json.dumps(item) and "Wreden" not in json.dumps(item)
    assert lee.call(LEE, "GET", f"/requests/r1/files/{F1}").status_code == 200


def test_switching_intake_off_shows_a_project_admin_nothing_more(lee: Desk) -> None:
    on, whole = lee.item(LEE), lee.item(TRIAGER)
    _switch(lee.app, "plugins", False, 1, ADMIN, plugin="intake")
    assert lee.item(LEE) == on
    assert lee.call(LEE, "GET", f"/requests/r1/files/{F1}").status_code == 200
    kept = lee.item(TRIAGER)  # and a triager still reads all of it
    assert kept["proposal"] == whole["proposal"] and kept["classes"] == whole["classes"]
    lee.roles(LEE, "project_admin", "triager")
    assert lee.item(LEE)["proposal"] and not lee.item(LEE)["eraseOnly"]


def test_a_triager_hears_that_the_plugin_refuses_and_gets_no_page_for_erasing(
    lee: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    lee.roles(LEE, "project_admin", "triager")
    assert lee.item(LEE)["proposal"]
    monkeypatch.setattr(IntakeHost, "permits", lambda *_, **__: False)
    for who in (LEE, TRIAGER):
        for path in ("/inbox", "/inbox?closed=true", f"/requests/r1/files/{F1}"):
            assert lee.call(who, "GET", path).status_code == 403, (who.id, path)
    lee.roles(LEE, "project_admin")  # who judges nothing misses nothing on this page
    assert lee.item(LEE)["eraseOnly"]


def _no_approval(*_: object, **__: object) -> None:
    raise ApiError("conflict", "intake needs owner opt-in")


@pytest.mark.parametrize("why", ["a check says no", "no approval counts"])
def test_who_has_both_roles_erases_an_open_request_while_the_plugin_refuses(
    lee: Desk, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "a check says no":
        monkeypatch.setattr(IntakeHost, "permits", lambda *_, **__: False)
    else:
        monkeypatch.setattr(PluginPolicy, "review", _no_approval)
    lee.roles(LEE, "project_admin", "triager")
    assert lee.call(LEE, "GET", "/inbox").status_code in (403, 409)
    # The road: Intake switched off in the project, then the page is there with its button
    _switch(lee.app, "plugins", False, 1, ADMIN, plugin="intake")
    [project] = lee.client.get("/api/intake").json()["projects"]
    assert project["pages"] == ["inbox"] and not project["active"]
    item = lee.item(LEE)
    assert item["accepted"] is None and not lee.app.db.query("SELECT 1 FROM tickets")
    body = {"revision": item["erase"]["revision"], "files": True}
    assert lee.call(LEE, "POST", "/requests/r1/erase", body).status_code == 204
    assert not lee.app.db.query("SELECT 1 FROM p_intake_texts WHERE trim(text, ' ') != ''")


@pytest.mark.parametrize("why", ["a check says no", "no approval counts"])
def test_the_erase_itself_asks_no_plugin(
    lee: Desk, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    lee.roles(LEE, "project_admin", "triager")
    body = {"revision": lee.item(LEE)["erase"]["revision"], "files": True}
    if why == "a check says no":
        monkeypatch.setattr(IntakeHost, "permits", lambda *_, **__: False)
    else:
        monkeypatch.setattr(PluginPolicy, "review", _no_approval)
    assert lee.call(LEE, "POST", "/requests/r1/erase", body).status_code == 204
    assert not lee.app.db.query("SELECT 1 FROM p_intake_texts WHERE trim(text, ' ') != ''")


def test_the_reason_of_a_decision_is_not_read_and_the_erase_takes_it(lee: Desk) -> None:
    db = lee.app.db
    with write_tx(db) as tx:
        two = by(tx, SECOND)
        two.refuse_correction(two.review_correction("r1").scope, "Wreden")
        jo = by(tx, TRIAGER)
        jo.decline(jo.triage("r1").scope, "Wreden")
    [item] = lee.ok(LEE, "GET", "/inbox?closed=true")["requests"]
    assert item["request"]["reason"] is None and "Wreden" not in json.dumps(item)
    body = {"revision": item["erase"]["revision"], "files": True}
    assert lee.call(LEE, "POST", "/requests/r1/erase", body).status_code == 204
    assert not db.query("SELECT 1 FROM p_intake_texts WHERE trim(text, ' ') != ''")


CLASSES = {"classes": ["copy"], "reason": "Read"}
ACTS: dict[str, dict[str, object] | None] = {  # None: the scope is the whole body
    "/questions": {"body": "What?"},
    "/notes": {"body": "Hm"},
    "/followups": {"replyRevision": 4},
    "/followups/new": {"replyRevision": 4},
    "/followups/refuse": {"replyRevision": 4, "reason": "No"},
    "/clarifications": CLASSES,
    "/corrections": CLASSES,
    "/retractions": None,
    "/confirmations": None,
    "/refusals": {"reason": "No"},
    "/acceptances": {"destination": "backlog"},
    "/declines": {"reason": "No"},
}


@pytest.mark.parametrize("path", ACTS)
def test_a_project_admin_decides_nothing(lee: Desk, path: str) -> None:
    scope, more = lee.item(TRIAGER)["scope"], ACTS[path]
    body = scope if more is None else {"scope": scope, **more}
    before = [tuple(r) for r in lee.app.db.query("SELECT * FROM p_intake_history")]
    assert lee.call(LEE, "POST", path, body).status_code == 403
    assert [tuple(r) for r in lee.app.db.query("SELECT * FROM p_intake_history")] == before
    # The same call of somebody whose work it is gets past the door
    who = SECOND if path in ("/confirmations", "/refusals") else TRIAGER
    assert lee.call(who, "POST", path, body).status_code != 403


def test_the_list_of_acts_is_whole() -> None:
    """A new act has to stand above. What is not in it is not about deciding a request. Every
    route stands in the map of rights (`test_permission_parity`)."""
    root = "/api/intake/{project_id}/"
    posts = {
        path.removeprefix(root[:-1])
        for method, path in permission_catalogue.ROADS
        if method == "POST" and path.startswith(root)
    }
    others = {
        p for p in posts if p.startswith(("/requests", "/files", "/polic", "/prompts", "/lead"))
    }
    assert posts - others == set(ACTS)


@pytest.mark.parametrize(
    "who",
    [
        replace(LEE, via="key"),
        replace(LEE, bound_user="lee"),
        replace(LEE, kind="agent", role=None),
        ADMIN,  # an admin of the installation without a role here
        SECOND,
        OTHER,
    ],
)
def test_nobody_else_gets_in(lee: Desk, who: Principal) -> None:
    for path in ("/inbox", "/inbox?closed=true", f"/requests/r1/files/{F1}"):
        # The second person reads the files of the one request they decide on
        fine = who is SECOND and "files" in path
        assert (lee.call(who, "GET", path).status_code == 200) == fine, path


@pytest.mark.parametrize("change", ["admin of another project", "restricted", "switched off"])
def test_an_account_that_is_no_admin_here_any_more_gets_nothing(lee: Desk, change: str) -> None:
    who = LEE
    if change == "admin of another project":
        lee.roles(LEE)
        with lee.app.db.write() as conn:
            conn.execute(
                "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
                " VALUES ('pr_2','other','OT','Other','ada','t','t')"
            )
            conn.execute(
                "INSERT INTO project_access_revisions"
                " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
                " VALUES ('pr_2',1,'other','save','ada','t')"
            )
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_2','lee','project_admin','admin',1,NULL)"
            )
    elif change == "restricted":
        who = replace(LEE, restricted=True)
        with lee.app.db.write() as conn:
            conn.execute(
                "INSERT INTO restriction_events SELECT coalesce(max(seq),0)+1,'lee','set','mark',"
                "'ada','t' FROM restriction_events"
            )
    else:
        with lee.app.db.write() as conn:
            conn.execute("UPDATE users SET disabled=1 WHERE principal_id='lee'")
    assert lee.call(who, "GET", "/inbox").status_code in (403, 404)


def _entry(desk: Desk, who: Principal) -> Any:
    desk.web.dependency_overrides[require_human] = lambda: who
    answer = desk.client.get("/api/intake")
    assert answer.status_code == 200, answer.text
    return next((p for p in answer.json()["projects"] if p["projectId"] == PROJECT), None)


def test_the_directory_shows_the_page_and_counts_nothing(lee: Desk) -> None:
    entry, queue = _entry(lee, LEE), _entry(lee, TRIAGER)
    assert entry["pages"] == ["inbox", "visibility"] and entry["active"]
    named = {"projectId", "slug", "name", "pages", "active", "standstill", "unmarked"}
    # Everything else is a number, a right or a choice: there is none of it
    assert not {k: v for k, v in entry.items() if k not in named and v}
    assert queue["canDecline"] and queue["destinations"] and queue["canClassify"]


NOTICES = "SELECT payload FROM events WHERE type = 'intake.notice'"


def test_no_notice_and_nobody_who_can_decide(lee: Desk) -> None:
    db = lee.app.db
    with write_tx(db) as tx:
        for role in ("triager", "sensitive_reviewer"):
            assert "lee" not in intake_notices.holders(tx, PROJECT, role)
        by(tx, REQUESTER).submit("r2", "Another", "Text")
        by(tx, REQUESTER).reply(by(tx, TRIAGER).triage("r1").scope, "More")
        assert store.last_revision(tx, PROJECT, "r1") == 8
        assert by(tx, LEE).waiting_for_me() == 0
    told = {json.loads(r["payload"])["recipientId"] for r in db.query(NOTICES)}
    assert "lee" not in told and "jo" in told
