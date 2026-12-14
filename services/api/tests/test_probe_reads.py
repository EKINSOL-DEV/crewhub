"""CL-295: the probe keys read their own few routes and nothing else (`auth/probe.py`). One in-memory app, keys made here (never a real one).

The reads by identity: the team probe reads `GET /api/agents` (the bash probe's runtime pass); the lane watch keeps its three `/api/lane-watch` reads; any other probe agent reads
nothing; a ticket is 403 for all of them. The builder key keeps its own table (shared choke point), and a probe's WRITES are untouched (`PROBE_WRITES`). The boot assertion keeps
the table and the mounted routes one set. The context line loses the three extra credential shapes on the server."""

from base64 import b64encode
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api import declare
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.api.security import (
    assert_lane_watch_write,
    assert_plain_inclusions,
    assert_probe_routes,
)
from crewhub_loops.auth import probe as probe_table
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.domain.team import _context
from crewhub_loops.settings import Settings

ROOT = Path(__file__).resolve().parents[3]
KEYS = {"team-probe": "chl_" + "T" * 43}
SENTENCE = "A probe key reads its own routes only"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[TestClient, object]]:
    tmp = tmp_path_factory.mktemp("probe-reads")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=ROOT / "config",
        watchdog_mode="off",
    )
    app = create_app(settings)
    with record_in_memory_for_module_app(), TestClient(app, base_url="http://localhost") as web:
        assert not list(tmp.rglob("write-boundary.db*"))
        db = app.state.chl.db
        AgentKeys(db).register("team-probe", KEYS["team-probe"], scope="agent")
        for path in (
            "/api/agents",
            "/api/auth/me",
        ):  # the first request of an app pays for its imports and caches: that belongs to the set-up, not to a test
            web.get(path, headers={"authorization": f"Bearer {KEYS['team-probe']}"})
        yield web, app


def get(web: TestClient, who: str, path: str) -> tuple[int, str]:
    got = web.get(path, headers={"authorization": f"Bearer {KEYS[who]}"})
    return got.status_code, str(
        (got.json().get("error") or {}).get("message", "")
    ) if got.status_code >= 400 else ""


def test_a_probe_key_reads_its_own_routes_and_nothing_else(
    world: tuple[TestClient, object],
) -> None:
    """Through the real app and the real key lookup: the wiring at the choke point (four requests: the others are the table, below)."""
    web, app = world
    assert get(web, "team-probe", "/api/tickets/CL-1") == (
        403,
        SENTENCE,
    )  # a ticket is 403 for a probe key (the coordinator's case)
    assert get(web, "team-probe", "/api/auth/me") == (
        403,
        SENTENCE,
    )  # `crewhub me` / `crewhub doctor` by hand with a probe identity is not a supported use
    assert get(web, "team-probe", "/api/agents")[0] == 200  # the bash probe's runtime pass
    health = web.get(
        "/api/health", headers={"authorization": f"Bearer {KEYS['team-probe']}"}
    ).json()
    assert (
        health["principal"] is None and health["watchdog"] is None
    )  # a public route answers a probe key as an anonymous caller
    snapshot = {"v": 1, "ts": "2026-10-07T12:00:00Z", "sessions": []}
    put = web.put(
        "/api/team/snapshot",
        json=snapshot,
        headers={
            "authorization": f"Bearer {KEYS['team-probe']}",
            "origin": app.state.chl.settings.public_url,
        },
    )
    assert put.status_code == 204  # what a probe WRITES is not touched by the read table


def test_the_read_table_by_identity_and_the_boot_assertion(
    world: tuple[TestClient, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def asks(who: str, method: str, template: str) -> bool:
        request = SimpleNamespace(method=method, scope={"route": SimpleNamespace(path=template)})
        try:
            probe_table.check_probe_read(request, who)  # type: ignore[arg-type]
        except ApiError:
            return False
        return True

    lane = [
        ("GET", "/api/lane-watch/state"),
        ("GET", "/api/lane-watch/alerts"),
        ("GET", "/api/lane-watch/alerts/{ident}"),
    ]
    assert [
        asks("team-probe", m, t)
        for m, t in [
            ("GET", "/api/agents"),
            *lane,
            ("GET", "/api/tickets/{ref}"),
            ("HEAD", "/api/agents"),
            ("PUT", "/api/agents"),
        ]
    ] == [True] + [False] * 6
    assert [
        asks("lane-watch", m, t)
        for m, t in [
            *lane,
            ("GET", "/api/agents"),
            ("GET", "/api/tickets/{ref}"),
            ("GET", "/api/auth/me"),
        ]
    ] == [True] * 3 + [False] * 3
    assert not asks("other-probe", "GET", "/api/agents") and not asks(
        "other-probe", "GET", "/api/lane-watch/state"
    )  # an identity with no entry reads nothing
    _, app = world
    assert_probe_routes(app)  # type: ignore[arg-type]
    monkeypatch.setitem(probe_table.probe_read_routes(), "x", frozenset({("GET", "/api/gone")}))
    with pytest.raises(RuntimeError, match="not mounted"):
        assert_probe_routes(app)  # type: ignore[arg-type]
    monkeypatch.setitem(
        probe_table.probe_read_routes(), "x", frozenset({("PUT", "/api/team/snapshot")})
    )
    with pytest.raises(RuntimeError, match="not reads"):
        assert_probe_routes(app)  # type: ignore[arg-type]


def test_the_start_refuses_an_inclusion_with_a_prefix_or_dependencies(
    world: tuple[TestClient, object],
) -> None:
    """CL-610.19: the boot checks read a router's original routes, so what an inclusion adds (a
    prefix, a dependency) is invisible to them: such an inclusion stops the start."""
    from fastapi import APIRouter, Depends, FastAPI

    assert_plain_inclusions(world[1])  # type: ignore[arg-type]  # today's app passes
    inner = APIRouter(prefix="/api")
    inner.add_api_route("/x", lambda: None)
    outer = APIRouter()
    outer.include_router(inner, prefix="/nested")  # a router included inside a router
    for include, sentence in (
        (lambda a: a.include_router(inner), None),  # plain: fine
        (lambda a: a.include_router(inner, prefix="/v2"), "prefix '/v2'"),
        (lambda a: a.include_router(inner, dependencies=[Depends(lambda: None)]), "1 added dep"),
        (lambda a: a.include_router(outer), "prefix '/nested'"),
    ):
        app = FastAPI()
        include(app)
        if sentence is None:
            assert_plain_inclusions(app)
        else:
            with pytest.raises(RuntimeError, match=sentence):
                assert_plain_inclusions(app)
    guarded = FastAPI(dependencies=[Depends(lambda: None)])  # the app's own dependencies count too
    guarded.include_router(inner)
    with pytest.raises(RuntimeError, match="1 added dep"):
        assert_plain_inclusions(guarded)
    child = FastAPI()  # a mounted application hides whatever it includes from every boot check
    child.include_router(inner, prefix="/v2", dependencies=[Depends(lambda: None)])
    parent = FastAPI()
    parent.mount("/api", child)
    with pytest.raises(RuntimeError, match="Mount at '/api'"):
        assert_plain_inclusions(parent)
    from starlette.middleware.cors import CORSMiddleware
    from starlette.routing import Host
    from starlette.staticfiles import StaticFiles

    wrapped = FastAPI()  # a middleware around the child shows no routes: refused all the same
    wrapped.mount("/api", CORSMiddleware(child))
    with pytest.raises(RuntimeError, match="Mount at '/api'"):
        assert_plain_inclusions(wrapped)
    hosted = FastAPI()
    hosted.router.routes.append(Host("api.example.org", CORSMiddleware(child)))
    with pytest.raises(RuntimeError, match="Host at 'api.example.org'"):
        assert_plain_inclusions(hosted)
    files = FastAPI()
    files.mount("/static", StaticFiles(check_dir=False))  # no exception: static files too
    with pytest.raises(RuntimeError, match="Mount at '/static'"):
        assert_plain_inclusions(files)


def test_the_start_refuses_a_lane_watch_write_that_is_not_one_entry_of_the_lane_watch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-610.6: a mistyped identity would let the lane-watch key write the team snapshot, and a
    second or a missing entry would answer 500 to every agent: both stop the start."""
    assert_lane_watch_write()  # today's table passes
    real = dict(declare.access_tables())
    (entry,) = real["lane_watch_write"]
    for wrong, sentence in (
        (((entry[0], entry[1], "lane-wacth"),), "is not the lane watch's"),
        ((entry, ("PUT", "/api/team/snapshot", entry[2])), "exactly one route"),
        ((), "exactly one route"),
    ):
        monkeypatch.setattr(
            declare, "access_tables", lambda w=wrong: {**real, "lane_watch_write": w}
        )
        with pytest.raises(RuntimeError, match=sentence):
            assert_lane_watch_write()


URL_LOGIN = ":".join(("bob", "hunter2"))
URL_TOKEN = "".join(("tok3n", "Only"))
KEY_HEADER = " ".join(("-----BEGIN", "OPENSSH", "PRIVATE", "KEY-----"))
CONTEXT_TOKEN = b64encode(b"foobarBaz" + b"1234567890" + b"AbCdEf").decode("ascii").rstrip("=")


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        (
            f"pull https://{URL_LOGIN}@git.example.com/x.git",
            "pull https://[redacted]@git.example.com/x.git",
        ),
        (
            f"push https://{URL_TOKEN}@example.invalid/a/b",
            "push https://[redacted]@example.invalid/a/b",
        ),
        (f"{KEY_HEADER} b3BlbnNzaA", "[redacted]"),
        (f"token {CONTEXT_TOKEN} done", "token [redacted] done"),
        (
            "in /home/x/crewhub-loops.worktrees/loop-dev-66-cl295-probe-reads",
            None,
        ),  # a path / a hyphenated slug is not a token
        (
            "commit 9a432e2dfeed1234567890abcdef1234567890ab, see #607 and CL-295",
            None,
        ),  # a hex hash and ids are not tokens
    ],
)
def test_the_context_line_loses_three_more_credential_shapes(line: str, kept: str | None) -> None:
    assert _context(line) == (line if kept is None else kept)
    assert len(_context(line) or "") <= 200
