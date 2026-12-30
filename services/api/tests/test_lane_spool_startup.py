"""CL-840, CL-843. Fake descriptors and a clock exercise the real spool opening and macOS startup paths."""

import errno
import fcntl
import os
from pathlib import Path
from types import SimpleNamespace

import lane_spool
import pytest

from test_lane_watch_pinned_to_the_contract import load_lane_watch

SPOOL = Path("/private/lab-marker/spool.jsonl")
DIR, LOCK, DATA = 51, 52, 53


class Rig:
    def __init__(self) -> None:
        self.now = 0.0
        self.busy_until = 0.0
        self.attempts: list[float] = []
        self.closed: list[int] = []
        self.locked = False
        self.dir_held_until = 0.0  # another writer holds the spool folder until then
        self.dir_locked = False
        self.named_inode = LOCK
        self.lock_error: OSError | None = (
            None  # what flock on the lock file raises (the folder's is unaffected)
        )

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert 0 < seconds <= 0.1
        self.now += seconds

    def flock(self, fd, mode):
        assert fd in (DIR, LOCK) and mode == (fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert not self.closed
        if fd == DIR:  # the folder first, always
            assert not self.dir_locked and not self.locked
            if self.now < self.dir_held_until:
                raise BlockingIOError(errno.EWOULDBLOCK, "occupied", str(SPOOL.parent))
            self.dir_locked = True
            return
        assert self.dir_locked and not self.locked
        if self.lock_error is not None:
            raise self.lock_error
        self.attempts.append(self.now)
        if self.now < self.busy_until:
            raise BlockingIOError(errno.EWOULDBLOCK, "occupied", str(SPOOL))
        self.locked = True

    def open(self, name, flags, mode, *, dir_fd):
        assert dir_fd == DIR and mode == 0o600
        assert flags == (os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC)
        if name == SPOOL.name + ".lock":
            assert not self.attempts and self.dir_locked
            return LOCK
        assert name == SPOOL.name and self.locked and self.named_inode == LOCK
        return DATA

    def stat(self, name, *, dir_fd, follow_symlinks):
        assert name == SPOOL.name + ".lock" and dir_fd == DIR and not follow_symlinks
        return self.fstat(self.named_inode)

    def fstat(self, fd):
        return SimpleNamespace(st_mode=0o100600, st_uid=42, st_dev=1, st_ino=fd, st_nlink=1)


@pytest.fixture
def rig(monkeypatch):
    fake = Rig()
    files = SimpleNamespace(
        O_RDWR=os.O_RDWR,
        O_CREAT=os.O_CREAT,
        O_NOFOLLOW=os.O_NOFOLLOW,
        O_CLOEXEC=os.O_CLOEXEC,
        path=os.path,
        getuid=lambda: 42,
        fstat=fake.fstat,
        stat=fake.stat,
        open=fake.open,
        close=fake.closed.append,
        lseek=lambda *_: 0,
        SEEK_END=os.SEEK_END,
    )
    monkeypatch.setattr(lane_spool, "os", files)
    monkeypatch.setattr(lane_spool, "time", fake)
    monkeypatch.setattr(lane_spool, "fcntl", fake)
    fake.LOCK_EX = fcntl.LOCK_EX
    fake.LOCK_NB = fcntl.LOCK_NB
    monkeypatch.setattr(lane_spool.Spool, "_secure_dir", lambda _: DIR)
    monkeypatch.setattr(lane_spool.Spool, "_read_all", lambda _: b'{"id":7,"batch":{}}\n')
    return fake


def test_retiring_writer_releases_the_same_lock_before_the_new_one_reads(rig):
    rig.busy_until = 0.2
    spool = lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert rig.attempts == [0, 0.1, 0.2] and not rig.closed
    assert spool.pending() == [(7, {})]
    spool.close()
    assert rig.closed == [DATA, LOCK, DIR]


def test_lock_still_busy_stops_at_five_seconds_without_a_final_unbounded_attempt(rig):
    rig.busy_until = 5
    with pytest.raises(lane_spool.SpoolLocked, match="5 seconds") as error:
        lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert rig.now == 5 and 1 < len(rig.attempts) and max(rig.attempts) < 5
    assert not rig.locked and rig.closed == [LOCK, DIR]
    assert "lab-marker" not in str(error.value)


def test_delayed_syscall_success_after_deadline_is_not_accepted(rig):
    acquire = rig.flock

    def delayed(fd, mode):
        acquire(fd, mode)
        if fd == LOCK:
            rig.now += 6

    rig.flock = delayed
    with pytest.raises(lane_spool.SpoolLocked):
        lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert rig.closed == [LOCK, DIR]


@pytest.mark.parametrize("wait", [False, True])
def test_replaced_lock_does_not_grant_access_to_the_data(rig, wait):
    rig.named_inode += 1  # the lock file's name now points at another file than the one locked
    with pytest.raises(lane_spool.SpoolDirError, match="lock changed"):
        lane_spool.Spool(SPOOL, wait_for_lock=wait)
    assert rig.closed == [LOCK, DIR]


def test_a_writer_holding_the_folder_keeps_a_second_out_even_after_its_lock_file_was_replaced(rig):
    rig.dir_held_until = 60  # writer A runs on; its lock file was deleted and made again
    rig.named_inode += 1
    with pytest.raises(lane_spool.SpoolLocked):
        lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert rig.now == 5 and not rig.attempts  # never reached the lock file, nor the data
    assert rig.closed == [DIR]


def test_a_folder_without_flock_is_refused_and_never_used_unlocked(rig):
    def unsupported(fd, _mode):
        raise OSError(errno.EOPNOTSUPP, "not supported", str(SPOOL.parent))

    rig.flock = unsupported
    with pytest.raises(lane_spool.SpoolLockUnsupported) as error:
        lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert "lab-marker" not in str(error.value)
    assert rig.now == 0 and rig.closed == [DIR]


@pytest.mark.parametrize("wait", [False, True])
def test_unrelated_flock_errors_keep_their_errno_and_never_sleep(rig, wait):
    rig.lock_error = OSError(errno.EIO, "failed", str(SPOOL))
    with pytest.raises(OSError) as caught:
        lane_spool.Spool(SPOOL, wait_for_lock=wait)
    assert caught.value.errno == errno.EIO
    assert rig.now == 0 and rig.closed == [LOCK, DIR]


def test_cancel_during_lock_wait_drops_both_descriptors(rig):
    def interrupted(_):
        raise KeyboardInterrupt

    rig.sleep = interrupted
    rig.busy_until = 1
    with pytest.raises(KeyboardInterrupt):
        lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert rig.closed == [LOCK, DIR]


def test_failed_recovery_drops_the_lock_and_both_other_descriptors(monkeypatch, rig):
    def fail(_):
        raise OSError(errno.EIO, "cannot read")

    monkeypatch.setattr(lane_spool.Spool, "_read_all", fail)
    with pytest.raises(OSError, match="cannot read"):
        lane_spool.Spool(SPOOL, wait_for_lock=True)
    assert rig.closed == [DATA, LOCK, DIR]


@pytest.mark.parametrize(
    "platform,marker,once",
    [
        ("darwin", "", False),
        ("darwin", "1", True),
        ("linux", "1", False),
    ],
)
def test_standalone_once_and_linux_still_fail_immediately(rig, monkeypatch, platform, marker, once):
    watch = load_lane_watch()
    monkeypatch.setattr(watch, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("CHL_LANE_SERVICE_START", marker)
    rig.busy_until = 0.1
    with pytest.raises(lane_spool.SpoolLocked):
        watch.open_spool(SPOOL, once=once)
    assert rig.attempts == [0] and rig.now == 0 and rig.closed == [LOCK, DIR]


def service_watch(monkeypatch, read_key=lambda _: None):
    """lane-watch's `main` as the macOS service starts it, with a fake client and a log list."""
    watch = load_lane_watch()
    client = SimpleNamespace(
        agent_name=lambda: "lane-watch",
        Api=lambda name: SimpleNamespace(agent=name),
        hostpath=None,
        read_key=read_key,
        CliError=CliError,
    )
    logged = []
    monkeypatch.setattr(watch, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setenv("CHL_LANE_SERVICE_START", "1")
    monkeypatch.setattr(watch, "load_client", lambda: client)
    monkeypatch.setattr(watch, "configuration", lambda _: (["default"], "lab", SPOOL))
    monkeypatch.setattr(watch, "gate_wanted", lambda: False)
    monkeypatch.setattr(watch, "follow_wanted", lambda: True)
    monkeypatch.setattr(watch.lane_signals, "load_rules", lambda: None)
    monkeypatch.setattr(watch, "resolve_herdr_binary", lambda _: "/private/lab-marker/herdr")
    monkeypatch.setattr(watch, "log", logged.append)
    return watch, logged


class CliError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


class SecretPathError(CliError):
    names_a_secret_path = True


@pytest.mark.parametrize("cause", ["busy", "io error", "unsafe folder"])
def test_mac_service_keeps_exit_three_and_logs_no_spool_path(rig, monkeypatch, cause):
    watch, logged = service_watch(monkeypatch)
    if cause == "busy":
        rig.busy_until = 30
    elif cause == "io error":
        rig.lock_error = OSError(errno.EIO, "failed", str(SPOOL))
    else:

        def unsafe(_):
            raise lane_spool.SpoolDirError(
                f"the spool directory {SPOOL.parent} is not ours: refused"
            )

        monkeypatch.setattr(lane_spool.Spool, "_secure_dir", unsafe)
    assert watch.main([]) == 3
    assert rig.now == (5 if cause == "busy" else 0)
    expected = {
        "busy": "SpoolLocked",
        "io error": f"errno {errno.EIO}",
        "unsafe folder": "unsafe or changed",
    }
    assert expected[cause] in logged[-1]
    waiting = [line for line in logged if "waiting for the previous spool writer" in line]
    assert len(waiting) == (1 if cause == "busy" else 0)
    assert "lab-marker" not in "".join(logged)
    assert rig.closed == ([] if cause == "unsafe folder" else [LOCK, DIR])


def test_a_refused_key_is_logged_without_the_path_of_its_file(rig, monkeypatch):
    def refused(_agent):
        raise SecretPathError(
            "the key file /private/lab-marker/agent-lane-watch.key is not usable: not ASCII", 2
        )

    watch, logged = service_watch(monkeypatch, read_key=refused)
    assert watch.main([]) == 2
    assert "SecretPathError, exit 2" in logged[-1]
    assert "lab-marker" not in "".join(logged) and "agent-lane-watch.key" not in "".join(logged)
    assert not rig.attempts  # stopped before the spool
