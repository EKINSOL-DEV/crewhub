"""CL-536 (the owner's Mac: 'assistant setup: finished, answer not_logged_in' four times while their own shell's doctor said claude login ok). In memory: on a faked Mac the setup child's environment (built from scratch)
also carries USER and LOGNAME from the password database, the user's own TMPDIR and /opt/homebrew/bin AFTER the system folders; on Linux it is as it was; the run's answer reaches what the page reads, and
the service log says the answer with its sentence and the first step that refused."""

import logging
import os
import pwd
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import desktop_assistant as assistant
from owner_id import OWNER_ID
from test_service_profile_domain import release_tree


def test_a_mac_setup_child_gets_the_users_own_names_and_homebrew_and_the_answer_is_shown_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = release_tree(tmp_path)
    lead = {"name": "crewhub-lead", "session": "default"}
    monkeypatch.setenv("TMPDIR", "/var/folders/ab/xyz/T/")
    monkeypatch.setattr(assistant, "_is_darwin", lambda: False)
    linux = assistant._environment(settings, lead)
    assert not {"USER", "LOGNAME", "TMPDIR"} & set(linux) and "/opt/homebrew" not in linux["PATH"]
    monkeypatch.setattr(assistant, "_is_darwin", lambda: True)
    mac = assistant._environment(settings, lead)
    me = pwd.getpwuid(os.getuid()).pw_name
    assert mac["USER"] == mac["LOGNAME"] == me and mac["TMPDIR"] == "/var/folders/ab/xyz/T/"
    parts = mac["PATH"].split(":")
    assert parts[-1] == "/opt/homebrew/bin" and parts.index("/bin") < parts.index(
        "/opt/homebrew/bin"
    )
    assert {k: v for k, v in mac.items() if k not in ("USER", "LOGNAME", "TMPDIR", "PATH")} == {
        k: v for k, v in linux.items() if k != "PATH"
    }, "nothing else changes, and no shell file is read"
    # the answer: written, read back as the page reads it, and logged with its sentence and the first refusing step
    db = Database(":memory:")
    migrate(db.conn)
    steps = [{"step": "doctor", "answer": "not_logged_in"}]
    (assistant.data_dir(settings)).mkdir(parents=True, exist_ok=True)
    with caplog.at_level(logging.INFO, logger=assistant.log.name):
        assistant._finish(settings, db, None, OWNER_ID, 1_700_000_000, "not_logged_in", steps)
    shown = assistant.read_state(assistant.status_path(settings), alive=False)
    assert (
        shown["state"] == "finished"
        and shown["answer"] == "not_logged_in"
        and shown["steps"] == steps
    )
    assert (
        "assistant setup: finished, answer not_logged_in: the agent software is not signed in (first refusal at step doctor)"
        in caplog.text
    )
