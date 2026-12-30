"""What the page of the write boundary says of the roads it does not count: they ask for the lead or
a member today already. So with the setting OFF an agent that is neither is refused on each of them,
by that road's own check. The two roads of Intake: `test_intake_rights.py`."""

from typing import Any

import pytest

from door_checks import PROJECT_LEAD, error_code, half_door
from roles_stand import roles_off
from test_boundary_list import _LEAD
from test_boundary_list import ROADS as JUDGED
from test_intake_rights import LEAD_ROADS, ROOT

SEEDED = "/api/projects/crewhub-loops"
LINK = {"label": "Door", "url": "https://door.example.com/x"}
RULE = {
    "name": "Label new tickets",
    "when": {"type": "created"},
    "actions": [{"type": "add_label", "label": "board"}],
}
TASK = {
    "name": "Look",
    "agent": "@lead",
    "instruction": "Say what moved.",
    "schedule": {"kind": "every_hours", "n": 6},
}
LINKS = "Only the owner or the project's own lead may change its links"
# The request, what it gives to the lead, and what an outsider is told.
ROADS: dict[str, tuple[str, str, Any, int, str]] = {
    "export of reports": ("POST", "/reports/export", None, 200, "Project not found"),
    "a new link": ("POST", "/links", LINK, 201, LINKS),
    "a changed link": ("PATCH", "/links/{link_id}", {"label": "Other"}, 200, LINKS),
    "a removed link": ("DELETE", "/links/{link_id}", None, 204, LINKS),
    "a proposed automation": (
        "POST",
        "/automations/proposals",
        {"automation": RULE, "reason": "Bugs"},
        201,
        "Only a lead of this project proposes automations",
    ),
    "a proposed scheduled task": (
        "POST",
        "/scheduled-tasks/proposals",
        {"task": TASK, "reason": "A check is due"},
        201,
        "Only a lead of this project proposes scheduled tasks",
    ),
}


@pytest.mark.parametrize("name", ROADS)
def test_with_the_setting_off_a_road_that_is_not_counted_refuses_an_outsider(
    real_door: Any, name: str
) -> None:
    door = real_door
    roles_off(door.db)  # while they are on, the boundary is on, wherever its own setting stands
    owner, o, _ = half_door(door, "owner", member_exists=True)
    setting = "/api/features/global/agent_write_boundary"
    seen = owner.get(setting).json()["feature"]["revision"]
    assert owner.put(setting, json={"value": "off", "revision": seen}, headers=o).status_code == 200
    lead = door.key(PROJECT_LEAD, "lead")
    link = lead.post(f"{SEEDED}/links", json=LINK, headers=o).json()["link"]["id"]
    method, path, body, success, says = ROADS[name]

    def send(who: Any) -> Any:
        return who.request(method, SEEDED + path.format(link_id=link), json=body, headers=o)

    hidden = name == "export of reports"  # as if there were no such project
    outsider = door.key("boss", "lead")  # a lead agent, but neither lead nor member here
    refused = send(outsider)
    assert (refused.status_code, error_code(refused)) == (
        (404, "not_found") if hidden else (403, "forbidden")
    )
    assert refused.json()["error"]["message"] == says
    # The very same request, so nothing else was wrong with it: a member (a link: the lead only).
    added = owner.put("/api/agents/boss/projects/crewhub-loops", headers=o)
    assert added.status_code == 200
    assert send(outsider).status_code == (403 if says == LINKS else success)
    assert send(lead).status_code == success
    assert owner.get(setting).json()["feature"]["value"] == "off"


def test_every_road_that_the_page_names_is_tried() -> None:
    here = {f"{m} /api/projects/{{slug}}{path}" for m, path, *_ in ROADS.values()}
    intake = {f"{m} {ROOT}{path}" for m, path in LEAD_ROADS}
    assert here | intake == {road for road, why in JUDGED.items() if why == _LEAD}
