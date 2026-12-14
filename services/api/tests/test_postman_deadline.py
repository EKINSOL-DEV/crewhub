"""CL-338: the postman job's in-process `crewhub deliver next` (CL-335) has the deadline the child had. A fake API that accepts the connection and never answers ends the run within the deadline
(TimeoutExpired, which the job already treats as a failed run), the next delivery runs normally while the abandoned call is still stuck, and when the stuck call finally resumes it has parsed
ITS OWN arguments, never the other call's (the words go to `main(argv)` explicitly, not through the process-global sys.argv). In memory: a real socket on loopback, no child."""

import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "desktop" / "sidecar"))
import entry  # noqa: E402

FAKE_CREWHUB = """
import json, socket, sys

PORT = {port}
SEEN = {seen!r}


def main(argv):
    mine = list(argv if argv is not None else sys.argv[1:])  # the words THIS call was given (a main that is given none reads the global, as crewhub.main did)
    if "--reason" in mine and mine[mine.index("--reason") + 1] == "dm":
        conn = socket.create_connection(("127.0.0.1", PORT))  # no timeout on it: this waits for an API that never answers
        conn.sendall(b"GET /api/deliveries?due=1 HTTP/1.0\\r\\n\\r\\n")
        try:
            conn.recv(1)  # the API side closes with our request unread: a reset, which is the end of the wait
        except OSError:
            pass
        print("late output of the abandoned call")
    with open(SEEN, "a") as handle:  # what the call parsed when it got to look at its arguments, after the wait
        late = list(argv if argv is not None else sys.argv[1:])  # what it parses NOW, after the wait
        handle.write(json.dumps({{"given": mine, "parsed_late": late, "argv_global": sys.argv[1:]}}) + "\\n")
    print('{{"results": []}}')
    return 0
"""


def test_a_delivery_that_never_gets_an_answer_ends_within_the_deadline_and_the_next_one_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(5)
    held: list[socket.socket] = []
    threading.Thread(
        target=lambda: held.append(silent.accept()[0]), daemon=True
    ).start()  # accepts, then says nothing, ever
    seen = tmp_path / "seen.jsonl"
    (tmp_path / "crewhub.py").write_text(
        FAKE_CREWHUB.format(port=silent.getsockname()[1], seen=str(seen))
    )

    monkeypatch.setattr(entry, "is_the_deliver_helper", lambda args, kwargs: True)
    monkeypatch.setattr(entry, "script_folder", lambda name: tmp_path)
    monkeypatch.setattr(
        sys, "stdout", sys.stdout
    )  # restored by the fixture after install() replaces it
    monkeypatch.setattr(subprocess, "run", subprocess.run)
    monkeypatch.setattr(sys, "argv", ["the-sidecar", "serve"])
    entry.install_in_process_delivery()
    first = [sys.executable, "crewhub.py", "deliver", "next", "--reason", "dm", "--json"]
    second = [
        sys.executable,
        "crewhub.py",
        "deliver",
        "next",
        "--reason",
        "lane",
        "--json",
        "--no-drain",
    ]

    with pytest.raises(subprocess.TimeoutExpired):
        subprocess.run(
            first, capture_output=True, text=True, timeout=0.05, check=False
        )  # the job's own call, with its own timeout
    said = capsys.readouterr().err
    assert said.count("did not finish within") == 1 and "the job goes on" in said  # ONE honest line

    done = subprocess.run(
        second, capture_output=True, text=True, timeout=5, check=False
    )  # the next delivery, while the first is still stuck
    assert (
        done.returncode == 0 and done.stdout == '{"results": []}\n'
    )  # its capture holds ITS output only
    assert sys.argv == ["the-sidecar", "serve"]  # the process-global argv was never touched

    silent.close()
    for conn in held:
        conn.close()  # the abandoned call resumes NOW, after the second call started and finished
    for _ in range(100):
        if seen.exists() and len(seen.read_text().splitlines()) == 2:
            break
        time.sleep(0.01)
    rows = [json.loads(line) for line in seen.read_text().splitlines()]
    assert [r["given"] for r in rows] == [
        second[2:],
        first[2:],
    ]  # each call saw exactly its own words, the resumed one included
    assert all(r["argv_global"] == ["serve"] for r in rows)
