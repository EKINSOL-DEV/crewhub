"""Milestone progress counts (CL-37 M2c): every milestone of a project in one query, and one
milestone's counts with its breakdowns by assignee and by label. Reads for every principal; the
project's `milestones` feature must be on (409 `feature_off`)."""

from typing import Annotated

from fastapi import APIRouter, Query

from crewhub_loops.api.serializers import Lookup, label_out
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import PrincipalDep
from crewhub_loops.contracts.milestones import (
    AssigneeCounts,
    LabelCounts,
    MilestoneProgressResponse,
    MilestonesProgressResponse,
)
from crewhub_loops.domain import milestone_progress as service

MOUNT_ORDER = 380  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")


@router.get("/projects/{slug}/milestones/progress")
def project_progress(
    slug: str,
    _: PrincipalDep,
    state: StateDep,
    archived: Annotated[int, Query(ge=0, le=1)] = 0,
) -> MilestonesProgressResponse:
    """The counts of every unarchived milestone (or, with `archived=1`, of the archived ones), by
    id."""
    return MilestonesProgressResponse(
        progress=service.progress_of_project(state.db, slug, archived=bool(archived))
    )


@router.get("/milestones/{ref}/progress")
def milestone_progress(ref: str, _: PrincipalDep, state: StateDep) -> MilestoneProgressResponse:
    _milestone, counts, people, labels, _names = service.progress_of_milestone(state.db, ref)
    lookup = Lookup(state.db)
    wanted = [who for who, _c in labels if who is not None]
    rows = (
        state.db.query(
            f"SELECT * FROM labels WHERE id IN ({', '.join('?' for _ in wanted)})",  # noqa: S608
            tuple(wanted),
        )
        if wanted
        else []
    )
    label_rows = {str(r["id"]): r for r in rows}
    return MilestoneProgressResponse(
        counts=counts,
        by_assignee=[
            AssigneeCounts(**c.model_dump(), assignee=lookup.principal(who)) for who, c in people
        ],
        by_label=[
            LabelCounts(**c.model_dump(), label=None if who is None else label_out(label_rows[who]))
            for who, c in labels
        ],
    )
