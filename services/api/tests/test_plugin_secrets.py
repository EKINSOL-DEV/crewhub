"""CL-259 step 3, in memory: a plugin's declared secret is set, replaced and removed by a human admin
only, kept as AES-256-GCM ciphertext under a key file, never returned by any route, never in an
audit row or a log line, opened only for the plugin that declared it, and a plugin may call only the
hosts it declares. Keys here are generated in the test."""

import json
import logging
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.contracts.plugins import PluginSecretRequest
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.http import plugin_client
from crewhub_loops.plugins.loader import PluginRegistry, discover_plugins
from crewhub_loops.plugins.secrets import Key, SecretStore, _unpad, read_key_file
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from sdk2_context import seed_secret_owner

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(
    id="member-c", kind="user", display_name="Member C", via="session", role="member"
)
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
ROOT = Path(__file__).resolve().parents[3]
VALUE = "tok-" + os.urandom(12).hex()  # generated here, never a real secret
HOST = "api.example.test"


def make_plugin(directory: Path, plugin_id: str, manifest: dict[str, object]) -> None:
    folder = directory / plugin_id
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text(
        json.dumps(
            {
                "id": plugin_id,
                "version": "0.1.0",
                "title": plugin_id,
                "sdk": 2,
                "requires": {"hooks": ">=2.0.0"},
                **manifest,
            }
        )
    )
    (folder / "plugin.py").write_text("def register(ctx):\n    pass\n")


def make_key(path: Path, size: int = 32, mode: int = 0o400) -> Path:
    path.write_bytes(os.urandom(size))
    path.chmod(mode)
    return path


def app_for(tmp_path: Path, plugins: Path, key: Path | None) -> FastAPI:
    return create_app(
        Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "uploads",
            config_dir=ROOT / "config",
            plugins_dir=plugins,
            plugin_secrets_key_file=key or tmp_path / "no-such-key",
            watchdog_mode="off",
        )
    )


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    plugins = tmp_path / "plugins"
    key = make_key(tmp_path / "plugin-secrets.key")
    app = app_for(tmp_path, plugins, key)
    with TestClient(
        app, base_url="http://localhost", headers={"origin": Settings().public_url}
    ) as c:
        app.dependency_overrides[current_principal] = lambda: ADMIN
        seed_secret_owner(app.state.chl)
        seed_secret_owner(app.state.chl, "other", "key2")
        yield c, key


def put(c: TestClient, value: str = VALUE, plugin: str = "vault", name: str = "token"):  # type: ignore[no-untyped-def]
    return c.put(f"/api/plugins/{plugin}/secrets/{name}", json={"value": value})


def states(c: TestClient, plugin: str = "vault") -> dict[str, str]:
    body = c.get("/api/plugins").json()
    found = next(p for p in body["plugins"] if p["id"] == plugin)
    return {s["name"]: s["state"] for s in found["secrets"]}


def rows(c: TestClient) -> list[tuple[str, bytes, bytes]]:
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    got = db.query("SELECT name, nonce, ciphertext FROM plugin_secrets ORDER BY updated_at, name")
    return [(r["name"], bytes(r["nonce"]), bytes(r["ciphertext"])) for r in got]


def test_set_replace_remove_never_returns_the_value(world: tuple[TestClient, Path]) -> None:
    c, _ = world
    assert (
        states(c) == {"token": "missing"} and c.get("/api/plugins").json()["secretsKey"] == "ready"
    )
    first = put(c)
    assert first.status_code == 200, first.text
    assert VALUE not in first.text and VALUE not in c.get("/api/plugins").text
    assert VALUE not in c.get("/api/plugins?project=crewhub-loops").text
    assert states(c) == {"token": "present"}
    assert put(c, VALUE + "-2").status_code == 200  # replace
    assert len(rows(c)) == 1
    assert c.delete("/api/plugins/vault/secrets/token").status_code == 200
    assert rows(c) == [] and states(c) == {
        "token": "missing"
    }  # a deleted row, not an empty ciphertext
    assert c.delete("/api/plugins/vault/secrets/token").status_code == 404


def test_only_a_human_admin_and_only_a_declared_name(world: tuple[TestClient, Path]) -> None:
    c, _ = world
    assert put(c, name="nope").status_code == 404 and put(c, plugin="ghost").status_code == 404
    assert put(c, plugin="vault", name="key2").status_code == 404  # another plugin's name
    for who in (MEMBER, LEAD):
        c.app.dependency_overrides[current_principal] = lambda who=who: who  # type: ignore[attr-defined]
        assert put(c).status_code in (401, 403)
        assert c.delete("/api/plugins/vault/secrets/token").status_code in (401, 403)
    assert rows(c) == []


def test_no_key_or_an_unusable_key_stores_nothing(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    link = tmp_path / "link"
    link.symlink_to(make_key(tmp_path / "real"))
    for name, state in (
        (make_key(tmp_path / "short", size=31), "unusable"),
        (make_key(tmp_path / "long", size=33), "unusable"),
        (link, "unusable"),
        (tmp_path / "gone", "missing"),
        (tmp_path, "unusable"),  # a directory
        (make_key(tmp_path / "good"), "ready"),
    ):
        assert read_key_file(name)[0] == state, name
    bad = {"none": None, "writable": make_key(tmp_path / "writable", mode=0o666)}
    for label, key in bad.items():
        app = app_for(tmp_path, plugins, key)
        with TestClient(
            app, base_url="http://localhost", headers={"origin": Settings().public_url}
        ) as c:
            app.dependency_overrides[current_principal] = lambda: ADMIN
            seed_secret_owner(app.state.chl)
            r = put(c)
            assert r.status_code == 409, (label, r.text)
            assert VALUE not in r.text and ("operator" in r.text or "key file" in r.text)
            assert rows(c) == [] and c.get("/api/plugins").json()["secretsKey"] != "ready"
            assert states(c) == {"token": "missing"}
        shutil.rmtree(tmp_path / "state", ignore_errors=True)


def test_fresh_nonce_wrong_key_and_the_plugin_gets_only_its_own(
    world: tuple[TestClient, Path],
) -> None:
    c, key = world
    put(c)
    put(c)  # the same value again
    put(c, plugin="other", name="key2")
    by_name = {n: (nonce, sealed) for n, nonce, sealed in rows(c)}
    assert len(by_name["token"][0]) == 12 and by_name["token"] != by_name["key2"]
    assert VALUE.encode() not in by_name["token"][1]
    # EVERY stored secret has the same ciphertext length: it says nothing about the value
    for text in ("x", "y" * 254, "z" * 255, "é" * 2048, VALUE):
        put(c, text)
        assert len({n: s for n, _, s in rows(c)}["token"]) == 4114
    app = c.app
    registry: PluginRegistry = app.state.chl.services["plugins"]  # type: ignore[attr-defined]
    vault, other = registry.get("vault").context, registry.get("other").context  # type: ignore[union-attr]
    assert vault.secret("token") == VALUE  # type: ignore[union-attr]
    assert vault.secret("token") == VALUE and other.secret("key2") == VALUE  # type: ignore[union-attr]
    for ctx, name in ((other, "token"), (vault, "key2"), (vault, "nope")):
        with pytest.raises(PluginError):
            ctx.secret(name)  # type: ignore[union-attr]
    # the nonce of one write is never reused by the next (same value, same key)
    before = {n: (nonce, sealed) for n, nonce, sealed in rows(c)}["token"]
    put(c)
    after = {n: (nonce, sealed) for n, nonce, sealed in rows(c)}["token"]
    assert after[0] != before[0] and after[1] != before[1]
    # another key opens nothing: unreadable on the screen, nothing for the plugin
    db = app.state.chl.db  # type: ignore[attr-defined]
    stranger = SecretStore(db, None, make_key(key.parent / "other.key"))
    assert [s.state for s in stranger.status(db, "vault", ["token"])] == ["unreadable"]
    assert stranger.value("vault", "token") is None
    # a row moved to another name does not open (the associated data)
    db_row = db.query_one("SELECT nonce, ciphertext FROM plugin_secrets WHERE name = 'token'")
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO plugin_secrets VALUES ('vault', 'moved', ?, ?, 'x', '{OWNER_ID}')",
            (bytes(db_row["nonce"]), bytes(db_row["ciphertext"])),
        )
    real = app.state.chl.services["plugin_secrets"]  # type: ignore[attr-defined]
    assert real.value("vault", "moved") is None


def test_audit_rows_logs_and_reprs_hold_no_value(
    world: tuple[TestClient, Path], caplog: pytest.LogCaptureFixture
) -> None:
    c, key = world
    caplog.set_level(logging.DEBUG)
    assert put(c).status_code == 200
    c.app.dependency_overrides[current_principal] = lambda: MEMBER  # type: ignore[attr-defined]
    assert put(c, VALUE + "-no").status_code == 403  # a refused write goes through the refusal log
    c.app.dependency_overrides[current_principal] = lambda: ADMIN  # type: ignore[attr-defined]
    assert put(c, VALUE + "-bad", name="nope").status_code == 404
    assert c.put("/api/plugins/vault/secrets/token", json={"value": ""}).status_code == 400
    assert c.delete("/api/plugins/vault/secrets/token").status_code == 200
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    audit = db.query(
        "SELECT action, target_id, evidence FROM audit_entries WHERE action LIKE 'plugins.secret.%'"
    )
    assert [a["action"] for a in audit] == ["plugins.secret.set", "plugins.secret.remove"]
    assert all(json.loads(a["evidence"]) == {"plugin": "vault", "name": "token"} for a in audit)
    everything = caplog.text + json.dumps([dict(a) for a in audit])
    assert VALUE not in everything
    material = key.read_bytes()
    assert material.hex() not in everything and repr(material) not in everything
    store = c.app.state.chl.services["plugin_secrets"]  # type: ignore[attr-defined]
    assert repr(Key(material)) == "<plugin secrets key>" == str(Key(material))
    assert material.hex() not in repr(store) and "token" not in repr(store)
    with pytest.raises(TypeError):
        Key(material).__reduce__()


def test_the_loader_refuses_secrets_and_the_http_client_reaches_only_declared_hosts(
    tmp_path: Path,
) -> None:
    plugins = tmp_path / "plugins"
    make_plugin(plugins, "vault", {"secrets": ["token"]})
    with pytest.raises(PluginError, match="declares no secrets"):
        discover_plugins(plugins)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/hop":
            return httpx.Response(302, headers={"location": "https://evil.example.test/x"})
        if request.url.path == "/own":
            return httpx.Response(302, headers={"location": f"https://{HOST}/done"})
        return httpx.Response(200, json={"ok": True})

    with plugin_client("vault", [HOST], httpx.MockTransport(handler)) as client:
        assert client.get(f"https://{HOST}/a").status_code == 200
        assert client.get(f"https://{HOST}/own").status_code == 200  # a redirect inside the host
        for url in (
            "https://evil.example.test/a",
            f"http://{HOST}/a",
            f"https://{HOST}:8443/a",
            f"https://user:pw@{HOST}/a",
            f"https://{HOST}/hop",  # a redirect to an undeclared host is refused before it is sent
        ):
            with pytest.raises(PluginError):
                client.get(url)
        assert not any("evil.example.test" in s for s in seen)
        assert client.trust_env is False


def test_the_request_hides_its_value_and_the_context_hands_over_no_store(
    world: tuple[TestClient, Path],
) -> None:
    request = PluginSecretRequest.model_validate({"value": VALUE})
    assert VALUE not in repr(request) and VALUE not in str(request)
    assert VALUE not in request.model_dump_json() and request.value.get_secret_value() == VALUE
    c, key = world
    bad = c.put("/api/plugins/vault/secrets/token", json={"value": VALUE, "extra": VALUE})
    assert bad.status_code == 400 and VALUE not in bad.text  # a validation error echoes no input
    registry: PluginRegistry = c.app.state.chl.services["plugins"]  # type: ignore[attr-defined]
    store = c.app.state.chl.services["plugin_secrets"]  # type: ignore[attr-defined]
    ctx = registry.get("vault").context
    assert ctx is not None

    def holds(obj: object) -> bool:
        return (
            isinstance(obj, SecretStore | Key)
            or (isinstance(obj, Path) and obj == key)
            or obj is store
        )

    for value in vars(ctx).values():
        assert not holds(value)
        for inner in getattr(value, "__dict__", {}).values():
            assert not holds(inner)
    put(c)
    assert ctx.secret("token") == VALUE
    with pytest.raises(PluginError):
        ctx.secret("key2")  # another plugin's name


def test_malformed_framing_is_unreadable_never_a_partial_value_and_too_long_is_400(
    world: tuple[TestClient, Path],
) -> None:
    c, key = world
    assert put(c, "a" * 4096).status_code == 200  # the maximum, in bytes
    too_long = put(c, "é" * 2049)  # 2049 characters, but 4098 bytes
    assert too_long.status_code == 400 and "4096 bytes" in too_long.text
    # the framing, checked directly: each of these raises, none returns a partial value
    good = len(VALUE).to_bytes(2, "big") + VALUE.encode() + b"\0" * (4096 - len(VALUE))
    assert _unpad(good) == VALUE
    for bad in (
        good[:100],  # too short
        good + b"\0",  # too long
        (10).to_bytes(2, "big") + b"abc",  # a prefix longer than what follows
        (5000).to_bytes(2, "big") + b"\0" * 4096,  # a prefix over the maximum
        good[:-1] + b"x",  # non-zero padding
    ):
        with pytest.raises(ValueError):
            _unpad(bad)
    # and through the store: a row of the right size with bad framing is unreadable, value None
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    store = c.app.state.chl.services["plugin_secrets"]  # type: ignore[attr-defined]
    cipher = AESGCM(key.read_bytes())
    aad = b"plugin-secrets/v1/vault/token"

    def store_plain(plain: bytes) -> None:
        nonce = os.urandom(12)
        with db.write() as conn:
            conn.execute(
                "UPDATE plugin_secrets SET nonce = ?, ciphertext = ? WHERE name = 'token'",
                (nonce, cipher.encrypt(nonce, plain, aad)),
            )

    for plain in ((5000).to_bytes(2, "big") + b"\0" * 4096, good[:-1] + b"x"):
        store_plain(plain)
        assert store.value("vault", "token") is None
        assert states(c) == {"token": "unreadable"}
    store_plain(good)
    assert store.value("vault", "token") == VALUE


def test_a_secret_that_no_running_plugin_reads_is_named_to_an_admin_and_removed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """CL-939: of a plugin that is left out, of one whose folder is gone, and a name a running
    plugin no longer declares. Only names; a member is told nothing and removes nothing."""
    caplog.set_level(logging.DEBUG)
    plugins = tmp_path / "plugins"
    make_plugin(plugins, "old", {"sdk": 1, "requires": {}, "secrets": ["token"]})
    app = app_for(tmp_path, plugins, make_key(tmp_path / "plugin-secrets.key"))
    with TestClient(
        app, base_url="http://localhost", headers={"origin": Settings().public_url}
    ) as c:
        app.dependency_overrides[current_principal] = lambda: ADMIN
        chl = app.state.chl
        registry: PluginRegistry = chl.services["plugins"]
        assert [p.id for p in registry.left_out] == ["old"]
        for plugin, name in (("old", "token"), ("gone", "token"), ("runs", "before")):
            seed_secret_owner(chl, plugin, name)
            assert put(c, plugin=plugin, name=name).status_code == 200
            del registry.installed[plugin]
        seed_secret_owner(chl, "runs", "now")  # it runs, and declares another name
        assert put(c, plugin="runs", name="now").status_code == 200

        told = c.get("/api/plugins")
        assert told.json()["keptSecrets"] == [
            {"pluginId": "gone", "name": "token", "running": False},
            {"pluginId": "old", "name": "token", "running": False},
            {"pluginId": "runs", "name": "before", "running": True},
        ]
        assert VALUE not in told.text
        assert put(c, plugin="gone").status_code == 404  # nothing is saved for it any more

        app.dependency_overrides[current_principal] = lambda: MEMBER
        assert "keptSecrets" not in c.get("/api/plugins").json()
        assert c.delete("/api/plugins/old/secrets/token").status_code == 403
        assert len(rows(c)) == 4

        app.dependency_overrides[current_principal] = lambda: ADMIN
        for plugin, name in (("old", "token"), ("gone", "token"), ("runs", "before")):
            done = c.delete(f"/api/plugins/{plugin}/secrets/{name}")
            assert done.status_code == 200, done.text
            assert (done.json() or {}).get("id") == ("runs" if plugin == "runs" else None)
            assert c.delete(f"/api/plugins/{plugin}/secrets/{name}").status_code == 404
        assert c.get("/api/plugins").json()["keptSecrets"] == []
        assert [r[0] for r in rows(c)] == ["now"]  # the one in use is still there
        audit = chl.db.query(
            "SELECT actor_id, evidence FROM audit_entries WHERE action = 'plugins.secret.remove'"
        )
        assert [(a["actor_id"], json.loads(a["evidence"])) for a in audit] == [
            (OWNER_ID, {"plugin": "old", "name": "token"}),
            (OWNER_ID, {"plugin": "gone", "name": "token"}),
            (OWNER_ID, {"plugin": "runs", "name": "before"}),
        ]
    assert VALUE not in caplog.text
