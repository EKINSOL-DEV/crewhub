"""CL-277: the List, the Archive and the Releases tables sort on the SERVER (column headers). A closed list of columns per
route mapped to fixed SQL, ties by id across pages, a cursor tied to its sort, and no `sort` = the old page, byte for byte.
In memory, through the real app."""

import base64
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
CONFIG = Path(__file__).resolve().parents[3] / "config"
SLUG = "crewhub-loops"
TITLES = ["delta", "Alpha", "charlie", "bravo", "echo", "Alpha"]  # a case-mixed title and a tie
PRIORITIES = ["low", "urgent", "normal", "high", "normal", "urgent"]


def _cursor(values: list[object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode().rstrip("=")


@pytest.fixture(scope="module")
def world(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[TestClient, list[dict], list[dict]]]:
    tmp = tmp_path_factory.mktemp("sort")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with record_in_memory_for_module_app(), TestClient(app, base_url="http://localhost") as c:
        assert not list(tmp.rglob("write-boundary.db*"))
        app.dependency_overrides[current_principal] = lambda: ADMIN
        made: list[dict] = []  # archived below: the Archive and the releases
        listed: list[dict] = []  # stay on the List
        for batch in (made, listed):
            for title, prio in zip(TITLES, PRIORITIES, strict=True):
                r = c.post(
                    "/api/tickets",
                    json={"project": SLUG, "title": title, "kind": "task", "priority": prio},
                    headers={"origin": settings.public_url},
                )
                assert r.status_code < 300, r.text
                batch.append(r.json()["ticket"])
        project_id = made[0]["projectId"] if "projectId" in made[0] else None
        now = now_iso()
        with app.state.chl.db.write() as conn:
            pid = (
                project_id
                or conn.execute("SELECT id FROM projects WHERE slug = ?", (SLUG,)).fetchone()["id"]
            )
            conn.execute(
                f"INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by) VALUES (?, 'releases', 'true', 1, ?, '{OWNER_ID}') ON CONFLICT(project_id, key) DO UPDATE SET value = 'true'",
                (pid, now),
            )
            for i, t in enumerate(
                made
            ):  # archive them all, in a different order from their keys; two get a release
                conn.execute(
                    "UPDATE tickets SET status = 'done', closed_at = ?, archived_at = ? WHERE id = ?",
                    (f"2026-01-0{i + 1}T00:00:00Z", f"2026-02-0{6 - i}T00:00:00Z", t["id"]),
                )
            for n, (idx, state, title) in enumerate(
                [(0, "published", "Zed"), (1, "published", "apple"), (2, "draft", "Mid")], 1
            ):
                conn.execute(
                    "INSERT INTO releases (id, project_id, number, title, state, ticket_id, requested_lead_id, created_by, created_at, updated_at, published_at)"
                    f" VALUES (?, ?, ?, ?, ?, ?, '{OWNER_ID}', '{OWNER_ID}', ?, ?, ?)",
                    (
                        f"rl_{n:012d}",
                        pid,
                        n,
                        title,
                        state,
                        made[idx]["id"],
                        now,
                        now,
                        f"2026-03-0{n}T00:00:00Z" if state == "published" else None,
                    ),
                )
        yield c, made, listed


def _get(c: TestClient, path: str, **q: object) -> dict:
    r = c.get(path, params=q)
    assert r.status_code == 200, r.text
    return r.json()


def _walk(c: TestClient, path: str, key: str, limit: int, **q: object) -> list[dict]:
    out: list[dict] = []
    cursor = None
    for _ in range(20):
        page = _get(c, path, limit=limit, **q, **({"cursor": cursor} if cursor else {}))
        out += page[key]
        cursor = page["nextCursor"]
        if cursor is None:
            return out
    raise AssertionError("the cursor never ended")


LIST = f"/api/tickets?project={SLUG}"


def test_list_sorts_by_each_column_and_direction(world) -> None:
    c, _, listed = world
    mine = {t["id"] for t in listed}
    base = "/api/tickets"
    for col, key in [
        ("title", lambda t: t["title"].lower()),
        ("priority", lambda t: ["urgent", "high", "normal", "low"].index(t["priority"])),
    ]:
        for d in ("asc", "desc"):
            got = [
                t
                for t in _walk(c, base, "tickets", 50, project=SLUG, sort=col, dir=d)
                if t["id"] in mine
            ]
            keys = [key(t) for t in got]
            assert keys == sorted(keys, reverse=d == "desc"), (col, d)
    for col in ("key", "status", "assignee", "updated"):
        assert len(
            [
                t
                for t in _walk(c, base, "tickets", 50, project=SLUG, sort=col, dir="desc")
                if t["id"] in mine
            ]
        ) == len(TITLES)


def test_ties_break_by_id_across_pages_and_no_row_is_lost(world) -> None:
    c, _, listed = world
    for d in ("asc", "desc"):
        got = _walk(
            c, "/api/tickets", "tickets", 1, project=SLUG, sort="priority", dir=d
        )  # two urgent, two normal: ties
        ids = [t["id"] for t in got]
        assert set(t["id"] for t in listed) <= set(ids) and len(set(ids)) == len(ids)
        assert ids == [
            t["id"]
            for t in _walk(c, "/api/tickets", "tickets", 50, project=SLUG, sort="priority", dir=d)
        ]


def test_archive_and_releases_sort_and_page(world) -> None:
    c, made, _ = world
    arch = f"/api/projects/{SLUG}/archive"
    for col in ("key", "title", "kind", "closed", "archived", "release"):
        for d in ("asc", "desc"):
            whole = [t["id"] for t in _walk(c, arch, "tickets", 50, sort=col, dir=d)]
            paged = [t["id"] for t in _walk(c, arch, "tickets", 2, sort=col, dir=d)]
            assert whole == paged and len(whole) == len(made), (col, d)
    closed = [t["id"] for t in _walk(c, arch, "tickets", 50, sort="closed", dir="asc")]
    assert closed == [t["id"] for t in made]  # closed_at rises with the creation order
    rel = f"/api/projects/{SLUG}/releases"
    titles = [r["title"] for r in _walk(c, rel, "releases", 1, sort="title", dir="asc")]
    assert titles == ["apple", "Mid", "Zed"]  # the draft is an ordinary row once a sort is sent
    pub = [r["title"] for r in _walk(c, rel, "releases", 50, sort="published", dir="asc")]
    assert pub == ["Zed", "apple", "Mid"]  # the draft has no date: last when ascending
    assert [
        r["title"]
        for r in _walk(c, rel, "releases", 50, sort="tickets", dir="desc", state="published")
    ] != []


def test_no_sort_is_the_old_page_with_the_old_cursor(world) -> None:
    c, _, _ = world
    page = _get(c, "/api/tickets", project=SLUG, limit=2)
    assert len(json.loads(base64.urlsafe_b64decode(page["nextCursor"] + "=="))) == 2
    stamps = [t["updatedAt"] for t in page["tickets"]]
    assert stamps == sorted(stamps, reverse=True)
    rel = _get(c, f"/api/projects/{SLUG}/releases")["releases"]
    assert [r["state"] for r in rel] == ["draft", "published", "published"]  # the draft first
    assert _get(c, f"/api/projects/{SLUG}/archive", limit=2)["nextCursor"] is not None
    # a dir alone changes nothing
    assert _get(c, "/api/tickets", project=SLUG, dir="desc") == _get(
        c, "/api/tickets", project=SLUG
    )


def test_milestone_tickets_route_still_pages_the_old_way(world) -> None:
    c, _, listed = world
    db = c.app.state.chl.db
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by) SELECT id, 'milestones', 'true', 1, ?, '{OWNER_ID}' FROM projects WHERE slug = ? ON CONFLICT(project_id, key) DO UPDATE SET value = 'true'",
            (now_iso(), SLUG),
        )
    r = c.post(
        f"/api/projects/{SLUG}/milestones",
        json={"title": "M1"},
        headers={"origin": c.app.state.chl.settings.public_url},
    )
    assert r.status_code == 201, r.text
    mid = r.json()["milestone"]["id"]
    with db.write() as conn:
        for t in listed:
            conn.execute("UPDATE tickets SET milestone_id = ? WHERE id = ?", (mid, t["id"]))
    page = _get(c, f"/api/milestones/{mid}/tickets", limit=2)
    assert (
        len(json.loads(base64.urlsafe_b64decode(page["nextCursor"] + "=="))) == 2
    )  # the 2-value cursor of today
    stamps = [t["updatedAt"] for t in page["tickets"]]
    assert stamps == sorted(stamps, reverse=True)
    whole = _walk(c, f"/api/milestones/{mid}/tickets", "tickets", 2)
    assert sorted(t["id"] for t in whole) == sorted(t["id"] for t in listed)


def test_a_name_outside_the_closed_list_is_refused(world) -> None:
    c, _, _ = world
    for (
        path,
        params,
    ) in (  # one test, every route and both words (CL-289d: five parametrized cases made five tests)
        ("/api/tickets", {"sort": "body"}),
        ("/api/tickets", {"sort": "title; DROP TABLE tickets"}),
        ("/api/tickets", {"sort": "title", "dir": "sideways"}),
        (f"/api/projects/{SLUG}/archive", {"sort": "updated"}),
        (f"/api/projects/{SLUG}/releases", {"sort": "state"}),
    ):
        assert c.get(path, params=params).status_code == 400, (path, params)
    assert (
        c.get("/api/tickets", params={"project": SLUG}).status_code == 200
    )  # and the table is still there


def test_a_cursor_of_another_sort_or_an_old_one_is_refused(world) -> None:
    c, _, _ = world
    first = _get(c, "/api/tickets", project=SLUG, limit=1, sort="title", dir="asc")["nextCursor"]
    for params in (
        {"sort": "title", "dir": "desc"},  # same column, other direction
        {"sort": "priority", "dir": "asc"},
        {},  # no sort at all
    ):
        r = c.get("/api/tickets", params={"project": SLUG, "cursor": first, **params})
        assert r.status_code == 400, params
    old = _cursor(["2026-01-01T00:00:00Z", "tk_x"])
    assert (
        c.get("/api/tickets", params={"project": SLUG, "cursor": old, "sort": "title"}).status_code
        == 400
    )
    assert (
        c.get(
            "/api/tickets", params={"project": SLUG, "cursor": first, "sort": "title", "dir": "asc"}
        ).status_code
        == 200
    )
    rel_first = _get(c, f"/api/projects/{SLUG}/releases", limit=1, sort="title")["nextCursor"]
    assert c.get(f"/api/projects/{SLUG}/releases", params={"cursor": rel_first}).status_code == 400
