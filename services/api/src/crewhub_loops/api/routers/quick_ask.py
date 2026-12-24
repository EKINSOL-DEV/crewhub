"""Dashboard quick-ask (PLAN §2): a `question` ticket assigned to the target's lead.

Optional `attachmentIds` (T37) are the caller's uploaded drafts: images are appended to the body as
image nodes, every id is bound to the new ticket in the same transaction.
"""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import ticket_detail
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.tickets import QuickAskRequest, TicketResponse
from crewhub_loops.domain import typed_text
from crewhub_loops.domain.projects import get_project, quick_ask_slug
from crewhub_loops.domain.tickets import create_ticket, plain_doc
from crewhub_loops.domain.tx import Tx
from crewhub_loops.richtext.sanitize import RichTextError, sanitize_envelope, to_api_error
from crewhub_loops.uploads import attachment_hook, bind
from crewhub_loops.uploads.sniff import IMAGE_MIMES

MOUNT_ORDER = 480  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")

TITLE_MAX = 200


def _title(text: str) -> str:
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return first if len(first) <= TITLE_MAX else first[: TITLE_MAX - 1] + "…"


@router.post("/quick-ask", status_code=201)
def quick_ask(
    state: StateDep,
    body: QuickAskRequest,
    principal: Annotated[Principal, Depends(require_human)],
) -> TicketResponse:
    text = body.text.strip()
    if not text:
        raise ApiError("validation_error", "Text must not be blank", {"field": "text"})
    # `inbox` (and the old word `g-man`, one more release) is the Inbox by its slug, so changing
    # the Inbox lead never breaks it
    slug = quick_ask_slug(body.target)
    project = get_project(state.db, slug)
    ids = list(dict.fromkeys(body.attachment_ids))
    envelope = plain_doc(text)
    for attachment_id in ids:
        found = state.db.query_one(
            "SELECT mime FROM attachments WHERE id = ? AND deleted_at IS NULL", (attachment_id,)
        )
        if found is None:
            raise ApiError("attachment_foreign", "Unknown attachment", {"id": attachment_id})
        if found["mime"] in IMAGE_MIMES:
            node: dict[str, Any] = {
                "type": "image",
                "attrs": {"src": f"/api/attachments/{attachment_id}/raw"},
            }
            envelope["doc"]["content"].append(node)
    try:  # the hook fills width/height from the row and refuses a draft that is not the caller's
        sanitized = sanitize_envelope(envelope, hook=attachment_hook(state.db, principal.id, None))
    except RichTextError as exc:
        raise to_api_error(exc) from exc

    def bind_attachments(tx: Tx, ticket: sqlite3.Row) -> None:
        bind(tx, str(ticket["id"]), None, ids, principal)

    row = create_ticket(
        state.db,
        state.bus,
        actor_id=principal.id,
        project=slug,
        title=_title(text),
        body=sanitized.envelope,
        body_text=sanitized.body_text,
        kind="question",
        assignee_id=str(project["lead_id"]),
        quick_ask=True,
        extra=bind_attachments,
        # the person's text is the title AND the body: one check (images carry no typed text here)
        check_typed=typed_text.check_typed(typed_text.plain("question", text)),
    )
    return TicketResponse(ticket=ticket_detail(state.db, row, principal))
