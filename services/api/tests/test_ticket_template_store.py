"""CL-369 part 2: the ticket templates as data. In memory: who may write, a stale save, archiving an assigned template, the seed
once (an edit survives a restart and "Add starter templates"), and what a new ticket starts from (type, kind)."""

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import copy_tests_seed
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import ticket_template_store as store
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from shared_app import served, shared_app

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(id="mia", kind="user", display_name="Mia", via="session", role="member")
AGENT = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
CONFIG = Path(__file__).resolve().parents[3] / "config"


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """One app for the module (tests/shared_app.py): before every test its database is put back."""
    yield from shared_app(real_door, monkeypatch)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with served(app, headers={"origin": app.state.chl.settings.public_url}) as c:
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def body(*titles: str) -> dict:
    content: list[dict] = []
    for title in titles:
        content.append(
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": title}]}
        )
        content.append(
            {
                "type": "bulletList",
                "content": [{"type": "listItem", "content": [{"type": "paragraph"}]}],
            }
        )
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": content}}


def make(client: TestClient, name: str = "mine", titles: tuple[str, ...] = ("What", "Why")) -> dict:
    made = client.post(
        "/api/ticket-templates",
        json={
            "name": name,
            "label": "Mine",
            "kinds": ["task"],
            "body": body(*titles),
            "hints": {"Why": "The reason."},
        },
    )
    assert made.status_code == 201, made.text
    return made.json()["template"]


def test_only_an_admin_writes_everyone_signed_in_reads(client: TestClient) -> None:
    as_(client, ADMIN)
    template = make(client)
    assert [s["title"] for s in template["sections"]] == ["What", "Why"]
    assert template["hints"] == {"Why": "The reason."} and template["version"] == 1
    for who in (MEMBER, AGENT):
        as_(client, who)
        assert client.get("/api/ticket-templates").status_code == 200
        assert client.get("/api/ticket-templates/mine").json()["template"]["name"] == "mine"
        assert client.get("/api/project-types").status_code == 200
        writes = [
            client.post(
                "/api/ticket-templates", json={"name": "x", "label": "X", "body": body("A")}
            ),
            client.put(
                "/api/ticket-templates/mine", json={"version": 1, "label": "Y", "body": body("A")}
            ),
            client.delete("/api/ticket-templates/mine"),
            client.post("/api/ticket-templates/starters"),
            client.put(
                "/api/project-types/development/templates", json={"templates": {"*": "mine"}}
            ),
        ]
        assert [w.status_code for w in writes] == [403] * 5, who.id


def test_a_stale_save_is_refused_and_the_old_state_is_kept_as_a_revision(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    template = make(client)
    edit = {
        "version": 1,
        "label": "Mine v2",
        "kinds": ["task"],
        "body": body("What", "Done when"),
        "hints": {"Done when": "Checkable."},
    }
    saved = client.put("/api/ticket-templates/mine", json=edit)
    assert saved.status_code == 200 and saved.json()["template"]["version"] == 2
    assert saved.json()["template"]["revisions"][0]["version"] == 1  # the state that was replaced
    assert [s["title"] for s in saved.json()["template"]["sections"]] == ["What", "Done when"]
    stale = client.put("/api/ticket-templates/mine", json={**edit, "label": "Lost"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    assert client.get("/api/ticket-templates/mine").json()["template"]["label"] == "Mine v2"
    assert template["version"] == 1


def test_an_assigned_template_cannot_be_archived_a_free_one_can(client: TestClient) -> None:
    as_(client, ADMIN)
    refused = client.delete("/api/ticket-templates/feature")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "template_assigned"
    assert "development" in refused.json()["error"]["detail"]["types"]
    make(client)
    assert client.delete("/api/ticket-templates/mine").json()["template"]["archived"] is True
    assert "mine" not in [
        t["name"] for t in client.get("/api/ticket-templates").json()["templates"]
    ]
    assert "mine" in [
        t["name"] for t in client.get("/api/ticket-templates?archived=1").json()["templates"]
    ]
    onto = client.put("/api/project-types/development/templates", json={"templates": {"*": "mine"}})
    assert onto.status_code == 409  # an archived template is not assigned


def test_the_seed_runs_once_and_starters_only_fill_in_what_is_missing(client: TestClient) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    names = [t["name"] for t in client.get("/api/ticket-templates").json()["templates"]]
    assert (
        names[:3] == ["feature", "bug", "task"] and "personal" in names
    )  # the starter set, in the file's order
    types = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
    assert (
        types["development"]["templates"]["*"] == "feature"
        and types["development"]["ticketTemplate"] == "feature"
    )
    edited = client.get("/api/ticket-templates/bug").json()["template"]
    client.put(
        "/api/ticket-templates/bug",
        json={
            "version": edited["version"],
            "label": "Defect",
            "kinds": ["bug"],
            "body": body("Steps"),
            "hints": {},
        },
    )
    assert (
        store.seed(state.db, state.bus, CONFIG) is False
    )  # a restart: the flag is set, nothing runs
    assert (
        client.get("/api/ticket-templates/bug").json()["template"]["label"] == "Defect"
    )  # the edit stays
    with state.db.write() as conn:  # a starter that is gone (never by the API: only archived)
        conn.execute("DELETE FROM ticket_template_assignments WHERE template_name = 'release'")
        conn.execute("DELETE FROM ticket_templates WHERE name = 'release'")
    added = client.post("/api/ticket-templates/starters").json()
    assert added["added"] == ["release"] and "bug" in added["kept"]
    assert client.get("/api/ticket-templates/bug").json()["template"]["label"] == "Defect"


def test_a_new_ticket_resolves_by_type_and_kind_then_the_types_default(client: TestClient) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute("UPDATE projects SET type = 'development' WHERE slug = 'acme-ops'")
    assigned = client.put(
        "/api/project-types/development/templates",
        json={"templates": {"*": "feature", "bug": "bug"}},
    )
    assert assigned.status_code == 200 and assigned.json()["type"]["templates"] == {
        "*": "feature",
        "bug": "bug",
    }
    for kind, name, via in (("bug", "bug", "kind"), ("task", "feature", "default")):
        got = client.get(f"/api/projects/acme-ops/ticket-template?kind={kind}").json()
        assert (got["template"]["name"], got["via"]) == (name, via)
    with state.db.write() as conn:
        conn.execute("UPDATE projects SET type = NULL WHERE slug = 'acme-ops'")
    assert client.get("/api/projects/acme-ops/ticket-template?kind=bug").json() == {
        "template": None,
        "via": None,
    }


def test_a_damaged_starter_file_leaves_the_seed_open_and_starters_restore_missing_assignments(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    copy_tests_seed(
        config
    )  # CL-752, CL-491.2 PR-2d: the tests' users, agents and projects (conftest.py)
    good = (config / "ticket-templates.json").read_text()
    (config / "ticket-templates.json").write_text("{not json")  # damaged on the first start
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=config,
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as client:
        as_(client, ADMIN)
        state = client.app.state.chl  # type: ignore[attr-defined]
        assert client.get("/api/ticket-templates").json()["templates"] == []
        assert client.post("/api/ticket-templates/starters").status_code == 409  # said, not silent
        (config / "ticket-templates.json").write_text(good)  # repaired: the NEXT start seeds
        assert store.seed(state.db, state.bus, config) is True
        assert store.seed(state.db, state.bus, config) is False
        types = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
        assert types["development"]["templates"]["*"] == "feature"
        # a type without any assignment gets the file's back; one a person set is never touched
        with state.db.write() as conn:
            conn.execute("DELETE FROM ticket_template_assignments WHERE project_type = 'personal'")
        client.put("/api/project-types/marketing/templates", json={"templates": {"*": "feature"}})
        assert client.post("/api/ticket-templates/starters").json()["added"] == []
        types = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
        assert types["personal"]["templates"]["*"] == "personal"
        assert types["marketing"]["templates"] == {"*": "feature"}


def test_a_heading_hidden_in_a_quote_or_a_list_is_refused(client: TestClient) -> None:
    as_(client, ADMIN)
    heading = {
        "type": "heading",
        "attrs": {"level": 2},
        "content": [{"type": "text", "text": "Hidden"}],
    }
    for wrapper in (
        {"type": "blockquote", "content": [heading]},
        {
            "type": "bulletList",
            "content": [{"type": "listItem", "content": [{"type": "paragraph"}, heading]}],
        },
    ):
        envelope = body("What")
        envelope["doc"]["content"].append(wrapper)
        refused = client.post(
            "/api/ticket-templates", json={"name": "nested", "label": "N", "body": envelope}
        )
        assert refused.status_code == 400, refused.text
        assert "top level" in refused.text
    assert client.get("/api/ticket-templates/nested").status_code == 404


def test_a_type_a_person_cleared_stays_empty_after_starters_a_never_seeded_one_gets_its_starters(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    cleared = client.put("/api/project-types/marketing/templates", json={"templates": {}})
    assert cleared.status_code == 200 and cleared.json()["type"]["templates"] == {}
    with state.db.write() as conn:  # a type the seed never reached
        conn.execute("DELETE FROM ticket_template_assignments WHERE project_type = 'personal'")
    assert client.post("/api/ticket-templates/starters").status_code == 200
    types = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
    assert types["marketing"]["templates"] == {}  # the person's empty answer stands
    assert (
        types["personal"]["templates"]["*"] == "personal"
    )  # never set by a person: the starter is back


def test_a_ticket_remembers_the_template_it_was_made_from_one_made_without_has_no_row(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    base = {"project": "acme-ops", "title": "From a template"}
    made = client.post("/api/tickets", json={**base, "template": "bug"})
    assert made.status_code == 201, made.text
    assert made.json()["ticket"]["template"] == {"name": "bug", "version": 1}
    key = made.json()["ticket"]["key"]
    edited = client.get("/api/ticket-templates/bug").json()["template"]
    client.put(
        "/api/ticket-templates/bug",
        json={
            "version": 1,
            "label": "Defect",
            "kinds": ["bug"],
            "body": body("Steps"),
            "hints": {},
        },
    )
    assert edited["version"] == 1
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["template"] == {
        "name": "bug",
        "version": 1,
    }
    plain = client.post("/api/tickets", json={**base, "title": "Plain"})
    assert plain.json()["ticket"]["template"] is None
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert state.db.query_one("SELECT COUNT(*) AS n FROM ticket_template_use")["n"] == 1
    before = state.db.query_one("SELECT COUNT(*) AS n FROM tickets")["n"]
    for name in (
        "no-such-template",
    ):  # a name the server cannot find is refused, nothing is created
        refused = client.post("/api/tickets", json={**base, "template": name})
        assert (
            refused.status_code == 400 and refused.json()["error"]["detail"]["field"] == "template"
        )
    assert state.db.query_one("SELECT COUNT(*) AS n FROM tickets")["n"] == before
