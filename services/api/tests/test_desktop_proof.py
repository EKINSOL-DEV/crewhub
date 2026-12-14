"""CL-321: the desktop engine proves itself to the shell with HMAC(secret, label || port || start id || challenge); the route exists only when a secret was given."""

import hashlib
import hmac
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops import desktop_proof as dp
from crewhub_loops.api import security
from crewhub_loops.api.errors import install_error_handlers

ROOT = Path(__file__).resolve().parents[3]
SECRET, START = bytes(range(32)), bytes(range(100, 116))


@pytest.fixture(autouse=True)
def _clean():
    dp.clear_material()
    dp._bucket[0], dp._bucket[1] = float(dp.RATE_PER_S), __import__("time").monotonic()  # noqa: SLF001
    yield
    dp.clear_material()


def _app(port: int = 18091) -> FastAPI:
    app = FastAPI()
    app.state.chl = SimpleNamespace(settings=SimpleNamespace(port=port))
    install_error_handlers(app)
    if dp.configured():
        app.include_router(dp.router)
    return app


def _entry():
    spec = importlib.util.spec_from_file_location(
        "entry_proof", ROOT / "apps" / "desktop" / "sidecar" / "entry.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_proof_is_the_documented_hmac_and_binds_port_start_id_and_challenge() -> None:
    dp.set_material(SECRET + START)
    challenge = bytes(range(32))
    expected = hmac.new(
        SECRET, b"crewhub-proof-v1" + (18091).to_bytes(2, "big") + START + challenge, hashlib.sha256
    ).digest()
    assert dp.proof_for(18091, challenge) == expected
    assert dp.proof_for(18092, challenge) != expected  # another port: another proof
    assert dp.proof_for(18091, bytes(32)) != expected  # another challenge
    dp.set_material(SECRET + bytes(16))
    assert dp.proof_for(18091, challenge) != expected  # another start


def test_the_route_exists_only_with_a_secret_and_answers_the_proof_without_a_session() -> None:
    assert (
        TestClient(_app(), base_url="http://127.0.0.1:18091")
        .post("/api/desktop/proof", json={"challenge": "00" * 32})
        .status_code
        == 404
    )
    dp.set_material(SECRET + START)
    client = TestClient(_app(), base_url="http://127.0.0.1:18091")
    challenge = os.urandom(32)
    got = client.post("/api/desktop/proof", json={"challenge": challenge.hex()})
    assert got.status_code == 200 and got.json() == {"proof": dp.proof_for(18091, challenge).hex()}
    for bad in ("zz" * 32, "00" * 31, "", "00" * 33):
        assert client.post("/api/desktop/proof", json={"challenge": bad}).status_code in (400, 422)
    assert ("POST", "/api/desktop/proof") in security.public_routes()
    assert "/api/desktop/proof" in security.never_resolved_paths()
    assert client.get("/api/desktop/proof").status_code in (
        404,
        405,
    )  # the challenge never travels in a URL


def test_the_route_is_paced() -> None:
    dp.set_material(SECRET + START)
    client = TestClient(_app(), base_url="http://127.0.0.1:18091")
    dp._bucket[0], dp._bucket[1] = 0.0, __import__("time").monotonic()  # noqa: SLF001
    assert client.post("/api/desktop/proof", json={"challenge": "00" * 32}).status_code == 429


def test_a_wrong_length_secret_is_refused() -> None:
    for n in (0, 47, 49):
        with pytest.raises(ValueError):
            dp.set_material(bytes(n))
    assert not dp.configured()


def test_the_sidecar_reads_exactly_48_bytes_from_the_pipe_and_closes_it() -> None:
    entry = _entry()
    read_end, write_end = os.pipe()
    os.write(write_end, SECRET + START)
    os.close(write_end)
    assert entry.read_secret_fd(read_end) == SECRET + START
    with pytest.raises(OSError):
        os.fstat(read_end)  # closed afterwards
    for size in (0, 47, 49, 500):
        r, w = os.pipe()
        os.write(w, bytes(size))
        os.close(w)
        with pytest.raises(SystemExit) as refused:
            entry.read_secret_fd(r)
        assert refused.value.code == 2


def test_the_serve_parser_takes_a_secret_fd_of_three_or_more_and_mode_serve_reads_it_before_it_adopts_the_listener() -> (
    None
):
    import inspect

    entry = _entry()
    parse = entry.parser().parse_args
    assert parse(["serve", "--data-dir", "x"]).secret_fd == -1
    assert parse(["serve", "--data-dir", "x", "--secret-fd", "4"]).secret_fd == 4
    with pytest.raises(SystemExit):
        parse(["serve", "--data-dir", "x", "--secret-fd", "1"])
    with pytest.raises(SystemExit):
        parse(["check-schema", "--data-dir", "x", "--secret-fd", "4"])
    body = inspect.getsource(entry.mode_serve)
    assert body.index("read_secret_fd(") < body.index("adopt_listener(")


def test_the_server_never_includes_the_route_unless_a_secret_was_given() -> None:
    text = (ROOT / "services/api/src/crewhub_loops/api/main.py").read_text()
    assert "if desktop_proof.configured():" in text and '"desktop_proof"' not in text


def test_the_engine_stops_signing_when_it_is_told_to_stop_before_its_listener_is_released(
    monkeypatch,
) -> None:
    """The outside review, PR 681 (P1): a request still open when the engine began to shut down (its body withheld) must not be signed afterwards."""
    import asyncio
    import inspect

    from crewhub_loops import serve

    dp.set_material(SECRET + START)
    client = TestClient(_app(), base_url="http://127.0.0.1:18091")
    assert client.post("/api/desktop/proof", json={"challenge": "00" * 32}).status_code == 200
    server = serve.Server(serve.uvicorn.Config("crewhub_loops.api.main:create_app", factory=True))
    server.handle_exit(2, None)  # the signal handler: the first thing that runs
    assert dp.configured() is False and server.should_exit is True
    assert client.post("/api/desktop/proof", json={"challenge": "11" * 32}).status_code == 404
    dp.set_material(
        SECRET + START
    )  # the other road: should_exit set by the parent watch, then shutdown() in the loop
    seen = []

    async def listeners_released(self, sockets=None):  # noqa: ANN001 - uvicorn's own shutdown, which closes the listeners
        seen.append(dp.configured())

    monkeypatch.setattr(serve.uvicorn.Server, "shutdown", listeners_released)
    asyncio.run(server.shutdown())
    assert seen == [False], "the proof material was still there when the listeners were released"
    body = inspect.getsource(serve.Server.shutdown)
    assert body.index("clear_material()") < body.index("super().shutdown(")


def test_the_navigation_callback_drops_a_result_that_a_restart_made_stale() -> None:
    """The outside review, PR 681 round 2: the generation is taken before the proof and compared after it, in the callback as in the watcher (text; the Mac lab proves the rest)."""
    text = (ROOT / "apps/desktop/src-tauri/src/main.rs").read_text()
    callback = text.split(".on_navigation(", 1)[1].split(".build()?", 1)[0]
    assert (
        callback.index("let before")
        < callback.index("engine_proven(")
        < callback.index("!= before")
    )
    assert callback.index("!= before") < callback.index('show_problem(&handle, "noproof")')
    assert "navigation dropped: a restart came during the engine proof" in callback


def test_the_proof_answers_a_loopback_host_only_and_a_refused_host_takes_no_token() -> None:
    """CL-347: a request that came by the owner's Tailscale name must not be able to empty the shell's bucket."""
    dp.set_material(SECRET + START)
    body = {"challenge": "00" * 32}
    client = TestClient(_app(), base_url="http://127.0.0.1:18091")
    for host in (
        "mac.tail1234.ts.net",
        "127.0.0.1",
        "127.0.0.1:18092",
        "localhost",
        "evil.com:18091",
    ):
        assert (
            client.post("/api/desktop/proof", json=body, headers={"host": host}).status_code == 404
        ), host
    assert dp._bucket[0] == float(dp.RATE_PER_S)  # noqa: SLF001 - nothing was taken
    for host in ("127.0.0.1:18091", "localhost:18091"):
        assert (
            client.post("/api/desktop/proof", json=body, headers={"host": host}).status_code == 200
        ), host
