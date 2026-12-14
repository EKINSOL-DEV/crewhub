"""Text that agents and the probe send us: control/bidi characters and key-shaped strings.

The patterns are escapes on purpose (`re` reads `\\uXXXX` itself): no invisible character lives in
the source of this module or of any test.
"""

import re

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES

# C0/C1 controls, zero-width and bidi controls, line/paragraph separators, BOM
BAD_CHARS = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)
# CL-610.12: one of the product's own tokens, read from the ONE table of their prefixes
# (`auth/token_shapes.py`: agent key, terminal login, host key, setup code, and any kind added
# there later) plus 8 body characters: a cut or partial token is caught too.
if not TOKEN_PREFIXES or not all(TOKEN_PREFIXES.values()):
    # an empty table (or an empty prefix) would turn the rule below into "any 8 characters"
    raise RuntimeError("auth/token_shapes.TOKEN_PREFIXES must hold at least one non-empty prefix")
KEY_LIKE = re.compile(
    "(?:" + "|".join(re.escape(prefix) for prefix in TOKEN_PREFIXES.values()) + ")[A-Za-z0-9_-]{8,}"
)


def has_key(value: str) -> bool:
    return KEY_LIKE.search(value) is not None


SHOWN_MAX = 120  # CL-692: a typed value printed in a line the product speaks is cut to this many


def shown(value: str, limit: int = SHOWN_MAX) -> str:
    """CL-692: a typed value as a line the product speaks may print it: every character that is
    not printable (Python's `str.isprintable`: the C0 and C1 controls, DEL, the line and paragraph
    separators, the direction overrides, a lone surrogate) becomes `?`, and it is cut to `limit`
    characters with `...`. A plain value is unchanged."""
    clean = "".join(c if c.isprintable() else "?" for c in value)
    return clean if len(clean) <= limit else clean[:limit] + "..."


def clean_text(value: str) -> str:
    """Controls become a space, runs of whitespace collapse, the ends are trimmed."""
    return " ".join(BAD_CHARS.sub(" ", value).split())


# CL-295: shapes of a credential that the probe's own list does not know and that are cheap to
# recognise. They are REDACTED, not refused, so an old probe is covered too. Best effort: free text
# can still hold a secret no pattern knows (see `docs/team.md`).
_USERINFO = re.compile(r"(?<=://)[^\s/@]+@")  # scheme://user:password@host, scheme://token@host
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]+-----.*")  # a key block: the rest of the line goes too
# 24+ of one URL-safe alphabet with an upper-case letter, a lower-case letter and a digit: a token,
# not a word, a hyphenated slug (all lower case) or a hex hash
_ALPHABET = "[A-Za-z0-9_-]"
_OPAQUE = re.compile(
    rf"(?<!{_ALPHABET})(?={_ALPHABET}*[A-Z])(?={_ALPHABET}*[a-z])(?={_ALPHABET}*[0-9])"
    rf"{_ALPHABET}{{24,}}(?!{_ALPHABET})"
)
REDACTED = "[redacted]"


def redact_context(value: str) -> str:
    """A context line with the three extra shapes removed: the user-info of a URL, a PEM block,
    a long opaque token."""
    value = _USERINFO.sub(REDACTED + "@", value)
    value = _PEM.sub(REDACTED, value)
    return _OPAQUE.sub(REDACTED, value)
