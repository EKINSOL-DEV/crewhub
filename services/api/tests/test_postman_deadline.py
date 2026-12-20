"""CL-338: a timed-out delivery can finish late without changing the next call's output or arguments."""

import subprocess
import sys
import threading
from contextvars import Context, ContextVar
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "desktop" / "sidecar"))
import entry  # noqa: E402


def test_a_delivery_that_never_gets_an_answer_ends_within_the_deadline_and_the_next_one_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workers = []
    calls = []

    class Local:
        """One output buffer per simulated thread."""

        def __init__(self):
            output = ContextVar("output", default=None)
            self.get = output.get
            self.set = output.set

        buf = property(lambda self: self.get(), lambda self, value: self.set(value))

    class Delivery:
        """Run the abandoned worker while its successor is capturing output."""

        def __init__(self, *, target, name, daemon):
            self.work = target
            self.running = False
            assert daemon

        def start(self):
            self.running = True
            workers.append(self)
            if len(workers) > 1:
                self.finish()

        def join(self, timeout):
            assert timeout == (0.05 if self is workers[0] else 5)

        def is_alive(self):
            return self.running

        def finish(self):
            Context().run(self.work)
            self.running = False

    def main(argv):
        calls.append((list(argv), sys.argv[1:]))
        if "dm" in argv:
            print("late output of the abandoned call")
        else:
            workers[0].finish()
        print('{"results": []}')
        return 0

    monkeypatch.setattr(entry, "script_folder", lambda name: Path.cwd())
    monkeypatch.setattr(entry.runpy, "run_path", lambda *a, **k: {"main": main})
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected child"))
    monkeypatch.setattr(sys, "argv", ["the-sidecar", "serve"])
    monkeypatch.setattr(threading, "Thread", Delivery)
    monkeypatch.setattr(threading, "local", Local)
    entry.install_in_process_delivery()
    first = [sys.executable, "crewhub.py", "deliver", "next", "--reason", "dm", "--json"]
    second = [*first[:5], "lane", "--json", "--no-drain"]

    with pytest.raises(subprocess.TimeoutExpired) as expired:
        subprocess.run(first, capture_output=True, text=True, timeout=0.05, check=False)
    assert expired.value.timeout == 0.05 and workers[0].is_alive()
    said = capsys.readouterr().err
    assert said.count("did not finish within") == 1 and "the job goes on" in said

    done = subprocess.run(second, capture_output=True, text=True, timeout=5, check=False)
    assert done.returncode == 0 and done.stdout == '{"results": []}\n'
    assert not workers[0].is_alive()
    assert calls == [(second[2:], ["serve"]), (first[2:], ["serve"])]
    assert sys.argv == ["the-sidecar", "serve"]
    print("parent")
    assert capsys.readouterr().out == "parent\n"
