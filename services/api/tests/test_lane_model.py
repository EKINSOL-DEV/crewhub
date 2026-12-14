"""CL-604 (in memory, no app): the model and the effort of a claude lane change through `set_lane_model`, the road of the account. Refused: a key that is no operator (the crewhub lead's, another team's, one
whose row lost the flag), a model that fails the start road's shape check, an effort the lane does not take, a codex lane; each writes nothing. The owner's change is one `lanes.model` audit row with the
before and after and a lane revision + 1, touches nothing else of the lane, and asking for the same values writes nothing."""

from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import agents
from crewhub_loops.domain.models import read_models
from owner_id import OWNER_ID
from test_lane_account import OTHER_TEAM, OWNER, STALE, world

ROOT = Path(__file__).resolve().parents[3]


def lane(db: object, name: str = "loop-lead") -> dict[str, object]:
    return dict(db.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,)))  # type: ignore[attr-defined]


def test_the_owner_changes_only_the_model_and_the_effort_and_every_refusal_writes_nothing() -> None:
    db = world()
    before = lane(db)

    def put(actor: object, model: str, effort: str, name: str = "loop-lead") -> dict[str, object]:
        return agents.set_lane_model(
            db, None, actor=actor, name=name, model=model, effort=effort, owner_user_id=OWNER_ID,
            models=read_models(ROOT / "config"),  # CL-665: the repo's model list
        )  # fmt: skip

    def refused(actor: object, model: str, effort: str, name: str = "loop-lead") -> ApiError:
        with pytest.raises(ApiError) as caught:
            put(actor, model, effort, name)
        return caught.value

    assert refused(OTHER_TEAM, "claude-fable-5-1", "high").code == "not_your_team"
    assert refused(STALE, "claude-fable-5-1", "high").code == "not_your_team"
    assert refused(OWNER, "not a model!", "high").status == 400
    assert refused(OWNER, "claude-fable-5-1", "ultra").status == 400
    assert refused(OWNER, "claude-fable-5-1", "high", "press-lead").status == 409  # a codex lane
    assert lane(db) == before and lane(db, "press-lead")["desired_model"] is None
    done = put(OWNER, "claude-fable-5-1", "high")
    after = lane(db)
    assert done["outcome"] == "changed" and done["revision"] == int(str(before["revision"])) + 1
    assert (after["desired_model"], after["desired_effort"]) == ("claude-fable-5-1", "high")
    assert {
        k: v for k, v in after.items() if k not in ("desired_model", "desired_effort", "revision")
    } == {
        k: v for k, v in before.items() if k not in ("desired_model", "desired_effort", "revision")
    }, "nothing else of the lane moved"
    audits = db.query("SELECT actor_id, evidence FROM audit_entries WHERE action = 'lanes.model'")
    assert len(audits) == 1 and audits[0]["actor_id"] == OWNER_ID
    assert (
        '"to":"claude-fable-5-1"' in audits[0]["evidence"]
        and '"toEffort":"high"' in audits[0]["evidence"]
    )
    assert put(OWNER, "claude-fable-5-1", "high")["outcome"] == "unchanged"
    assert len(db.query("SELECT 1 FROM audit_entries WHERE action = 'lanes.model'")) == 1
