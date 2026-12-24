"""CL-610.9 (releases, the coordinator; outside review r1 on #1322): the release, git and R2 variables are removed from EVERY test's environment and watched (`tests/release_env.py`, installed
by `conftest.py`'s `pytest_runtest_setup` before any fixture builds an app). This file shows the guard is in force for this very test, that it bites, and the STATIC half:
a removed name cannot leak, but code that READS one is still caught, by reading the source (the settings classes, and every place of the service and the clients that
names one). THREAT MODEL: honest mistakes, not an adversary. No value is printed or asserted: the test values are plainly fake ('TEST ONLY')."""

import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import AliasChoices, AliasPath
from pydantic_settings import BaseSettings

import release_env
from crewhub_loops.settings import Settings
from repo_files import files_in

ROOT = Path(__file__).resolve().parents[3]  # tests -> api -> services -> the repository
FAKE = "TEST ONLY: not a secret"


def test_the_guard_is_in_force_for_every_test_and_nothing_protected_is_set() -> None:
    assert isinstance(
        os.environ, release_env.EnvSpy
    )  # conftest armed it before this test's fixtures
    assert not [name for name in os.environ if release_env.protected(name)]
    assert release_env.take() == []  # looking at the names is not a read of one


def test_a_variable_the_caller_exported_is_taken_out_and_put_back_afterwards() -> None:
    """The round trip, on the real environment: the guard is lifted, a caller's value is set, the guard is installed again (it is gone), lifted (it is back)."""
    release_env.uninstall()
    try:
        os.environ["CHL_R2_BUCKET"] = FAKE
        os.environ["CHL_RELEASE_NOT_LISTED_YET"] = (
            FAKE  # a name nobody listed, with a release prefix
        )
        os.environ["PATH_UNRELATED_TEST_VARIABLE"] = FAKE
        release_env.install()
        assert os.environ.get("CHL_R2_BUCKET") is None
        assert os.environ.get("CHL_RELEASE_NOT_LISTED_YET") is None
        assert os.environ.get("PATH_UNRELATED_TEST_VARIABLE") == FAKE  # another name is untouched
        release_env.uninstall()
        assert os.environ.get("CHL_R2_BUCKET") == FAKE  # back, as the caller had it
        assert os.environ.get("CHL_RELEASE_NOT_LISTED_YET") == FAKE
    finally:
        release_env.uninstall()
        for name in ("CHL_R2_BUCKET", "CHL_RELEASE_NOT_LISTED_YET", "PATH_UNRELATED_TEST_VARIABLE"):
            os.environ.pop(name, None)
        release_env.install()  # the state the conftest expects
        release_env.take()


def test_a_read_made_outside_any_test_is_held_for_the_session_and_named() -> None:
    """A read before the first test, between tests or after the last one (collection, the session start, a session fixture) is not judged by a test: `begin` hands it
    to the session, whose end fails on it (`conftest.pytest_sessionfinish`, also from an xdist worker)."""
    assert os.environ.get("CHL_RELEASE_PUBLISH") is None  # a read "before this test began"
    release_env.begin()
    assert release_env.end() == []  # it is not this test's
    assert release_env.drain() == ["CHL_RELEASE_PUBLISH"]
    assert release_env.drain() == []
    text = release_env.failure_text(None, ["CHL_RELEASE_PUBLISH"])
    assert text is not None
    assert "outside any test" in text
    assert FAKE not in text


def test_a_read_by_name_is_recorded_in_every_way_and_fails_the_test_text() -> None:
    assert os.environ.get("CHL_R2_BUCKET") is None
    assert os.getenv("CHL_GIT_TOKEN") is None
    assert "CHL_RELEASE_KEY" not in os.environ
    with pytest.raises(KeyError):
        os.environ["CHL_RELEASE_NOT_LISTED_YET"]
    assert os.environ.get("PATH") is not None  # another name goes through, unrecorded
    reads = release_env.take()
    assert reads == [
        "CHL_R2_BUCKET",
        "CHL_GIT_TOKEN",
        "CHL_RELEASE_KEY",
        "CHL_RELEASE_NOT_LISTED_YET",
    ]
    text = release_env.failure_text("tests/x.py::t", reads)
    assert text is not None
    assert "READ a release variable" in text
    assert all(name in text for name in reads)
    assert FAKE not in text  # names, never a value
    assert release_env.failure_text("tests/x.py::t", []) is None
    assert release_env.take() == []


def test_a_bulk_read_records_a_protected_name_only_if_one_is_set() -> None:
    """Iteration, `.items()`, `dict()` and `.copy()` hand out the names that are SET: after the removal that is none (nothing to leak), and a name a test sets itself is
    recorded when a bulk read hands it out. A bulk read cannot be recorded as 'a read of a name that is absent': it asks for no name."""
    list(os.environ)
    dict(os.environ)
    os.environ.copy()
    list(os.environ.items())
    assert release_env.take() == []
    os.environ["CHL_RELEASE_KEY"] = FAKE  # a write passes through the view
    try:
        list(os.environ)
        assert release_env.take() == ["CHL_RELEASE_KEY"]
        os.environ.copy()
        assert "CHL_RELEASE_KEY" in release_env.take()
    finally:
        del os.environ["CHL_RELEASE_KEY"]
        release_env.take()


# -- the static half ----------------------------------------------------------------------------------------------------------------------------------


def _alias_names(alias: Any) -> list[str]:
    """The environment names one alias spells: a string; an `AliasPath`'s first component; every choice of an `AliasChoices` (each a string or an `AliasPath`)."""
    if isinstance(alias, str):
        return [alias]
    path = getattr(alias, "path", None)
    if path is not None:
        return [path[0]] if path and isinstance(path[0], str) else []
    choices = getattr(alias, "choices", None)
    return [name for choice in choices or [] for name in _alias_names(choice)]


def env_names(prefix: str, fields: dict[str, Any]) -> set[tuple[str, str]]:
    """(field, environment name) for every name a settings class reads, upper-cased: the prefix plus the field's name, and each alias or validation alias."""
    names = {(field, (prefix + field).upper()) for field in fields}
    for field, info in fields.items():
        for alias in (getattr(info, "alias", None), getattr(info, "validation_alias", None)):
            names |= {(field, name.upper()) for name in _alias_names(alias)}
    return names


def settings_classes() -> list[type[BaseSettings]]:
    seen, todo = [], [BaseSettings]
    while todo:
        for sub in todo.pop().__subclasses__():
            todo.append(sub)
            if sub.__module__.startswith("crewhub_loops"):
                seen.append(sub)
    return seen


# The ONE protected name a settings field of the service reads: `Settings.release_id` (`CHL_RELEASE_ID`), "who this process is": the install's release identifier, which the
# launcher (`clients/crewhub_launch.py`) puts in the server's environment and `/api/health` shows as `releaseId`. It is a label, not a key or a token. The guard removes it
# from every test like the others (so `release_id` is "" in a test), and any OTHER settings field that names a protected variable fails here.
KNOWN_SETTINGS = {
    ("Settings", "release_id", "CHL_RELEASE_ID")
}  # (class, FIELD, environment name): the exception is that field, not the name


def test_no_settings_field_of_the_service_reads_a_release_variable_but_its_own_release_id() -> None:
    """Every settings class of the service (the prefix plus the field's name, and its aliases): which of them names a protected variable. Pydantic reads the whole
    environment at once, so the watched view could not see a field read a name that is absent; this is what does."""
    classes = settings_classes()
    assert Settings in classes
    found = set()
    for cls in classes:
        prefix = str(cls.model_config.get("env_prefix") or "")
        found |= {
            (cls.__name__, field, name)
            for field, name in env_names(prefix, dict(cls.model_fields))
            if release_env.protected(name)
        }
    assert found == KNOWN_SETTINGS


def _protected(prefix: str, fields: dict[str, Any]) -> set[tuple[str, str]]:
    return {(f, n) for f, n in env_names(prefix, fields) if release_env.protected(n)}


def test_the_static_check_bites_on_every_way_a_field_can_name_one() -> None:
    plain = SimpleNamespace(alias=None, validation_alias=None)
    assert _protected("CHL_", {"release_key": plain}) == {("release_key", "CHL_RELEASE_KEY")}
    assert _protected(
        "CHL_", {"bucket": SimpleNamespace(alias="chl_r2_bucket", validation_alias=None)}
    ) == {("bucket", "CHL_R2_BUCKET")}
    paths = SimpleNamespace(
        alias=None, validation_alias=AliasPath("chl_git_token", 0)
    )  # the first component of a path is the variable
    assert _protected("APP_", {"t": paths}) == {("t", "CHL_GIT_TOKEN")}
    choices = SimpleNamespace(
        alias=None, validation_alias=AliasChoices("ok", AliasPath("Chl_Release_Tag", "x"), "other")
    )
    assert _protected("APP_", {"t": choices}) == {
        ("t", "CHL_RELEASE_TAG")
    }  # a path inside choices, and the case does not matter
    assert not _protected(
        "CHL_",
        {"host": plain, "port": SimpleNamespace(alias="PORT", validation_alias=AliasPath("a", 0))},
    )
    # the exception is the FIELD: another field of any class that lands on CHL_RELEASE_ID is not Settings.release_id and fails the comparison
    other = {
        ("Settings", f, n)
        for f, n in _protected(
            "CHL_",
            {
                "release_id": plain,
                "label": SimpleNamespace(alias="CHL_RELEASE_ID", validation_alias=None),
            },
        )
    }
    assert other == {
        ("Settings", "release_id", "CHL_RELEASE_ID"),
        ("Settings", "label", "CHL_RELEASE_ID"),
    }
    assert other != KNOWN_SETTINGS


# The only place of the service or the clients that names a protected variable literally: the launcher BUILDS the server's environment (a WRITE of `CHL_RELEASE_ID`, from
# scratch, `clients/crewhub_launch.py`), for the `Settings.release_id` field above. The service reads it only through that field (the settings names are derived, never spelled).
KNOWN_WRITERS = {("clients/crewhub_launch.py", "CHL_RELEASE_ID")}
NAME = re.compile(rb"CHL_(?:RELEASE_|R2_)[A-Z0-9_]*|CHL_GIT_TOKEN")


def test_nothing_in_the_service_or_the_clients_names_a_release_variable_but_the_launchers_write() -> (
    None
):
    """A text scan of the service's source and the clients: a new place that names a release, git or R2 variable fails here until someone has read it."""
    found = set()
    for folder in (ROOT / "services/api/src", ROOT / "clients"):
        for path in files_in(folder):
            for match in NAME.findall(path.read_bytes()):
                found.add((str(path.relative_to(ROOT)), match.decode()))
    assert found == KNOWN_WRITERS
