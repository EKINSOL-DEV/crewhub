"""CL-294 piece C: `project show` prints the type and its template, `project types` lists them, and `ticket new` with no body in a project WITH a type gives one tip (never a padded body). A stub Api, nothing real."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

TYPES = [
    {
        "id": "software",
        "label": "Software",
        "explainer": "Code that ships.",
        "skills": [],
        "ticketTemplate": "development",
    }
]
TEMPLATES = [
    {
        "name": "development",
        "kinds": ["task"],
        "sections": [{"id": "context", "title": "Context", "hint": "why"}],
    }
]


class StubApi:
    def __init__(self, project_type: str | None, types: bool = True) -> None:
        self.project_type, self.types = project_type, types
        self.sent: list[tuple[str, str, Any]] = []

    def request(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
        self.sent.append((method, path, body))
        if path == "/api/project-types":
            return {"types": TYPES}
        if path == "/api/ticket-templates":
            return {"templates": TEMPLATES}
        if path == "/api/projects/alpha":
            return {
                "project": {
                    "slug": "alpha",
                    "key": "AL",
                    "name": "Alpha",
                    "revision": 1,
                    "type": self.project_type,
                    "lead": None,
                    "rootFolder": None,
                }
            }
        if method == "POST" and path == "/api/tickets":
            return {"ticket": {"key": "AL-1", "id": "t_1"}}
        raise AssertionError(f"unexpected {method} {path}")


def test_the_type_is_shown_listed_and_a_bodiless_ticket_gets_a_tip_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = importlib.util.spec_from_file_location(
        "crewhub", Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    )
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    sys.modules["crewhub"] = cli
    spec.loader.exec_module(cli)
    told: list[str] = []
    monkeypatch.setattr(cli, "err_line", told.append)
    show = SimpleNamespace(slug="alpha", check=False, json=False)
    cli.cmd_project_show(StubApi("software"), show)
    assert "type: Software (software); ticket template: development" in capsys.readouterr().out
    cli.cmd_project_show(StubApi(None), show)
    assert "type: none" in capsys.readouterr().out
    cli.cmd_project_types(StubApi(None), SimpleNamespace(json=False))
    assert "software  Software  (ticket template: development)" in capsys.readouterr().out
    new = SimpleNamespace(
        project="alpha",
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
    )
    typed = StubApi("software")
    cli.cmd_ticket_new(typed, new)
    assert (
        "bodyMarkdown" not in typed.sent[-1][2]
    )  # made as today: never padded with empty headings
    assert (
        told[-1]
        == "tip: this is a Software project: its tickets use the sections of crewhub ticket template development"
    )
    told.clear()
    cli.cmd_ticket_new(typed, SimpleNamespace(**{**vars(new), "template": "development"}))
    assert (
        typed.sent[-1][2]["bodyMarkdown"].startswith("## Context") and not told
    )  # --template stays the explicit choice
    plain = StubApi(None)
    cli.cmd_ticket_new(plain, new)
    assert "bodyMarkdown" not in plain.sent[-1][2]  # a project without a type: today
    written = StubApi("software")
    cli.cmd_ticket_new(written, SimpleNamespace(**{**vars(new), "body": "my own"}))
    assert written.sent[-1][2]["bodyMarkdown"] == "my own"  # a body given: untouched
