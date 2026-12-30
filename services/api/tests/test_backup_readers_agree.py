"""CL-696: the three readers of the backup archive `crewhub-backup-<version>-<UTC>.tar` (`crewhub.db`, `uploads.tar`, `BACKUP.json`) say the same yes or no.

The readers: `service_backup.verify_archive` (the Linux backup reads its own archive back), `service_restore.inspect_source` (the Linux restore, before anything
moves) and `copydata.read_copy` (the desktop app, through `verify_file`). (`mac-backup.read_copy`, the fourth, went with the Mac docker road: CL-672.) They live
in two shipping units that do not import each other, so the rules are written three times; this test keeps them equal on the outer archive: exactly three members (a name twice refused), each a
plain file (a symbolic or a hard link refused), a `BACKUP.json` of at most 64 KiB, `schema` 1, and each part's size and sha256 as `BACKUP.json` says.

TWO DIFFERENCES ON PURPOSE, not tested here:
- the PART SIZE CAP (64 GiB): `inspect_source` does not have it. The old road's `crewhub-loops backup` (`clients/crewhub_host.py`, released 1/10 to 30/10) never
  capped a part when it wrote, so a stricter restore could refuse an honest old archive; each part's size and sha256 are checked against `BACKUP.json` anyway
  (the coordinator's decision, CL-696). The other two readers keep it.
- the NAME RULE inside `uploads.tar`: the Linux road uses `service_backup.member_name_ok` (CL-650), the desktop app a looser rule of its own (CL-669, recorded).
And one that follows from "no link name": a REGULAR member that carries a link name is refused by the two Linux readers and accepted by the desktop's (it asks
`isreg()` only). No writer in the history sets a link name on a part (each makes `tarfile.TarInfo(name)`), so it is not tested here either.

THREAT MODEL: an honest mistake or a damaged file (a hand-made archive, a truncated copy, a later format), not a hostile archive. Every archive is made in memory;
the readers that need a file get one in the test's own folder (`tmp_path`). `copydata.verify_file` makes its own temporary work folder without a `dir=`: the
test points Python's temporary folder at `tmp_path` for the call (`monkeypatch` on `tempfile.tempdir`), so that folder lands inside the test's folder too.
Nothing outside the test's folder is read or written.
"""

import hashlib
import importlib.util
import io
import json
import sqlite3
import sys
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
import service_backup
import service_restore

from fake_service_fs import FakeDb, FakeFs

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = 7  # the database's user_version in every archive here


def load(name: str, path: Path):  # noqa: ANN201
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


copydata = load("copydata_for_readers", ROOT / "apps" / "desktop" / "sidecar" / "copydata.py")


def database() -> bytes:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t (x)")
        conn.execute(f"PRAGMA user_version = {SCHEMA}")
        return conn.serialize()
    finally:
        conn.close()


def uploads() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        info = tarfile.TarInfo("a.txt")
        info.size = 5
        tar.addfile(info, io.BytesIO(b"hello"))
    return out.getvalue()


DB_BYTES, UP_BYTES = database(), uploads()


def meta(**change: object) -> dict:
    parts = {
        name: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        for name, data in (("crewhub.db", DB_BYTES), ("uploads.tar", UP_BYTES))
    }
    base = {
        "schema": 1, "version": "v1", "commit": "a" * 40, "install_id": "b" * 20, "user_version": SCHEMA,
        "created_at": "2026-11-12T00:00:00Z", "parts": parts,
    }  # fmt: skip
    return {**base, **change}


def member(name: str, data: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size, info.mode = len(data), 0o600
    return info, data


def link(name: str, kind: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, "elsewhere"
    return info, b""


def archive(members: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if info.isreg() else None)
    return out.getvalue()


def three(
    meta_bytes: bytes | None = None, db: bytes = DB_BYTES
) -> list[tuple[tarfile.TarInfo, bytes]]:
    return [
        member("crewhub.db", db),
        member("uploads.tar", UP_BYTES),
        member(
            "BACKUP.json", meta_bytes if meta_bytes is not None else json.dumps(meta()).encode()
        ),
    ]


CASES: dict[str, tuple[bytes, bool]] = {  # name -> (the archive, accepted)
    "good": (archive(three()), True),
    "a fourth member": (archive([*three(), member("extra.txt", b"x")]), False),
    "a name twice": (archive([*three(), member("crewhub.db", DB_BYTES)]), False),
    "a symbolic link for a part": (
        archive([link("crewhub.db", tarfile.SYMTYPE), *three()[1:]]),
        False,
    ),
    "a hard link for a part": (archive([link("crewhub.db", tarfile.LNKTYPE), *three()[1:]]), False),
    "BACKUP.json above 64 KiB": (
        archive(three(json.dumps(meta()).encode() + b" " * (64 * 1024))),
        False,
    ),
    "no schema in BACKUP.json": (
        archive(three(json.dumps({k: v for k, v in meta().items() if k != "schema"}).encode())),
        False,
    ),
    "schema 2": (archive(three(json.dumps(meta(schema=2)).encode())), False),
    "a wrong digest": (archive(three(db=DB_BYTES[:-1] + bytes([DB_BYTES[-1] ^ 1]))), False),
}


def by_verify_archive(path: Path, work: Path) -> bool:
    try:
        service_backup.verify_archive(path, work, expect_schema=SCHEMA)
    except service_backup.BackupFailed:
        return False
    return True


def by_inspect_source(path: Path, _work: Path) -> bool:
    fs = FakeFs()
    fs.put(path, path.read_bytes())
    try:
        service_restore.inspect_source(fs, FakeDb(fs), path, known_schema=99)
    except service_restore.RestoreRefused:
        return False
    return True


def by_copydata_read_copy(path: Path, _work: Path) -> bool:
    try:
        copydata.verify_file(path)
    except copydata.Failure:
        return False
    return True


READERS: dict[str, Callable[[Path, Path], bool]] = {
    "verify_archive": by_verify_archive,
    "inspect_source": by_inspect_source,
    "copydata read_copy": by_copydata_read_copy,
}


@pytest.mark.parametrize("case", list(CASES))
def test_the_three_readers_say_the_same(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, accepted = CASES[case]
    scratch = tmp_path / "tmp"
    scratch.mkdir(mode=0o700)
    monkeypatch.setattr(
        tempfile, "tempdir", str(scratch)
    )  # copydata.verify_file's TemporaryDirectory lands here
    path = tmp_path / "crewhub-backup-v1-20261112T000000Z.tar"
    path.write_bytes(data)
    said = {}
    for name, reader in READERS.items():
        work = tmp_path / f"work-{len(said)}"
        work.mkdir(mode=0o700)
        said[name] = reader(path, work)
    assert said == dict.fromkeys(READERS, accepted)


def test_the_service_and_the_app_count_the_same_uploaded_files(tmp_path: Path) -> None:
    file = tmp_path / "x.db"
    db = sqlite3.connect(file)
    db.execute("PRAGMA synchronous = OFF")
    db.execute("CREATE TABLE attachments (storage_key TEXT, deleted_at TEXT)")
    db.execute("INSERT INTO attachments VALUES ('ab/one', NULL), ('ab/two', '2026-01-01')")
    db.execute("CREATE TABLE p_intake_files (storage_key TEXT)")
    db.execute("INSERT INTO p_intake_files VALUES ('three')")
    db.commit()
    db.close()
    assert copydata.known_files(str(file)) == {"ab/one", "intake/three"}
    assert copydata.known_files(str(file)) == set(service_backup.known_files(file))
    assert copydata.GONE_AT_ONCE == service_backup.GONE_AT_ONCE
