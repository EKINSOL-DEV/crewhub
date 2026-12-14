"""Server-side allowlist sanitiser for the TipTap JSON envelope (PLAN §1, §2a).

The server rebuilds every node from scratch and keeps only `type`, `content`, `text`, `marks` and
the profile's allowlisted attrs. An unknown attr is dropped silently; an unknown node or mark type,
a structure the profile forbids, a bad `src`/`href`, or a cap breach raises `RichTextError`, which
`to_api_error` maps to 400 `richtext_invalid` (`detail.reason`, `detail.path`).

Attachment nodes go through a hook (`AttachmentHook`): the uploads module (T6) supplies the row
lookup and returns the trusted attrs (`src`, `width`, `height` for an image; `name`, `size`, `mime`
for a file). It raises `RichTextError` for an id that is not the caller's or not on the ticket.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.richtext.profiles import (
    CONTROL_RE,
    IMAGE_SRC_RE,
    TICKET,
    BodyKind,
    NodeSpec,
    Profile,
)

Doc = dict[str, Any]


class RichTextError(Exception):
    """`path` is a pointer like `doc.content[2].content[0]`; `reason` a short machine code
    (`type:<name>`, `structure:<parent>><child>`, `depth`, `size`, `text`, `src`, `href`,
    `attachments`, …)."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class AttachmentRef:
    """What the hook sees: the attachment id taken from the node and the client-owned attrs
    (`src`, `alt` for an image; `attachmentId` for a file) after validation."""

    kind: Literal["image", "file"]
    attachment_id: str
    attrs: Mapping[str, Any]


# Returns the server-owned attrs (image: `src`, `width`, `height`; file: `name`, `size`, `mime`),
# merged over the client-owned ones. The sanitiser validates the merge and refuses a result that
# names another attachment. Without a hook only the client-owned attrs are kept.
AttachmentHook = Callable[[AttachmentRef], Mapping[str, Any]]


def refuse_attachments(kind: BodyKind) -> AttachmentHook:
    """The hook of a kind that takes no attachment (`BodyKind.attachments` is False): every
    attachment node is refused as `attachment_foreign:<kind name>`. The one place that rule is
    written."""
    assert not kind.attachments, f"{kind.name} takes attachments: it has a hook of its own"

    def refuse(_: AttachmentRef) -> Mapping[str, Any]:
        raise RichTextError("attachment", f"attachment_foreign:{kind.name}")

    return refuse


@dataclass(frozen=True)
class Sanitized:
    doc: Doc | None  # None: empty document (stored as NULL)
    body_text: str
    attachment_ids: tuple[str, ...]  # first-seen order, unique
    tasks_done: int
    tasks_total: int
    size: int

    @property
    def envelope(self) -> Doc | None:
        if self.doc is None:
            return None
        return {"v": 1, "profile": TICKET.name, "doc": self.doc}


def to_api_error(exc: RichTextError) -> ApiError:
    if exc.reason.startswith("attachment_foreign"):
        return ApiError("attachment_foreign", detail={"reason": exc.reason, "path": exc.path})
    return ApiError(
        "richtext_invalid", "Invalid rich text", {"reason": exc.reason, "path": exc.path}
    )


def _json_bytes(doc: object) -> int:
    try:
        return len(
            json.dumps(doc, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
        )
    except RecursionError as exc:
        raise RichTextError("doc", "depth") from exc
    except UnicodeEncodeError as exc:
        raise RichTextError("doc", "encoding") from exc
    except (TypeError, ValueError) as exc:
        raise RichTextError("doc", "json") from exc


def _attrs(
    attrs_in: Any, spec: NodeSpec, path: str, *, only: frozenset[str] | None = None
) -> dict[str, Any]:
    src: Mapping[str, Any] = attrs_in if isinstance(attrs_in, dict) else {}
    out: dict[str, Any] = {}
    for name, validate in spec.attrs.items():
        if only is not None and name not in only:
            continue
        if name not in src or src[name] is None:
            continue
        try:
            value = validate(src[name])
        except ValueError as exc:
            raise RichTextError(f"{path}.attrs.{name}", str(exc)) from exc
        if value is not None:
            out[name] = value
    for name in spec.required:
        if name not in out:
            raise RichTextError(f"{path}.attrs.{name}", "required")
    return out


def sanitize_doc(
    doc: object, *, hook: AttachmentHook | None = None, profile: Profile = TICKET
) -> Sanitized:
    """Validate and rebuild a TipTap `doc` node (not the envelope)."""
    size = _json_bytes(doc)
    if size > profile.max_bytes:
        raise RichTextError("doc", "size")
    if not isinstance(doc, dict) or doc.get("type") != "doc":
        raise RichTextError("doc", "type:root")

    text_len = 0
    attachment_ids: list[str] = []
    attachment_nodes = 0
    table_cells = 0
    tasks_done = tasks_total = 0

    def marks_of(marks_in: Any, path: str) -> list[dict[str, Any]]:
        if not isinstance(marks_in, list):
            return []
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for i, mark in enumerate(marks_in):
            mpath = f"{path}.marks[{i}]"
            if not isinstance(mark, dict):
                raise RichTextError(mpath, "type:mark")
            mtype = mark.get("type")
            if not isinstance(mtype, str) or mtype not in profile.marks:
                raise RichTextError(mpath, f"type:{mtype}")
            if mtype in seen:
                continue
            seen.add(mtype)
            entry: dict[str, Any] = {"type": mtype}
            attrs = _attrs(mark.get("attrs"), profile.marks[mtype], mpath)
            if attrs:
                entry["attrs"] = attrs
            out.append(entry)
        return out

    def attachment_attrs(ntype: str, attrs: dict[str, Any], path: str) -> dict[str, Any]:
        nonlocal attachment_nodes
        attachment_nodes += 1
        if attachment_nodes > profile.max_attachments:
            raise RichTextError(path, "attachments")
        if ntype == "image":
            match = IMAGE_SRC_RE.fullmatch(attrs["src"])
            assert match is not None  # the src validator ran
            aid = match.group(1)
        else:
            aid = attrs["attachmentId"]
        if hook is not None:
            kind: Literal["image", "file"] = "image" if ntype == "image" else "file"
            merged = {**attrs, **hook(AttachmentRef(kind, aid, dict(attrs)))}
            attrs = _attrs(merged, profile.nodes[ntype], path)
            if ntype == "image":
                again = IMAGE_SRC_RE.fullmatch(attrs["src"])
                same = again is not None and again.group(1) == aid
            else:
                same = attrs["attachmentId"] == aid
            if not same:
                raise RichTextError(f"{path}.attrs", "attachment_id")
        if aid not in attachment_ids:
            attachment_ids.append(aid)
        return attrs

    def walk(node: Any, path: str, depth: int, parent: str | None) -> Doc | None:
        nonlocal text_len, tasks_done, tasks_total, table_cells
        if depth > profile.max_depth:
            raise RichTextError(path, "depth")
        if not isinstance(node, dict):
            raise RichTextError(path, "type:node")
        ntype = node.get("type")
        if not isinstance(ntype, str) or ntype not in profile.nodes:
            raise RichTextError(path, f"type:{ntype}")
        if parent is not None and ntype not in profile.children.get(parent, frozenset()):
            raise RichTextError(path, f"structure:{parent}>{ntype}")

        if ntype in ("tableCell", "tableHeader"):
            table_cells += 1
            if table_cells > profile.max_table_cells:
                raise RichTextError(path, "table_size")
        out: Doc = {"type": ntype}
        spec = profile.nodes[ntype]
        attrs = _attrs(node.get("attrs"), spec, path, only=spec.client)
        if ntype in profile.attachment_nodes:
            attrs = attachment_attrs(ntype, attrs, path)
        if attrs:
            out["attrs"] = attrs

        if ntype == "text":
            text = node.get("text")
            if not isinstance(text, str) or text == "":
                raise RichTextError(path, "text")
            if CONTROL_RE.search(text):
                raise RichTextError(path, "control")
            text_len += len(text)
            if text_len > profile.max_text:
                raise RichTextError("doc", "text")
            out["text"] = text
            marks = marks_of(node.get("marks"), path)
            if marks and parent in profile.markless_parents:
                raise RichTextError(path, f"structure:{parent}>marks")
            if marks:
                out["marks"] = marks
        elif node.get("marks"):
            raise RichTextError(path, f"structure:{ntype}>marks")

        content = node.get("content")
        if content:
            if not isinstance(content, list) or ntype not in profile.children:
                raise RichTextError(path, f"structure:{ntype}")
            children = [
                walk(child, f"{path}.content[{i}]", depth + 1, ntype)
                for i, child in enumerate(content)
            ]
            kept = [child for child in children if child is not None]
            if kept:
                out["content"] = kept
        if ntype in profile.paragraph_first:
            first = out.get("content", [{"type": "paragraph"}])[0]["type"]
            if first != "paragraph":
                raise RichTextError(path, f"structure:{ntype}>first:{first}")
            out.setdefault("content", [{"type": "paragraph"}])
        if ntype in profile.non_empty and "content" not in out:
            return None
        if ntype == "taskItem":
            tasks_total += 1
            tasks_done += bool(attrs.get("checked"))
        return out

    rebuilt = walk(doc, "doc", 0, None)
    assert rebuilt is not None  # `doc` is never in `non_empty`
    body_text = doc_text(rebuilt)
    empty = not body_text and not attachment_ids and tasks_total == 0
    return Sanitized(
        doc=None if empty else rebuilt,
        body_text=body_text,
        attachment_ids=tuple(attachment_ids),
        tasks_done=tasks_done,
        tasks_total=tasks_total,
        size=size,
    )


def sanitize_envelope(
    raw: object, *, hook: AttachmentHook | None = None, profile: Profile = TICKET
) -> Sanitized:
    """Validate `{v, profile, doc}`, sanitise `doc` and return the result (`.envelope` rewraps)."""
    if not isinstance(raw, dict):
        raise RichTextError("", "type:envelope")
    version = raw.get("v")
    if type(version) is not int or version != 1:
        raise RichTextError("v", "version")
    if raw.get("profile") != profile.name:
        raise RichTextError("profile", "profile")
    return sanitize_doc(raw.get("doc"), hook=hook, profile=profile)


_TEXT_BLOCKS = frozenset({"paragraph", "heading", "codeBlock"})


def _inline_text(node: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for child in node.get("content") or []:
        if child.get("type") == "hardBreak":
            parts.append("\n")
        else:
            parts.append(child.get("text") or "")
    return "".join(parts)


def doc_text(doc: object) -> str:
    """Plain text of a (sanitised) doc for search (`body_text`): one line per text block, list item
    and attachment (alt text / file name); inline text is concatenated without extra spaces."""
    lines: list[str] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        ntype = node.get("type")
        attrs = node.get("attrs") or {}
        if ntype in _TEXT_BLOCKS:
            text = _inline_text(node).strip()
            if text:
                lines.append(text)
        elif ntype == "image":
            if attrs.get("alt"):
                lines.append(attrs["alt"])
        elif ntype == "fileAttachment":
            if attrs.get("name"):
                lines.append(attrs["name"])
        else:
            for child in node.get("content") or []:
                walk(child)

    walk(doc)
    return "\n".join(lines)
