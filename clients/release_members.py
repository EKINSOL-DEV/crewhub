"""CL-672 step 1: the ONE strict reader of `scripts/release-members.json`, the neutral home of a release's member lists. Standard library only.

The file holds exactly four keys: `REQUIRED` and `ALLOWED_ROOTS` (non-empty lists of names) and `MAX_MEMBERS` and `MAX_BYTES` (whole numbers). They are the same
four values as the helper string of `install.sh`, which keeps its own copy until the old install roads go (`scripts/check_release_members.py` refuses a
difference). Read by `clients/service_extract.py` (an update) and `scripts/check_release_members.py` (the maker and `check.sh`); `scripts/bootstrap.sh` holds
the same rules inline (it is fetched alone and never imports code out of a tarball). The tests run ONE table of bad files against every reader.

A reader takes this file ONLY from a tarball whose signature and digest it has verified (or, for the maker and `check.sh`, from the repository's own
files before anything is signed). A file that is present and wrong is REFUSED, with one sentence: it never falls back to anything wider.
"""

from __future__ import annotations

import json

NAME = "scripts/release-members.json"
KEYS = ("REQUIRED", "ALLOWED_ROOTS", "MAX_MEMBERS", "MAX_BYTES")
MAX_FILE_BYTES = 8192  # the file is about 1 KB; the cap is checked BEFORE it is parsed
# The limits of today (install.sh's helper): a file may lower them, never raise them (a higher value needs the coordinator's word and a change here).
CEILINGS = {"MAX_MEMBERS": 50_000, "MAX_BYTES": 600 * 1024 * 1024}
# CL-672: a NEW reader that meets a tarball WITHOUT this file reads that tarball's install.sh helper instead (the road of every release made before
# CL-672). That fallback stays for TWO releases: the first release that carries this file and the next one. In the release after those, a PR sets this
# to False (a tarball without the file is then refused with one sentence) and a later step removes the fallback code. No date logic: the flag and this
# comment are the whole rule. The fallback is ONLY for an ABSENT file.
INSTALL_SH_FALLBACK = True


class MembersRefused(ValueError):
    """The file is not acceptable; the message is one plain sentence."""


def plain_name(name: str) -> str:
    """A tar member's name made plain: without a trailing `/`, without empty parts and `.` parts (the outside review on #1414). A reader of a tarball compares
    each member's PLAIN name with `NAME`: a member that means this file must be spelled exactly `NAME`, or it is refused (`check_spelling`), before
    the file is ever taken for absent."""
    return "/".join(p for p in name.split("/") if p not in ("", "."))


def check_spelling(member_name: str) -> bool:
    """True when the member IS the file (spelled exactly `NAME`); False when it is another member; `MembersRefused` when it names the file in
    another spelling (`scripts//release-members.json`, `scripts/./release-members.json`, `scripts/release-members.json/`)."""
    if member_name == NAME:
        return True
    if plain_name(member_name) == NAME:
        raise MembersRefused(f"the release names {NAME} in another spelling")
    return False


MAX_SHOWN = 120  # a member name printed in a refusal is cut to this many characters


def shown(name: str) -> str:
    """A member name as a refusal line may print it: every character that is not printable (Python's `str.isprintable`: the C0 and C1 controls,
    DEL, the line and paragraph separators, the direction overrides and other format characters; a plain space stays) replaced by `?`, and cut
    to `MAX_SHOWN` characters, so a refusal line can never carry terminal noise. (The readers' unsafe-name check refuses only C0 and DEL.)"""
    clean = "".join(c if c.isprintable() else "?" for c in name)
    return clean if len(clean) <= MAX_SHOWN else clean[:MAX_SHOWN] + "..."


def name_problems(members: list[tuple[str, bool]]) -> list[str]:
    """CL-672: the member-name rule, as one sentence per problem, in the order of the tarball; `members` is (name, is a directory).

    1. A name must already be plain: equal to its `plain_name` (no empty part, no `.` part, no trailing `/` on a file). A directory may keep ONE
       trailing `/` (Python's tarfile removes it on every road a release takes; the allowance is for a reader that does not).
    2. No two members may be one path when case is ignored, a name against a folder above another one included (`RELEASE` beside `release/x`), and
       no member may be this file's name in another case. The fold is `.lower()`, the same as `scripts/check_case_clash.py`; the difference
       between composed and decomposed Unicode (which a Mac's disk also ignores) is NOT covered.
    A reader applies it LAST: after its own checks of every member and the required ones, before the first write."""
    problems: list[str] = []
    for name, is_dir in members:
        bare = name[:-1] if is_dir and name.endswith("/") else name
        if bare != plain_name(bare):
            problems.append(f"the release has a member name that is not plain: {shown(name)}")
    seen = {NAME.lower(): NAME}
    has_file = any(name == NAME for name, _ in members)
    reported: set[tuple[str, str]] = set()
    for name, _ in members:
        parts = plain_name(name).split("/")
        for end in range(1, len(parts) + 1):
            spelling = "/".join(parts[:end])
            first = seen.setdefault(spelling.lower(), spelling)
            if first == spelling or (first, spelling) in reported:
                continue
            reported.add((first, spelling))
            if first == NAME and not has_file:
                problems.append(f"the release names {NAME} in another case: {shown(spelling)}")
            else:
                problems.append(f"the release has two names that differ only in case: {shown(first)}, {shown(spelling)}")
    return problems


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    seen: dict[str, object] = {}
    for key, value in pairs:
        if key in seen:
            raise MembersRefused(f"{NAME} names {shown(key)} twice")
        seen[key] = value
    return seen


def _no_constant(word: str) -> object:
    raise MembersRefused(f"{NAME} holds {word}, which is not a number")


def _plain_name(name: object, *, one_part: bool) -> bool:
    """A plain relative path: not empty, not absolute, no `..`, no empty part, no backslash, no control character; a top-level name is ONE part."""
    if not isinstance(name, str) or not name:
        return False
    if name.startswith("/") or "\\" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return False
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return not (one_part and len(parts) != 1)


def _names(data: dict[str, object], key: str, *, one_part: bool) -> tuple[str, ...]:
    value = data[key]
    if not isinstance(value, list) or not value:
        raise MembersRefused(f"{NAME}: {key} is not a non-empty list of names")
    if not all(_plain_name(v, one_part=one_part) for v in value):
        raise MembersRefused(
            f"{NAME}: {key} holds a name that is not a plain relative path"
            + (" of one part" if one_part else "")
        )
    if len(set(value)) != len(value):
        raise MembersRefused(f"{NAME}: {key} holds a name twice")
    return tuple(value)  # type: ignore[arg-type]


def _limit(data: dict[str, object], key: str) -> int:
    value = data[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise MembersRefused(f"{NAME}: {key} is not a whole number")
    if not 1 <= value <= CEILINGS[key]:
        raise MembersRefused(f"{NAME}: {key} is not between 1 and {CEILINGS[key]}")
    return value


def parse(raw: bytes) -> tuple[tuple[str, ...], tuple[str, ...], int, int]:
    """(REQUIRED, ALLOWED_ROOTS, MAX_MEMBERS, MAX_BYTES) of the file's bytes, or `MembersRefused`."""
    if len(raw) > MAX_FILE_BYTES:
        raise MembersRefused(f"{NAME} is larger than {MAX_FILE_BYTES} bytes")
    try:
        data = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # RecursionError: a deep nesting, with the pure-Python decoder
        if isinstance(exc, MembersRefused):
            raise
        raise MembersRefused(f"{NAME} is not JSON") from None
    if not isinstance(data, dict):
        raise MembersRefused(f"{NAME} is not a JSON object")
    if set(data) != set(KEYS):
        raise MembersRefused(f"{NAME} must hold exactly {', '.join(KEYS)}")
    return (
        _names(data, "REQUIRED", one_part=False),
        _names(data, "ALLOWED_ROOTS", one_part=True),
        _limit(data, "MAX_MEMBERS"),
        _limit(data, "MAX_BYTES"),
    )
