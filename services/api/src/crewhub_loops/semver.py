"""CL-848: SemVer versions and version ranges, as the plugin manifest and the feature catalogue
use them (CL-844 analysis 2.2). No dependency: a version is `major.minor.patch` with an optional
prerelease (`1.3.0-beta.2`); a range is comparators joined by spaces (`>=1.0.0 <2.0.0`), all of
which must hold. Build metadata (`+...`) is not accepted. Precedence follows semver.org 11: a
prerelease is lower than its release, numeric identifiers compare as numbers and are lower than
text ones."""

import re

_NUM = r"(?:0|[1-9]\d*)"
_PRE_ID = rf"(?:{_NUM}|\d*[A-Za-z-][0-9A-Za-z-]*)"
VERSION_PATTERN = rf"^{_NUM}\.{_NUM}\.{_NUM}(?:-{_PRE_ID}(?:\.{_PRE_ID})*)?$"
_VERSION = re.compile(VERSION_PATTERN)
_COMPARATOR = re.compile(r"^(>=|<=|>|<|=)?(.+)$")

type Parsed = tuple[int, int, int, tuple[str, ...]]


def parse(version: str) -> Parsed:
    if not _VERSION.fullmatch(version):
        raise ValueError(f"not a semantic version: {version!r}")
    core, _, pre = version.partition("-")
    major, minor, patch = (int(p) for p in core.split("."))
    return major, minor, patch, tuple(pre.split(".")) if pre else ()


def _pre_key(pre: tuple[str, ...]) -> tuple[tuple[int, int, str], ...]:
    # a numeric identifier sorts below a text one; a release (no prerelease) sorts above all
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre)


def compare(a: str, b: str) -> int:
    """-1, 0 or 1."""
    pa, pb = parse(a), parse(b)
    if pa[:3] != pb[:3]:
        return -1 if pa[:3] < pb[:3] else 1
    if pa[3] == pb[3]:
        return 0
    if not pa[3] or not pb[3]:
        return 1 if not pa[3] else -1
    return -1 if _pre_key(pa[3]) < _pre_key(pb[3]) else 1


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
    for op, bound in _comparators(version_range):
        c = compare(version, bound)
        if not {
            ">=": c >= 0,
            "<=": c <= 0,
            ">": c > 0,
            "<": c < 0,
            "=": c == 0,
        }[op]:
            return False
    return True
