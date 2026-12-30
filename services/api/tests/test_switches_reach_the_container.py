"""CL-862: a switch of the built-in plugins that compose.yaml does not pass on does nothing in a container, without a word."""

import re
from pathlib import Path
from typing import Literal, get_args, get_origin

import pytest
import yaml
from pydantic import ValidationError

from crewhub_loops.plugins import loader
from crewhub_loops.plugins.who_decides import log_switches
from crewhub_loops.settings import PLUGIN_SWITCHES, Settings

ROOT = Path(__file__).resolve().parents[3]
PASSED = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["api"]["environment"]


# Every setting with fixed choices, or yes or no, is a switch of a built-in plugin, or stands here with what it is instead. A new one
# makes the test red until somebody decides; its name says nothing. A setting of free text is not seen.
NO_SWITCH_OF_A_BUILT_IN_PLUGIN = {
    "desktop_updater": "a fact the desktop app tells the server",
    "migration_copy": "the copy of the database before a migration",
    "cookie_secure": "the cookie of a session",
    "default_theme": "the look of the pages",
    "dispatch_initial": "how a new installation starts",
    "watchdog_mode": "how far crewhub's own watchdog goes",
    "postman_auto_enter": "the client on the computer of the agents",
    "decode_watchdog": "a guard on the memory of the worker that reads pictures",
    "service_profile": "an install without Docker",
    "setup_allow_legacy": "a first setup on a database that has no user yet",
}


def is_a_choice(kind: object) -> bool:
    """Fixed choices or yes-or-no, also inside a wider type such as `... | None`."""
    return kind is bool or get_origin(kind) is Literal or any(map(is_a_choice, get_args(kind)))


def env(field: str) -> str:
    return f"CHL_{field.upper()}"


def of_the_guide() -> set[str]:
    guide = (ROOT / "docs/plugins.md").read_text()
    table = guide.split("| Setting | Default | Lets the package decide |", 1)[1].split("\n\n", 1)[0]
    return set(re.findall(r"CHL_[A-Z_]+", table))


def test_every_setting_with_fixed_choices_is_a_switch_or_has_a_reason_not_to_be() -> None:
    fixed = {f for f, i in Settings.model_fields.items() if is_a_choice(i.annotation)}
    assert is_a_choice(Literal["a"] | None) and not is_a_choice(str | None)
    explained = {*PLUGIN_SWITCHES, *NO_SWITCH_OF_A_BUILT_IN_PLUGIN}
    assert explained <= fixed
    # exactly one is left: the setting of the desktop app alone, which only a few files may name (scripts/check_owner_id.py)
    left = fixed - explained
    assert len(left) == 1 and not any(env(f) in PASSED for f in left), sorted(left)
    assert {needed[0] for needed in loader._NEEDED_BY.values()} <= set(PLUGIN_SWITCHES)


def test_the_code_the_guide_and_compose_name_the_same_switches_and_defaults() -> None:
    assert of_the_guide() == {env(f) for f in PLUGIN_SWITCHES}
    assert {f: PASSED.get(env(f)) for f in PLUGIN_SWITCHES} == {
        f: f"${{{env(f)}:-{Settings.model_fields[f].default}}}" for f in PLUGIN_SWITCHES
    }


@pytest.mark.parametrize("written", [None, ""])
def test_a_switch_that_is_empty_or_not_set_leaves_everything_as_it_is(
    written: str | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for field in PLUGIN_SWITCHES:
        name, default = re.fullmatch(r"\$\{(\w+):-(\w*)\}", PASSED[env(field)]).groups()  # type: ignore[union-attr]
        monkeypatch.setenv(name, written or default)  # `:-` takes the default for both
    got = Settings()
    assert all(getattr(got, f) == Settings.model_fields[f].default for f in PLUGIN_SWITCHES)
    with caplog.at_level("INFO"):
        log_switches(got)
        log_switches(Settings(automations_plugin="compare", watchdog_shadow="on"))
    assert [r.getMessage().split(": ")[1] for r in caplog.records] == [
        "all at their default",
        "CHL_AUTOMATIONS_PLUGIN=compare, CHL_WATCHDOG_SHADOW=on",
    ]


@pytest.mark.parametrize("field", PLUGIN_SWITCHES)
def test_a_start_that_refuses_a_switch_names_it_and_says_what_to_do(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for value in ("", "yes"):
        monkeypatch.setenv(env(field), value)
        with pytest.raises(ValidationError, match=rf"{env(field)} can only be .*take it out there"):
            Settings()
