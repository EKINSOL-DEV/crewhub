"""CL-297 S1: the API serves its own web build, read only (`api/web_static.py`). In memory; the web folder is a few files in tmp_path."""

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.api.web_static import FRAME_ANCESTORS, install_web, load
from crewhub_loops.settings import Settings

REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"


@pytest.fixture(scope="module")
def web(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp_path = tmp_path_factory.mktemp("webstatic")
    root = tmp_path / "web"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>crewhub</title>")
    (root / "assets" / "app-3f2a.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside")
    os.symlink(tmp_path / "secret.txt", root / "assets" / "leak.txt")
    (tmp_path / "outdir").mkdir()
    (tmp_path / "outdir" / "x.txt").write_text("outside")
    os.symlink(tmp_path / "outdir", root / "assets" / "linkdir")  # a link as a DIRECTORY on the way
    os.mkfifo(root / "assets" / "pipe")  # a FIFO must not block the open
    os.symlink(root, tmp_path / "weblink")  # a web root that is a link
    return root


@pytest.fixture(scope="module")
def http(web: Path):  # type: ignore[no-untyped-def]
    tmp_path = web.parent
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=REPO_CONFIG, watchdog_mode="off", web_dir=web,
    )  # fmt: skip
    with (
        record_in_memory_for_module_app(),
        TestClient(create_app(settings), base_url="http://localhost") as client,
    ):
        assert not list(tmp_path.rglob("write-boundary.db*"))
        yield client


def test_the_shell_a_hashed_asset_and_the_spa_fallback(http: TestClient) -> None:
    index = http.get("/")
    assert index.status_code == 200 and "<title>crewhub</title>" in index.text
    assert (
        index.headers["cache-control"] == "no-cache"
        and index.headers["x-content-type-options"] == "nosniff"
    )
    assert http.get("/t/CL-1").text == index.text  # a client-side route: the shell
    asset = http.get("/assets/app-3f2a.js")
    assert asset.status_code == 200 and asset.headers["content-type"].startswith("text/javascript")
    assert "immutable" in asset.headers["cache-control"]
    assert (
        http.get(
            "/assets/app-3f2a.js", headers={"if-none-match": asset.headers["etag"]}
        ).status_code
        == 304
    )
    assert http.get("/assets/missing.js").status_code == 404  # never the shell
    assert http.head("/").status_code == 200


async def raw_get(app, path: str) -> tuple[int, bytes]:  # type: ignore[no-untyped-def]
    """The path exactly as the server sees it (a client library would tidy `/../` and `//` before sending)."""
    sent: list[dict] = []  # type: ignore[type-arg]

    async def receive():  # type: ignore[no-untyped-def]
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):  # type: ignore[no-untyped-def]
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "raw_path": path.encode(),
        "headers": [(b"host", b"localhost")],
        "query_string": b"",
        "scheme": "http",
        "http_version": "1.1",
        "server": ("localhost", 80),
        "client": ("127.0.0.1", 1),
    }
    await app(scope, receive, send)
    return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])


def test_nothing_outside_the_folder_and_no_symlink_is_served(http: TestClient, web: Path) -> None:
    import anyio

    async def all_of_them() -> None:
        for path in [
            "/../secret.txt",
            "/assets/../../secret.txt",
            "//etc/passwd",
            "/assets//x",
            "/assets/..\\x",
            "/assets/\x00x",
            "/assets/leak.txt",
        ]:
            status, body = await raw_get(
                http.app, path
            )  # the server's `path` is already decoded: %2e%2e arrives as ..
            assert status == 404 and b"outside" not in body, path

    anyio.run(all_of_them)
    # no descriptor outlives a lookup: found, missing, refused, the fallback, a FIFO
    root_fd = os.open(web, os.O_RDONLY | os.O_DIRECTORY)
    try:
        before = len(os.listdir("/dev/fd"))
        for path in [
            "/index.html",
            "/nope",
            "/assets/app-3f2a.js",
            "/assets/leak.txt",
            "/assets/pipe",
            "/assets/none.js",
            "/",
        ]:
            load(root_fd, path)
        assert len(os.listdir("/dev/fd")) == before
    finally:
        os.close(root_fd)
    with pytest.raises(ValueError, match="not a real folder"):
        install_web(FastAPI(), web.parent / "weblink")  # a link as the LAST component is refused


def test_only_get_and_head_and_the_api_always_wins(http: TestClient) -> None:
    for verb in ("post", "put", "delete", "patch"):
        assert getattr(http, verb)("/").status_code == 405
    assert (
        "needsSetup" in http.get("/api/setup/status").json()
    )  # a real API route answers, not the shell
    assert http.get("/API/nothing-here").status_code in (
        401,
        403,
        404,
    )  # a guard or the routes answer, never the shell


def test_the_body_caps_nginx_has_today(http: TestClient) -> None:
    assert http.post("/api/auth/login", content=b"x" * 9000).status_code == 413
    assert http.post("/api/setup/admin", content=b"x" * 9000).status_code == 413

    def chunks():  # type: ignore[no-untyped-def]
        yield b"{" + b" " * 4000
        yield b" " * 4194 + b"}"  # 8193 bytes in two chunks, no Content-Length

    over = http.post(
        "/api/auth/login", content=chunks(), headers={"content-type": "application/json"}
    )
    assert over.status_code == 413 and over.json()["error"]["code"] == "payload_too_large"


def test_the_shell_says_who_may_frame_it_and_nginx_says_the_same(http: TestClient) -> None:
    """L1 (CrewHub World, chat): the web app may be framed by itself and by a page on this computer
    (the world's Chat panel frames loops' own chat), by nobody else. Said on every HTML answer and
    on nothing else; the nginx road carries the very same words."""
    allowance = "frame-ancestors 'self' http://127.0.0.1:* http://localhost:*"
    assert FRAME_ANCESTORS == allowance
    for path in ("/", "/t/CL-1", "/index.html"):
        assert http.get(path).headers["content-security-policy"] == allowance, path
    assert "content-security-policy" not in http.get("/assets/app-3f2a.js").headers
    nginx = (Path(__file__).resolve().parents[3] / "infra" / "nginx.conf").read_text()
    assert f'add_header Content-Security-Policy "{allowance}" always;' in nginx
