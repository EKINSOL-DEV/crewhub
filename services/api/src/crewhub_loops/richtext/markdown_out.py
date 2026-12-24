"""Markdown out (PLAN §2): a sanitised `ticket` doc to Markdown, for `bodyMarkdown` in responses.

Text is escaped so it parses back as the same text; links use the already-allowlisted `href`; no raw
HTML is ever emitted. Images render as `![alt](src)` and file attachments as `[name](url)` (both
point at `/api/attachments/{id}/raw`, which Markdown in drops again by design).
"""

import re
from typing import Any

from markdown_it.common.utils import (
    isMdAsciiPunct,
    isPunctChar,
    isValidEntityCode,
    isWhiteSpace,
)

Node = dict[str, Any]

_NEWLINE = re.compile(r"\r\n?|\n")  # every line end of Markdown
_ESCAPE = re.compile(r"[\\`*_\[\]<>~|]|&(?=#?\w+;)")
_LINE_START = re.compile(
    r"^(?:(#{1,6})(?=\s|$)|([-+])(?=\s|$)|(\d+)([.)])(?=\s|$)"
    r"|(--[-\s]*|=+\s*)$)"  # a line of only dashes is a rule, or an underline like `=`
)
_MARK_ORDER = ("link", "bold", "italic", "strike")
_LIST_FAMILY = {"bulletList": "dash", "taskList": "dash", "orderedList": "number"}
_DELIMITER = {"bold": "**", "italic": "*", "strike": "~~"}


def doc_to_markdown(doc: object) -> str:
    if not isinstance(doc, dict):
        return ""
    return "\n".join(_render_blocks(doc.get("content") or [])).strip("\n")


def _render_blocks(blocks: list[Node], *, in_item: bool = False) -> list[str]:
    lines: list[str] = []
    prev: str | None = None
    run = 0  # consecutive lists of one marker family: alternate the marker so they stay apart
    for block in blocks:
        family = _LIST_FAMILY.get(block["type"])
        run = run + 1 if family is not None and family == _LIST_FAMILY.get(prev or "") else 0
        chunk = _render_block(block, alt=run % 2 == 1)
        if not chunk:
            continue
        if prev is not None:
            tight = (
                in_item
                and prev == "paragraph"
                and block["type"] in ("bulletList", "orderedList", "taskList")
            )
            if not tight:
                lines.append("")
        lines.extend(chunk)
        prev = block["type"]
    return lines


def _render_block(block: Node, *, alt: bool = False) -> list[str]:
    ntype = block["type"]
    attrs = block.get("attrs") or {}
    content = block.get("content") or []
    if ntype == "paragraph":
        lines = _escape_line_starts(_inline(content))
        return lines if any(lines) else []
    if ntype == "heading":
        text = " ".join(_inline(_breaks_to_spaces(content)))
        return ["#" * attrs["level"] + " " + text] if text else []
    if ntype == "codeBlock":
        text = "".join(c["text"] for c in content)
        fence = "`" * max(3, _longest_run(text, "`") + 1)
        return (
            [fence + attrs.get("language", ""), *_NEWLINE.split(text), fence]
            if text
            else [
                fence + attrs.get("language", ""),
                fence,
            ]
        )
    if ntype == "blockquote":
        # no rstrip: trailing spaces inside a fenced code block are content
        return [("> " + line) if line else ">" for line in _render_blocks(content)]
    if ntype == "bulletList":
        return _list(content, lambda i, item: "+ " if alt else "- ")
    if ntype == "orderedList":
        start = attrs.get("start", 1)
        return _list(content, lambda i, item: f"{start + i}{')' if alt else '.'} ")
    if ntype == "taskList":
        return _list(content, lambda i, item: "+ " if alt else "- ", task=True)
    if ntype == "table":
        return _table(content)
    if ntype == "image":
        return [f"![{_escape(attrs.get('alt', ''))}]({_dest(attrs['src'])})"]
    if ntype == "fileAttachment":
        name = _escape(attrs.get("name") or attrs["attachmentId"])
        return [f"[{name}](/api/attachments/{attrs['attachmentId']}/raw)"]
    return []


_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
_ALIGN_ROW = {None: "---", "left": ":--", "center": ":-:", "right": "--:"}


def _cell(cell: Node) -> str:
    """One cell on one line: its paragraphs joined by a space, a hard break a space, a pipe escaped
    (the text's own pipes already are; this reaches the ones inside a code span)."""
    parts = [
        " ".join(_inline(_breaks_to_spaces(p.get("content") or [])))
        for p in cell.get("content") or []
    ]
    return _UNESCAPED_PIPE.sub(r"\\|", " ".join(part for part in parts if part).strip())


def _table(rows: list[Node]) -> list[str]:
    """A GitHub-style table: the first row is the header, whatever its cell types; every row has the
    header's width (a short row is padded, a long one cut)."""
    if not rows:
        return []
    header = rows[0].get("content") or []
    width = len(header)
    if not width:
        return []

    def line(cells: list[str]) -> str:
        padded = (cells + [""] * width)[:width]
        return "| " + " | ".join(padded) + " |"

    aligns = [(c.get("attrs") or {}).get("align") for c in header]
    out = [
        line([_cell(c) for c in header]),
        "| " + " | ".join(_ALIGN_ROW[a] for a in aligns) + " |",
    ]
    out.extend(line([_cell(c) for c in row.get("content") or []]) for row in rows[1:])
    return out


def _list(items: list[Node], marker: Any, *, task: bool = False) -> list[str]:
    out: list[str] = []
    for i, item in enumerate(items):
        body = _render_blocks(item.get("content") or [], in_item=True)
        if task:
            box = "[x] " if (item.get("attrs") or {}).get("checked") else "[ ] "
            body = [box + body[0], *body[1:]] if body else [box.rstrip()]
        lead = marker(i, item)
        pad = " " * len(lead)
        if not body:
            out.append(lead.rstrip())
            continue
        out.append(lead + body[0])
        out.extend((pad + line) if line else "" for line in body[1:])
    return out


def _escape(text: str) -> str:
    return _ESCAPE.sub(lambda m: "\\" + m.group(0), _NEWLINE.sub(" ", text))


def _dest(url: str) -> str:
    return re.sub(r"[()\\]", lambda m: "\\" + m.group(0), url)


def _longest_run(text: str, char: str) -> int:
    return max((len(m) for m in re.findall(re.escape(char) + "+", text)), default=0)


def _breaks_to_spaces(nodes: list[Node]) -> list[Node]:
    return [{"type": "text", "text": " "} if n["type"] == "hardBreak" else n for n in nodes]


def _escape_line_starts(lines: list[str]) -> list[str]:
    def fix(line: str) -> str:
        if line[:1] in (
            " ",
            "\t",
        ):  # a leading space or tab would be stripped, or make a code block
            return ("&#32;" if line[0] == " " else "&#9;") + line[1:]
        m = _LINE_START.match(line)
        if m is None:
            return line
        if m.group(3):  # `1.` -> `1\.`
            return m.group(3) + "\\" + line[len(m.group(3)) :]
        return "\\" + line

    return [fix(line) for line in lines]


class _Opens(str):
    """A delimiter that opens a mark."""


class _Closes(str):
    """A delimiter that closes a mark."""


def _is_word(char: str) -> bool:
    return not (isWhiteSpace(ord(char)) or isMdAsciiPunct(ord(char)) or isPunctChar(char))


def _joined(parts: list[str]) -> str:
    """One line. Markdown takes `**` for plain stars between punctuation inside the mark and a word
    outside it (`**Note:**text`), so that one letter of the word is written as its code. A character
    whose code would not be read back stays as it is."""
    parts = [part for part in parts if part]
    for kind, inward in ((_Opens, 1), (_Closes, -1)):
        for i, part in enumerate(parts):
            outside = i - inward
            if not isinstance(part, kind) or not 0 <= outside < len(parts):
                continue
            inside = i + inward
            while isinstance(parts[inside], kind) and parts[inside][0] == part[0]:
                inside += inward
            word, edge = parts[outside], -1 if inward == 1 else 0
            readable = _is_word(word[edge]) and isValidEntityCode(ord(word[edge]))
            if readable and not _is_word(parts[inside][-1 - edge]):
                code = f"&#{ord(word[edge])};"
                parts[outside] = word[:-1] + code if inward == 1 else code + word[1:]
    return "".join(parts)


def _inline(nodes: list[Node]) -> list[str]:
    """Render inline content to lines (a hard break ends a line)."""
    lines: list[str] = []
    buf: list[str] = []
    open_marks: list[str] = []  # canonical order, outermost first
    open_link: list[str | None] = [None]
    pending_ws = ""

    def close_to(keep: int) -> None:
        nonlocal pending_ws
        while len(open_marks) > keep:
            mark = open_marks.pop()
            buf.append(
                "](" + _dest(open_link[0] or "") + ")"
                if mark == "link"
                else _Closes(_DELIMITER[mark])
            )
        buf.append(pending_ws)
        pending_ws = ""

    for node in nodes:
        if node["type"] == "hardBreak":
            close_to(0)
            lines.append(_joined(buf) + "\\")
            buf.clear()
            continue
        # a line end inside a text is a space: printed, it would leave the quote or list it is in
        text = _NEWLINE.sub(" ", node["text"])
        marks = {m["type"]: m for m in node.get("marks") or []}
        want = [m for m in _MARK_ORDER if m in marks]
        stripped = text.strip(" \t")
        if not stripped:
            pending_ws += text
            continue
        lead = text[: len(text) - len(text.lstrip(" \t"))]
        trail = text[len(text.rstrip(" \t")) :]
        keep = 0
        link_now = marks["link"]["attrs"]["href"] if "link" in marks else None
        while (
            keep < len(open_marks)
            and keep < len(want)
            and open_marks[keep] == want[keep]
            and (open_marks[keep] != "link" or open_link[0] == link_now)
        ):
            keep += 1
        close_to(keep)
        buf.append(lead)
        for mark in want[keep:]:
            if mark == "link":
                open_link[0] = link_now
                while buf and not buf[-1]:
                    buf.pop()
                if buf and buf[-1].endswith("!"):  # `![` would start an image
                    buf[-1] = buf[-1][:-1] + "\\!"
                buf.append("[")
            else:
                buf.append(_Opens(_DELIMITER[mark]))
            open_marks.append(mark)
        if "code" in marks:
            buf.append(_code_span(stripped))
        else:
            buf.append(_escape(stripped))
        pending_ws = trail
    close_to(0)
    if buf or not lines:
        lines.append(_joined(buf))
    return lines


def _code_span(text: str) -> str:
    fence = "`" * (_longest_run(text, "`") + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"
