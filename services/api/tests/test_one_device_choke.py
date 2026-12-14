"""CL-768 slice 3b: the choke point `host_not_local` in `require_host` with its ONE exception (the `deploy-folders` LABEL on
its two folders-report routes, until slice 6), `HostKeys.enroll` refusing a new non-local host, and line 5 (the start line
and the `hosts-state` file, counting no `deploy-folders` row). Through the real door where a key is involved; in memory."""

import hashlib
import logging
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from crewhub_loops.auth import hosts_state
from crewhub_loops.auth.hosts import NOT_LOCAL, HostKeyError, HostKeys
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.timeutil import now_iso
from other_host import record_other_host

FOLDERS_REPORT = {
    "v": 2, "seq": 1, "host": {"label": "deploy-folders", "os": "linux", "arch": "x86_64"}, "doctorVersion": "crewhub-cli",
    "herdr": {"installed": None}, "docker": {"installed": None}, "tailscale": {"installed": None}, "tools": [], "folders": [],
}  # fmt: skip
ROUTES: list[tuple[str, str, Any]] = [
    ("GET", "folders", None),
    ("PUT", "report", "report"),
    ("GET", "settings", None),
    ("GET", "tasks", None),
    ("GET", "lead-starts", None),
    ("POST", "pane-work", {"boot": "testboot0001"}),
]


def _call(door: Any, client: Any, method: str, tail: str, body: Any) -> Any:
    if body == "report":
        body = {**FOLDERS_REPORT, "observedAt": now_iso()}
    path = f"/api/hosts/{client.host_id}/{tail}"
    return client.request(method, path, json=body, headers={"origin": door.origin})


def _code(got: Any) -> str | None:
    return got.json().get("error", {}).get("code") if got.status_code >= 400 else None


def test_only_this_computer_passes_and_deploy_folders_only_reads_and_puts_its_folders(
    real_door: Any,
) -> None:
    door = real_door
    here = door.host_key("this-pc", local=True)
    folders = door.host_key(FOLDERS_ONLY_LABEL, local=False)  # production after the flip: row A
    other = door.host_key("other-mac", local=False)  # a computer recorded before CL-768
    for method, tail, body in ROUTES:
        assert _code(_call(door, here, method, tail, body)) != "host_not_local", (
            tail,
            "this computer",
        )
        got = _call(door, other, method, tail, body)
        assert (got.status_code, _code(got)) == (403, "host_not_local"), (tail, "another computer")
        assert (
            got.json()["error"]["message"] == NOT_LOCAL
        )  # line 5's sentence, for that machine's journal
        got = _call(door, folders, method, tail, body)
        if tail in ("folders", "report"):
            assert got.status_code in (200, 204), (tail, got.text[:160])
        else:
            assert (got.status_code, _code(got)) == (403, "host_not_local"), (
                tail,
                "deploy-folders",
            )
    full = {
        **FOLDERS_REPORT,
        "seq": 2,
        "observedAt": now_iso(),
        "herdr": {"installed": True, "version": "1"},
    }
    got = folders.request(
        "PUT", f"/api/hosts/{folders.host_id}/report", json=full, headers={"origin": door.origin}
    )
    assert got.status_code == 403 and _code(got) == "forbidden", (
        "anything but a folders-only report, as before"
    )


def test_a_new_host_is_enrolled_only_as_this_computer_and_a_recorded_one_keeps_its_recovery(
    project_db: Database,
) -> None:
    def digest() -> str:
        return hashlib.sha256(secrets.token_bytes(32)).hexdigest()

    keys = HostKeys(project_db)
    with pytest.raises(HostKeyError, match="one computer"):
        keys.enroll("other-mac", digest())
    assert project_db.query_one("SELECT count(*) AS n FROM hosts")["n"] == 0, "nothing was written"
    keys.enroll("this-pc", digest(), local=True)
    old, fingerprint = record_other_host(project_db, FOLDERS_ONLY_LABEL, digest())
    keys.revoke(old, fingerprint, actor_id="ada")
    again, _, created = keys.enroll(
        FOLDERS_ONLY_LABEL, digest()
    )  # its leaked key replaced (slice 6 removes the road)
    assert (again, created) == (old, True)


def _settings(tmp_path: Path, service: bool) -> Any:
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    return cast(Any, SimpleNamespace(service_profile=service, socket_path=run / "api.sock"))


def test_line_5_counts_other_computers_but_never_deploy_folders_and_the_state_file_follows(
    project_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="crewhub_loops.auth.hosts_state")
    keys = HostKeys(project_db)
    keys.enroll("row-b", hashlib.sha256(b"b").hexdigest(), local=True)  # production after the flip
    record_other_host(project_db, FOLDERS_ONLY_LABEL, hashlib.sha256(b"a").hexdigest())
    settings = _settings(tmp_path, True)
    state = tmp_path / "run" / "hosts-state"
    state.write_text("others 9\n")  # an old count
    assert hosts_state.announce(project_db, settings) == 0
    assert caplog.records == [] and not state.exists(), "no line, and an old count is never kept"
    record_other_host(project_db, "old-laptop", hashlib.sha256(b"c").hexdigest())
    assert hosts_state.announce(project_db, settings) == 1
    assert state.read_text() == "others 1\n" and state.stat().st_mode & 0o777 == 0o600
    [line] = [r.getMessage() for r in caplog.records]
    assert (
        line.startswith("crewhub runs on this computer only: 1 other computer(s)")
        and "old-laptop" not in line
    )
    plain = _settings(tmp_path / "plain", False) if (tmp_path / "plain").mkdir() is None else None
    assert hosts_state.announce(project_db, plain) == 1
    assert not (tmp_path / "plain" / "run" / "hosts-state").exists(), (
        "no state file off the service profile"
    )
