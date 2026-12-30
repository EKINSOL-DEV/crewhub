"""CL-962: the note that crewhub ran here goes with the data and stays with the data."""

from pathlib import Path

import pytest
import service_release

from test_service_commands import fake_tools  # noqa: F401
from test_service_purge import delete
from test_service_remove import XC, XS, World


@pytest.mark.parametrize("road", ["uninstall --purge-data", "purge-my-data"])
def test_the_note_goes_before_the_database(road: str) -> None:
    """Cut off in between, the next start writes the note again."""
    w = World()
    w.put(XC / service_release.HAS_RUN, "{}", mode=0o600)
    if road == "purge-my-data":
        assert delete(w)[0] == 0
    else:
        assert w.uninstall("--purge-data") == 0
    gone = [Path(p) for p in w.fs.removed]
    assert gone.index(XC / service_release.HAS_RUN) < gone.index(XS / "state/crewhub.db")


def test_the_note_stays_with_the_data() -> None:
    w = World()
    w.put(XC / service_release.HAS_RUN, "{}", mode=0o600)
    assert w.uninstall() == 0
    assert w.left(XC / service_release.HAS_RUN) and w.left(XS / "state/crewhub.db")


@pytest.mark.parametrize("left", ["no file", "an empty file"])
@pytest.mark.parametrize("road", ["uninstall --purge-data", "purge-my-data"])
def test_without_the_database_a_removal_stops_and_says_what_is_missing(
    road: str, left: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """It may stand somewhere else, and the note is the one thing that points to it."""
    w = World()
    w.put(XC / service_release.HAS_RUN, "{}", mode=0o600)
    w.fs.unlink(XS / "state/crewhub.db")
    if left == "an empty file":
        w.put(XS / "state/crewhub.db", "")
    code = delete(w)[0] if road == "purge-my-data" else w.uninstall("--purge-data")
    assert code == 6 and not w.fs.removed
    said = capsys.readouterr().err
    assert f"its database is not there: {XS / 'state/crewhub.db'}" in said
    assert "nothing was removed" in said and "crewhub service begin-anew" in said
    assert w.left(XC / service_release.HAS_RUN) and w.left(XS / "uploads/precious.txt")


@pytest.mark.parametrize("road", ["uninstall --purge-data", "purge-my-data"])
def test_the_journal_goes_with_the_database(road: str) -> None:
    """Left behind it would be rolled into the next database that stands there."""
    w = World()
    w.put(XS / "state/crewhub.db-journal", "half a change")
    if road == "purge-my-data":
        assert delete(w)[0] == 0
    else:
        assert w.uninstall("--purge-data") == 0
    assert not w.left(XS / "state/crewhub.db-journal")


@pytest.mark.parametrize("road", ["uninstall --purge-data", "purge-my-data"])
def test_a_database_that_is_moved_while_the_question_waits_keeps_its_note(
    road: str, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World()
    w.put(XC / service_release.HAS_RUN, "{}", mode=0o600)
    w.during_prompt = lambda: (
        w.fs.unlink(XS / "state/crewhub.db") if w.left(XS / "state/crewhub.db") else None
    )
    code = delete(w)[0] if road == "purge-my-data" else w.uninstall("--purge-data")
    assert code == 6 and not w.fs.removed
    assert "its database is not there" in capsys.readouterr().err
    assert w.left(XC / service_release.HAS_RUN) and w.left(XS / "uploads/precious.txt")
