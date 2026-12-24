"""CL-536 slice 1: one owner per state folder, and no migration in the service profile without a
verified backup proof.

One test, no server, no port, no database file: the migrations run on an in-memory SQLite and the
folders are tmp ones. The lock itself needs a real file (a kernel lock lives on an open file), so
the only disk is a handful of tiny files.
"""

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crewhub_loops import backup_gate, owner_lock, serve
from crewhub_loops.settings import Settings


def _migrations(folder: Path, count: int) -> Path:
    folder.mkdir()
    for n in range(1, count + 1):
        (folder / f"{n:03d}_t.sql").write_text(f"CREATE TABLE t{n} (x INTEGER);")
    return folder


def _proof(path: Path, schema: int, content: bytes = b"an archive") -> Path:
    archive = path.parent / "a.tar"
    archive.write_bytes(content)
    body = {
        "v": 1,
        "schema": schema,
        "archive": "a.tar",
        "size": len(content),
        "sha256": hashlib.sha256(b"an archive").hexdigest(),
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path.write_text(json.dumps(body))
    path.chmod(0o600)
    return archive


def _memory() -> sqlite3.Connection:
    return sqlite3.connect(":memory:", isolation_level=None)


def test_owner_lock_and_backup_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)

    # a second owner is refused with the first one's name; a released lock stops nobody
    first = owner_lock.take(state, road="container", release_id="r1")
    assert first is not None
    with pytest.raises(owner_lock.OwnerLockError, match=rf"container server.*pid {os.getpid()}"):
        owner_lock.take(state, road="container")
    first.release()
    owner_lock.take(state, road="container").release()  # type: ignore[union-attr]

    # a folder others can write, and a lock file that cannot be opened, are refusals
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o770)
    with pytest.raises(owner_lock.OwnerLockError, match="writable by group or others"):
        owner_lock.take(loose, road="container")
    broken = tmp_path / "broken"
    broken.mkdir(mode=0o700)
    (broken / owner_lock.LOCK_NAME).mkdir()
    with pytest.raises(owner_lock.OwnerLockError, match="cannot be opened"):
        owner_lock.take(broken, road="container")

    # the service profile: a forged (unlocked) descriptor, a wrong install, no launcher: refused;
    # the launcher's own descriptor, with its own install, is accepted
    forged = os.open(state / owner_lock.LOCK_NAME, os.O_RDWR)
    svc = Settings(state_dir=state, service_profile=True, owner_lock_fd=forged, install_id="i1")
    with pytest.raises(owner_lock.OwnerLockError, match="forged"):
        owner_lock.take_for(svc)
    os.close(forged)
    with pytest.raises(owner_lock.OwnerLockError, match="only from its launcher"):
        owner_lock.take_for(Settings(state_dir=state, service_profile=True))
    launcher = owner_lock.launcher_take(state, release_id="r2", install_id="i1")
    assert launcher is not None
    wrong = Settings(
        state_dir=state, service_profile=True, owner_lock_fd=launcher.fd, install_id="other"
    )
    with pytest.raises(owner_lock.OwnerLockError, match="does not belong"):
        owner_lock.take_for(wrong)
    right = Settings(
        state_dir=state, service_profile=True, owner_lock_fd=launcher.fd, install_id="i1"
    )
    assert owner_lock.take_for(right) is not None
    # the updater (parent) holds the lock and its child inherits the descriptor: accepted; a
    # record that names neither this process nor its parent: refused
    me = os.getpid()
    with monkeypatch.context() as child:
        child.setattr(os, "getpid", lambda: me + 1000)
        child.setattr(os, "getppid", lambda: me)
        assert owner_lock.take_for(right) is not None
        child.setattr(os, "getppid", lambda: me + 1)
        with pytest.raises(owner_lock.OwnerLockError, match="does not belong"):
            owner_lock.take_for(right)
    launcher.release()

    # the backup gate: a pending migration needs a proof for the right schema AND the real archive
    migrations = _migrations(tmp_path / "m", 2)
    conn = _memory()
    plain = Settings(state_dir=state)
    assert backup_gate.migrate(conn, plain, _migrations(tmp_path / "m1", 1)) == 1  # as today
    proof = tmp_path / "proof.json"
    service = Settings(state_dir=state, service_profile=True, backup_proof_file=proof)
    with pytest.raises(backup_gate.BackupGateRefused, match="No backup, no migration"):
        backup_gate.migrate(conn, service, migrations)
    archive = _proof(proof, schema=0)
    with pytest.raises(backup_gate.BackupGateRefused, match="schema 0"):
        backup_gate.migrate(conn, service, migrations)
    archive = _proof(proof, schema=1, content=b"an archivX")  # same size, other bytes
    with pytest.raises(backup_gate.BackupGateRefused, match="sha256 differs"):
        backup_gate.migrate(conn, service, migrations)
    archive = _proof(proof, schema=1)
    assert archive.read_bytes() == b"an archive"
    assert backup_gate.migrate(conn, service, migrations) == 2
    assert not proof.exists()  # one proof, one run
    conn.close()

    # main() --migrate-only: holds the lock while it migrates, binds nothing, lets go at the end
    def never(*_a: object, **_k: object) -> None:
        raise AssertionError("a listener was bound")

    class FakeDatabase:
        def __init__(self, *_a: object, **_k: object) -> None:
            self.conn = _memory()

        @contextmanager
        def exclusive(self, _reason: str) -> Iterator[sqlite3.Connection]:
            yield self.conn

        def close(self) -> None:
            self.conn.close()

    seen: list[str] = []

    def fake_migrate(_conn: sqlite3.Connection, _settings: Settings, *_a: object) -> int:
        with pytest.raises(owner_lock.OwnerLockError):
            owner_lock.take(tmp_path / "s3", road="container")  # the lock is held right now
        seen.append("migrated")
        return 3

    monkeypatch.setattr(serve, "bind_tcp", never)
    monkeypatch.setattr(serve, "bind_unix", never)
    monkeypatch.setattr(serve.has_run, "Database", FakeDatabase)
    monkeypatch.setattr(backup_gate, "migrate", fake_migrate)
    monkeypatch.setenv("CHL_STATE_DIR", str(tmp_path / "s3"))
    monkeypatch.setattr("sys.argv", ["serve", "--migrate-only"])
    serve.main()
    assert seen == ["migrated"]
    owner_lock.take(tmp_path / "s3", road="container").release()  # type: ignore[union-attr]
    monkeypatch.setenv("CHL_SERVICE_PROFILE", "1")  # by hand, without its launcher: refused
    with pytest.raises(SystemExit) as exit_:
        serve.main()
    assert exit_.value.code == serve.EXIT_REFUSED and seen == ["migrated"]
