"""CL-859 R1a: the loader exempts exactly the two bundled built-ins from the reserved-id refusal and
nothing else. In memory: temp files stand in for the program plugins folder, no app."""

import json
from pathlib import Path

from crewhub_loops.plugins import bundled
from crewhub_loops.plugins.loader import discover_plugins, leave_out


def manifest_text(plugin_id: str) -> str:
    return json.dumps(
        {
            "id": plugin_id,
            "version": "0.1.0",
            "title": "X",
            "sdk": 2,
            "requires": {"hooks": ">=2.1.0 <3.0.0"},
        }
    )


def make(root: Path, plugin_id: str) -> str:
    folder = root / plugin_id
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text(manifest_text(plugin_id))
    (folder / "plugin.py").write_text("")
    return str(bundled.package_sha256(folder))


def inventory(root: Path, entries: dict[str, str]) -> None:
    files = ["plugin.json", "plugin.py"]
    plugins = [
        {"id": i, "version": "0.1.0", "sdk": 2, "package_sha256": sha, "files": files}
        for i, sha in entries.items()
    ]
    (root / "bundled.json").write_text(json.dumps({"format": 1, "plugins": plugins}))


def test_only_the_two_bundled_ids_in_the_program_folder_pass_the_reserved_id_check(
    tmp_path, monkeypatch
):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    shas = {i: make(program, i) for i in ("release-report", "watchdog-nudge", "intake")}
    inventory(program, {i: sha for i, sha in shas.items() if i != "intake"})  # not on the list
    left = leave_out(discover_plugins(program), ())  # somebody else's: left out (CL-915)
    assert [(p.id, p.reason) for p in left] == [("intake", "reserved_id")]
    (program / "intake" / "plugin.json").unlink()
    (program / "intake" / "plugin.py").unlink()
    (program / "intake").rmdir()
    assert [m.id for _, m in discover_plugins(program)] == ["release-report", "watchdog-nudge"]

    def left_out_of(folder):
        return [(p.id, p.reason) for p in leave_out(discover_plugins(folder), ())]

    # the same id from another folder (CHL_PLUGINS_DIR), or a manifest that differs: left out
    other = tmp_path / "other"
    make(other, "release-report")
    assert left_out_of(other) == [("release-report", "reserved_id")]
    # an old package with an unchanged manifest (only its code differs) is left out too
    (program / "watchdog-nudge" / "plugin.py").write_text("# changed")
    assert left_out_of(program) == [("watchdog-nudge", "reserved_id")]
    (program / "watchdog-nudge" / "plugin.py").write_text("")
    assert [m.id for _, m in discover_plugins(program)] == ["release-report", "watchdog-nudge"]
    (program / "watchdog-nudge" / "plugin.json").write_text(manifest_text("watchdog-nudge") + " ")
    assert left_out_of(program) == [("watchdog-nudge", "reserved_id")]


def test_a_malformed_duplicate_or_symlinked_inventory_trusts_nothing(tmp_path, monkeypatch):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    sha = make(program, "release-report")
    good = {"id": "release-report", "version": "0.1.0", "sdk": 2, "package_sha256": sha}
    path = program / "bundled.json"
    for plugins in ([good, good], [good, {"id": "x"}], [good, "junk"], [{**good, "sdk": 1}]):
        path.write_text(json.dumps({"format": 1, "plugins": plugins}))
        assert bundled.inventory(program) == {}
    path.write_text(json.dumps({"format": 1, "plugins": [good]}))
    assert set(bundled.inventory(program)) == {"release-report"}
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(path.read_text())
    path.unlink()
    path.symlink_to(elsewhere)  # another installation's inventory is never followed
    assert bundled.trusted_root() is None
    path.unlink()
    elsewhere.rename(path)
    assert bundled.trusted_root() == program


def test_a_symlinked_plugins_folder_is_not_a_trusted_root(tmp_path, monkeypatch):
    real = tmp_path / "real"
    make(real, "release-report")
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: link)
    assert bundled.trusted_root() is None


def test_only_the_file_that_finder_leaves_does_not_count_in_a_package(tmp_path, monkeypatch):
    """`.DS_Store`: Finder makes it in a folder that somebody opens. Nothing loads or serves it."""
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    inventory(program, {"release-report": make(program, "release-report")})
    package = program / "release-report"

    def genuine() -> bool:
        return "release-report" in discover_plugins(program).genuine

    (package / ".DS_Store").write_bytes(b"\0Bud1")
    (package / "web").mkdir()
    (package / "web" / ".DS_Store").write_bytes(b"\0Bud1")
    assert genuine()
    for name in ("._plugin.py", ".ds_store", ".DS_Store.py", "x.DS_Store", "plugin.py~", "a.pyc"):
        (package / name).write_bytes(b"")
        assert not genuine(), name
        (package / name).unlink()
    (package / "web" / ".DS_Store").unlink()  # the name alone is not enough: a plain file only
    (package / "web" / ".DS_Store").mkdir()
    (package / "web" / ".DS_Store" / "a.py").write_bytes(b"")
    assert not genuine()
    (package / "web" / ".DS_Store" / "a.py").unlink()
    (package / "web" / ".DS_Store").rmdir()
    (package / "web" / ".DS_Store").symlink_to(package / "plugin.py")
    assert bundled.package_sha256(package) is None


def test_the_message_names_what_does_not_belong_in_a_folder_of_ours(tmp_path, monkeypatch):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    inventory(program, {"automations": make(program, "automations")})
    package = program / "automations"

    def said(folder: Path = program) -> tuple[str, tuple[str, ...]]:
        (left,) = leave_out(discover_plugins(folder), ())
        assert (left.id, left.reason) == ("automations", "reserved_id")
        return left.message, left.strange

    (package / "notes\x1b.txt").write_text("mine")
    (package / ".DS_Store").write_bytes(b"\0Bud1")
    (package / "old" / "deep").mkdir(parents=True)
    for name in ("a.py", "deep/b.py"):
        (package / "old" / name).write_text("")
    message, strange = said()
    assert strange == ("notes.txt", "old/")  # a whole strange folder is one name
    assert message == (
        "plugin automations: its folder came with crewhub and holds what does not belong there:"
        " 'plugins/automations/notes.txt', 'plugins/automations/old/'. Take that out of the folder"
        " and start crewhub again"
    )
    for n in range(5):
        (package / f"x{n}").write_text("")
    assert "'plugins/automations/x2' and 2 more. Take" in said()[0]

    (package / "plugin.py").write_text("# changed")  # more is wrong than that: as before
    message, strange = said()
    assert "put back the folder of this version" in message and strange == ()
    make(tmp_path / "own", "automations")  # and a folder somewhere else is somebody's own
    (tmp_path / "own" / "automations" / "notes.txt").write_text("mine")
    message, strange = said(tmp_path / "own")
    assert "rename the plugin" in message and strange == ()
    (package / "plugin.py").write_text("")
    entry = json.loads((program / "bundled.json").read_text())
    del entry["plugins"][0]["files"]  # a list of before this: the message of before
    (program / "bundled.json").write_text(json.dumps(entry))
    message, strange = said()
    assert "put back the folder of this version" in message and strange == ()
