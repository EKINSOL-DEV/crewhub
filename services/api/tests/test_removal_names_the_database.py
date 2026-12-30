"""CL-962: a removal with the data that leaves the database says that in plain words: that it is the
database, where it is, and which command takes it. And it never says that crewhub is removed."""

import pytest

from test_service_commands import fake_tools  # noqa: F401
from test_service_remove import XS, World

DB = XS / "state/crewhub.db"
MARKER = XS / "state/.owner-lock-v1"
BEFORE = f"The database is NOT in this list, it stays: {DB}"
AFTER = f"The database is still there: {DB}"
TAKES_IT = "crewhub service purge-my-data"
ALSO = "ALL your uploads and backups"  # that command takes more than the database


def not_its_own() -> World:
    """Installed over a state folder that was there: the installation does not name its database."""
    w = World()
    w.inv["dirs"].remove(str(XS / "state"))
    del w.inv["data"]
    w.write_identity()
    return w


@pytest.mark.parametrize("why", ["not in the plan", "it changed"])
def test_a_database_that_stays_is_named_and_crewhub_is_not_removed(why: str) -> None:
    w = not_its_own() if why == "not in the plan" else World()
    if why == "it changed":
        plain = w.fs.remove_if
        w.fs.remove_if = lambda path, *rest: "changed" if path == DB else plain(path, *rest)  # type: ignore[method-assign,assignment]
    assert w.uninstall("--purge-data") == 0
    assert w.left(DB)
    before, after = w.text().split("only PARTLY removed")
    assert (BEFORE in before) == (why == "not in the plan")
    assert AFTER in after and TAKES_IT in after and ALSO in after
    assert "your accounts" not in w.text()  # nobody looked in it
    assert "crewhub is removed" not in w.text()


def test_the_list_says_it_before_the_question_and_in_a_dry_run() -> None:
    w = not_its_own()
    w.tty = False
    assert w.uninstall("--purge-data") == 0
    assert BEFORE in w.text() and TAKES_IT in w.text() and ALSO in w.text()
    assert AFTER not in w.text()


@pytest.mark.parametrize("odd", ["a link", "a second name"])
def test_a_command_that_would_leave_it_too_is_not_named(odd: str) -> None:
    w = not_its_own()
    if odd == "a link":
        w.fs.unlink(DB)
        w.fs.link(DB, "/elsewhere/crewhub.db")
    else:
        w.fs._node(DB).nlink = 2
    assert w.uninstall("--purge-data") == 0
    assert BEFORE in w.text() and AFTER in w.text() and TAKES_IT not in w.text()


@pytest.mark.parametrize("why", ["not in the plan", "it changed"])
def test_the_owner_lock_marker_stays_with_the_database(why: str) -> None:
    """Without it no server opens that database any more, also not the one of a new installation."""
    w = not_its_own() if why == "not in the plan" else World()
    if why == "it changed":
        plain = w.fs.remove_if
        w.fs.remove_if = lambda path, *rest: "changed" if path == DB else plain(path, *rest)  # type: ignore[method-assign,assignment]
    assert w.uninstall("--purge-data") == 0
    assert w.left(DB) and w.left(MARKER)
    removed = (
        w.text().split("only PARTLY removed")[1].split("removed:")[1].split("left in place:")[0]
    )
    assert str(MARKER) not in removed


def test_nothing_is_said_when_it_goes_or_when_nobody_asked_for_it() -> None:
    gone = World()
    assert gone.uninstall("--purge-data") == 0 and not gone.left(DB) and not gone.left(MARKER)
    kept = not_its_own()
    assert kept.uninstall() == 0 and kept.left(DB)
    for w in (gone, kept):
        assert BEFORE not in w.text() and AFTER not in w.text()
    assert "crewhub is removed" in kept.text()
