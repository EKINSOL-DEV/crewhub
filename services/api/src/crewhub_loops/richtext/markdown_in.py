"""Markdown in (PLAN §2): agents send `bodyMarkdown`, the server converts it to a `ticket` doc.

markdown-it-py with `html=False` (raw HTML stays literal text), CommonMark plus strikethrough and
GitHub-style tables (CL-234: rows padded or cut to the header's width, `:--` / `:-:` / `--:` kept as
`align`, attachments inside a cell dropped). Only profile nodes survive: no rules, links only
`https?://` and `mailto:` (any other link keeps its text and loses the link). Bare `http(s)://`
URLs in plain text become links too (never in code, never inside a link); `<https://…>` is already
a Markdown autolink.
Images are dropped, with one exception so that a PATCH with
`bodyMarkdown` never loses attachments: exactly `![alt](/api/attachments/at_…/raw)` becomes an
`image` node and `[name](/api/attachments/at_…/raw)` a `fileAttachment` node (each ends the
paragraph it stands in), and both go through the attachment hook like any other node. `# ` and
`## ` become level-2 headings, deeper levels level 3. `- [ ] ` / `- [x] ` lists (marker read from
the raw source) become task lists when every item has the marker. The result still goes through
`sanitize_doc` for the caps and the allowlist. A quote holds only the lines with their own `>`.
"""

import re
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, paragraph
from markdown_it.token import Token

from crewhub_loops.richtext import profiles
from crewhub_loops.richtext.sanitize import AttachmentHook, RichTextError, Sanitized, sanitize_doc

MAX_MARKDOWN_BYTES = 256 * 1024
_TASK_RE = re.compile(r"\[([ xX])\](?: |$)")
_ATTACHMENT_NODES = ("image", "fileAttachment")

_URL_RE = re.compile(r"https?://[^\s<>\[\]\"]+", re.IGNORECASE)
_TRAILING = ".,;:!?"

Node = dict[str, Any]

_md = MarkdownIt("commonmark", {"html": False}).enable("strikethrough").enable("table")


def _ends_quote(state: StateBlock, line: int, _end: int, silent: bool) -> bool:
    """A line without its own `>` ends the quote, as if a blank line stood before it.

    CommonMark would continue the quoted paragraph (a lazy continuation), and the stored document
    could not tell the author's words from the quoted ones. The parser asks this rule (`silent`)
    about exactly such a line. Tables ask the same rules about their rows and are left alone.
    Remember a deeply indented reply for the block parser. Changing its indentation would
    reinterpret a literal list marker, heading or fence as the start of a new block.
    """
    if not silent or state.parentType != "blockquote":
        return False
    if state.sCount[line] - state.blkIndent > 3:
        state.env.setdefault("indented_replies", set()).add(line)
    return True


def _indented_reply(state: StateBlock, line: int, end: int, silent: bool) -> bool:
    """Read the author's indented continuation as a paragraph outside the quote."""
    if silent or line not in state.env.get("indented_replies", ()):
        return False
    return paragraph(state, line, end, silent)


_md.block.ruler.push("quote_marker", _ends_quote, {"alt": ["blockquote"]})
_md.block.ruler.before("code", "indented_reply", _indented_reply)


def _trim_url(url: str) -> str:
    """Drop trailing `.,;:!?` and every `)` that has no `(` before it. One pass: the parentheses are
    counted once and an end index walks back, so a run of 200k `)` costs linear time."""
    opens, closes = url.count("("), url.count(")")
    end = len(url)
    while end:
        last = url[end - 1]
        if last in _TRAILING:
            end -= 1
        elif last == ")" and closes > opens:
            closes -= 1
            end -= 1
        else:
            break
    return url[:end]


def split_urls(text: str) -> list[tuple[str, str | None]]:
    """Cut `text` into `(piece, href)` runs; `href` is set for a bare http(s) URL the link sanitizer
    accepts. Trailing `.,;:!?` and a `)` with no `(` before it in the URL stay outside the link."""
    runs: list[tuple[str, str | None]] = []
    pos = 0
    for match in _URL_RE.finditer(text):
        url = _trim_url(match.group())
        try:
            profiles.href(url)
        except ValueError:
            continue
        if not url.split("://", 1)[1]:
            continue
        if match.start() > pos:
            runs.append((text[pos : match.start()], None))
        runs.append((url, url))
        pos = match.start() + len(url)
    if pos < len(text):
        runs.append((text[pos:], None))
    return runs


def markdown_to_doc(markdown: str) -> Node:
    """Convert Markdown to an unsanitised `doc` node built from profile nodes only."""
    if len(markdown.encode("utf-8", errors="replace")) > MAX_MARKDOWN_BYTES:
        raise RichTextError("markdown", "size")
    markdown = profiles.CONTROL_RE.sub("\ufffd", markdown)
    tokens = _md.parse(markdown)
    blocks, _ = _blocks(tokens, 0, None)
    return {"type": "doc", "content": blocks}


def markdown_to_sanitized(markdown: str, *, hook: AttachmentHook | None = None) -> Sanitized:
    return sanitize_doc(markdown_to_doc(markdown), hook=hook)


def _blocks(tokens: list[Token], i: int, close: str | None) -> tuple[list[Node], int]:
    out: list[Node] = []
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == close:
            return out, i + 1
        match tok.type:
            case "paragraph_open":
                out.extend(_paragraphs(_inline(tokens[i + 1].children or [])))
                i += 3
            case "heading_open":
                content = _trim(
                    [
                        n
                        for n in _inline(tokens[i + 1].children or [])
                        if n["type"] not in _ATTACHMENT_NODES
                    ],
                    strip_text=True,
                )
                if content:
                    level = 2 if int(tok.tag[1]) <= 2 else 3
                    out.append({"type": "heading", "attrs": {"level": level}, "content": content})
                i += 3
            case "fence" | "code_block":
                out.append(_code_block(tok))
                i += 1
            case "blockquote_open":
                inner, i = _blocks(tokens, i + 1, "blockquote_close")
                if inner:
                    out.append({"type": "blockquote", "content": inner})
            case "bullet_list_open" | "ordered_list_open":
                node, i = _list(tokens, i)
                out.append(node)
            case "table_open":
                table, i = _table(tokens, i)
                if table is not None:
                    out.append(table)
            case _:  # hr and anything else outside the profile
                i += 1
    return out, i


_ALIGN_RE = re.compile(r"text-align:\s*(left|center|right)")


def _table(tokens: list[Token], i: int) -> tuple[Node | None, int]:
    """One GitHub-style table: the first row is the header; every row has the header's width."""
    rows: list[list[Node]] = []
    i += 1
    while tokens[i].type != "table_close":
        tok = tokens[i]
        if tok.type == "tr_open":
            rows.append([])
        elif tok.type in ("th_open", "td_open"):
            node: Node = {"type": "tableHeader" if tok.type == "th_open" else "tableCell"}
            if m := _ALIGN_RE.search(str(tok.attrGet("style") or "")):
                node["attrs"] = {"align": m.group(1)}
            inline = [
                n
                for n in _inline(tokens[i + 1].children or [])
                if n["type"] not in _ATTACHMENT_NODES
            ]
            node["content"] = [{"type": "paragraph", **({"content": inline} if inline else {})}]
            rows[-1].append(node)
        i += 1
    width = len(rows[0]) if rows else 0
    body: list[Node] = []
    for row in rows:
        cells = row[:width]
        for _ in range(width - len(cells)):  # a short row: the missing cells are empty
            cells.append({"type": "tableCell", "content": [{"type": "paragraph"}]})
        body.append({"type": "tableRow", "content": cells})
    return ({"type": "table", "content": body} if body and width else None), i + 1


def _code_block(tok: Token) -> Node:
    node: Node = {"type": "codeBlock"}
    words = tok.info.split()
    if words and profiles.LANGUAGE_RE.fullmatch(words[0]):
        node["attrs"] = {"language": words[0]}
    text = tok.content.removesuffix("\n")
    if text:
        node["content"] = [{"type": "text", "text": text}]
    return node


def _list(tokens: list[Token], i: int) -> tuple[Node, int]:
    ordered = tokens[i].type == "ordered_list_open"
    start = min(max(int(tokens[i].attrGet("start") or 1), 1), profiles.MAX_START)
    close = "ordered_list_close" if ordered else "bullet_list_close"
    i += 1
    items: list[Node] = []
    marked: list[bool] = []  # per item: the raw source starts with a task marker
    while tokens[i].type != close:
        first = tokens[i + 1]
        marked.append(
            first.type == "paragraph_open" and bool(_TASK_RE.match(tokens[i + 2].content))
        )
        inner, i = _blocks(tokens, i + 1, "list_item_close")
        if not inner or inner[0]["type"] != "paragraph":
            inner.insert(0, {"type": "paragraph"})
        items.append({"type": "listItem", "content": inner})
    i += 1
    if ordered:
        node: Node = {"type": "orderedList", "content": items}
        if start != 1:
            node["attrs"] = {"start": start}
        return node, i
    tasks = [_take_task_marker(item) if m else None for item, m in zip(items, marked, strict=True)]
    if items and all(t is not None for t in tasks):
        for item, checked in zip(items, tasks, strict=True):
            item["type"] = "taskItem"
            item["attrs"] = {"checked": bool(checked)}
        return {"type": "taskList", "content": items}, i
    for item, checked in zip(items, tasks, strict=True):
        if checked is not None:  # mixed list: keep the marker as literal text
            _restore_marker(item, checked)
    return {"type": "bulletList", "content": items}, i


def _take_task_marker(item: Node) -> bool | None:
    """Strip a leading `[ ] `/`[x] ` from the item's first paragraph; return checked or None."""
    first = item["content"][0]
    if first["type"] != "paragraph" or not first.get("content"):
        return None
    lead = first["content"][0]
    if lead["type"] != "text" or lead.get("marks"):
        return None
    match = _TASK_RE.match(lead["text"])
    if match is None:
        return None
    rest = lead["text"][match.end() :]
    if rest:
        lead["text"] = rest
    else:
        first["content"].pop(0)
    if not first["content"]:
        first.pop("content")
    return match.group(1) != " "


def _restore_marker(item: Node, checked: bool) -> None:
    first = item["content"][0]
    box = "[x]" if checked else "[ ]"
    marker = {"type": "text", "text": box + (" " if first.get("content") else "")}
    first.setdefault("content", []).insert(0, marker)
    _merge_text(first["content"])


def _merge_text(nodes: list[Node]) -> None:
    i = 1
    while i < len(nodes):
        a, b = nodes[i - 1], nodes[i]
        if a["type"] == b["type"] == "text" and a.get("marks") == b.get("marks"):
            a["text"] += b["text"]
            del nodes[i]
        else:
            i += 1


def _plain(children: list[Token]) -> str:
    """The words of an image description. Its source still holds the escapes, and storing those
    would add new ones at every save."""
    return "".join(
        _plain(tok.children or [])
        if tok.type == "image"
        else " "
        if tok.type in ("softbreak", "hardbreak")
        else tok.content
        for tok in children
    )


def _inline(children: list[Token]) -> list[Node]:
    out: list[Node] = []
    stack: list[dict[str, Any] | None] = []  # open marks; None for a link we refuse

    def marks(extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        found = [m for m in stack if m is not None] + (extra or [])
        return sorted({m["type"]: m for m in found}.values(), key=lambda m: _MARK_ORDER[m["type"]])

    def add_text(
        text: str, extra: list[dict[str, Any]] | None = None, *, bare: bool = False
    ) -> None:
        # `bare`: plain text that may hold URLs; not code, and not inside a link (a refused one too)
        in_link = any(m is None or m["type"] == "link" for m in stack)
        for piece, url in split_urls(text) if bare and not in_link else [(text, None)]:
            if piece:
                link = [{"type": "link", "attrs": {"href": url}}] if url else []
                node: Node = {"type": "text", "text": piece}
                if m := marks([*(extra or []), *link]):
                    node["marks"] = m
                out.append(node)

    dropped = False  # an image was dropped: the spaces around it may now sit at an edge
    file_id: str | None = None  # inside a `[name](/api/attachments/…/raw)` link
    for tok in children:
        if file_id is not None:
            if tok.type == "link_close":
                out.append({"type": "fileAttachment", "attrs": {"attachmentId": file_id}})
                file_id = None
            continue
        match tok.type:
            case "text":
                # Plain text may hold bare URLs. Markdown semantics apply first: emphasis inside a
                # URL (`https://a.com/a*b*c`) splits the text, so the link ends where it starts.
                add_text(tok.content, bare=True)
            case "softbreak":
                add_text(" ")
            case "hardbreak":
                out.append({"type": "hardBreak"})
            case "code_inline":
                add_text(tok.content, [{"type": "code"}])
            case "strong_open":
                stack.append({"type": "bold"})
            case "em_open":
                stack.append({"type": "italic"})
            case "s_open":
                stack.append({"type": "strike"})
            case "link_open" if m := profiles.IMAGE_SRC_RE.fullmatch(
                str(tok.attrGet("href") or "")
            ):
                file_id = m.group(1)
            case "link_open":
                try:
                    stack.append(
                        {"type": "link", "attrs": {"href": profiles.href(tok.attrGet("href"))}}
                    )
                except ValueError:
                    stack.append(None)
            case "strong_close" | "em_close" | "s_close" | "link_close":
                stack.pop()
            case "image":
                # one token, its words in the children; all but an attachment image is dropped
                if profiles.IMAGE_SRC_RE.fullmatch(str(tok.attrGet("src") or "")):
                    alt = _plain(tok.children or [])
                    alt = profiles.CONTROL_RE.sub("", alt)[: profiles.MAX_ALT]
                    attrs = {"src": str(tok.attrGet("src")), **({"alt": alt} if alt else {})}
                    out.append({"type": "image", "attrs": attrs})
                else:
                    dropped = True
    _merge_text(out)
    return _trim(out, strip_text=dropped)


def _trim(nodes: list[Node], *, strip_text: bool = False) -> list[Node]:
    """Drop blank nodes at both ends; with `strip_text` also the spaces at the ends of the edge text
    nodes (after a dropped image or next to an attachment). Otherwise edge spaces are content: they
    can only come from an entity such as `&#32;`, because markdown-it already trimmed the source."""
    while nodes and _is_blank_edge(nodes[0]):
        nodes.pop(0)
    while nodes and _is_blank_edge(nodes[-1]):
        nodes.pop()
    if strip_text and nodes and nodes[0]["type"] == "text":
        nodes[0]["text"] = nodes[0]["text"].lstrip()
    if strip_text and nodes and nodes[-1]["type"] == "text":
        nodes[-1]["text"] = nodes[-1]["text"].rstrip()
    return nodes


def _paragraphs(content: list[Node]) -> list[Node]:
    """Split inline content at attachment nodes: paragraph, attachment block, paragraph, …"""
    out: list[Node] = []
    run: list[Node] = []

    split = any(n["type"] in _ATTACHMENT_NODES for n in content)

    def flush() -> None:
        if trimmed := _trim(run, strip_text=split):
            out.append({"type": "paragraph", "content": list(trimmed)})
        run.clear()

    for node in content:
        if node["type"] in _ATTACHMENT_NODES:
            flush()
            out.append(node)
        else:
            run.append(node)
    flush()
    return out


_MARK_ORDER = {"link": 0, "bold": 1, "italic": 2, "strike": 3, "code": 4}


def _is_blank_edge(node: Node) -> bool:
    return node["type"] == "hardBreak" or (node["type"] == "text" and not node["text"].strip())
