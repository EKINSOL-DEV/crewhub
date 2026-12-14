"""CL-655 (step 1): every kind of rich-text body is ONE entry of `richtext.profiles.BODY_KINDS`. The table is pinned (a changed cap or a kind that starts to take
attachments is a decision, not a drift) and every kind that takes none refuses an attachment node as `attachment_foreign:<name>` with the same path. In memory."""

from collections.abc import Callable
from typing import Any

import pytest

from crewhub_loops.api import bodies
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import grill as grill_router
from crewhub_loops.api.routers import releases as releases_router
from crewhub_loops.contracts.releases import PatchReleaseRequest
from crewhub_loops.contracts.richtext import BodyInput, RichBody
from crewhub_loops.domain import milestone_text, ticket_template_store
from crewhub_loops.domain.tx import dumps
from crewhub_loops.richtext import sanitize
from crewhub_loops.richtext.profiles import BODY_KINDS
from crewhub_loops.richtext.sanitize import RichTextError, refuse_attachments, sanitize_doc

KIB = 1024
# kind: (max_bytes, max_attachments, takes attachments)
TABLE = {
    "ticket": (256 * KIB, 50, True),
    "report": (64 * KIB, 10, True),
    "report_comment": (64 * KIB, 5, True),
    "release_notes": (64 * KIB, 50, False),
    "milestone_description": (64 * KIB, 50, False),
    "ticket_template": (64 * KIB, 50, False),
    "grill_answer": (256 * KIB, 50, False),
}
IMAGE_DOC = {
    "type": "doc",
    "content": [{"type": "image", "attrs": {"src": "/api/attachments/at_ABCDEFGHJKMN/raw"}}],
}


def test_the_body_kinds_are_the_table() -> None:
    assert {
        name: (kind.profile.max_bytes, kind.profile.max_attachments, kind.attachments)
        for name, kind in BODY_KINDS.items()
    } == TABLE
    assert all(
        kind.name == name and kind.profile.name == "ticket" for name, kind in BODY_KINDS.items()
    )


@pytest.mark.parametrize("name", [n for n, row in TABLE.items() if not row[2]])
def test_a_kind_without_attachments_refuses_an_attachment_node_with_its_own_name(name: str) -> None:
    kind = BODY_KINDS[name]
    with pytest.raises(RichTextError) as refused:
        sanitize_doc(IMAGE_DOC, hook=refuse_attachments(kind), profile=kind.profile)
    assert (refused.value.path, refused.value.reason) == (
        "attachment",
        f"attachment_foreign:{name}",
    )


# ---- through the PRODUCTION helpers (the call site's own function), so a caller that picks the wrong profile or drops its hook fails here


def envelope(doc: dict[str, Any]) -> dict[str, Any]:
    return {"v": 1, "profile": "ticket", "doc": doc}


def rich(doc: dict[str, Any]) -> RichBody:
    body = BodyInput(body=envelope(doc)).body  # type: ignore[arg-type]
    assert body is not None
    return body


def doc_of(n: int) -> dict[str, Any]:
    """A heading (a template needs a section) and a paragraph of `n` ASCII characters."""
    text = lambda t: [{"type": "text", "text": t}]  # noqa: E731
    return {
        "type": "doc",
        "content": [
            {"type": "heading", "attrs": {"level": 2}, "content": text("H")},
            {"type": "paragraph", "content": text("z" * n)},
        ],
    }


def stored_bytes(doc: dict[str, Any]) -> int:
    return len(dumps(envelope(doc)).encode())


# kind -> (the production call on a doc, what the cap measures: the stored envelope, or the doc as the sanitiser measures it)
SHORT_CALLS: dict[str, tuple[Callable[[dict[str, Any]], Any], Callable[[dict[str, Any]], int]]] = {
    "release_notes": (
        lambda doc: releases_router._notes(PatchReleaseRequest(revision=1, body=envelope(doc))),  # type: ignore[arg-type]
        stored_bytes,
    ),
    "milestone_description": (
        lambda doc: milestone_text.sanitize_description(rich(doc), None),
        stored_bytes,
    ),
    "ticket_template": (
        lambda doc: ticket_template_store.clean(rich(doc), {}, []),
        sanitize._json_bytes,
    ),
}


@pytest.mark.parametrize("name", SHORT_CALLS)
def test_a_64_kib_body_is_accepted_at_the_cap_and_refused_one_byte_over_by_its_own_call_site(
    name: str,
) -> None:
    call, measure = SHORT_CALLS[name]
    cap = BODY_KINDS[name].profile.max_bytes
    n = cap - measure(doc_of(0))
    assert measure(doc_of(n)) == cap and measure(doc_of(n + 1)) == cap + 1
    call(doc_of(n))  # at the cap: accepted
    with pytest.raises(ApiError) as refused:
        call(doc_of(n + 1))
    assert (refused.value.code, refused.value.detail) == (
        "richtext_invalid",
        {"reason": "size", "path": "doc"},
    )


@pytest.mark.parametrize(
    ("name", "call", "field"),
    [
        (
            "release_notes",
            lambda md: releases_router._notes(PatchReleaseRequest(revision=1, bodyMarkdown=md)),  # type: ignore[call-arg]
            "bodyMarkdown",
        ),
        (
            "milestone_description",
            lambda md: milestone_text.sanitize_description(None, md),
            "descriptionMarkdown",
        ),
    ],
)
def test_a_markdown_one_byte_over_the_cap_is_a_validation_error_on_the_requests_own_field(
    name: str, call: Callable[[str], Any], field: str
) -> None:
    cap = BODY_KINDS[name].profile.max_bytes
    with pytest.raises(ApiError) as refused:
        call("m" * (cap + 1))
    assert refused.value.code == "validation_error"
    assert refused.value.detail == {"field": field, "maxBytes": cap}


IMAGE_BODY = {"type": "doc", "content": [IMAGE_DOC["content"][0]]}  # type: ignore[index]
CALL_SITES: dict[str, Callable[[], Any]] = {
    "release_notes": lambda: releases_router._notes(
        PatchReleaseRequest(revision=1, body=envelope(IMAGE_BODY))  # type: ignore[arg-type]
    ),
    "milestone_description": lambda: milestone_text.sanitize_description(rich(IMAGE_BODY), None),
    "ticket_template": lambda: ticket_template_store.clean(rich(IMAGE_BODY), {}, []),
    # the answer route's own hook (the endpoint passes it to `sanitize_input`)
    "grill_answer": lambda: bodies.sanitize_input(
        BodyInput(body=envelope(IMAGE_BODY)),  # type: ignore[arg-type]
        hook=grill_router._REFUSE_ATTACHMENTS,
    ),
}


@pytest.mark.parametrize("name", CALL_SITES)
def test_an_attachment_is_refused_with_the_exact_reason_through_each_call_sites_own_function(
    name: str,
) -> None:
    with pytest.raises(ApiError) as refused:
        CALL_SITES[name]()
    assert (refused.value.code, refused.value.detail) == (
        "attachment_foreign",
        {"reason": f"attachment_foreign:{name}", "path": "attachment"},
    )
