"""CL-947: who changes the repository and the branch that are put live, and what the card says.

Through the real road, in memory, with the helpers of `test_request_words.py`."""

from contextlib import closing
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    delegations,
    projects,
    repo_admin,
    request_cards,
)
from crewhub_loops.domain.repos import release_target_of
from crewhub_loops.domain.tx import write_tx
from test_request_words import _call, _card, _click, _id, _whole, _world

LONG = "and-this-is-safe-to-confirm-because-nothing-changes"


def _repo(db: Database, name: str, branch: str = "main") -> Any:
    return asked.as_owner(
        db, repo_admin.create_repo, slug="alpha", owner="acme", name=name, default_branch=branch
    )


def _live(db: Database) -> tuple[str, str] | None:
    repo = release_target_of(db, _id(db, "alpha"))
    return None if repo is None else (repo.name, repo.default_branch)


def _target(db: Database, repo_id: str | None) -> dict[str, Any]:
    revision = projects.get_project(db, "alpha")["revision"]
    return {"slug": "alpha", "project_revision": revision, "repo_id": repo_id}


def _two(branch: str = "main") -> tuple[Database, Any, Any]:
    """`app` is put live; `other` is in the project too."""
    db = _world()
    app, other = _repo(db, "app"), _repo(db, "other", branch)
    asked.as_owner(db, repo_admin.set_release_target, **_target(db, app.id))
    return db, repo_admin.project_repos(db, "alpha")[0][0], other


def _patch(repo: Any, **more: Any) -> dict[str, Any]:
    return {"slug": "alpha", "repo_id": repo.id, "revision": repo.revision, **more}


def _pending(db: Database) -> str | None:
    (card,) = delegations.pending_for_owner(db, asked.OWNER)
    return card["only_decline"]


def _confirm_refused(db: Database, reason: str) -> None:
    (card,) = delegations.pending_for_owner(db, asked.OWNER)
    assert card["only_decline"] == reason
    with pytest.raises(ApiError) as no, write_tx(db) as tx:
        delegations.confirm(tx, card["id"], asked.OWNER_P, asked.OWNER)
    assert (no.value.code, no.value.detail) == ("request_outdated", {"reason": reason})
    with write_tx(db) as tx:
        delegations.confirm(tx, card["id"], asked.OWNER_P, asked.OWNER, decline=True)


def test_the_card_names_the_branch_before_and_after() -> None:
    db, app, other = _two()
    with closing(db):
        ask = _patch(app, default_branch="release")
        assert _whole(db, "repos.patch", **ask) == {
            "Change": 'Change the branch that is put live, in the project "alpha".',
            "Repository": "acme/app",
            "From": "main",
            "To": "release",
            "Project name": "Alpha",
            "On": "alpha",
        }
        assert _live(db) == ("app", "main")
        _click(db, "repos.patch", **ask)
        assert _live(db) == ("app", "release")
    db, app, other = _two()
    with closing(db):
        assert _card(db, "repos.patch", **_patch(other, default_branch="dev"))["Change"] == (
            'Change the branch of a repository, in the project "alpha".'
            " Deploy does not use this repository."
        )


def test_the_card_names_the_repository_before_and_after() -> None:
    db, _, other = _two("dev")
    with closing(db):
        ask = _target(db, other.id)
        assert _whole(db, "repos.target", **ask) == {
            "Change": 'Choose the repository that is put live, in the project "alpha".',
            "From repository": "acme/app",
            "From branch": "main",
            "To repository": "acme/other",
            "To branch": "dev",
            "Project name": "Alpha",
            "On": "alpha",
        }
        _click(db, "repos.target", **ask)
        assert _live(db) == ("other", "dev")
    db, _, _ = _two()
    with closing(db):
        ask = _target(db, None)
        assert _card(db, "repos.target", **ask)["To repository"] == "none"
        _click(db, "repos.target", **ask)
        assert _live(db) is None


@pytest.mark.parametrize("when", ["before the click", "after the click"])
@pytest.mark.parametrize("action", ["repos.patch", "repos.target"])
def test_a_click_counts_only_for_what_the_card_said(action: str, when: str) -> None:
    db, app, other = _two()
    with closing(db):
        mine = action == "repos.patch"
        ask = _patch(app, default_branch="release") if mine else _target(db, other.id)
        _card(db, action, **ask)
        assert _pending(db) is None
        (card,) = delegations.pending_for_owner(db, asked.OWNER)
        if when == "after the click":
            with write_tx(db) as tx:
                delegations.confirm(tx, card["id"], asked.OWNER_P, asked.OWNER)
        moved = _patch(app if mine else other, default_branch="elsewhere")
        asked.as_owner(db, repo_admin.update_repo, **moved)
        if when == "before the click":
            _confirm_refused(db, "changed")
        else:
            with pytest.raises(ApiError) as no:
                _call(db, action, **ask)
            assert no.value.code == "request_outdated"
        assert _live(db) == ("app", "elsewhere" if mine else "main")


@pytest.mark.parametrize("action", ["repos.patch", "repos.target"])
def test_a_request_from_before_the_lines_can_only_be_declined(
    action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, app, other = _two()
    with closing(db):
        ask = {
            "repos.patch": _patch(app, default_branch="release"),
            "repos.target": _target(db, other.id),
        }[action]
        with monkeypatch.context() as old:
            old.setattr(request_cards, "lines_of_now", lambda *_: None)
            with pytest.raises(ApiError):
                _call(db, action, **ask)
        _confirm_refused(db, "no_lines")
        assert _live(db) == ("app", "main")


def test_a_long_name_is_judged_as_a_whole_and_can_be_put_live() -> None:
    """What is cut on the card can be opened there, so its length is no reason to refuse it."""
    name = "enterprise-platform-infrastructure-of-the-team"
    assert len(name) == 46
    db = _world()
    with closing(db):
        app = _repo(db, "app")
        asked.as_owner(db, repo_admin.set_release_target, **_target(db, app.id))
        long = _repo(db, name, name)
        content = _target(db, long.id)
        _card(db, "repos.target", **content)
        (card,) = delegations.pending_for_owner(db, asked.OWNER)
        full = {fact["name"]: fact.get("full") for fact in card["facts"]}
        assert (full["To repository"], full["To branch"]) == (f"acme/{name}", name)
        _click(db, "repos.target", **content)
        assert _live(db) == (name, name)
    for odd in (name.replace("a", "\u0430"), name + "\u200b"):
        db, app, _ = _two()
        with closing(db):
            _card(db, "repos.patch", **_patch(app, default_branch=odd))
            _confirm_refused(db, "unclear")


@pytest.mark.parametrize("branch", ["m\u0430in", "ma\u200bin"])
def test_a_branch_that_the_card_cannot_show_exactly_can_only_be_declined(branch: str) -> None:
    db, app, _ = _two()
    with closing(db):
        _card(db, "repos.patch", **_patch(app, default_branch=branch))
        _confirm_refused(db, "unclear")
    db, _, other = _two(branch)
    with closing(db):
        _card(db, "repos.target", **_target(db, other.id))
        _confirm_refused(db, "unclear")


def test_a_chosen_text_stands_only_on_its_own_line() -> None:
    """A sentence in every field that can be chosen: only the labelled lines change, cut."""
    cards = []
    for name, branch, title in (("app", "main", "Alpha"), (LONG, LONG, "Safe. Nothing changes.")):
        for action in ("repos.patch", "repos.target"):
            db = _world()
            with closing(db):
                repo = _repo(db, name, branch)
                if action == "repos.patch":
                    asked.as_owner(db, repo_admin.set_release_target, **_target(db, repo.id))
                    repo = repo_admin.project_repos(db, "alpha")[0][0]
                with db.write() as conn:
                    conn.execute("UPDATE projects SET name = ?, description = ?", (title, title))
                    conn.execute("UPDATE principals SET display_name = ?", (title,))
                ask = _patch(repo, default_branch=branch + "-too")
                cards.append(
                    _whole(db, action, **(ask if action == "repos.patch" else _target(db, repo.id)))
                )
    chosen = {"Repository", "From", "To", "To repository", "To branch", "Project name"}
    for plain, said in ((cards[0], cards[2]), (cards[1], cards[3])):
        assert {k for k in plain if plain[k] != said[k]} == chosen & set(plain)
        assert said.get("To", said.get("To branch")) == LONG[:40] + "..."


@pytest.mark.parametrize(
    ("action", "content"),
    [
        ("repos.patch", {"repo_id": LONG, "revision": 1, "default_branch": LONG}),
        ("repos.target", {"repo_id": LONG, "project_revision": 1}),
    ],
)
def test_a_repository_that_does_not_exist_makes_no_card(
    action: str, content: dict[str, Any]
) -> None:
    db = _world()
    with closing(db):
        with pytest.raises(ApiError) as refused:
            _call(db, action, slug="alpha", **content)
        assert refused.value.code == "not_found" and LONG[:10] not in str(refused.value)
        assert delegations.pending_for_owner(db, asked.OWNER) == []
