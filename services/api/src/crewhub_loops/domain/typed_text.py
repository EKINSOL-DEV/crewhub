"""CL-624 step 3: a TYPED comment, ticket body or ticket title that the one rule refuses.

The rule is `agent_validation.text_key_kind` (the judge the redactor of copied text uses too). This
module turns a request's TYPED fields into the check a write road runs (`check_typed`), runs it at
the right moment (`judged_last`), and raises the ONE refusal (`TypedTextRefusedError`): 422
`text_key_like`, whose sentence and detail name the KIND of what matched and the PLACE (the field,
and where in a rich body), never the matched text, its length, its first characters or its position.

Where it runs (the lead's ruling, round 2): a route that takes typed text builds the check from the
REQUEST's fields only and hands it, as the keyword-only `check_typed`, to the ONE domain function
that owns the write's transaction. That function enters `judged_last(check_typed)` right after
`write_tx` in the same `with`, so the check is the LAST thing of the transaction's body: every
answer the request got before this change (400, 403, 404, 409, from the function itself, its hooks
and the events it emits) comes first, and a refusal rolls the WHOLE transaction back (its rows,
history, events, deliveries, counters and attachment bindings; `write_tx` runs the automations and
notifies the bus only after a body that raised nothing). Until that rollback the typed text stands
in the open transaction; nothing of it is committed. The shared inner functions
(`create_comment_in_tx`, `update_comment_in_tx`, `create_ticket_in_tx`) never take the check, and an
AUTOMATIC writer (the grill summary, the release carrier, the automations, the hourly ticket check,
a plugin's comment, the postman, the tutorial, the seed) never passes it: it can never be refused.
"""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.agent_validation import TEXT_KEY_KINDS, text_key_kind
from crewhub_loops.domain.common import CheckTyped
from crewhub_loops.domain.common import (
    judged_last as judged_last,  # re-exported: the routes' docs name it here
)
from crewhub_loops.richtext.sanitize import _TEXT_BLOCKS, _inline_text

# The places, in the FIXED order a refusal names one when several hit: the field first, then where
# in it (the `body_text` net comes after every specific part), then the kind (`TEXT_KEY_KINDS`,
# gathered over EVERY piece of that place).
FIELDS = ("title", "description", "comment", "question", "answer")
PARTS = ("text", "link", "image_text", "file_name")

_FIELD_WORDS = {
    "title": "The title",
    "description": "The description",
    "comment": "The comment",
    "question": "The question",
    "answer": "The answer",
}
_PART_WORDS = {
    "text": "",
    "link": " in a link",
    "image_text": " in an image's text",
    "file_name": " in an attached file's name",
}
_KIND_WORDS = {
    "own_key": "one of this app's own keys",
    "vendor_key": "a key of another service",
    "sign_in_token": "a sign-in token",
    "secret_run": "a long run of letters and digits that looks like a secret",
}
assert set(_KIND_WORDS) == set(TEXT_KEY_KINDS)

# The attribute names of a rich body that a CLIENT sets and a reader sees, judged by the rule. An
# explicit list: a new attribute is a decision. Server-owned ones (`src` of an attachment image,
# `attachmentId`) are not listed: they cannot hold typed text. A file's `name` is filled in by the
# server from the upload, and a person chose it: it is judged as the place `file_name`.
_MARK_ATTRS = {"link": ("href", "link")}
_NODE_ATTRS = {"image": ("alt", "image_text"), "fileAttachment": ("name", "file_name")}


class TypedTextRefusedError(ApiError):
    """THE refusal of a typed text: always 422 `text_key_like` with `{field, part, kind}` in fixed
    words. Raised only by the callback `check_typed` builds; mapped only to that answer."""

    def __init__(self, field: str, part: str, kind: str) -> None:
        super().__init__(
            "text_key_like",
            f"{_FIELD_WORDS[field]} holds {_KIND_WORDS[kind]}{_PART_WORDS[part]}. Remove it and"
            " send again: a key or a token never belongs in a ticket.",
            {"field": field, "part": part, "kind": kind},
            status=422,
        )


@dataclass(frozen=True)
class Typed:
    """One piece of typed text and its place. `net`: the whole `body_text`, judged after every
    specific part (it holds image texts and file names too, so it must never name their place)."""

    field: str
    part: str
    text: str
    net: bool = False


def plain(field: str, *texts: str | None) -> list[Typed]:
    """Typed plain text (a title, a question, an option, a quick ask's text, a plain answer)."""
    return [Typed(field, "text", text) for text in texts if text]


def rich(field: str, doc: Mapping[str, Any] | None, body_text: str) -> list[Typed]:
    """A sanitised rich body: its text blocks (inline text joined as `body_text` joins it), every
    listed attribute (`_MARK_ATTRS`, `_NODE_ATTRS`), and `body_text` itself as the last net (so a
    text the walk would miss is still judged, as the place `text`, after every specific part)."""
    out: list[Typed] = []

    def walk(node: Any) -> None:
        if not isinstance(node, Mapping):
            return
        ntype = node.get("type")
        attrs = node.get("attrs") or {}
        if ntype in _NODE_ATTRS:
            name, part = _NODE_ATTRS[ntype]
            if isinstance(attrs.get(name), str):
                out.append(Typed(field, part, attrs[name]))
        if ntype in _TEXT_BLOCKS:
            out.append(Typed(field, "text", _inline_text(node)))
        for mark in node.get("marks") or []:
            if isinstance(mark, Mapping) and mark.get("type") in _MARK_ATTRS:
                name, part = _MARK_ATTRS[str(mark["type"])]
                value = (mark.get("attrs") or {}).get(name)
                if isinstance(value, str):
                    out.append(Typed(field, part, value))
        for child in node.get("content") or []:
            walk(child)

    walk(doc)
    return [*out, Typed(field, "text", body_text, net=True)]


def check_typed(items: Iterable[Typed]) -> CheckTyped:
    """The callback a route hands to the domain function that owns the write's transaction: it
    judges `items` (taken from the REQUEST's fields alone; it closes over nothing else) and raises
    `TypedTextRefusedError` for the first PLACE that hits, in the fixed order (field, then part, the
    net last), naming the first kind of `TEXT_KEY_KINDS` found over ALL the pieces of that place.

    `copied` (given by the domain function, which knows the stored question): texts that are COPIED,
    not typed: a plain piece that is exactly one of them is not judged (a single-choice grill button
    sends the stored option label as the answer's text)."""

    def place(t: Typed) -> tuple[int, int]:
        return (FIELDS.index(t.field), len(PARTS) if t.net else PARTS.index(t.part))

    ordered = tuple(sorted(items, key=place))

    def check(copied: Collection[str] = ()) -> None:
        places: dict[tuple[int, int], set[str]] = {}
        for item in ordered:
            if item.part == "text" and not item.net and item.text.strip() in copied:
                continue
            kind = text_key_kind(item.text)
            if kind is not None:
                places.setdefault(place(item), set()).add(kind)
        if places:
            first = min(places)
            item = next(t for t in ordered if place(t) == first)
            kinds = places[first]
            raise TypedTextRefusedError(
                item.field, item.part, next(k for k in TEXT_KEY_KINDS if k in kinds)
            )

    return check
