"""CL-293: `crewhub ticket template` prints the server's sections, `ticket new --template` starts the body from them (no hints in it), and a feature
ticket sent as one block of text gets a soft tip on stderr: the ticket is created all the same (against a fake API, nothing real)."""

import argparse
import json
from pathlib import Path
from typing import Any

from test_setup_space import load_crewhub

TEMPLATES = {
    "templates": [
        {
            "name": "feature",
            "kinds": ["task"],
            "sections": [
                {"id": "context", "title": "Context", "hint": "The why."},
                {"id": "testing", "title": "Testing", "hint": "How to verify."},
            ],
        }
    ]
}


class FakeApi:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def request(self, method: str, path: str, body: Any = None) -> Any:
        if (method, path) == ("GET", "/api/ticket-templates"):
            return TEMPLATES
        assert (method, path) == ("POST", "/api/tickets")
        self.created.append(body)
        return {"ticket": {"key": "CL-1", "id": "tk_1"}}


def args(**kw: Any) -> argparse.Namespace:
    base = dict(
        project="p",
        title="t",
        body=None,
        body_file=None,
        template=None,
        kind=None,
        priority=None,
        assignee=None,
        waiting_on=None,
        status=None,
        json=False,
        name=None,
    )
    return argparse.Namespace(**{**base, **kw})


def test_template_prints_with_hints_new_starts_from_it_and_a_flat_body_gets_a_soft_tip(
    capsys, tmp_path: Path
) -> None:
    cli, api = load_crewhub(), FakeApi()
    cli.cmd_ticket_template(api, args())
    printed = capsys.readouterr().out
    assert "## Context\n<!-- The why. -->" in printed and "## Testing" in printed
    cli.cmd_ticket_new(api, args(template="feature"))
    started = api.created[-1]["bodyMarkdown"]
    assert (
        started.startswith("## Context\n\n- \n") and "<!--" not in started
    )  # a hint is never in a body
    capsys.readouterr()
    cli.cmd_ticket_new(api, args(body="one long block of prose"))
    assert (
        "tip:" in capsys.readouterr().err
        and api.created[-1]["bodyMarkdown"] == "one long block of prose"
    )  # a tip, never a refusal
    cli.cmd_ticket_new(api, args(body="## Context\n- the why"))
    assert capsys.readouterr().err == ""  # with a template heading: no tip
    cli.cmd_ticket_new(api, args(body="a question", kind="question"))
    assert capsys.readouterr().err == "" and json.dumps(api.created[-1])  # not for another kind


class OldServer(FakeApi):
    """A server from before CL-373: it refuses the create field `template` the way its request models do (400 validation_error, extra_forbidden)."""

    def __init__(self, cli: Any, loc: list[str], other: bool = False) -> None:
        super().__init__()
        self.cli, self.loc, self.other, self.posts = cli, loc, other, 0
        self.refuse_always = (
            False  # CL-376: even a body without `template` is refused (the retry fails)
        )

    def request(self, method: str, path: str, body: Any = None) -> Any:
        if (method, path) == ("POST", "/api/tickets"):
            self.posts += 1
            if self.refuse_always and "template" not in (body or {}):
                raise self.cli.CliError("server_error: boom", 1, None, 500)
            if "template" in (body or {}):
                kind = "string_too_short" if self.other else "extra_forbidden"
                detail = [{"loc": self.loc, "msg": "Invalid value", "type": kind}]
                raise self.cli.CliError("validation_error: Invalid request", 1, detail, 400)
        return super().request(method, path, body)


def test_ticket_new_with_a_template_works_against_an_older_server_and_says_so(capsys) -> None:
    cli = load_crewhub()
    for loc in (
        ["body", "template"],
        ["body", "<key>"],
    ):  # a server that declares `template`, and one that hides undeclared names
        api = OldServer(cli, loc)
        assert cli.cmd_ticket_new(api, args(template="feature")) == 0
        assert (
            api.posts == 2
            and "template" not in api.created[-1]
            and api.created[-1]["bodyMarkdown"].startswith("## Context")
        )
        said = capsys.readouterr().err
        assert "this server does not record the template yet (an older version)" in said
        assert said.index("retrying without the template record") < said.index(
            "the ticket was made without the template record"
        )
    for nested in (
        ["body", "labels", "template"],
        ["body", "attachmentIds", 0, "<key>"],
    ):  # CL-376: only the top-level location retries; a nested one is shown as it is
        deep = OldServer(cli, nested)
        try:
            cli.cmd_ticket_new(deep, args(template="feature"))
            raise AssertionError("a nested location must not retry")
        except cli.CliError:
            assert deep.posts == 1
    capsys.readouterr()
    still = OldServer(cli, ["body", "template"])
    still.refuse_always = (
        True  # the retry fails too: the retry is announced, "the ticket was made" never is
    )
    try:
        cli.cmd_ticket_new(still, args(template="feature"))
        raise AssertionError("a failing retry must fail")
    except cli.CliError:
        said = capsys.readouterr().err
        assert "retrying without the template record" in said and "was made" not in said
    other = OldServer(
        cli, ["body", "title"], other=True
    )  # any other 400 is shown as today: no second try
    try:
        cli.cmd_ticket_new(other, args(template="feature"))
        raise AssertionError("a different 400 must not be hidden")
    except cli.CliError:
        assert other.posts == 1
