"""CL-785: a cut inside `service_fs.d_place` (between its link and its unlink, or a write that failed) can leave a temporary unit name
`.<unit>.<8 hex>.tmp` in the units folder: a second link of the placed unit, or an orphan. The next `crewhub service update` run and
`crewhub service uninstall` remove it, ONLY by that exact name form, ONLY when it is this install's plain file (its owner, nothing followed) AND
either the same file as the unit (same device and inode) or orphaned (no unit of that name). Anything else of that form is left and named.

In memory, on the install's fake filesystem: the update's world (CL-776 D) and the uninstall's world (CL-548)."""

from pathlib import Path

import test_service_remove as remove
from test_service_update import UNITS
from test_service_update_adds_units import (  # noqa: F401  (fake_tools is an autouse fixture)
    LANE,
    fake_tools,
    older_install,
)


def temp(unit: str, hexes: str) -> str:
    return f".{unit}.{hexes}.tmp"


def test_the_next_update_removes_a_second_link_and_an_orphan_and_names_the_rest() -> None:
    world = older_install()  # no lane-watch unit yet: its temporary name is an orphan
    fs = world.fs
    orphan = UNITS / temp(LANE, "0a1b2c3d")
    fs.put(orphan, b"half a unit")
    second = UNITS / temp("crewhub.service", "1234abcd")
    fs.link_new(UNITS / "crewhub.service", second)
    other_file = UNITS / temp(
        "crewhub-host-watch.service", "deadbeef"
    )  # the right form, but not the unit's file
    fs.put(other_file, b"something else")
    theirs = UNITS / temp(
        LANE, "cafebabe"
    )  # an orphan of the right form, but another user's: only the owner check keeps it
    fs.put(theirs, b"x")
    fs._node(theirs).uid = 0
    a_link = UNITS / temp("crewhub-backup.timer", "feedf00d")
    fs.symlink(a_link, "crewhub-backup.timer")
    not_the_form = UNITS / ".crewhub.service.tmp"
    fs.put(not_the_form, b"y")
    fs.sync_all()
    said: list[str] = []
    assert world.update_new(out=said.append) == 0
    assert not fs.exists(orphan) and not fs.exists(second)
    assert fs.exists(UNITS / LANE) and fs.lstat(UNITS / "crewhub.service").nlink == 1
    for kept in (other_file, theirs, a_link, not_the_form):
        assert fs.lstat(kept) is not None, kept
    text = "\n".join(said)
    assert f"removed {orphan}" in text and f"removed {second}" in text
    for named in (other_file, theirs, a_link):
        assert f"left in place: {named}" in text, named
    assert str(not_the_form) not in text
    world.power_cut()  # the removal is durable
    assert not fs.exists(orphan) and not fs.exists(second)


def test_uninstall_plans_removes_the_second_link_first_then_the_unit_and_leaves_the_rest() -> None:
    w = remove.World()
    unit = remove.UNITS / "crewhub.service"
    second = remove.UNITS / temp("crewhub.service", "1234abcd")
    w.fs.link_new(unit, second)
    other_file = remove.UNITS / temp("crewhub-host-watch.service", "deadbeef")
    w.fs.put(other_file, b"something else")
    w.tty = False  # the dry run lists it and deletes nothing
    assert w.uninstall() == 0 and w.fs.removed == []
    assert f"unit {second} (a temporary name an interrupted update left)" in w.text()
    w.tty, w.out[:] = True, []
    assert w.uninstall() == 0
    assert not w.left(second) and not w.left(unit), (
        "the unit is no longer refused for its second link"
    )
    assert w.fs.removed.index(str(second)) < w.fs.removed.index(str(unit))
    assert w.left(other_file) and f"left in place: {other_file}" in w.text()


def test_without_a_leftover_nothing_changes() -> None:
    w = remove.World()
    w.uninstall()
    assert "temporary name" not in w.text()
    world = older_install()
    said: list[str] = []
    assert world.update_new(out=said.append) == 0
    assert not [line for line in said if "temporary name" in line or "left in place" in line]
    assert [Path(n) for n in world.fs.listdir(UNITS) if n.endswith(".tmp")] == []
