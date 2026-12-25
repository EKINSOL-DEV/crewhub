"""CL-854: a required check that is broken keeps refusing; any other goes on after three faults. It is
closed for every plugin (`test_plugin_vetoes_closed.py`); here the made-up plugin stands on the list."""

import time
from typing import Any

import pytest

from crewhub_loops.api.state import AppState
from crewhub_loops.domain import plugin_receipts, plugin_vetoes
from crewhub_loops.domain.plugin_permissions import AccessRequest, Change
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from test_plugin_permissions import ADMIN, MEMBER, OWNER, _switch
from test_plugin_permissions import app as app
from test_plugin_vetoes import FAULT, NO, crash, make, put_in, refused, saved, told
from test_plugin_vetoes import hang as hang
from test_plugin_vetoes import opened as opened
from test_plugin_vetoes import quick as quick

MUST = ("ticket.create",)
STILL = (
    'The plugin "Demo" has to check this change, but its check does not work now. Nothing was saved.'
    " crewhub tries it again once a minute. An admin can switch the plugin off in the project's"
    " Features."
)
AWAY = (
    'The plugin "demo" has to check this change, but it is not installed or did not start. Nothing'
    " was saved. An admin can switch it off in the project's Features."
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
    assert item.watch is not None
    item.watch._clock = lambda: now[0]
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
    app: AppState, quick: None, hang: Any
) -> None:
    now = clock(put_in(app, hang, must=MUST))
    for _ in range(3):
        refused(app)
    now[0] = 60.0
    began = time.monotonic()
    assert [refused(app) for _ in range(5)] == [STILL] * 5
    assert time.monotonic() - began < 0.05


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
    assert told(app) == [('"Demo"', "failed_required", 0)]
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


def test_a_plugin_that_is_gone_keeps_refusing_what_it_must_check(app: AppState) -> None:
    put_in(app, lambda _: True, must=MUST)
    away(app)
    assert refused(app) == AWAY
    make(app, who="ada", action="ticket.assign")  # its other check is not required
    assert told(app) == [('"demo"', "gone_required", 0)] and told(app, MEMBER) == []
    _switch(app, "features", False, 1)
    make(app)
    assert saved(app) == 2 and told(app) == []


@pytest.mark.parametrize("why", ["log", "withdrawn", "revoked", "no admin", "never allowed"])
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
    away(app)
    make(app)
    assert saved(app) == 1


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
