"""Milestone descriptions (CL-37 R17): attachment-free sanitised rich text, 64 KiB.

The same rules as the release notes, from one function (`api/bodies.sanitize_body`, CL-655):
the kind `milestone_description` (caps and no attachments: `richtext/profiles.py`), the stored
envelope at most 64 KiB for JSON and Markdown alike (`ticket` allows 256 KiB)."""

from crewhub_loops.api.bodies import sanitize_body
from crewhub_loops.contracts.richtext import RichBody
from crewhub_loops.richtext.profiles import BODY_KINDS
from crewhub_loops.richtext.sanitize import Sanitized

MILESTONE_KIND = BODY_KINDS["milestone_description"]


def sanitize_description(body: RichBody | None, markdown: str | None) -> Sanitized | None:
    """The sanitised description of a create or a PATCH, or `None` when the request carries none."""
    return sanitize_body(
        MILESTONE_KIND, body, markdown, field="descriptionMarkdown", recheck_stored=True
    )
