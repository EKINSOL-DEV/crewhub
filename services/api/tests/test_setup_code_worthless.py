"""CL-297 step A3: a setup code that was ever shown is worthless once the program that showed it is gone, and it is short-lived and single use.

The desktop window gets its code in the URL fragment. If anything but the sidecar ever held that page, the code must buy nothing: every start of `serve`
drops an outstanding code before it listens (`revoke_outstanding_setup_code`), a rotation drops the older one, the desktop's code lives ten minutes, and
a redeemed code is consumed (the existing rule, `auth/store.py`). What exists already is asserted too, so a change cannot take it away silently."""

import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import setup_token as st
from crewhub_loops.auth.setup import SetupService
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.timeutil import iso_after, now_iso

ROOT = Path(__file__).resolve().parents[3]


def _entry():
    spec = importlib.util.spec_from_file_location(
        "entry_under_test", ROOT / "apps" / "desktop" / "sidecar" / "entry.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["entry_under_test"] = module
    spec.loader.exec_module(module)
    return module


def _open_db(path: Path | str = ":memory:") -> Database:
    db = Database(path)
    migrate(db.conn)
    with db.write() as conn:
        st.put(conn, st.STATE, "open")
    return db


def _service(db: Database) -> SetupService:
    """The redeem check (`_admit`) with nothing else built around it."""

    class Pacer:
        def try_begin(self, _key: str) -> bool:
            return True

        def end(self, _key: str, *, ok: bool | None) -> None:
            return None

    service = SetupService.__new__(SetupService)
    service._pacer = Pacer()  # type: ignore[assignment]
    service.auth = SimpleNamespace(db=db)  # type: ignore[assignment]
    service.needs_setup = lambda: True  # type: ignore[method-assign]
    return service


def test_a_new_code_replaces_the_old_one_and_the_old_one_buys_nothing() -> None:
    db = _open_db()
    first, _ = st.issue(db)
    second, _ = st.issue(db)
    service = _service(db)
    assert service._admit(second)  # the new one is accepted by the check
    with pytest.raises(ApiError) as old:
        service._admit(first)
    assert old.value.code == "setup_token_invalid"


def test_revoke_drops_an_outstanding_code_and_nothing_else() -> None:
    db = _open_db()
    token, _ = st.issue(db)
    assert st.revoke(db) is True
    assert st.get(db, st.DIGEST) is None and st.get(db, st.EXPIRES) is None
    assert st.get(db, st.STATE) == "open"  # setup is still open: only the code is gone
    with pytest.raises(ApiError) as gone:
        _service(db)._admit(token)
    assert gone.value.code == "setup_token_invalid"
    assert st.revoke(db) is False  # nothing left to drop


def test_the_desktop_code_lives_ten_minutes_and_the_installers_code_a_day() -> None:
    db = _open_db()
    _, desktop_expires = st.issue(db, ttl_s=st.DESKTOP_TTL_S)
    assert st.DESKTOP_TTL_S == 600
    assert now_iso() < desktop_expires <= iso_after(601)
    _, installer_expires = st.issue(db)
    assert iso_after(23 * 3600) < installer_expires <= iso_after(24 * 3600 + 1)


def test_an_expired_code_is_refused_with_the_expired_word() -> None:
    db = _open_db()
    token, _ = st.issue(db, ttl_s=st.DESKTOP_TTL_S)
    with db.write() as conn:
        st.put(conn, st.EXPIRES, "2000-01-01T00:00:00Z")
    with pytest.raises(ApiError) as late:
        _service(db)._admit(token)
    assert late.value.code == "setup_token_expired"


def test_serve_drops_an_outstanding_code_before_it_listens(tmp_path: Path) -> None:
    entry = _entry()
    path = tmp_path / "crewhub.db"
    db = _open_db(path)
    token, _ = st.issue(db, ttl_s=st.DESKTOP_TTL_S)
    db.close()
    assert entry.revoke_outstanding_setup_code(path) is True
    after = Database(path)
    try:
        assert st.get(after, st.DIGEST) is None and st.get(after, st.EXPIRES) is None
        with pytest.raises(ApiError):
            _service(after)._admit(token)
    finally:
        after.close()
    assert entry.revoke_outstanding_setup_code(path) is False  # a second start finds none


def test_serve_says_that_it_dropped_a_code_and_never_prints_the_code(
    tmp_path: Path, capsys
) -> None:
    entry = _entry()
    path = tmp_path / "crewhub.db"
    db = _open_db(path)
    token, _ = st.issue(db, ttl_s=st.DESKTOP_TTL_S)
    digest = st.digest_of(token)
    db.close()
    assert entry.revoke_outstanding_setup_code(path) is True
    said = capsys.readouterr().out
    assert "serve: an outstanding setup code was dropped" in said
    assert token not in said and digest not in said and "chs_" not in said
    assert entry.revoke_outstanding_setup_code(path) is False
    assert capsys.readouterr().out == ""  # nothing to say when there was nothing to drop


def test_serve_with_no_database_or_an_unmigrated_one_has_nothing_to_drop(tmp_path: Path) -> None:
    entry = _entry()
    assert entry.revoke_outstanding_setup_code(tmp_path / "none.db") is False
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()  # a file with no tables
    assert entry.revoke_outstanding_setup_code(empty) is False


def test_serve_refuses_to_start_when_the_code_cannot_be_dropped(tmp_path: Path) -> None:
    entry = _entry()
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database" * 100)
    with pytest.raises(SystemExit) as refused:
        entry.revoke_outstanding_setup_code(broken)
    assert refused.value.code == entry.EXIT_UNREADABLE


def test_the_desktop_helper_asks_for_ten_minutes_and_serve_revokes_before_it_listens() -> None:
    import inspect

    entry = _entry()
    assert "ttl_s=setup_token.DESKTOP_TTL_S" in inspect.getsource(entry.mode_setup_code)
    serve = inspect.getsource(entry.mode_serve)
    assert serve.index("revoke_outstanding_setup_code(") < serve.index("adopt_listener(")
    assert serve.index("revoke_outstanding_setup_code(") < serve.index("bind_unix(")
    assert serve.index("revoke_outstanding_setup_code(") < serve.index("serve(server")
