"""CL-848: SemVer versions and version ranges, as the plugin manifest and the feature catalogue
use them (CL-844 analysis 2.2). No dependency; one parser for the server.

Versions: semver.org 2.0.0 in full, ASCII only: `major.minor.patch`, an optional prerelease
(`1.3.0-beta.2`) and optional build metadata (`1.3.0+build.7`, kept in the string, ignored when
versions are compared). Precedence follows semver.org 11: a prerelease is lower than its release,
numeric identifiers compare as numbers (here by length, then by digits, so no number is ever
converted and no length can raise) and are lower than text ones, and a shorter identifier list
is lower than a longer one that starts the same.

LEGACY versions: before CL-848 a manifest `version` was `\\d+\\.\\d+\\.\\d+` (leading zeros and
other digits allowed), and such a plugin must keep loading. `normalise` turns one into its SemVer
form (`01.2.3` becomes `1.2.3`); the catalogue compares only normalised versions, and the plugin
list keeps the manifest's own string.

Ranges: comparators joined by spaces (`>=1.0.0 <2.0.0`), all of which must hold; each is `>=`,
`<=`, `>`, `<` or `=` (or none) and a version. Prerelease rule (the npm rule): a version WITH a
prerelease satisfies a range only when one comparator names a prerelease of the same
`major.minor.patch`. So `2.0.0-beta.1` does not satisfy `>=1.0.0 <2.0.0` (nor does `1.5.0-beta.1`),
and `1.3.0-beta.2` satisfies `>=1.3.0-beta.1 <2.0.0`."""

import re
import unicodedata

_NUM = r"(?:0|[1-9][0-9]*)"
_PRE_ID = rf"(?:{_NUM}|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_BUILD_ID = r"[0-9A-Za-z-]+"
_BODY = (
    rf"{_NUM}\.{_NUM}\.{_NUM}(?:-{_PRE_ID}(?:\.{_PRE_ID})*)?(?:\+{_BUILD_ID}(?:\.{_BUILD_ID})*)?"
)
VERSION_PATTERN = rf"^{_BODY}$"
# what a plugin manifest may say: SemVer, or what the manifest allowed before CL-848
MANIFEST_VERSION_PATTERN = rf"^(?:{_BODY}|\d+\.\d+\.\d+)$"
# a range for the published schema of plugin.json, where only a pattern can say it; `validate_range`
# is what the server asks
_BOUND = rf"(?:>=|<=|>|<|=)?{_BODY}"
RANGE_PATTERN = rf"^ *{_BOUND}(?: +{_BOUND})* *$"
_VERSION = re.compile(_BODY)
_LEGACY = re.compile(r"\d+\.\d+\.\d+")
_COMPARATOR = re.compile(r"(>=|<=|>|<|=)?(.+)")

type Parsed = tuple[tuple[str, str, str], tuple[str, ...]]  # (major, minor, patch), prerelease


def normalise(version: str) -> str:
    """The SemVer form of a manifest version: a legacy one loses its leading zeros (and any
    non-ASCII digit becomes ASCII); a SemVer one is returned as it is."""
    if _VERSION.fullmatch(version):
        return version
    if not _LEGACY.fullmatch(version):
        raise ValueError(f"not a version: {version!r}")
    return ".".join(
        "".join(str(unicodedata.digit(c)) for c in part).lstrip("0") or "0"
        for part in version.split(".")
    )


def parse(version: str) -> Parsed:
    if not _VERSION.fullmatch(version):
        raise ValueError(f"not a semantic version: {version!r}")
    core, _, _build = version.partition("+")
    core, _, pre = core.partition("-")
    major, minor, patch = core.split(".")
    return (major, minor, patch), tuple(pre.split(".")) if pre else ()


def _num_key(digits: str) -> tuple[int, str]:
    return len(digits), digits  # canonical digits (no leading zero): longer is larger


def _pre_key(pre: tuple[str, ...]) -> list[tuple[int, int, str]]:
    # a numeric identifier sorts below a text one; a shorter list below a longer one (list order)
    return [(0, len(p), p) if p.isdigit() else (1, 0, p) for p in pre]


def compare(a: str, b: str) -> int:
    """-1, 0 or 1. Build metadata is ignored."""
    (core_a, pre_a), (core_b, pre_b) = parse(a), parse(b)
    key_a, key_b = [_num_key(p) for p in core_a], [_num_key(p) for p in core_b]
    if key_a != key_b:
        return -1 if key_a < key_b else 1
    if pre_a == pre_b:
        return 0
    if not pre_a or not pre_b:
        return 1 if not pre_a else -1
    return -1 if _pre_key(pre_a) < _pre_key(pre_b) else 1


def _comparators(version_range: str) -> list[tuple[str, str]]:
    parts = version_range.split()
    if not parts:
        raise ValueError("an empty version range")
    out = []
    for part in parts:
        match = _COMPARATOR.fullmatch(part)
        assert match is not None  # `.+` matches every non-empty part
        op, version = match.group(1) or "=", match.group(2)
        parse(version)  # raises on a malformed version
        out.append((op, version))
    return out


def validate_range(version_range: str) -> str:
    _comparators(version_range)
    return version_range


def satisfies(version: str, version_range: str) -> bool:
    comparators = _comparators(version_range)
    core, pre = parse(version)
    if pre and not any(parse(bound)[1] and parse(bound)[0] == core for _, bound in comparators):
        return False  # a prerelease only where the range itself names one of that version
    for op, bound in comparators:
        c = compare(version, bound)
        if not {">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0, "=": c == 0}[op]:
            return False
    return True


def _next_patch(patch: str) -> str:
    """Increment a canonical decimal string, including one too long to convert to int."""
    prefix = patch.rstrip("9")
    carry = prefix[:-1] + str(int(prefix[-1]) + 1) if prefix else "1"
    return carry + "0" * (len(patch) - len(prefix))


def includes_range(approved: str, requested: str) -> bool:
    """Whether every version accepted by the new prerequisite already satisfied the old one.

    On the stable sequence the truth of each comparator changes only at its core or the
    next patch. Prereleases are admitted only for named cores. Within each such sequence,
    start at '-0' and test each prerelease bound and its immediate successor (append '.0').
    These points cover the first value of every region of constant truth, even for an
    exclusive endpoint or a gap containing no stable version.
    """
    if approved == requested:
        return True
    candidates = {"0.0.0"}
    for _, bound in _comparators(approved) + _comparators(requested):
        (major, minor, patch), pre = parse(bound)
        core = f"{major}.{minor}.{patch}"
        candidates.add(core)
        candidates.add(f"{major}.{minor}.{_next_patch(patch)}")
        if pre:
            candidates.update((core + "-0", bound, bound.partition("+")[0] + ".0"))
    return all(not satisfies(v, requested) or satisfies(v, approved) for v in candidates)
