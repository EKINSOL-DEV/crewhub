"""CL-610.9 (releases, the coordinator; outside review r1 on #1322): no test of the suite reads a RELEASE variable. The release flow (CL-594: signing, R2, `git tag`, `gh`) is run by host scripts with
`CHL_RELEASE_*`, `CHL_GIT_TOKEN` and `CHL_R2_*` in their environment: the API process and its tests must never see them, whatever the caller's shell exports.

Installed when `conftest.py` is imported (like the live-paths guard of CL-637: before `pytest_configure` and `pytest_sessionstart`, which build `Settings` and the apps, in every xdist
worker too) and judged per test at its teardown; a read made outside any test (collection, the session start, a session fixture) is held and FAILS THE SESSION, named. For every test:
1. every protected variable that is SET is removed from the real environment (its value only kept to put it back after the test, never printed);
2. `os.environ` is replaced by `EnvSpy`, a view that RECORDS every read of a protected name: `os.environ[name]`, `.get`, `os.getenv`, `name in os.environ` (and a name a bulk
   read such as iteration, `.items()` or `.copy()` yields, which can only be one a test set itself after the removal); writes and other names go straight to the real one.
A read fails the test, naming the variable (never a value).

PROTECTED = the names below and any other name that starts with a release prefix (one this list forgot is still caught).
THREAT MODEL: honest mistakes (code or a test that reads a release variable), not an adversary: `os.environb`, a C-level `getenv`, a module that copied `os.environ` before the
test began, and a child process the code starts (it gets `Popen`'s own environment) are outside it."""

import os
from collections.abc import Iterator, MutableMapping
from typing import Any

NAMES = (
    "CHL_RELEASE_BUILD_ONLY",
    "CHL_RELEASE_DIR",
    "CHL_RELEASE_ID",
    "CHL_RELEASE_KEY",
    "CHL_RELEASE_KEY_B64",
    "CHL_RELEASE_KEY_PASSWORD",
    "CHL_RELEASE_PUBLIC_KEY",
    "CHL_RELEASE_PUBLISH",
    "CHL_RELEASE_REPO_URL",
    "CHL_RELEASE_SECRET_KEY",
    "CHL_RELEASE_TAG",
    "CHL_GIT_TOKEN",
    "CHL_R2_ACCESS_KEY_ID",
    "CHL_R2_BUCKET",
    "CHL_R2_ENDPOINT",
    "CHL_R2_SECRET_ACCESS_KEY",
)
PREFIXES = ("CHL_RELEASE_", "CHL_R2_")
_NAMES = frozenset(NAMES)

_OS: Any = os  # `os.environ = ...` written through this name: ruff's B003 reads a plain assignment as an attempt to clear the environment (it replaces the VIEW here)
READS: list[str] = []  # the protected names read since `arm` (names only, never a value)
_real: MutableMapping[str, str] | None = None
_saved: dict[str, str] = {}  # what was removed, put back by `uninstall`
_outside: list[str] = []  # reads made outside any test


def protected(name: str) -> bool:
    return name in _NAMES or name.startswith(PREFIXES)


class EnvSpy(MutableMapping[str, str]):
    """The process environment as a view that records a read of a protected name; everything else goes straight to the real environment."""

    def __init__(self, real: MutableMapping[str, str]) -> None:
        self._real = real

    def __getitem__(self, key: str) -> str:
        if protected(key):
            READS.append(key)
        return self._real[key]

    def __setitem__(self, key: str, value: str) -> None:
        self._real[key] = value

    def __delitem__(self, key: str) -> None:
        del self._real[key]

    def __iter__(self) -> Iterator[str]:
        for key in list(self._real):
            if protected(
                key
            ):  # a bulk read hands out a protected name only if one is SET (the removal makes that a test's own doing)
                READS.append(key)
            yield key

    def __len__(self) -> int:
        return len(self._real)

    def copy(self) -> dict[str, str]:
        return {key: self._real[key] for key in self}


def remove_protected(environ: MutableMapping[str, str]) -> list[str]:
    """Take every protected variable that is set out of `environ`, keeping its value for `uninstall`; the names removed."""
    names = [name for name in list(environ) if protected(name)]
    for name in names:
        _saved[name] = environ.pop(name)
    return names


def install() -> None:
    """ONCE per process, when `conftest.py` is imported (like the live-paths guard of CL-637, so before `pytest_configure`, `pytest_sessionstart` and every fixture, in every
    xdist worker too): the protected variables are gone and `os.environ` is the recording view. Idempotent."""
    global _real
    if _real is None:
        real = os.environ
        remove_protected(real)
        _real = real
        _OS.environ = EnvSpy(real)  # the view takes the place of `os.environ`


def uninstall() -> None:
    """The real environment is back, with what was removed put back (the end of the session, and a test of this module that lifts the guard)."""
    global _real
    if _real is not None:
        _OS.environ = _real
        _real = None
    for name, value in _saved.items():
        os.environ.setdefault(
            name, value
        )  # a name the caller exported comes back unless something set it since
    _saved.clear()


def begin() -> None:
    """A test starts: what was read since the last test (collection, a session fixture, the session start, between tests) is held for the session's end; this test's
    reads start from nothing."""
    _outside.extend(take())


def end() -> list[str]:
    """The test is over: the protected names it read, in order."""
    return take()


def drain() -> list[str]:
    """Every read made OUTSIDE a test (and not judged by one), taken: the session's end fails on them."""
    held = [*_outside, *take()]
    _outside.clear()
    return held


def take() -> list[str]:
    """The reads so far, taken (and cleared): for a test that provokes a read on purpose."""
    reads = list(READS)
    READS.clear()
    return reads


def failure_text(node_id: str | None, reads: list[str]) -> str | None:
    if not reads:
        return None
    return (
        f"CL-610.9: {node_id or 'outside any test (collection, the session start or a session fixture)'} READ a release variable (a release, git or R2 name that the API and its tests must never see):\n"
        + "".join(f"  - {name}\n" for name in sorted(set(reads)))
        + "These are removed from every test's environment (tests/release_env.py); code that reads one is reaching for the release flow."
    )
