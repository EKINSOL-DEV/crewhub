"""CL-297 S2: the sidecar program of the desktop app (apps/desktop/sidecar/entry.py). No server, no herdr, no real tool is started."""

import argparse
import importlib
import importlib.util
import os
import re
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from world_db import on_conn

ROOT = Path(__file__).resolve().parents[3]
ENTRY = ROOT / "apps" / "desktop" / "sidecar" / "entry.py"


def load():
    spec = importlib.util.spec_from_file_location("desktop_sidecar_under_test", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = load()


def test_the_program_starts_itself_only_with_the_four_bundled_scripts() -> None:
    worker = entry.script_folder("decode_worker.py") / "decode_worker.py"
    form = entry.script_form(["exe", "-I", "-B", str(worker), "1000"])
    assert form == (worker.resolve(), ["1000"])  # the decode worker call of the API
    client = entry.script_folder("crewhub.py") / "crewhub.py"
    assert entry.script_form(["exe", str(client), "deliver", "next", "--json"]) == (
        client.resolve(),
        ["deliver", "next", "--json"],
    )
    assert (
        entry.script_form(["exe", "serve", "--data-dir", "x"]) is None
    )  # a mode word is not a script
    with pytest.raises(SystemExit) as refused:
        entry.script_form(["exe", "/etc/passwd.py"])  # any other path is refused, never run
    assert refused.value.code == entry.EXIT_USAGE
    with pytest.raises(SystemExit):
        entry.script_form(
            ["exe", str(Path(__file__).resolve())]
        )  # a real .py file outside the bundle folders too


def test_check_schema_is_read_only_and_names_a_newer_database(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(entry, "highest_migration", lambda: 63)
    args = type("A", (), {"data_dir": str(tmp_path), "owner_id": "owner"})()
    assert entry.mode_check_schema(args) == 0  # no database yet: nothing is created
    assert not (tmp_path / "state").exists()
    entry.claim_data_dir(tmp_path)
    (tmp_path / "state").mkdir()
    db = tmp_path / "state" / "crewhub.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 63")
    conn.commit()
    conn.close()
    assert entry.mode_check_schema(args) == 0
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 64")
    conn.commit()
    conn.close()
    before = db.read_bytes()
    assert entry.mode_check_schema(args) == entry.EXIT_NEWER and "NEWER" in capsys.readouterr().out
    assert db.read_bytes() == before  # opened read-only: not a byte changed
    db.write_bytes(b"this is not a database at all")
    assert entry.mode_check_schema(args) == entry.EXIT_UNREADABLE


@pytest.fixture(autouse=True)
def _no_fsync(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing here tests durability: an fsync costs 10-15 ms on this disk and the key and database writes make dozens."""
    monkeypatch.setattr(os, "fsync", lambda _fd: None)


def migrated(db) -> None:  # noqa: ANN001
    """The migrated, empty database from the set's one template (conftest: sqlite backup, 2 ms) instead of 60 migration files (70 ms)."""
    from conftest import template

    on_conn(db, template().backup)


def test_the_serve_environment_is_names_and_paths_on_loopback_and_the_parent_watch_fires(
    tmp_path, monkeypatch
) -> None:
    env = entry.serve_environment(tmp_path, 18091)
    assert env["CHL_HOST"] == "127.0.0.1" and env["CHL_PORT"] == "18091"
    assert env["CHL_JOBS_STATUS_FILE"] == str(
        tmp_path / "jobs-status.json"
    )  # S8: the one file the status route reads
    assert (
        env["CHL_STATE_DIR"] == str(tmp_path / "state")
        and env["CHL_ALLOWED_ORIGINS"] == "http://127.0.0.1:18091"
    )
    assert [n for n in env if "KEY" in n or "PASSWORD" in n or "SECRET" in n] == [
        "CHL_PLUGIN_SECRETS_KEY_FILE"
    ]  # the one file path the API reads
    assert not any(v.startswith(("chl_", "chh_", "chs_")) for v in env.values())
    assert len(env["CHL_SOCKET_PATH"]) <= entry.SOCKET_PATH_LIMIT + len("/api.sock")
    gone = []
    real_kill = os.kill

    def fake_kill(pid, sig):  # noqa: ANN001, ANN202
        if pid == 999_999_999:
            raise ProcessLookupError  # no such process: no real child needed
        return real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", fake_kill)
    thread = entry.watch_parent(999_999_999, lambda: gone.append(1), interval=0.01)
    thread.join(timeout=2)
    assert gone == [1]  # the pid is gone: the callback ran once
    assert entry.parent_alive(os.getpid())


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_the_build_scripts_parse() -> None:
    for script in (ROOT / "apps" / "desktop" / "scripts").glob("*.sh"):
        assert subprocess.run(["bash", "-n", str(script)], check=False).returncode == 0  # noqa: S603, S607


def test_the_setup_code_goes_to_stdout_only_and_only_while_setup_is_open(
    tmp_path, capsys, monkeypatch
) -> None:
    from crewhub_loops.auth import setup_token
    from crewhub_loops.db.connection import Database

    env = entry.serve_environment(tmp_path, 0)
    assert (
        env["CHL_CONFIG_DIR"].endswith("config/generic") and env["CHL_OWNER_USER_ID"] == "owner"
    )  # nobody seeded; the owner id is named
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    entry.claim_data_dir(tmp_path)  # the pytest folder is empty and 0700: adopted
    (tmp_path / "state").mkdir()
    db = Database(tmp_path / "state" / "crewhub.db")
    migrated(db)  # a fresh database: setup is open, no user
    db.close()
    args = type("A", (), {"data_dir": str(tmp_path), "owner_id": "owner"})()
    assert entry.mode_setup_code(args) == 0
    first = capsys.readouterr()
    assert (
        setup_token.TOKEN_RE.fullmatch(first.out.strip()) and first.err == ""
    )  # the code on stdout, nothing on stderr
    assert entry.mode_setup_code(args) == 0
    assert capsys.readouterr().out.strip() != first.out.strip()  # a second call rotates
    db = Database(tmp_path / "state" / "crewhub.db")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('owner', 'user', 'Owner', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('owner', 'admin', '2026-01-01T00:00:00Z')"
        )
    db.close()
    assert entry.mode_setup_code(args) == entry.EXIT_NEWER  # an account exists: closed, no code
    out = capsys.readouterr()
    assert out.out == "" and "closed" in out.err


def _keys():
    return entry.appkeys()


def test_a_key_file_is_0400_never_replaced_and_its_digest_is_the_files(tmp_path) -> None:
    import hashlib

    keys = _keys()
    secrets_path = tmp_path / "secrets"
    fd = keys.open_secrets(secrets_path)
    try:
        assert oct(secrets_path.stat().st_mode & 0o777) == "0o700"  # made 0700
        digest, inode = keys.make_key(fd, "agent", "builder")
        written = (secrets_path / "agent-builder.key").read_bytes()
        assert (
            written.startswith(b"chl_")
            and len(written) == 47
            and digest == hashlib.sha256(written).hexdigest()
        )
        assert oct((secrets_path / "agent-builder.key").stat().st_mode & 0o777) == "0o400"
        with pytest.raises(FileExistsError):
            keys.make_key(fd, "agent", "builder")  # never replaced
        assert (secrets_path / "agent-builder.key").read_bytes() == written
        keys.make_key(fd, "host", "mac")
        assert (secrets_path / "host-mac.key").read_bytes().startswith(b"chh_")
        assert not [
            p for p in secrets_path.iterdir() if p.name.startswith(".")
        ]  # no temporary file is left
    finally:
        os.close(fd)
    secrets_path.chmod(0o770)
    with pytest.raises(keys.KeyError_):
        keys.open_secrets(secrets_path)  # a folder others can enter is refused


def test_provision_makes_the_keys_registers_digests_only_and_waits_for_the_lead(
    tmp_path, capsys, monkeypatch
) -> None:
    from crewhub_loops.auth.agents import AgentKeys
    from crewhub_loops.db.connection import Database

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    data = tmp_path / "data"
    for name, value in entry.serve_environment(data, 0).items():
        monkeypatch.setenv(name, value)
    entry.claim_data_dir(data)
    (data / "state").mkdir(parents=True)
    db = Database(data / "state" / "crewhub.db")
    migrated(db)
    db.close()
    args = type("A", (), {"data_dir": str(data), "owner_id": "owner"})()
    assert entry.mode_provision(args) == entry.EXIT_WAITING  # no lead named yet
    first = capsys.readouterr().out
    assert (
        "agent-builder.key: made" in first
        and "host-" in first
        and "the lead (not named yet): waiting" in first
    )
    assert "chl_" not in first and "chh_" not in first  # fixed words and file names only
    secrets_path = data / "secrets"  # CL-335: the app's own folder
    assert sorted(p.name for p in secrets_path.iterdir() if p.name.startswith("agent-")) == [
        "agent-builder.key",
        "agent-postman.key",
        "agent-team-probe.key",
    ]
    assert oct((secrets_path / "host.id").stat().st_mode & 0o777) == "0o600"
    db = Database(data / "state" / "crewhub.db")
    registered = {
        a.id: [k.scope for k in a.keys] for a in AgentKeys(db).list_agents(with_keys=True)
    }
    db.close()
    assert registered["builder"] == ["agent"] and registered["postman"] == [
        "agent"
    ]  # digests are in the database
    assert entry.mode_provision(args) == entry.EXIT_WAITING
    assert "agent-builder.key: kept" in capsys.readouterr().out  # a second run keeps every file


def test_the_crewhub_command_is_written_kept_and_never_replaces_a_foreign_file(
    tmp_path, capsys
) -> None:
    data = tmp_path / "data"
    command = tmp_path / "bin" / "crewhub"
    args = type("A", (), {"data_dir": str(data), "command": str(command)})()
    assert entry.mode_install_command(args) == 0 and "written" in capsys.readouterr().out
    text = command.read_text()
    assert (
        text.startswith("#!/bin/sh\n")
        and 'cli "$@"' in text
        and oct(command.stat().st_mode & 0o777) == "0o755"
    )
    assert (data / "bin" / "crewhub-sidecar").is_symlink()
    assert entry.mode_install_command(args) == 0 and "kept" in capsys.readouterr().out
    command.write_text("#!/bin/sh\necho mine\n")
    assert entry.mode_install_command(
        args
    ) == entry.EXIT_ATTENTION and command.read_text().endswith(
        "echo mine\n"
    )  # not ours: left alone


def test_a_failed_registration_leaves_no_key_and_an_interrupted_one_is_reported(
    tmp_path, capsys, monkeypatch
) -> None:
    from crewhub_loops.auth.agents import AgentKeys
    from crewhub_loops.db.connection import Database

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    data = tmp_path / "data"
    for name, value in entry.serve_environment(data, 0).items():
        monkeypatch.setenv(name, value)
    entry.claim_data_dir(data)
    (data / "state").mkdir(parents=True)
    db = Database(data / "state" / "crewhub.db")
    migrated(db)
    db.close()
    args = type("A", (), {"data_dir": str(data), "owner_id": "owner"})()
    secrets_path = data / "secrets"  # CL-335: the app's own folder

    def refuse(self, agent, digest, *, scope="agent"):  # noqa: ANN001
        raise OSError("the database is locked")  # a failure that is not a domain error

    monkeypatch.setattr(AgentKeys, "register_digest", refuse)
    assert entry.mode_provision(args) == entry.EXIT_ATTENTION
    assert "agent-builder.key: attention" in capsys.readouterr().out
    assert not list(secrets_path.glob("agent-*.key")) and not list(
        secrets_path.glob(".pending-*")
    )  # the key that was installed is gone again
    monkeypatch.undo()
    for name, value in entry.serve_environment(data, 0).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HOME", str(home))
    keys = entry.appkeys()
    fd = keys.open_secrets(secrets_path)
    try:
        keys.pending_start(
            fd, "agent", "builder"
        )  # an interrupted run: a note, and a key nobody registered
        keys.make_key(fd, "agent", "builder")
    finally:
        os.close(fd)
    assert entry.mode_provision(args) == entry.EXIT_ATTENTION
    out = capsys.readouterr().out
    assert (
        "agent-builder.key: attention" in out and "agent-postman.key: made" in out
    )  # reported, not trusted; the others go on
    (secrets_path / "agent-postman.key").chmod(0o644)
    assert (
        entry.mode_provision(args) == entry.EXIT_ATTENTION
        and "agent-postman.key: attention" in capsys.readouterr().out
    )  # a readable key is not kept
    assert (
        oct((secrets_path / "agent-postman.key").stat().st_mode & 0o777) == "0o644"
    )  # and not replaced
    note = next(secrets_path.glob(".pending-*"))
    assert (
        oct(note.stat().st_mode & 0o777) == "0o600" and "chl_" not in note.read_text()
    )  # the note holds a scope, a name and a time, no key


def test_the_command_and_its_link_are_replaced_only_when_the_app_made_them_and_they_are_unchanged(
    tmp_path, capsys
) -> None:
    data = tmp_path / "data"
    command = tmp_path / "bin" / "crewhub"
    args = type("A", (), {"data_dir": str(data), "command": str(command)})()
    assert entry.mode_install_command(args) == 0
    capsys.readouterr()
    command.write_text(command.read_text() + "# edited by the person\n")
    assert (
        entry.mode_install_command(args) == entry.EXIT_ATTENTION
    )  # changed since the app wrote it: left alone
    assert (
        command.read_text().endswith("# edited by the person\n")
        and "not replaced" in capsys.readouterr().err
    )
    other = tmp_path / "other"
    other.write_text(
        "#!/bin/sh\n# made by the crewhub app; remove this file to take the command away\necho not ours\n"
    )  # quotes our mark: no provenance
    args2 = type("A", (), {"data_dir": str(tmp_path / "d2"), "command": str(other)})()
    assert entry.mode_install_command(args2) == entry.EXIT_ATTENTION and other.read_text().endswith(
        "echo not ours\n"
    )
    entry.claim_data_dir(tmp_path / "d3")
    link = tmp_path / "d3" / "bin" / "crewhub-sidecar"
    link.parent.mkdir(parents=True)
    link.write_text("not a link of the app")  # an unrelated file where the app's link goes
    args3 = type("A", (), {"data_dir": str(tmp_path / "d3"), "command": str(tmp_path / "c3")})()
    assert (
        entry.mode_install_command(args3) == entry.EXIT_ATTENTION
        and link.read_text() == "not a link of the app"
    )
    folder = tmp_path / "wide"
    folder.mkdir()
    folder.chmod(0o755)
    entry.make_private(folder)  # an existing wider folder is tightened
    assert oct(folder.stat().st_mode & 0o777) == "0o700"


def test_an_enrolled_host_key_survives_a_failed_host_id_write_and_a_newcomer_is_never_destroyed(
    tmp_path, capsys, monkeypatch
) -> None:
    from crewhub_loops.db.connection import Database

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    data = tmp_path / "data"
    for name, value in entry.serve_environment(data, 0).items():
        monkeypatch.setenv(name, value)
    entry.claim_data_dir(data)
    (data / "state").mkdir(parents=True)
    db = Database(data / "state" / "crewhub.db")
    migrated(db)
    db.close()
    keys = entry.appkeys()
    real = keys.write_private

    def host_id_fails(directory, filename, text):  # noqa: ANN001
        if filename == "host.id":
            raise OSError("disk full")
        return real(directory, filename, text)

    monkeypatch.setattr(keys, "write_private", host_id_fails)
    args = type("A", (), {"data_dir": str(data), "owner_id": "owner"})()
    assert entry.mode_provision(args) == entry.EXIT_ATTENTION
    out = capsys.readouterr().out
    secrets_path = data / "secrets"  # CL-335: the app's own folder
    host_key = next(secrets_path.glob("host-*.key"))
    assert f"{host_key.name}: attention" in out and list(
        secrets_path.glob(".pending-host-*")
    )  # enrolled: the key and the note stay
    # a newcomer put at the name while the app exchanges its own file is never destroyed
    mine = tmp_path / "mine"
    mine.write_text("old")
    identity = entry._identity(mine.lstat())

    def newcomer_takes_the_name(dest):  # noqa: ANN001
        dest.write_text("newcomer")
        raise FileExistsError

    outcome = entry.replace_ours(mine, identity, lambda moved: True, newcomer_takes_the_name)
    assert outcome == "changed" and mine.read_text() == "newcomer"  # the newcomer holds the name
    assert (
        next(tmp_path.glob(".mine.old.*")).read_text() == "old"
    )  # and the old file is kept beside it, not lost
    other = tmp_path / "other"
    other.write_text("replaced meanwhile")
    assert (
        entry.replace_ours(other, [0, 0], lambda moved: True, lambda dest: dest.write_text("new"))
        == "changed"
    )
    assert (
        other.read_text() == "replaced meanwhile"
    )  # what was moved was not what was checked: put back untouched


def test_the_decode_watchdog_is_switched_on_for_macos_only(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert "CHL_DECODE_WATCHDOG" not in entry.serve_environment(
        tmp_path, 0
    )  # anywhere but macOS the variable is not even set
    monkeypatch.setattr(sys, "platform", "darwin")
    assert entry.serve_environment(tmp_path, 0)["CHL_DECODE_WATCHDOG"] == "1"


def _listing(folder):
    return sorted(
        (
            str(p.relative_to(folder)),
            p.lstat().st_size,
            p.lstat().st_mtime_ns,
            oct(p.lstat().st_mode & 0o7777),
        )
        for p in [folder, *folder.rglob("*")]
    )


def _refused(folder) -> int:
    with pytest.raises(SystemExit) as refused:
        entry.claim_data_dir(entry.supplied(str(folder)))
    return refused.value.code


def test_a_data_folder_is_used_only_when_it_is_the_apps_own(tmp_path, monkeypatch, capsys) -> None:
    fresh = tmp_path / "fresh"
    entry.claim_data_dir(fresh)  # does not exist: made 0700 with the marker
    marker = fresh / entry.DATA_MARKER
    assert (
        oct(fresh.stat().st_mode & 0o777) == "0o700"
        and oct(marker.stat().st_mode & 0o777) == "0o600"
    )
    assert marker.read_text().splitlines()[0] == "crewhub-loops-app v1"
    entry.claim_data_dir(fresh)  # its own again
    fresh.chmod(0o755)
    assert (
        _refused(fresh) == entry.EXIT_FOREIGN and oct(fresh.stat().st_mode & 0o777) == "0o755"
    )  # a wider mode is refused, NOT tightened
    fresh.chmod(0o700)
    marker.chmod(0o644)
    assert _refused(fresh) == entry.EXIT_FOREIGN  # a marker that others can write is not a marker
    marker.chmod(0o600)
    marker.write_text("crewhub-loops-app v1\n" + "x" * 300)
    marker.chmod(0o600)
    assert _refused(fresh) == entry.EXIT_FOREIGN  # over 256 bytes
    marker.write_text("crewhub-loops-app v1\n")
    entry.claim_data_dir(fresh)

    older = tmp_path / "older apps data"  # an older app's folder with a database and no marker
    older.mkdir(mode=0o700)
    (older / "crewhub.db").write_bytes(b"x" * 1000)
    (older / "errors.jsonl").write_text("{}\n")
    before = _listing(older)
    assert _refused(older) == entry.EXIT_FOREIGN
    assert (
        _listing(older) == before and not (older / entry.DATA_MARKER).exists()
    )  # not a byte, a mode or a name changed
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name, value in entry.serve_environment(older, 0).items():
        monkeypatch.setenv(name, value)
    args = type("A", (), {"data_dir": str(older), "owner_id": "owner"})()
    with pytest.raises(SystemExit):
        entry.mode_provision(args)  # every writing mode asks first
    assert (
        _listing(older) == before and list(home.iterdir()) == []
    )  # and nothing was made in the home either

    # a link given as the data folder is never followed, to an empty 0700 folder or to a marked one
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target)
    assert (
        _refused(link) == entry.EXIT_FOREIGN and list(target.iterdir()) == []
    )  # the empty target was not adopted
    assert (
        _refused(tmp_path / "link" / "inner") == entry.EXIT_FOREIGN
    )  # nor a path that goes through a link
    marked_link = tmp_path / "marked_link"
    marked_link.symlink_to(fresh)
    assert _refused(marked_link) == entry.EXIT_FOREIGN
    assert (
        _refused(tmp_path / "x" / ".." / "fresh") == entry.EXIT_FOREIGN
    )  # `..` is refused, not collapsed
    a_file = tmp_path / "a_file"
    a_file.write_text("x")
    assert _refused(a_file) == entry.EXIT_FOREIGN  # not a folder: exit 6, not 1

    empty = tmp_path / "empty"
    empty.mkdir(mode=0o700)
    entry.claim_data_dir(empty)  # empty, ours, 0700: adopted
    assert (empty / entry.DATA_MARKER).is_file()
    wide = tmp_path / "wide"
    wide.mkdir()
    wide.chmod(0o755)
    assert _refused(wide) == entry.EXIT_FOREIGN and list(wide.iterdir()) == []
    finder = tmp_path / "finder"  # a folder the Finder opened: .DS_Store is contents
    finder.mkdir(mode=0o700)
    (finder / ".DS_Store").write_bytes(b"")
    assert _refused(finder) == entry.EXIT_FOREIGN and not (finder / entry.DATA_MARKER).exists()
    capsys.readouterr()


def test_the_cli_the_jobs_and_check_schema_ask_before_they_touch_anything(
    tmp_path, monkeypatch, capsys
) -> None:
    import sqlite3

    foreign = tmp_path / "foreign"
    (foreign / "state").mkdir(parents=True)
    foreign.chmod(0o700)
    conn = sqlite3.connect(foreign / "state" / "crewhub.db")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()
    for extra in (foreign / "state").glob("crewhub.db-*"):
        extra.unlink()  # a WAL database without its companions: a read-only open would CREATE them
    before = _listing(foreign)
    args = type("A", (), {"data_dir": str(foreign)})()
    monkeypatch.setattr(entry, "highest_migration", lambda: 63)
    with pytest.raises(SystemExit) as refused:
        entry.mode_check_schema(args)
    assert (
        refused.value.code == entry.EXIT_FOREIGN and _listing(foreign) == before
    )  # no SQLite open, no -wal, no -shm, no "success"
    empty = tmp_path / "empty"
    empty.mkdir(mode=0o700)
    assert (
        entry.mode_check_schema(type("A", (), {"data_dir": str(empty)})()) == 0
        and list(empty.iterdir()) == []
    )  # empty: "no data", nothing made
    assert (
        entry.mode_check_schema(type("A", (), {"data_dir": str(tmp_path / "absent")})()) == 0
        and not (tmp_path / "absent").exists()
    )

    monkeypatch.setenv("CHL_APP_DATA", str(foreign))
    client = entry.script_folder("crewhub.py") / "crewhub.py"
    for argv in (
        ["exe", "cli", "--help"],
        ["exe", "host-watch", "--help"],
        ["exe", str(client), "--help"],
    ):  # the mode form and the script form
        with pytest.raises(SystemExit) as gate:
            entry.main(argv)
        assert gate.value.code == entry.EXIT_FOREIGN
    assert _listing(foreign) == before
    monkeypatch.setenv("CHL_APP_DATA", str(empty))
    with pytest.raises(SystemExit):
        entry.main(
            ["exe", "cli", "--help"]
        )  # an empty UNMARKED folder is not the app's own either: the CLI never adopts
    assert list(empty.iterdir()) == []
    capsys.readouterr()


def test_the_cli_and_the_jobs_write_only_inside_the_claimed_folder_and_a_refused_adoption_leaves_nothing(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("CHL_APP_DATA", raising=False)
    with pytest.raises(SystemExit) as unnamed:
        entry.main(
            ["exe", "cli", "--help"]
        )  # no CHL_APP_DATA: the CLI has nowhere to write, so it does not run
    assert unnamed.value.code == entry.EXIT_FOREIGN
    monkeypatch.setenv("CHL_APP_DATA", str(tmp_path / "absent"))
    with pytest.raises(SystemExit) as absent:
        entry.main(
            ["exe", "postman-watch"]
        )  # an absent folder is not "fine" for a writing dispatch
    assert absent.value.code == entry.EXIT_FOREIGN and not (tmp_path / "absent").exists()

    data = tmp_path / "data"
    entry.claim_data_dir(data)
    for name, outside in (
        ("CREWHUB_CACHE_DIR", "/tmp/elsewhere"),
        ("XDG_RUNTIME_DIR", "/tmp/elsewhere"),
        ("POSTMAN_RECEIPTS_DIR", "/tmp/elsewhere"),
        ("POSTMAN_WATCH_STATE", "/tmp/elsewhere"),
    ):
        monkeypatch.setenv(name, outside)  # what the environment brought does not count
    entry.bind_write_destinations(data)
    for name in (
        "CREWHUB_CACHE_DIR",
        "XDG_RUNTIME_DIR",
        "POSTMAN_RECEIPTS_DIR",
        "POSTMAN_WATCH_STATE",
    ):
        assert os.environ[name].startswith(
            str(data) + "/"
        )  # every write destination is inside the claimed folder
    assert oct((data / "postman" / "receipts").stat().st_mode & 0o777) == "0o700"

    # an adoption that fails after the marker was made takes the marker away again
    empty = tmp_path / "empty"
    empty.mkdir(mode=0o700)
    calls = []
    real_names = entry._names

    def second_listing_shows_a_newcomer(fd):  # noqa: ANN001
        calls.append(1)
        return real_names(fd) + (["newcomer"] if len(calls) > 1 else [])

    monkeypatch.setattr(entry, "_names", second_listing_shows_a_newcomer)
    with pytest.raises(SystemExit):
        entry.claim_data_dir(empty)
    assert list(empty.iterdir()) == []  # the marker THIS attempt made is gone
    monkeypatch.undo()

    # a strange umask does not give a folder or a marker the wrong mode
    old = os.umask(0o200)
    try:
        odd = tmp_path / "odd"
        entry.claim_data_dir(odd)
    finally:
        os.umask(old)
    assert (
        oct(odd.stat().st_mode & 0o777) == "0o700"
        and oct((odd / entry.DATA_MARKER).stat().st_mode & 0o777) == "0o600"
    )

    # a filesystem error in a reading mode is a refusal that names the path, never a traceback
    def broken(fd, path):  # noqa: ANN001
        raise OSError("I/O error")

    monkeypatch.setattr(entry, "_check_folder", broken)
    with pytest.raises(SystemExit) as failed:
        entry.require_own_folder(data, allow_empty=False)
    assert failed.value.code == entry.EXIT_FOREIGN


# ---- S7: the supervisor of the three jobs ---------------------------------------------------------------------------------------------------------


def _supervisor():
    sys.path.insert(0, str(ENTRY.parent))
    try:
        return entry.sibling("supervisor")
    finally:
        sys.path.remove(str(ENTRY.parent))


def _job(sup, name, **kw):
    return sup.Job(
        name, [name], {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}, lambda: True, **kw
    )


class FakeWorld:
    """The supervisor's process calls and its clock, faked: no real child, no real wait, no sleeping. A script per start says how the leader behaves
    (`exit_at` seconds after its start, `code`, whether it `leaves_on_term`) and which helpers its group holds (`helpers`: each may `ignores_term`).
    The fake REFUSES (AssertionError) any signal, look or wait on a group whose leader was already reaped: that is the kill rule."""

    def __init__(self) -> None:
        self.t = 0.0
        self.plan: dict[str, list[dict]] = {}
        self.procs: dict[int, dict] = {}
        self.events: list[tuple[float, str, int, str]] = []  # (time, what, pgid, detail)
        self.pid = 1000

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def _update(self, proc: dict) -> None:
        if (
            not proc["exited"]
            and proc["script"].get("exit_at") is not None
            and self.t - proc["started"] >= proc["script"]["exit_at"]
        ):
            proc.update(exited=True, code=proc["script"].get("code", 0))

    def popen(self, argv, env, log_fd, pass_fds=()):  # noqa: ANN001
        script = (
            (self.plan.get(argv[0]) or [{"exit_at": None}]).pop(0)
            if self.plan.get(argv[0])
            else {"exit_at": None}
        )
        if script.get("fail"):
            raise OSError("no such program")
        self.pid += 1
        pid = self.pid
        live = [p for p in self.procs.values() if p["name"] == argv[0] and not p["reaped"]]
        assert not live, "a second run of the same job started beside the first"
        helpers = [dict(h, alive=True) for h in script.get("helpers", [])]
        self.procs[pid] = dict(
            name=argv[0],
            script=script,
            started=self.t,
            exited=False,
            code=None,
            reaped=False,
            helpers=helpers,
        )
        self.events.append((self.t, "spawn", pid, argv[0]))
        world = self

        class Handle:
            def __init__(self) -> None:
                self.pid = pid
                self.returncode = None

            def wait(self, timeout=None):  # noqa: ANN001, ANN201
                proc = world.procs[pid]
                world._update(proc)
                assert proc["exited"], "wait() on a leader that is still running"
                proc["reaped"] = True
                world.events.append((world.t, "reap", pid, ""))
                return proc["code"]

        return Handle()

    def _alive(self, pgid: int) -> dict:
        proc = self.procs[pgid]
        assert not proc["reaped"], (
            "the group of a reaped leader was used (its id may belong to someone else now)"
        )
        self._update(proc)
        return proc

    def exit_code(self, pgid):  # noqa: ANN001, ANN201
        proc = self._alive(pgid)
        return proc["code"] if proc["exited"] else None

    def group_counts(self):  # noqa: ANN201
        self.probes = getattr(self, "probes", 0) + 1
        counts = {}
        for pgid, proc in self.procs.items():
            if proc["reaped"]:
                continue
            self._update(proc)
            counts[pgid] = 1 + sum(
                1 for h in proc["helpers"] if h["alive"]
            )  # the (possibly dead, unreaped) leader counts
        return counts

    def killpg(self, pgid, sig):  # noqa: ANN001, ANN201
        proc = self._alive(pgid)
        self.events.append(
            (self.t, "TERM" if sig == signal.SIGTERM else "KILL", pgid, proc["name"])
        )
        if sig == signal.SIGKILL:
            proc.update(exited=True, code=proc["code"] if proc["exited"] else 137)
            for h in proc["helpers"]:
                h["alive"] = False
        elif sig == signal.SIGTERM:
            if not proc["exited"] and proc["script"].get("leaves_on_term", True):
                proc.update(exited=True, code=0)
            for h in proc["helpers"]:
                if not h.get("ignores_term"):
                    h["alive"] = False


def _fake_supervisor(sup, tmp_path, jobs, world, **kw):
    return sup.Supervisor(tmp_path / "data", jobs, home=tmp_path, clock=world.now, ops=world, **kw)


def test_the_kill_rule_with_fakes_a_group_is_signalled_only_while_its_leader_is_unreaped_and_a_helper_gets_its_whole_grace(
    tmp_path,
) -> None:
    sup = _supervisor()
    world = FakeWorld()
    world.plan = {
        "quick": [{"exit_at": 0.0, "code": 0}],  # the leader exits at once, no helper
        "stubborn": [
            {"exit_at": None, "leaves_on_term": True, "helpers": [{"ignores_term": True}]}
        ],  # the leader leaves on TERM, a helper ignores it
        "leaver": [
            {"exit_at": 0.0, "code": 0, "helpers": [{}]}
        ],  # a normal exit with a surviving helper (it dies on TERM)
    }
    jobs = [
        _job(sup, "quick"),
        _job(sup, "stubborn"),
        _job(sup, "leaver", rounds=True, interval=30.0),
    ]
    runner = _fake_supervisor(sup, tmp_path, jobs, world, grace=5.0, crash_limit=50)
    for _ in range(8):
        runner.step()
        world.sleep(0.25)
    runner.stop_all()
    by = {}
    for when, what, pgid, _detail in world.events:
        by.setdefault(pgid, []).append((when, what))
    stubborn = next(pid for pid, p in world.procs.items() if p["name"] == "stubborn")
    term = next(t for t, w in by[stubborn] if w == "TERM")
    kill = next(t for t, w in by[stubborn] if w == "KILL")
    assert kill - term >= 5.0  # the helper had the WHOLE grace though its leader left on the TERM
    for _pgid, events in by.items():
        whats = [w for _t, w in events]
        assert (
            whats[-1] == "reap" and whats.count("reap") == 1
        )  # the reap is the LAST thing that happens to a group: nothing is signalled after it
    leaver = next(pid for pid, p in world.procs.items() if p["name"] == "leaver")
    assert "KILL" not in [
        w for _t, w in by[leaver]
    ]  # a helper that obeys TERM is gone before the grace ends: no KILL
    assert world.procs[leaver]["helpers"][0]["alive"] is False and all(
        p["reaped"] for p in world.procs.values()
    )


def test_restarts_the_crash_limit_exit_3_failed_spawns_and_rounds_with_fakes(tmp_path) -> None:
    sup = _supervisor()
    world = FakeWorld()
    world.plan = {
        "crashing": [{"exit_at": 0.1, "code": 1}] * 9,
        "refused": [{"exit_at": 0.1, "code": 3}] * 3,
        "unborn": [{"fail": True}] * 9,
        "ended": [{"exit_at": 0.1, "code": 0}] * 9,
        "probe": [{"exit_at": 0.1, "code": 0}] * 3 + [{"exit_at": 0.1, "code": 1}] * 9,
    }
    jobs = [
        _job(sup, "crashing"),
        _job(sup, "refused"),
        _job(sup, "unborn"),
        _job(sup, "ended"),
        _job(sup, "probe", rounds=True, interval=30.0),
    ]
    runner = _fake_supervisor(
        sup, tmp_path, jobs, world, crash_limit=5, crash_window=300.0, grace=5.0
    )
    runner.run(
        until=lambda: all(j.state in ("stopped", "needs attention") for j in jobs), pause=0.25
    )
    crashing, refused, unborn, ended, probe = jobs
    starts = [t for t, w, _p, name in world.events if w == "spawn" and name == "crashing"]
    gaps = [round(b - a - 0.1) for a, b in zip(starts, starts[1:], strict=False)]
    assert (
        gaps == [1, 2, 4, 8] and crashing.state == "stopped" and "5 failures" in crashing.word
    )  # backoff 1, 2, 4, 8, then the fifth failure stops it
    assert (
        refused.state == "needs attention"
        and len([1 for _t, w, _p, n in world.events if w == "spawn" and n == "refused"]) == 1
    )  # exit 3: once, no restart
    assert (
        unborn.state == "stopped" and unborn.restarts == 4
    )  # a spawn that fails is that job's failure; the supervisor went on
    assert (
        ended.state == "stopped" and ended.restarts == 4
    )  # a watcher that ends by itself is restarted through the same accounting
    probe_starts = [t for t, w, _p, n in world.events if w == "spawn" and n == "probe"]
    assert [round(b - a) for a, b in zip(probe_starts[:3], probe_starts[1:3], strict=False)] == [
        30,
        30,
    ]  # successful rounds: 30 s apart, never overlapping (the fake refuses an overlap)
    assert (
        probe.state == "stopped" and "herdr" in probe.word
    )  # then failing rounds count like crashes (and back off 1, 2, 4 ... not 30 s)
    runner.stop_all()


def test_files_planted_in_the_way_are_refused_and_the_old_agent_check_fails_safe(tmp_path) -> None:
    sup = _supervisor()
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    outside = tmp_path / "outside.txt"
    outside.write_text("someone else's file")
    outside.chmod(0o644)
    (data / "logs").mkdir(mode=0o700)
    os.link(
        outside, data / "logs" / "host-watch.log"
    )  # a hard link to another file, planted as the log
    with pytest.raises(SystemExit):
        sup.open_log(data / "logs" / "host-watch.log")
    assert (
        outside.read_text() == "someone else's file"
        and oct(outside.stat().st_mode & 0o777) == "0o644"
    )  # not written, not chmodded
    fifo = data / "logs" / "team-probe.log"
    os.mkfifo(fifo)
    with pytest.raises(SystemExit):
        sup.open_log(fifo)  # a FIFO cannot hang the supervisor
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (data / "postman").symlink_to(elsewhere)  # a symlink where the receipts' parent goes
    data_fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(SystemExit):
            sup.open_subdirs(data_fd, ["postman", "receipts"])
    finally:
        os.close(data_fd)
    assert list(elsewhere.iterdir()) == []  # nothing was made through the link

    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    assert sup.plist_state(tmp_path, "postman-watch") == "absent"
    (agents / "dev.crewhub.postman-watch.plist").write_text("<!-- crewhub-loops-launchd -->")
    (agents / "dev.crewhub.host-watch.plist").write_text("an unrelated file of the same name")
    (agents / "dev.crewhub.team-probe.plist").write_text(
        "<!-- crewhub-loops-launchd -->" + "x" * 70000
    )
    assert (
        sup.plist_state(tmp_path, "postman-watch") == "present"
        and sup.plist_state(tmp_path, "host-watch") == "absent"
    )
    assert sup.plist_state(tmp_path, "team-probe") == "unsafe"  # oversized and marked: NOT "absent"
    other = tmp_path / "other"
    (other / "Library").mkdir(parents=True)
    (other / "Library" / "LaunchAgents").symlink_to(agents)
    assert sup.plist_state(other, "postman-watch") == "unsafe"  # a link on the way
    started = []
    jobs = [
        sup.Job(
            "postman-watch", ["/bin/sh", "-c", "exit 0"], {}, lambda: started.append(1) or True
        ),
        sup.Job("team-probe", ["/bin/sh", "-c", "exit 0"], {}, lambda: started.append(2) or True),
    ]
    runner = sup.Supervisor(tmp_path / "d2", jobs, home=tmp_path, grace=0.2)
    runner.run(until=lambda: True)
    assert (
        started == []
        and jobs[0].state == "old agent present"
        and jobs[1].state == "needs attention"
    )  # neither is started
    env = sup.job_env({"PATH": "/evil:/bin", "HOME": "/h", "SECRET": "x"}, {}, 4242, tmp_path)
    assert (
        env["PATH"] == sup.SYSTEM_PATH and "SECRET" not in env and env["CHL_PARENT_PID"] == "4242"
    )  # the fixed system PATH, set here


def test_a_second_supervisor_is_refused_by_the_lock(tmp_path) -> None:
    sup = _supervisor()
    data = tmp_path / "data"
    first = sup.Supervisor(data, [], home=tmp_path)
    assert (
        first.take_lock() is True and sup.Supervisor(data, [], home=tmp_path).take_lock() is False
    )  # jobs.lock: no second set of jobs


def test_cleanup_logging_never_raises_probes_are_one_per_tick_and_orphans_and_unreadable_homes_are_refused(
    tmp_path, monkeypatch
) -> None:
    sup = _supervisor()
    # 2 + 3: a jobs.log that cannot be written must not abandon any group; one `ps` probe per tick serves all groups
    world = FakeWorld()
    world.plan = {
        "a": [{"exit_at": None, "leaves_on_term": False}],
        "b": [{"exit_at": None, "leaves_on_term": False}],
    }
    jobs = [_job(sup, "a"), _job(sup, "b")]
    runner = _fake_supervisor(sup, tmp_path, jobs, world, grace=1.0, crash_limit=50)
    runner.step()
    assert all(job.phase == "running" for job in jobs)

    def refuse(_text: str) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sup, "open_log", lambda _path: refuse(""))
    runner.log_fd = -1
    runner.stop_all()  # logging fails on every line: still no raise
    assert all(p["reaped"] for p in world.procs.values())  # both groups were finished
    ticks = world.t / 0.02
    assert world.probes <= ticks + 1  # one probe per tick for both groups, never one per group
    # 3: the stop budget the shell relies on is stated in both places and the shell waits longer
    main_rs = (
        Path(__file__).resolve().parents[3] / "apps" / "desktop" / "src-tauri" / "src" / "main.rs"
    ).read_text()
    assert "STOP_SUPERVISOR_S: u64 = 15" in main_rs
    assert sup.STOP_WORST_S == 12.0 and 15 > sup.STOP_WORST_S
    assert sup.GRACE_S + 5.0 + sup.PS_TIMEOUT_S * 2 <= sup.STOP_WORST_S
    # 4: a home that cannot be opened is "unsafe", only a missing one is "absent"
    assert sup.plist_state(tmp_path / "no-such-home", "host-watch") == "absent"
    locked = tmp_path / "locked"
    locked.mkdir()
    real_open = os.open

    def deny(path, *args, **kwargs):  # noqa: ANN001, ANN202
        if str(path) == str(locked):
            raise PermissionError(13, "denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny)
    assert sup.plist_state(locked, "host-watch") == "unsafe"
    monkeypatch.undo()
    # 5: already orphaned (parent pid 1) and no named parent: no job is started, nothing is taken
    monkeypatch.setattr(os, "getppid", lambda: 1)
    assert sup.serve_supervisor(tmp_path / "d5", tmp_path / "sec", 18091, 0, home=tmp_path) == 4
    assert not (tmp_path / "d5").exists()


def test_the_lab_binary_is_behind_a_feature_no_release_turns_on() -> None:
    """Nobody can compile Rust here, so the manifest's rules are read as data: `default-run` names a DECLARED binary (a [[bin]] on src/main.rs removes
    the inferred one), the lab binary needs the feature `lab`, and no default or release feature implies it."""
    import tomllib

    manifest = tomllib.loads((ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text())
    bins = {b["name"]: b for b in manifest["bin"]}
    assert manifest["package"]["default-run"] == "crewhub-desktop" and "crewhub-desktop" in bins
    assert "required-features" not in bins["crewhub-desktop"]
    assert bins["crewhub-desktop-lab"]["required-features"] == ["lab"]
    features = manifest["features"]
    assert "lab" in features and features.get("default", []) == []
    assert not any("lab" in implied for name, implied in features.items() if name != "lab")


def test_a_new_supervisor_waits_for_the_old_one_to_let_go_of_the_lock(tmp_path) -> None:
    """The app ended by SIGTERM, a logout or a crash and started again at once: the old supervisor holds jobs.lock while it stops its jobs (12 s at most).
    The new one waits (15 s) instead of giving the answer "another supervisor" and leaving the session without its jobs."""
    sup = _supervisor()
    data = tmp_path / "data"
    holder = sup.Supervisor(data, [], home=tmp_path)
    assert holder.take_lock()
    world = FakeWorld()
    real_sleep = world.sleep

    def sleep_and_release_at_3(seconds: float) -> None:
        real_sleep(seconds)
        if world.t >= 3.0 and holder.lock_fd >= 0:
            os.close(holder.lock_fd)  # the old supervisor is done
            holder.lock_fd = -1

    world.sleep = sleep_and_release_at_3  # type: ignore[method-assign]
    waiter = sup.Supervisor(data, [], home=tmp_path, clock=world.now, ops=world)
    assert waiter.take_lock_waiting(sup.LOCK_WAIT_S, lambda: False) is True and 3.0 <= world.t < 4.0
    # a lock that is never let go (a real second copy): False after the whole wait, never earlier
    other = sup.Supervisor(tmp_path / "data2", [], home=tmp_path)
    assert other.take_lock()
    world2 = FakeWorld()
    late = sup.Supervisor(tmp_path / "data2", [], home=tmp_path, clock=world2.now, ops=world2)
    assert (
        late.take_lock_waiting(sup.LOCK_WAIT_S, lambda: False) is False
        and world2.t >= sup.LOCK_WAIT_S
    )
    # told to stop (SIGTERM, the parent is gone) while waiting: it gives up at once
    world3 = FakeWorld()
    quick = sup.Supervisor(tmp_path / "data2", [], home=tmp_path, clock=world3.now, ops=world3)
    assert quick.take_lock_waiting(sup.LOCK_WAIT_S, lambda: True) is False and world3.t == 0.0
    assert sup.LOCK_WAIT_S > sup.STOP_WORST_S  # the wait outlasts the old supervisor's worst case


def test_the_shell_waits_a_bounded_time_for_its_port_before_the_problem_page() -> None:
    """Rust cannot be compiled here: the decision is read as text. 5 s in steps of 250 ms, a pure function with an injected probe and sleep (its own unit test in
    sidecar.rs), the problem page only after it, and a pending wait ends when a restart or a quit bumps the ticket."""
    main = (ROOT / "apps" / "desktop" / "src-tauri" / "src" / "main.rs").read_text()
    side = (ROOT / "apps" / "desktop" / "src-tauri" / "src" / "sidecar.rs").read_text()
    assert "const PORT_WAIT: Duration = Duration::from_secs(5);" in main
    assert "const PORT_STEP: Duration = Duration::from_millis(250);" in main
    assert (
        "sidecar::wait_for(PORT_WAIT, PORT_STEP, || sidecar::bind_listener(port).ok(), std::thread::sleep)"
        in main
    )
    assert (
        main.count("*state.boots.lock().unwrap() += 1;") == 2 and "!= ticket" in main
    )  # stop_children and restart_stack (CL-322: under the lock, after it was taken; it makes nothing old before) bump it; a start takes a ticket
    assert (
        "pub fn wait_for<T>(" in side
        and "fn the_wait_for_a_port_is_bounded_and_needs_no_socket_and_no_time" in side
    )
    assert 'show_problem(&app, "port")' in main and 'show_problem(app, "port")' in main


def test_the_checked_in_tauri_config_carries_no_bundling_and_no_lab_name() -> None:
    """S10a: the bundle is made through `--config` (build-app.sh); the file the Mac proved stays as it is. `bundle.active` false, no targets, no resources,
    no lab identifier, no mainBinaryName anywhere in it."""
    import json

    text = (ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text()
    conf = json.loads(text)
    assert conf["identifier"] == "be.ekinsol.crewhub"
    assert conf["bundle"]["active"] is False
    for key in ("targets", "resources", "createUpdaterArtifacts", "macOS"):
        assert key not in conf["bundle"]
    assert "mainBinaryName" not in conf
    assert "lab" not in text.lower()


def test_the_serve_argument_updater_is_on_or_off_and_reaches_only_the_serve_environment(
    tmp_path, monkeypatch
) -> None:
    """CL-297 S9c: the shell's fact "this build has an update key" travels as `serve --updater on|off`. Any other word is refused by the parser; absent
    means "not told"; the variable is set only for the two words; an inherited value is never what decides (mode_serve drops it, as for the web dir)."""
    import inspect

    monkeypatch.setenv("CHL_DESKTOP_UPDATER", "on")  # inherited: serve_environment never copies it
    assert "CHL_DESKTOP_UPDATER" not in entry.serve_environment(tmp_path, 0)
    assert "CHL_DESKTOP_UPDATER" not in entry.serve_environment(tmp_path, 0, updater="")
    assert "CHL_DESKTOP_UPDATER" not in entry.serve_environment(tmp_path, 0, updater="maybe")
    assert entry.serve_environment(tmp_path, 0, updater="on")["CHL_DESKTOP_UPDATER"] == "on"
    assert entry.serve_environment(tmp_path, 0, updater="off")["CHL_DESKTOP_UPDATER"] == "off"
    args = entry.parser().parse_args(["serve", "--data-dir", "x"])
    assert args.updater == ""
    assert (
        entry.parser().parse_args(["serve", "--data-dir", "x", "--updater", "off"]).updater == "off"
    )
    for word in ("maybe", "", "ON", "true"):
        with pytest.raises(SystemExit) as refused:
            entry.parser().parse_args(["serve", "--data-dir", "x", "--updater", word])
        assert refused.value.code == 2
    for mode in ("copy-data", "check-schema", "supervise"):
        with pytest.raises(SystemExit):  # no other mode takes the argument
            entry.parser().parse_args([mode, "--data-dir", "x", "--updater", "on"])
    source = inspect.getsource(entry.mode_serve)
    assert source.index('"CHL_DESKTOP_UPDATER"') < source.index("serve_environment(")


def test_the_app_without_updates_keeps_the_fixed_lines() -> None:
    """CL-297 TASK-4 step A (the app WITHOUT updates, product pull request 1), as one text guard (the Rust tests that say the same run only under `cargo test`,
    which `check.sh` does not): the release's Cargo features hold no `updater`; the checked-in config has no `plugins.updater`, no capability and no global
    Tauri API; the update plugin, `rfd` and the update modules exist only behind the feature; `build-app.sh` refuses every update option for a release; the
    lab knobs are read only in labknobs.rs behind the feature `lab`; the UNPROVEN sentence and the one-sentence page words stay."""
    import json

    shell = ROOT / "apps" / "desktop" / "src-tauri"
    src = shell / "src"
    config_text = (shell / "tauri.conf.json").read_text()
    config = json.loads(config_text)
    assert (
        "withGlobalTauri" not in config_text
        and "dangerousInsecureTransportProtocol" not in config_text
    )
    assert "plugins" not in config, (
        "a checked-in config with a plugin section would switch the updater on once the feature is"
    )
    capability = json.loads((shell / "capabilities" / "default.json").read_text())
    assert capability["permissions"] == []

    cargo = (shell / "Cargo.toml").read_text()
    features = cargo.split("[features]", 1)[1].split("\n[[bin]]", 1)[0]
    assert not re.search(r"(?m)^default\s*=", features), (
        "a default feature set would be what a release builds with"
    )
    assert 'updater = ["dep:tauri-plugin-updater", "dep:rfd"]' in features
    for line in features.splitlines():
        if line.startswith(("custom-protocol", "lab")):
            assert "updater" not in line, f"a release or lab feature implies updater: {line}"
    assert re.search(r"(?m)^tauri-plugin-updater = \{[^}]*optional = true", cargo)
    assert re.search(r"(?m)^rfd = \{[^}]*optional = true", cargo)
    assert not re.search(r"(?m)^tauri-plugin-dialog\s*=", cargo)

    main = (src / "main.rs").read_text()
    assert (
        '#[cfg(feature = "updater")]\nmod updater;' in main
        and '#[cfg(feature = "updater")]\nmod updateflow;' in main
    )
    assert (
        '#[cfg(feature = "lab")]\nmod labknobs;' in main
        and '#[cfg(feature = "lab")]\nmod labguard;' in main
    )
    assert 'cfg!(feature = "updater") && context.config().plugins.0.contains_key("updater")' in main
    lines = main.splitlines()
    for at, line in enumerate(lines):
        if "tauri_plugin_updater" in line and not line.lstrip().startswith("//"):
            assert any('feature = "updater"' in lines[j] for j in range(max(0, at - 3), at)), (
                f"main.rs:{at + 1}"
            )
    for path in sorted(src.glob("*.rs")):
        text = path.read_text()
        if path.name not in ("main.rs", "updater.rs", "updateflow.rs", "guards.rs"):
            assert "tauri_plugin_updater" not in text and "rfd::" not in text, path.name
    assert "tauri_plugin_dialog" not in main
    assert (
        "UNPROVEN: an update that the app itself downloads" in (src / "updateflow.rs").read_text()
    )

    updater = (src / "updater.rs").read_text()
    assert re.search(
        r'pub const URL_PREFIXES: \[&str; 2\] = \["https://dl\.crewhub\.dev/", "https://apps\.ekin\.cloud/crewhub/"\];',
        updater,
    )
    assert "pub const SIZE_CAP: u64 = 300 * 1024 * 1024;" in updater
    body = updater.split("pub fn run(", 1)[1].split("#[cfg(test)]", 1)[0]
    order = [
        "steps.download()",
        "steps.write_note(&note)",
        "steps.stop_stack()",
        "steps.copy_data()",
        "steps.keep_previous()",
        "steps.install()",
        "steps.release_claim()",
        "steps.restart()",
    ]
    at = [body.find(call) for call in order]
    assert all(i >= 0 for i in at), dict(zip(order, at, strict=True))
    assert at == sorted(at), "the steps of an update are not in the decided order"
    words = re.search(
        r"pub const WORDS: \[\(&str, &str, bool\); \d+\] = \[(.*?)\n\];", updater, re.S
    )
    assert words, "updater::WORDS is gone"
    for word, text in re.findall(r'\("(update\w*)", "(.*?)", (?:true|false)\)', words.group(1)):
        assert text.endswith(".") and not re.search(r"[.?!] ", text[:-1]), (
            f"{word} is not one sentence"
        )
    page = (shell / "ui" / "page.js").read_text()
    assert not re.search(r'(?m)^\s*updat\w*: "', page), (
        "an update word is back in page.js, an asset no feature can leave out"
    )
    assert "updating" not in page and "Check for updates" not in page

    knobs = (src / "labknobs.rs").read_text()
    names = re.findall(r'"(CHL_(?:APP_EXIT_AFTER_S|TEST_[A-Z_]+|UPDATE_[A-Z_]+))"', knobs)
    assert len(names) >= 12, names
    for path in sorted(src.glob("*.rs")):
        text = path.read_text().split("#[cfg(test)]", 1)[0]
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
        assert "CHL_ALLOW_" + "NEWER_SCHEMA" not in text, path.name
        if path.name not in ("labknobs.rs", "guards.rs"):
            for name in names:
                assert name not in text, (
                    f"{name} is named in {path.name}: a lab knob is read only in labknobs.rs"
                )


def test_the_build_script_refuses_every_update_option_for_a_release() -> None:
    """TASK-4 step A: `build-app.sh --kind release` never has the feature `updater`: `--sign-update`, `--with-updater` and the lab's `--update-*` options are
    refused (exit 2, nothing built), and only the lab kind turns the feature on."""
    script = (ROOT / "apps" / "desktop" / "scripts" / "build-app.sh").read_text()
    assert '[ "$sign" = 0 ] || no "--sign-update is refused in TASK-4 step A' in script
    assert (
        '[ "$with_updater" = 0 ] || [ "$kind" = lab ] || no "--with-updater is for the lab kind only'
        in script
    )
    assert '[ "$kind" = lab ] || no "--update-* is for the lab kind only' in script
    block = script.split("features=()", 1)[1].split("fi\n", 1)[0]
    assert 'if [ "$kind" = lab ]; then' in block and "--features lab,updater" in block
    assert "--features lab)" in block
    assert "updater" not in script.split("features=()", 1)[1].split('if [ "$kind" = lab ]', 1)[0]


# what starts or signals a process in the shell's source; the second half of the stack-token guard (the Rust twin is guards.rs)
_PROCESS_SITES = re.compile(
    r"Command::new\(|libc::kill\(|libc::killpg\(|\.kill\(\)|posix_spawn|libc::system\(|libc::exec[a-z]*\(|libc::fork\(|CommandExt"
    r"|\.spawn\(\)|\.output\(\)|\.status\(\)"  # the REAL start of a command built elsewhere (a helper that only builds it is not the site)
)
_FN_LINE = re.compile(
    r"^\s*(?:pub(?:\([a-z:]+\))?\s+)?(?:const\s+|async\s+|unsafe\s+|extern\s+\"[A-Za-z]+\"\s+)*fn\s+(\w+)"
)
# (file, fn): each a named exception of the stack lock, with its reason. A new entry is an edit of this test, seen in review.
_STACK_EXCEPTIONS = {
    ("main.rs", "open_in_browser"),  # /usr/bin/open an https link: not a process of the stack
    ("main.rs", "build_menu"),  # /usr/bin/open the log folder: not a process of the stack
    (
        "updateflow.rs",
        "keep_previous",
    ),  # ditto of the running bundle, while the update session holds the token (feature updater)
    (
        "sidecar.rs",
        "terminate",
    ),  # the signal itself: called only by stop_for (takes the token) and stop_at_exit (the exit road)
    (
        "sidecar.rs",
        "harden",
    ),  # CL-339: it only adds a pre_exec to a command built (and started under the token) by its caller; it starts nothing
    (
        "sidecar.rs",
        "stop_helper_at_exit",
    ),  # the exit road: ends the helper that runs, by its pid, which its owner does not reap while this holds the lock
    (
        "sidecar.rs",
        "spawn_child",
    ),  # CL-321: the ONE `command.spawn()` of the shell, under the spawn lock; its callers take the token or are the exceptions above
}


def test_every_process_start_and_signal_in_the_shell_takes_the_stack_token_or_is_a_named_exception() -> (
    None
):
    """TASK-4 section 3 point 3, the source-text guard on the Linux side. It reads EVERY `src/*.rs` (a new module cannot slip past a fixed list), drops the
    `#[cfg(test)]` module and comment lines, and for each line that matches `Command::new(`, `libc::kill(`, `libc::killpg(`, `.kill()`, `posix_spawn`,
    `libc::system(`, `libc::exec*(`, `libc::fork(` or `CommandExt` finds the enclosing function (the nearest line above that is an `fn`, including `pub(crate)`,
    `async`, `unsafe`, `const`). Its signature (to the line that ends with `{`) must name `StackToken`, or `(file, fn)` must be in the exact exception set.
    What it does NOT see: a process started by a dependency, or a function that takes a token it does not use."""
    src = ROOT / "apps" / "desktop" / "src-tauri" / "src"
    seen: set[tuple[str, str]] = set()
    for path in sorted(src.glob("*.rs")):
        if path.name == "guards.rs":
            continue
        lines = path.read_text().split("#[cfg(test)]\nmod tests", 1)[0].splitlines()
        for at, line in enumerate(lines):
            if line.lstrip().startswith("//") or not _PROCESS_SITES.search(line):
                continue
            start = next((i for i in range(at, -1, -1) if _FN_LINE.match(lines[i])), None)
            assert start is not None, (
                f"{path.name}:{at + 1} starts or stops a process outside any function"
            )
            name = _FN_LINE.match(lines[start]).group(1)
            end = next(
                (i for i in range(start, len(lines)) if lines[i].rstrip().endswith("{")), start
            )
            signature = " ".join(lines[start : end + 1])
            ok = "StackToken" in signature or (path.name, name) in _STACK_EXCEPTIONS
            assert ok, (
                f"{path.name}:{at + 1} `{name}` starts or stops a process, takes no StackToken and is not a named exception"
            )
            seen.add((path.name, name))
    for must in (
        "spawn",
        "spawn_supervisor",
        "run_mode",
        "helper_command",
        "spawn_copy",
        "terminate",
        "stop_helper_at_exit",
    ):
        assert ("sidecar.rs", must) in seen, (
            f"the guard did not see sidecar.rs:{must}: {sorted(seen)}"
        )
    assert {n for _f, n in _STACK_EXCEPTIONS} >= {n for f, n in seen if (f, n) in _STACK_EXCEPTIONS}


def test_every_command_the_shell_builds_is_hardened_so_a_child_keeps_only_its_own_descriptors() -> (
    None
):
    """CL-339, the source-text guard: in every non-test function of `src/*.rs` that contains `Command::new(`, the function also calls `harden(` (the
    `pre_exec` that makes every descriptor from 3 up close-on-exec except the ones that child keeps). It reads the function from its `fn` line to the next
    `fn` line. The exact list of builders is pinned, so a removed call or a new unlisted Command is a red test here, seen in review."""
    src = ROOT / "apps" / "desktop" / "src-tauri" / "src"
    found: set[tuple[str, str]] = set()
    for path in sorted(src.glob("*.rs")):
        if path.name == "guards.rs":
            continue
        lines = path.read_text().split("#[cfg(test)]\nmod tests", 1)[0].splitlines()
        starts = [i for i, line in enumerate(lines) if _FN_LINE.match(line)]
        for n, start in enumerate(starts):
            stop = starts[n + 1] if n + 1 < len(starts) else len(lines)
            body = [line for line in lines[start:stop] if not line.lstrip().startswith("//")]
            if not any("Command::new(" in line for line in body):
                continue
            name = _FN_LINE.match(lines[start]).group(1)
            assert any("harden(" in line for line in body), (
                f"{path.name}: `{name}` builds a Command and never calls harden(...)"
            )
            found.add((path.name, name))
    assert found == {
        ("sidecar.rs", "spawn"),  # the engine: keeps 3 and 4
        ("sidecar.rs", "spawn_supervisor"),
        ("sidecar.rs", "helper_command"),  # the four helper modes and the lab's sleep
        ("sidecar.rs", "spawn_copy"),
        ("updateflow.rs", "keep_previous"),  # /usr/bin/ditto
        ("main.rs", "open_in_browser"),  # /usr/bin/open
        ("main.rs", "build_menu"),  # /usr/bin/open (logs)
    }, sorted(found)
    # the engine keeps exactly 3 and 4, nothing else keeps anything
    sidecar = (src / "sidecar.rs").read_text()
    assert sidecar.count("harden(&mut command, &[3, 4]);") == 1
    for other in re.findall(
        r"harden\(&mut \w+, (&\[[^\]]*\])\)", sidecar + (src / "main.rs").read_text()
    ):
        assert other in ("&[]", "&[3, 4]"), other


def test_serve_listen_fd_is_a_descriptor_of_three_or_more_and_only_serve_takes_it() -> None:
    """CL-297 step A2: `serve --listen-fd N` is the shell's own listening socket. Absent means "bind the port here" (a terminal, the tests, the lab)."""
    parse = entry.parser().parse_args
    assert parse(["serve", "--data-dir", "x"]).listen_fd == -1
    assert parse(["serve", "--data-dir", "x", "--listen-fd", "3"]).listen_fd == 3
    for bad in ("0", "1", "2", "-1", "x", ""):
        with pytest.raises(SystemExit) as refused:
            parse(["serve", "--data-dir", "x", "--listen-fd", bad])
        assert refused.value.code == 2, bad
    for mode in ("copy-data", "check-schema", "supervise", "setup-code", "provision"):
        with pytest.raises(SystemExit):
            parse([mode, "--data-dir", "x", "--listen-fd", "3"])


def _listening(port: int = 0, host: str = "127.0.0.1"):
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen(8)
    return sock


def test_adopt_listener_takes_exactly_the_socket_the_shell_promised(capsys) -> None:
    import socket

    held = _listening()
    port = held.getsockname()[1]
    fd = os.dup(held.fileno())
    taken = entry.adopt_listener(fd, port)
    try:
        assert taken.getsockname() == ("127.0.0.1", port)
        assert taken.getblocking() is False
        assert os.get_inheritable(taken.fileno()) is False
        client = socket.create_connection(
            ("127.0.0.1", port), timeout=2
        )  # the shell's kernel queue holds it for the adopted socket
        client.close()
    finally:
        taken.close()
        held.close()
    said = capsys.readouterr().out
    assert f"sidecar: adopted the listening socket fd {fd} on 127.0.0.1:{port}" in said


@pytest.mark.parametrize("what", ["other-port", "udp", "unix", "not-a-socket"])
def test_adopt_listener_refuses_anything_else_and_closes_it(what, capsys) -> None:
    import socket

    keep = []
    if what == "other-port":
        sock = _listening()
        port = sock.getsockname()[1] + 1 if sock.getsockname()[1] < 65535 else 1024
    elif what == "udp":
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    elif what == "unix":
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        port = 18091
    else:
        read_end, write_end = os.pipe()
        keep.append(write_end)
        fd = read_end
        port = 18091
    if what != "not-a-socket":
        fd = os.dup(sock.fileno())
    with pytest.raises(SystemExit) as refused:
        entry.adopt_listener(fd, port)
    assert refused.value.code == 2
    assert "--listen-fd" in capsys.readouterr().err
    if what != "not-a-socket":
        with pytest.raises(OSError):
            os.fstat(fd)  # a refused descriptor is closed, so it can never serve
        sock.close()
    else:
        os.close(fd)
    for extra in keep:
        os.close(extra)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_listening_socket_handed_to_a_child_process_is_the_one_it_accepts_on() -> None:
    """The road itself, with real processes: the parent binds and listens, the child gets the descriptor by `pass_fds` (inheritable for that one child),
    adopts it and accepts the parent's connection; the parent can close its own copy after the spawn and the port is still the child's."""
    import socket
    import textwrap

    held = _listening()
    port = held.getsockname()[1]
    fd = held.fileno()
    code = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(ROOT / "apps" / "desktop" / "sidecar")!r})
        import entry
        sock = entry.adopt_listener({fd}, {port})
        sock.setblocking(True)
        sock.settimeout(10)
        conn, _ = sock.accept()
        print("accepted", conn.recv(5).decode(), flush=True)
        """
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code], pass_fds=[fd], stdout=subprocess.PIPE, text=True
    )
    held.close()  # the shell lets go after the spawn: the child is the only owner now
    try:
        client = socket.create_connection(("127.0.0.1", port), timeout=5)
        client.sendall(b"hello")
        client.close()
        out, _ = child.communicate(timeout=15)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
    assert out.strip().splitlines()[-1] == "accepted hello"
    assert "sidecar: adopted the listening socket fd" in out
    assert child.returncode == 0


def _macos_socket_class():
    """A socket that answers like macOS: `getsockopt(SOL_SOCKET, SO_ACCEPTCONN)` is `[Errno 42] Protocol not available` (ENOPROTOOPT). READ xnu
    `sogetoptlock`: it has no SO_ACCEPTCONN case, so the default answers ENOPROTOOPT (the Mac agent measured the same on Python 3.9 and 3.13)."""
    import errno
    import socket

    class NoAcceptConn(socket.socket):
        def getsockopt(self, level, optname, *args):
            if level == socket.SOL_SOCKET and optname == socket.SO_ACCEPTCONN:
                raise OSError(errno.ENOPROTOOPT, "Protocol not available")
            return super().getsockopt(level, optname, *args)

    return NoAcceptConn


def test_adopt_listener_works_where_so_acceptconn_cannot_be_read_like_macos(capsys) -> None:
    """The stop of 10/10: on macOS the option answers ENOPROTOOPT, and the first version turned that into 'cannot be read' and exit 2 for EVERY socket.
    The listening socket is adopted, a client connects, and what was queued BEFORE the adoption is still there (the check accepts nothing)."""
    import socket

    macos = _macos_socket_class()
    held = _listening()
    port = held.getsockname()[1]
    early = socket.create_connection(
        ("127.0.0.1", port), timeout=2
    )  # queued before the sidecar adopts the socket
    taken = entry.adopt_listener(os.dup(held.fileno()), port, _wrap=macos)
    try:
        assert isinstance(taken, macos)
        with pytest.raises(OSError):
            taken.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)  # the imitation is real
        assert taken.getblocking() is False and os.get_inheritable(taken.fileno()) is False
        late = socket.create_connection(("127.0.0.1", port), timeout=2)
        accepted = []
        for _ in range(100):
            try:
                accepted.append(taken.accept()[0])
            except BlockingIOError:
                if len(accepted) == 2:
                    break
                import time

                time.sleep(0.02)
        assert len(accepted) == 2, (
            "the connection queued before the adoption, and the one after it, are both served"
        )
        for conn in accepted:
            conn.close()
        early.close()
        late.close()
    finally:
        taken.close()
        held.close()
    capsys.readouterr()


def test_adopt_listener_makes_a_merely_bound_socket_listen_and_refuses_a_connected_one(
    capsys,
) -> None:
    """The check is the ADDRESS plus `listen()`: a socket the shell bound but did not listen on becomes a listening one (the call is the test, with or
    without the option), and a CONNECTED socket on the same 127.0.0.1:port (an accepted one) is refused by the kernel (listen(2) EINVAL), closed."""
    import socket

    for wrap in (socket.socket, _macos_socket_class()):
        bound = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        bound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
        taken = entry.adopt_listener(os.dup(bound.fileno()), port, _wrap=wrap)
        try:
            client = socket.create_connection(("127.0.0.1", port), timeout=2)  # it listens now
            client.close()
        finally:
            taken.close()
            bound.close()
        listener = _listening()
        port = listener.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port), timeout=2)
        connected, _ = (
            listener.accept()
        )  # local address 127.0.0.1:port, like the listener, but connected
        fd = os.dup(connected.fileno())
        with pytest.raises(SystemExit) as refused:
            entry.adopt_listener(fd, port, _wrap=wrap)
        assert refused.value.code == 2
        assert "cannot listen" in capsys.readouterr().err
        for sock in (connected, client, listener):
            sock.close()


def test_every_lab_knob_and_every_update_sentence_is_a_needle_of_the_release_search() -> None:
    """TASK-4 step A2 M5, the completeness the 4a review found missing: `release-needles.txt` is the ONE list that `build-app.sh` and the lab's m10b search the
    release with. Every knob name in `labknobs.rs` and every sentence of `updater::WORDS` must be in it, so a new hook or a new update word cannot be
    left out of the proof silently."""
    shell = ROOT / "apps" / "desktop" / "src-tauri" / "src"
    lines = (ROOT / "apps" / "desktop" / "scripts" / "release-needles.txt").read_text().splitlines()
    listed = {line.split("\t", 1)[1] for line in lines if "\t" in line and not line.startswith("#")}
    knobs = (shell / "labknobs.rs").read_text()
    names = set(re.findall(r'"(CHL_(?:APP_EXIT_AFTER_S|TEST_[A-Z_]+|UPDATE_[A-Z_]+))"', knobs))
    assert len(names) >= 12, names
    assert names <= listed, f"lab knobs missing from release-needles.txt: {sorted(names - listed)}"
    updater = (shell / "updater.rs").read_text()
    words = re.search(
        r"pub const WORDS: \[\(&str, &str, bool\); \d+\] = \[(.*?)\n\];", updater, re.S
    )
    assert words
    sentences = re.findall(r'\("updat\w*", "(.*?)", (?:true|false)\)', words.group(1))
    assert len(sentences) == 10
    assert set(sentences) <= listed, f"update sentences missing: {sorted(set(sentences) - listed)}"
    assert (
        "release-needles.txt"
        in (ROOT / "apps" / "desktop" / "scripts" / "build-app.sh").read_text()
    )


def test_the_app_cookie_is_auto_so_it_is_secure_only_for_a_request_that_came_over_https() -> None:
    """CL-347: with the owner's Tailscale name shared, the sign-in cookie for that name is Secure; the window on http://127.0.0.1 keeps its plain one."""
    env = entry.serve_environment(Path("/data"), 8091)
    assert env["CHL_COOKIE_SECURE"] == "auto"
    assert (
        env["CHL_ALLOWED_HOSTS"] == "127.0.0.1,localhost"
    )  # the Tailscale name is never in the environment: the owner's choice lives in the database


def test_a_dead_wrapper_is_offered_and_replaced_only_for_the_file_shown_a_live_or_odd_command_never(
    tmp_path, capsys
) -> None:
    """CL-332 (with the outside review's cases): ~/.local/bin/crewhub the app did not make. Only the exact shape of a wrapper whose program is gone is a dead wrapper; the person's yes carries the
    fingerprint of the file the card showed; a stale card, a revived program, a script with the line inside an `if`, a working command: nothing is replaced. No backup is made."""
    import json

    def run(data: str, command: Path, yes: str = "") -> int:
        args = type(
            "A", (), {"data_dir": data, "command": str(command), "replace_dead_wrapper": yes}
        )()
        return entry.mode_install_command(args)

    def status(data: Path) -> dict:
        return json.loads((data / "bin" / "command-status.json").read_text())

    gone = tmp_path / "gone" / "crewhub"
    dead = tmp_path / "bin" / "crewhub"
    dead.parent.mkdir()
    dead_text = f'#!/bin/sh\nexec "{gone}" "$@"\n'
    dead.write_text(dead_text)
    data = tmp_path / "d1"
    assert run(str(data), dead) == entry.EXIT_ATTENTION and dead.read_text() == dead_text
    shown = status(data)
    assert shown["state"] == "dead_wrapper" and shown["path"] == str(dead)
    assert "doctor --report" in shown["line"] and shown["target"] == str(gone)
    fingerprint = shown["fingerprint"]
    # a stale card: the file was replaced by another dead wrapper after it was shown
    other_text = f'#!/bin/sh\nexec "{tmp_path}/other-gone" "$@"\n'
    dead.write_text(other_text)
    assert run(str(data), dead, fingerprint) == entry.EXIT_ATTENTION
    assert dead.read_text() == other_text and status(data)["fingerprint"] != fingerprint
    dead.write_text(dead_text)
    fingerprint = status(data)["fingerprint"] if run(str(data), dead) else ""
    # the program is back: not dead any more
    gone.parent.mkdir()
    gone.write_text("#!/bin/sh\n")
    assert (
        run(str(data), dead, fingerprint) == entry.EXIT_ATTENTION and dead.read_text() == dead_text
    )
    gone.unlink()
    gone.parent.rmdir()
    fingerprint = status(data)["fingerprint"] if run(str(data), dead) else ""
    capsys.readouterr()
    assert run(str(data), dead, fingerprint) == 0
    assert "gone" not in dead.read_text() and status(data)["state"] == "ours"
    assert [f.name for f in dead.parent.iterdir()] == ["crewhub"]  # no backup, no temporary left

    live = tmp_path / "bin" / "live"
    live.write_text(f'#!/bin/sh\nexec "{dead}" "$@"\n')  # its program is there
    odd = tmp_path / "bin" / "odd"
    odd_text = f'#!/bin/sh\nif false; then\nexec "{gone}" "$@"\nfi\necho hi\n'
    odd.write_text(odd_text)  # the line is inside an `if`: not the shape of a wrapper
    for name, command in (("d2", live), ("d3", odd)):
        assert run(str(tmp_path / name), command) == entry.EXIT_ATTENTION
        assert status(tmp_path / name)["state"] == "foreign"
        before = command.read_text()
        guess = "0" * 64 + ":1:1:1"
        assert run(str(tmp_path / name), command, guess) == entry.EXIT_ATTENTION
        assert command.read_text() == before and status(tmp_path / name)["path"] == str(command)


def test_a_failing_write_leaves_the_original_and_a_symlink_is_never_made_a_hard_link(
    tmp_path, monkeypatch
) -> None:
    """CL-332 (outside review round 2, simpler design): a write that fails (EIO) leaves the dead wrapper in place and only our own temporary is removed; a symlink at the command is refused and
    stays a symlink (never a hard link)."""
    import errno
    import json

    def run(data: Path, command: Path, yes: str = "") -> int:
        args = type(
            "A", (), {"data_dir": str(data), "command": str(command), "replace_dead_wrapper": yes}
        )()
        return entry.mode_install_command(args)

    folder = tmp_path / "bin"
    folder.mkdir()
    dead = folder / "crewhub"
    text = f'#!/bin/sh\nexec "{tmp_path}/gone" "$@"\n'
    dead.write_text(text)
    data = tmp_path / "d"
    assert run(data, dead) == entry.EXIT_ATTENTION
    fingerprint = json.loads((data / "bin" / "command-status.json").read_text())["fingerprint"]
    real_write = os.write

    def broken(fd: int, chunk: bytes) -> int:
        raise OSError(errno.EIO, "injected")

    with monkeypatch.context() as patch:
        patch.setattr(entry.os, "write", broken)
        assert run(data, dead, fingerprint) == entry.EXIT_ATTENTION
    assert os.write is real_write
    assert dead.read_text() == text and [f.name for f in folder.iterdir()] == ["crewhub"]

    # a file that already has the temporary's name is not ours: O_EXCL refuses, and it survives
    with monkeypatch.context() as patch:
        patch.setattr(entry.os, "urandom", lambda n: b"\x01" * n)
        stranger = folder / f".crewhub.new.{os.getpid()}.01010101"
        stranger.write_text("not ours")
        assert run(data, dead, fingerprint) == entry.EXIT_ATTENTION
    assert stranger.read_text() == "not ours" and dead.read_text() == text
    stranger.unlink()

    target = folder / "real"
    dead.rename(target)
    dead.symlink_to(target)
    linked = target.stat().st_nlink
    fingerprint = json.loads((data / "bin" / "command-status.json").read_text())["fingerprint"]
    assert run(data, dead, fingerprint) == entry.EXIT_ATTENTION
    assert dead.is_symlink() and target.stat().st_nlink == linked == 1


def test_the_api_says_why_a_replace_did_not_happen_and_never_a_stale_status(
    tmp_path, monkeypatch
) -> None:
    """CL-332: the program's refusal sentence is shown; a program that does not answer is an error, not the old status; a stale card runs nothing."""
    import json
    import subprocess

    from crewhub_loops.domain import desktop_command

    status = tmp_path / "bin" / "command-status.json"
    status.parent.mkdir()
    fingerprint = "a" * 64 + ":1:2:3"
    status.write_text(
        json.dumps(
            {"v": 1, "state": "dead_wrapper", "path": "/x/crewhub", "fingerprint": fingerprint}
        )
    )
    status.chmod(0o600)
    ran: list[list[str]] = []

    def fake(code: int, err: bytes):  # noqa: ANN202
        def run(argv, **_kw):  # noqa: ANN001, ANN003, ANN202
            ran.append(argv)
            return subprocess.CompletedProcess(argv, code, b"", err)

        return run

    tool = tmp_path / "bin" / "crewhub-sidecar"
    monkeypatch.setattr(
        desktop_command.subprocess,
        "run",
        fake(
            4,
            b"install-command: it could not be replaced (EIO): the original is untouched: not replaced\n",
        ),
    )
    shown = desktop_command.replace_dead_wrapper(tool, status, fingerprint)
    assert shown.state == "dead_wrapper" and "EIO" in (shown.message or "") and len(ran) == 1
    stale = desktop_command.replace_dead_wrapper(tool, status, "b" * 64 + ":1:2:3")
    assert stale.message and len(ran) == 1  # a stale card runs nothing
    monkeypatch.setattr(desktop_command.subprocess, "run", fake(1, b"boom"))
    with pytest.raises(desktop_command.ReplaceFailedError):
        desktop_command.replace_dead_wrapper(tool, status, fingerprint)


def _subparsers(top):  # noqa: ANN001, ANN202
    import argparse

    (group,) = [a for a in top._actions if isinstance(a, argparse._SubParsersAction)]
    return dict(group.choices)


def test_no_option_of_any_mode_has_a_type_that_rejects_its_own_default_and_install_command_parses() -> (
    None
):
    """CL-383: argparse runs a STRING default through the option's `type`. `install-command --replace-dead-wrapper` had `type=fingerprint_word, default=""`, so the mode failed with "not a fingerprint" and
    exit 2 BEFORE it ran, on every call (a fresh Mac install had no `crewhub` command). The scan walks every subparser of `parser()` and fails for any option with a `type` whose string default the type
    refuses (the way argparse would use it); the parse cases pin the mode the bug broke."""
    top = entry.parser()
    broken = []
    for mode, sub in _subparsers(top).items():
        for action in sub._actions:
            if action.type is not None and isinstance(action.default, str):
                try:
                    action.type(action.default)
                except Exception as error:  # noqa: BLE001 - whatever the type raises is what argparse would hit
                    broken.append(
                        f"{mode} {'/'.join(action.option_strings)}: default {action.default!r} -> {error}"
                    )
    assert broken == [], broken
    fingerprint = "a" * 64 + ":1:2:3"
    plain = top.parse_args(["install-command", "--data-dir", "/tmp/x"])
    assert not plain.replace_dead_wrapper  # not given: nothing is replaced
    given = top.parse_args(
        ["install-command", "--data-dir", "/tmp/x", "--replace-dead-wrapper", fingerprint]
    )
    assert given.replace_dead_wrapper == fingerprint
    with pytest.raises(SystemExit) as refused:
        top.parse_args(
            [
                "install-command",
                "--data-dir",
                "/tmp/x",
                "--replace-dead-wrapper",
                "not-a-fingerprint",
            ]
        )
    assert refused.value.code == 2


def lab_module(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN202
    spec = importlib.util.spec_from_file_location(
        "sidecar_lab_under_test", ENTRY.parent / "sidecar_lab.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_lab_module_takes_one_plain_absolute_stub_path_and_sets_it_in_process_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-401: `serve --trust-program claude=<path>` exists only through the lab bundle's own module."""
    from crewhub_loops.domain import desktop_trust

    lab = lab_module(monkeypatch)
    assert lab.trust_program("claude=/Users/x/lab/stub-1") == "/Users/x/lab/stub-1"
    for bad in (
        "codex=/a",
        "claude=a",
        "claude=/a/../b",
        "claude=/a b",
        "claude=/a;b",
        "claude=",
        "/a",
    ):
        with pytest.raises(argparse.ArgumentTypeError):
            lab.trust_program(bad)
    monkeypatch.setattr(desktop_trust, "WORD_OVERRIDES", {})
    lab.apply_serve(argparse.Namespace(trust_program=""))
    assert desktop_trust.WORD_OVERRIDES == {}
    lab.apply_serve(argparse.Namespace(trust_program="/h/stub"))
    assert desktop_trust.WORD_OVERRIDES == {"claude": "/h/stub"}


def test_the_lab_module_hands_a_stub_claude_release_over_only_all_four_together_and_loopback_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-248 Q2: `--claude-release-base/-key/-team-id/-codesign` exist only through the lab module, are judged by it, and reach `claude_install.configure` in this process only. The key and the codesign stub must be plain files of this user INSIDE the lab home (HOME), no link on the way."""
    from crewhub_loops.domain import claude_install, claude_release_key

    lab = lab_module(monkeypatch)
    assert lab.release_base("http://127.0.0.1:18500/rel/") == "http://127.0.0.1:18500/rel"
    assert lab.release_base("http://[::1]:18500") == "http://[::1]:18500"
    for bad in (
        "https://downloads.claude.ai/claude-code-releases",
        "http://localhost:80",
        "http://127.0.0.1.evil.test:80",
        "http://10.0.0.1:80",
        "http://127.0.0.1:80/../x",
    ):
        with pytest.raises(argparse.ArgumentTypeError):
            lab.release_base(bad)
    for bad in ("rel/key", "/a/../b", "/a b", "/a;b"):
        with pytest.raises(argparse.ArgumentTypeError):
            lab.plain_path(bad)
    for bad in ("abcde12345", "SHORT", "ABCDE123456"):
        with pytest.raises(argparse.ArgumentTypeError):
            lab.team_id(bad)
    home = tmp_path / "labhome"
    (home / "bin").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(claude_install, "_release", claude_install.Release())
    none = argparse.Namespace(trust_program="", claude_release_base="", claude_release_key="", claude_release_team_id="", claude_release_codesign="")  # fmt: skip
    lab.apply_serve(none)
    assert (
        claude_install.current_release() == claude_install.Release()
    )  # nothing given: the real release
    key = home / "key.asc"
    key.write_text(claude_release_key.RELEASE_KEY_ASC)
    key.chmod(0o600)
    stub = home / "bin" / "codesign-stub"
    stub.write_text("#!/bin/sh\nexit 0\n")
    stub.chmod(0o755)
    given = argparse.Namespace(trust_program="", claude_release_base="http://127.0.0.1:18500", claude_release_key=str(key), claude_release_team_id="ABCDE12345", claude_release_codesign=str(stub))  # fmt: skip
    for half in (
        "claude_release_base",
        "claude_release_key",
        "claude_release_team_id",
        "claude_release_codesign",
    ):
        partial = argparse.Namespace(**{**vars(given), half: ""})
        with pytest.raises(SystemExit):  # a half stub release is refused, never run
            lab.apply_serve(partial)
        assert claude_install.current_release() == claude_install.Release()
    # files that are not the lab's own plain files: outside the home, a link on the way, a link at the end, not executable, a folder
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "codesign").write_text("#!/bin/sh\n")
    (outside / "codesign").chmod(0o755)
    (home / "linkdir").symlink_to(outside)
    (home / "bin" / "linked").symlink_to(stub)
    plain_file = home / "bin" / "plain"
    plain_file.write_text("x")
    plain_file.chmod(0o644)
    for bad in (
        str(outside / "codesign"),
        str(home / "linkdir" / "codesign"),
        str(home / "bin" / "linked"),
        str(plain_file),
        str(home / "bin"),
        str(home / "missing" / "x"),
        "/etc/hosts",
    ):
        with pytest.raises(SystemExit) as refused:
            lab.apply_serve(argparse.Namespace(**{**vars(given), "claude_release_codesign": bad}))
        assert str(refused.value) == lab.LAB_FILE_REFUSAL and bad not in str(
            refused.value
        )  # a fixed sentence, no value
    with pytest.raises(SystemExit):
        lab.apply_serve(
            argparse.Namespace(**{**vars(given), "claude_release_key": str(outside / "codesign")})
        )
    assert claude_install.current_release() == claude_install.Release()
    lab.apply_serve(given)
    seen = claude_install.current_release()
    assert (
        seen.base == "http://127.0.0.1:18500"
        and seen.team_id == "ABCDE12345"
        and seen.codesign == str(stub)
    )
    assert (
        seen.fingerprint == claude_release_key.RELEASE_KEY_FINGERPRINT
    )  # computed from the key file the lab handed over


# CL-401 (Sol 2) / CL-248 Q2, split for the 50 ms rule (CL-636): the old test ran 13 interpreters (0.36 s). The argument checks run IN PROCESS on the program's own
# `parser()` with the sidecar folder on `sys.path` as a bundle has it: a RELEASE folder has no `sidecar_lab.py` (`lab_module()` answers None), a LAB folder has it.
FIXED_SENTENCE = "an argument is not known to this build"


_ABSENT = object()  # `sys.path_importer_cache` had no entry for a folder


def _bundle_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # type: ignore[no-untyped-def]
    """Yields `make(lab=...)`, which puts a bundle's folder first on `sys.path`: with `sidecar_lab.py` in a lab build, without it in a release. When the test ends the
    `sidecar_lab` entry of `sys.modules` is put back as it was found: popped if there was none (the lab module `entry.parser()` imports must not stay cached for
    the next test, CL-631), restored if there was one."""
    import shutil

    found = "sidecar_lab" in sys.modules
    original = sys.modules.get("sidecar_lab")
    importer_cache: dict[
        str, object
    ] = {}  # the folders this fixture adds: what `sys.path_importer_cache` held for each BEFORE (absent: not a key)

    def make(*, lab: bool) -> None:
        folder = tmp_path / ("lab" if lab else "release")
        folder.mkdir()
        if lab:
            shutil.copy(ENTRY.parent / "sidecar_lab.py", folder / "sidecar_lab.py")
        sys.modules.pop("sidecar_lab", None)  # a module an earlier test imported must not decide
        # nor a folder an earlier test put on `sys.path` that holds the lab module (the sidecar folder itself): a bundle's path has only its own
        clean = [item for item in sys.path if not (Path(item or ".") / "sidecar_lab.py").exists()]
        importer_cache.setdefault(str(folder), sys.path_importer_cache.get(str(folder), _ABSENT))
        monkeypatch.setattr(sys, "path", [str(folder), *clean])
        importlib.invalidate_caches()

    try:
        yield make
    finally:
        sys.modules.pop("sidecar_lab", None)
        if found:
            sys.modules["sidecar_lab"] = original  # type: ignore[assignment]
        for (
            folder_name,
            before,
        ) in importer_cache.items():  # the importers `import sidecar_lab` made for the folders added: only those, as they were
            if before is _ABSENT:
                sys.path_importer_cache.pop(folder_name, None)
            else:
                sys.path_importer_cache[folder_name] = before
        importlib.invalidate_caches()


@pytest.fixture
def bundle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # type: ignore[no-untyped-def]
    yield from _bundle_world(monkeypatch, tmp_path)


def _parse_refusal(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    with pytest.raises(SystemExit) as stopped:
        entry.parser().parse_args(argv)
    return int(stopped.value.code), capsys.readouterr().err


def test_a_release_sidecar_refuses_every_lab_option_in_any_order_with_one_fixed_sentence(
    tmp_path: Path,
    bundle,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    """The tree WITHOUT sidecar_lab.py is what a release freezes: `--trust-program` and the five `--claude-release-*` options are unknown arguments there (exit 2,
    no silent ignore), and no value the caller passed is ever printed, whatever the order (a value read as a subcommand, `--opt=value`, the option last)."""
    bundle(lab=False)
    serve = ["serve", "--data-dir", str(tmp_path / "d")]
    code, err = _parse_refusal([*serve, "--trust-program", "claude=/x/stub"], capsys)
    assert code == 2 and FIXED_SENTENCE in err
    assert (
        "/x/stub" not in err and "--trust-program" not in err
    )  # a fixed sentence: no value is echoed
    for option in (
        "--claude-release-base",
        "--claude-release-key",
        "--claude-release-team-id",
        "--claude-release-codesign",
    ):
        code, err = _parse_refusal(
            [*serve, option, "http://127.0.0.1:1"], capsys
        )  # a release sidecar knows none of the stub-release options
        assert code == 2 and FIXED_SENTENCE in err
        assert "127.0.0.1" not in err and option not in err  # nothing the caller passed is printed
    for order in (
        [
            "--claude-release-key",
            "/lab/key.asc",
            "serve",
            "--data-dir",
            "/tmp/x",
        ],  # the value would have been read as a subcommand
        ["--trust-program=claude=/x/stub", "serve"],
        ["serve", "--data-dir", "/tmp/x", "--claude-release-base=http://127.0.0.1:9"],
    ):
        code, err = _parse_refusal(order, capsys)
        assert code == 2 and FIXED_SENTENCE in err
        assert (
            "/lab/" not in err and "/x/stub" not in err and "127.0.0.1" not in err
        )  # in no order is a value printed


def test_the_lab_sidecar_knows_the_lab_options_and_judges_their_values(
    tmp_path: Path,
    bundle,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    """The lab tree (with sidecar_lab.py) knows the options and judges the value: an unacceptable one is refused (exit 2) with the option's own sentence, not as an
    unknown argument."""
    bundle(lab=True)
    serve = ["serve", "--data-dir", str(tmp_path / "d")]
    code, err = _parse_refusal(
        [*serve, "--claude-release-base", "https://downloads.claude.ai"], capsys
    )
    assert code == 2 and FIXED_SENTENCE not in err  # known, and the value judged
    code, err = _parse_refusal([*serve, "--trust-program", "claude=relative"], capsys)
    assert code == 2 and "claude=<absolute plain path>" in err and FIXED_SENTENCE not in err
    assert not (tmp_path / "d").exists()  # parsing never reaches the data folder


def test_the_lab_module_a_test_imported_is_not_left_cached_for_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-631: the lab bundle's parser imports `sidecar_lab` into `sys.modules`. When that test ends (here: the fixture's teardown run by hand) the entry is popped if
    there was none, so a release-bundle parser test that runs RIGHT AFTER the lab one still refuses the lab options; and an entry that was there is put back."""
    for case in ("absent", "present"):
        sentinel = type(sys)("sidecar_lab")  # an earlier test's own module object
        if case == "present":
            monkeypatch.setitem(sys.modules, "sidecar_lab", sentinel)
        else:
            monkeypatch.delitem(sys.modules, "sidecar_lab", raising=False)
        (tmp_path / case / "next").mkdir(parents=True)
        world = _bundle_world(monkeypatch, tmp_path / case)
        release = _bundle_world(monkeypatch, tmp_path / case / "next")
        try:  # a failing assertion must not leave a generator's cleanup to the garbage collector: each is closed here, whatever happens
            make = next(world)
            make(lab=True)
            code, err = _parse_refusal(
                ["serve", "--data-dir", "x", "--trust-program", "claude=relative"], capsys
            )
            assert (
                "claude=<absolute plain path>" in err
            )  # the lab bundle's parser knew the option: it imported the module
            assert "sidecar_lab" in sys.modules
            with pytest.raises(StopIteration):
                next(world)  # the test ends
            if case == "absent":
                assert "sidecar_lab" not in sys.modules  # not left cached
            else:
                assert sys.modules["sidecar_lab"] is sentinel  # the original object, put back
            # the release bundle's test, run right after: the lab options are unknown again
            next(release)(lab=False)
            if case == "present":
                sys.modules.pop(
                    "sidecar_lab", None
                )  # what the release test itself does first: an earlier test's object must not decide either
            code, err = _parse_refusal(
                ["serve", "--data-dir", "x", "--trust-program", "claude=/x/stub"], capsys
            )
            assert code == 2 and FIXED_SENTENCE in err
            with pytest.raises(StopIteration):
                next(release)
        finally:
            world.close()
            release.close()


def test_the_importers_a_bundle_test_made_are_not_left_in_the_path_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`importlib.invalidate_caches()` leaves the folders a bundle added in `sys.path_importer_cache`: at the end the entries of the folders the fixture added are
    popped (only those), and one that existed before is put back as it was."""
    kept = tmp_path / "kept"
    kept.mkdir()
    marker = object()
    monkeypatch.setitem(
        sys.path_importer_cache, str(tmp_path / "kept" / "x"), marker
    )  # an unrelated entry: must stay
    world = _bundle_world(monkeypatch, tmp_path)
    try:
        make = next(world)
        make(lab=True)
        _parse_refusal(["serve", "--data-dir", "x", "--trust-program", "claude=relative"], capsys)
        assert (
            str(tmp_path / "lab") in sys.path_importer_cache
        )  # the import of sidecar_lab made one
        with pytest.raises(StopIteration):
            next(world)
        assert str(tmp_path / "lab") not in sys.path_importer_cache  # popped
        assert (
            sys.path_importer_cache[str(tmp_path / "kept" / "x")] is marker
        )  # the others untouched
    finally:
        world.close()


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_release_sidecar_started_as_a_program_refuses_a_lab_option_before_the_data_folder(
    tmp_path: Path,
) -> None:
    """The same refusal END TO END, once: the release folder's own `entry.py` run by a real interpreter exits 2 with the fixed sentence, prints no value, and
    never creates the data folder (the in-process parser checks above cannot show that `main` stops there)."""
    import shutil

    release = tmp_path / "release"
    release.mkdir()
    for name in (
        "entry.py",
        "appkeys.py",
        "supervisor.py",
        "copydata.py",
    ):  # no sidecar_lab.py: a release
        shutil.copy(ENTRY.parent / name, release / name)
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "CHL_TRUST_PROGRAM_CLAUDE": "/etc/evil",
        "HOME": str(tmp_path),
    }
    gone = subprocess.run(  # noqa: S603 - the test's own interpreter and its own copy
        [sys.executable, "-B", str(release / "entry.py"), "serve", "--data-dir", str(tmp_path / "d"), "--trust-program", "claude=/x/stub"],
        capture_output=True, text=True, env=env, cwd=release, timeout=60, check=False,
    )  # fmt: skip
    assert gone.returncode == 2 and FIXED_SENTENCE in gone.stderr
    assert "/x/stub" not in gone.stderr and "--trust-program" not in gone.stderr
    assert not (tmp_path / "d").exists()  # it did not get as far as the data folder


def test_the_old_trust_program_environment_key_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`CHL_TRUST_PROGRAM_CLAUDE` in the environment changes nothing anywhere: the word stays `claude`, no setting carries it, the program's text does not name it."""
    from crewhub_loops.domain import desktop_trust
    from crewhub_loops.settings import Settings

    monkeypatch.setenv("CHL_TRUST_PROGRAM_CLAUDE", "/etc/evil")
    assert desktop_trust._exec_word("claude") == "claude"
    assert not any("trust_program" in name for name in Settings.model_fields)
    assert "CHL_TRUST_PROGRAM" not in (ENTRY.parent / "entry.py").read_text()


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_release_app_refuses_a_sidecar_folder_that_is_not_marked_release_before_anything_is_built(
    tmp_path: Path,
) -> None:
    """CL-447: the kind marker check of build-app.sh, run alone on fake sidecar folders (no build): lab = refuse, no marker = refuse, release = pass; a lab app takes any."""
    helper = ROOT / "apps" / "desktop" / "scripts" / "sidecar-kind.sh"

    def judge(folder: Path, kind: str) -> tuple[int, str]:
        done = subprocess.run(  # noqa: S603 - fixed bash with the repo's own helper
            ["/bin/bash", "--noprofile", "--norc", "-c", f'. "{helper}"; sidecar_kind_refusal "$1" "$2"', "x", str(folder), kind],
            capture_output=True, text=True, timeout=30, check=False, env={"PATH": "/usr/bin:/bin"},
        )  # fmt: skip
        return done.returncode, done.stdout.strip()

    lab, missing, release, link = (tmp_path / n for n in ("lab", "missing", "release", "link"))
    for folder in (lab, missing, release, link):
        folder.mkdir()
    (lab / "sidecar-kind").write_text("lab\n")
    (release / "sidecar-kind").write_text("release\n")
    (link / "sidecar-kind").symlink_to(release / "sidecar-kind")
    code, sentence = judge(lab, "release")
    assert code == 1 and "built as kind 'lab', not release" in sentence and "\n" not in sentence
    code, sentence = judge(missing, "release")
    assert code == 1 and "no kind marker" in sentence and "\n" not in sentence
    assert judge(link, "release")[0] == 1  # a marker that is a link vouches for nothing
    assert judge(release, "release") == (0, "")
    assert judge(lab, "lab")[0] == 0 and judge(missing, "lab")[0] == 0
    script = (ROOT / "apps" / "desktop" / "scripts" / "build-app.sh").read_text()
    assert script.index("sidecar_kind_refusal") < script.index(
        'sidecar_src=$(cd "$sidecar_dir'
    )  # the check comes first
    assert (
        "sidecar-kind.sh"
        in (ROOT / "apps" / "desktop" / "scripts" / "build-sidecar.sh").read_text()
    )
    side = (ROOT / "apps" / "desktop" / "scripts" / "build-sidecar.sh").read_text()
    removal = side.index('rm -f "$out/$SIDECAR_KIND_FILE" || fail')
    assert (
        removal < side.index('"$out/venv/bin/pyinstaller"')
        and "! -L" in side[removal : side.index('"$out/venv/bin/pyinstaller"')]
    )  # gone before PyInstaller, links too


def test_the_log_scrub_sits_at_the_writer_and_keeps_the_account_name_and_foreign_exception_text_out(
    tmp_path, monkeypatch
) -> None:
    """CL-439: every stderr byte of the sidecar (a print, a logged record, a traceback) passes `logscrub` before the file: the home folder becomes `~`, any /Users/<name> `<user>`, a long line is cut,
    a logged traceback keeps its frames but a foreign exception's message is only its class; the root level stays WARNING (INFO would let httpx write full URLs)."""
    import io
    import logging

    from crewhub_loops import logscrub

    home = str(tmp_path / "Users" / "pat")
    monkeypatch.setenv("HOME", home)
    assert (
        logscrub.scrub(f"cannot open {home}/Library/Application Support/x")
        == "cannot open ~/Library/Application Support/x"
    )
    assert (
        logscrub.scrub("see /Users/someone/Documents/a.txt and /home/other/b")
        == "see /Users/<user>/Documents/a.txt and /home/<user>/b"
    )
    assert logscrub.scrub("/private/var/folders/ab/cdef/T/_MEI123/x") == "<tmp>/_MEI123/x"
    assert len(logscrub.scrub("y" * 1000)) == logscrub.LINE_MAX + 3
    # a stream: a print writes the text and the newline apart; the line is scrubbed whole, a partial line only on flush
    sink = io.StringIO()
    stream = logscrub.ScrubbedStream(sink)
    print(f"opened {home}/a", file=stream)
    stream.write(f"half {home}")
    assert sink.getvalue() == "opened ~/a\n"
    stream.flush()
    assert sink.getvalue() == "opened ~/a\n"  # a flush does not cut a line in two: it waits
    stream.finish()
    assert sink.getvalue().endswith("half ~")
    # the formatter: frames kept, a foreign message dropped, one of ours kept
    handler = logging.StreamHandler(sink)
    handler.setFormatter(logscrub.ScrubFormatter())
    log = logging.getLogger("crewhub_loops.test_logscrub")
    log.propagate = False
    log.addHandler(handler)
    try:
        sink.truncate(0)
        sink.seek(0)
        try:
            words = [
                "the",
                "pasted",
                "text",
                f"{home}/secret.txt",
            ]  # (the value is built here, so the frame's own source line does not hold it)
            raise ValueError(" ".join(words))
        except ValueError:
            log.error("unhandled", exc_info=True)
        said = sink.getvalue()
        assert (
            "unhandled" in said
            and "Traceback (most recent call last):" in said
            and "builtins.ValueError" in said
        )
        assert "pasted text" not in said and "secret.txt" not in said
        from crewhub_loops.db.migrate import SchemaNewer

        sink.truncate(0)
        sink.seek(0)
        try:
            raise SchemaNewer(9, 8)
        except SchemaNewer:
            log.error("ours", exc_info=True)
        assert (
            "SchemaNewer" in sink.getvalue() and "schema 9" not in sink.getvalue()
        )  # ours too: class only
    finally:
        log.removeHandler(handler)
        log.propagate = True
    # installed(): only on a stderr that is a file (never a terminal or a capture), the root level untouched, everything put back
    with open(tmp_path / "err.log", "w") as err:
        monkeypatch.setattr(sys, "stderr", err)
        root = logging.getLogger()
        monkeypatch.setattr(
            root, "handlers", []
        )  # the sidecar's root logger has no handler (pytest's own are set aside)
        handlers_before, level_before = list(root.handlers), root.level
        with logscrub.installed() as active:
            assert active is True and isinstance(sys.stderr, logscrub.ScrubbedStream)
            assert (
                root.level == level_before and root.level > logging.INFO
            )  # WARNING: no INFO record reaches the log
            logging.getLogger("x").warning("at %s", home)
            logging.getLogger("x").info("not written")
        assert sys.stderr is err and list(root.handlers) == handlers_before
    written = (tmp_path / "err.log").read_text()
    assert "at ~" in written and home not in written and "not written" not in written
    assert "basicConfig" not in ENTRY.read_text()  # the app never configures INFO


def test_the_byte_scrub_matches_the_home_on_a_path_boundary_and_a_non_utf8_account_name(
    monkeypatch,
) -> None:
    """CL-439 (outside review round 2): the job supervisor's scrub works on BYTES; `/Users/pat` is not the start of `/Users/patrick`; a name with a non-UTF-8 byte is matched too; an over-long line and a
    foreign exception's message never reach the log; a chunk may split a line anywhere."""
    from crewhub_loops import logscrub

    homes = [b"/Users/pat"]
    assert (
        logscrub.scrub_bytes(b"/Users/patrick/x and /Users/pat/y", homes)
        == b"/Users/<user>/x and ~/y"
    )
    assert logscrub.scrub_bytes(b"home=/Users/pat", homes) == b"home=~"
    assert (
        logscrub.scrub_bytes(b"/Users/p\xffat/x \xff.txt", [b"/Users/p\xffat"]) == b"~/x \xff.txt"
    )
    assert logscrub.scrub_bytes(b"/Users/p\xffat/x", []) == b"/Users/<user>/x"
    assert (
        logscrub.scrub("a /Users/pat/b and /Users/patrick/c", ["/Users/pat"])
        == "a ~/b and /Users/<user>/c"
    )
    scrubber = logscrub.LineScrubber(homes)
    out = scrubber.feed(b"half /Us") + scrubber.feed(b"ers/pat/a\nlast /Users/pat/c")
    assert out == b"half ~/a\n" and scrubber.finish() == b"last ~/c\n"
    over = logscrub.LineScrubber(homes)
    said = over.feed(b"z" * (logscrub.PENDING_MAX + 10) + b" more\nnext /Users/pat/x\n")
    assert said == logscrub.REMOVED + b"\nnext ~/x\n"
    tb = logscrub.LineScrubber(homes)
    text = (
        b"Traceback (most recent call last):\n"
        b'  File "/Users/pat/app/job.py", line 3, in main\n'
        b"    run()\n"
        b"ValueError: login typed Correct-Horse-Battery-9!\n"
        b"postman-watch: an ordinary record\n"
    )
    result = tb.feed(text)
    assert (
        b"Correct-Horse" not in result
        and b'File "~/app/job.py"' in result
        and b"ValueError\n" in result
    )
    assert b"postman-watch: an ordinary record\n" in result  # the next record is kept
    # a MULTI-LINE foreign message: the header becomes the class name; every line up to the next record goes
    multi = logscrub.LineScrubber(homes)
    shown = multi.feed(
        b'Traceback (most recent call last):\n  File "x", line 1\n'
        b"ValueError: first line\nlogin-like-synthetic-value\n\nmore of the message\n"
        b"crewhub host watch: the next record\n"
    )
    assert shown.endswith(b"ValueError\ncrewhub host watch: the next record\n"), shown
    assert b"first line" not in shown and b"synthetic" not in shown and b"more of" not in shown
    again = tb.feed(
        b'Traceback (most recent call last):\n  File "x", line 1\ncrewhub_loops.db.migrate.SchemaNewer: the database is newer\n'
    )
    assert (
        b"the database is newer" not in again and b"SchemaNewer\n" in again
    )  # ours too: class only


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_jobs_uncaught_traceback_is_scrubbed_by_the_supervisor_before_its_log_and_a_slow_disk_never_blocks_it(
    tmp_path, monkeypatch
) -> None:
    """CL-439 (the coordinator, outside review round 2): a job is started with PIPES; the supervisor reads them through the byte scrub. A traceback with the HOME path and a login-like string ends up nowhere raw; with a sink
    that stops reading the pump keeps draining the job's pipe, counts what it cannot queue and says so once."""
    import threading

    from crewhub_loops import logscrub

    home = tmp_path / "Users" / "pat"
    monkeypatch.setenv("HOME", str(home))
    sup = _supervisor()
    log = tmp_path / "job.log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    code = (
        "import sys\n"
        f'sys.stderr.write(\'Traceback (most recent call last):\\n  File "{home}/app/job.py", line 7, in main\\n    boom()\\n'
        "ValueError: id typed Correct-Horse-Battery-9!\\n')\n"
        f"sys.stdout.write('started in {home}/work\\n')\n"
    )
    ops = sup.RealOps()
    proc = ops.popen([sys.executable, "-c", code], {}, fd)
    os.close(fd)
    proc.wait(10)
    ops.join_pumps(proc, 5.0)
    written = log.read_text()
    assert (
        str(home) not in written
        and "Correct-Horse" not in written
        and "pat" not in written.replace("path", "")
    )
    assert "Traceback (most recent call last):" in written and "ValueError\n" in written
    assert "~/app/job.py" in written and "started in ~/work" in written
    # a sink that nobody reads: the job's pipe is still drained (the writer of the source never blocks) and the loss is counted
    source_read, source_write = os.pipe()
    sink_read, sink_write = os.pipe()
    threads = logscrub.pump(source_read, sink_write, queue_chunks=1)
    line = b"x" * 99 + b"\n"
    total = 1600

    def feed() -> None:
        for _ in range(total // 80):
            os.write(source_write, line * 80)
        os.close(source_write)

    feeder = threading.Thread(target=feed)
    feeder.start()
    feeder.join(5)
    assert not feeder.is_alive(), "the job's pipe filled up: the reader blocked on the disk"
    collected = bytearray()
    while chunk := os.read(sink_read, 65536):
        collected += chunk
    os.close(sink_read)
    for thread in threads:
        thread.join(5)
    text = collected.decode()
    marker = [x for x in text.splitlines() if "log lines dropped: the disk was slow" in x]
    delivered = sum(1 for x in text.splitlines() if x.startswith("xxxx"))
    dropped = sum(int(x.split()[0]) for x in marker)
    # one marker per episode of loss (the queue filled again while the sink was slow), every lost line counted: nothing vanishes unseen
    assert marker and delivered + dropped == total, (delivered, dropped, len(marker))


def test_an_uncaught_exception_is_written_inside_the_scrub_as_class_and_frames_with_exit_1(
    tmp_path, monkeypatch
) -> None:
    """CL-439 (the outside review, uncaught): Python reports an exception nobody caught only AFTER the scrubbed stream is put back, so `run_logged` writes it itself, inside the scrub: stderr is a FILE here, the ValueError's
    two-line message (a path under HOME on line 1) never reaches it, the home shows as ~ in the frames, the exit code is 1; SystemExit passes unchanged."""
    import logging

    home = tmp_path / "Users" / "pat"
    monkeypatch.setenv("HOME", str(home))
    message = f"cannot read {home}/secret.txt\nlogin-like-synthetic-value"  # not in the frames' source lines

    def boom() -> int:
        raise ValueError(message)

    path = tmp_path / "err.log"
    original_format = logging.Formatter.formatException
    with path.open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        assert entry.run_logged(boom) == 1
        with pytest.raises(SystemExit) as stopped:
            entry.run_logged(lambda: (_ for _ in ()).throw(SystemExit(4)))
        assert stopped.value.code == 4
    written = path.read_text()
    assert logging.Formatter.formatException is original_format  # put back
    assert "Traceback (most recent call last):" in written
    assert "ValueError" in written and "boom" in written
    assert "cannot read" not in written and "secret.txt" not in written
    assert "login-like-synthetic-value" not in written and str(home) not in written


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_traceback_logged_by_a_handler_the_engine_does_not_own_keeps_no_foreign_message(
    tmp_path, monkeypatch
) -> None:
    """CL-439: uvicorn builds its own handlers (its failed start is logged with a traceback), so while the scrub is installed EVERY formatter writes a foreign exception as its class only."""
    import logging

    from crewhub_loops import logscrub

    message = "unable to open database file\nsecond line"
    path = tmp_path / "err.log"
    log = logging.getLogger("uvicorn.error.test_logscrub")
    log.propagate = False
    with path.open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        with logscrub.installed() as scrubbed:
            assert scrubbed
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(logging.Formatter("ERROR:    %(message)s"))
            log.addHandler(handler)
            try:
                try:
                    raise sqlite3.OperationalError(message)
                except sqlite3.OperationalError:
                    log.exception("Exception in 'lifespan' protocol")
            finally:
                log.removeHandler(handler)
    written = path.read_text()
    assert "Exception in 'lifespan' protocol" in written and "OperationalError" in written
    assert "unable to open" not in written and "second line" not in written


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_traceback_that_arrives_as_a_plain_message_is_cut_at_the_writer(
    tmp_path, monkeypatch
) -> None:
    """CL-439 (the outside review, P1): Starlette reports a failed lifespan as `traceback.format_exc()` text and uvicorn logs it WITHOUT exc_info, so no formatter ever sees an exception. The text stream applies the
    traceback-block rule itself: the class line loses its message, the lines of a multi-line message go until the next record, a bare record right after a class-only line is kept."""
    import io

    from crewhub_loops import logscrub

    sink = io.StringIO()
    stream = logscrub.ScrubbedStream(sink)
    message = (
        "Traceback (most recent call last):\n"
        '  File "/srv/app/x.py", line 3, in startup\n'
        "    build()\n"
        "crewhub_loops.plugins.loader.PluginError: plugin x: ValueError: first line\n"
        "login-like-synthetic-value\n"
    )
    print("ERROR:    " + message + "ERROR:    Application startup failed. Exiting.", file=stream)
    print("a bare record after a class-only traceback", file=stream)
    stream.write(
        'Traceback (most recent call last):\n  File "y.py", line 1\nKeyError\nstill a record\n'
    )
    stream.flush()
    said = sink.getvalue()
    assert "crewhub_loops.plugins.loader.PluginError\n" in said
    assert "first line" not in said and "synthetic" not in said and "plugin x" not in said
    assert 'File "/srv/app/x.py", line 3, in startup' in said  # the frames stay
    assert "ERROR:    Application startup failed. Exiting.\n" in said
    assert "a bare record after a class-only traceback\n" in said and "still a record\n" in said


def test_a_report_that_cannot_be_written_is_one_fixed_line_with_exit_1_and_a_text_exit_goes_through_the_scrub(
    tmp_path, monkeypatch
) -> None:
    """CL-439 (the outside review, P2s): `safe_traceback` never raises (one fixed line), and a SystemExit that carries text is written INSIDE the scrub (home as ~) with exit 1; a number and None pass unchanged."""
    from crewhub_loops import logscrub

    home = tmp_path / "Users" / "pat"
    monkeypatch.setenv("HOME", str(home))

    def refuses(self, ei):  # noqa: ANN001, ANN202
        raise RuntimeError("the report itself fails")

    path = tmp_path / "err.log"
    with path.open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)

        def boom() -> int:
            raise OSError("any")

        monkeypatch.setattr(logscrub.ScrubFormatter, "formatException", refuses)
        assert entry.run_logged(boom) == 1
        monkeypatch.undo()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(sys, "stderr", stream)

        def stops() -> int:
            raise SystemExit(f"sidecar: cannot use {home}/data")

        assert entry.run_logged(stops) == 1
        for code in (4, None):
            with pytest.raises(SystemExit) as passed:
                entry.run_logged(lambda code=code: (_ for _ in ()).throw(SystemExit(code)))
            assert passed.value.code == code
    written = path.read_text()
    assert logscrub.UNREPORTABLE in written
    assert "sidecar: cannot use ~/data" in written and str(home) not in written


def test_make_private_refuses_with_a_fixed_sentence_that_names_no_folder(tmp_path) -> None:
    """CL-439 (the outside review, P2): the two sentences of `make_private` no longer carry the data folder's name (it is the person's choice)."""
    secret = tmp_path / "private-name-xyz"
    secret.write_text("a file where a folder must be")
    with pytest.raises(SystemExit) as refused:
        entry.make_private(secret)
    assert "private-name-xyz" not in str(refused.value.code)
    link = tmp_path / "link-name-xyz"
    link.symlink_to(tmp_path)
    with pytest.raises(SystemExit) as linked:
        entry.make_private(link)
    assert "link-name-xyz" not in str(linked.value.code)


LIFESPAN_MESSAGE = "first line\nERROR: private text\nprivate tail"


def run_failing_lifespan(
    path, monkeypatch, config_logging: bool, handler_format: str | None
) -> str:
    """The real route: uvicorn runs an ASGI app whose lifespan raises a ValueError with a multi-line message; stderr is a FILE, the scrub is installed. Returns what reached the file."""
    import logging

    import uvicorn

    from crewhub_loops import logscrub

    async def app(scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] == "lifespan":
            await receive()
            raise ValueError(LIFESPAN_MESSAGE)

    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    before = {
        n: (
            list(logging.getLogger(n).handlers),
            logging.getLogger(n).propagate,
            logging.getLogger(n).level,
        )
        for n in names
    }
    for n in names[
        1:
    ]:  # whatever an earlier test's uvicorn config left on them (handlers, propagate False)
        logger = logging.getLogger(n)
        logger.handlers[:] = []
        logger.propagate = True
        logger.disabled = False
    with path.open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        try:
            with logscrub.installed():
                if handler_format is not None:
                    logging.getLogger().addHandler(_stream_handler(handler_format))
                config = uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=0,
                    lifespan="on",
                    access_log=False,
                    log_config=None if not config_logging else uvicorn.config.LOGGING_CONFIG,
                )
                try:
                    uvicorn.Server(config).run()
                except SystemExit:
                    pass
        finally:
            for n, (handlers, propagate, level) in before.items():
                logger = logging.getLogger(n)
                logger.handlers[:] = handlers
                logger.propagate = propagate
                logger.setLevel(level)
                logger.disabled = False
    return path.read_text()


def _stream_handler(fmt: str):  # noqa: ANN202
    import logging

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(fmt))
    return handler


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
@pytest.mark.parametrize(
    ("config_logging", "handler_format", "prefix"),
    [
        (True, None, "ERROR:"),  # uvicorn's own handler: `ERROR:    <message>`
        (
            False,
            "%(levelname)s:%(name)s:%(message)s",
            "ERROR:uvicorn.error:",
        ),  # logging's default shape
    ],
)
def test_a_failed_lifespan_through_the_real_route_leaves_no_message_line_in_the_file(
    tmp_path, monkeypatch, config_logging, handler_format, prefix
) -> None:
    """CL-439 (the outside review's probes 1 and 2, the coordinator): uvicorn runs an app whose lifespan raises a multi-line message that holds an `ERROR:` line; Starlette reports `traceback.format_exc()` as a PLAIN message.
    The `traceback` module itself is class-only while the scrub is installed, so the text never exists to be recognised: no message line reaches the file, with uvicorn's prefix or logging's default one."""
    written = run_failing_lifespan(
        tmp_path / "err.log", monkeypatch, config_logging, handler_format
    )
    assert "Application startup failed" in written
    assert "ValueError" in written and "first line" not in written
    assert "private text" not in written and "private tail" not in written
    assert prefix in written


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_logged_exception_with_and_without_a_traceback_under_the_default_logging_prefix(
    tmp_path, monkeypatch
) -> None:
    """CL-439 (the coordinator): a record in logging's default `ERROR:uvicorn.error:` shape that carries a foreign exception, once with exc_info and once as `traceback.format_exc()` text: neither lands raw."""
    import logging
    import traceback

    from crewhub_loops import logscrub

    path = tmp_path / "err.log"
    log = logging.getLogger("uvicorn.error.default_prefix")
    log.propagate = False
    message = LIFESPAN_MESSAGE
    with path.open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        with logscrub.installed():
            handler = _stream_handler("%(levelname)s:%(name)s:%(message)s")
            log.addHandler(handler)
            try:
                try:
                    raise ValueError(message)
                except ValueError:
                    log.error("with a traceback", exc_info=True)
                    log.error(traceback.format_exc())
                    traceback.print_exc()
                    log.error("%s", "".join(traceback.format_exception(*sys.exc_info())))
            finally:
                log.removeHandler(handler)
    written = path.read_text()
    assert written.count("builtins.ValueError") >= 4
    assert (
        "first line" not in written
        and "private text" not in written
        and "private tail" not in written
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_traceback_module_is_class_only_with_chains_and_put_back_on_exit(
    tmp_path, monkeypatch
) -> None:
    """CL-439: every formatting entry point of `traceback` gives frames and the class, chains included, only while the scrub is installed (the outside review's probe 3, a header split by a flush, cannot arise: the text is never produced)."""
    import traceback

    from crewhub_loops import logscrub

    originals = (
        traceback.format_exc,
        traceback.print_exc,
        traceback.format_exception,
        traceback.TracebackException.format,
    )
    message = "first line\nERROR: private text"
    with (tmp_path / "err.log").open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        with logscrub.installed():
            try:
                try:
                    raise KeyError(message)
                except KeyError as inner:
                    raise RuntimeError(message) from inner
            except RuntimeError as outer:
                texts = [
                    traceback.format_exc(),
                    "".join(traceback.format_exception(outer)),
                    "".join(traceback.format_exception(type(outer), outer, outer.__traceback__)),
                    "".join(traceback.format_exception_only(outer)),
                    "".join(traceback.TracebackException.from_exception(outer).format()),
                    "".join(
                        traceback.TracebackException.from_exception(outer).format_exception_only()
                    ),
                ]
    for text in texts:
        assert "first line" not in text and "private text" not in text
    assert "builtins.KeyError" in texts[0] and "builtins.RuntimeError" in texts[0]
    assert "direct cause" in texts[0] and "Traceback (most recent call last):" in texts[0]
    assert (
        traceback.format_exc,
        traceback.print_exc,
        traceback.format_exception,
        traceback.TracebackException.format,
    ) == originals


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_warning_prints_where_and_what_kind_never_its_text_also_through_the_logging_capture(
    tmp_path, monkeypatch
) -> None:
    """CL-439 (the outside review, last read): `warnings.warn(RuntimeWarning('private payload'))` prints its message with no traceback around it, so neither net catches it. While the scrub is installed
    `warnings.formatwarning` gives `<file>:<line>: <Class>` only; `showwarning` and `logging.captureWarnings` both use it. Restored on exit."""
    import logging
    import warnings

    from crewhub_loops import logscrub

    original = warnings.formatwarning
    path = tmp_path / "err.log"
    with path.open("w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        with logscrub.installed():
            with warnings.catch_warnings():
                warnings.simplefilter("always")
                # pytest records warnings by replacing the printing step; put back the stock one: format, write to stderr
                monkeypatch.setattr(
                    warnings,
                    "_showwarnmsg_impl",
                    lambda msg: sys.stderr.write(warnings._formatwarnmsg(msg)),  # type: ignore[attr-defined]
                )
                warnings.warn(RuntimeWarning("private payload one"), stacklevel=1)
                handler = _stream_handler("%(message)s")
                warning_log = logging.getLogger("py.warnings")
                warning_log.addHandler(handler)
                logging.captureWarnings(True)
                try:
                    warnings.warn("private payload two", UserWarning, stacklevel=1)
                finally:
                    logging.captureWarnings(False)
                    warning_log.removeHandler(handler)
    written = path.read_text()
    assert warnings.formatwarning is original
    assert "RuntimeWarning" in written and "UserWarning" in written
    assert "private payload" not in written


def test_the_pyinstaller_bootloader_line_after_a_traceback_is_a_record_and_is_kept_whole() -> None:
    """CL-450: a traceback with a message, then the bootloader's `[PYI-123:ERROR] Failed to execute script` line: the message goes, the bootloader line stays."""
    from crewhub_loops import logscrub

    shown = logscrub.LineScrubber([]).feed(
        b'Traceback (most recent call last):\n  File "entry.py", line 36, in <module>\n'
        b"ModuleNotFoundError: No module named '_sqlite3'\n"
        b"[PYI-123:ERROR] Failed to execute script 'entry' due to unhandled exception!\n"
    )
    assert shown == (
        b'Traceback (most recent call last):\n  File "entry.py", line 36, in <module>\n'
        b"ModuleNotFoundError\n"
        b"[PYI-123:ERROR] Failed to execute script 'entry' due to unhandled exception!\n"
    )


# -- CL-321 (the outside review, #882): the spawn inventory by WORDS, fail closed ---------------------------------------------------------------------------------------------------------------------------------
# A literal match (`.spawn()`) is bypassed by `Command::spawn(&mut c)`, `.spawn( )`, `libc::posix_spawnp(..)` or a plugin's API. This reads the shell's source as TOKENS (comments, strings and character literals
# removed; whitespace between tokens irrelevant) and refuses every word that can start a process unless it is allowed in a named function with a reason. The same algorithm is in `guards.rs`.
_CALL_WORDS = {
    "spawn", "output", "status", "exec", "shell", "opener", "system", "popen", "fork", "vfork", "forkpty",
    "pipe", "pipe2", "command", "sidecar", "open_url", "open_path", "open_with",
}  # fmt: skip


def _lex(text: str) -> list[tuple[str, int]]:
    """(token, line) without comments, strings and character literals; ValueError on an unterminated one (the guard then fails)."""
    toks: list[tuple[str, int]] = []
    i, n, line = 0, len(text), 1
    while i < n:
        c = text[i]
        if c == "\n":
            line, i = line + 1, i + 1
        elif c.isspace():
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError(f"unterminated comment at line {line}")
            line, i = line + text.count("\n", i, j), j + 2
        elif m := re.match(r'b?r(#*)"', text[i:]):
            end = '"' + m.group(1)
            j = text.find(end, i + len(m.group(0)))
            if j < 0:
                raise ValueError(f"unterminated raw string at line {line}")
            line, i = line + text.count("\n", i, j), j + len(end)
            toks.append(('"str"', line))
        elif c == '"' or text.startswith('b"', i):
            i += 1 if c == '"' else 2
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                if i < n and text[i] == "\n":
                    line += 1
                i += 1
            if i >= n:
                raise ValueError(f"unterminated string at line {line}")
            i += 1
            toks.append(('"str"', line))
        elif c == "'":
            if m := re.match(r"'(\\.[^']*|[^\\'])'", text[i:]):
                i += len(m.group(0))
                toks.append(("'c'", line))
            elif m := re.match(r"'[A-Za-z_][A-Za-z0-9_]*", text[i:]):
                i += len(m.group(0))
                toks.append(("'lifetime", line))
            else:
                raise ValueError(f"an odd quote at line {line}")
        elif m := re.match(r"[A-Za-z_][A-Za-z0-9_]*", text[i:]):
            toks.append((m.group(0), line))
            i += len(m.group(0))
        elif text.startswith("::", i):
            toks.append(("::", line))
            i += 2
        else:
            toks.append((c, line))
            i += 1
    return toks


def _spawn_words(text: str) -> list[tuple[int, str, str]]:
    """(line, enclosing fn, word) of every word in `text` that can start a process; see the comment above."""
    toks = _lex(text)
    out: list[tuple[int, str, str]] = []
    depth, stack, pending = 0, [], None
    for k, (t, line) in enumerate(toks):
        if t == "fn" and k + 1 < len(toks):
            pending = toks[k + 1][0]
        elif t == "{":
            depth += 1
            if pending:
                stack.append((pending, depth))
                pending = None
        elif t == "}":
            if stack and stack[-1][1] == depth:
                stack.pop()
            depth -= 1
        elif t == ";":
            pending = None
        name = stack[-1][0] if stack else "<outside>"
        prev = toks[k - 1][0] if k else ""
        prev2 = [x[0] for x in toks[max(0, k - 2) : k]]
        j = k + 1
        if (
            j + 1 < len(toks) and toks[j][0] == "::" and toks[j + 1][0] == "<"
        ):  # a turbofish before the paren
            angle = 0
            while j < len(toks):
                angle += (toks[j][0] == "<") - (toks[j][0] == ">")
                j += 1
                if angle == 0 and toks[j - 1][0] == ">":
                    break
        after = toks[j][0] if j < len(toks) else ""
        nxt = toks[k + 1][0] if k + 1 < len(toks) else ""
        low = t.lower()
        if t in _CALL_WORDS and after == "(" and prev != "fn":
            if t == "spawn" and prev2 in (["thread", "::"], ["async_runtime", "::"]):
                continue  # a thread or a task, not a process
            out.append((line, name, t + "("))
        elif (
            low.startswith("posix_spawn")
            or t.startswith("exec")
            or t in ("fork", "vfork", "forkpty", "system", "popen")
        ):
            out.append((line, name, t))
        elif t == "Command" and nxt == "::":
            out.append((line, name, "Command::"))
        elif ("shell" in low or "opener" in low) and (
            nxt in ("::", "(") or prev in (".", "::") or t != low or "_" in t
        ):
            out.append(
                (line, name, t)
            )  # a plugin's API (not a plain local variable named `opener`)
    return out


# (file, fn, word): why it is allowed. EVERY entry must be seen (a stale entry fails too).
_SPAWN_WORDS_ALLOWED = {
    ("sidecar.rs", "spawn_child", "spawn("): "the ONE raw spawn of the shell, under the spawn lock",
    ("sidecar.rs", "cloexec_pipe", "pipe("): "the secret pipe, made with the lock's proof in hand",
    ("main.rs", "start_sidecar", "spawn("): "calls sidecar::spawn, the engine's start function, which starts through spawn_child",
    ("sidecar.rs", "spawn", "Command::"): "builds the engine's command",
    ("sidecar.rs", "spawn_supervisor", "Command::"): "builds the supervisor's command",
    ("sidecar.rs", "helper_command", "Command::"): "builds a helper's command (and the lab's sleep)",
    ("sidecar.rs", "spawn_copy", "Command::"): "builds the copier's command",
    ("main.rs", "open_in_browser", "Command::"): "builds /usr/bin/open, started through spawn_child",
    ("main.rs", "build_menu", "Command::"): "builds /usr/bin/open (logs), started through spawn_child",
    ("updateflow.rs", "keep_previous", "Command::"): "builds /usr/bin/ditto (feature updater), started through spawn_child",
}  # fmt: skip


SHELL_SOURCES = sorted(
    p.name
    for p in (ROOT / "apps" / "desktop" / "src-tauri" / "src").glob("*.rs")
    if p.name != "guards.rs"
)


@pytest.mark.parametrize("file", SHELL_SOURCES)
def test_every_word_that_can_start_a_process_in_the_shell_is_known_or_the_guard_fails(
    file: str,
) -> None:
    """CL-722: one test per source file of the shell (the 0.12 s was lexing every file in one test; the biggest file alone is about 30 ms). Per file: no word that can start a process
    outside the allowed list, and every allowed entry OF THIS FILE is seen in it (a stale entry fails). A file with entries that no longer exists fails `test_the_allowed_words_name_files_that_exist`."""
    text = (
        (ROOT / "apps" / "desktop" / "src-tauri" / "src" / file)
        .read_text()
        .split("#[cfg(test)]\nmod tests", 1)[0]
    )  # as `_shell_sources` reads it, one file
    seen: set[tuple[str, str, str]] = set()
    unknown: list[str] = []
    for line, fn, word in _spawn_words(text):
        seen.add((file, fn, word))
        if (file, fn, word) not in _SPAWN_WORDS_ALLOWED:
            unknown.append(f"{file}:{line} `{word}` in `{fn}`")
    assert not unknown, f"a word that can start a process is not allowed: {unknown}"
    mine = {entry for entry in _SPAWN_WORDS_ALLOWED if entry[0] == file}
    assert mine <= seen, f"stale allowed entries: {sorted(mine - seen)}"


def test_the_allowed_words_name_files_that_exist() -> None:
    """CL-722: the part of the old test that the per-file tests cannot see: an allowed entry whose file is gone (or renamed) is stale too."""
    assert {entry[0] for entry in _SPAWN_WORDS_ALLOWED} <= set(SHELL_SOURCES)


@pytest.mark.parametrize(
    "planted",
    [
        "fn x(c: &mut Command) { Command::spawn(c); }",
        "fn x(c: &mut Command) { c.spawn( ); }",
        "fn x(c: &mut Command) { c . spawn\n(); }",
        "fn x(c: &mut Command) { c.spawn::<>(); }",
        "fn x(c: &mut Command) { c.output(); }",
        "fn x(c: &mut Command) { c.status ( ); }",
        'fn x() { std::process::Command::new("a"); }',
        "fn x() { unsafe { libc::posix_spawnp(a, b); } }",
        "fn x() { unsafe { libc::posix_spawn(a, b); } }",
        "fn x() { unsafe { libc::fork(); } }",
        "fn x() { unsafe { libc::vfork(); } }",
        "fn x() { unsafe { libc::execve(a, b, c); } }",
        "fn x() { unsafe { libc::execvp(a, b); } }",
        "fn x() { unsafe { libc::system(a); } }",
        "fn x() { unsafe { libc::popen(a, b); } }",
        "use libc::fork;",
        "fn x() { unsafe { libc::pipe(p); } }",
        "fn x() { unsafe { libc::pipe2(p, 0); } }",
        'fn x(a: AppHandle) { a.shell().command("x"); }',
        'fn x(a: AppHandle) { a.shell().sidecar("x"); }',
        'fn x(a: AppHandle) { a.opener().open_url("u", None::<&str>); }',
        'fn x(a: AppHandle) { a.opener().open_path("u", None::<&str>); }',
        "use tauri_plugin_shell::ShellExt;",
        "use tauri_plugin_opener::OpenerExt;",
        "fn x() { tauri_plugin_opener::init(); }",
        "fn x(c: &mut Command) { std::os::unix::process::CommandExt::exec(c); }",
        "fn x(c: &mut Command) { c.exec(); }",
    ],
)
def test_a_planted_way_to_start_a_process_makes_the_guard_fail(planted: str) -> None:
    assert _spawn_words(planted), f"the guard let this through: {planted}"
    assert all(
        ("planted.rs", fn, word) not in _SPAWN_WORDS_ALLOWED
        for _l, fn, word in _spawn_words(planted)
    )


def test_comments_strings_threads_and_a_plain_local_named_opener_are_not_flagged_and_a_broken_literal_fails() -> (
    None
):
    clean = (
        'fn x() { let a = "c.spawn( )"; let b = r#"Command::new(\\"x\\")"#; // c.spawn()\n'
        " /* libc::fork() */ let opener = 1; let l: &'static str = \"s\"; let c = 'x';"
        " std::thread::spawn(|| ()); tauri::async_runtime::spawn(async move {}); let status = 3; let _ = status + opener; }"
    )
    assert _spawn_words(clean) == []
    assert (
        _spawn_words(
            r"""fn x() { let a = b'\''; let b = b'\\'; let c = '"'; let d = '\u{1F600}'; }"""
        )
        == []
    )
    assert len(_spawn_words(r"""fn x(c: &mut Command) { let a = b'\''; c.spawn(); }""")) == 1
    for broken in (
        'fn x() { let a = "never closed; }',
        "fn x() { /* never closed }",
        'fn x() { let a = r#"never closed; }',
        "fn x() { let a = '; }",
    ):
        with pytest.raises(ValueError):
            _spawn_words(broken)
