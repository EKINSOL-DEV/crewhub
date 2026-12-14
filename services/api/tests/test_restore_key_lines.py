"""CL-725: after a restore, `crewhub service restore` names the key files of this computer that the restored database does not know, and prints
nothing but their NAMES. In memory: the keys folder is the fake service filesystem, the two databases are `:memory:` (the restored one as `main`,
the replaced one attached as `old`), every key and digest is made up in the test. Only `host.id` is ever read; no key file is opened."""

import hashlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import service_restore

from fake_service_fs import FakeFs

SECRETS = Path("/home/me/.config/crewhub-loops/secrets")
REPLACED = Path("/x/backup/replaced-1/crewhub.db")
RESTORED = Path("/x/state/crewhub.db")
SCHEMA = (
    "CREATE TABLE {db}.agent_keys (agent_id TEXT, digest TEXT, scope TEXT, revoked_at TEXT, fingerprint TEXT);"
    "CREATE TABLE {db}.hosts (id TEXT);"
    "CREATE TABLE {db}.host_keys (host_id TEXT, digest TEXT, revoked_at TEXT, fingerprint TEXT);"
)


def _digest() -> str:
    return hashlib.sha256(os.urandom(32)).hexdigest()


class Db:
    """The restore's `db` with `keys_known` over two in-memory databases."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("ATTACH DATABASE ':memory:' AS old")
        self.conn.executescript(SCHEMA.format(db="main") + SCHEMA.format(db="old"))

    def key(self, db: str, agent: str, digest: str, scope: str = "agent") -> None:
        self.conn.execute(
            f"INSERT INTO {db}.agent_keys VALUES (?, ?, ?, NULL, ?)",  # noqa: S608 - the test's own schema name
            (agent, digest, scope, digest[:16]),
        )

    def host(self, db: str, host_id: str) -> None:
        self.conn.execute(f"INSERT INTO {db}.hosts VALUES (?)", (host_id,))  # noqa: S608
        self.conn.execute(
            f"INSERT INTO {db}.host_keys VALUES (?, ?, NULL, 'fp')",  # noqa: S608
            (host_id, _digest()),
        )

    def keys_known(self, replaced: Path, restored: Path, items: list[Any]) -> dict[str, str] | None:
        assert (replaced, restored) == (REPLACED, RESTORED)
        return service_restore.keys_known_in(self.conn, items)

    def digests(self) -> list[str]:
        return [
            str(r[0])
            for db in ("main", "old")
            for r in self.conn.execute(
                f"SELECT digest FROM {db}.agent_keys UNION SELECT digest FROM {db}.host_keys"
            )  # noqa: S608
        ]


class ReadsFs(FakeFs):
    """The fake filesystem, recording every file it is asked to READ."""

    def __init__(self) -> None:
        super().__init__()
        self.read: list[str] = []

    def open_read(self, path: Path) -> Any:
        self.read.append(path.name)
        return super().open_read(path)


def _folder(fs: ReadsFs) -> None:
    for part in (
        "/home",
        "/home/me",
        "/home/me/.config",
        "/home/me/.config/crewhub-loops",
        str(SECRETS),
        "/x",
        "/x/backup",
        "/x/backup/replaced-1",
    ):
        fs.mkdir(Path(part))
    for name in (
        "agent-builder.key",
        "agent-postman.key",
        "agent-team-probe.key",
        "admin-boss.key",
        "host-mac.key",
        "plugin-secrets.key",
    ):
        fs.write_new(SECRETS / name, b"chl_" + os.urandom(16).hex().encode())
    fs.write_new(SECRETS / "host.id", b"hs_NEW0000000\nlabel=mac\n")
    fs.write_new(REPLACED, b"")


def test_the_restore_names_the_key_files_the_restored_database_does_not_know_and_nothing_else() -> (
    None
):
    fs, db = ReadsFs(), Db()
    _folder(fs)
    builder, postman, admin = _digest(), _digest(), _digest()
    for agent, digest in (("builder", builder), ("postman", postman)):
        db.key(
            "old", agent, digest
        )  # the service registered its keys in the database the restore replaced
    db.key("old", "boss", admin, scope="admin")
    db.host("old", "hs_NEW0000000")
    # the restored backup is ANOTHER install's: the same names with other digests, one the same, and the old road's host of the same label
    db.key("main", "builder", _digest())
    db.key("main", "postman", postman)
    db.key("main", "boss", _digest(), scope="admin")
    db.host("main", "hs_OLD0000000")
    lines = service_restore.key_lines(fs, db, SECRETS, REPLACED, RESTORED)
    assert lines == [
        "keys: the restored database does not know these key files of this computer: admin-boss.key, agent-builder.key, host-mac.key."
        f" Stop and ask before you start the service; remove nothing ({service_restore.KEYS_DOC})",
        "keys: these key files were not known to the database before the restore either: agent-team-probe.key."
        f" Stop and ask before you start the service; remove nothing ({service_restore.KEYS_DOC})",
    ]
    text = "\n".join(lines)
    assert not re.search(r"[0-9a-f]{64}", text), "no 64-hex run"
    assert not any(d in text or d[:16] in text for d in db.digests()), (
        "no digest or fingerprint value"
    )
    assert "plugin-secrets.key" not in text and str(SECRETS) not in text
    assert fs.read == ["host.id"], "no key file was opened: only host.id"


def test_a_backup_of_this_install_names_nothing() -> None:
    fs, db = ReadsFs(), Db()
    _folder(fs)
    for agent in ("builder", "postman", "team-probe"):
        digest = _digest()
        db.key("old", agent, digest)
        db.key("main", agent, digest)
    digest = _digest()
    db.key("old", "boss", digest, scope="admin")
    db.key("main", "boss", digest, scope="admin")
    db.host("old", "hs_NEW0000000")
    db.host("main", "hs_NEW0000000")
    assert service_restore.key_lines(fs, db, SECRETS, REPLACED, RESTORED) == []
