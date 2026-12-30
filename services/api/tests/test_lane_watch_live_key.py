"""CL-843 (review r2): the macOS launcher's live check of the lane key, through the REAL API authorization path.

One in-memory app; keys made here (never a real one). The launcher's `_lane_key_live` sends its read through the release
client's error table (`crewhub.Api._raise`) to this app instead of a socket: what is judged is the app's own answer to the
key (key lookup, the probe read table, `lane_reads.scope_of`), not a fake's."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import crewhub as cli
import pytest
import service_jobs
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.service_provision import make_lane_watch_agent
from crewhub_loops.settings import Settings

ROOT = Path(__file__).resolve().parents[3]
LANE_KEY = "chl_" + "L" * 43
# lane-watch's earlier key, revoked: a key file restored from an older install, or replaced
OLD_KEY = "chl_" + "O" * 43
UNKNOWN_KEY = "chl_" + "U" * 43  # never registered here
LEAD_KEY = "chl_" + "D" * 43
PROBE_KEY = "chl_" + "P" * 43


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[TestClient, object]]:
    tmp = tmp_path_factory.mktemp("lane-live-key")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=ROOT / "config",
        watchdog_mode="off",
    )
    app = create_app(settings)
    with record_in_memory_for_module_app(), TestClient(app, base_url="http://localhost") as web:
        db = app.state.chl.db
        make_lane_watch_agent(db)  # what provisioning makes: role probe, no host label yet
        with write_tx(db) as tx:
            for name, role in (("some-lead", "lead"), ("other-probe", "probe")):
                create_agent_rows(
                    tx,
                    actor_id="system",
                    name=name,
                    display_name=name,
                    herdr_session=name,
                    role=role,
                )
        keys = AgentKeys(db)
        keys.register("lane-watch", OLD_KEY)
        keys.revoke("lane-watch")
        keys.register("lane-watch", LANE_KEY)
        keys.register("some-lead", LEAD_KEY)
        keys.register("other-probe", PROBE_KEY)
        # the first request of an app pays for its imports and caches: that belongs to the set-up, not to a test
        web.get("/api/lane-watch/state", headers={"authorization": f"Bearer {LANE_KEY}"})
        yield web, app


@pytest.fixture
def live(world: tuple[TestClient, object], monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """`live.check(key)`: the launcher's check, with `key` as the content of lane-watch's key file."""
    web, app = world
    seen: list[tuple[str, str, int]] = []

    class ReleaseApi:  # the release client's request path, onto the in-memory app
        def __init__(self, agent: str, **_options: object) -> None:
            assert agent == "lane-watch"  # pinned by the launcher, never taken from the environment

        def request(self, method: str, path: str, timeout: float) -> object:
            got = web.request(method, path, headers={"authorization": f"Bearer {state.key}"})
            seen.append((method, path, got.status_code))
            if got.status_code >= 400:
                raise cli.Api._raise(got.status_code, got.content)  # the real client's error table
            return got.json()

    state = SimpleNamespace(key="", seen=seen, web=web, app=app)
    monkeypatch.setattr(service_jobs, "_release_client", lambda: SimpleNamespace(Api=ReleaseApi))

    def check(key: str) -> bool:
        state.key = key
        return service_jobs._lane_key_live(service_jobs.time.monotonic() + 5)

    state.check = check
    return state


def first_write(live: SimpleNamespace, key: str) -> int:
    """lane-watch's first write: a batch of observations (refused before its body is read when the key is not lane-watch's)."""
    origin = live.app.state.chl.settings.public_url
    got = live.web.put(
        "/api/lane-watch/observations",
        json={},
        headers={"authorization": f"Bearer {key}", "origin": origin},
    )
    return got.status_code


def test_a_lane_watch_key_starts_before_and_after_its_host_label(live: SimpleNamespace) -> None:
    """A freshly provisioned lane-watch has no host label until its first batch: the read answers 403 `forbidden`, and the
    key is live. After the label, 200. Both start."""
    assert live.check(LANE_KEY)
    assert live.seen[-1] == ("GET", "/api/lane-watch/state", 403)
    db = live.app.state.chl.db
    with write_tx(db) as tx:
        tx.execute("UPDATE agents SET host_label = 'mac-1' WHERE principal_id = 'lane-watch'")
    try:
        assert live.check(LANE_KEY)
        assert live.seen[-1] == ("GET", "/api/lane-watch/state", 200)
    finally:
        with write_tx(db) as tx:
            tx.execute("UPDATE agents SET host_label = NULL WHERE principal_id = 'lane-watch'")


@pytest.mark.parametrize("key", [OLD_KEY, UNKNOWN_KEY], ids=["revoked", "unknown"])
def test_a_revoked_or_unknown_key_never_starts(live: SimpleNamespace, key: str) -> None:
    """The old P1 cases: a key revoked or replaced since provisioning (or a key file restored from an older install), and a
    key the service never registered. The API answers 401: not confirmed."""
    assert not live.check(key)
    assert live.seen[-1] == ("GET", "/api/lane-watch/state", 401)


@pytest.mark.parametrize("key", [LEAD_KEY, PROBE_KEY], ids=["lead", "other-probe"])
def test_known_gap_another_agents_valid_key_starts_and_its_first_write_is_refused(
    live: SimpleNamespace, key: str
) -> None:
    """Pinned known behaviour (the threat is an honest mistake; only provisioning writes the 0400 file): another agent's
    VALID key inside lane-watch's key file passes the check (a lead reads lane state: 200; another probe key: 403
    `forbidden`). lane-watch's first write with it is refused (403), and lane-watch then exits 3, as before the check."""
    assert live.check(key)
    assert first_write(live, key) == 403
