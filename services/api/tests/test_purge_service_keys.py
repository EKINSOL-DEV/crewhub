"""CL-762 (second half): `crewhub service uninstall --purge-data` removes the key files the running service made, taken ONLY from the service's own record
(`service_key_files` in the database the purge removes), each still exactly the recorded file right before it goes. Nothing else in the key folder is touched:
a key a person or another install made, an unrecorded key, a changed file, a hard link, a symbolic link, a record that names anything but a bare key name.

In memory (`FakeFs`, the record handed in as `RealDb.service_key_files` gives it), except the last row: SQLite's WAL exists only in a database FILE, so that one
row opens a real file in pytest's tmp_path, as test_desktop_copydata's WAL rows do. Every key here is made in the test: `chl_` and filler, never a real key.

THREAT MODEL: honest mistakes and old leftovers, not a hostile process of the same user (the purge's own threat model, service_remove rule 3).
THE INVARIANT: a file is removed only when THIS install's record names it by a bare key name in its own key folder and it is still the recorded bytes."""

import hashlib
import sqlite3
from pathlib import Path

import pytest
import service_remove

from test_service_commands import (  # noqa: F401  (fake_tools is an autouse fixture)
    fake_tools,
    service_cmd,
)
from test_service_remove import IID, XC, World

SECRETS = XC / "secrets"


def key(name: str) -> str:
    """A test key: the shape of one, made here (never a real key)."""
    return "chl_" + (name.replace("-", "x") * 43)[:43]


def sha(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


def made(
    world: World, name: str, data: str | None = None, install: str = IID
) -> tuple[str, str, str]:
    """A file the service made: in the folder at 0400, and its row as the service records it (the sha256 of the bytes it wrote, its install's id)."""
    body = data if data is not None else key(name)
    world.put(SECRETS / name, body, mode=0o400)
    return name, sha(body), install


def test_the_purge_removes_exactly_the_recorded_files_and_leaves_and_names_the_rest() -> None:
    world = World()
    postman, host_id = (
        made(world, "agent-postman.key"),
        made(world, "host.id", "hs_0ABC\nlabel=box\n"),
    )
    world.put(
        SECRETS / "agent-builder.key", key("builder"), mode=0o400
    )  # not recorded: an earlier install's, or made before the record existed
    changed = made(world, "host-box.key")
    world.put(
        SECRETS / "host-box.key", key("other"), mode=0o400
    )  # recorded, but the bytes there now are another key
    world.put(SECRETS / "notes.txt", "a person's file")
    world.key_record = [postman, host_id, changed]
    assert world.uninstall("--purge-data") == service_cmd.EXIT_OK
    text = world.text()
    assert not world.left(SECRETS / "agent-postman.key") and not world.left(SECRETS / "host.id")
    for stays in ("agent-builder.key", "host-box.key", "notes.txt"):
        assert world.left(SECRETS / stays), stays
    assert (
        f"  {SECRETS / 'agent-postman.key'}" in world.out
        and f"  {SECRETS / 'host.id'}" in world.out
    )  # listed under "removed:"
    assert (
        f"service key {SECRETS / 'host-box.key'} (not the file the service made: it changed)"
        in text
    )
    left = next(line for line in world.out if line.startswith(service_remove.KEYS_LEFT_START))
    assert (
        "agent-builder.key" in left and "host-box.key" in left and "agent-postman.key" not in left
    )  # the sentence names only what stayed


@pytest.mark.parametrize(
    "case", ["dotdot", "absolute", "slash", "symlink", "hard-link", "changed", "folder-is-a-link"]
)
def test_a_record_or_a_file_that_is_not_exactly_the_services_own_is_never_removed_and_is_named(
    case: str,
) -> None:
    world = World()
    world.put(
        XC / "precious.key", key("precious"), mode=0o400
    )  # outside the key folder: what a bad record might point at
    name, digest, _install = made(world, "agent-postman.key")
    if case in ("dotdot", "absolute", "slash"):
        name = {
            "dotdot": "../precious.key",
            "absolute": str(XC / "precious.key"),
            "slash": "sub/agent-postman.key",
        }[case]
        digest = sha(key("precious"))
    elif case == "symlink":
        world.fs.unlink(SECRETS / "agent-postman.key")
        world.fs.symlink(SECRETS / "agent-postman.key", "../precious.key")
    elif case == "hard-link":
        world.fs._node(SECRETS / "agent-postman.key").nlink = 2
    elif case == "changed":
        digest = sha(key("another"))
    else:  # the key folder itself is a symbolic link to another folder holding the same file
        world.fs.rename(SECRETS, XC / "elsewhere")
        world.fs.symlink(SECRETS, "elsewhere")
    world.key_record = [(name, digest, IID)]
    code = world.uninstall("--purge-data")
    text = world.text()
    assert world.left(XC / "precious.key")  # never followed out of the folder
    if (
        case == "folder-is-a-link"
    ):  # the install's own key lies in that folder too: the purge's link rule refuses the WHOLE plan, nothing is removed
        assert code == service_cmd.EXIT_REFUSED and "PURGE plan" not in text
        assert world.left(XC / "elsewhere" / "agent-postman.key") and world.left(
            XC / "elsewhere" / "plugin-secrets.key"
        )
        assert all(world.left(f) for f in world.files if SECRETS not in f.parents)
    elif case in ("dotdot", "absolute", "slash"):
        assert f"the service's key record names {ascii(name)}" in text and "never followed" in text
        assert world.left(SECRETS / "agent-postman.key")
    else:
        assert (
            world.fs.lstat(SECRETS / "agent-postman.key") is not None
        )  # left: a link, a second hard link, or other bytes
        reason = {
            "symlink": "not a plain file",
            "hard-link": "more than one hard link",
            "changed": "it changed",
        }[case]
        assert f"service key {SECRETS / 'agent-postman.key'} (" in text and reason in text


def test_a_restored_database_of_another_install_with_its_keys_removes_nothing_and_names_every_key() -> (
    None
):
    """Outside review round 1 on #1669 (P1): another install's database was restored here together with that install's key files. Names and sha256 match, but every
    row names the OTHER install: nothing of it is removed, each key is named."""
    world = World()
    names = ("agent-postman.key", "agent-builder.key", "host-box.key", "host.id")
    world.key_record = [made(world, name, install="fedcba9876543210fedc") for name in names]
    assert world.uninstall("--purge-data") == service_cmd.EXIT_OK
    text = world.text()
    for name in names:
        assert world.left(SECRETS / name), name
        assert (
            f"service key {SECRETS / name} (its record names another install, 'fedcba9876543210fedc', not this one: never removed here)"
            in text
        )


def test_the_record_is_read_after_the_service_is_stopped_and_the_lock_is_held_so_a_key_made_during_the_prompt_goes_too() -> (
    None
):
    """Outside review round 1 on #1669 (P2): the plan printed before the prompt says the keys are read later and names none of them; the record is read once, after the
    units were stopped and while this run holds the owner lock; a key the service made while the prompt waited is in that read and is removed."""
    world = World()
    world.key_record = [made(world, "agent-postman.key")]

    def meanwhile() -> (
        None
    ):  # the service, still running while the prompt waits, makes another key and records it
        world.key_record = [*world.key_record, made(world, "agent-team-probe.key")]

    world.during_prompt = meanwhile
    assert world.uninstall("--purge-data") == service_cmd.EXIT_OK
    prompt = world.text().split("\ncrewhub is ")[
        0
    ]  # what was printed before the prompt (the result starts "crewhub is removed: ...")
    assert "read once the service is stopped and the lock is held" in prompt, world.text()
    assert (
        f"  service key {SECRETS}" not in prompt
    )  # the plan before the prompt names no key file to delete: they are read later
    assert not world.left(SECRETS / "agent-postman.key") and not world.left(
        SECRETS / "agent-team-probe.key"
    )
    [(stopped, locks)] = world.record_read
    assert any(call[:2] == ["disable", "--now"] for call in stopped) and locks == 1


def test_a_record_that_cannot_be_read_or_is_too_long_removes_nothing_and_says_so() -> None:
    for record, said in (
        (None, "could not be read"),
        ([made(World(), f"agent-a{i}.key") for i in range(65)], "more than 64 files"),
    ):
        world = World()
        made(world, "agent-postman.key")
        world.key_record = record
        world.uninstall("--purge-data")
        assert world.left(SECRETS / "agent-postman.key") and said in world.text()


def test_the_record_is_read_from_a_cleanly_closed_database_without_a_file_appearing_and_a_live_wal_is_not_read(
    tmp_path: Path,
) -> None:
    """The WAL point. The purge reads the record only after the service is stopped, which closed its database cleanly (the -wal is checkpointed and gone):
    `RealDb.service_key_files` then opens it `immutable=1`, so the read sees every committed row and leaves NO -wal or -shm behind (a plain read-only open
    would create both, and the purge would find files its plan never named). A database that still has a -wal with content (not closed cleanly) is not read:
    None, so nothing is removed. A database from before the table gives []; no database gives None. SQLite's WAL exists only in a FILE: tmp_path."""
    path = tmp_path / "crewhub.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode = WAL")
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute(
        "CREATE TABLE service_key_files (file_name TEXT PRIMARY KEY, sha256 TEXT NOT NULL, install_id TEXT NOT NULL, made_at TEXT NOT NULL)"
    )
    writer.execute(
        "INSERT INTO service_key_files VALUES ('agent-postman.key', ?, ?, 'now')",
        (sha(key("postman")), IID),
    )
    writer.commit()  # the writer stays open: the row is in crewhub.db-wal
    assert (tmp_path / "crewhub.db-wal").stat().st_size > 0
    try:
        assert service_cmd.RealDb().service_key_files(path) is None  # not closed cleanly: not read
    finally:
        writer.close()  # the service stops: the last close checkpoints and removes the -wal
    before = sorted(p.name for p in tmp_path.iterdir())
    assert before == ["crewhub.db"]
    assert service_cmd.RealDb().service_key_files(path) == [
        ("agent-postman.key", sha(key("postman")), IID)
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == before  # nothing appeared next to it
    old = tmp_path / "old.db"
    sqlite3.connect(old).close()
    assert service_cmd.RealDb().service_key_files(old) == []  # no table: nothing recorded
    assert service_cmd.RealDb().service_key_files(tmp_path / "none.db") is None
