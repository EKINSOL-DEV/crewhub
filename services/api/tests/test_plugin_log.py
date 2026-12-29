"""CL-262: the api log says at the start which plugins were loaded (id, version, own schema version, migrations applied now) and which plugin stopped the start."""

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.plugins.errors import PluginError
from test_plugins import app_for, make_plugin


def test_each_plugin_is_one_line_and_a_refused_one_says_why(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    plugins = tmp_path / "plugins"
    make_plugin(
        plugins, "demo", "CREATE TABLE p_demo_notes (project_id TEXT NOT NULL, text TEXT NOT NULL);"
    )
    with (
        caplog.at_level(logging.INFO, logger="crewhub_loops.plugins.loader"),
        TestClient(app_for(tmp_path, plugins)),
    ):
        pass
    lines = [r.getMessage() for r in caplog.records]
    msg = "plugin demo: loaded (sdk 2), version 0.1.0, schema version 1, 1 migration(s) applied now"
    assert msg in lines
    assert any(line.startswith("plugins: 1 loaded from") and "(demo)" in line for line in lines)
    caplog.clear()
    make_plugin(
        plugins, "bad", "CREATE TABLE other_table (x TEXT);"
    )  # a table that is not its own: the start stops
    with (
        caplog.at_level(logging.INFO, logger="crewhub_loops.plugins.loader"),
        pytest.raises(PluginError),
    ):
        with TestClient(app_for(tmp_path, plugins)):
            pass
    assert any(
        r.levelno == logging.ERROR
        and r.getMessage() == "plugin bad: migration_refused (PluginError)"
        for r in caplog.records
    )
    assert "other_table" not in caplog.text  # CL-450: the class and the folder, never the sentence


def test_a_discovery_refusal_names_the_folder_and_a_fixed_reason_word(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """CL-450: a missing plugin.json and an overlapping table prefix are told by plugin folder, a fixed reason word and the class: the person knows which plugin and what to fix, and no sentence is logged."""
    plugins = tmp_path / "plugins"
    (plugins / "nomanifest").mkdir(parents=True)
    (plugins / "nomanifest" / "README.md").touch()  # an EMPTY folder is no plugin at all
    with (
        caplog.at_level(logging.ERROR, logger="crewhub_loops.plugins.loader"),
        pytest.raises(PluginError),
    ):
        with TestClient(app_for(tmp_path, plugins)):
            pass
    assert [r.getMessage() for r in caplog.records] == [
        "plugin nomanifest: missing_manifest (PluginError)"
    ]
    caplog.clear()
    (plugins / "nomanifest" / "README.md").unlink()
    (plugins / "nomanifest").rmdir()
    make_plugin(
        plugins, "demo", "CREATE TABLE p_demo_notes (project_id TEXT NOT NULL, text TEXT NOT NULL);"
    )
    make_plugin(
        plugins,
        "demo-other",
        "CREATE TABLE p_demo_other_x (project_id TEXT NOT NULL, text TEXT NOT NULL);",
    )
    with (
        caplog.at_level(logging.ERROR, logger="crewhub_loops.plugins.loader"),
        pytest.raises(PluginError),
    ):
        with TestClient(app_for(tmp_path, plugins)):
            pass
    assert [r.getMessage() for r in caplog.records] == [
        "plugin demo-other: prefix_overlap (PluginError)"
    ]


def test_a_plugins_own_plugin_error_cannot_put_its_text_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """CL-451: `register()` is the plugin's code and may raise `PluginError(reason=<its text>, plugin=<its text>)`: the log holds a fixed reason word (`register_failed`) and the folder name, neither of the two texts."""
    plugins = tmp_path / "plugins"
    code = (
        "from crewhub_loops.plugins.errors import PluginError\n"
        "def register(ctx):\n"
        "    raise PluginError('sentence SENTENCE-TEXT', reason='REASON-TEXT /etc/passwd', plugin='OTHER-PLUGIN-TEXT')\n"
    )
    make_plugin(
        plugins,
        "demo",
        "CREATE TABLE p_demo_notes (project_id TEXT NOT NULL, text TEXT NOT NULL);",
        code,
    )
    with (
        caplog.at_level(logging.INFO, logger="crewhub_loops.plugins.loader"),
        pytest.raises(PluginError),
    ):
        with TestClient(app_for(tmp_path, plugins)):
            pass
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "plugin demo: register_failed (PluginOwnFailure)"
    ]
    for text in ("SENTENCE-TEXT", "REASON-TEXT", "OTHER-PLUGIN-TEXT", "/etc/passwd"):
        assert text not in caplog.text


def test_a_discovery_refusal_may_name_only_a_real_folder_not_a_file_or_a_link(
    tmp_path: Path,
) -> None:
    from crewhub_loops.plugins.loader import _folder_names

    (tmp_path / "real").mkdir()
    (tmp_path / "afile").write_text("x")
    (tmp_path / "alink").symlink_to(tmp_path / "real")
    assert _folder_names(tmp_path) == {"real"}
