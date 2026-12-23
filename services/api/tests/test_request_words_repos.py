"""CL-947: who changes the repository and the branch that are put live, and what the card says.

Through the real road, in memory, with the helpers of `test_request_words.py`."""

from contextlib import closing
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    delegations,
    deploy_changes,
    features,
    project_starts,
    projects,
    repo_admin,
    request_cards,
    rights,
)
from crewhub_loops.domain.repos import release_target_of
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso
from test_request_words import _call, _card, _click, _id, _whole, _world

HELPER = Principal(
    id="helper",
    kind="agent",
    display_name="helper",
    via="key",
    agent_role="lead",
    key_scope="agent",
)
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


def test_no_road_of_the_right_alone_changes_what_is_put_live() -> None:
    db, app, other = _two()
    with closing(db):
        asked.as_owner(db, rights.grant_right, agent_id="helper", project_id=None)

        def helper(function: Any, **content: Any) -> str | None:
            try:
                function(**asked.standard(function, db, HELPER, "helper", **content))
            except ApiError as no:
                return no.code
            return None

        refused = [
            helper(repo_admin.update_repo, **_patch(app, default_branch="dev")),
            helper(repo_admin.set_release_target, **_target(db, other.id)),
            helper(repo_admin.set_release_target, **_target(db, None)),
            helper(repo_admin.retire_repo, **_patch(app)),
            helper(repo_admin.unretire_repo, **_patch(app)),
            helper(projects.update_project, slug="alpha", root_folder="/tmp/x"),
            helper(projects.archive_project, slug="alpha", revision=None),
            helper(features.set_feature, slug="alpha", key="deploy", value=True, revision=0),
            helper(rights.grant_right, agent_id="worker", project_id=None),
        ]
        assert refused[:5] == ["forbidden"] * 5 and None not in refused, refused
        again = helper(repo_admin.create_repo, slug="alpha", owner="ACME", name="App")
        assert again == "exists"
        report = {"slug": "alpha", "word": "cloned", "branch": "dev", "head": "a" * 12}
        assert helper(project_starts.report, **report) == "forbidden"
        # what the right does reach leaves what is put live as it is
        assert helper(repo_admin.create_repo, slug="alpha", owner="acme", name="new") is None
        assert helper(repo_admin.update_repo, **_patch(other, default_branch="dev")) is None
        assert helper(repo_admin.update_repo, **_patch(app, position=2)) is None
        assert _live(db) == ("app", "main")


@pytest.mark.parametrize("evidence", [{}, {"anything": "else"}])
def test_an_agent_is_refused_whatever_the_check_of_the_right_answers(
    evidence: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, app, _ = _two()
    with closing(db):
        ask = _patch(app, default_branch="dev")
        monkeypatch.setattr(repo_admin, "require_human_or_project_admin", lambda *_, **__: evidence)
        with pytest.raises(ApiError) as no:
            repo_admin.update_repo(
                **asked.standard(repo_admin.update_repo, db, HELPER, "helper", **ask)
            )
        assert no.value.code == "forbidden" and _live(db) == ("app", "main")
        asked.as_owner(db, repo_admin.update_repo, **ask)
        assert _live(db) == ("app", "dev")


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


def test_the_deploy_window_says_who_changed_the_branch_and_for_whom() -> None:
    db, app, _ = _two()
    with closing(db):
        before = {"repo": "acme/app", "branch": "main", "requested_at": now_iso()}
        ask = _patch(app, default_branch="release")
        _card(db, "repos.patch", **ask)
        _click(db, "repos.patch", **ask)
        now = release_target_of(db, _id(db, "alpha"))
        assert now is not None
        change = deploy_changes.change_since(db, before, now)  # type: ignore[arg-type]
        assert change is not None
        [step] = change.steps
        assert (step.before, step.after) == ("main", "release")
        assert step.by is not None and step.on_behalf_of is not None
        assert step.by.kind == "agent" and step.on_behalf_of.id == asked.OWNER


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
