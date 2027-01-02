"""The launcher runs on the first python3 of the computer. On a Mac the SQLite of that one refuses to look at a database that
is closed, so crewhub would not start again after a restart of the Mac. The Python of the release looks, as a child of the launcher."""

import json
import os
import signal
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path

import crewhub_launch
import pytest
import service_backup

PROOF = ".gate-0123456789abcdef"


def in_this_process(_release: Path, _limit: float, *words: str) -> str:
    """What the helper writes, without starting one."""
    return json.dumps(service_backup.answer(list(words)))


class Child:
    """The helper: `says` is what it writes, or what goes wrong."""

    started: list[tuple[list[str], dict]] = []
    says: Callable[["Child"], str]
    at: tuple[str, ...] = ("look", "archive")  # which of its two turns goes as `says`
    returncode = 0

    def __init__(self, command: list[str], **kw: object) -> None:
        self.command, self.killed = command, False
        Child.started.append((command, kw))
        assert os.get_inheritable(kw["stdin"]) is False  # only Popen hands it over
        if Child.says is absent and command[4] in Child.at:
            raise FileNotFoundError(command[0])

    def communicate(self, timeout: float) -> tuple[str, None]:
        self.timeout = timeout
        return (Child.says if self.command[4] in Child.at else good)(self), None

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float) -> int:
        assert self.killed and timeout < 10
        return -9


def absent(_child: Child) -> str:
    return ""


def good(child: Child) -> str:
    return json.dumps(
        {"said": [], **({"have": 3} if "look" in child.command else {"proof": PROOF})}
    )


def hangs(child: Child) -> str:
    raise subprocess.TimeoutExpired(child.command, child.timeout)


def dies(child: Child) -> str:
    child.returncode = 1
    return good(child)


def killed(child: Child) -> str:
    child.returncode = -signal.SIGKILL
    return ""


def stopped(child: Child) -> str:
    os.kill(os.getpid(), signal.SIGTERM)
    assert child.killed
    child.returncode = -9
    return ""


def says(**answer: object) -> Callable[[Child], str]:
    return lambda _child: json.dumps({"said": [], **answer})


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    xs, release = tmp_path / "xs", tmp_path / "release"
    for folder in (xs / "state", xs / "backup", release):
        folder.mkdir(parents=True)
    (xs / "state/crewhub.db").write_bytes(b"closed: no -wal beside it")
    (xs / "backup" / PROOF).write_text("{}")
    (xs / "backup" / PROOF).chmod(0o600)
    (release / "RELEASE").write_text("version=v2\ncommit=" + "a" * 40 + "\n")
    monkeypatch.setattr(crewhub_launch, "migrations_known", lambda _release: 4)
    monkeypatch.setattr(subprocess, "Popen", Child)
    monkeypatch.setattr(Child, "started", [])
    monkeypatch.setattr(Child, "says", good, raising=False)

    def refuses(*_given: object, **_kw: object) -> None:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(sqlite3, "connect", refuses)
    return xs, release


def test_it_starts_where_its_own_sqlite_refuses_to_look(place: tuple[Path, Path]) -> None:
    xs, release = place
    assert crewhub_launch.backup_gate(xs, release, "i" * 20) == xs / "backup" / PROOF
    look, archive = Child.started
    python = str(release / ".venv/bin/python")
    program = str(Path(crewhub_launch.__file__).resolve().parent / "service_backup.py")
    assert look[0] == [python, "-I", "-B", program, "look", str(xs / "state/crewhub.db")]
    assert archive[0][4:] == ["archive", str(xs), "v2", "a" * 40, "i" * 20]
    for _command, kw in Child.started:  # not the lock, and nothing of who called
        assert not kw.get("pass_fds") and kw.get("close_fds", True) is True
        assert set(kw["env"]) == {"PATH", "HOME", "LANG"}


@pytest.mark.parametrize(
    "wrong",
    [
        absent,
        hangs,
        dies,
        lambda _child: "not json",
        lambda _child: "[]",
        says(),
        says(have=True),
        says(have="3"),
        says(refused="the database cannot be read to see its schema"),
        says(error="OSError"),
        says(have=3, proof=".gate-" + "f" * 16),  # not there
        says(have=3, proof=f"../backup/{PROOF}"),
        says(have=3, proof=None),
    ],
)
def test_without_a_good_answer_nothing_starts(
    place: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, wrong: Callable[[Child], str]
) -> None:
    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(Child, "says", wrong)
    with pytest.raises(crewhub_launch.Refused, match="no migration, no start") as refused:
        crewhub_launch.backup_gate(*place, "i" * 20)
    assert "/" not in str(refused.value)
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.parametrize("turn", ["look", "archive"])
@pytest.mark.parametrize(
    ("wrong", "code"),
    [(absent, 7), (hangs, 7), (killed, 7), (dies, 6), (says(refused="it is damaged"), 6)],
)
def test_only_what_can_pass_by_itself_is_tried_again(
    place: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    wrong: Callable[[Child], str],
    code: int,
    turn: str,
) -> None:
    """systemd never starts the service again after a 6. A backup stays 6: each try can leave half a copy, until the disk is full."""
    monkeypatch.setattr(Child, "says", wrong)
    monkeypatch.setattr(Child, "at", (turn,))
    gate = crewhub_launch.backup_gate
    monkeypatch.setattr(crewhub_launch, "run_ordinary", lambda: gate(*place, "i" * 20))
    assert crewhub_launch.main([]) == (code if turn == "look" else 6)
    assert Child.started[-1][0][4] == turn


def test_a_stop_ends_the_helper_and_then_the_launcher(
    place: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda signum, _frame: ended.append(signum))
    try:
        monkeypatch.setattr(Child, "says", stopped)
        with pytest.raises(crewhub_launch.Refused, match="stopped"):
            crewhub_launch.backup_gate(*place, "i" * 20)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert ended == [signal.SIGTERM] and len(Child.started) == 1
