"""CL-949: the card says what a request will change.

Through the real road, in memory: ask, read the card, click, carry out."""

from contextlib import closing
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agents, delegations, rights
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx


def _call(db: Database, action: str, **content: Any) -> None:
    write = asked.LISTED[action]
    asked.delegations_wrapped(write)(
        **asked.standard(write.function, db, asked.ASK, asked.ASK.id, **content)
    )


def _card(db: Database, action: str, **content: Any) -> dict[str, str]:
    with pytest.raises(ApiError) as waiting:
        _call(db, action, **content)
    assert waiting.value.code == "confirmation_required"
    (card,) = delegations.pending_for_owner(db, asked.OWNER)
    return {fact["name"]: fact["value"] for fact in card["facts"]}


def _whole(db: Database, action: str, **content: Any) -> dict[str, str]:
    """The lines of the card, and what it shows behind "On"."""
    lines = _card(db, action, **content)
    (card,) = delegations.pending_for_owner(db, asked.OWNER)
    return {**lines, "On": card["target"]}


def _click(db: Database, action: str, **content: Any) -> None:
    (card,) = delegations.pending_for_owner(db, asked.OWNER)
    with write_tx(db) as tx:
        delegations.confirm(tx, card["id"], asked.OWNER_P, asked.OWNER)
    _call(db, action, **content)


def _world() -> Database:
    db = asked.world()
    asked.project(db)
    asked.as_owner(
        db, agent_admin.create_agent, name="helper", display_name="Helper", herdr_session="s"
    )
    return db


def _id(db: Database, slug: str) -> str:
    row = db.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
    assert row is not None
    return str(row["id"])


def _may(db: Database, slug: str) -> bool:
    return bool(rights.right_evidence(db, "helper", _id(db, slug)))


def test_a_right_for_all_projects_says_so_and_one_for_one_project_names_it() -> None:
    with closing(_world()) as db:
        one = {"agent_id": "helper", "project_id": _id(db, "alpha")}
        assert _card(db, "rights.grant", **one) == {
            "Change": '"helper" may manage one project more: the project "alpha".',
            "Now": "It may manage no project.",
            "Project name": "Alpha",
        }
        _click(db, "rights.grant", **one)
        asked.project(db, "later")
        assert _may(db, "alpha") and not _may(db, "later")
    with closing(_world()) as db:
        every = {"agent_id": "helper", "project_id": None}
        assert _card(db, "rights.grant", **every) == {
            "Change": '"helper" may manage ALL projects: every project of now and every later one.',
            "Now": "It may manage no project.",
        }
        _click(db, "rights.grant", **every)
        asked.project(db, "later")
        assert _may(db, "alpha") and _may(db, "later")


@pytest.mark.parametrize(
    ("tickets", "lead_off", "said"),
    [
        (0, False, "At this moment: it has no open ticket there."),
        (1, False, 'At this moment: 1 open ticket goes to "worker".'),
        (2, False, 'At this moment: 2 open tickets go to "worker".'),
        (2, True, "At this moment: 2 open tickets are left without anyone assigned."),
    ],
)
def test_a_removal_says_so_and_counts_the_tickets_that_move(
    tickets: int, lead_off: bool, said: str
) -> None:
    with closing(_world()) as db:
        member = {"name": "helper", "slug": "alpha", "member": True}
        asked.as_owner(db, agents.set_membership, **member)
        for title in ["done", *("open" for _ in range(tickets))]:
            create_ticket(
                db, None, actor_id=asked.OWNER, project="alpha", title=title, assignee_id="helper"
            )
        with db.write() as conn:
            conn.execute("UPDATE tickets SET status = 'done' WHERE title = 'done'")
            conn.execute(
                "UPDATE agents SET disabled = ? WHERE principal_id = 'worker'", (lead_off,)
            )
        gone = {**member, "member": False}
        assert _card(db, "membership.set", **gone) == {
            "Change": 'REMOVE "helper" from the project "alpha".',
            "Now": "It is a member.",
            "Its work": said,
            "Project name": "Alpha",
        }
        _click(db, "membership.set", **gone)
        now = db.query("SELECT assignee_id FROM tickets WHERE title = 'open'")
        assert [r["assignee_id"] for r in now] == [None if lead_off else "worker"] * tickets


def test_an_added_agent_is_named_with_its_project() -> None:
    with closing(_world()) as db:
        assert _card(db, "membership.set", name="helper", slug="alpha", member=True) == {
            "Change": 'Add "helper" to the project "alpha".',
            "Now": "It is not a member.",
            "Project name": "Alpha",
        }


@pytest.mark.parametrize(
    ("key", "value", "lines"),
    [
        ("deploy", True, ("Ready to put live, and Put live", "off", "on")),
        ("deploy", False, ("Ready to put live, and Put live", "off", "off")),
        ("agent_limit", 4, ("Simultaneous agents", "no limit", "4")),
        ("report_retention_days", None, ("Archive reports after (days)", "90", "never")),
    ],
)
def test_a_setting_is_named_with_its_old_and_new_value(
    key: str, value: Any, lines: tuple[str, str, str]
) -> None:
    with closing(_world()) as db:
        label, now, becomes = lines
        assert _card(db, "features.set", slug="alpha", key=key, value=value, revision=0) == {
            "Setting": f'{label}, in the project "alpha"',
            "Now": now,
            "Becomes": becomes,
            "Project name": "Alpha",
        }


@pytest.mark.parametrize("project", ["alpha", None])
def test_a_removal_says_that_a_right_to_manage_stays(project: str | None) -> None:
    with closing(_world()) as db:
        asked.as_owner(db, agents.set_membership, name="helper", slug="alpha", member=True)
        asked.as_owner(
            db,
            rights.grant_right,
            agent_id="helper",
            project_id=None if project is None else _id(db, project),
        )
        gone = {"name": "helper", "slug": "alpha", "member": False}
        card = _card(db, "membership.set", **gone)
        assert card["What stays"] == "It keeps its right to manage this project."
        _click(db, "membership.set", **gone)
        assert _may(db, "alpha")


SAYS = "Another name) with a bracket and a full stop. And a second (x"
REQUESTS: list[tuple[str, dict[str, Any]]] = [
    ("rights.grant", {"agent_id": "helper", "project_id": "alpha"}),
    ("rights.grant", {"agent_id": "helper", "project_id": None}),
    ("membership.set", {"name": "helper", "slug": "alpha", "member": True}),
    ("membership.set", {"name": "helper", "slug": "alpha", "member": False}),
    ("features.set", {"slug": "alpha", "key": "deploy", "value": True, "revision": 0}),
]


@pytest.mark.parametrize(("action", "content"), REQUESTS)
def test_the_rule_a_chosen_text_stands_only_on_its_own_line(
    action: str, content: dict[str, Any]
) -> None:
    """Every field that can be chosen holds a sentence of its own. The lines stay the same, letter
    for letter; only the line with the fixed label shows the text, cut and marked as cut."""

    def card(said: str | None) -> dict[str, str]:
        with closing(_world()) as db:
            if content.get("member") is False:
                asked.as_owner(db, agents.set_membership, name="helper", slug="alpha", member=True)
                create_ticket(
                    db, None, actor_id=asked.OWNER, project="alpha", title="T", assignee_id="helper"
                )
            if said is not None:
                with db.write() as conn:
                    conn.execute("UPDATE projects SET name = ?, description = ?", (said, said))
                    conn.execute("UPDATE principals SET display_name = ?", (said,))
                    conn.execute("UPDATE tickets SET title = ?", (said,))
            exact = dict(content)
            if exact.get("project_id"):
                exact["project_id"] = _id(db, "alpha")
            return _whole(db, action, **exact)

    plain, chosen = card(None), card(SAYS)
    named = "Project name" in plain
    assert named == (content.get("project_id", "") is not None)
    if named:
        assert plain.pop("Project name") == "Alpha"
        assert chosen.pop("Project name") == SAYS[:40] + "..."
    assert chosen == plain


@pytest.mark.parametrize(
    ("action", "content", "lines"),
    [
        (
            "rights.grant",
            {"agent_id": "helper", "project_id": SAYS},
            [],
        ),
        (
            "membership.set",
            {"name": "helper", "slug": SAYS, "member": False},
            [],
        ),
        (
            "membership.set",
            {"name": SAYS, "slug": "alpha", "member": True},
            [],
        ),
        (
            "features.set",
            {"slug": "alpha", "key": "deploy", "value": SAYS, "revision": 0},
            ["a value that this setting does not take"],
        ),
        (
            "features.set",
            {"slug": "alpha", "key": "no-such-setting", "value": True, "revision": 0},
            ["A setting that does not exist."],
        ),
    ],
)
def test_the_rule_what_does_not_exist_is_not_repeated(
    action: str, content: dict[str, Any], lines: list[str]
) -> None:
    """An agent or a project that is not there makes no card at all: `lines` is empty then."""
    with closing(_world()) as db:
        if not lines:
            with pytest.raises(ApiError) as refused:
                _call(db, action, **content)
            assert refused.value.code == "not_found" and SAYS[:10] not in str(refused.value)
            assert delegations.pending_for_owner(db, asked.OWNER) == []
            return
        card = _whole(db, action, **content)
        assert set(lines) <= set(card.values())
        assert not [
            value for value in card.values() if SAYS[:10] in value or "no-such-setting" in value
        ]


def test_a_sign_that_is_not_printable_in_a_name_becomes_a_question_mark() -> None:
    with closing(_world()) as db:
        with db.write() as conn:
            conn.execute(
                "UPDATE projects SET name = ? WHERE slug = 'alpha'", ("A\u202eb\nc\u200b",)
            )
        card = _card(db, "rights.grant", agent_id="helper", project_id=_id(db, "alpha"))
        assert card["Project name"] == "A?b?c?"


def test_who_asks_is_the_agent_of_the_key_and_its_shown_name_stays_on_one_short_line() -> None:
    names = {
        "Somebody\nelse \u202easks" + "x" * 100: "Somebody?else ?asks" + "x" * 21 + "...",
        "CrewHub lead": "CrewHub lead",
        "Y) asks, acting for g-boss (Z": "Y] asks, acting for g-boss [Z",
        "Y\uff09 asks \uff08Z\ufe5a \ufe59 \u207e \u207d \u2769 \u2768": "Y] asks [Z] [ ] [ ] [",
    }
    with closing(_world()) as db:
        _card(db, "rights.grant", agent_id="helper", project_id=_id(db, "alpha"))
        for name, said in names.items():
            with db.write() as conn:
                conn.execute(
                    "UPDATE principals SET display_name = ? WHERE id = ?", (name, asked.ASK.id)
                )
            (card,) = delegations.pending_for_owner(db, asked.OWNER)
            assert (card["agent"], card["agent_name"]) == (asked.ASK.id, said)
