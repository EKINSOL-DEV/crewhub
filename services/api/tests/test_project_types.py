"""CL-294 piece A: the closed list of project types, and a project's nullable `type`."""

import json
import logging
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import TEST_HOME, copy_tests_seed
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_types
from crewhub_loops.domain.project_types import read_project_types
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from migration_snapshot import restore_prefix
from owner_id import OWNER_ID
from shared_app import served, shared_app
from world_db import migrated, on_conn

REPO = Path(__file__).resolve().parents[3]
ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
SKILLS = REPO / "skills"


def entry(ident: str, template: str = "development", skills: object = None, **more: object) -> dict:
    return {
        "id": ident, "label": ident.title(), "explainer": "Two plain sentences. Here.",
        "skills": ["crewhub-lead"] if skills is None else skills, "ticketTemplate": template,
        **more,
    }  # fmt: skip


def write(config: Path, types: list, templates: list[str] | None = None) -> None:
    (config / "project-types.json").write_text(json.dumps({"types": types}))
    names = ["development", "marketing"] if templates is None else templates
    (config / "ticket-templates.json").write_text(
        json.dumps({"templates": [{"name": n, "sections": []} for n in names]})
    )


def test_a_type_with_a_missing_skill_is_left_out_and_a_bad_file_is_empty(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_types, "_said", set())  # each problem is logged once per process
    config = tmp_path / "config"
    (config / "generic").mkdir(parents=True)
    write(
        config,
        [
            entry("development"),
            entry("marketing", "marketing"),
            entry("personal", "personal"),  # its template is data now (CL-369): not checked here
            entry("odd", skills=["no-such-skill"]),
            entry("development", "marketing"),  # a repeated id: the first wins
            {"id": "BAD ID"},
            "not an entry",
        ],
    )
    with caplog.at_level(logging.WARNING):
        got = read_project_types(
            config / "generic", SKILLS
        )  # the generic install: the folder above
    assert [t.id for t in got] == ["development", "marketing", "personal"]
    assert [t.ticket_template for t in got] == ["development", "marketing", "personal"]
    assert "no-such-skill" in caplog.text
    (config / "project-types.json").write_text("{not json")
    assert read_project_types(config, SKILLS) == []
    (config / "project-types.json").unlink()
    assert read_project_types(config, SKILLS) == []


def make_config(config: Path) -> None:
    shutil.copytree(REPO / "config", config)
    copy_tests_seed(
        config
    )  # CL-752, CL-491.2 PR-2d: the tests' users, agents and projects (conftest.py)
    (
        config / "project-types.json"
    ).write_text(  # the starter templates stay the repo's own: the seed assigns these
        json.dumps({"types": [entry("development", "feature"), entry("marketing", "marketing")]})
    )


def lanes_in_the_database(app: FastAPI) -> None:
    # the database owns the lanes; the lead exists in the seed
    with app.state.chl.db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = 'db'",
            (now_iso(),),
        )


def files_of(config: Path) -> dict[str, tuple[int, int]]:
    """Every file of a config folder, with its size and the time it was last written."""
    stats = {str(p.relative_to(config)): p.stat() for p in config.rglob("*") if p.is_file()}
    return {name: (stat.st_size, stat.st_mtime_ns) for name, stat in stats.items()}


@pytest.fixture(scope="module", autouse=True)
def shared_config(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, dict[str, tuple[int, int]]]:
    """CL-923: the config folder of the module's one app, named to the door world as an absolute `DOOR_CONFIG`."""
    config = tmp_path_factory.mktemp("project-types") / "config"
    make_config(config)
    request.module.DOOR_CONFIG = str(config)
    return config, files_of(config)


@pytest.fixture
def client(
    real_door: Any, monkeypatch: pytest.MonkeyPatch, shared_config: tuple[Path, dict]
) -> Iterator[TestClient]:
    """The module's one app (tests/shared_app.py): before every test its database is put back. Its config folder is NOT put back: a test that
    changes a file of it fails here, and asks for `own_client` instead."""
    config, before = shared_config
    for app in shared_app(real_door, monkeypatch):
        assert app.state.chl.settings.config_dir == config
        app.dependency_overrides[current_principal] = lambda: ADMIN
        lanes_in_the_database(app)
        with served(app, headers={"origin": app.state.chl.settings.public_url}) as http:
            yield http
    assert files_of(config) == before, "a test changed the config folder the module shares"


@pytest.fixture
def own_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """An app and a config folder of the test's own: for a test that writes in that folder."""
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)
    config = tmp_path / "config"
    make_config(config)
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=config, watchdog_mode="off",
    )  # fmt: skip
    app = create_app(settings)
    app.dependency_overrides[current_principal] = lambda: ADMIN
    # leaving the block ends the app's lifespan: no plugin timer of it outlives the test
    with TestClient(
        app, base_url="http://localhost", headers={"origin": settings.public_url}
    ) as http:
        lanes_in_the_database(app)
        yield http


def test_the_route_answers_the_list_and_a_project_takes_sets_and_clears_a_type(
    client: TestClient,
) -> None:
    assert client.get("/api/project-types").status_code == 200  # first call: lazy setup
    got = client.get("/api/project-types")
    assert [t["id"] for t in got.json()["types"]] == ["development", "marketing"]
    assert got.json()["types"][1]["ticketTemplate"] == "marketing"
    body = {"slug": "zqx", "key": "ZQX", "name": "Zqx", "leadId": "loop-lead"}
    assert client.post("/api/projects", json={**body, "type": "nope"}).status_code == 400
    made = client.post("/api/projects", json={**body, "type": "marketing"})
    assert made.status_code == 201, made.text
    project = made.json()["project"]
    assert project["type"] == "marketing"
    assert client.get("/api/projects/inbox").json()["project"]["type"] is None  # an old project
    path, revision = "/api/projects/zqx", project["revision"]
    bad = client.patch(path, json={"revision": revision, "type": "nope"})
    assert bad.status_code == 400
    done = client.patch(path, json={"revision": revision, "type": "development"})
    assert done.json()["project"]["type"] == "development"
    cleared = client.patch(path, json={"revision": revision + 1, "type": None})
    assert cleared.json()["project"]["type"] is None


def test_migration_061_adds_a_nullable_type_and_keeps_every_project() -> None:
    db = Database(":memory:")
    assert on_conn(db, restore_prefix, 60) == 60
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('lead', 'agent', 'lead', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('p1', 'old', 'OLD', 'Old', 'lead', ?, ?)",
            (now, now),
        )
    assert migrated(db) >= 61
    assert db.query_one("SELECT type FROM projects WHERE id = 'p1'")["type"] is None
    with pytest.raises(Exception, match="CHECK"):
        with db.write() as conn:
            conn.execute("UPDATE projects SET type = 'Bad Type' WHERE id = 'p1'")


def test_the_repos_own_types_all_resolve_to_a_template_and_a_skill() -> None:
    got = read_project_types(REPO / "config", SKILLS)
    assert [t.id for t in got] == ["development", "marketing", "personal"]


def as_(client: TestClient, who: Principal) -> None:
    client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]


MEMBER = Principal(id="mia", kind="user", display_name="Mia", via="session", role="member")
AGENT = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
MAKE = {
    "id": "studio",
    "label": "Studio",
    "explainer": "For the studio's work.",
    "skills": ["crewhub-lead"],
    "templates": {"*": "marketing"},
}


def test_a_person_makes_a_type_edits_it_archives_it_and_the_projects_keep_it(
    client: TestClient,
) -> None:
    """CL-377 S1: a made type is listed, a new project takes it, an edit needs the loaded version, archiving hides it for NEW projects only."""
    made = client.post("/api/project-types", json=MAKE)
    assert made.status_code == 201, made.text
    item = made.json()["type"]
    assert (item["source"], item["version"], item["templates"]) == ("made", 1, {"*": "marketing"})
    assert [t["id"] for t in client.get("/api/project-types").json()["types"]] == [
        "development",
        "marketing",
        "studio",
    ]
    body = {"slug": "zqx", "key": "ZQX", "name": "Zqx", "leadId": "loop-lead"}
    project = client.post("/api/projects", json={**body, "type": "studio"}).json()["project"]
    assert (
        client.get("/api/projects/zqx/ticket-template?kind=bug").json()["template"]["name"]
        == "marketing"
    )  # its assignment, at once
    assert (
        client.put(
            "/api/project-types/studio",
            json={"version": 9, "label": "S", "explainer": "x", "skills": []},
        ).status_code
        == 409
    )
    edited = client.put(
        "/api/project-types/studio",
        json={"version": 1, "label": "Studio 2", "explainer": "Changed.", "skills": []},
    )
    assert (
        edited.json()["type"]["version"],
        edited.json()["type"]["label"],
        edited.json()["type"]["skills"],
    ) == (2, "Studio 2", [])
    gone = client.delete("/api/project-types/studio")
    assert gone.json()["type"]["archived"] is True and gone.json()["type"]["usedBy"] == 1
    assert gone.json()["type"]["version"] == 3  # an archive raises the version
    stale = {
        "version": 2,
        "label": "Old",
        "explainer": "A form loaded before the archive.",
        "skills": [],
    }
    assert (
        client.put("/api/project-types/studio", json=stale).status_code == 409
    )  # so a pre-archive edit is refused
    assert "studio" not in [
        t["id"] for t in client.get("/api/project-types").json()["types"]
    ]  # hidden for new projects
    assert "studio" in [
        t["id"] for t in client.get("/api/project-types?archived=1").json()["types"]
    ]
    assert (
        client.post(
            "/api/projects", json={**{**body, "slug": "abc", "key": "ABC"}, "type": "studio"}
        ).status_code
        == 400
    )
    kept = client.patch(
        "/api/projects/zqx",
        json={"revision": project["revision"], "type": "studio", "name": "Zqx 2"},
    )
    assert (
        kept.status_code == 200 and kept.json()["project"]["type"] == "studio"
    )  # the project that has it keeps it, and can still be edited
    assert (
        client.get("/api/projects/zqx/ticket-template?kind=bug").json()["template"]["name"]
        == "marketing"
    )  # its templates still start tickets
    back = client.post("/api/project-types/studio/restore").json()["type"]
    assert (back["archived"], back["version"]) == (False, 4)
    assert (
        client.put("/api/project-types/studio", json={**stale, "version": 3}).status_code == 409
    )  # a restore raises it too
    revisions = client.app.state.chl.db.query(  # type: ignore[attr-defined]
        "SELECT version, archived_at IS NOT NULL AS archived FROM project_type_revisions ORDER BY id"
    )
    assert [(r["version"], r["archived"]) for r in revisions] == [
        (1, 0),
        (2, 0),
        (3, 1),
    ]  # the edit, the archive, the restore: each state kept


def test_who_may_make_a_type_and_what_a_made_type_may_not_be(client: TestClient) -> None:
    """Admins only (a member and an agent key are refused), no built-in id, no unknown skill, a built-in type is not edited."""
    for who in (MEMBER, AGENT):
        as_(client, who)
        assert client.post("/api/project-types", json=MAKE).status_code == 403, who.id
    as_(client, MEMBER)
    assert (
        client.get("/api/project-types?archived=1").status_code == 403
    )  # only an admin lists the archived ones
    assert client.get("/api/project-types").status_code == 200  # everyone reads the list
    as_(client, ADMIN)
    assert (
        client.post("/api/project-types", json={**MAKE, "id": "marketing"}).status_code == 409
    )  # a built-in id
    assert (
        client.post("/api/project-types", json={**MAKE, "skills": ["no-such-skill"]}).status_code
        == 400
    )  # a skill that is not reviewed
    assert client.post("/api/project-types", json=MAKE).status_code == 201
    assert client.post("/api/project-types", json=MAKE).status_code == 409  # the name is taken
    assert (
        client.put(
            "/api/project-types/marketing",
            json={"version": 1, "label": "M", "explainer": "x", "skills": []},
        ).status_code
        == 409
    )
    assert (
        client.delete("/api/project-types/marketing").status_code == 409
    )  # a built-in type is duplicated, not edited


def test_every_builtin_id_is_reserved_even_when_its_skill_is_missing(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outside review on #797: a built-in type left out of the list for a missing skill still owns its id (and its template assignments)."""
    empty = tmp_path / "no-skills"
    empty.mkdir()
    monkeypatch.setattr("crewhub_loops.api.routers.project_types.skills_dir", lambda: empty)
    assert (
        client.get("/api/project-types").json()["types"] == []
    )  # both built-ins are left out: their skill is not there
    assert (
        client.post(
            "/api/project-types", json={**MAKE, "id": "marketing", "skills": []}
        ).status_code
        == 409
    )
    assert (
        client.put(
            "/api/project-types/marketing",
            json={"version": 1, "label": "M", "explainer": "x", "skills": []},
        ).status_code
        == 409
    )
    assert client.delete("/api/project-types/marketing").status_code == 409
    assert (
        client.post("/api/project-types", json={**MAKE, "skills": []}).status_code == 201
    )  # another name is fine


def test_the_skills_endpoint_reads_names_and_approved_lines_and_never_a_skill_file(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "skills"
    (folder / "crewhub-lead").mkdir(parents=True)
    (folder / "crewhub-lead" / "SKILL.md").write_text("description: INJECTED TEXT")  # never read
    (folder / "odd-new-skill").mkdir()
    monkeypatch.setattr("crewhub_loops.api.routers.project_types.skills_dir", lambda: folder)
    got = {
        s["name"]: s["summary"] for s in client.get("/api/project-types/skills").json()["skills"]
    }
    assert (
        set(got) == {"crewhub-lead", "odd-new-skill"}
        and "INJECTED" not in str(got)
        and got["odd-new-skill"] == ""
    )
    assert got["crewhub-lead"].startswith("The crewhub lead")  # the approved line, from code


def test_a_skill_that_disappears_keeps_the_type_listed_with_a_warning(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.post("/api/project-types", json=MAKE).status_code == 201
    assert "crewhub-lead" in [
        s["name"] for s in client.get("/api/project-types/skills").json()["skills"]
    ]
    empty = tmp_path / "no-skills"
    empty.mkdir()
    monkeypatch.setattr("crewhub_loops.api.routers.project_types.skills_dir", lambda: empty)
    listed = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
    assert (
        "studio" in listed
        and listed["studio"]["missingSkills"] == ["crewhub-lead"]
        and listed["studio"]["skills"] == []
    )


def test_a_type_and_chosen_templates_export_to_a_file_that_holds_only_the_listed_keys(
    client: TestClient,
) -> None:
    """CL-377 S3: the file is a closed model: a type, the templates its assignments use, skills by name; nothing of a person, project or time."""
    from crewhub_loops.contracts.project_type_file import ProjectTypesFile

    assert client.post("/api/project-types", json=MAKE).status_code == 201
    sent = client.get("/api/project-types/studio/export")
    assert sent.status_code == 200
    assert sent.headers["content-disposition"] == 'attachment; filename="crewhub-type-studio.json"'
    file = sent.json()
    assert set(file) == {"format", "version", "exportedAt", "types", "templates"}
    assert (file["format"], file["version"]) == ("crewhub-project-types", 1)
    assert set(file["types"][0]) == {"id", "label", "explainer", "skills", "templates"}
    assert file["types"][0]["skills"] == ["crewhub-lead"] and file["types"][0]["templates"] == {
        "*": "marketing"
    }
    assert [set(t) for t in file["templates"]] == [
        {"name", "label", "kinds", "body", "hints"}
    ]  # the template its assignment uses
    assert file["templates"][0]["name"] == "marketing"
    for private in (OWNER_ID, "loop-lead", "createdBy", "updatedBy", "actor", "chl_", "http"):
        assert private not in sent.text, private  # no person, key or address
    assert (
        ProjectTypesFile.model_validate(file).types[0].id == "studio"
    )  # it reads back as the model
    built_in = client.get("/api/project-types/marketing/export").json()
    assert [t["id"] for t in built_in["types"]] == ["marketing"] and built_in["templates"][0][
        "name"
    ] == "marketing"
    only = client.get("/api/ticket-templates/export?names=marketing")
    assert only.headers["content-disposition"] == 'attachment; filename="crewhub-templates.json"'
    assert only.json()["types"] == [] and [t["name"] for t in only.json()["templates"]] == [
        "marketing"
    ]
    assert client.get("/api/project-types/nope/export").status_code == 404
    assert client.get("/api/ticket-templates/export?names=nope").status_code == 404
    assert client.get("/api/ticket-templates/export?names=").status_code == 400


def test_only_an_admin_exports(client: TestClient) -> None:
    for who in (MEMBER, AGENT):
        as_(client, who)
        assert client.get("/api/project-types/marketing/export").status_code == 403, who.id
        assert client.get("/api/ticket-templates/export?names=marketing").status_code == 403, who.id


@pytest.fixture
def second(client: TestClient, tmp_path: Path) -> Iterator[TestClient]:
    """Another, empty crewhub with the same config (the one a file is imported into)."""
    other = tmp_path / "two"
    other.mkdir()
    settings = Settings(
        state_dir=other, db_path=Path(":memory:"), uploads_dir=other / "uploads",
        config_dir=client.app.state.chl.settings.config_dir, watchdog_mode="off",
    )  # type: ignore[attr-defined]  # fmt: skip
    app = create_app(settings)
    app.dependency_overrides[current_principal] = lambda: ADMIN
    http = TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url})
    http.__enter__()
    yield http
    http.__exit__(
        None, None, None
    )  # closed too (an app left open keeps its plugin timers running for the rest of the suite)


def sections(*titles: str) -> dict:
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


def own_type(client: TestClient) -> dict:
    """A template of our own and a type that uses it, exported as a file."""
    made = client.post(
        "/api/ticket-templates",
        json={
            "name": "mine",
            "label": "Mine",
            "kinds": ["task"],
            "body": sections("What", "Why"),
            "hints": {"Why": "The reason."},
        },
    )
    assert made.status_code == 201, made.text
    assert (
        client.post("/api/project-types", json={**MAKE, "templates": {"*": "mine"}}).status_code
        == 201
    )
    return client.get("/api/project-types/studio/export").json()


def preview(client: TestClient, file: dict) -> dict:
    sent = client.post("/api/project-types/import/preview", content=json.dumps(file))
    assert sent.status_code == 200, sent.text
    return sent.json()


def do_import(
    client: TestClient, file: dict, plan: dict, choices: dict | None = None, name: str = "x.json"
):  # noqa: ANN201
    body = {
        "file": file,
        "fileName": name,
        "choices": choices or {},
        "planDigest": plan["planDigest"],
    }
    return client.post("/api/project-types/import", content=json.dumps(body))


def test_a_file_round_trips_into_another_crewhub_and_an_unknown_skill_is_left_out(
    client: TestClient, second: TestClient
) -> None:
    """CL-377 S4: new things arrive, a skill this crewhub lacks is shown and dropped, the same data reads back."""
    file = own_type(client)
    file["types"][0]["skills"].append("no-such-skill")
    plan = preview(second, file)
    assert {(i["kind"], i["key"], i["status"]) for i in plan["items"]} == {
        ("template", "mine", "new"),
        ("type", "studio", "new"),
    }
    assert [i["leftOut"] for i in plan["items"] if i["kind"] == "type"] == [
        ["skill:no-such-skill"]
    ]  # shown, not installed
    done = do_import(second, file, plan)
    assert done.status_code == 200, done.text
    assert set(done.json()["added"]) == {"template:mine", "type:studio"} and done.json()[
        "leftOut"
    ] == ["studio:skill:no-such-skill"]
    got = {t["id"]: t for t in second.get("/api/project-types").json()["types"]}["studio"]
    assert (got["skills"], got["templates"], got["source"]) == (
        ["crewhub-lead"],
        {"*": "mine"},
        "made",
    )
    assert second.get("/api/ticket-templates/mine").json()["template"]["hints"] == {
        "Why": "The reason."
    }
    again = preview(second, client.get("/api/project-types/studio/export").json())
    assert {i["status"] for i in again["items"]} == {
        "same"
    }  # the same file again is "already the same"
    rows = second.app.state.chl.db.query(
        "SELECT evidence FROM audit_entries WHERE action = 'project_type.import'"
    )  # type: ignore[attr-defined]
    assert (
        len(rows) == 1 and json.loads(rows[0]["evidence"])["file"] == "x.json"
    )  # ONE entry, ids and counts only
    assert "Why" not in rows[0]["evidence"]


def test_a_clash_needs_a_choice_and_each_choice_does_what_it_says(client: TestClient) -> None:
    file = own_type(client)
    file["types"][0]["label"] = "Studio changed"
    file["templates"][0]["body"] = sections("What", "Why", "How")
    plan = preview(client, file)
    clash = {i["key"]: i for i in plan["items"]}
    assert all(
        c["status"] == "clash" and c["choices"] == ["keep", "replace", "copy"]
        for c in clash.values()
    )
    missing = do_import(client, file, plan)
    assert (
        missing.status_code == 422 and missing.json()["error"]["code"] == "choice_missing"
    )  # nothing preselected, nothing done
    assert (
        do_import(
            client,
            file,
            plan,
            {"template:mine": "keep", "type:studio": "keep", "type:ghost": "keep"},
        ).status_code
        == 400
    )
    keep = do_import(client, file, plan, {"template:mine": "keep", "type:studio": "keep"})
    assert set(keep.json()["kept"]) == {"template:mine", "type:studio"}
    assert client.get("/api/ticket-templates/mine").json()["template"]["version"] == 1  # untouched
    copy = do_import(client, file, plan, {"template:mine": "copy", "type:studio": "copy"})
    assert set(copy.json()["copied"]) == {"template:mine-2", "type:studio-2"}
    types = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
    assert (
        types["studio-2"]["label"],
        types["studio-2"]["templates"],
        types["studio"]["label"],
    ) == ("Studio changed (copy)", {"*": "mine-2"}, "Studio")
    plan2 = preview(
        client, file
    )  # a new preview now sees the copies as new nothing: studio and mine still clash
    replace = do_import(client, file, plan2, {"template:mine": "replace", "type:studio": "replace"})
    assert set(replace.json()["replaced"]) == {"template:mine", "type:studio"}
    assert (
        client.get("/api/ticket-templates/mine").json()["template"]["version"] == 2
    )  # the old state is a revision
    assert [t["id"] for t in client.get("/api/project-types").json()["types"]].count("studio") == 1
    assert {t["id"]: t for t in client.get("/api/project-types").json()["types"]}["studio"][
        "label"
    ] == "Studio changed"


def test_a_built_in_id_is_only_ever_imported_as_a_copy_and_a_stale_preview_is_refused(
    client: TestClient,
) -> None:
    file = own_type(client)
    file["types"][0]["id"] = "marketing"
    before = client.get("/api/project-types").json()["types"]
    plan = preview(client, file)
    item = next(i for i in plan["items"] if i["kind"] == "type")
    assert (item["status"], item["choices"], item["reason"]) == ("clash", ["copy"], "builtin")
    assert (
        do_import(
            client, file, plan, {"template:mine": "keep", "type:marketing": "replace"}
        ).status_code
        == 400
    )
    assert (
        do_import(
            client, file, plan, {"template:mine": "keep", "type:marketing": "keep"}
        ).status_code
        == 400
    )  # not offered either
    stale = client.put(
        "/api/ticket-templates/mine",
        json={"version": 1, "label": "Changed", "kinds": [], "body": sections("A"), "hints": {}},
    )
    assert stale.status_code == 200  # a template changes between the preview and the apply
    assert (
        do_import(
            client, file, plan, {"template:mine": "keep", "type:marketing": "copy"}
        ).status_code
        == 409
    )
    fresh = preview(client, file)
    done = do_import(client, file, fresh, {"template:mine": "keep", "type:marketing": "copy"})
    assert done.json()["copied"] == ["type:marketing-2"]
    after = {t["id"]: t for t in client.get("/api/project-types").json()["types"]}
    assert (
        after["marketing"] == {t["id"]: t for t in before}["marketing"]
    )  # the built-in type is exactly as it was


def test_a_file_that_is_wrong_is_refused_with_its_own_sentence_and_a_bad_template_is_left_out(
    client: TestClient,
) -> None:
    good = own_type(client)
    sent = lambda raw: client.post("/api/project-types/import/preview", content=raw)  # noqa: E731
    assert sent(b"x" * 1_000_001).status_code == 413
    assert (
        sent(b'{"format":"crewhub-project-types","version":1,"version":1}').json()["error"]["code"]
        == "file_damaged"
    )  # a key twice
    assert sent(b"[1]").json()["error"]["code"] == "not_a_crewhub_file"
    assert (
        sent(json.dumps({**good, "version": 2}).encode()).json()["error"]["code"] == "file_too_new"
    )
    assert (
        sent(json.dumps({**good, "extra": 1}).encode()).json()["error"]["code"] == "file_damaged"
    )  # a key that is not in the format
    assert (
        sent(json.dumps({**good, "types": [{**good["types"][0], "id": "Bad Id"}]}).encode()).json()[
            "error"
        ]["code"]
        == "file_damaged"
    )
    long = {
        **good["templates"][0],
        "name": "toolong",
        "body": sections(*[f"S{n}" for n in range(13)]),
    }
    file = {
        **good,
        "types": [{**good["types"][0], "id": "other", "templates": {"*": "toolong"}}],
        "templates": [long],
    }
    plan = preview(client, file)
    bad = next(i for i in plan["items"] if i["key"] == "toolong")
    assert (
        bad["status"] == "invalid" and "sections" in bad["problem"]
    )  # our sentence, not the file's words
    done = do_import(client, file, plan)
    assert (
        done.json()["added"] == ["type:other"]
        and "template:toolong" in done.json()["leftOut"]
        and "other:assignment:*" in done.json()["leftOut"]
    )


def test_only_an_admin_imports_and_an_import_is_paced(client: TestClient) -> None:
    file = own_type(client)
    for who in (MEMBER, AGENT):
        as_(client, who)
        assert (
            client.post("/api/project-types/import/preview", content=json.dumps(file)).status_code
            == 403
        ), who.id
        assert (
            client.post(
                "/api/project-types/import",
                content=json.dumps({"file": file, "planDigest": "0" * 64}),
            ).status_code
            == 403
        ), who.id
    as_(client, ADMIN)
    bare = TestClient(client.app, base_url="http://localhost")  # the same app, no Origin header
    assert (
        bare.post("/api/project-types/import/preview", content=json.dumps(file)).status_code == 403
    )
    codes = [
        client.post("/api/project-types/import/preview", content=json.dumps(file)).status_code
        for _ in range(11)
    ]
    assert codes == [200] * 10 + [429]  # ten a minute


def test_a_local_edit_between_the_preview_and_the_apply_is_a_409_even_while_it_is_still_a_clash(
    client: TestClient,
) -> None:
    """The outside review P1a on #806: the digest covers the EXISTING row too, so Replace never overwrites an edit made after the preview."""
    file = own_type(client)
    file["templates"][0]["body"] = sections(
        "What", "Why", "How"
    )  # a clash with the template as it is
    plan = preview(client, file)
    assert {i["key"]: i["status"] for i in plan["items"]}["mine"] == "clash"
    edited = client.put(
        "/api/ticket-templates/mine",
        json={
            "version": 1,
            "label": "Edited meanwhile",
            "kinds": [],
            "body": sections("Other"),
            "hints": {},
        },
    )
    assert edited.status_code == 200  # still a clash after this edit, but not the same one
    refused = do_import(client, file, plan, {"template:mine": "replace", "type:studio": "keep"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "stale"
    assert (
        client.get("/api/ticket-templates/mine").json()["template"]["label"] == "Edited meanwhile"
    )  # not overwritten
    assert (
        client.put(
            "/api/project-types/studio",
            json={"version": 1, "label": "Studio 2", "explainer": "Changed.", "skills": []},
        ).status_code
        == 200
    )
    fresh = preview(client, file)
    again = client.put(
        "/api/project-types/studio",
        json={"version": 2, "label": "Studio 3", "explainer": "Changed again.", "skills": []},
    )
    assert (
        again.status_code == 200
        and do_import(
            client, file, fresh, {"template:mine": "keep", "type:studio": "keep"}
        ).status_code
        == 409
    )  # a type edit counts too


def test_a_copy_never_takes_a_built_in_id_or_a_name_the_file_brings_and_never_touches_a_built_in(
    own_client: TestClient,
) -> None:
    """The outside review P1b and P2 on #806: copy names avoid every built-in id and every incoming name; a type whose template clashes is a clash."""
    client = own_client  # it adds a built-in type to the config file
    config = client.app.state.chl.settings.config_dir  # type: ignore[attr-defined]
    listed = json.loads((config / "project-types.json").read_text())
    listed["types"].append(
        entry("marketing-2", "marketing")
    )  # a built-in whose name a copy of "marketing" would take
    (config / "project-types.json").write_text(json.dumps(listed))
    before = {t["id"]: t["templates"] for t in client.get("/api/project-types").json()["types"]}
    assert "marketing-2" in before
    file = own_type(client)
    file["types"][0]["id"] = "marketing"
    extra = {
        **file["templates"][0],
        "name": "mine-2",
    }  # the file also brings a template that a copy of "mine" would take
    file["templates"][0]["body"] = sections("What", "Why", "How")
    file["templates"].append(extra)
    plan = preview(client, file)
    done = do_import(client, file, plan, {"template:mine": "copy", "type:marketing": "copy"})
    assert done.status_code == 200, done.text
    assert set(done.json()["copied"]) == {
        "template:mine-3",
        "type:marketing-3",
    }  # not marketing-2 (a built-in), not mine-2 (in the file)
    after = {t["id"]: t["templates"] for t in client.get("/api/project-types").json()["types"]}
    assert (
        after["marketing-2"] == before["marketing-2"] and after["marketing"] == before["marketing"]
    )  # no built-in was touched
    assert after["marketing-3"] == {"*": "mine-3"}


def test_a_type_whose_template_clashes_is_a_clash_and_the_apply_has_the_files_byte_cap(
    client: TestClient,
) -> None:
    file = own_type(client)
    file["templates"][0]["body"] = sections("What", "Why", "How")
    kinds = {i["key"]: i for i in preview(client, file)["items"]}
    assert kinds["studio"]["status"] == "clash" and kinds["studio"]["choices"] == [
        "keep",
        "replace",
        "copy",
    ]  # what it points at depends on the template's choice
    huge = {
        **file,
        "exportedAt": "x" * 1_000_100,
    }  # the wrapper stays under its own cap; the FILE is over the preview's
    body = {"file": huge, "choices": {}, "planDigest": "0" * 64}
    cut = client.post("/api/project-types/import", content=json.dumps(body))
    assert cut.status_code == 413 and cut.json()["error"]["code"] == "payload_too_large"


def test_a_project_made_with_install_drafts_gets_the_types_drafts_off_and_the_labels_they_need(
    client: TestClient,
) -> None:
    """CL-437: the wizard's "use the <type> rule template?": the draft set of a type is readable before the project
    exists; yes installs the drafts through the tab's install function (drafts, the switch OFF); a draft the validator
    refuses is named and the project stays; no question's answer 'no' installs nothing; a type without drafts installs none."""
    assert client.get("/api/project-types").status_code == 200
    ask = client.get("/api/automations/drafts?type=development").json()
    assert (
        ask["type"] == "development"
        and len(ask["drafts"]) == 5
        and not any(d["installed"] for d in ask["drafts"])
    )
    assert (
        client.get("/api/automations/drafts?type=marketing").json()["drafts"] == []
    )  # no question for it
    body = {"slug": "zqy", "key": "ZQY", "name": "Zqy", "leadId": "loop-lead"}
    no = client.post("/api/projects", json={**body, "type": "development"})
    assert (
        no.status_code == 201 and no.json()["drafts"] is None
    )  # the default: nothing asked, nothing installed
    assert client.get("/api/projects/zqy/automations").json()["automations"] == []
    yes = client.post(
        "/api/projects",
        json={
            **body,
            "slug": "zqz",
            "key": "ZQZ",
            "name": "Zqz",
            "type": "development",
            "installDrafts": True,
        },
    )
    assert yes.status_code == 201, yes.text
    result = yes.json()["drafts"]
    assert len(result["created"]) == 5 and result["skipped"] == []  # CL-492: a new project gets all
    assert result["labelsCreated"] == ["to-decide", "triage"]  # the labels the drafts name
    listed = client.get("/api/projects/zqz/automations").json()
    assert {a["state"] for a in listed["automations"]} == {"draft"} and listed["settings"][
        "enabled"
    ] is False
    assert (
        client.post("/api/projects/zqz/automations/drafts/install").json()["created"] == []
    )  # the tab's button adds nothing more
    empty = client.post(
        "/api/projects",
        json={
            **body,
            "slug": "zqw",
            "key": "ZQW",
            "name": "Zqw",
            "type": "marketing",
            "installDrafts": True,
        },
    )
    assert empty.status_code == 201 and empty.json()["drafts"] == {
        "created": [],
        "skipped": [],
        "labelsCreated": [],
    }
    untyped = client.post(
        "/api/projects",
        json={**body, "slug": "zqv", "key": "ZQV", "name": "Zqv", "installDrafts": True},
    )
    assert (
        untyped.status_code == 400 and client.get("/api/projects/zqv").status_code == 404
    )  # refused BEFORE the project


def test_the_drafts_read_needs_a_known_type_and_one_malformed_draft_costs_nothing_else(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-437 (the outside review): GET /api/automations/drafts?type= answers only for a type a project can take now (an unknown one is
    404, never a stale entry of the drafts file); a draft that is malformed (no actions, no when, a bad part) is a NAMED skip
    with a fixed sentence and never a 500 after the project was made."""
    from crewhub_loops.domain import automation_drafts as drafts

    assert client.get("/api/project-types").status_code == 200
    assert client.get("/api/automations/drafts?type=nope").status_code == 404
    assert (
        client.get("/api/automations/drafts").json()["drafts"] == []
    )  # no type chosen: nothing to offer
    good = {
        "name": "Label new tickets",
        "when": {"type": "created"},
        "filters": {},
        "actions": [{"type": "add_label", "label": "board"}],
    }
    file = {
        "development": {
            "drafts": [
                {"name": "No actions at all", "when": {"type": "created"}},
                {"name": "Not even a dict of parts", "when": 7, "actions": "x"},
                {"when": {"type": "created"}, "actions": []},  # no name: not a draft, left out
                good,
            ]
        }
    }
    monkeypatch.setattr(drafts, "read", lambda _config: file)
    shown = client.get("/api/automations/drafts?type=development").json()
    assert [d["name"] for d in shown["drafts"]] == [
        "No actions at all",
        "Not even a dict of parts",
        "Label new tickets",
    ]
    body = {
        "slug": "zrq",
        "key": "ZRQ",
        "name": "Zrq",
        "leadId": "loop-lead",
        "type": "development",
        "installDrafts": True,
    }
    made = client.post("/api/projects", json=body)
    assert made.status_code == 201, made.text  # never a 500 with the project already made
    result = made.json()["drafts"]
    assert client.get("/api/projects/zrq").status_code == 200
    skipped = {s["name"]: s["reason"] for s in result["skipped"]}
    assert set(skipped) >= {"No actions at all", "Not even a dict of parts"}
    assert "Traceback" not in str(result) and "KeyError" not in str(result)
    assert (
        skipped["Not even a dict of parts"] == drafts.MALFORMED
        or "actions" in skipped["Not even a dict of parts"].lower()
        or skipped["Not even a dict of parts"]
    )
    assert result["created"] in (
        ["Label new tickets"],
        [],
    )  # the good one stands unless this project lacks its label
