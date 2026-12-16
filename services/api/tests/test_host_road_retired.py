"""CL-672 step 2: the container install (`clients/crewhub_host.py`, road A) is retired.

1. Every road-A command (with or without its old arguments), plain `gate-sync` and plain `folders check` answer ONE sentence and exit 6, and start no
   process. The sentence names `backup` first and the service road after it (the coordinator's condition 3).
2. `backup` keeps working: a backup the cut program makes of a throwaway install tree (no docker, no compose: `backup` never calls them) is ACCEPTED
   by `crewhub service restore` (`service_restore.inspect_source`, then `apply` into a throwaway service state folder), and what comes back is the
   database and the uploads that were backed up (the coordinator's condition 2).

Small temporary files only: the subject of (2) is a file tree and an archive."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import crewhub_host as host  # noqa: E402
import service_cmd  # noqa: E402
import service_fs  # noqa: E402
import service_restore  # noqa: E402

RETIRED_CALLS = [
    ["status"],
    ["status", "--json"],
    ["logs", "-f", "api"],
    ["doctor"],
    ["doctor", "--json"],
    ["doctor", "--resolve"],
    ["install-steps", "--stage", "/x", "--tag", "v1", "--commit", "a" * 40],
    ["restore", "crewhub-backup-v1-x.tar"],
    ["update", "v2"],
    ["update", "v1", "--from-snapshot", "x.tar"],
    ["uninstall", "--purge-data"],
    ["lead", "start"],
    ["gate-sync"],
    ["gate-sync", "--socket", "/run/x.sock"],
    ["folders", "check"],
    ["folders", "check", "--json"],
]


@pytest.fixture
def no_process(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a retired command started a process")

    for name in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, refuse)
    for name in ("fork", "posix_spawn", "posix_spawnp", "execv", "execve", "execvp", "system"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, refuse)


@pytest.mark.parametrize("argv", RETIRED_CALLS, ids=[" ".join(a) for a in RETIRED_CALLS])
def test_every_retired_command_answers_the_one_sentence_and_exit_6(
    argv: list[str],
    no_process: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert host.main(argv) == 6
    out, err = capsys.readouterr()
    assert out == "" and err == f"crewhub-loops: {host.RETIRED}\n"


def test_the_sentence_names_backup_first_and_the_service_road_after_it() -> None:
    sentence = host.RETIRED
    assert "`crewhub-loops backup`" in sentence
    assert (
        sentence.index("backup")
        < sentence.index("crewhub service install")
        < sentence.index("crewhub service restore")
    )


def _install_tree(root: Path, monkeypatch: pytest.MonkeyPatch) -> host.Layout:
    """A throwaway install as the installer leaves one on disk (the manifest, the env file, the override, the database and the uploads)."""
    xc, xd, xs = root / "xc", root / "xd", root / "xs"
    for env, path in (
        ("CHL_HOST_CONFIG_DIR", xc),
        ("CHL_HOST_DATA_DIR", xd),
        ("CHL_HOST_STATE_DIR", xs),
    ):
        monkeypatch.setenv(env, str(path))
    monkeypatch.setenv("HOME", str(root))
    for folder in (xc, xd, xs, xs / "state", xs / "uploads", xs / "uploads" / "tk_1"):
        folder.mkdir(mode=0o700)
        folder.chmod(0o700)
    layout = host.Layout.from_env()
    install_id, project = "0123456789abcdef", "crewhub-0123abcd"
    manifest = {
        "schema": host.MANIFEST_SCHEMA, "version": "v2026.11.12", "commit": "a" * 40, "project": project, "install_id": install_id,
        "port": 18999, "files": [], "units": [], "images": {},
    }  # fmt: skip
    (xc / "install-manifest.json").write_text(json.dumps(manifest))
    (xc / "env").write_text(f"CHL_COMPOSE_PROJECT={project}\n")
    (xc / "compose.install.yaml").write_text(host.override_text(install_id))
    db = sqlite3.connect(layout.database)
    db.execute("CREATE TABLE notes (body TEXT)")
    db.execute("INSERT INTO notes VALUES ('kept across the road')")
    db.execute("PRAGMA user_version = 7")
    db.commit()
    db.close()
    (xs / "uploads" / "tk_1" / "a.txt").write_bytes(b"an upload\n")
    return layout


def test_a_backup_of_the_cut_program_is_accepted_by_crewhub_service_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = Path(os.path.realpath(tmp_path))
    # This fixture has a host database. The legacy macOS container used a volume.
    monkeypatch.setattr(host.hostpath, "state_in_volume", lambda *, platform=None: False)
    layout = _install_tree(root, monkeypatch)
    assert host.main(["backup"]) == 0, capsys.readouterr().err
    made = sorted((layout.state / "backup").glob("crewhub-backup-*.tar"))
    assert len(made) == 1 and made[0].name.startswith("crewhub-backup-v2026.11.12-")
    # the service road: a throwaway service state folder with a database and uploads of its own, which the restore replaces
    xs = root / "service-xs"
    for folder in (xs, xs / "state", xs / "uploads", xs / "backup"):
        folder.mkdir(mode=0o700)
    other = sqlite3.connect(xs / "state" / "crewhub.db")
    other.execute("CREATE TABLE other (x)")
    other.commit()
    other.close()
    fs, db = service_fs.RealFs(root), service_cmd.RealDb()
    source = service_restore.inspect_source(fs, db, made[0], known_schema=7)
    assert (source.kind, source.schema) == ("archive", 7)
    service_restore.apply(fs, db, xs, source)
    back = sqlite3.connect(xs / "state" / "crewhub.db")
    assert back.execute("SELECT body FROM notes").fetchall() == [("kept across the road",)]
    back.close()
    assert (xs / "uploads" / "tk_1" / "a.txt").read_bytes() == b"an upload\n"
