"""CL-676: "Start my assistant" takes the efforts its own form offers (xhigh, max, ultra): for the chosen program AND model what `config/models.json` lists, for a
model it does not hold the union of the program's listed efforts (the form's `effortsOf`, case for case: the shared case fixture), one list for the form
(`GET /api/models`), the server and the CLI. In memory: the argv is built, nothing is started (no claude, codex, herdr or crewhub process)."""

import importlib.util
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.desktop import AssistantSetupIn
from crewhub_loops.contracts.models import ModelOut
from crewhub_loops.domain import desktop_assistant as assistant
from crewhub_loops.domain.models import check_effort, efforts_offered, read_models
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("crewhub_cli_cl676", ROOT / "clients" / "crewhub.py")
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)
SETTINGS = Settings(config_dir=ROOT / "config", command_tool=Path("/app/bin/crewhub-sidecar"))
PLAN = {"name": "crewhub-lead", "session": "default"}
CASES = ROOT / "apps/web/src/components/settings/projects/effortsOf.cases.json"


def test_every_listed_effort_reaches_claude_and_codex_as_their_own_argument() -> None:
    """For every claude and codex model of the list and every effort it lists: the server accepts it and passes it to `crewhub setup` as `--effort <e>`; the CLI reads
    the SAME efforts for that model (its own check before a start) and starts claude with `--effort <e>` and codex with `-c model_reasoning_effort=<e>`."""
    listed = [m for m in read_models(SETTINGS.config_dir) if m.kind in ("claude", "codex")]
    cli_rows = {
        (r["kind"], r["model"]): r["efforts"] for r in cli.read_models(cli.models_file())["models"]
    }
    assert {e for m in listed for e in m.efforts} >= {
        "xhigh",
        "max",
        "ultra",
    }  # what the form offers and the server refused
    claude_settings = Path("/home/someone/.config/crewhub/claude-settings.json")
    for m in listed:
        assert cli_rows[(m.kind, m.model)] == m.efforts, m.model  # one list for both
        for effort in m.efforts:
            body = {"kind": m.kind, "model": m.model, "effort": effort, "planDigest": "0" * 64}
            assert AssistantSetupIn.model_validate(body).effort == effort  # the route's contract
            check_effort(read_models(SETTINGS.config_dir), m.kind, m.model, effort)
            setup = assistant.argv(SETTINGS, PLAN, m.kind, m.model, effort)
            at = setup.index("--effort")
            assert setup[at - 2 : at + 2] == ["--model", m.model, "--effort", effort]
            started = cli.start_arguments(m.kind, m.model, effort, claude_settings)
            if m.kind == "claude":
                assert started[:4] == ["--model", m.model, "--effort", effort]
            else:
                assert started == [
                    "-m",
                    m.model,
                    "-a",
                    "never",
                    "-s",
                    "workspace-write",
                    "-c",
                    f"model_reasoning_effort={effort}",
                    *cli.CODEX_NO_QUESTION,
                ]


def test_an_effort_outside_the_offered_list_is_refused_with_its_own_code_and_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A word outside what the form offers stays refused, 400 `effort_not_offered` with the list: `ultra` for a codex model that lists up to `max` (through the
    owner's click itself, before any lock or run); a word outside codex's union for a model the list does not hold; and `ultra` with an empty catalog (the fixed
    five). Where the form names no effort (opencode) the lane write's closed words hold, and a word that is not a word is the contract's refusal: no free word."""
    monkeypatch.setattr(assistant, "plan", lambda db: {**PLAN, "digest": "d" * 64})
    with pytest.raises(ApiError) as refused:
        assistant.start(
            SETTINGS, None, None, OWNER_ID,  # type: ignore[arg-type]
            kind="codex", model="gpt-6-luna", effort="ultra", plan_digest="d" * 64,
        )  # fmt: skip
    assert (refused.value.status, refused.value.code) == (400, "effort_not_offered")
    assert refused.value.message == "gpt-6-luna takes the effort low, medium, high, xhigh or max"
    assert refused.value.detail == {
        "field": "effort",
        "offered": ["low", "medium", "high", "xhigh", "max"],
    }
    catalog = read_models(SETTINGS.config_dir)
    check_effort(catalog, "codex", "my-own-model", "ultra")  # the union of codex's listed efforts
    for models, effort in ((catalog, "minimal"), ([], "ultra")):
        with pytest.raises(ApiError) as outside:
            check_effort(models, "codex", "my-own-model", effort)
        assert outside.value.code == "effort_not_offered", effort
    assert outside.value.detail == {
        "field": "effort",
        "offered": ["low", "medium", "high", "xhigh", "max"],
    }
    check_effort(catalog, "opencode", "opencode/big-pickle", "medium")
    with pytest.raises(ApiError) as closed:
        check_effort(catalog, "opencode", "opencode/big-pickle", "xhigh")
    assert closed.value.code == "validation_error"
    with pytest.raises(ValidationError):
        AssistantSetupIn.model_validate(
            {"kind": "codex", "model": "my-own-model", "effort": "XHIGH", "planDigest": "0" * 64}
        )


def test_the_server_takes_what_the_form_offers_case_for_case() -> None:
    """The ONE case table (`effortsOf.cases.json`, next to the web's `leadFields.ts`, whose vitest test runs `effortsOf` over it): the server's
    `efforts_offered` gives the same list (or none) in every case. If the form's rule and the server's ever differ, this test or the web's fails."""
    table = json.loads(CASES.read_text(encoding="utf-8"))
    full = [ModelOut.model_validate(m) for m in table["catalog"]]
    for case in table["cases"]:
        models = [] if case["catalog"] == "empty" else full
        assert efforts_offered(models, case["kind"], case["model"]) == case["efforts"], case["what"]
