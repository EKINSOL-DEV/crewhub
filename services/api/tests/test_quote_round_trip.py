"""A quote we print carries a `>` on every line and reads back as the same document, so sending it back
never turns quoted words into the sender's own."""

import pytest

from crewhub_loops.richtext.markdown_in import markdown_to_sanitized
from crewhub_loops.richtext.markdown_out import doc_to_markdown


@pytest.mark.parametrize(
    "markdown",
    [
        "> one\n> two\n>\n> three",
        "> one\\\n> two\\\n> \\=",
        "> \\-- --\n>\n> one\\\n> \\--- ---",
        "> - one\n>   two\n> - three\n>\n> 1. four",
        "> ```\n> one\n>\n> > two\n> ```",
        "> one\n>\n> > two\n> >\n> > three\n>\n> four",
        "> | a | b |\n> | --- | --- |\n> | c | d |",
    ],
    ids=["paragraphs", "hard break", "dash lines", "lists", "code block", "nested quote", "table"],
)
def test_a_printed_quote_reads_back_as_the_same_document(markdown: str) -> None:
    doc = markdown_to_sanitized(markdown).doc
    assert doc is not None
    assert [node["type"] for node in doc["content"]] == ["blockquote"]
    printed = doc_to_markdown(doc)
    assert all(line.startswith(">") for line in printed.splitlines())
    assert markdown_to_sanitized(printed).doc == doc


@pytest.mark.parametrize("end", ["\n", "\r", "\r\n"])
def test_a_line_end_inside_a_text_does_not_leave_the_quote(end: str) -> None:
    text = f"one{end}two"
    image = {"src": "/api/attachments/at_0123456789AB/raw", "alt": text}
    quote = {
        "type": "blockquote",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": text}]},
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": text, "marks": [{"type": "code"}]}],
            },
            {"type": "codeBlock", "content": [{"type": "text", "text": text}]},
            {"type": "image", "attrs": image},
        ],
    }
    printed = doc_to_markdown({"type": "doc", "content": [quote]})
    assert all(line.startswith(">") for line in printed.splitlines())
