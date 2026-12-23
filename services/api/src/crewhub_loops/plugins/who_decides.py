"""CL-862: who really decides for each built-in feature now. Read from what the start made of the
settings, not from the settings: a setting that never reached the server, or a package that did not
start, shows here."""

import logging
from collections.abc import Mapping
from contextlib import suppress
from typing import Literal

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automation_decider, lifecycle, plugin_answers
from crewhub_loops.domain.beside import Beside
from crewhub_loops.domain.builtin_plugins import Builtin, places
from crewhub_loops.settings import PLUGIN_SWITCHES, Settings

log = logging.getLogger(__name__)

# `server`: core alone. `compare`: core, and the package is asked beside it. `not_compared`: that
# was asked for, and the package cannot be asked. `plugin`: the package.
# `paused`: the package should decide and cannot be asked, or was too late too often (`in_time.py`),
# so new work waits. `removed`: an admin
# took it out, and the feature does nothing
By = Literal["server", "compare", "not_compared", "plugin", "slow", "too_late", "paused", "removed"]


def log_switches(settings: Settings) -> None:
    """One line at every start: the switches that are not at their default. An old value in an env
    file that began to work with an update shows here."""
    changed = [
        f"CHL_{name.upper()}={getattr(settings, name)}"
        for name in PLUGIN_SWITCHES
        if getattr(settings, name) != Settings.model_fields[name].default
    ]
    log.info("switches of the built-in plugins: %s", ", ".join(changed) or "all at their default")


def last_lines(services: Mapping[str, object], db: Database) -> None:
    """The last act of a stop: what became of the comparisons. A start without these lines before it
    ended badly, and its days do not count. Waits for nothing and never raises."""
    with suppress(Exception):
        judges = [lifecycle.of(db, feature) for feature in lifecycle.FEATURES]
        for judge in (automation_decider.of(db), services.get("scheduled_decider"), *judges):
            queue = getattr(judge, "beside", None)
            if isinstance(queue, Beside) and (not getattr(judge, "decides", True) or queue.used):
                queue.close()


def _by(decides: bool, there: bool) -> By:
    if decides:
        return "plugin" if there else "paused"
    return "compare" if there else "not_compared"


def who_decides(
    services: Mapping[str, object], db: Database, builtins: Mapping[str, Builtin]
) -> dict[str, By]:
    """`builtins`: what became of each built-in package (`builtin_plugins.builtins`)."""
    rules = automation_decider.of(db)
    slots = services.get("scheduled_decider")
    out: dict[str, By] = {
        "automations": "server" if rules is None else _by(rules.decides, rules.available),
        "scheduled-tasks": "server"
        if slots is None
        else _by(bool(getattr(slots, "decides", False)), not getattr(slots, "unavailable", True)),
    }
    for feature in lifecycle.FEATURES:
        judge = lifecycle.of(db, feature)
        out[feature] = "server" if judge is None else _by(judge.decides, not judge.blocked)
    for package, comparison in (
        (plugin_answers.NUDGES, "watchdog_shadow"),
        (plugin_answers.REPORTS, "report_input"),
    ):
        found = builtins.get(package)
        there = found is not None and found.state == "ok" and not plugin_answers.shut(package)
        decides = plugin_answers.decides(package)
        # one that was put back works again at once; its package comes at the next start
        if found is not None and found.state == "removed" and found.pending != "restore":
            out[package] = "removed"
        elif decides or services.get(comparison) is not None:
            slow = decides and there and plugin_answers.slow(package)
            out[package] = "slow" if slow else _by(decides, there)
        else:
            out[package] = "server"
    for name, by in out.items():
        asked = places(services, db, name)
        if by == "paused" and asked and asked[0].shut:  # it is there: `try_again` can undo this
            found = builtins.get(name)
            out[name] = "too_late" if found is not None and found.state == "ok" else by
    return out
