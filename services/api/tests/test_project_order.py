"""Reordering must accept all active projects even when there are more than 200."""

from contextlib import closing

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.projects import ReorderProjectsRequest
from crewhub_loops.domain.projects import list_projects, order_revision, reorder_projects
from test_park_kept_every_writer import world


def test_a_large_project_order_requires_the_complete_current_list_and_an_admin() -> None:
    db, _ = world()
    with closing(db):
        with db.write() as conn:
            conn.executemany(
                "INSERT INTO projects (id, slug, key, name, lead_id, sort, created_at, updated_at)"
                " SELECT ?, ?, ?, name, lead_id, ?, created_at, updated_at FROM projects WHERE slug = 'demo'",
                [(f"pr_{i}", f"project-{i}", f"T{i}", i + 2) for i in range(200)],
            )
        original = [row["slug"] for row in list_projects(db)]
        assert len(original) == 201
        request = ReorderProjectsRequest.model_validate(
            {"orderRevision": order_revision(db), "slugs": original[::-1]}
        )
        with pytest.raises(ApiError) as forbidden:
            reorder_projects(
                db, None, actor_id="lead", revision=request.order_revision, slugs=request.slugs
            )
        assert forbidden.value.code == "forbidden"
        for invalid in (original[:-1], [*original, original[0]], [*original[1:], original[-1]]):
            with pytest.raises(ApiError) as missing:
                reorder_projects(
                    db, None, actor_id="nick", revision=request.order_revision, slugs=invalid
                )
            assert missing.value.code == "validation_error"
        assert [row["slug"] for row in list_projects(db)] == original
        assert (
            reorder_projects(
                db, None, actor_id="nick", revision=request.order_revision, slugs=request.slugs
            )
            == request.order_revision + 1
        )
        with pytest.raises(ApiError) as stale:
            reorder_projects(
                db, None, actor_id="nick", revision=request.order_revision, slugs=original
            )
        assert stale.value.code == "version_conflict"
        assert [row["slug"] for row in list_projects(db)] == request.slugs


@pytest.mark.parametrize("slugs", [[], ["project", "x" * 65], ["Not a slug"]])
def test_the_order_still_needs_nonempty_valid_slugs(slugs: list[str]) -> None:
    with pytest.raises(ValidationError):
        ReorderProjectsRequest.model_validate({"orderRevision": 1, "slugs": slugs})
