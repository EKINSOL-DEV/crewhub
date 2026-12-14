"""CL-234: a Markdown table sent by an agent becomes a real table (header, alignment, inline marks in
the cells, a short row padded) and writes back as the same Markdown, instead of one line of raw pipes."""

from crewhub_loops.richtext.markdown_in import markdown_to_sanitized
from crewhub_loops.richtext.markdown_out import doc_to_markdown

MARKDOWN = (
    "| Run | Result | Time |\n"
    "|:----|:------:|-----:|\n"
    "| `a \\| b` | **green** | 4m |\n"
    "| short row |"
)


def test_a_markdown_table_is_a_table_and_round_trips() -> None:
    doc = markdown_to_sanitized(MARKDOWN).doc
    assert doc is not None
    table = doc["content"][0]
    assert table["type"] == "table"
    header, first, short = table["content"]
    assert [c["type"] for c in header["content"]] == ["tableHeader"] * 3
    assert [c["attrs"]["align"] for c in header["content"]] == ["left", "center", "right"]
    assert [c["type"] for c in first["content"]] == ["tableCell"] * 3
    assert len(short["content"]) == 3  # the short row is padded to the header's width
    written = doc_to_markdown(doc)
    assert written.splitlines()[0] == "| Run | Result | Time |"
    assert markdown_to_sanitized(written).doc == doc  # stable: what we write reads back the same
