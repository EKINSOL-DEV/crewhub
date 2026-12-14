"""CL-297 S9c (TASK 3 item 12): the docs say, literally, where the previous version of the app is kept and how to put it back by hand, because the plugin's
fallback (two renames) can leave no app on a disk that cannot exchange two bundles (READ tauri-plugin-updater 2.13.2): the one case where the app cannot help."""

from pathlib import Path

from public_copy import private_path

ROOT = Path(__file__).resolve().parents[3]


def test_the_readme_and_the_quickstart_say_where_the_previous_version_is_and_how_to_put_it_back() -> (
    None
):
    for name in ("apps/desktop/README.md", "docs/porting/MAC-QUICKSTART.md"):
        path = private_path(name) if name.startswith("docs/porting/") else ROOT / name
        text = path.read_text()
        section = text.split("what to do when one goes wrong", 1)
        assert len(section) == 2, f"{name} has no section on what to do when an update goes wrong"
        body = section[1]
        assert "Application Support/be.ekinsol.crewhub/backup/previous-app/" in body, name
        assert "Crewhub-<version>.app" in body, name
        assert "Applications folder" in body and "copy" in body, name
        assert "disk image" in body, name
        assert "untouched" in body, name
        assert "backup/" in body, name


def test_the_app_says_it_copies_the_data_itself_and_how_much_space_it_needs() -> None:
    """CL-248 step 2c: the app makes its own checked copy before it changes the data, needs free space of about twice the data plus 200 MB, and says so in
    its own words when it cannot (nocopy / nospace / newerdata). (The testers' download page that repeated this was removed: the Mac app is not offered.)"""
    words = (ROOT / "apps/desktop/src-tauri/ui/page.js").read_text()
    for word in (
        "nocopy",
        "nospace",
        "newerdata",
    ):  # the app's own page words, with the space it needs in the second
        assert f"    {word}:" in words, word
    assert "twice the size of your data plus 200 MB" in words


def test_the_guide_gives_the_lines_a_person_types_and_its_program_path_is_the_one_the_app_runs() -> (
    None
):
    """The user guide's "Updating the app" paragraph is now the one place that states what the removed download page stated (CL-248 steps 1 and 2c): quit
    before the new app is dragged over the old one, the `xattr` line again for each new download, and a copy of your own with the bundled program's
    `copy-data`. The program's path in that line must be where the app itself runs it (`sidecar::binary`, apps/desktop/src-tauri/src/sidecar.rs): a
    change of the one without the other fails here."""
    guide = (ROOT / "docs/cli-user-guide.md").read_text()
    start = guide.index("**Updating the app (a new file, by hand):**")
    paragraph = guide[start : guide.index("\n\n", start)]
    shell = (ROOT / "apps/desktop/src-tauri/src/sidecar.rs").read_text()
    assert paragraph.index("quit Crewhub") < paragraph.index(
        "drag the new Crewhub over the old one"
    )
    assert "`xattr -dr com.apple.quarantine /Applications/Crewhub.app` again" in paragraph
    assert "each new download" in paragraph
    line = "/Applications/Crewhub.app/Contents/Resources/sidecar/crewhub-sidecar/crewhub-sidecar copy-data --data-dir "
    assert line in paragraph
    assert '.join("sidecar").join("crewhub-sidecar").join("crewhub-sidecar")' in shell
