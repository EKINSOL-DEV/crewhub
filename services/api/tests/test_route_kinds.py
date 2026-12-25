"""CL-615: the start accepts only the route kinds its checks judge, and the route lists are frozen after the checks. In memory:
small FastAPI apps for each way of adding a route, and the real app in its three settings through its lifespan (no server,
no port).

THREAT MODEL (agreed with the outside review): honest route registration through the framework's APIs or a direct insertion
into a route list, nested routers and plugins included, also AFTER the checks, and the framework's `frontend()` collection.
OUT: replacing a route-list object, monkeypatching the framework, disguising a route object, and code that answers a request
itself (middleware, exception handlers). THE INVARIANT: every registered inbound route reachable through the routing
collections is covered by the boot checks, or the start refuses it; after validation those collections take no new entry."""

import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse
from starlette.routing import Mount, Route

from crewhub_loops import desktop_proof
from crewhub_loops.api import security
from crewhub_loops.api.main import create_app
from crewhub_loops.api.security import (
    FRAMEWORK_CHANGED,
    assert_plain_inclusions,
    freeze_routes,
    route_kind_problems,
)
from crewhub_loops.plugins import bundled
from crewhub_loops.settings import Settings
from test_automations import CONFIG
from test_real_door_desktop import SETTINGS as DOOR_SETTINGS

REPO = Path(__file__).resolve().parents[3]
KIND = "a route of a kind the boot checks do not judge: {kind} at '{path}' (only FastAPI's own APIRoute, through the route decorators, add_api_route or a plain include_router, is served)"


def bare() -> FastAPI:
    """An app as `create_app` makes it: no docs or schema routes (FastAPI adds those as plain routes, refused by kind)."""
    return FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def plain(request: Any) -> PlainTextResponse:
    return PlainTextResponse("x")


async def socket(websocket: Any) -> None:
    await websocket.close()


def ok() -> dict[str, str]:
    return {"ok": "yes"}


class CachingRoute(APIRoute):
    """An honest APIRoute subclass: it could answer early in its own `get_route_handler`."""


def included(router: APIRouter) -> FastAPI:
    app = bare()
    app.include_router(router)
    return app


def frontend_dir(tmp_path: Path) -> Path:
    (tmp_path / "dist").mkdir(exist_ok=True)
    (tmp_path / "dist" / "index.html").write_text("<html></html>")
    return tmp_path / "dist"


def by_add_route(tmp_path: Path) -> FastAPI:
    app = bare()
    app.add_route("/api/x", plain)
    return app


def by_add_websocket_route(tmp_path: Path) -> FastAPI:
    app = bare()
    app.router.add_websocket_route("/api/ws", socket)
    return app


def by_add_api_websocket_route(tmp_path: Path) -> FastAPI:
    app = bare()
    app.add_api_websocket_route("/api/ws", socket)
    return app


def by_router_websocket(tmp_path: Path) -> FastAPI:
    router = APIRouter()
    router.websocket("/api/ws")(socket)
    return included(router)


def by_direct_insertion(tmp_path: Path) -> FastAPI:
    app = bare()
    app.router.routes.append(Route("/api/x", plain))
    return app


def by_plain_route_in_an_included_router(tmp_path: Path) -> FastAPI:
    router = APIRouter()
    router.add_route("/api/x", plain)
    return included(router)


def by_route_class_subclass(tmp_path: Path) -> FastAPI:
    router = APIRouter(route_class=CachingRoute)
    router.add_api_route("/api/x", ok)
    return included(router)


def by_route_outside_api(tmp_path: Path) -> FastAPI:
    app = bare()
    app.add_api_route("/health", ok)
    return app


def by_frontend_on_the_app(tmp_path: Path) -> FastAPI:
    app = bare()
    app.frontend("/", directory=frontend_dir(tmp_path))
    return app


def by_frontend_on_an_included_router(tmp_path: Path) -> FastAPI:
    router = APIRouter()
    router.add_api_route("/api/x", ok)
    router.frontend("/files", directory=frontend_dir(tmp_path))
    return included(router)


@pytest.mark.parametrize(
    ("make", "said"),
    [
        (by_add_route, KIND.format(kind="Route", path="/api/x")),
        (by_add_websocket_route, KIND.format(kind="WebSocketRoute", path="/api/ws")),
        (by_add_api_websocket_route, KIND.format(kind="APIWebSocketRoute", path="/api/ws")),
        (by_router_websocket, KIND.format(kind="APIWebSocketRoute", path="/api/ws")),
        (by_direct_insertion, KIND.format(kind="Route", path="/api/x")),
        (by_plain_route_in_an_included_router, KIND.format(kind="Route", path="/api/x")),
        (by_route_class_subclass, KIND.format(kind="CachingRoute", path="/api/x")),
        (
            by_route_outside_api,
            "the route GET /health is outside /api: the boot checks omit that path",
        ),
        (
            by_frontend_on_the_app,
            "the application serves 1 route group(s) through frontend() (its low-priority routes), which the boot checks do not see",
        ),
        (
            by_frontend_on_an_included_router,
            "the router of /api/x serves 1 route group(s) through frontend() (its low-priority routes), which the boot checks do not see",
        ),
    ],
    ids=[
        "add_route",
        "add_websocket_route",
        "add_api_websocket_route",
        "router_websocket",
        "direct_insertion",
        "plain_route_in_an_included_router",
        "route_class_subclass",
        "route_outside_api",
        "frontend_on_the_app",
        "frontend_on_an_included_router",
    ],
)
def test_each_unsupported_way_of_adding_a_route_is_refused(
    make: Callable[[Path], FastAPI], said: str, tmp_path: Path
) -> None:
    assert route_kind_problems(make(tmp_path)) == [said]


def test_an_api_route_with_its_own_dependencies_is_accepted() -> None:
    app = bare()
    app.add_api_route("/api/x", ok, dependencies=[Depends(lambda: None)])
    assert route_kind_problems(app) == []


@pytest.mark.parametrize("broken", ["missing", "a dict"])
def test_a_changed_private_collection_stops_the_start(broken: str) -> None:
    app = bare()
    if broken == "missing":
        del app.router._low_priority_routes  # noqa: SLF001
    else:
        app.router._low_priority_routes = {}  # type: ignore[assignment]  # noqa: SLF001
    with pytest.raises(RuntimeError) as refused:
        route_kind_problems(app)
    assert str(refused.value) == FRAMEWORK_CHANGED


def test_a_mount_keeps_the_refusal_of_1210() -> None:
    app = bare()
    app.mount("/static", bare())
    with pytest.raises(RuntimeError) as refused:
        assert_plain_inclusions(app)  # it runs FIRST in the start, before every other check
    assert str(refused.value) == (
        "include_router with prefix= or dependencies=, or a mount (the boot checks do not see those):"
        " Mount at '/static' (nothing may be mounted)"
    )


def test_ordinary_and_included_routes_still_answer_after_the_freeze() -> None:
    app = bare()
    app.add_api_route("/api/health", ok)  # a public route: the guard check lets it be
    router = APIRouter()
    router.add_api_route("/api/setup/status", ok)
    app.include_router(router)
    freeze_routes(app, security.assert_route_kinds_known)  # the small app's checks: the kinds
    client = TestClient(app)
    assert client.get("/api/health").json() == {"ok": "yes"}
    assert client.get("/api/setup/status").json() == {"ok": "yes"}
    with pytest.raises(AttributeError):
        app.add_api_route("/api/late", ok)  # on the application
    with pytest.raises(AttributeError):
        router.add_api_route("/api/late", ok)  # on an included router


# CL-615 round 1: EVERY `Settings` field that holds a path, named explicitly for the three-settings rows, so nothing they start
# reads or writes outside the test's own folder: not a default (the live install's /run/crewhub-loops, /state, /data, /run/secrets),
# not an inherited `CHL_*` variable of the shell. A setting that is off by default stays off, named as off (an empty path, None).
PATH_FIELDS = frozenset(
    name for name, field in Settings.model_fields.items() if "Path" in repr(field.annotation)
)


def settings_of(setting: str, tmp_path: Path) -> Settings:
    """The three app settings: the profile flags of the door tests (`test_real_door_desktop.SETTINGS`), and every path setting in
    this test's folder. The desktop profile's tool and data folders are `<tmp>/data/...`, so its start-up trust sweep (which
    works in the tool's grandparent) stays inside; the service profile's own, config and release folders are `<tmp>/service-*`."""
    data = tmp_path / "data"
    paths: dict[str, Any] = {
        "state_dir": tmp_path / "state",
        "db_path": Path(":memory:"),
        "uploads_dir": tmp_path / "uploads",
        "has_run_file": Path(),  # off
        "config_dir": CONFIG,  # the repository's config: read only
        "plugin_secrets_key_file": tmp_path / "secrets" / "plugin-secrets-key",
        "plugins_dir": REPO
        / "plugins",  # the repository's plugins: registered in the lifespan, then frozen
        "web_dir": Path(),  # off
        "jobs_status_file": data / "jobs-status.json",
        "command_status_file": data / "bin" / "command-status.json",
        "command_tool": data / "bin" / "crewhub-sidecar",
        "backup_proof_file": Path(),  # off
        "service_dir": tmp_path / "service-dir",
        "service_config_dir": tmp_path / "service-config",
        "service_release_dir": tmp_path / "service-release",
        "socket_path": tmp_path / "run" / "api.sock",
        "initial_admin_password_file": None,  # off
    }
    assert set(paths) == PATH_FIELDS, sorted(
        PATH_FIELDS ^ set(paths)
    )  # a new path setting must be named here
    flags = {k: v for k, v in DOOR_SETTINGS[setting].items() if k not in PATH_FIELDS}
    return Settings(**paths, watchdog_mode="off", **flags)


@pytest.fixture
def proof_material(request: pytest.FixtureRequest) -> Iterator[None]:
    before = desktop_proof._material  # noqa: SLF001
    desktop_proof.set_material(bytes(range(desktop_proof.SECRET_LEN + desktop_proof.START_ID_LEN)))
    yield
    desktop_proof._material = before  # noqa: SLF001


@pytest.mark.parametrize("setting", ["server", "desktop", "service"])
def test_todays_app_starts_and_freezes_every_routing_collection(
    setting: str, tmp_path: Path, proof_material: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path / "agents"))
    app = create_app(
        settings_of(setting, tmp_path)
    )  # construction: every boot check, the kinds last
    with TestClient(
        app, base_url="http://localhost"
    ) as client:  # the lifespan: plugins, final checks, freeze
        installed = app.state.chl.services["plugins"].installed
        # the built-ins are not plugins; Intake is ours and stands in core (CL-856)
        assert "intake" in installed
        assert len(set(installed) - bundled.BUNDLED_BUILT_INS - {"intake"}) == 4
        routers = security._routers(app)  # noqa: SLF001
        assert len(routers) > 70
        for router in routers:  # BOTH collections at EVERY level, the empty ones too
            assert type(router.routes) is tuple and type(router._low_priority_routes) is tuple  # type: ignore[attr-defined]  # noqa: SLF001
        assert (
            client.get("/api/setup/status").status_code == 200
        )  # still answering after the freeze
        with pytest.raises(AttributeError):
            app.add_api_route("/api/late", ok)
        with pytest.raises(AttributeError):
            app.router.routes.append(Route("/api/late", plain))  # type: ignore[attr-defined]


def test_an_included_routers_lifespan_that_adds_a_route_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path / "agents"))

    @asynccontextmanager
    async def adds_a_route(router: APIRouter) -> AsyncIterator[None]:
        router.add_api_route(
            "/api/late", ok
        )  # FastAPI runs this AFTER the application's lifespan froze the lists
        yield

    late = APIRouter(lifespan=adds_a_route)
    app = create_app(settings_of("server", tmp_path))
    app.include_router(late)
    with pytest.raises(AttributeError), TestClient(app, base_url="http://localhost"):
        pass  # the start does not complete
    assert all(r.path != "/api/late" for r in security._walk(app.routes))  # noqa: SLF001


def test_mount_class_is_refused_by_kind_too() -> None:
    """A Mount that reached this check (it never does in the start: #1210 refuses it first) is refused all the same."""
    app = bare()
    app.router.routes.append(Mount("/m", bare()))
    assert route_kind_problems(app) == [KIND.format(kind="Mount", path="/m")]


def test_an_unclassified_write_registered_after_create_app_is_refused_at_the_final_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 1 of the review: the validation before the freeze is the start's WHOLE sequence of route checks, so the write
    boundary refuses a write that was registered after `create_app` and never classified."""
    from crewhub_loops.auth.deps import current_principal

    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path / "agents"))
    app = create_app(settings_of("server", tmp_path))
    app.add_api_route(
        "/api/new-write", ok, methods=["POST"], dependencies=[Depends(current_principal)]
    )
    with pytest.raises(RuntimeError) as refused, TestClient(app, base_url="http://localhost"):
        pass  # the start does not complete
    assert "/api/new-write" in str(refused.value)
    assert type(app.router.routes) is list  # refused BEFORE the freeze
    with pytest.raises(
        sqlite3.ProgrammingError
    ):  # and the lifespan's cleanup ran: its database is closed
        app.state.chl.db.query("SELECT 1")


def test_the_kind_check_and_the_boot_checks_read_the_same_paths() -> None:
    """Round 1 (P3): one predicate for "a route the boot checks read"."""
    app = bare()
    for path in ("/api", "/api/x", "/apix", "/ap", "/x/api"):
        app.add_api_route(path, ok)
    read = {route.path for route in security.iter_api_routes(app)}
    refused = {
        p
        for p in ("/api", "/api/x", "/apix", "/ap", "/x/api")
        if any(f" {p} is outside" in m for m in route_kind_problems(app))
    }
    assert read == {"/api", "/api/x", "/apix"} and refused == {"/ap", "/x/api"}
