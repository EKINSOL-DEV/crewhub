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


def test_a_link_right_after_an_exclamation_mark_keeps_its_words() -> None:
    link = {"type": "link", "attrs": {"href": "https://example.com/a"}}
    words = [
        {"type": "text", "text": "done!"},
        {"type": "text", "text": "ask @member-a", "marks": [link]},
    ]
    doc = {"type": "doc", "content": [{"type": "paragraph", "content": words}]}
    assert markdown_to_sanitized(doc_to_markdown(doc)).doc == doc


@pytest.mark.parametrize("mark", ["bold", "italic", "strike"])
def test_a_marked_text_that_ends_in_punctuation_beside_a_word_keeps_its_mark(mark: str) -> None:
    words = [
        {"type": "text", "text": "see"},
        {"type": "text", "text": '"Note:"', "marks": [{"type": mark}]},
        {"type": "text", "text": "text"},
    ]
    doc = {"type": "doc", "content": [{"type": "paragraph", "content": words}]}
    assert markdown_to_sanitized(doc_to_markdown(doc)).doc == doc
    words[2]["text"] = "\N{NEXT LINE}x"  # Markdown does not read its code back: it must not be lost
    assert "\N{NEXT LINE}" in markdown_to_sanitized(doc_to_markdown(doc)).body_text


@pytest.mark.parametrize("words", ["shot_1 [a] *b* <c> &amp; `d`", "ends in \\\\", "wow!"])
def test_an_image_description_does_not_change_when_it_is_saved_again(words: str) -> None:
    image = {"src": "/api/attachments/at_0123456789AB/raw", "alt": words}
    doc = {"type": "doc", "content": [{"type": "image", "attrs": image}]}
    assert markdown_to_sanitized(doc_to_markdown(doc)).doc == doc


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


def test_a_deeply_indented_reply_keeps_its_literal_block_marker() -> None:
    for marker in ("- line", "# heading", "1. list", "```", "---", "~~~"):
        expected = {"type": "paragraph", "content": [{"type": "text", "text": marker}]}
        for indent in ("    ", "        ", "\t"):
            doc = markdown_to_sanitized(f"> quoted\n{indent}{marker}\n\nnext").doc
            assert doc is not None
            quote, reply, after = doc["content"]
            assert quote["type"] == "blockquote"
            assert reply == expected
            assert after["content"][0]["text"] == "next"

    for separator, kind in (("\n   ", "heading"), ("\n\n    ", "codeBlock")):
        doc = markdown_to_sanitized(f"> quoted{separator}# words").doc
        assert doc is not None
        assert doc["content"][1]["type"] == kind
