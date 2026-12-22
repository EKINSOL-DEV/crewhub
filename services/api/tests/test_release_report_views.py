"""Contract checks for the reserved report decision, without dispatching a plugin."""

import sys
from dataclasses import FrozenInstanceError, replace

import pytest

from crewhub_loops.hooks import nudge_views as views
from crewhub_loops.hooks.spec import Kind, Scope
from crewhub_loops.hooks.specs import COMPOSE_RELEASE_REPORT


def test_a_report_is_a_declared_project_read_with_only_display_facts():
    hook = COMPOSE_RELEASE_REPORT
    assert (hook.name, hook.kind, hook.scope) == (
        "compose_release_report",
        Kind.COLLECT,
        Scope.PROJECT,
    )
    assert hook.declared_only and not hook.caller and hook.args == ("facts",)
    assert hook.result is views.ReleaseReportComposition
    assert views.ANSWER_TYPES[hook.name] == (views.ReleaseReportComposition,)
    shapes = views.describe_views()
    facts, reply = shapes["ReleaseReportFacts"], shapes["ReleaseReportComposition"]
    assert facts["built_by"] == "core" and reply["built_by"] == "plugin"
    assert facts["order"] == ["label", "day", "count", "members"]
    assert facts["fields"]["members"]["type"] == "tuple[tuple[str, str], ...]"
    assert reply["order"] == ["title", "summary", "lines", "bullets", "keys_only"]
    for shape in (facts, reply):
        assert shape["kw_only"] and shape["base"] is None
        assert all(field["required"] for field in shape["fields"].values())


def test_report_facts_bound_the_ordered_preview_and_reject_mutable_members():
    member = ("K" * 40, "T" * 120)
    facts = views.ReleaseReportFacts(
        label="X" * 80, day="2028-02-29", count=51, members=(member,) * 50
    )
    with pytest.raises(FrozenInstanceError):
        facts.count = 1  # type: ignore[misc]
    for changes in (
        {"label": "X" * 81},
        {"label": "Two\nlines"},
        {"day": "2027-02-29"},
        {"day": "2028-W09-2"},
        {"count": -1, "members": ()},
        {"count": True, "members": (member,)},
        {"count": sys.maxsize + 1},
        {"members": (member,) * 49},
        {"members": (member,) * 51},
        {"members": [member] * 50},
        {"members": (list(member),) * 50},
        {"members": (("K",),) * 50},
        {"members": (("K" * 41, "T"),) * 50},
        {"members": (("K", "T" * 121),) * 50},
        {"members": (("K", "T\u202e"),) * 50},
    ):
        with pytest.raises(ValueError):
            replace(facts, **changes)


def test_report_answers_bound_both_lists_and_reject_mutable_or_multiline_text():
    reply = views.ReleaseReportComposition(
        title="T" * 120,
        summary="S" * 500,
        lines=("L" * 500,) * 2,
        bullets=("B" * 161,),
        keys_only=("K" * 40,),
    )
    with pytest.raises(FrozenInstanceError):
        reply.title = ""  # type: ignore[misc]
    for changes in (
        {"title": "T" * 121},
        {"summary": "S" * 501},
        {"summary": " "},
        {"lines": ()},
        {"lines": ["L"]},
        {"lines": ("L",) * 3},
        {"lines": ("L" * 501,)},
        {"lines": ("A\u2028B",)},
        {"bullets": ["B"]},
        {"bullets": ("B" * 162,)},
        {"keys_only": ["K"]},
        {"keys_only": ("K" * 41,)},
        {"keys_only": ()},
        {"keys_only": ("K",) * 51, "bullets": ("B",) * 51},
    ):
        with pytest.raises(ValueError):
            replace(reply, **changes)
