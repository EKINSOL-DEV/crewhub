"""CL-610.9 batch 1: POST /api/setup/lead through the REAL door (`real_door`, nothing overridden). Its own file: a fresh install whose lead is not named
yet is the `generic` config (DOOR_CONFIG), the others use the full one. No credential -> 401, a key of any class -> 403, the owner's session with an
Origin -> 201 (docs/route-access.txt: a signed-in person, session + Origin only)."""

from owner_id import OWNER_ID

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

DOOR_CONFIG = "generic"


def _classes(door):  # type: ignore[no-untyped-def]
    return {
        "lead key": door.key("boss", "lead"),
        "builder key": door.key("bld", "builder"),
        "reader key": door.key("rdr", "reader"),
        "viewer key": door.key("vwr", "viewer"),
    }


def test_setup_lead_is_a_signed_in_session_with_an_origin(real_door) -> None:  # type: ignore[no-untyped-def]
    door, origin = real_door, {"origin": real_door.origin}
    body = {"name": "first-lead", "session": "main"}
    choose = lambda c, h=origin: c.post("/api/setup/lead", json=body, headers=h)
    owner = door.session(
        OWNER_ID, "admin"
    )  # first: a fresh install has no owner yet, and a key's agent needs one
    anonymous = choose(door.anonymous())
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "unauthenticated"
    for name, client in _classes(door).items():
        refused = choose(client)
        assert refused.status_code == 403, name
        assert refused.json()["error"]["code"] == "forbidden", (
            name
        )  # a key is not a person (`require_human`)
    no_origin = choose(
        owner, {}
    )  # an Origin is MANDATORY here: CL-642 step 2's global rule answers before the handler's own `origin_forbidden`
    assert no_origin.status_code == 403
    assert no_origin.json()["error"]["code"] == "origin_required"
    done = choose(owner)
    assert done.status_code == 201
    assert done.json()["name"] == "first-lead"
