"""CL-665: the lead roads (`desktop_lead.normalize`: `/api/leads[/plan]` here, and `/api/desktop/lead[/plan]`, the same function) and the lane model write
(`PUT /api/agents/{name}/lane/model`) take exactly what the forms offer (`models.check_effort`, the list `GET /api/models` reads): an extended effort the
list offers is taken and STORED, a model the list does not hold takes the program's union, and a word outside the list is 400 `effort_not_offered` with the
list. Through the real door (`real_door`: nothing overridden), the generic config (a fresh install; its model list is the repo's `config/models.json`)."""

from owner_id import OWNER_ID
from test_real_door_agents import _lanes
from test_real_door_users_setup import _fields, this_computer

DOOR_CONFIG = "generic"
CLAUDE = [
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
]  # what config/models.json lists for every claude model, and so their union


def _effort(door, agent):  # type: ignore[no-untyped-def]
    return door.db.query_one("SELECT desired_effort FROM agent_lanes WHERE agent_id = ?", (agent,))[
        "desired_effort"
    ]


def test_the_lead_road_takes_and_stores_an_offered_extended_effort_and_refuses_one_outside_the_list(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    door, owner = real_door, real_door.session(OWNER_ID, "admin")
    o = {"origin": door.origin}
    host_id = this_computer(door)
    fields = {**_fields(door, 0, host_id), "effort": "xhigh"}
    card = owner.post("/api/leads/plan", json=fields, headers=o)
    assert card.status_code == 200 and card.json()["problems"] == [], card.text[:160]
    made = owner.post("/api/leads", json={**fields, "planDigest": card.json()["digest"]}, headers=o)
    assert made.status_code == 201, made.text[:160]
    assert _effort(door, fields["leadName"]) == "xhigh"  # stored as the form offered it
    unlisted = owner.post(
        "/api/leads/plan",
        json={**_fields(door, 1, host_id), "model": "my-own-claude", "effort": "max"},
        headers=o,
    )
    assert unlisted.status_code == 200, unlisted.text[
        :160
    ]  # a model the list does not hold: the union
    refused = owner.post(
        "/api/leads/plan", json={**_fields(door, 2, host_id), "effort": "ultra"}, headers=o
    )
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "effort_not_offered"
    assert refused.json()["error"]["detail"] == {"field": "effort", "offered": CLAUDE}


def test_the_lane_model_write_takes_and_stores_an_offered_extended_effort_and_refuses_one_outside_the_list(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    door, owner = real_door, real_door.session(OWNER_ID, "admin")
    o = {"origin": door.origin}
    (state,) = _lanes(door, owner, o, 1)

    def put(model, effort):  # type: ignore[no-untyped-def]
        body = {"model": model, "effort": effort, "revision": state["lane"]}
        put = owner.put(f"/api/agents/{state['name']}/lane/model", json=body, headers=o)
        state["lane"] = put.json().get("revision", state["lane"])
        return put

    taken = put("sonnet", "xhigh")
    assert taken.status_code == 200 and taken.json()["outcome"] == "changed", taken.text[:160]
    assert _effort(door, state["name"]) == "xhigh"
    assert (
        put("my-own-claude", "max").status_code == 200
    )  # a model the list does not hold: the union
    refused = put("sonnet", "ultra")
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "effort_not_offered"
    assert refused.json()["error"]["detail"] == {"field": "effort", "offered": CLAUDE}
    assert _effort(door, state["name"]) == "max"  # the refusal wrote nothing
