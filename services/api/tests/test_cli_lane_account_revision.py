"""CL-954: `crewhub lane account` names the lane it read; with an older server it asks as before."""

import argparse
from typing import Any

import pytest

from test_start_proof import load_crewhub


@pytest.mark.parametrize(
    ("read", "sent"), [({"revision": 4}, {"revision": 4}), ({}, {}), (None, {})]
)
def test_the_account_command_names_the_revision(
    read: dict[str, int] | None, sent: dict[str, int], capsys: pytest.CaptureFixture[str]
) -> None:
    cli = load_crewhub()
    writes: list[Any] = []

    class Api:
        def request(self, method: str, path: str, body: Any = None) -> Any:
            if method == "PUT":
                writes.append((path, body))
                return {"outcome": "changed"}
            if read is None:
                raise cli.CliError("not_your_team", 1, None, 403)
            return read

    cli.cmd_lane_account(Api(), argparse.Namespace(agent="web-lead", account=2, json=False))
    assert writes == [("/api/agents/web-lead/lane/account", {"accountId": 2, **sent})]
