"""CL-223 step 1: the closed words an executor may send with a failure to say why an identity check
did not succeed (`meReason`), and which failure code each belongs to.

An advisory claim of the executor, never proof: the server validates the word and the pair, drops
anything else, stores it with the action's result and shows it only inside `residue`. No gate reads
it."""

# the identity call did not succeed (v3 precedence rule 1)
UNPROVEN_WORDS = frozenset({"api_unreachable", "api_refused", "key_unavailable", "cli_failed"})
ME_REASONS = UNPROVEN_WORDS | {"response_malformed", "other_principal"}
_CODE_OF = {
    **dict.fromkeys(UNPROVEN_WORDS, "identity_unproven"),
    "response_malformed": "verification_failed",  # rule 2: a successful call, an unusable answer
    "other_principal": "identity_mismatch",  # rule 3: a successful call, another principal
}


def accepted(code: str | None, word: object) -> str | None:
    """The word, only when it is a string of the closed set AND belongs to this failure code."""
    if isinstance(word, str) and code is not None and _CODE_OF.get(word) == code:
        return word
    return None
