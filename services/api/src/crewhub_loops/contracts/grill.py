"""CL-245 Grill: the questions an agent puts to a person on a `grill` ticket, and the answers.

A question and its answer are ordinary comments; this is the set, in order, with its state."""

from typing import Annotated

from pydantic import Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from crewhub_loops.contracts.comments import Erased
from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.richtext import BodyInput, RichBody

QUESTION_MAX = 2000
ANSWER_MAX = 5000
MAX_QUESTIONS = 12
MAX_OPTIONS = 6
OPTION_MAX = 80
RECOMMENDED_MAX = 200


class GrillQuestionOut(Response):
    position: int
    question_comment_id: str
    question: str
    answer: str | None = None  # the text of the answer comment, once answered
    answer_comment_id: str | None = None
    answer_body: RichBody | None = (
        None  # CL-253: the answer comment's rich body (the card's editor)
    )
    answered_at: str | None = None
    sent: bool = False  # the answer reached the agent (one comment with the pairs)
    round: int = 1  # CL-272: one POST of questions is one round
    options: list[str] | None = None  # choices offered as buttons; null = free text only
    multiple: bool = False  # CL-253 2b: the person may choose several of the options
    chosen: list[str] | None = (
        None  # the labels the person chose (a LIST: a label may contain "; ")
    )
    recommended: str | None = None  # the suggested answer (one of the options, or free text)
    # CL-813: the round was withdrawn before this question was sent: no buttons, no answer, never
    # sent. Who withdrew it (id and name) and when; all null for a question that still counts.
    withdrawn_at: str | None = None
    withdrawn_by: str | None = None
    withdrawn_by_name: str | None = None
    # CL-967: the question and its answer were erased for good: the texts above are empty
    erased: Erased | None = None
    can_erase: bool = False  # the caller may erase it now
    answer_edited_at: str | None = None  # what an erase sends back, so it erases what was read


class GrillOut(Response):
    questions: list[GrillQuestionOut]
    total: int  # the questions that still count (a withdrawn one does not)
    answered: int
    unsent: int  # answered, not yet sent to the agent
    withdrawn: int = 0  # CL-813: the questions of withdrawn rounds (in `questions`, not in `total`)


class GrillResponse(Response):
    grill: GrillOut


Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=QUESTION_MAX)
]
Answer = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=ANSWER_MAX)
]


Option = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=OPTION_MAX)
]


class QuestionIn(Request):
    """A question with optional choices (offered as buttons; the person may always write their own
    answer) and an optional recommended answer (one of the choices when there are any)."""

    question: Question
    options: Annotated[list[Option], Field(min_length=2, max_length=MAX_OPTIONS)] | None = None
    recommended: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=RECOMMENDED_MAX)
        ]
        | None
    ) = None
    multiple: bool = False  # several of the options may be chosen (needs options)
    chosen: list[str] | None = (
        None  # the labels the person chose (a LIST: a label may contain "; ")
    )

    @model_validator(mode="after")
    def _multiple_needs_options(self) -> "QuestionIn":
        if self.multiple and not self.options:
            raise PydanticCustomError("multiple_needs_options", "Several choices need options")
        return self


class PostGrillRequest(Request):
    questions: Annotated[list[Question | QuestionIn], Field(min_length=1, max_length=MAX_QUESTIONS)]
    # CL-343: the person asked (`crewhub ticket ask --on`); absent = the ticket creator, if a person
    addressee: str | None = None


class AnswerSeen(Request):
    """Which saved answer a person had before them: the `answerCommentId` and `answerEditedAt` of
    the question."""

    answer_comment_id: str
    edited_at: str | None = None


class AnswerGrillRequest(BodyInput):
    """CL-253: ONE of `text` (plain, as before), `body` (the comment editor's envelope, profile
    ticket) or `bodyMarkdown`. The stored answer comment is rich when a body came; the agent's
    pairs comment stays plain text (`body_text`) as before. An attachment in the body is refused:
    an answer that is held back has no binding rule for one yet.

    A SEVERAL-CHOICE question (`multiple`) also takes `chosen`: the labels, each one of the
    question's options, no duplicates. They are kept as a list; the answer comment starts with
    them joined by `; ` and goes on with the person's own words, which are then optional (zero or
    one of text/body/bodyMarkdown)."""

    text: Answer | None = None
    chosen: Annotated[list[Option], Field(min_length=1, max_length=MAX_OPTIONS)] | None = None
    # The saved answer this one began from, null = there was none. When another one stands there
    # now, nothing is saved (`answer_changed`). Not sent: not asked.
    started_from: AnswerSeen | None = None

    @model_validator(mode="after")
    def _one_answer(self) -> "AnswerGrillRequest":
        sent = sum([self.text is not None, self.body is not None, self.body_markdown is not None])
        if sent > 1 or (sent == 0 and self.chosen is None):
            raise PydanticCustomError(
                "body_conflict", "Send one of text, body or bodyMarkdown (or chosen)"
            )
        return self
