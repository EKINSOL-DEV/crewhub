"""CL-267: the quick-ask receiver "the Inbox" has a neutral wire token, `inbox`; the old word `g-man` stays accepted for one release."""

from crewhub_loops.domain.projects import INBOX_SLUG, quick_ask_slug


def test_both_wire_words_are_the_inbox_and_any_other_target_is_a_slug() -> None:
    assert (
        quick_ask_slug("inbox") == quick_ask_slug("g-man") == INBOX_SLUG
    )  # "g-man": REMOVE next release
    assert (
        quick_ask_slug("crewhub-loops") == "crewhub-loops"
    )  # a project slug passes through untouched
