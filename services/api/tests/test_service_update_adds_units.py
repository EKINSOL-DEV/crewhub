"""CL-776 (piece D): an update gives an install that predates a unit of the list (the lane watch) that unit: written from the new release's template, recorded in the
inventory (so uninstall removes it), ENABLED and started with the other jobs. The update is run by the install's own CLI; it never runs the new release's.

The road is the update's own (`test_service_update.World`: the filesystem, systemd and the clock are fakes, a power cut loses what was not fsynced). Proven here:
- the happy road: the missing unit is written, recorded, enabled once and started; a unit that was there is never enabled again;
- a cut at the steps around the placing, then the recovery: the unit is whole, recorded, enabled and started (the journal's `units-placed`, written first, says what to enable);
- a file of that name that this program did not write is left alone: not replaced, not recorded, not enabled, not started;
- an update to a release that has no template for one of the install's units (an older release) is refused before anything is stopped, with the sentence that a
  restore is the way back (the coordinator's Q5)."""

import json

import pytest

from test_service_update import (  # noqa: F401  (fake_tools is an autouse fixture)
    UNITS,
    XC,
    PowerCut,
    World,
    fake_tools,
    service_cmd,
    tarball,
    unit_text,
)

LANE = "crewhub-lane-watch.service"


def older_install() -> World:
    """An install made before the lane watch: every unit of the list but that one."""
    world = World()
    world.fs.unlink(UNITS / LANE)
    world.fs.sync_all()
    return world


def recorded(world: World) -> set[str]:
    inv = json.loads(world.fs.read_bytes(XC / "install-inventory.json"))
    return {entry["path"] for entry in inv["files"]}


def enabled(world: World) -> list[list[str]]:
    return [c for c in world.run.systemctl() if c[:1] == ["enable"]]


def test_an_update_places_records_enables_and_starts_the_unit_an_older_install_lacks() -> None:
    world = older_install()
    assert world.update_new() == 0
    assert world.fs.read_bytes(UNITS / LANE) == unit_text("v2", LANE)
    assert str(UNITS / LANE) in recorded(world), "uninstall removes what the inventory names"
    assert enabled(world) == [["enable", LANE]], "only the placed unit is enabled, once"
    start = next(c for c in world.run.systemctl() if c[:1] == ["start"])
    assert LANE in start and world.active
    assert [e.get("units") for e in world.journal() if e.get("phase") == "units-placed"] == [[LANE]]

    world.run.calls.clear()  # a later update finds nothing missing: nothing is enabled again
    again = World()
    assert again.update_new() == 0 and enabled(again) == []
    assert not [e for e in again.journal() if e.get("phase") == "units-placed"]


@pytest.mark.parametrize(
    "cut",
    [
        "units-placed-journaled",
        "support-installed",
        "manifest-updated",
        "in-progress-removed",
        "units-started",
    ],
)
@pytest.mark.parametrize("mode", ["power", "kill"])
def test_a_cut_around_the_placing_still_ends_with_the_unit_recorded_enabled_and_running(
    cut: str, mode: str
) -> None:
    world = older_install()
    world.cut = cut
    with pytest.raises(PowerCut):
        world.update_new()
    if mode == "power":
        world.power_cut()
    else:
        world.held.clear()
        world.cut = None
    world.run.calls.clear()
    assert world.update() == 0  # the recovery (or the last window's start)
    assert world.fs.read_bytes(UNITS / LANE) == unit_text("v2", LANE)
    assert str(UNITS / LANE) in recorded(world)
    assert ["enable", LANE] in enabled(world), (
        "the run after the cut enables what the journal says the update placed"
    )
    assert world.active and world.pointer() == "v2"


def test_a_file_of_that_name_that_is_not_ours_is_left_alone() -> None:
    world = older_install()
    foreign = b"[Service]\nExecStart=/usr/bin/true\n"  # e.g. a hand-installed unit of the same name: no mark
    world.fs.put(UNITS / LANE, foreign)
    world.fs.sync_all()
    assert world.update_new() == 0
    assert world.fs.read_bytes(UNITS / LANE) == foreign
    assert str(UNITS / LANE) not in recorded(world) and enabled(world) == []
    assert not [c for c in world.run.systemctl() if LANE in c]


def test_an_update_to_a_release_without_a_template_of_this_install_is_refused_with_the_restore_sentence(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = World(tarball(drop=(f"infra/service/{LANE}",)))
    assert world.update_new() == service_cmd.EXIT_REFUSED
    text = capsys.readouterr().err
    assert LANE in text and "never goes back" in text and "crewhub service restore" in text
    assert world.pointer() == "v1" and world.active
    assert not [c for c in world.run.systemctl() if c[:1] == ["stop"]], (
        "refused before anything is stopped"
    )


def test_a_file_that_appears_between_the_check_and_the_placing_is_left_alone_and_named(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Sol r1 on #1712: the check that the name is free and the placing are one step (a hard link the kernel refuses on an existing name), so a hand install that lands
    in between is never overwritten."""
    world = older_install()
    foreign = b"[Service]\nExecStart=/usr/bin/true\n"
    link = world.fs.link_new

    def racing(src, dst):  # noqa: ANN001, ANN202
        if dst == UNITS / LANE and not world.fs.exists(dst):
            world.fs.write_new(dst, foreign)
        return link(src, dst)

    world.fs.link_new = racing  # type: ignore[method-assign]
    said: list[str] = []
    assert world.update_new(out=said.append) == 0
    assert world.fs.read_bytes(UNITS / LANE) == foreign
    assert [line for line in said if LANE in line and "left alone" in line]
    assert str(UNITS / LANE) not in recorded(world) and enabled(world) == []
    assert not [n for n in world.fs.listdir(UNITS) if n.endswith(".tmp")]


def test_on_a_real_disk_the_placing_never_replaces_a_file(tmp_path) -> None:  # noqa: ANN001
    import service_fs

    fs = service_fs.RealFs(tmp_path)
    (tmp_path / "units").mkdir()
    target = tmp_path / "units" / LANE
    assert service_fs.d_place(fs, target, b"ours\n", 0o644) and target.read_bytes() == b"ours\n"
    target.write_bytes(b"theirs\n")
    assert not service_fs.d_place(fs, target, b"ours\n", 0o644)
    assert target.read_bytes() == b"theirs\n" and sorted(
        p.name for p in target.parent.iterdir()
    ) == [LANE]
