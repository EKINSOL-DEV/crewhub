"""Rich-text bodies and system-comment bodies (PLAN §1, frozen).

Stored and served body envelope: `{"v":1,"profile":"ticket","doc":<TipTap JSON>}`.
A system comment body has no `doc`: `{"v":1,"system":{"code","lead","detail"}}`.
"""

from typing import Any, Literal

from pydantic import model_validator
from pydantic_core import PydanticCustomError

from crewhub_loops.contracts.common import Request, Response, SystemCode


class RichBody(Response):
    v: Literal[1] = 1
    profile: Literal["ticket"] = "ticket"
    doc: dict[str, Any]


class SystemCommentInfo(Response):
    code: SystemCode
    lead: str
    detail: str | None = None


class SystemCommentBody(Response):
    v: Literal[1] = 1
    system: SystemCommentInfo


class BodyInput(Request):
    """Mixin for requests taking `body` (TipTap envelope) **or** `bodyMarkdown`.

    Sending both is a 400 `body_conflict` (the validation handler maps the error type).
    """

    body: RichBody | None = None
    body_markdown: str | None = None

    @model_validator(mode="after")
    def _one_body(self) -> "BodyInput":
        if self.body is not None and self.body_markdown is not None:
            raise PydanticCustomError("body_conflict", "Send either body or bodyMarkdown, not both")
        return self


class LinkTarget(Request):
    """Exactly one form: pasted `text`, or an explicit `type` + `ref`."""

    text: str | None = None
    type: str | None = None
    ref: str | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "LinkTarget":
        by_text = self.text is not None
        by_ref = self.type is not None and self.ref is not None
        if by_text == by_ref or (self.type is None) != (self.ref is None):
            raise ValueError("send either text, or type and ref")
        return self
