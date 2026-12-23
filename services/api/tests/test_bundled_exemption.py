"""CL-859 R1a: the loader exempts exactly the two bundled built-ins from the reserved-id refusal and
nothing else. In memory: temp files stand in for the program plugins folder, no app."""

import json
from pathlib import Path

import pytest

from crewhub_loops.plugins import bundled
from crewhub_loops.plugins.errors import PluginError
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
    plugins = [
        {"id": i, "version": "0.1.0", "sdk": 2, "package_sha256": sha} for i, sha in entries.items()
    ]
    (root / "bundled.json").write_text(json.dumps({"format": 1, "plugins": plugins}))


def test_only_the_two_bundled_ids_in_the_program_folder_pass_the_reserved_id_check(
    tmp_path, monkeypatch
):
    program = tmp_path / "program"
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: program)
    shas = {i: make(program, i) for i in ("release-report", "watchdog-nudge", "releases")}
    inventory(program, {i: sha for i, sha in shas.items() if i != "releases"})  # not on the list
    left = leave_out(discover_plugins(program), ())  # somebody else's: left out (CL-915)
    assert [(p.id, p.reason) for p in left] == [("releases", "reserved_id")]
    (program / "releases" / "plugin.json").unlink()
    (program / "releases" / "plugin.py").unlink()
    (program / "releases").rmdir()
    assert [m.id for _, m in discover_plugins(program)] == ["release-report", "watchdog-nudge"]
    # the same id from another folder (CHL_PLUGINS_DIR), or a manifest that differs: refused
    other = tmp_path / "other"
    make(other, "release-report")
    with pytest.raises(PluginError, match="release-report"):
        discover_plugins(other)
    # an old package with an unchanged manifest (only its code differs) is refused too
    (program / "watchdog-nudge" / "plugin.py").write_text("# changed")
    with pytest.raises(PluginError, match="watchdog-nudge"):
        discover_plugins(program)
    (program / "watchdog-nudge" / "plugin.py").write_text("")
    assert [m.id for _, m in discover_plugins(program)] == ["release-report", "watchdog-nudge"]
    (program / "watchdog-nudge" / "plugin.json").write_text(manifest_text("watchdog-nudge") + " ")
    with pytest.raises(PluginError, match="watchdog-nudge"):
        discover_plugins(program)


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
