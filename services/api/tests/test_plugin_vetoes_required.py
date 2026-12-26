"""CL-854: a required check that is broken keeps refusing; any other goes on after three faults. It is
closed for every plugin (`test_plugin_vetoes_closed.py`); here the made-up plugin stands on the list."""

from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import feature_catalogue
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import plugin_receipts, plugin_reviews, plugin_vetoes, role_asks
from crewhub_loops.domain.plugin_permissions import AccessRequest, Change
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.settings import Settings
from test_plugin_permissions import ADMIN, MEMBER, OWNER, _switch
from test_plugin_permissions import app as app
from test_plugin_vetoes import FAULT, NO, Ticks, crash, make, manifest, put_in, refused, saved, told
from test_plugin_vetoes import hang as hang
from test_plugin_vetoes import opened as opened
from test_plugin_vetoes import quick as quick
from test_plugin_vetoes import ticks as ticks

MUST = ("ticket.create",)
STILL = (
    'The plugin "Demo" has to check this change, but its check does not work now. Nothing was saved.'
    " crewhub tries it again with the next change, at most once a minute. An admin can switch the"
    " plugin off in the project's Features."
)
AWAY = (
    'The plugin "demo" has to check this change, but it is not installed or did not start. Nothing'
    " was saved. An admin can switch it off in the project's Features."
)
MISSING = (
    'The plugin "Demo" has to check this change, but the installed version does not have that check.'
    " Nothing was saved. An admin can switch it off in the project's Features."
)


class Broken:
    """A check that works, or not, and counts how often it was asked."""

    def __init__(self) -> None:
        self.asked, self.how = 0, crash

    def __call__(self, change: Change) -> Any:
        self.asked += 1
        return self.how(change)


def clock(item: Installed) -> list[float]:
    now = [0.0]
    assert item.watch is not None and item.required_watch is not None
    item.watch._clock = item.required_watch._clock = lambda: now[0]
    return now


def test_a_required_check_that_is_broken_keeps_refusing_without_waiting(app: AppState) -> None:
    check = Broken()
    now = clock(put_in(app, check, must=MUST))
    assert [refused(app) for _ in range(3)] == [FAULT] * 3
    now[0] = 59.0
    assert [refused(app) for _ in range(3)] == [STILL] * 3
    assert check.asked == 3  # it is not asked, so nobody waits for it
    assert told(app) == [('"Demo"', "failed_required", 0)] and told(app, MEMBER) == []
    make(app, action="ticket.edit_text")  # what it does not check goes on


def test_a_broken_check_is_tried_once_a_minute_and_comes_back_by_itself(app: AppState) -> None:
    check = Broken()
    now = clock(put_in(app, check, must=MUST))
    for _ in range(3):
        refused(app)
    now[0] = 60.0
    assert [refused(app), refused(app)] == [STILL] * 2
    assert check.asked == 4  # one of the two tried it
    check.how = lambda _: False
    now[0] = 119.0
    assert refused(app) == STILL
    now[0] = 120.0
    assert refused(app) == NO  # a no is an answer too
    assert told(app) == []
    check.how = lambda _: True
    make(app)
    check.how = crash
    assert [refused(app) for _ in range(4)] == [FAULT] * 3 + [STILL]  # the count began at zero


def test_a_required_check_that_hangs_costs_no_second_write_its_time(
    app: AppState, quick: None, ticks: Ticks, hang: Any
) -> None:
    now = clock(put_in(app, hang, must=MUST))
    for _ in range(3):
        refused(app)
    now[0] = 60.0
    assert [refused(app) for _ in range(5)] == [STILL] * 5
    assert ticks.now == plugin_vetoes.LIMIT_S  # only the first one waited


def test_each_kind_counts_its_own_faults(app: AppState) -> None:
    """A broken check that is not required never stops the work, and opens no required one."""
    broken = {"ticket.assign"}

    def check(change: Change) -> Any:
        return crash(change) if change.action in broken else True

    now = clock(put_in(app, check, must=MUST))
    assert [refused(app, who="ada", action="ticket.assign") for _ in range(3)] == [FAULT] * 3
    make(app, who="ada", action="ticket.assign")  # it goes on without it
    make(app)  # and the required one is still asked
    assert told(app) == [('"Demo"', "failed", 0)]
    broken.add("ticket.create")
    assert [refused(app) for _ in range(4)] == [FAULT] * 3 + [STILL]
    assert told(app) == [
        ('"Demo"', "failed_required", 0),
        ('"Demo"', "failed", 0),
    ]
    broken.clear()
    now[0] = 60.0
    make(app)
    broken.add("ticket.assign")
    make(app, who="ada", action="ticket.assign")  # that one waits for an admin, as before


def test_an_admin_ends_it_by_switching_the_plugin_off(app: AppState) -> None:
    put_in(app, crash, must=MUST)
    for _ in range(3):
        refused(app)
    assert refused(app) == STILL
    _switch(app, "features", False, 1)
    make(app)
    assert told(app) == []  # nothing is refused any more
    _switch(app, "plugins", True, 2)
    assert refused(app) == FAULT  # asked again, and the count began at zero


def away(app: AppState) -> None:
    app.services["plugins"] = PluginRegistry()
    plugin_vetoes.install(app, app.services["plugins"])


def row_in_features(app: AppState) -> str | None:
    rows = feature_catalogue.get_project_catalogue("alpha", app, ADMIN).entries
    return next(row.reason for row in rows if row.id == "demo")


def test_a_plugin_that_is_gone_keeps_refusing_what_it_must_check(app: AppState) -> None:
    put_in(app, lambda _: True, must=MUST)
    away(app)
    assert refused(app) == AWAY
    make(app, who="ada", action="ticket.assign")  # its other check is not required
    lines = [('"demo"', "gone_required", 0), ('"demo"', "gone", 0)]
    assert told(app) == lines and told(app, MEMBER) == []
    assert row_in_features(app) == "plugin_gone_required"  # not: "so it does nothing"
    _switch(app, "features", False, 1)
    make(app)
    assert saved(app) == 2 and told(app) == []


@pytest.mark.parametrize(
    "why", ["log", "withdrawn", "revoked", "no admin", "another owner", "never allowed"]
)
def test_a_plugin_that_is_gone_refuses_nothing_without_every_yes(app: AppState, why: str) -> None:
    item = put_in(app, lambda _: True, must=MUST, allowed=why != "never allowed")
    current = item.current_review()
    assert current is not None
    asked = AccessRequest.declared("pr_1", current)
    if why in ("withdrawn", "revoked"):
        who, decision = {"withdrawn": (OWNER, "withdraw"), "revoked": (ADMIN, "revoke")}[why]
        plugin_receipts.record(app, who, asked, decision=decision, expected_revision=2)  # type: ignore[arg-type]
    elif why in ("log", "no admin"):
        sql = {
            "log": "UPDATE global_features SET value = '\"log\"'",
            "no admin": "UPDATE users SET role = 'member' WHERE principal_id = 'kim'",
        }[why]
        with app.db.write() as conn:
            conn.execute(sql)
    elif why == "another owner":  # the person who said yes is the owner no longer
        app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    away(app)
    make(app)
    assert saved(app) == 1 and row_in_features(app) == "plugin_gone"


@pytest.mark.parametrize("whose", ["approval", "consent"])
def test_a_plugin_that_is_gone_refuses_only_what_both_said_yes_to(
    app: AppState, monkeypatch: pytest.MonkeyPatch, whose: str
) -> None:
    """One of the two read a manifest in which this check was not required."""
    put_in(app, lambda _: True, must=MUST)
    away(app)
    assert refused(app) == AWAY
    kept = plugin_receipts.read(app.db, "pr_1", "demo", "stable")
    said = getattr(kept, whose)
    ordinary = replace(said, plugin=ReviewedManifest.of(manifest()))
    monkeypatch.setattr(plugin_receipts, "read", lambda *_: replace(kept, **{whose: ordinary}))
    make(app)
    assert told(app) == [('"demo"', "gone", 0)]


def test_two_checks_of_one_change_stand_still_apart(app: AppState) -> None:
    must, beside = Broken(), Broken()
    must.how = lambda _: True
    now = clock(put_in(app, must, must=MUST, beside=beside))
    assert [refused(app) for _ in range(3)] == [FAULT] * 3
    make(app)  # the ordinary one is not asked any more
    assert (must.asked, beside.asked) == (4, 3)
    must.how = crash
    for _ in range(3):
        refused(app)
    now[0], must.how = 60.0, lambda _: True
    make(app)  # tried again: only the required one
    assert beside.asked == 3


def faults(item: Installed) -> tuple[int, int]:
    """Of the required checks, and of the others."""
    assert item.watch is not None and item.required_watch is not None
    return len(item.required_watch._faults), len(item.watch._faults)


ORDINARY: dict[str, Any] = {"who": "ada", "action": "ticket.assign"}


@pytest.mark.parametrize("hangs", ["ticket.assign", "ticket.create"])
def test_a_check_that_hangs_takes_nothing_from_the_other_kind(
    app: AppState, quick: None, hang: Any, hangs: str
) -> None:
    item = put_in(app, lambda c: hang(c) if c.action == hangs else True, must=MUST)
    now = clock(item)
    broken, healthy = (ORDINARY, {}) if hangs == "ticket.assign" else ({}, ORDINARY)
    for _ in range(3):
        assert refused(app, **broken) == FAULT
        make(app, **healthy)  # at once, while the other one still hangs
    now[0] = 61.0
    make(app, **healthy)
    _switch(app, "plugins", False, 1)
    _switch(app, "plugins", True, 2)
    refused(app, **broken)
    make(app, **healthy)
    assert faults(item) == ((0, 1) if hangs == "ticket.assign" else (1, 0))


@pytest.mark.parametrize("asks", ["ticket.create", "ticket.assign"])
def test_the_time_of_one_kind_costs_the_other_none_in_the_same_write(
    app: AppState, quick: None, ticks: Ticks, asks: str
) -> None:
    """The other kind used up its whole time and took the longest."""
    late = [False]
    item = put_in(app, lambda _: ticks.spend(0.02 if late[0] else 0), must=MUST)
    assert item.watch is not None and item.required_watch is not None
    other = item.watch if asks == "ticket.create" else item.required_watch
    for late[0] in (False, True):
        with write_tx(app.db, app.bus) as tx:
            tx.checks_ran[other] = 9.0
            if asks == "ticket.create":
                tx.checks_waited = plugin_vetoes.LIMIT_S
            else:
                tx.required_checks_waited = plugin_vetoes.LIMIT_S
            if not late[0]:
                role_asks.ask(tx, "ada", asks, "pr_1")
                continue
            with pytest.raises(ApiError, match="gave no usable answer"):
                role_asks.ask(tx, "ada", asks, "pr_1")
    assert faults(item) == ((1, 0) if asks == "ticket.create" else (0, 1))


def without(app: AppState, name: str) -> None:
    """The version that runs declares this check and does not register it."""
    item = app.services["plugins"].get("demo")
    policy = item.permission_policy
    kept = {key: check for key, check in policy.checks.items() if key[1] != name}
    assert len(kept) == len(policy.checks) - 1
    item.permission_policy = replace(policy, checks=kept)


def test_a_required_check_that_the_running_version_does_not_have_refuses(app: AppState) -> None:
    put_in(app, lambda _: True, must=MUST, beside=lambda _: False)
    without(app, "freeze")
    assert refused(app) == MISSING
    assert told(app) == [('"Demo"', "missing_required", 0)] and told(app, MEMBER) == []
    _switch(app, "features", False, 1)
    make(app)
    assert told(app) == []


def test_a_check_that_is_not_there_and_not_required_is_not_asked(app: AppState) -> None:
    check = Broken()
    put_in(app, check, must=MUST, beside=crash)
    without(app, "beside")
    check.how = lambda _: True
    make(app)
    assert check.asked == 1 and told(app) == []  # the required one is still asked
    assert [r.state for r in plugin_reviews.list_reviews(app, ADMIN, "alpha")] == ["unavailable"]
    _switch(app, "plugins", False, 1)
    with pytest.raises(ApiError, match="is missing a check"):
        _switch(app, "plugins", True, 2)


@pytest.mark.parametrize("why", ["never allowed", "another owner"])
def test_a_missing_check_refuses_nothing_without_the_yes_of_the_owner(
    app: AppState, why: str
) -> None:
    put_in(app, lambda _: True, must=MUST, allowed=why != "never allowed")
    without(app, "freeze")
    if why == "another owner":
        app.settings = Settings.model_construct(owner_user_id=ADMIN.id)
    make(app)
    assert told(app) == []
