"""The pure text helpers every delivery line shares (CL-592.4).

A leaf: it imports nothing of the delivery engine, so a kind can use it without a cycle."""

import unicodedata


def one_line(text: str) -> str:
    """Every line and paragraph separator (`Zl`, `Zp`) and every control, format (bidi overrides),
    surrogate, private-use or unassigned character becomes one space; nothing is deleted, so
    `a<U+202E>b` reads `a b`. Normal Unicode text is kept."""
    return "".join(
        " " if unicodedata.category(c) in ("Zl", "Zp") or unicodedata.category(c)[0] == "C" else c
        for c in text
    )


# CL-370: the fallback for a lead that has no skill (or has not read it): the line that
# hands a ticket over also says where the work is reported. Fixed words, no stored text.
# The client takes a line of at most 400 characters (clients/crewhub.py MAX_LINE), so it
# is added only when the whole line still fits; a long title or project name leaves it
# out and the lead's skill says the same.
WORKFLOW_SENTENCE = (
    "Work it ON the ticket: move it to in_progress, put the result as a comment,"
    " then move it to review (never done)."
)
MAX_DELIVERY_LINE = 400


def with_workflow(line: str) -> str:
    longer = f"{line}. {WORKFLOW_SENTENCE}"
    return longer if len(longer) <= MAX_DELIVERY_LINE else line
