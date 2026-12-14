"""CL-289: the password hasher production builds, with the REAL cost. tests/conftest.py makes the hasher of every other test cheap; this one test puts the real class
back, builds `AuthService` exactly as the app does (no `hasher=` argument, so `PasswordHasher()` with its defaults), and pins the parameters src has today: a weakening
of them in src fails here. A hash made with them verifies, a wrong password does not, and nothing asks for a rehash."""

import re

import pytest
from argon2.exceptions import VerifyMismatchError

import crewhub_loops.auth.service as auth_service
from conftest import RealPasswordHasher
from crewhub_loops.auth.service import AuthService
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate


def test_production_builds_argon2id_with_the_real_cost_and_it_verifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auth_service, "PasswordHasher", RealPasswordHasher
    )  # undo the tests' cheap hasher for this one test
    db = Database(":memory:")
    migrate(db.conn)
    hasher = AuthService(db).hasher  # no `hasher=`: the same line of src the app runs
    made = hasher.hash("correct horse battery staple")
    parameters = re.match(r"\$argon2id\$v=19\$m=(\d+),t=(\d+),p=(\d+)\$", made)
    assert parameters is not None, made  # argon2id, version 19
    assert tuple(int(x) for x in parameters.groups()) == (
        65536,
        3,
        4,
    )  # memory KiB, time, lanes: the defaults src relies on today
    assert hasher.verify(made, "correct horse battery staple")
    with pytest.raises(VerifyMismatchError):
        hasher.verify(made, "another password")
    assert not hasher.check_needs_rehash(made)
