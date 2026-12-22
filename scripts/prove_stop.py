#!/usr/bin/env python3
"""How the real server stops, as process 1 like in a container (CL-917). Linux only, about 30 s.

    services/api/.venv/bin/python -B scripts/prove_stop.py [folder for its temporary data]

Not in the test set: it starts real servers. Run it before a merge that touches the stop. Each case
is `serve.main` with one job put in; it gets SIGTERM and, after 15 s, SIGKILL, as Docker does. The
last line is OK or FAILED, and the exit code says the same.
"""

import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GRACE_S = 15  # `stop_grace_period` of the api in compose.yaml
ITSELF = "The process ends itself"
OPEN = "A write is still open after the stop"
UNSURE = "could not confirm the final read log write"
ERROR = "The server ended with an error"


@dataclass(frozen=True)
class Case:
    name: str
    says: str
    code: int | None  # None: still there after GRACE_S, Docker's 137
    after: float = 0  # not sooner than this
    lines: tuple[str, ...] = ()
    not_lines: tuple[str, ...] = (ITSELF, OPEN, UNSURE, ERROR)
    kept: int = 0  # writes that must be in the database, at least
    sign: int = signal.SIGTERM
    before: float = 5  # it ends within this


CASES = [
    Case("plain", "nothing runs", 0, before=1.5),
    Case("login", "somebody logged in", 0, before=1.5),
    Case("sleep", "a job without a write", 0, 4.3, (ITSELF,), (OPEN, UNSURE, ERROR)),
    Case("two", "a second write 3.8 s after the stop", 0, 3.7, (), (OPEN, ERROR), 2),
    Case("open", "a write that stays open", None, 0, (OPEN,), (ITSELF,), before=20),
    Case("late", "a write that ends just in time", 0, 4.3, (ITSELF,), (OPEN, ERROR), 1),
    Case("timer", "a background thread's write", 0, 3.7, (), (ITSELF, OPEN, ERROR), 1),
    Case("timer-open", "a background write stays open", None, 0, (OPEN,), (ITSELF,), before=20),
    Case("busy", "a job that writes again and again", 0, 4.3, (ITSELF,), (OPEN, ERROR), 100),
    Case("error", "a step of the stop fails", 1, 4.3, (ITSELF, "the reason"), (OPEN,)),
    Case("log", "the last read log write fails", 0, 0, (UNSURE,), (ITSELF, OPEN, ERROR, "closed")),
    Case("ctrl-c", "Ctrl-C with a job", 0, 4.3, (ITSELF,), (OPEN, ERROR), 0, signal.SIGINT),
]


def serve_with_a_job(case: str) -> None:
    """The child: the real server, with one job where the setup page asks its question."""
    import logging  # noqa: PLC0415
    import threading  # noqa: PLC0415

    from crewhub_loops import serve  # noqa: PLC0415
    from crewhub_loops.api.routers import auth  # noqa: PLC0415
    from crewhub_loops.auth import permission_observer  # noqa: PLC0415
    from crewhub_loops.auth.setup import SetupService  # noqa: PLC0415
    from crewhub_loops.domain import reader_log  # noqa: PLC0415

    def write(db, number, seconds=0.0):
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, 'x', 'now')",
                (f"proof-{number}",),
            )
            time.sleep(seconds)
        os.write(1, f"stored {number}\n".encode())

    def work(db):
        if case in ("open", "timer-open"):
            write(db, 1, 60)
        elif case == "late":
            write(db, 1, 4.4)
        elif case == "timer":
            write(db, 1, 4.2)
        elif case == "two":
            write(db, 1)
            time.sleep(4.0)
            write(db, 2)
            return
        elif case == "busy":
            for number in range(10**9):
                write(db, number)
                time.sleep(0.001)
        time.sleep(0 if case == "timer" else 60)

    def job(self):
        db = self.auth.db
        if case == "log":
            reader = db.query_one("SELECT principal_id AS id FROM agents LIMIT 1")["id"]
            reader_log.record(
                db, agent_id=reader, fingerprint="f" * 12, method="GET", route="/proof",
                project=None, status=200, aggregate=True,
            )  # fmt: skip
            other = sqlite3.connect(db.path, isolation_level=None, check_same_thread=False)
            other.execute("BEGIN IMMEDIATE")
            self.kept_open = other
        elif case == "login":
            auth._LOGIN_POOL.submit(int).result()  # noqa: SLF001
        elif case.startswith("timer"):
            threading.Thread(target=work, args=(db,), daemon=True).start()
        os.write(1, b"job runs\n")
        if case not in ("log", "login") and not case.startswith("timer"):
            work(db)
        return False

    def broken(self, timeout=2.0):
        raise RuntimeError("the reason")

    if case != "plain":
        SetupService.needs_setup = job
    if case == "error":
        permission_observer.Observer.stop = broken
    logging.basicConfig(level=logging.INFO)
    sys.argv = ["serve"]
    serve.main()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def run(case: Case, root: Path) -> list[str]:
    """What is wrong with this case: nothing, when it ends as it should."""
    sys.path.insert(0, str(REPO / "clients"))
    import source_runtime  # noqa: PLC0415

    for folder in ("data/state", "data/uploads", "run"):
        (root / folder).mkdir(parents=True)
    (root / "source").symlink_to(REPO)
    port = free_port()
    env = source_runtime.environment(root, "admin", port)
    env.pop("CHL_WEB_DIR", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    log = root / "log"
    with log.open("wb") as out:
        child = subprocess.Popen(  # process 1 of its own process space, gone when this one is
            ["unshare", "-rpf", "--mount-proc", "--kill-child",
             sys.executable, "-B", __file__, "--serve", case.name],
            env=env, stdout=out, stderr=out, stdin=subprocess.DEVNULL,
        )  # fmt: skip

    def text() -> str:
        return log.read_text(errors="replace")

    def until(word: str, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end and word not in text() and child.poll() is None:
            time.sleep(0.02)
        return word in text()

    asker = ThreadPoolExecutor(1)
    try:
        if not until("Application startup complete", 40):
            return ["it did not start: " + text()[-600:]]
        if case.name != "plain":
            asker.submit(ask, f"http://127.0.0.1:{port}/api/setup/status")
            if not until("job runs", 10):
                return ["the job did not run: " + text()[-600:]]
            time.sleep(0.2)
        first = int(Path(f"/proc/{child.pid}/task/{child.pid}/children").read_text().split()[0])
        began = time.monotonic()
        os.kill(first, case.sign)
        try:
            code: int | None = child.wait(GRACE_S)
        except subprocess.TimeoutExpired:
            code = None
        took = time.monotonic() - began
    finally:
        if child.poll() is None:
            child.kill()  # its process space goes with it
            child.wait()
        asker.shutdown()
    print(f"{case.name:11} {case.says}: {took:.1f} s, code {'137' if code is None else code}")
    wrong = []
    if code != case.code or not case.after <= took <= case.before:
        wrong.append(f"expected code {case.code} after {case.after} to {case.before} s")
    wrong += [f"the log misses: {line}" for line in case.lines if line not in text()]
    wrong += [f"the log says: {line}" for line in case.not_lines if line in text()]
    if case.sign == signal.SIGTERM and "Finished server process" not in text():
        wrong.append("the stop's own last line is missing")
    with sqlite3.connect(root / "data/state/crewhub.db") as conn:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            wrong.append("the database is damaged")
        kept = {row[0] for row in conn.execute("SELECT key FROM meta WHERE key LIKE 'proof-%'")}
    lost = {f"proof-{number}" for number in re.findall(r"stored (\d+)\n", text())} - kept
    if lost:
        wrong.append(f"{len(lost)} writes that were confirmed are not in the database")
    if len(kept) < case.kept:
        wrong.append(f"{len(kept)} writes kept, expected {case.kept}")
    return wrong


def ask(url: str) -> None:
    try:
        urllib.request.urlopen(url, timeout=20).read()  # noqa: S310 - our own server
    except OSError:
        pass  # the server stops during the question: that is the case


def main() -> int:
    parent = sys.argv[1] if len(sys.argv) > 1 else None
    work = Path(tempfile.mkdtemp(prefix="crewhub-stop.", dir=parent))
    try:
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda c: run(c, work / c.name), CASES))
    finally:
        shutil.rmtree(work)  # made by this run, above
    wrong = [f"{c.name}: {w}" for c, result in zip(CASES, results, strict=True) for w in result]
    print(*wrong, sep="\n")
    print("FAILED" if wrong else "OK")
    return bool(wrong)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve_with_a_job(sys.argv[2])
    else:
        sys.exit(main())
