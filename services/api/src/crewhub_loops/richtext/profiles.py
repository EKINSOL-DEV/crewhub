"""The `ticket` rich-text profile (PLAN §2a "Nodes"): node and mark allowlists, parent-to-child map,
attribute validators and caps. The web mirror (`components/richtext/profiles.ts`) follows this file.

Validators return the normalised value or raise `ValueError(reason)`; the sanitiser turns that into
a `RichTextError` with the reason echoed in `detail.reason` of 400 `richtext_invalid`.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

Validator = Callable[[Any], Any]

# Attachment ids are `at_` + 12 characters. Always `fullmatch`: `$` accepts a trailing newline.
IMAGE_SRC_RE = re.compile(r"/api/attachments/(at_[0-9A-Z]{12})/raw")
ATTACHMENT_ID_RE = re.compile(r"at_[0-9A-Z]{12}")
HREF_RE = re.compile(r"(?:https?://|mailto:)[^\s\x00-\x1f\x7f]+", re.IGNORECASE)
LANGUAGE_RE = re.compile(r"[A-Za-z0-9_+.#-]{1,32}")
# C0 controls and DEL, except tab, newline and carriage return
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

MAX_HREF = 2048
MAX_ALT = 200
MAX_NAME = 200
MAX_MIME = 127
MAX_DIMENSION = 100_000
MAX_FILE_SIZE = 1 << 40
MAX_START = 9999
# the heading levels a document may hold (the web's generated copy reads these two)
HEADING_MIN, HEADING_MAX = 2, 3


def _int_in(low: int, high: int) -> Validator:
    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("type")
        if not low <= value <= high:
            raise ValueError("range")
        return value

    return check


def _clamped_int(low: int, high: int) -> Validator:
    """Like `_int_in` but pulls an out-of-range int into range (Markdown in clamps the same way)."""

    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("type")
        return min(max(value, low), high)

    return check


def _bounded_str(max_len: int, *, min_len: int = 0) -> Validator:
    def check(value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("type")
        if not min_len <= len(value) <= max_len:
            raise ValueError("length")
        if CONTROL_RE.search(value):
            raise ValueError("control")
        return value

    return check


def _checked(value: Any) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError("type")
    return value


def href(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("href")
    stripped = value.strip()
    if len(stripped) > MAX_HREF or not HREF_RE.fullmatch(stripped):
        raise ValueError("href")
    return stripped


def image_src(value: Any) -> str:
    if not isinstance(value, str) or not IMAGE_SRC_RE.fullmatch(value):
        raise ValueError("src")
    return value


def attachment_id(value: Any) -> str:
    if not isinstance(value, str) or not ATTACHMENT_ID_RE.fullmatch(value):
        raise ValueError("attachment_id")
    return value


def cell_align(value: Any) -> str:
    """A table column's alignment (GitHub's `:--`, `:-:`, `--:`); no value means the default."""
    if value not in ("left", "center", "right"):
        raise ValueError("align")
    return str(value)


def code_language(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not LANGUAGE_RE.fullmatch(value):
        raise ValueError("language")
    return value


@dataclass(frozen=True)
class NodeSpec:
    attrs: dict[str, Validator] = field(default_factory=dict)
    required: frozenset[str] = frozenset()
    # Attachment nodes only: the attrs a client may set. The rest (`width`, `height`, `name`,
    # `size`, `mime`) come from the attachment row through the hook; a client value is dropped.
    client: frozenset[str] | None = None


@dataclass(frozen=True)
class Profile:
    name: str
    nodes: dict[str, NodeSpec]
    marks: dict[str, NodeSpec]
    # parent type -> allowed direct child types; a type absent from the map takes no content
    children: dict[str, frozenset[str]]
    # parents whose text children carry no marks (a code block is plain text)
    markless_parents: frozenset[str]
    attachment_nodes: frozenset[str]
    # parents whose first child must be a paragraph (ProseMirror `paragraph block*`)
    paragraph_first: frozenset[str]
    # containers that may not be empty (dropped when they end up empty)
    non_empty: frozenset[str]
    max_bytes: int
    max_depth: int
    max_text: int
    max_attachments: int
    max_table_cells: int = (
        2000  # all tables of one document together (a markdown table is not a spreadsheet)
    )


_BLOCKS = frozenset(
    {
        "paragraph",
        "heading",
        "bulletList",
        "orderedList",
        "taskList",
        "codeBlock",
        "blockquote",
        "table",
    }
)
_ATTACHMENTS = frozenset({"image", "fileAttachment"})
_CONTAINER = _BLOCKS | _ATTACHMENTS
_INLINE = frozenset({"text", "hardBreak"})

TICKET = Profile(
    name="ticket",
    nodes={
        "doc": NodeSpec(),
        "paragraph": NodeSpec(),
        "text": NodeSpec(),
        "hardBreak": NodeSpec(),
        "heading": NodeSpec(
            attrs={"level": _int_in(HEADING_MIN, HEADING_MAX)}, required=frozenset({"level"})
        ),
        "bulletList": NodeSpec(),
        "orderedList": NodeSpec(attrs={"start": _clamped_int(1, MAX_START)}),
        "listItem": NodeSpec(),
        "taskList": NodeSpec(),
        "taskItem": NodeSpec(attrs={"checked": _checked}),
        "codeBlock": NodeSpec(attrs={"language": code_language}),
        "blockquote": NodeSpec(),
        # GitHub-style tables (CL-234): rows of header or plain cells; a cell holds paragraphs
        "table": NodeSpec(),
        "tableRow": NodeSpec(),
        "tableHeader": NodeSpec(attrs={"align": cell_align}),
        "tableCell": NodeSpec(attrs={"align": cell_align}),
        "image": NodeSpec(
            attrs={
                "src": image_src,
                "alt": _bounded_str(MAX_ALT),
                "width": _int_in(1, MAX_DIMENSION),
                "height": _int_in(1, MAX_DIMENSION),
            },
            required=frozenset({"src"}),
            client=frozenset({"src", "alt"}),
        ),
        "fileAttachment": NodeSpec(
            attrs={
                "attachmentId": attachment_id,
                "name": _bounded_str(MAX_NAME),
                "size": _int_in(0, MAX_FILE_SIZE),
                "mime": _bounded_str(MAX_MIME),
            },
            required=frozenset({"attachmentId"}),
            client=frozenset({"attachmentId"}),
        ),
    },
    marks={
        "bold": NodeSpec(),
        "italic": NodeSpec(),
        "strike": NodeSpec(),
        "code": NodeSpec(),
        "link": NodeSpec(attrs={"href": href}, required=frozenset({"href"})),
    },
    children={
        "doc": _CONTAINER,
        "paragraph": _INLINE,
        "heading": _INLINE,
        "codeBlock": frozenset({"text"}),
        "blockquote": _CONTAINER,
        "bulletList": frozenset({"listItem"}),
        "orderedList": frozenset({"listItem"}),
        "listItem": _CONTAINER,
        "taskList": frozenset({"taskItem"}),
        "taskItem": _CONTAINER,
        "table": frozenset({"tableRow"}),
        "tableRow": frozenset({"tableHeader", "tableCell"}),
        "tableHeader": frozenset({"paragraph"}),
        "tableCell": frozenset({"paragraph"}),
    },
    markless_parents=frozenset({"codeBlock"}),
    attachment_nodes=_ATTACHMENTS,
    paragraph_first=frozenset({"listItem", "taskItem", "tableHeader", "tableCell"}),
    non_empty=frozenset(
        {"bulletList", "orderedList", "taskList", "blockquote", "table", "tableRow"}
    ),
    max_bytes=256 * 1024,
    max_depth=32,
    max_text=200_000,
    max_attachments=50,
)

# CL-498: a report's body and a report comment's body. The same nodes, marks and validators as a
# ticket (so the stored envelope is the same `{"v":1,"profile":"ticket",...}` and every renderer
# reads it), with the caps of the reports note (§6): 64 KiB, 10 images in a report, 5 in a comment.
REPORT = replace(TICKET, max_bytes=64 * 1024, max_attachments=10)
REPORT_COMMENT = replace(TICKET, max_bytes=64 * 1024, max_attachments=5)

PROFILES: dict[str, Profile] = {TICKET.name: TICKET}

# CL-655: EVERY kind of rich-text body is one entry here: its caps and whether it takes
# attachments. A kind that takes none has every attachment node refused as
# `attachment_foreign:<name>` (`sanitize.refuse_attachments`). The stored envelope is always the
# ticket's (`{"v":1,"profile":"ticket",...}`): a kind changes the caps, never the nodes.
_SMALL = 64 * 1024  # the short texts: release notes, a milestone description, a ticket template


@dataclass(frozen=True)
class BodyKind:
    name: str  # the word in `attachment_foreign:<name>`
    profile: Profile  # the caps
    attachments: bool  # False: every attachment node is refused


BODY_KINDS: dict[str, BodyKind] = {
    kind.name: kind
    for kind in (
        BodyKind("ticket", TICKET, True),  # a ticket body, a comment, a chat message
        BodyKind("report", REPORT, True),
        BodyKind("report_comment", REPORT_COMMENT, True),
        BodyKind("release_notes", replace(TICKET, max_bytes=_SMALL), False),
        BodyKind("milestone_description", replace(TICKET, max_bytes=_SMALL), False),
        BodyKind("ticket_template", replace(TICKET, max_bytes=_SMALL), False),
        # a held-back answer has no binding rule for an attachment yet (CL-253 piece 1)
        BodyKind("grill_answer", TICKET, False),
    )
}
