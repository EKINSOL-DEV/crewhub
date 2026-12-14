"""Request bodies to stored rich text: `body` (TipTap envelope) or `bodyMarkdown`, sanitised."""

from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.richtext import BodyInput, RichBody
from crewhub_loops.domain.tx import dumps
from crewhub_loops.richtext.markdown_in import markdown_to_doc
from crewhub_loops.richtext.profiles import TICKET, BodyKind, Profile
from crewhub_loops.richtext.sanitize import (
    AttachmentHook,
    RichTextError,
    Sanitized,
    refuse_attachments,
    sanitize_doc,
    sanitize_envelope,
    to_api_error,
)

MAX_MARKDOWN_BYTES = 64 * 1024  # the conversion of a pathological 200 KB input takes seconds


def sanitize_input(
    body: BodyInput, *, hook: AttachmentHook | None = None, profile: Profile = TICKET
) -> Sanitized | None:
    """The sanitised body, or `None` when the request carried neither field. `profile` is the
    caps of the owner of the text (a report has its own, CL-498); the nodes are the ticket's."""
    if body.body_markdown is not None and len(body.body_markdown.encode()) > MAX_MARKDOWN_BYTES:
        raise ApiError(
            "validation_error",
            "bodyMarkdown is too long",
            {"field": "bodyMarkdown", "maxBytes": MAX_MARKDOWN_BYTES},
        )
    try:
        if body.body is not None:
            return sanitize_envelope(body.body.model_dump(mode="json"), hook=hook, profile=profile)
        if body.body_markdown is not None:
            return sanitize_doc(markdown_to_doc(body.body_markdown), hook=hook, profile=profile)
    except RichTextError as exc:
        raise to_api_error(exc) from exc
    return None


def sanitize_body(
    kind: BodyKind,
    body: RichBody | None,
    markdown: str | None,
    *,
    hook: AttachmentHook | None = None,
    field: str = "bodyMarkdown",
    recheck_stored: bool = False,
) -> Sanitized | None:
    """CL-655: a body (a TipTap envelope) or a Markdown text of ONE kind becomes a sanitised
    document, or `None` when the request carried neither. The kind gives the caps
    (`kind.profile`) and, for a kind that takes no attachment, the hook that refuses every
    attachment node (`attachment_foreign:<kind>`); a kind that takes attachments gets the
    caller's `hook`. A Markdown text over the kind's byte cap is a 400 `validation_error` on
    `field` (the request's own field name).

    `recheck_stored`: the envelope that will be STORED (`{"v":1,...}`, compact UTF-8) is
    measured again against the kind's cap and refused as `richtext_invalid` (path `doc`, reason
    `size`). Release notes and a milestone description do that; a ticket body (256 KiB) never
    did, and a body within the wrapper's few bytes of that cap must stay accepted."""
    if hook is None and not kind.attachments:
        hook = refuse_attachments(kind)
    cap = kind.profile.max_bytes
    try:
        if body is not None:
            result = sanitize_envelope(
                body.model_dump(mode="json"), hook=hook, profile=kind.profile
            )
        elif markdown is not None:
            if len(markdown.encode()) > cap:
                raise ApiError(
                    "validation_error",
                    f"{field} is too long",
                    {"field": field, "maxBytes": cap},
                )
            result = sanitize_doc(markdown_to_doc(markdown), hook=hook, profile=kind.profile)
        else:
            return None
    except RichTextError as exc:
        raise to_api_error(exc) from exc
    if recheck_stored and result.envelope is not None:
        if len(dumps(result.envelope).encode()) > cap:
            raise to_api_error(RichTextError("doc", "size"))
    return result


def require_sanitized(
    body: BodyInput, *, hook: AttachmentHook | None = None, profile: Profile = TICKET
) -> Sanitized:
    """The sanitised body of a comment: required, and not empty."""
    sanitized = sanitize_input(body, hook=hook, profile=profile)
    if sanitized is None or sanitized.envelope is None:
        raise ApiError("validation_error", "A comment needs a body", {"field": "body"})
    return sanitized


def require_body(
    body: BodyInput, *, hook: AttachmentHook | None = None
) -> tuple[dict[str, Any], str]:
    """(envelope, plain text) for a comment: a body is required and must not be empty."""
    sanitized = require_sanitized(body, hook=hook)
    assert sanitized.envelope is not None
    return sanitized.envelope, sanitized.body_text
