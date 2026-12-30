"""CL-958: the list of all requests says for each which project it is about and since when."""

from contextlib import closing

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.domain import delegations
from crewhub_loops.domain.request_cards import ALL_PROJECTS, WORDS
from test_request_cards import Cards
from test_requests_together import Asked, _request, _world

ABOUT_NONE = {"agents.create", "agents.patch", "rights.list"}


@pytest.mark.parametrize("action", sorted(WORDS))
def test_every_kind_of_request_names_its_project(action: str) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        Cards(db, action).ask(content)
        (card,) = delegations.pending_for_owner(db, asked.OWNER)
        if action in ABOUT_NONE:
            assert card["project"] is None
        elif action.startswith("labels."):  # the recipe makes a label of all projects
            assert card["project"] == ALL_PROJECTS
        else:
            assert card["project"] == content.get("slug", "alpha")
        sent = db.query_one(
            "SELECT created_at FROM dm_messages WHERE id = ?", (card["message_id"],)
        )
        assert sent is not None and card["message_at"] == sent["created_at"]


def test_a_label_and_a_right_of_one_project_and_of_all() -> None:
    with closing(_world()) as db:
        for what in ("label alpha", "right second beta", "right second *"):
            Asked(db, _request(db, what), click=what != "label alpha")
        assert [c["project"] for c in delegations.pending_for_owner(db, asked.OWNER)] == ["alpha"]
        done = delegations.confirmed_for_owner(db, asked.OWNER)
        assert [c["project"] for c in done] == ["beta", ALL_PROJECTS]
