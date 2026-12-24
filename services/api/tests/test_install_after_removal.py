"""CL-962: installed again after a removal with the data. The state folder that the removal left, with
nothing but its own empty file in it, counts as made by this installation: a later removal with the
data takes the database again."""

import json
import os
from pathlib import Path

import pytest
import service_cmd
import service_remove

from test_service_commands import Recorder, deps_for, fake_tools, release_dir  # noqa: F401


def install(tmp_path: Path) -> tuple[Path, dict]:
    """A real folder and the real installer, with a unit manager that only writes down."""
    run = Recorder()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    deps = deps_for(tmp_path / "home", run, uid=os.getuid)
    argv = ["service", "install", "--release-dir", str(release_dir(tmp_path))]
    assert service_cmd.main(argv, deps) == 0
    lay = service_cmd.Layout(tmp_path / "home")
    return lay.xs / "state", json.loads((lay.xc / "install-inventory.json").read_text())


def state_of(tmp_path: Path) -> Path:
    state = service_cmd.Layout(tmp_path / "home").xs / "state"
    state.mkdir(parents=True)
    return state


def test_the_folder_that_a_removal_left_is_of_this_installation(tmp_path: Path) -> None:
    (state_of(tmp_path) / service_remove.REMOVED).touch()
    state, inv = install(tmp_path)
    assert str(state) in inv["dirs"] and "state/crewhub.db" in inv["data"]
    assert (state / service_remove.REMOVED).exists()  # the first account removes it, not this


@pytest.mark.parametrize(
    "what",
    ["nothing in it", "a database too", "a hidden file too", "a folder of that name", "a link",
     "with something in it", "a second name of a file"],
)  # fmt: skip
def test_any_other_folder_stays_somebody_elses(tmp_path: Path, what: str) -> None:
    state = state_of(tmp_path)
    mark = state / service_remove.REMOVED
    if what == "a folder of that name":
        mark.mkdir()
    elif what == "a link":
        (tmp_path / "empty").touch()
        mark.symlink_to(tmp_path / "empty")
    elif what == "a second name of a file":
        (tmp_path / "empty").touch()
        mark.hardlink_to(tmp_path / "empty")
    elif what == "with something in it":
        mark.write_text("x")
    elif what != "nothing in it":
        mark.touch()
        (state / ("crewhub.db" if what == "a database too" else ".mine")).write_text("x")
    _, inv = install(tmp_path)
    assert str(state) not in inv["dirs"] and "data" not in inv
