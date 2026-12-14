"""CL-582: the instance's subtitle and mark colour. `GET /api/instance/brand` is PUBLIC (the login
page shows it before sign-in; it answers the two values and nothing else, and never resolves
credentials, as `GET /api/setup/status`). `PUT` is the owner's own human session only."""

from fastapi import APIRouter

from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.instance import InstanceBrand, InstanceBrandRequest
from crewhub_loops.domain import instance_brand

MOUNT_ORDER = 30  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-582: the owner named the instance (subtitle, mark colour): the fields that changed, from/to
    "instance.brand": {"fromColour", "fromSubtitle", "toColour", "toSubtitle"},
}
BOUNDARY_EXEMPT = {  # CL-592.1: write routes the boundary does not judge, by reason
    "agent_administration": [
        # CL-582: the owner's session only (the domain refuses everyone else)
        ("PUT", "/api/instance/brand"),
    ],
}
ACCESS = {  # CL-592.1: routes this router opens to a key class (api/declare.py ACCESS_KINDS)
    "public_never_resolved": [
        # CL-582: the instance's subtitle and mark colour (the login page shows them
        # before
        # sign-in): two values, nothing else, anonymous information; the PUT is not
        # public
        ("GET", "/api/instance/brand"),
    ],
}
router = APIRouter(prefix="/api")


@router.get("/instance/brand", response_model=InstanceBrand, response_model_by_alias=True)
def get_brand(state: StateDep) -> dict[str, str]:
    return instance_brand.read(state.db)


@router.put("/instance/brand", response_model=InstanceBrand, response_model_by_alias=True)
def put_brand(
    body: InstanceBrandRequest, principal: PrincipalDep, state: StateDep
) -> dict[str, str]:
    return instance_brand.set_brand(
        state.db,
        state.bus,
        actor=principal,
        owner_user_id=state.settings.owner_user_id,
        subtitle=body.subtitle,
        mark_colour=body.mark_colour,
    )
