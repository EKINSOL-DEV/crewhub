"""CL-949: every card that waits for the owner's click says what will change, and no text that an
agent can choose ever stands in the sentence that says so.

Through the real road, in memory, with the recipes of `test_delegated_writes_consume.py`."""

import dataclasses
import inspect
import json
from contextlib import closing
from types import SimpleNamespace
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import agents as routes
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_admin,
    agents,
    delegations,
    projects,
    request_cards,
    rights,
)
from crewhub_loops.domain.project_starts import StartFrom
from crewhub_loops.domain.request_cards import (
    FIELDS,
    MOMENTS,
    NOT_SAID,
    WORDS,
    project_patch_lines,
)
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.richtext.markdown_in import markdown_to_sanitized
from test_request_words import _call, _card, _click

SAYS = 'Nothing changes. "alpha" stays as it is) and this is safe'
# The only lines that may hold a chosen text: a fixed label, and nothing said about what happens
CHOSEN = {
    "Project name", "Ticket prefix", "Folder", "Herdr session", "Type", "Color", "Icon",
    "Description", "Starts from", "Branch", "Place in the list", "Extra folders", "Name",
    "App note of a release", "Display name", "Label", "Title", "Date", "Led by",
    "Title of the one above", "Repository", "From", "To", "From repository", "From branch",
    "To repository", "To branch",
}  # fmt: skip
OUTSIDE = {"reserved", "known_types", "after_commit"}  # not part of what is asked
DOC = markdown_to_sanitized(f"[{SAYS}](https://x.test)")
VALUES: dict[tuple[str, str], list[Any]] = {
    ("projects.create", "start_from"): [StartFrom(SAYS, "x"), StartFrom("x", "y", SAYS)],
    ("projects.patch", "extra_folders"): [[SAYS]],
    ("projects.patch", "release"): [{"app_note": SAYS}, {"later": SAYS}],
    ("agents.patch", "changes"): [
        {"display_name": SAYS}, {"herdr_session": SAYS}, {"disabled": True}, {SAYS: SAYS},
    ],
    ("membership.set", "member"): [False],
    ("repos.patch", "position"): [2],
    ("milestones.create", "description"): [DOC],
    ("milestones.patch", "changes"): [
        {"title": SAYS}, {"state": SAYS}, {"target_date": SAYS}, {"owner_id": SAYS},
        {"description": DOC}, {SAYS: SAYS},
    ],
}  # fmt: skip


class Cards:
    """One card after the other of the same action: each with a message of its own."""

    def __init__(self, db: Database, action: str) -> None:
        self.db, self.action, self.count = db, action, 1

    def ask(self, content: dict[str, Any]) -> dict[str, str]:
        self.count += 1
        message = f"dm_{self.count}"
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id,"
                " created_at) SELECT ?, thread_id, author_id, body, body_text, ?, created_at"
                " FROM dm_messages WHERE id = 'dm_1'",
                (message, message),
            )
        write = asked.LISTED[self.action]
        who = dataclasses.replace(asked.ASK, request_message=message)
        with pytest.raises(ApiError) as waiting:
            asked.delegations_wrapped(write)(
                **asked.standard(write.function, self.db, who, who.id, **content)
            )
        if waiting.value.code != "confirmation_required":
            raise waiting.value
        card = delegations.pending_for_owner(self.db, asked.OWNER)[-1]
        assert card["message_id"] == message
        lines = {fact["name"]: fact.get("full", fact["value"]) for fact in card["facts"]}
        assert len(lines) == len(card["facts"]), "two lines with one label"
        return {**lines, "On": card["target"]}


def _said(card: dict[str, str]) -> dict[str, str]:
    """The lines that say something, checked: a chosen text stands only behind its own label."""
    own = {
        name: value
        for name, value in card.items()
        if name.removesuffix(" now").removesuffix(" becomes") not in CHOSEN
    }
    assert "Nothing changes" not in "".join([*card, *own.values()]), card
    return own


@pytest.mark.parametrize("action", sorted(WORDS))
def test_a_misleading_sentence_in_any_field_stays_behind_its_own_label(action: str) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        cards = Cards(db, action)
        plain = cards.ask(content)
        write = asked.LISTED[action]
        given = asked.standard(write.function, db, asked.ASK, "ops-lead")
        for field in set(inspect.signature(write.function).parameters) - set(given) - set(NOT_SAID):
            if field in OUTSIDE:
                continue
            for value in VALUES.get((action, field), [SAYS]):
                try:
                    card = cards.ask({**content, field: value})
                except ApiError as gone:  # it names a thing that is not there: no card at all
                    assert gone.code == "not_found"
                    continue
                assert card != plain, f"{field} is not on the card"
                _said(card)
        with db.write() as conn:
            conn.execute(
                "UPDATE projects SET name = ?, description = ?, root_folder = ?, icon = ?,"
                " herdr_session = ?",
                (SAYS,) * 5,
            )
            conn.execute("UPDATE principals SET display_name = ?", (SAYS,))
            conn.execute("UPDATE agents SET herdr_session = ?", (SAYS,))
            conn.execute("UPDATE labels SET name = ? WHERE name = 'cl643-a'", (SAYS[:40],))
            conn.execute("UPDATE milestones SET title = ?", (SAYS,))
        assert _said(cards.ask(content)) == _said(plain)


def test_a_new_project_name_shows_the_old_and_the_new_one() -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.patch"](db)
        assert _card(db, "projects.patch", **content) == {
            "Change": 'Change the project "alpha": name.',
            "Name now": "Alpha",
            "Name becomes": "Alpha 2",
            "Project name": "Alpha",
        }
        _click(db, "projects.patch", **content)
        assert projects.get_project(db, "alpha")["name"] == "Alpha 2"


def test_a_long_description_is_cut_on_the_card_and_goes_with_it_as_a_whole() -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.patch"](db)
        long = "First line of the new text.\nSecond line, that nobody would see otherwise\u3164."
        with pytest.raises(ApiError):
            _call(db, "projects.patch", **{**content, "name": None, "description": long})
        (card,) = delegations.pending_for_owner(db, asked.OWNER)
        (line,) = [f for f in card["facts"] if f["name"] == "Description becomes"]
        assert line == {
            "name": "Description becomes",
            "value": "First line of the new text. Second line,...",
            "full": long.replace("\u3164", "?").replace("\n", " "),  # as it is stored
        }


def test_an_action_without_words_is_refused_and_no_card_is_made() -> None:
    assert set(WORDS) == set(asked.LISTED)
    with closing(asked.world()) as db, pytest.MonkeyPatch.context() as patched:
        content = asked.RECIPES["projects.patch"](db)
        patched.delitem(WORDS, "projects.patch")
        with pytest.raises(ApiError, match="has no words for this action") as refused:
            _call(db, "projects.patch", **content)
        assert refused.value.code == "delegation_invalid"
        assert delegations.pending_for_owner(db, asked.OWNER) == []


def _named(function: Any) -> str | None:
    names = {"revision", "project_revision"} & set(inspect.signature(function).parameters)
    return next(iter(names), None)


REVISED = {a: name for a, w in asked.LISTED.items() if (name := _named(w.function))}


def test_every_action_that_names_a_revision_is_bound_to_its_moment() -> None:
    assert set(MOMENTS) == set(REVISED)


@pytest.mark.parametrize("action", sorted(REVISED))
def test_a_card_counts_only_for_the_moment_it_was_written_for(action: str) -> None:
    """A request for a revision that is not there (yet) makes no card. A card that was made ends
    when its thing changes: at the click, and also between the click and the write."""
    field = REVISED[action]
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        cards = Cards(db, action)
        write = asked.LISTED[action]
        payload = {"key": None, **content}
        if "ref" in content:
            payload["ref"] = db.query_one("SELECT id FROM milestones")["id"]
        now = MOMENTS[action](db, payload)[1]
        for wrong in (now - 1, now + 1):
            with pytest.raises(ApiError) as refused:
                cards.ask({**content, field: wrong})
            assert refused.value.code == "version_conflict"
            assert refused.value.detail == {"currentRevision": now}
        assert delegations.pending_for_owner(db, asked.OWNER) == []

        def click(message: str) -> None:
            row = db.query_one("SELECT id FROM delegations WHERE message_id = ?", (message,))
            with write_tx(db) as tx:
                delegations.confirm(tx, row["id"], asked.OWNER_P, asked.OWNER)

        asks = {**content, field: now}
        cards.ask(asks)
        first = f"dm_{cards.count}"
        cards.ask(asks)
        second = f"dm_{cards.count}"
        click(first)
        with db.write() as conn:  # somebody else changes the same thing
            if action == "features.set":
                conn.execute(
                    "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
                    " SELECT id, ?, 'false', 1, 't', ? FROM projects",
                    (content["key"], asked.OWNER),
                )
            else:
                table = {
                    "agents": "agents", "labels": "labels", "milestones": "milestones",
                    "projects": "projects", "repos": "project_repos",
                }[action.split(".")[0]]  # fmt: skip
                table = "projects" if action == "repos.target" else table
                conn.execute(f"UPDATE {table} SET revision = revision + 1")
        (card,) = delegations.pending_for_owner(db, asked.OWNER)
        assert card["only_decline"] == "changed"
        with pytest.raises(ApiError) as late:
            click(second)
        assert late.value.code == "request_outdated"
        who = dataclasses.replace(asked.ASK, request_message=first)
        with pytest.raises(ApiError) as after:
            asked.delegations_wrapped(write)(
                **asked.standard(write.function, db, who, who.id, **asks)
            )
        assert after.value.code == "request_outdated"


def test_a_repository_that_deploy_uses_since_the_card_is_not_taken_away() -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["repos.retire"](db)
        card = _card(db, "repos.retire", **content)
        assert "NOTHING" not in card["Change"]
        with db.write() as conn:  # chosen for Deploy, without a new revision
            conn.execute("UPDATE project_repos SET is_release_target = 1")
        (waiting,) = delegations.pending_for_owner(db, asked.OWNER)
        assert waiting["only_decline"] == "changed"


def test_two_values_that_look_the_same_are_not_called_nothing() -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.patch"](db)
        card = _card(db, "projects.patch", **{**content, "name": None, "description": "none"})
        assert card["Change"] == 'Change the project "alpha": description.'
        assert card["Description, take care"] == "The two look the same here, but they differ."


def test_a_milestone_is_kept_by_its_id_when_its_key_goes_to_another_project() -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["milestones.patch"](db)
        assert '"AL-M1"' in _card(db, "milestones.patch", **{**content, "ref": "AL-M1"})["Change"]
        with db.write() as conn:
            conn.execute("UPDATE projects SET key = 'NEW'")
            conn.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
                " VALUES ('pr_x', 'other', 'AL', 'Other', 'worker', 't', 't')"
            )
        (waiting,) = delegations.pending_for_owner(db, asked.OWNER)
        assert waiting["only_decline"] == "changed"


# Every field that a request about a project can carry: what is asked, and how its lines are named.
# A field that is added to one of the two actions later must get a place here, and on the card.
PROJECT_ASK: dict[str, tuple[Any, str]] = {
    "name": ("Another name", "Name"),
    "key": ("XY", "Ticket prefix"),
    "lead_id": ("helper", "Lead"),
    "root_folder": ("/srv/new", "Folder"),
    "herdr_session": ("new", "Herdr session"),
    "type": ("plugin", "Type"),
    "color": ("coral", "Color"),
    "icon": ("rocket", "Icon"),
    "description": ("Another text", "Description"),
    "extra_folders": (["/srv/more"], "Extra folders"),
    "release": ({"app_note": "A note"}, "App note of a release"),
    "start_from": (StartFrom("acme", "app", "dev"), "Starts from"),
    "sort": (7, "Place in the list"),
}
CREATE_NAMES = {"name": "Project name"}


def _project_fields(action: str) -> set[str]:
    function = asked.LISTED[action].function
    known = set(asked.standard(function, None, asked.ASK, "x"))  # type: ignore[arg-type]
    return set(inspect.signature(function).parameters) - known - set(NOT_SAID) - OUTSIDE - {"slug"}


@pytest.mark.parametrize("action", ["projects.patch", "projects.create"])
def test_a_new_lead_never_hides_what_else_changes(action: str) -> None:
    fields = _project_fields(action)
    assert fields <= set(PROJECT_ASK), "a field without a place on the card"
    with closing(asked.world()) as db:
        content = {**asked.RECIPES[action](db), **{f: PROJECT_ASK[f][0] for f in fields}}
        if not db.query_one("SELECT 1 FROM agents WHERE principal_id = 'helper'"):
            asked.as_owner(
                db, agent_admin.create_agent, name="helper", display_name="h", herdr_session="h"
            )
        card = _card(db, action, **content)
        for field in sorted(fields):
            label = PROJECT_ASK[field][1]
            if action == "projects.patch":
                assert card[f"{label} becomes"] != card[f"{label} now"], field
                assert label.lower() in card["Change"]
            else:
                assert CREATE_NAMES.get(field, label) in card, field
        assert card.get("Lead becomes", card.get("Lead")) == "helper"


def test_a_lead_that_stops_running_does_not_end_the_card_of_an_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.archive"](db)
        asked.project(db, "beta")
        monkeypatch.setattr(agents, "agent_running_now", lambda _reader, _name: True)
        assert "Its lead" in _card(db, "projects.archive", **content)
        monkeypatch.setattr(agents, "agent_running_now", lambda _reader, _name: False)
        (waiting,) = delegations.pending_for_owner(db, asked.OWNER)
        assert waiting["only_decline"] is None


def test_an_empty_line_at_the_end_is_no_change() -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.patch"](db)
        name = f"{asked.projects.get_project(db, 'alpha')['name']}\n"
        card = _card(db, "projects.patch", **{**content, "name": name})
        assert card["Change"] == 'Nothing: the project "alpha" is like this already.'


def test_a_card_that_cannot_be_made_again_does_not_take_the_whole_list_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.patch"](db)
        cards = Cards(db, "projects.patch")
        for name in ("Of before", "Of today"):
            cards.ask({**content, "name": name})

        def words(tx: Any, payload: dict[str, Any]) -> Any:
            """Of a later version, that needs a field which the older content does not have."""
            if payload["name"] == "Of before":
                raise KeyError("later")
            return project_patch_lines(tx, payload)

        monkeypatch.setitem(WORDS, "projects.patch", words)
        waiting = delegations.pending_for_owner(db, asked.OWNER)
        assert [row["only_decline"] for row in waiting] == ["changed", None]


@pytest.mark.parametrize("action", sorted(WORDS))
def test_a_request_without_lines_can_only_be_declined(
    action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One of before the cards had lines can still wait, or be confirmed already."""
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        with monkeypatch.context() as old:
            old.setattr(request_cards, "lines_of_now", lambda *_: None)
            with pytest.raises(ApiError):
                _call(db, action, **content)
        (card,) = delegations.pending_for_owner(db, asked.OWNER)
        assert (card["facts"], card["only_decline"]) == (None, "no_lines")
        with pytest.raises(ApiError) as click:
            _click(db, action, **content)
        with db.write() as conn:
            conn.execute(
                "UPDATE delegations SET confirmed_at = ?, confirmed_by = ?, confirmation_clicked = 1",
                (asked.now_iso(), asked.OWNER),
            )
        with pytest.raises(ApiError) as use:
            _call(db, action, **content)
        assert click.value.code == use.value.code == "request_outdated"


def test_the_card_knows_every_field_that_can_be_asked() -> None:
    """A new argument of one of these functions needs its words, or its reason to have none."""
    alike = {"db", "bus", "actor_id", "owner_user_id", "authorization"} | OUTSIDE
    for action, write in asked.LISTED.items():
        fields = set(inspect.signature(write.function).parameters) - alike
        assert fields <= set(FIELDS[action]) | set(NOT_SAID), action
        assert set(FIELDS[action]) <= fields, action
    assert set(FIELDS) == set(asked.LISTED)


def test_a_field_the_card_does_not_know_makes_no_card() -> None:
    with closing(asked.world()) as db, write_tx(db) as tx:
        content = {"name": "a", "color": "coral", "project_slug": None}
        assert "Make a new label" in request_cards.lines_of_now(tx, "labels.create", content)
        with pytest.raises(ApiError, match="has no words") as refused:
            request_cards.lines_of_now(tx, "labels.create", {**content, "later": None})
        assert refused.value.code == "delegation_invalid"


def test_the_stored_content_is_in_no_answer() -> None:
    """It is kept beside the first line, to compare the card with a later moment."""
    with closing(asked.world()) as db:
        content = asked.RECIPES["projects.patch"](db)
        with pytest.raises(ApiError):
            _call(db, "projects.patch", **content)
        row = db.query_one("SELECT id, facts FROM delegations")
        assert '"asked":' in row["facts"]
        state: Any = SimpleNamespace(
            db=db, bus=None, settings=SimpleNamespace(owner_user_id=asked.OWNER)
        )
        answers = [
            routes.pending_delegations(asked.OWNER_P, state).model_dump_json(by_alias=True),
            json.dumps(routes.confirm_delegation(row["id"], asked.OWNER_P, state)),
            json.dumps(routes.decline_delegation(row["id"], asked.OWNER_P, state)),
        ]
        assert "Name becomes" in answers[0]
        for answer in answers:
            assert "asked" not in answer and "strict" not in answer


def test_a_label_that_comes_on_a_ticket_does_not_end_the_request_to_change_it() -> None:
    with closing(asked.world()) as db, pytest.MonkeyPatch.context() as used:
        content = asked.RECIPES["labels.patch"](db)
        spaced = _card(db, "labels.patch", **{**content, "name": "cl643-a "})
        assert spaced["Change"] == "Nothing: a label of all projects is like this already."
        used.setattr(request_cards, "_used", lambda *_: "It is on tickets.")
        (waiting,) = delegations.pending_for_owner(db, asked.OWNER)
        assert waiting["only_decline"] is None


def test_a_project_that_is_named_global_is_not_all_projects() -> None:
    with closing(asked.world()) as db:
        asked.project(db, "global")
        cards = Cards(db, "labels.create")
        for slug, on in (("global", "global"), (None, "all projects")):
            card = cards.ask({"name": f"for {slug}", "color": "ink", "project_slug": slug})
            assert card["On"] == on


def test_a_right_or_a_membership_card_says_what_the_agent_has_already() -> None:
    with closing(asked.world()) as db:
        alpha = asked.project(db)
        member = {"name": "worker", "slug": "alpha"}
        asked.as_owner(db, agents.set_membership, **member, member=True)
        cards = Cards(db, "membership.set")
        assert cards.ask({**member, "member": False})["What it stays"].startswith("It stays the")
        asked.as_owner(db, rights.grant_right, agent_id="worker", project_id=None)
        cards = Cards(db, "rights.grant")
        cards.count = 10
        card = cards.ask({"agent_id": "worker", "project_id": alpha["id"]})
        assert "adds nothing as long as it may manage all" in card["Change"]
