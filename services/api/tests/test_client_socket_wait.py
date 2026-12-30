"""CL-601: an admin call, the host report and the folders fetch wait for an API socket that a deploy is recreating, like an agent call does (CL-205). In memory: a fake connection and a
fake clock (no socket, no sleep). THREAT MODEL: an honest timing (a call that lands in a deploy's gap, 0.5 to 2.2 s). THE INVARIANT: only "no socket file" and "connection refused" wait, with a
fixed bound (an admin call a person typed: at most ADMIN_SOCKET_WAIT_S, 20 s; the timers' report and folders: the full 20 s; `CREWHUB_SOCKET_WAIT_S=0` turns it off for all); an ANSWER, an error
too, is immediate and keeps its exit code."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import crewhub  # noqa: E402


class World:
    """`refused` attempts fail with a refused connection (or a missing socket file), then the API answers `status` with `answer`."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        refused: float = 0,
        status: int = 200,
        answer: Any = None,
        missing: bool = False,
    ) -> None:
        self.refused, self.status, self.attempts, self.now, self.lines = refused, status, 0, 0.0, []
        self.on_sleep: Any = None  # a test's own event inside the wait (the key replaced, ...)
        self.answer = json.dumps({"ok": True} if answer is None else answer).encode()
        world = self

        class Conn:
            def request(
                self, method: str, path: str, body: Any = None, headers: dict | None = None
            ) -> None:
                world.attempts += 1
                if world.attempts <= world.refused:
                    raise FileNotFoundError if missing else ConnectionRefusedError

            def getresponse(self) -> "Conn":
                self.status = world.status
                return self

            def read(self, limit: int = -1) -> bytes:
                return world.answer

            def close(self) -> None:
                pass

        monkeypatch.setattr(crewhub, "api_connection", lambda timeout: Conn())
        monkeypatch.setattr(crewhub, "_now", lambda: world.now)
        monkeypatch.setattr(
            crewhub, "_sleep", lambda seconds: setattr(world, "now", world.now + seconds)
        )
        monkeypatch.setattr(crewhub, "read_key_file", lambda *a, **k: "chk_made_up_for_the_test")
        monkeypatch.setattr(crewhub, "host_key_file", lambda: (Path("/made/up/host.key"), "label"))
        monkeypatch.setattr(crewhub, "read_host_id", lambda label: "hs_madeupid0000")
        monkeypatch.delenv("CREWHUB_SOCKET_WAIT_S", raising=False)


def test_an_admin_call_waits_through_a_gap_and_at_most_twenty_seconds_when_there_is_no_api(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gap = World(
        monkeypatch, refused=2
    )  # a deploy's swap: two refused attempts (1 s, 2 s), then the answer
    assert crewhub.AdminApi("lead").request("GET", "/api/auth/me") == {"ok": True}
    assert gap.attempts == 3 and gap.now == 3.0
    capsys.readouterr()  # the gap's own notice

    down = World(
        monkeypatch, refused=10**6, missing=True
    )  # no stack at all, or a wrong socket path
    with pytest.raises(crewhub.CliError, match="cannot reach the API at .*FileNotFoundError"):
        crewhub.AdminApi("lead").request("GET", "/api/auth/me")
    assert (
        crewhub.ADMIN_SOCKET_WAIT_S == 20.0 and down.now == 20.0
    )  # longer than the slowest stop and start of the server (15 s and about 2)
    err = capsys.readouterr().err
    assert (
        err.count("the API socket is not ready") == 1 and "retrying for up to 20 s" in err
    )  # the one stderr line, with the admin bound


def test_an_answer_with_an_error_is_immediate_and_the_env_turns_the_wait_off_for_every_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = World(
        monkeypatch, status=403, answer={"error": {"code": "forbidden", "message": "no"}}
    )
    with pytest.raises(crewhub.CliError) as stopped:
        crewhub.AdminApi("lead").request("GET", "/api/auth/me")
    assert (
        refusal.attempts == 1 and refusal.now == 0.0 and stopped.value.status == 403
    )  # an answer ends it at once

    off = World(monkeypatch, refused=10**6)
    monkeypatch.setenv("CREWHUB_SOCKET_WAIT_S", "0")
    for api in (crewhub.AdminApi("lead"), crewhub.Api("lead")):
        off.attempts = 0
        with pytest.raises(crewhub.CliError):
            api.request("GET", "/api/auth/me")
        assert off.attempts == 1 and off.now == 0.0  # 0 = never wait, admin and agent alike
    monkeypatch.setenv(
        "CREWHUB_SOCKET_WAIT_S", "3"
    )  # a lower setting lowers the admin bound too (the smaller of the two)
    low = World(monkeypatch, refused=10**6)
    monkeypatch.setenv("CREWHUB_SOCKET_WAIT_S", "3")
    with pytest.raises(crewhub.CliError):
        crewhub.AdminApi("lead").request("GET", "/api/auth/me")
    assert low.now == 3.0


def test_the_host_report_and_the_folders_fetch_wait_the_full_twenty_seconds_and_the_doctors_health_look_never(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gap = World(monkeypatch, refused=2, status=204, answer={})
    crewhub.send_host_report({"v": 1})  # a report that lands in the gap goes through
    assert gap.attempts == 3 and gap.now == 3.0

    gone = World(monkeypatch, refused=10**6)
    with pytest.raises(crewhub.CliError, match="cannot reach the API"):
        crewhub.send_host_report({"v": 1})
    assert gone.now == crewhub.socket_wait_s() == 20.0  # the timers wait like agent calls

    folders = World(monkeypatch, refused=2, answer={"folders": []})
    monkeypatch.setattr(crewhub, "parse_folder_lines", lambda raw: [{"path": "/made/up"}])
    assert crewhub.fetch_folders() == [{"path": "/made/up"}] and folders.now == 3.0
    nothing = World(monkeypatch, refused=10**6)
    assert (
        crewhub.fetch_folders() is None and nothing.now == 20.0
    )  # no answer after the wait: the report goes without folders

    health = World(monkeypatch, refused=10**6)
    assert (
        crewhub._look_api().answer == "no_api" and health.attempts == 1 and health.now == 0.0
    )  # a diagnosis never waits


@pytest.mark.parametrize(
    "admin", [True, False]
)  # the one loop serves the admin class and the agent calls
def test_the_key_is_read_and_judged_again_for_every_attempt_of_the_wait(
    monkeypatch: pytest.MonkeyPatch, admin: bool
) -> None:
    world = World(monkeypatch, refused=10**6)
    reads = []

    def read(*a: Any, **k: Any) -> str:
        reads.append(1)
        if world.now > 0:  # during the gap the key file was replaced by one that is not usable
            raise crewhub.CliError("key file: not usable", crewhub.EXIT_AUTH)
        return "chk_made_up_for_the_test"

    monkeypatch.setattr(crewhub, "read_key_file", read)
    api = crewhub.AdminApi("lead") if admin else crewhub.Api("lead")
    with pytest.raises(crewhub.CliError, match="key file: not usable") as stopped:
        api.request("GET", "/api/auth/me")
    assert (
        not isinstance(stopped.value, crewhub.ApiUnreachable)
        and stopped.value.code == crewhub.EXIT_AUTH
    )
    assert (
        world.attempts == 1 and len(reads) == 2
    )  # one connect (refused), then the key refused BEFORE a second connect


def test_the_folders_fetch_goes_on_without_folders_only_when_nothing_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    World(monkeypatch)

    def broken(
        timeout: float,
    ) -> Any:  # a configuration error (a bad loopback port) is not "no answer"
        raise crewhub.CliError("CREWHUB_LOOPBACK_PORT is not a port", crewhub.EXIT_USAGE)

    monkeypatch.setattr(crewhub, "api_connection", broken)
    with pytest.raises(crewhub.CliError, match="not a port"):
        crewhub.fetch_folders()
    World(monkeypatch, refused=10**6)  # nothing answers: no folders
    assert crewhub.fetch_folders() is None


def test_the_report_reads_the_key_before_the_host_id_so_a_key_error_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    World(monkeypatch)

    def key(*a: Any, **k: Any) -> str:
        raise crewhub.CliError("key: not usable", crewhub.EXIT_AUTH)

    def host_id(label: str) -> str:
        raise crewhub.CliError("host id: not usable", crewhub.EXIT_USAGE)

    monkeypatch.setattr(crewhub, "read_key_file", key)
    monkeypatch.setattr(crewhub, "read_host_id", host_id)
    with pytest.raises(crewhub.CliError, match="key: not usable"):
        crewhub.send_host_report({"v": 1})


def test_one_doctor_report_run_waits_at_most_twenty_seconds_for_the_pair_of_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import argparse

    world = World(monkeypatch, refused=10**6)  # no server at all
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(tmp_path / "none"))
    for name in (
        "refuse_foreign_host_key",
        "_look_homebrew",
        "_look_tailscale",
        "_look_program_dirs",
    ):
        monkeypatch.setattr(crewhub, name, lambda *a, **k: None)
    monkeypatch.setattr(
        crewhub, "_look_herdr_integrations", lambda kinds: []
    )  # CL-578.1: no real herdr
    monkeypatch.setattr(crewhub, "run_doctor", lambda *a, **k: [])
    monkeypatch.setattr(crewhub, "next_report_seq", lambda: 1)
    monkeypatch.setattr(
        crewhub, "build_host_report", lambda checks, label, seq: {"v": 1, "seq": seq}
    )
    args = argparse.Namespace(report=True, kind=None, cwd=None, session=None, json=False)
    with pytest.raises(crewhub.ApiUnreachable):
        crewhub.cmd_doctor(None, args)
    assert (
        world.now == crewhub.socket_wait_s() == 20.0
    )  # the folders fetch used the 20 s; the report made its one immediate try, not another 20
    assert crewhub._report_until == []  # and the shared deadline is gone with the run

    # a gap in the middle is still covered: the folders fetch waits 3 s, then both calls answer
    gap = World(monkeypatch, refused=2, status=204, answer={})
    monkeypatch.setattr(crewhub, "parse_folder_lines", lambda raw: None)
    crewhub.cmd_doctor(None, args)
    assert gap.now == 3.0
