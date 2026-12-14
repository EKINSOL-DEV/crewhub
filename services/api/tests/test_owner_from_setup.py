"""CL-327: in the desktop app the id chosen for the first account BECOMES the owner id.

In memory, with fakes. The flag `CHL_OWNER_FROM_SETUP` exists for the desktop sidecar only; with it off every rule is what it was."""

import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import owner
from crewhub_loops.auth import setup_token as st
from crewhub_loops.auth.setup import SetupService
from crewhub_loops.auth.store import UserExistsError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.settings import Settings

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"


def settings(*, flag: bool, owner_id: str = "owner") -> Settings:
    return Settings(owner_from_setup=flag, owner_user_id=owner_id)


def database(completed_by: str | None = None) -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    if completed_by is not None:
        with db.write() as conn:
            st.put(conn, st.COMPLETED_BY, completed_by)
    return db


# -- the resolver -----------------------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flag", "completed_by", "expected"),
    [
        (
            False,
            "chosen",
            "owner",
        ),  # a server install: the configured id decides, whatever the database says
        (True, "chosen", "chosen"),  # the desktop: whoever completed setup
        (True, None, "owner"),  # setup not completed: the placeholder
        (True, "system", "owner"),  # closed by seed or migration: not a person
        (True, "legacy-import", "owner"),
        (True, "Not A Valid Id", "owner"),  # never a value that is not an id
        (True, "owner", "owner"),  # an existing desktop folder made with 'owner' keeps working
    ],
)
def test_the_owner_id_is_resolved_from_who_completed_setup_only_with_the_flag(
    flag, completed_by, expected
) -> None:
    db = database(completed_by)
    assert owner.resolve_owner(db, settings(flag=flag)) == expected


def test_adopt_makes_the_settings_and_the_environment_agree_and_does_nothing_with_the_flag_off(
    monkeypatch,
) -> None:
    monkeypatch.setenv("CHL_OWNER_USER_ID", "before")
    on = settings(flag=True)
    owner.adopt(on, "chosen")
    assert on.owner_user_id == "chosen" and os.environ["CHL_OWNER_USER_ID"] == "chosen"
    assert (
        Settings().owner_user_id == "chosen"
    )  # a fresh Settings() (what a few domain functions build) agrees
    monkeypatch.setenv("CHL_OWNER_USER_ID", "before")
    off = settings(flag=False)
    owner.adopt(off, "chosen")
    assert off.owner_user_id == "owner" and os.environ["CHL_OWNER_USER_ID"] == "before"


def test_apply_adopts_what_the_database_says_and_provision_reads_it_each_round(monkeypatch) -> None:
    monkeypatch.setenv("CHL_OWNER_USER_ID", "owner")
    on = settings(flag=True)
    assert owner.apply(on, database(None)) == "owner"
    assert os.environ["CHL_OWNER_USER_ID"] == "owner"
    assert owner.apply(on, database("chosen")) == "chosen"
    assert os.environ["CHL_OWNER_USER_ID"] == "chosen" and on.owner_user_id == "chosen"


def test_the_sidecar_sets_the_flag_and_provision_applies_the_database_before_it_registers(
    tmp_path,
) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "entry_owner", ROOT / "apps" / "desktop" / "sidecar" / "entry.py"
    )
    assert spec and spec.loader
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    assert entry.serve_environment(tmp_path, 0)["CHL_OWNER_FROM_SETUP"] == "1"
    assert (
        entry.serve_environment(tmp_path, 0, "someone")["CHL_OWNER_USER_ID"] == "someone"
    )  # the placeholder is still passed
    import inspect

    body = inspect.getsource(entry.mode_provision)
    assert body.index("owner_of.apply(") < body.index("registry = AgentKeys(db)")


# -- create_admin in both modes ---------------------------------------------------------------------------------------------------------------------------


def service(*, flag: bool, admit=None, complete=None):
    calls: list[str] = []

    @contextmanager
    def password_operation():
        yield

    def complete_setup(**kwargs):
        calls.append("complete")
        if complete is not None:
            raise complete
        return SimpleNamespace(id=kwargs["user_id"])

    svc = SetupService.__new__(SetupService)
    svc.owner_user_id = "owner"
    svc._settings = settings(flag=flag)
    svc.auth = SimpleNamespace(
        password_operation=password_operation,
        hash_password=lambda password: "hash",
        store=SimpleNamespace(complete_setup=complete_setup),
    )
    svc.needs_setup = lambda: True  # type: ignore[method-assign]
    svc._admit = admit or (lambda token: "digest")  # type: ignore[method-assign]
    return svc, calls


GOOD = "a good password"


def test_with_the_flag_off_the_first_account_must_carry_the_configured_owner_id(
    monkeypatch,
) -> None:
    monkeypatch.setenv("CHL_OWNER_USER_ID", "owner")
    svc, calls = service(flag=False)
    with pytest.raises(ApiError) as refused:
        svc.create_admin("code", "chosen", "Chosen", GOOD, user_agent=None)
    assert refused.value.code == "validation_error"
    assert "The first account must have the id 'owner': that is the owner id" in str(refused.value)
    assert calls == []  # nothing was written
    user, _session = svc.create_admin("code", "owner", "Owner", GOOD, user_agent=None)
    assert user.id == "owner" and os.environ["CHL_OWNER_USER_ID"] == "owner"
    assert svc._settings.owner_user_id == "owner"  # nothing adopted


def test_with_the_flag_on_the_chosen_id_becomes_the_owner_id(monkeypatch) -> None:
    monkeypatch.setenv("CHL_OWNER_USER_ID", "owner")
    svc, calls = service(flag=True)
    user, _session = svc.create_admin("code", "Chosen", "Chosen", GOOD, user_agent=None)
    assert user.id == "chosen" and calls == ["complete"]
    assert svc._settings.owner_user_id == "chosen" and os.environ["CHL_OWNER_USER_ID"] == "chosen"


def test_with_the_flag_on_the_code_is_checked_first_and_the_other_rules_still_refuse(
    monkeypatch,
) -> None:
    monkeypatch.setenv("CHL_OWNER_USER_ID", "owner")

    def bad_code(token: str) -> str:
        raise ApiError("setup_token_invalid", "no", status=401)

    svc, calls = service(flag=True, admit=bad_code)
    with pytest.raises(ApiError) as first:
        svc.create_admin("wrong", "chosen", "N", GOOD, user_agent=None)
    assert first.value.code == "setup_token_invalid" and calls == []
    svc, calls = service(flag=True)
    for bad in ("X", "-no", "system", "legacy-import", "has space"):
        with pytest.raises(ApiError) as shape:
            svc.create_admin("code", bad, "N", GOOD, user_agent=None)
        assert shape.value.code == "validation_error"
    assert calls == []
    svc, calls = service(flag=True, complete=UserExistsError())  # a seeded agent's name
    with pytest.raises(ApiError) as taken:
        svc.create_admin("code", "postman", "N", GOOD, user_agent=None)
    assert taken.value.code == "validation_error" and "not available" in str(taken.value)
    assert svc._settings.owner_user_id == "owner"  # a refused account adopts nothing


def test_the_desktop_app_says_nothing_of_no_owner_and_writes_no_state_file(
    project_db, tmp_path: Path, caplog
) -> None:  # noqa: ANN001
    """CL-491 (PR A): the line and the state file are not for the desktop app (it chooses its owner at setup); `test_owner_none_said.py` has the rest."""
    import logging

    from crewhub_loops.auth import owner

    run = tmp_path / "run"
    run.mkdir()
    settings = Settings(
        state_dir=tmp_path,
        socket_path=run / "api.sock",
        owner_user_id="owner",
        owner_from_setup=True,
    )
    with caplog.at_level(logging.DEBUG, logger="crewhub_loops.auth.owner"):
        assert owner.announce(project_db, settings) is None
    assert [r for r in caplog.records if r.name == "crewhub_loops.auth.owner"] == []
    assert not (run / owner.STATE_FILE).exists()
