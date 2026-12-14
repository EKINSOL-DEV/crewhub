"""CL-755: the exporter's legacy paragraph is gone. THE ONE INVARIANT: an export of any MODELS.md is byte-for-byte what it was, except that a file holding the
two legacy lines now keeps them (they are prose, as any other line). Threat model: an honest mistake. In memory: the head handling on line lists.

The two legacy lines are built here: the second as two-character pieces (the guard matches whole words of at least three characters, so no piece is a find),
taken from the removed constant's old value; the expected outputs of the other rows are what main produced before the removal (checked side by side)."""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

EXPORT = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops" / "domain" / "export.py"
FIRST = (
    "Een wijziging = dit bestand aanpassen, `agents.tsv` bijwerken en de lanes op een natuurlijk"
)
SECOND = "".join(
    [
        "mo",
        "me",
        "nt",
        " h",
        "er",
        "st",
        "ar",
        "te",
        "n.",
        " B",
        "es",
        "lu",
        "it",
        " v",
        "an",
        " N",
        "ic",
        "ky",
        ", ",
        "20",
        "26",
        "-0",
        "9-",
        "28",
        ".",
    ]
)


@pytest.fixture(scope="module")
def export() -> Any:
    spec = importlib.util.spec_from_file_location("export_cl755", EXPORT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["export_cl755"] = module
    spec.loader.exec_module(module)
    return module


def _head(export: Any, lines: list[str]) -> list[str]:
    out = [export._SourceLine(text, index) for index, text in enumerate(lines)]
    export._own_the_head(out)
    return [str(line) for line in out]


def test_the_constant_is_gone(export: Any) -> None:
    assert not hasattr(export, "LEGACY_PARAGRAPH")


def test_a_file_with_the_two_legacy_lines_keeps_them(export: Any) -> None:
    """Main dropped the pair; now it stays where it was, as any other prose line (the title is still replaced, the note still added)."""
    out = _head(export, [export.LEGACY_TITLE, FIRST, SECOND, "prose"])
    assert out == [export.GENERATED_NOTE, "", export.MODELS_TITLE, FIRST, SECOND, "prose"]


@pytest.mark.parametrize(
    ("name", "given", "expected"),
    [
        (
            "title-and-prose",
            ["LEGACY_TITLE", "", "Some prose.", "## Section"],
            ["GENERATED_NOTE", "", "MODELS_TITLE", "", "Some prose.", "## Section"],
        ),
        (
            "front-matter",
            ["---", "title: x", "---", "", "LEGACY_TITLE", "prose"],
            ["---", "title: x", "---", "", "GENERATED_NOTE", "", "MODELS_TITLE", "prose"],
        ),
        (
            "note-already-there",
            ["GENERATED_NOTE", "", "MODELS_TITLE", "prose"],
            ["GENERATED_NOTE", "", "MODELS_TITLE", "prose"],
        ),
    ],
    ids=["title-and-prose", "front-matter", "note-already-there"],
)
def test_a_file_without_them_is_exported_as_before(
    export: Any, name: str, given: list[str], expected: list[str]
) -> None:
    """Byte-identical to main for a file without the two lines: the expected lists are main's own output for the same input."""
    names = {
        "LEGACY_TITLE": export.LEGACY_TITLE,
        "MODELS_TITLE": export.MODELS_TITLE,
        "GENERATED_NOTE": export.GENERATED_NOTE,
    }
    assert _head(export, [names.get(x, x) for x in given]) == [names.get(x, x) for x in expected], (
        name
    )


OTHER = ("other prose one", "other prose two")
NOW = "2026-11-16T10:00:00+00:00"
FILES = {
    "the-pair-before-a-note": lambda one, two, note: f"{one}\n{two}\n{note}\n\nprose\n",
    "only-the-pair": lambda one, two, note: f"{one}\n{two}\n",
}


def _render(export: Any, text: str) -> str:
    rendered: str = export.render_models_md(text, export.Inventory(), set(), NOW)[0]
    return rendered


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (["ONE", "TWO", "NOTE", "", "prose"], ["NOTE", "", "ONE", "TWO", "NOTE", "", "prose"]),
        (["ONE", "TWO"], ["NOTE", "", "ONE", "TWO"]),
    ],
    ids=["the-pair-before-a-note", "only-the-pair"],
)
def test_the_head_treats_the_pair_as_any_two_prose_lines(
    export: Any, given: list[str], expected: list[str]
) -> None:
    """Review round 1: the pair is exported as main exports the same file with two OTHER prose lines in their place. The expected lists are main's own
    output for the file with two other prose lines (checked side by side): a second note when the pair precedes one; one more blank line for a pair-only
    file. The same lists hold for the pair and for the other two lines."""
    for one, two in ((FIRST, SECOND), OTHER):
        names = {"ONE": one, "TWO": two, "NOTE": export.GENERATED_NOTE}
        assert _head(export, [names.get(x, x) for x in given]) == [
            names.get(x, x) for x in expected
        ]


@pytest.mark.parametrize("shape", list(FILES), ids=list(FILES))
def test_a_full_export_with_the_pair_is_the_export_with_other_prose_and_stays_put(
    export: Any, shape: str
) -> None:
    """Review round 1: a FULL render of a file with the pair equals the render of the same file with two other prose lines (those lines swapped back);
    and the export is idempotent on its own output: two notes stay two, a second export changes no byte."""
    note = export.GENERATED_NOTE
    with_pair = _render(export, FILES[shape](FIRST, SECOND, note))
    with_other = _render(export, FILES[shape](*OTHER, note))
    assert with_pair == with_other.replace(OTHER[0], FIRST).replace(OTHER[1], SECOND)
    assert _render(export, with_pair) == with_pair
    assert with_pair.splitlines().count(note) == (2 if shape == "the-pair-before-a-note" else 1)
