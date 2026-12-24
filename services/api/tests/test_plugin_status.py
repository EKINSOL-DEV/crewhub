"""CL-854: a plugin brings a word on top of a ticket's own status; the ticket is never its."""

from typing import Any

import pytest
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import board as board_module
from crewhub_loops.domain import history, plugin_status, tickets
from crewhub_loops.domain.board import move_ticket
from crewhub_loops.domain.cards import card_extras
from test_plugin_permissions import ADMIN
from test_plugin_permissions import app as app

PARTS = {"id": "parts", "title": "Waiting for parts", "on": "in_progress", "color": "tangerine"}
LOOK = {"id": "look", "title": "Being looked at", "on": "review", "color": "circle"}


def manifest(*words: dict[str, Any]) -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": "demo",
            "title": "Demo",
            "sdk": 2,
            "version": "1.0.0",
            "requires": {"hooks": ">=2.0.0"},
            "statuses": words,
        }
    )


class Board:
    """One ticket, and the plugin that brings the words."""

    def __init__(self, app: AppState) -> None:
        self.app = app
        project = app.db.query("SELECT id, slug FROM projects ORDER BY id")[0]
        self.project = str(project["id"])
        self.id = str(
            tickets.create_ticket(
                app.db, app.bus, project=str(project["slug"]), title="Order it", actor_id=ADMIN.id
            )["id"]
        )
        self.brings(PARTS, LOOK)
        self.switch(True)

    def brings(self, *words: dict[str, Any]) -> None:
        plugin_status.declare(self.app.db, [manifest(*words)])

    def switch(self, on: bool) -> None:
        with self.app.db.write() as conn:
            conn.execute(
                "INSERT INTO project_plugins (project_id, plugin_id, enabled, revision, updated_by,"
                " updated_at) VALUES (?, 'demo', ?, 1, ?, '2026-01-01T00:00:00.000Z')"
                " ON CONFLICT DO UPDATE SET enabled = excluded.enabled",
                (self.project, int(on), ADMIN.id),
            )

    @property
    def row(self) -> Any:
        return tickets.get_ticket(self.app.db, self.id)

    def move(self, status: str, word: str | None = plugin_status.KEEP, **more: Any) -> Any:
        return move_ticket(
            self.app.db,
            self.app.bus,
            self.id,
            actor_id=ADMIN.id,
            version=int(self.row["version"]),
            status=status,
            after_id=None,
            word=word,
            **more,
        )

    @property
    def word(self) -> str | None:
        found = card_extras(self.app.db, [self.row]).plugin_status.get(self.id)
        return found.title if found else None

    def found(self, *names: str) -> list[str]:
        flt = tickets.TicketFilter(
            plugin_status=plugin_status.filter_clause(self.app.db, names), project_id=self.project
        )
        return [str(r["id"]) for r in tickets.list_tickets(self.app.db, flt)[0]]


@pytest.fixture
def board(app: AppState) -> Board:
    return Board(app)


def test_the_word_lies_on_the_status_and_every_other_move_ends_it(board: Board) -> None:
    board.move("in_progress", "demo:parts")
    assert (board.row["status"], board.word) == ("in_progress", "Waiting for parts")
    assert board.found("demo:parts") == [board.id] and board.found("demo:look", "demo:x") == []
    board.move("in_progress")  # another place in the column
    assert board.word == "Waiting for parts"
    board.move("review")
    assert board.word is None and board.found("demo:parts") == []
    board.move("in_progress")  # back again: nobody said it a second time
    assert board.word is None


def test_another_word_or_none_keeps_the_ticket_in_its_place(board: Board) -> None:
    board.brings(PARTS, {**PARTS, "id": "quote", "title": "Waiting for a quote"})
    board.move("in_progress", "demo:parts")
    place = board.row["position"]
    board.move("in_progress", "demo:quote")
    board.move("in_progress", None)
    assert (board.word, board.row["position"]) == (None, place)
    rows, values, _ = history.list_history(board.app.db, board.id)
    said = [v for r, v in zip(rows, values, strict=True) if r["field"] == "plugin_status"]
    assert said == [
        ("Waiting for a quote", None),
        ("Waiting for parts", "Waiting for a quote"),
        (None, "Waiting for parts"),
    ]


@pytest.mark.parametrize("gone", ["off", "removed", "without the word"])
def test_a_plugin_that_goes_leaves_the_ticket_where_it_stands(board: Board, gone: str) -> None:
    board.move("in_progress", "demo:parts")
    before = tuple(board.row)
    if gone == "off":
        board.switch(False)
    else:
        plugin_status.declare(board.app.db, [] if gone == "removed" else [manifest(LOOK)])
    assert board.word is None and board.found("demo:parts") == [] and tuple(board.row) == before
    board.switch(True)
    board.brings(PARTS)
    assert board.word == "Waiting for parts"  # nothing moved meanwhile
    board.switch(False)
    board.move("review")
    board.move("done")
    assert board.row["status"] == "done"


def test_a_word_taken_off_while_its_plugin_is_off_does_not_come_back(board: Board) -> None:
    board.move("in_progress", "demo:parts")
    board.switch(False)
    board.move("in_progress", None)
    board.switch(True)
    assert board.word is None


def test_a_word_on_done_opens_the_way_for_a_rejected_ticket(board: Board) -> None:
    board.brings({**PARTS, "on": "done"})
    board.move("done", resolution="rejected", reason="not now")
    with pytest.raises(ApiError):
        board.move("done", "demo:parts")
    board.move("done", "demo:parts", resolution=None)
    assert (board.row["resolution"], board.word) == (None, "Waiting for parts")


@pytest.mark.parametrize("name", ["demo:look", "demo:nothing", "other:parts", "in_progress"])
def test_a_word_that_does_not_fit_takes_the_move_back(board: Board, name: str) -> None:
    before = tuple(board.row)
    with pytest.raises(ApiError) as said:
        board.move("in_progress", name)
    assert said.value.code == "validation_error" and tuple(board.row) == before


def test_only_a_change_without_a_move_asks_for_the_right_on_the_fields(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        plugin_status.role_asks, "ask", lambda tx, who, what, *a, **k: asked.append(what)
    )
    board.move("in_progress", "demo:parts")
    board.move("in_progress")
    assert asked == []
    board.move("in_progress", "demo:parts")  # the same word again: still a write on the ticket
    assert asked == ["ticket.set_fields"]
    board.move("in_progress", None)
    assert asked == ["ticket.set_fields"] * 2


def test_the_journal_names_the_fields_and_not_the_order_for_a_word_alone(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    named: list[tuple[str, ...]] = []
    real = board_module._move_scope

    def scope(tx: Any, ticket: Any, status: str, result: Any, *, actions: Any) -> Any:
        named.append(actions)
        return real(tx, ticket, status, result, actions=actions)

    monkeypatch.setattr(board_module, "_move_scope", scope)
    board.move("in_progress", "demo:parts")
    board.move("in_progress", None)
    board.move("in_progress")
    assert named == [("ticket.move_work",), ("ticket.set_fields",), ("ticket.reorder",)]


@pytest.mark.parametrize(
    "title",
    ["Done", "done!", "In-Progress", "D0ne", "Rev\u00edew", "B|ocked", "\u0110one", "Rejected", "Bac\u0138log", "5talled", "8locked", "R3view",
     "Rejec\u0167ed", "Needs attention", "Waiting on you", "Won't do", "Closed",
     "\u0415xtra", "a\u202eb", "line\nbreak", "tab\there", "\U0001f600 ok", "x" * 31, "x", "- -",
     "two  spaces", "<b>x</b>"],
)  # fmt: skip
def test_a_word_is_short_plain_text_and_never_reads_like_ours(title: str) -> None:
    with pytest.raises(ValidationError):
        manifest({**PARTS, "title": title})


def test_two_words_of_a_plugin_never_read_alike() -> None:
    assert manifest({**PARTS, "title": "Caf\u00e9 & co."}).statuses[0].title == "Caf\u00e9 & co."
    for other in ({**LOOK, "id": "parts"}, {**LOOK, "title": "waiting-for-PARTS"}):
        with pytest.raises(ValidationError):
            manifest(PARTS, other)
    with pytest.raises(ValidationError):
        manifest({**PARTS, "on": "waiting"})
