"""CL-968 (in memory): a start with `--model` says on stderr that the program's list does not know a name, and goes
on. The web's `modelRemark` and this one follow one table."""

import argparse
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
TABLE = json.loads(
    (ROOT / "apps/web/src/components/settings/projects/modelRemark.cases.json").read_text()
)
LIST = json.loads((ROOT / "config/models.json").read_text())["models"]


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    from test_start_proof import load_crewhub

    return load_crewhub()


def test_the_command_and_the_forms_follow_one_table(cli: ModuleType) -> None:
    for case in TABLE["cases"]:
        want = None if case["why"] is None else (case["why"], case.get("known"))
        assert cli.model_remark(case["kind"], case["model"], TABLE["catalog"]) == want, case


@pytest.mark.parametrize(
    ("kind", "model"),
    [("codex", "gpt-6.2-astra"), ("claude", "claude-opus-5-6"), ("claude", "haiku")],
)
def test_the_list_we_ship_knows_these(cli: ModuleType, kind: str, model: str) -> None:
    assert cli.model_remark(kind, model, LIST) is None


def test_the_refresh_adds_the_alias_that_claude_does_not_name(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = """
  --effort <level>  Effort level (low, medium, high)
  --model <model>   Use an alias for the latest model (e.g. 'opus' or 'sonnet'%s)
"""
    monkeypatch.setattr(cli, "_version_of", lambda path: "1")
    for named in ("", " or 'haiku'"):
        monkeypatch.setattr(cli, "_probe", lambda argv, *_, page=page % named: (0, "", page))
        rows = cli._models_claude("claude")[0]
        assert [r["model"] for r in rows] == ["opus", "sonnet", "haiku"]
        assert rows[-1] == {
            "kind": "claude",
            "model": "haiku",
            "label": "Haiku",
            "efforts": ["low", "medium", "high"],
        }


START = ["--session", "s", "--cwd", "/x", "--kind", "codex", "--model"]


@pytest.mark.parametrize(
    "command",
    [
        ["lead", "new", "web-lead", *START],
        ["agent", "start", "web-lead", *START],
        ["lead", "start", "web-lead", *START],
        ["lane", "start", "--lead", "web-lead", "--account", "1", *START],
        ["setup", *START],
    ],
    ids=["lead new", "agent start", "lead start", "lane start", "setup"],
)
@pytest.mark.parametrize(
    ("model", "said"),
    [
        ("gpt-6.2-astra", ""),
        ("GPT-6.2-astra", "knows this model as gpt-6.2-astra"),
        ("gpt-99", "this model is not in the list of Codex. An agent with this model may not"),
    ],
)
def test_a_start_says_it_and_goes_on(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    model: str,
    said: str,
) -> None:
    started: list[str] = []

    def start(spec: Any, *_: Any, **__: Any) -> tuple[str, str, dict[str, str]]:
        started.append(spec["model"] if isinstance(spec, dict) else spec.model)
        return "no_key", "stopped by the test", {}

    def start_lead(name: str, lane: dict[str, Any], **_: Any) -> tuple[str, None]:
        started.append(lane["model"])
        return "no_key", None

    def lane_start(
        spec: dict[str, Any], *_: Any, **__: Any
    ) -> tuple[str, str, dict[str, str], str]:
        return *start(spec), ""

    def setup(args: argparse.Namespace) -> list[dict[str, str]]:
        steps: list[dict[str, str]] = []
        cli._ensure_running(None, args, "web-lead", args.kind, args.model, "medium", steps, "lead")
        return steps

    monkeypatch.setattr(cli, "agent_start", start)
    monkeypatch.setattr(cli, "start_lead", start_lead)
    monkeypatch.setattr(cli, "run_setup", setup)
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda *_: None)
    monkeypatch.setattr(cli, "load_lane_config", lambda: SimpleNamespace(deadline_s=1))
    monkeypatch.setattr(cli, "LaneRealIO", lambda *_: None)
    monkeypatch.setattr(cli, "lane_module", lambda: SimpleNamespace(lane_start=lane_start))
    monkeypatch.setattr(cli, "_models_of", lambda kind: [r for r in LIST if r["kind"] == kind])
    args = cli.build_parser().parse_args([*command, model])
    args.json = False  # `lead start` has no --json of its own
    args.run(None, args)
    err = capsys.readouterr().err
    assert started == [model]
    assert err.count(said) == 1 if said else "model" not in err
