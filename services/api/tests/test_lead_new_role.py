"""CL-605 (in memory, no process): `crewhub lead new --role KEY`: every flag the person gives wins, and the role fills every flag not given (its effort too when --model is given). Refused, in one
sentence that ends with the way out and before anything is asked or made: an empty or blank --role, an unknown role, a role without the asked program, a role that starts no program, a role
with two programs and no --kind, a role's effort the given model does not take (the sentence names --effort; never a quiet medium), and a profiles read the server refused (another key than
the crewhub lead's admin key)."""

import argparse
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    from test_start_proof import load_crewhub

    return load_crewhub()


PROFILES: list[dict[str, Any]] = [
    {"key": "domain-leads", "kind": "claude", "model": "opus", "effort": "xhigh"},
    {"key": "analyst", "kind": "claude", "model": "sonnet", "effort": "medium"},
    {"key": "analyst", "kind": "codex", "model": "gpt-6-sol", "effort": "high"},
    {"key": "product", "kind": None, "model": "none", "effort": None},
]
MODELS: list[dict[str, Any]] = [  # what config/models.json lists (a help, never a whitelist)
    {"kind": "claude", "model": "opus", "efforts": ["low", "medium", "high", "xhigh"]},
    {"kind": "claude", "model": "tiny", "efforts": ["low", "medium"]},
]


def args(role: str, **given: str) -> argparse.Namespace:
    return argparse.Namespace(
        role=role, kind=given.get("kind"), model=given.get("model"), effort=given.get("effort")
    )


def filled(cli: ModuleType, a: argparse.Namespace) -> tuple[str, str, str | None]:
    cli.apply_role(a, PROFILES, MODELS)
    return a.kind, a.model, a.effort


def refused(cli: ModuleType, a: argparse.Namespace) -> str:
    before = vars(a).copy()
    with pytest.raises(cli.CliError) as caught:
        cli.apply_role(a, PROFILES, MODELS)
    assert caught.value.code == cli.EXIT_USAGE
    assert vars(a) == before, "a refusal leaves the flags as they were given"
    return str(caught.value)


def test_given_flags_win_the_role_fills_the_rest_and_a_role_that_does_not_fit_stops_with_the_way_out(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert filled(cli, args("domain-leads")) == ("claude", "opus", "xhigh")
    assert filled(cli, args("analyst", kind="codex")) == ("codex", "gpt-6-sol", "high")
    # --model given: the role's effort still fills --effort (Sol P1 1), when the model takes it,
    # and also for a model the list does not hold (passed as it is)
    assert filled(cli, args("domain-leads", model="opus")) == ("claude", "opus", "xhigh")
    assert filled(cli, args("domain-leads", model="unlisted-1")) == (
        "claude",
        "unlisted-1",
        "xhigh",
    )
    assert filled(cli, args("domain-leads", effort="low")) == ("claude", "opus", "low")

    way_out = "start the lead with --kind and --model <model id> (and --effort) instead"
    assert refused(cli, args("builders")) == (
        f"no role builders: the roles are analyst, domain-leads, product (Settings > Agents > Roles): {way_out}"
    )
    assert refused(cli, args("domain-leads", kind="codex")) == (
        f"the role domain-leads has no codex variant: it has claude: {way_out}"
    )
    assert refused(cli, args("product")) == f"the role product starts no program (none): {way_out}"
    assert refused(cli, args("analyst")) == (
        "the role analyst has claude, codex: pass --kind to choose one, or start the lead with --model <model id> (and --effort) instead"
    )
    assert refused(cli, args("Bad Key")).endswith(way_out)
    # Sol round 2 + the coordinator: a GIVEN flag that is empty or blank (an unset shell variable) is refused naming it, never filled
    for flag, given in (
        ("--model", {"model": ""}),
        ("--effort", {"effort": "  "}),
        ("--kind", {"kind": ""}),
    ):
        assert refused(cli, args("domain-leads", **given)).startswith(f"{flag} is given but empty")
    # the coordinator: a role's effort the given model does not take names --effort (never a quiet medium)
    assert refused(cli, args("domain-leads", model="tiny")) == (
        "the role domain-leads's effort xhigh does not fit tiny: tiny takes --effort low, medium; pass --effort with one of those"
    )

    # an empty or blank --role (Sol P1 3) and a refused read (R3) stop before anything is read or made
    def must_not_run(*_: object) -> None:
        raise AssertionError("nothing is read or made after a refused --role")

    monkeypatch.setattr(cli, "lead_checkout_plan", must_not_run)
    monkeypatch.setattr(cli, "read_role_profiles", must_not_run)
    for blank in ("", "  "):
        with pytest.raises(cli.CliError) as caught:
            cli.cmd_lead_new(
                None,
                argparse.Namespace(name="boing", role=blank, kind=None, model=None, effort=None),
            )
        assert caught.value.code == cli.EXIT_USAGE and "--model <model id>" in str(caught.value)
    with pytest.raises(
        cli.CliError
    ) as caught:  # an empty --model with a good role: refused before any read
        cli.cmd_lead_new(
            None,
            argparse.Namespace(name="boing", role="domain-leads", kind=None, model="", effort=None),
        )
    assert caught.value.code == cli.EXIT_USAGE and str(caught.value).startswith(
        "--model is given but empty"
    )

    def server_refuses(*_: object) -> None:
        raise cli.Answer("not_your_team", "Only the owner or crewhub lead may do this")

    monkeypatch.undo()
    monkeypatch.setattr(cli, "admin_name", lambda: "boing")
    monkeypatch.setattr(cli, "AdminApi", lambda name: object())
    monkeypatch.setattr(cli, "admin_request", server_refuses)
    with pytest.raises(cli.CliError) as caught:
        cli.read_role_profiles()
    assert caught.value.code == cli.EXIT_USAGE
    assert "refused (Only the owner or crewhub lead may do this)" in str(caught.value)
    assert "--model <model id>" in str(caught.value)
