#!/usr/bin/env python3
"""CL-297 S9b proof: `copy-data` with REAL files and REAL processes (the set proves the rules with fakes; this proves them on a disk). NOT part of check.sh.

    python3 apps/desktop/scripts/prove-copy-data.py [--work DIR]      prints "COPY-DATA PROOF: YES (n of n cases ...)" or "COPY-DATA PROOF: NO (...)"

FAIL CLOSED (the coordinator's rule): YES only when every expected case really ran and passed. The script counts them; a case that could not run (a child that died, a
timeout, a missing file, running as root where a permission case cannot be shown) FAILS and is never skipped; every started process is checked for BOTH its
exit code and the line or state it must leave; an error in the script itself is a NO. The Linux format's own read-back (clients/service_backup.py
`verify_archive`, CL-696; it replaced scripts/mac-backup.py verify when the Mac docker road was removed, CL-672) is required to say yes for a good copy and to
refuse a damaged one with its own sentence (`BackupFailed`; any other exception of the reader is not "refused").

Only a temporary folder (or --work) is written, and a throwaway HOME inside it. It starts only its own children: the sidecar's entry.py (unfrozen) and one
short-lived writer process that is stopped by its pid. No docker, no launchctl, no herdr. Needs the API's Python environment (crewhub_loops importable).
"""

import argparse
import importlib.util
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENTRY = HERE.parent / "sidecar" / "entry.py"
SERVICE_BACKUP = HERE.parents[2] / "clients" / "service_backup.py"


def env(work: Path) -> dict[str, str]:
    home = work / "home"
    home.mkdir(exist_ok=True)
    return {"PATH": "/usr/bin:/bin", "HOME": str(home), "CREWHUB_SECRETS_DIR": str(home / "secrets")}


def sidecar(work: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(ENTRY), *args], capture_output=True, text=True, timeout=120, env=env(work), check=False)  # noqa: S603


def reader():  # noqa: ANN201
    """`clients/service_backup.py`, loaded by its path (standard library only)."""
    spec = importlib.util.spec_from_file_location("service_backup_for_proof", SERVICE_BACKUP)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify(work: Path, copy: Path) -> tuple[str, str]:
    """('ok', ''), ('refused', the reader's own sentence) or ('broken', what else went wrong). The schema the copy should hold is the one its
    BACKUP.json names; when that cannot be read the reader is asked for an impossible one (-1), so the refusal is still its own."""
    backup = reader()
    try:
        with tarfile.open(copy) as tar:
            schema = int(json.loads(tar.extractfile("BACKUP.json").read())["user_version"])  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 - an unreadable copy: the reader below refuses it in its own words
        schema = -1
    folder = Path(tempfile.mkdtemp(prefix="verify-", dir=work))
    try:
        backup.verify_archive(copy, folder, expect_schema=schema)
    except backup.BackupFailed as exc:
        return "refused", str(exc)
    except Exception as exc:  # noqa: BLE001 - a crash of the reader is not "refused"
        return "broken", type(exc).__name__
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return "ok", ""


def verified(work: Path, copy: Path) -> bool:
    """The Linux format's own read-back says yes (a crash of the reader is not 'verified')."""
    return verify(work, copy)[0] == "ok"


def refused_as_damaged(work: Path, copy: Path) -> str | None:
    """The reader REFUSES with its own sentence. Any other way of not saying yes (a crash) is a failure of the proof."""
    said, why = verify(work, copy)
    if said != "refused" or not why:
        return f"the reader did not refuse in its own words: {said} {why!r}"
    return None


def make_data(work: Path, name: str) -> Path:
    data = work / name
    data.mkdir(mode=0o700)
    assert sidecar(work, "claim-data", "--data-dir", str(data)).returncode == 0
    (data / "state").mkdir(mode=0o700)
    (data / "uploads" / "deep" / "er").mkdir(parents=True, mode=0o700)
    db = sqlite3.connect(data / "state" / "crewhub.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    db.executemany("INSERT INTO t (v) VALUES (?)", [(f"row {i}" * 20,) for i in range(3000)])
    db.execute("PRAGMA user_version = 11")
    db.commit()
    db.close()
    for i in range(40):
        (data / "uploads" / "deep" / "er" / f"f{i}.bin").write_bytes(os.urandom(4096 + i))
    (data / "uploads" / "big.bin").write_bytes(os.urandom(1 << 20))
    return data


def copies(data: Path) -> list[Path]:
    return sorted((data / "backup").glob("crewhub-backup-*.tar"))


def rows(data: Path) -> int:
    conn = sqlite3.connect(data / "state" / "crewhub.db", timeout=30)
    try:
        return int(conn.execute("SELECT count(*) FROM t").fetchone()[0])
    finally:
        conn.close()


def made_ok(done: subprocess.CompletedProcess[str]) -> str | None:
    if done.returncode != 0 or "copy-data ok: crewhub-backup-" not in done.stdout:
        return f"copy-data: exit {done.returncode}, stdout {done.stdout[-120:]!r}, stderr {done.stderr[-160:]!r}"
    return None


def refused(done: subprocess.CompletedProcess[str], code: int, words: str) -> str | None:
    if done.returncode != code or words not in done.stderr or "Traceback" in done.stderr:
        return f"wanted exit {code} and {words!r}: got exit {done.returncode}, stderr {done.stderr[-200:]!r}"
    return None


def case_copy_and_concurrent_writer(work: Path) -> str | None:
    data = make_data(work, "d1")
    writer = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", "import sqlite3,time,sys\nc=sqlite3.connect(sys.argv[1],timeout=30)\nwhile True:\n c.execute('INSERT INTO t (v) VALUES (?)',('w',)); c.commit(); time.sleep(0.002)", str(data / "state" / "crewhub.db")],
        env=env(work),
    )
    try:
        time.sleep(0.3)
        if writer.poll() is not None:
            return f"the writer died at once (exit {writer.returncode})"
        before = rows(data)
        done = sidecar(work, "copy-data", "--data-dir", str(data))
        alive = writer.poll() is None
        after = rows(data)
    finally:
        writer.terminate()  # our own child, by its pid
        writer.wait(timeout=10)
    if not alive or after <= before or before <= 3000:
        return f"the writer did not keep writing during the copy (rows {before} -> {after}, alive {alive})"
    if (why := made_ok(done)) is not None:
        return why
    made = copies(data)
    if len(made) != 1 or not verified(work, made[0]):
        return "the copy is missing or the Linux format's own verifier does not say ok"
    if oct((data / "backup").stat().st_mode & 0o777) != "0o700" or oct(made[0].stat().st_mode & 0o777) != "0o600":
        return "the backup folder or the copy has the wrong mode"
    if sorted(p.name for p in (data / "backup").iterdir()) != sorted([made[0].name, "install-id"]):
        return "something else is in the backup folder"
    return None


def case_sixth_keeps_five_and_a_foreign_copy(work: Path) -> str | None:
    data = make_data(work, "d2")
    other = make_data(work, "d2-other")
    if (why := made_ok(sidecar(work, "copy-data", "--data-dir", str(other)))) is not None:
        return f"the other install's copy: {why}"
    foreign = data / "backup" / "crewhub-backup-0.1.0-20200101T000001Z.tar"  # a valid copy of ANOTHER install, put in this folder with an old name
    (data / "backup").mkdir(mode=0o700)
    foreign.write_bytes(copies(other)[0].read_bytes())
    for number in range(6):
        if (why := made_ok(sidecar(work, "copy-data", "--data-dir", str(data)))) is not None:
            return f"copy {number + 1}: {why}"
    mine = [p for p in copies(data) if p != foreign]
    if foreign not in copies(data):
        return "a copy of another install was removed"
    if len(mine) != 5 or not all(verified(work, p) for p in mine):
        return f"expected five verified copies of this install, found {len(mine)}"
    return None


def case_damaged_copy(work: Path) -> str | None:
    data = make_data(work, "d3")
    for number in range(2):
        if (why := made_ok(sidecar(work, "copy-data", "--data-dir", str(data)))) is not None:
            return f"copy {number + 1}: {why}"
    damaged = copies(data)[0]
    raw = bytearray(damaged.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    damaged.write_bytes(bytes(raw))
    if (why := refused_as_damaged(work, damaged)) is not None:
        return why
    for number in range(5):  # enough copies that the damaged one would be the oldest beyond five: it must stay, uncounted
        if (why := made_ok(sidecar(work, "copy-data", "--data-dir", str(data)))) is not None:
            return f"later copy {number + 1}: {why}"
    now = copies(data)
    good = sum(1 for p in now if verified(work, p))
    if damaged not in now or good != 5 or len(now) != 6:  # the damaged file stays, uncounted; five verified copies; the oldest verified one was removed
        return f"after the damaged one: {len(now)} files (wanted 6), damaged kept {damaged in now}, verified {good} (wanted 5)"
    return None


def case_linked_work_folder(work: Path) -> str | None:
    data = make_data(work, "d4")
    outside = work / "outside"
    outside.mkdir()
    (outside / "crewhub.db").write_text("somebody else's file")
    (data / "backup").mkdir(mode=0o700)
    os.symlink(outside, data / "backup" / ".work")
    done = sidecar(work, "copy-data", "--data-dir", str(data))
    if (why := refused(done, 4, "not a folder of yours")) is not None:
        return why
    if (outside / "crewhub.db").read_text() != "somebody else's file" or [p.name for p in outside.iterdir()] != ["crewhub.db"]:
        return "the folder the link points at was touched"
    return None


def case_unreadable_uploads(work: Path) -> str | None:
    if os.getuid() == 0:
        return "cannot be shown as root (root reads every folder): run the proof as a normal user"
    data = make_data(work, "d5")
    (data / "uploads" / "deep").chmod(0)
    try:
        done = sidecar(work, "copy-data", "--data-dir", str(data))
    finally:
        (data / "uploads" / "deep").chmod(0o700)
    if (why := refused(done, 4, "cannot be read")) is not None:
        return why
    if copies(data):
        return "a copy was kept although an uploads folder could not be read"
    return None


def case_strange_uploads(work: Path) -> str | None:
    data = make_data(work, "d6")
    os.symlink("/etc/hostname", data / "uploads" / "link")
    done = sidecar(work, "copy-data", "--data-dir", str(data))
    if (why := refused(done, 4, "not a plain file")) is not None:
        return why
    if copies(data) or (data / "backup" / ".work").exists():
        return "a copy or a work folder was left behind"
    data = make_data(work, "d6b")  # the uploads folder itself is a link: not copied as empty
    (data / "uploads-real").mkdir()
    (data / "uploads").rename(data / "uploads-moved")
    os.symlink(data / "uploads-real", data / "uploads")
    done = sidecar(work, "copy-data", "--data-dir", str(data))
    if (why := refused(done, 4, "link or not a folder")) is not None:
        return why
    return None


def entries(data: Path) -> dict[str, tuple[int, int, int]]:
    """Every entry of the data folder except backup/: name -> (size, mtime_ns, mode)."""
    found = {}
    for path in sorted(data.rglob("*")):
        relative = path.relative_to(data)
        if relative.parts and relative.parts[0] == "backup":
            continue
        info = path.lstat()
        found[str(relative)] = (info.st_size, info.st_mtime_ns, info.st_mode)
    return found


def case_a_closed_wal_database_leaves_the_data_folder_as_it_was(work: Path) -> str | None:
    data = make_data(work, "d7")  # made in WAL mode and closed: no -wal, no -shm
    if sorted(p.name for p in (data / "state").iterdir()) != ["crewhub.db"]:
        return f"the setup is not a closed WAL database: {[p.name for p in (data / 'state').iterdir()]}"
    with sqlite3.connect(data / "state" / "crewhub.db") as probe:
        if probe.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            return "the database is not in WAL mode"
    before = entries(data)
    if (why := made_ok(sidecar(work, "copy-data", "--data-dir", str(data)))) is not None:
        return why
    after = entries(data)
    if before != after:
        names = sorted({*before, *after} - {n for n in before if before[n] == after.get(n)})
        return f"the data folder is not as it was: {names}"
    made = copies(data)
    if len(made) != 1 or not verified(work, made[0]):
        return "no verified copy"
    return None


def case_foreign_folder(work: Path) -> str | None:
    foreign = work / "foreign"
    foreign.mkdir(mode=0o700)
    (foreign / "mine.txt").write_text("not the app's")
    done = sidecar(work, "copy-data", "--data-dir", str(foreign))
    if done.returncode != 6 or "Traceback" in done.stderr:
        return f"a folder that is not the app's: exit {done.returncode} (wanted 6), stderr {done.stderr[-160:]!r}"
    if [p.name for p in foreign.iterdir()] != ["mine.txt"]:
        return "something was written into a folder that is not the app's"
    return None


def case_stops_with_its_parent(work: Path) -> str | None:
    """CL-297 S9c, TASK 3 item 3: a copier whose parent goes away (the shell killed, a Dock Quit, a logout) must not run on. REAL process, REAL pipe: the copier
    is started with `--parent-pipe` and its stdin a pipe whose write end this script holds; when the copy is under way (the work folder holds its first part)
    the write end is closed, the way the kernel closes a dead parent's. The copier must end by itself with exit 7 and its sentence, leave NO copy and no work
    folder, and the next copy must work. A copier that finishes before the pipe is closed is a FAILED case (the window was too short), never a pass."""
    data = make_data(work, "d8")
    (data / "uploads" / "huge.bin").write_bytes(b"\0" * (400 << 20))  # a copy that takes a moment: three passes over 400 MiB
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, str(ENTRY), "copy-data", "--data-dir", str(data), "--parent-pipe"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env(work),
    )  # fmt: skip
    started = time.monotonic()
    while time.monotonic() - started < 60:
        if proc.poll() is not None:
            return f"the copier ended (exit {proc.returncode}) before its pipe was closed: the window was too short, nothing is proven"
        work_folder = data / "backup" / ".work"
        if work_folder.is_dir() and any(work_folder.iterdir()):
            break
        time.sleep(0.01)
    else:
        proc.kill()
        return "the copy never started within 60 s"
    assert proc.stdin is not None
    proc.stdin.close()  # the parent goes away
    try:
        _out, err = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return "the copier did not stop within 30 s of its parent's end"
    if proc.returncode != 7 or "stopped: its parent went away" not in err or "Traceback" in err:
        return f"the copier ended with exit {proc.returncode} (wanted 7), stderr {err[-200:]!r}"
    if copies(data) or (data / "backup" / ".work").exists():
        return f"it left something behind: copies {[p.name for p in copies(data)]}, work folder {(data / 'backup' / '.work').exists()}"
    (data / "uploads" / "huge.bin").unlink()
    if (why := made_ok(sidecar(work, "copy-data", "--data-dir", str(data)))) is not None:
        return "the next copy: " + why
    return None


def case_stops_when_the_parent_pid_is_gone(work: Path) -> str | None:
    """The second line of item 3: `--parent-pid`, the sidecar's own parent watcher (polls the pid every 0.5 s). The 'parent' is a sleeping child of THIS
    script, ended by its own handle when the copy is under way; the copier has NO pipe here. Same expectations as the pipe case."""
    data = make_data(work, "d9")
    (data / "uploads" / "huge.bin").write_bytes(b"\0" * (400 << 20))
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])  # noqa: S603
    try:
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, str(ENTRY), "copy-data", "--data-dir", str(data), "--parent-pid", str(parent.pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env(work),
        )  # fmt: skip
        started = time.monotonic()
        while time.monotonic() - started < 60:
            if proc.poll() is not None:
                return f"the copier ended (exit {proc.returncode}) before its parent was ended: nothing is proven"
            work_folder = data / "backup" / ".work"
            if work_folder.is_dir() and any(work_folder.iterdir()):
                break
            time.sleep(0.01)
        else:
            proc.kill()
            return "the copy never started within 60 s"
        parent.terminate()
        parent.wait(timeout=10)
        try:
            _out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return "the copier did not stop within 30 s of its parent's end"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()
    if proc.returncode != 7 or "stopped: its parent went away" not in err or "Traceback" in err:
        return f"the copier ended with exit {proc.returncode} (wanted 7), stderr {err[-200:]!r}"
    if copies(data) or (data / "backup" / ".work").exists():
        return "it left something behind"
    return None


CASES = (
    ("a copy next to a concurrent writer", case_copy_and_concurrent_writer),
    ("six copies keep five, a foreign copy stays", case_sixth_keeps_five_and_a_foreign_copy),
    ("a damaged copy is refused and never counted", case_damaged_copy),
    ("a linked work folder", case_linked_work_folder),
    ("an unreadable uploads folder", case_unreadable_uploads),
    ("a strange or linked uploads", case_strange_uploads),
    ("a closed WAL database: the data folder is as it was", case_a_closed_wal_database_leaves_the_data_folder_as_it_was),
    ("a folder that is not the app's", case_foreign_folder),
    ("a copier stops with its parent (a closed pipe)", case_stops_with_its_parent),
    ("a copier stops when its parent pid is gone", case_stops_when_the_parent_pid_is_gone),
)


OWN_FOLDERS = ("home", "d1", "d2", "d2-other", "d3", "d4", "d5", "d6", "d6b", "d7", "d8", "d9", "outside", "foreign")  # the exact folder names this proof makes under --work


def fresh_work(work: Path) -> None:
    """Every case starts from a folder that does not exist yet: this proof removes ITS OWN exact names from `--work` first, so a rerun with the same --work
    cannot pass on copies, logs or an install-id an earlier run left. Nothing else there is touched."""

    def writable(function, path, _info):  # a folder an earlier run left unreadable
        os.chmod(path, 0o700)
        function(path)

    for name in OWN_FOLDERS:
        target = work / name
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target, onerror=writable)
    for name in OWN_FOLDERS:
        if (work / name).exists() or (work / name).is_symlink():
            raise RuntimeError(f"{name} in the work folder could not be removed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", default="")
    args = parser.parse_args()
    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="prove-copy-data."))
    work.mkdir(mode=0o700, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_a: sys.exit(1))
    fresh_work(work)
    expected, passed, failed = len(CASES), 0, []
    for name, case in CASES:
        try:
            why = case(work)
        except BaseException as exc:  # noqa: BLE001 - a case that blew up FAILED
            why = f"{type(exc).__name__}: {exc}"
        print(f"  {name}: {'ok' if why is None else 'FAILED: ' + why}", flush=True)
        if why is None:
            passed += 1
        else:
            failed.append(name)
    if passed == expected and not failed:
        print(f"COPY-DATA PROOF: YES ({passed} of {expected} cases ran and passed)")
        return 0
    print(f"COPY-DATA PROOF: NO ({passed} of {expected} cases passed; failed: {', '.join(failed) or 'none named: a count mismatch'})")
    return 1


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as exc:  # noqa: BLE001 - an error in the script itself is a NO
        print(f"COPY-DATA PROOF: NO (the script itself failed: {type(exc).__name__}: {exc})")
        code = 1
    raise SystemExit(code)
