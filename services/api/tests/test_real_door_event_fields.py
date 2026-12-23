"""The roads an event leaves by, through the real door: the list, the stream, and the two commands that follow the stream (`crewhub watch` and the postman)."""

import argparse
import re
from pathlib import Path
from typing import Any

import crewhub
import pytest

from crewhub_loops.api import stream as stream_module
from owner_id import OWNER_ID

POSTMAN = Path(__file__).resolve().parents[3] / "scripts" / "postman-watch"
BEFORE, AFTER = "the text before", "the text after"


def test_each_road_gives_the_values_to_whoever_may_open_the_history(
    real_door: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        stream_module, "TIMING", stream_module.Timing(heartbeat=1, recheck=0.01, max_age=0.02)
    )
    origin = {"origin": real_door.origin}
    owner = real_door.session(OWNER_ID)
    made = {"slug": "acme-map", "key": "ACM", "name": "Acme", "leadId": "loop-lead"}
    made = owner.post("/api/projects", json={**made, "description": BEFORE}, headers=origin)
    assert made.status_code == 201, made.text
    change = {"description": AFTER, "revision": made.json()["project"]["revision"]}
    changed = owner.patch("/api/projects/acme-map", json=change, headers=origin)
    assert changed.status_code == 200, changed.text

    asked = argparse.Namespace(for_=None, types="project.created,project.updated", project=None)
    watch = crewhub.watch_query(asked, 0)
    postman = re.search(r'stream_lines\("([^"]+)"\)', POSTMAN.read_text())
    assert postman is not None
    readers = {
        "owner": owner,
        "member": real_door.session("mia", role="member"),
        "lead": real_door.key("web-lead"),
        "viewer": real_door.key("web-page", "viewer"),
    }
    for name, reader in readers.items():
        may = reader.get("/api/projects/acme-map/history").status_code == 200
        assert may is (name == "owner")
        for road in (watch.replace("/stream", ""), watch):
            told = reader.get(road)
            assert told.status_code == 200, (name, road)
            assert "project.updated" in told.text and '"changed":["description"]' in told.text
            assert (BEFORE in told.text, AFTER in told.text) == (may, may), (name, road)
        told = reader.get(postman[1] + "&after=0")
        assert told.status_code == 200 and "project." not in told.text, name
