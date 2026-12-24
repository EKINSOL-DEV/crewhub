"""CL-856: a request ends in one of a fixed list of ways, and every reader knows them all. A version
that cannot write a way to end yet still shows such a request as closed."""

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import intake_views as views
from crewhub_loops.domain.intake_history import InvalidDecisionError
from test_intake_service import PROJECT, REQUESTER, SECOND, assess, submit, use
from test_intake_service import world as world

ROOT = Path(__file__).parents[3]


def loose(source: str) -> list[int]:
    """The lines of Python with a list of endings of their own, or that judge by a no alone."""
    found = []
    for node in ast.walk(ast.parse(source)):
        words: set[object] = set()
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            words = {e.value for e in node.elts if isinstance(e, ast.Constant)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            words = set(re.findall(r"'(\w+)'", node.value))
        elif isinstance(node, ast.Compare):
            sides = (node.left, *node.comparators)
            if any(
                isinstance(e, ast.Constant) and e.value in ("decline", "withdraw") for e in sides
            ):
                found.append(node.lineno)
        if len(words & set(store.ENDINGS)) > 1:
            found.append(getattr(node, "lineno", 0))
    return found


def test_only_the_store_lists_the_endings() -> None:
    assert loose("x = e.kind in ('accept', 'decline')") and loose("q = \"IN ('accept','decline')\"")
    assert loose("x = e.kind == 'decline'") and not loose("x = e.kind == 'accept'")
    # Only files about Intake (a release can be withdrawn too), and only those with one of the two
    # words that every list of its own holds: to parse all of them takes too long
    closing = re.compile(r"""["'](decline|withdraw)["']""")
    src = ROOT / "services/api/src"
    found = {
        str(path.relative_to(src)): lines
        for path in src.rglob("*.py")
        if "intake" in (text := path.read_text()) and closing.search(text)
        if (lines := loose(text))
    }
    assert list(found) == ["crewhub_loops/domain/intake_store.py"]
    assert len(found["crewhub_loops/domain/intake_store.py"]) == 1  # ENDINGS itself
    # The web asks whether a request is open or accepted, never whether it was declined
    ended = re.compile(r"""[!=]==?\s*["'](declined|withdrawn)["']""")
    pages = [p for p in (ROOT / "apps/web/src/intake").rglob("*.ts*") if ".test." not in p.name]
    assert pages and [p.name for p in pages if ended.search(p.read_text())] == []


def test_the_table_and_the_views_know_every_ending() -> None:
    table = (ROOT / "plugins/intake/migrations/001_history.sql").read_text()
    assert all(f"'{kind}'" in table for kind in store.ENDINGS)
    assert {"accept", *views.CLOSED} == set(store.ENDINGS)


def put(world: Any, kind: str, revision: int) -> None:
    """A row that a later version wrote."""
    payload = {"request_revision": revision - 1, "policy_revision": 0, "prompt_revision": 0}
    world[0].execute(
        "INSERT INTO p_intake_history VALUES (?,?,'r1',?,?,?,?,'2026-12-23T10:00:00.000Z')",
        (PROJECT, f"e-{kind}", revision, kind, REQUESTER.id, json.dumps(payload)),
    )


def test_a_withdrawn_request_is_closed_everywhere(world: Any) -> None:
    scope = submit(world)
    jo = use(world)
    scope = assess(world, scope, "copy", "database")
    jo.correct(scope, frozenset({"copy"}), "Only a label")
    assert use(world, SECOND).review_targets() == ["r1"]
    put(world, "withdraw", scope.revision + 2)
    [own] = use(world, REQUESTER).own()
    assert own.view.outcome.status == "withdrawn" and own.reason is None
    assert jo.inbox() == () and use(world, SECOND).review_targets() == []
    item = jo.triage("r1")
    assert (item.lead_state, item.request.view.outcome.status) == ("closed", "withdrawn")
    for call in (
        lambda: jo.accept(item.scope, "planned"),
        lambda: jo.decline(item.scope, "No"),
        lambda: jo.ask(item.scope, "Why?"),
        lambda: use(world, REQUESTER).reply(item.scope, "More"),
    ):
        with pytest.raises((store.ConflictError, InvalidDecisionError)):
            call()


def test_a_proposal_taken_back_loosens_nothing(world: Any) -> None:
    """The classes are what they were before it, and every class that was named once stays held,
    also one that stood in that proposal alone. Else proposing and taking back would lose one."""
    scope = assess(world, submit(world), "copy", "database")
    jo, sam = use(world), use(world, SECOND)
    jo.correct(scope, frozenset({"copy", "billing"}), "Not the database")
    put(world, "retract", scope.revision + 2)
    item = jo.triage("r1")
    assert (item.lead_state, item.pending, item.answer) == ("review", None, None)
    assert item.classes == {"copy", "database"} and sam.review_targets() == []
    use(world, REQUESTER).reply(item.scope, "More")
    jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "Only a label")
    assert sam.review_correction("r1").before == {"billing", "database"}


def test_a_kind_from_a_later_version_asks_for_a_new_assessment(world: Any) -> None:
    scope = assess(world, submit(world), "copy")
    world[0].execute("PRAGMA ignore_check_constraints = ON")
    put(world, "later_word", scope.revision + 1)
    item = use(world).triage("r1")
    assert (item.lead_state, item.classes) == ("clarify", frozenset())
    with pytest.raises(InvalidDecisionError, match="new assessment"):
        use(world).accept(item.scope, "planned")
