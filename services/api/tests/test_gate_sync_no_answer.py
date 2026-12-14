"""CL-600: the deploy gate sync (`crewhub_host.py gate-sync --deploy`, a 5-minute timer) when the API is being replaced by a deploy. In memory: a fake unix connection, a fake clock
(no sleep, no socket, nothing written). THREAT MODEL: an honest timing (a run that lands in a deploy's gap). THE INVARIANT: only "no answer at all" is waited for and, when the wait runs
out, ends GREEN with one line and writes nothing; an ANSWER that cannot be used keeps its exit 4 and its sentence."""

import argparse
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import crewhub_host as host  # noqa: E402

FEATURES = {"gate_slots": 3, "light_slots": 2}


class World:
    """The fake transport and clock: `refused` connection attempts fail first (a socket nobody listens on), then the API answers `status`."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, refused: float = 0, status: int = 200
    ) -> None:
        self.refused, self.status, self.attempts, self.now, self.written = (
            refused,
            status,
            0,
            0.0,
            [],
        )
        world = self

        class Conn:
            def __init__(self, path: str, timeout: float) -> None:
                self.answer = b""

            def request(
                self, method: str, path: str, body: bytes | None = None, headers: dict | None = None
            ) -> None:
                world.attempts += 1
                if world.attempts <= world.refused:
                    raise ConnectionRefusedError
                self.answer = json.dumps(
                    {
                        "feature": {
                            "key": path.rsplit("/", 1)[1],
                            "value": FEATURES[path.rsplit("/", 1)[1]],
                        }
                    }
                ).encode()

            def getresponse(self) -> "Conn":
                self.status = world.status
                return self

            def read(self, limit: int) -> bytes:
                return self.answer[:limit]

            def close(self) -> None:
                pass

        monkeypatch.setattr(host, "_UnixHTTP", Conn)
        monkeypatch.setattr(host, "judge_api_socket", lambda path: None)
        monkeypatch.setattr(
            host, "read_agent_key_file", lambda path, *a: "chk_made_up_for_the_test"
        )
        monkeypatch.setattr(host, "_now", lambda: world.now)
        monkeypatch.setattr(
            host, "_sleep", lambda seconds: setattr(world, "now", world.now + seconds)
        )
        monkeypatch.setattr(host, "say", lambda *a, **k: world.written.append(a[0]))
        monkeypatch.setattr(
            host,
            "apply_managed",
            lambda managed: (world.written.append(("applied", managed)), host.EXIT_OK)[1],
        )

    def run(self) -> int:
        return host.cmd_gate_sync_deploy(
            argparse.Namespace(socket="/run/made-up/api.sock", key_file="/made/up/key")
        )


def test_no_answer_then_an_answer_writes_the_settings_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(
        monkeypatch, refused=2
    )  # the gap: two refused attempts (1 s and 2 s of waiting), then the new API answers
    assert world.run() == host.EXIT_OK
    assert ("applied", {"gateSlots": 3, "lightSlots": 2}) in world.written
    assert world.now == 3.0  # it waited 1 + 2 s on the fake clock, never the whole 20


@pytest.mark.parametrize("missing", [False, True])
def test_no_answer_for_the_whole_wait_ends_green_with_one_line_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, missing: bool
) -> None:
    world = World(monkeypatch, refused=10**6)  # the connection is refused for ever
    if missing:  # or the socket file stays gone (it was exit 3 before)

        def gone(path: Path) -> None:
            raise host.SocketMissing("the api socket is not there")

        monkeypatch.setattr(host, "judge_api_socket", gone)
    assert world.run() == host.EXIT_OK
    line = (
        "gate-sync (deploy): the server did not answer; nothing changed; the next run tries again"
    )
    assert (
        world.written[-1] == line and len(world.written) == 2
    )  # the wait's own "not ready, retrying" notice (CL-205), then the one line
    assert not [w for w in world.written if isinstance(w, tuple)]  # nothing was written
    assert world.now >= host.socket_wait_s()  # the whole bounded wait was used first


@pytest.mark.parametrize("status", [403, 404, 500])
def test_an_answer_that_cannot_be_used_keeps_exit_4_and_its_sentence(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    world = World(
        monkeypatch, status=status
    )  # a refusal, an older server without the route, a server error
    with pytest.raises(host.Unhealthy) as stopped:
        world.run()
    assert stopped.value.code == host.EXIT_UNHEALTHY == 4
    assert (
        str(stopped.value)
        == "the server gave no gate settings (an older server, a refusal, or none answered)"
    )
    assert (
        world.written == [] and world.attempts == 1
    )  # nothing written; an answer ends the wait at once
