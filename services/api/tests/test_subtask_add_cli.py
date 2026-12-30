"""`crewhub ticket subtask add` names the rule on who may add subtasks only when that rule refused.
No network and no server: a fake API gives the refusal."""

import argparse
from typing import Any

import pytest

from test_ticket_attach_cli import cli


@pytest.mark.parametrize(
    ("server", "shown"),
    [
        (
            "Only a person, the ticket's assignee, the project lead or an operator may add subtasks",
            "you may not add subtasks under AP-3",
        ),
        ("Only a person releases a prepared ticket", "forbidden: Only a person releases"),
    ],
)
def test_a_refused_subtask_says_why_the_server_refused(server: str, shown: str) -> None:
    crewhub = cli()

    class Refusing:
        def request(self, method: str, path: str, body: Any = None) -> Any:
            if method == "GET":
                return {"ticket": {"key": "AP-3", "project": {"slug": "demo"}}}
            raise crewhub.CliError(f"forbidden: {server}", status=403)

    fields = ("body", "body_file", "kind", "priority", "assignee", "waiting_on", "status")
    args = argparse.Namespace(parent="AP-3", title="Part", **dict.fromkeys(fields))
    with pytest.raises(crewhub.CliError) as refused:
        crewhub.cmd_subtask_add(Refusing(), args)
    assert str(refused.value).startswith(shown) and refused.value.status == 403
