"""CL-259 step 5, piece B: host tasks of `crewhub host watch`, with a FAKE twg (twg is never started): the closed list, the fixed command line, the values, the place, the child's limits
and environment, and what leaves the machine (only the reduced shape)."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
try:
    import crewhub
except SystemExit:
    pytest.skip(
        "the CLI refuses to load from this checkout (a directory above it is writable by others)",
        allow_module_level=True,
    )

RAW = json.dumps(
    {
        "pullRequests": [
            {
                "id": 44,
                "title": "Fix the thing",
                "description": "SECRET BODY with ann@example.com",
                "author": {
                    "displayName": "Ann",
                    "emailAddress": "ann@example.com",
                    "accountId": "712020:abc",
                },
                "source": {"branch": {"name": "feature/x"}},
                "destination": {"branch": {"name": "main"}},
                "created_on": "2026-10-01T10:00:00.123456+02:00",
                "updated_on": 1790000000000,
                "state": "open",
                "reviewers": [{"email": "bob@example.com"}],
                "links": {
                    "html": {"href": "https://bitbucket.org/w/r/pull-requests/44"},
                    "self": {"href": "https://api.bitbucket.org/x"},
                },
            },
            {
                "id": "45",
                "title": "Second",
                "author": "Bob",
                "created": "not a date",
                "state": "WEIRD",
                "url": "https://bitbucket.org.evil.com/w/r/pull-requests/45",
            },
            {"title": "no id: skipped"},
        ]
    }
).encode()


class Child:
    """A fake process: a pipe for stdout, and a record of what was asked of it."""

    def __init__(
        self,
        data: bytes = b"",
        *,
        code: int = 0,
        hangs: bool = False,
        close: bool = True,
        unkillable: bool = False,
    ) -> None:
        self.unkillable = unkillable
        read, write = os.pipe()
        os.write(write, data)
        if close and not hangs:
            os.close(write)
        self._write = write if (hangs or not close) else None
        self.stdout = os.fdopen(read, "rb", buffering=0)
        self.code, self.hangs, self.returncode, self.events = code, hangs, None, []
        self.dies = threading.Event()  # a stuck child dies only when the test says so
        self.maker = (
            threading.current_thread()
        )  # the test's own thread: an unbounded wait there is a bug

    def poll(self) -> int | None:
        return (
            None
            if self.hangs
            and "terminate" not in self.events
            or self.returncode is None
            and self.hangs
            else self.returncode
        )

    def wait(self, timeout: float | None = None) -> int:
        if self.hangs and ("kill" not in self.events or self.unkillable):
            if timeout is not None:
                raise subprocess.TimeoutExpired("fake", timeout)
            # a wait with no limit is only right on the daemon reaper of a child left running: on the calling thread it would hang the
            # updater for good. The reaper's wait blocks, as a real one does, until the test lets the child die (bounded, so a test never hangs).
            if threading.current_thread() is self.maker:
                raise AssertionError(
                    "an unbounded wait on the calling thread: a stuck child would hang it for good"
                )
            if not self.dies.wait(timeout=5):
                raise AssertionError(
                    "the stuck child was never let die: the reaper's wait gave up after 5 s"
                )
            self.returncode = -9
            return self.returncode
        self.returncode = self.code if not self.hangs else -9
        return self.returncode

    def terminate(self) -> None:
        self.events.append("terminate")

    def kill(self) -> None:
        self.events.append("kill")
        if self._write is not None:
            os.close(self._write)
            self._write = None


def spawner(child: Child, seen: list[dict[str, Any]]) -> Any:
    def spawn(argv: list[str], **kwargs: Any) -> Child:
        seen.append({"argv": argv, **kwargs})
        return child

    return spawn


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_what_leaves_the_machine_is_only_the_nine_fields() -> None:
    reduced = crewhub.reduce_pull_requests(RAW)
    assert reduced is not None
    first, second = reduced["pullRequests"]  # the entry without an id is skipped
    assert first == {
        "id": 44, "title": "Fix the thing", "author": "Ann", "source": "feature/x", "target": "main",
        "created": "2026-10-01T08:00:00Z", "updated": "2026-09-21T14:13:20Z", "state": "OPEN", "url": "https://bitbucket.org/w/r/pull-requests/44",
    }  # fmt: skip
    assert (
        second == {"id": 45, "title": "Second", "author": "Bob"}
    )  # a date that does not parse, a state that is not one of four, a lookalike host: ABSENT, never null
    sent = json.dumps(reduced)
    for secret in (
        "SECRET BODY",
        "example.com",
        "712020",
        "reviewers",
        "description",
        "api.bitbucket.org",
    ):
        assert secret not in sent
    assert crewhub.reduce_pull_requests(b'{"values": []}') == {
        "pullRequests": []
    }  # an empty list is a valid answer
    assert (
        crewhub.reduce_pull_requests(b"not json") is None
        and crewhub.reduce_pull_requests(b'{"nothing": 1}') is None
    )


def test_the_url_is_the_servers_own_shape_so_the_server_never_refuses_the_answer() -> None:
    """The rule is a full match of the SERVER's pattern (host_tasks.URL_SHAPE): a url that does not match is absent and the pull request is still sent."""
    good = "https://bitbucket.org/w/r/pull-requests/1"
    assert (
        crewhub.bitbucket_url(good) == good
        and crewhub.bitbucket_url("https://bitbucket.org/" + "x" * 170) is not None
    )
    for bad in (
        "https://bitbucket.org/w/r/pull-requests/1?w=1", "https://bitbucket.org/w/r#diff", "https://bitbucket.org", "http://bitbucket.org/x",
        "https://bitbucket.org.evil.com/x", "https://evil.com/bitbucket.org", "https://u@bitbucket.org/x", "https://bitbucket.org:8443/x",
        "https://bitbucket.org@evil.com/x", "//bitbucket.org/x", "https://bitbucket.org/a b", "https://bitbucket.org/" + "x" * 171, "https://BITBUCKET.org/x",
        "https://bitbucket.org/x\n", None, 5,
    ):  # fmt: skip
        assert crewhub.bitbucket_url(bad) is None, bad
    queried = json.dumps(
        [
            {
                "id": 7,
                "title": "With a query",
                "url": "https://bitbucket.org/w/r/pull-requests/7?utm=1",
            }
        ]
    ).encode()
    assert crewhub.reduce_pull_requests(queried) == {
        "pullRequests": [{"id": 7, "title": "With a query"}]
    }  # the url is absent, the pull request is still there


def test_the_fixed_command_line_the_values_and_the_closed_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(crewhub, "find_twg", lambda: "/home/u/.local/bin/twg")

    def fake_run(argv: list[str], **kwargs: Any) -> tuple[str, bytes]:
        seen.append(argv)
        return "ok", RAW

    word, result = crewhub.run_twg_prs({"workspace": "my-ws", "repo": "my.repo_1"}, run=fake_run)
    assert word == "ok" and len(result["pullRequests"]) == 2
    assert seen == [
        [
            "/home/u/.local/bin/twg",
            "bitbucket",
            "-w",
            "my-ws",
            "-r",
            "my.repo_1",
            "prs",
            "query",
            "--state",
            "OPEN",
            "-o",
            "json",
        ]
    ]  # one argument each, no shell
    for bad in (
        {"workspace": "-x", "repo": "r"},
        {"workspace": "w", "repo": "a b"},
        {"workspace": "w", "repo": "r", "extra": "x"},
        {"workspace": "w"},
        {"workspace": "w", "repo": "r;ls"},
        "w r",
        None,
        {"workspace": 1, "repo": "r"},
    ):
        assert crewhub.run_twg_prs(bad, run=fake_run) == ("bad_values", None)
    assert len(seen) == 1  # nothing ran for a bad value
    assert crewhub.run_host_task("twg.bitbucket.other", {}) == (
        "unknown_task",
        None,
    ) and crewhub.run_host_task(None, {}) == ("unknown_task", None)
    assert list(
        crewhub.HOST_TASKS
    ) == [  # the closed list (CL-501 added the four gh reads, CL-521 the search, CL-529 the clone)
        "twg.bitbucket.prs",
        "git.gh.commits",
        "git.gh.prs",
        "git.gh.issues",
        "git.gh.rate",
        "git.gh.search",
        "git.clone",
    ]
    monkeypatch.setattr(crewhub, "find_twg", lambda: None)
    assert (
        crewhub.run_twg_prs({"workspace": "w", "repo": "r"}, run=fake_run) == ("no_twg", None)
        and len(seen) == 1
    )
    monkeypatch.setattr(crewhub, "find_twg", lambda: "/x/twg")
    assert crewhub.run_twg_prs(
        {"workspace": "w", "repo": "r"}, run=lambda argv, **k: ("ok", b"not json")
    ) == ("failed", None)


def test_twg_is_found_only_at_its_place_and_only_when_it_is_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    bin_dir.chmod(0o700)
    (tmp_path / ".local").chmod(0o700)
    tmp_path.chmod(0o700)
    try:
        crewhub.hostpath.check_ancestry(tmp_path)
    except crewhub.hostpath.Refused:
        pytest.skip("a directory above the temp folder is not the user's own here")
    assert crewhub.find_twg() is None  # missing
    twg = bin_dir / "twg"
    twg.write_text("#!/bin/sh\n")
    twg.chmod(0o755)
    assert crewhub.find_twg() == str(twg)
    twg.chmod(0o775)
    assert crewhub.find_twg() is None  # writable by group
    twg.chmod(0o755)
    bin_dir.chmod(0o777)
    assert crewhub.find_twg() is None  # in a folder others can write
    bin_dir.chmod(0o700)
    twg.unlink()
    (tmp_path / "elsewhere").write_text("#!/bin/sh\n")
    (tmp_path / "elsewhere").chmod(0o755)
    twg.symlink_to(tmp_path / "elsewhere")
    assert crewhub.find_twg() is None  # a link at the place is not the file


def test_the_child_has_a_minimal_environment_a_deadline_a_cap_and_is_stopped_by_its_own_pid() -> (
    None
):
    seen: list[dict[str, Any]] = []
    ok = crewhub.run_bounded(
        ["/x/twg"], spawn=spawner(Child(b"[]"), seen), wait_readable=lambda fd, t: True
    )
    assert ok == ("ok", b"[]")
    call = seen[0]
    assert (
        call["shell"] is False
        and call["cwd"] == "/"
        and call["stdin"] == subprocess.DEVNULL
        and call["stderr"] == subprocess.DEVNULL
    )  # stderr is never read
    assert (
        set(call["env"]) == {"HOME", "PATH", "LC_ALL"}
        and call["env"]["PATH"] == "/usr/bin:/bin"
        and "CREWHUB_AGENT" not in call["env"]
    )
    clock = Clock()
    slow = Child(hangs=True)

    def tick(fd: int, timeout: float) -> bool:
        clock.now += timeout
        return False

    assert crewhub.run_bounded(
        ["/x/twg"], spawn=spawner(slow, []), wait_readable=tick, clock=clock, timeout=20.0
    ) == ("timeout", b"")
    assert slow.events == [
        "terminate",
        "kill",
    ]  # asked to end, then killed, by its own Popen object
    big = Child(b"x" * 100, close=False)
    assert (
        crewhub.run_bounded(
            ["/x/twg"], spawn=spawner(big, []), wait_readable=lambda fd, t: True, cap=10
        )[0]
        == "too_big"
    )
    assert big.events[:1] == ["terminate"]
    assert crewhub.run_bounded(
        ["/x/twg"], spawn=spawner(Child(b"[]", code=3), []), wait_readable=lambda fd, t: True
    ) == ("failed", b"")  # a non-zero exit
    assert (
        crewhub.run_bounded(["/x/twg"], spawn=lambda *a, **k: (_ for _ in ()).throw(OSError("no")))[
            0
        ]
        == "failed"
    )
    assert crewhub.TWG_TIMEOUT_S == 20.0 and crewhub.TWG_MAX_BYTES == 256 * 1024


class FakeApi:
    host_id = "hs_AAAAAAAAAAAA"

    def __init__(self, tasks: Any, *, tasks_error: Exception | None = None) -> None:
        self.tasks, self.tasks_error, self.posts = tasks, tasks_error, []

    def request(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
        if method == "GET" and path.endswith("/tasks"):
            if self.tasks_error:
                raise self.tasks_error
            return {"tasks": self.tasks}
        if method == "GET":
            return {"requests": []}
        self.posts.append((path, body))
        return {}


def test_a_failing_task_never_stops_a_lead_start_nor_the_other_tasks() -> None:
    order: list[str] = []
    api = FakeApi(
        [
            {
                "id": "ht_AAAAAAAAAAAA",
                "task": "twg.bitbucket.prs",
                "values": {"workspace": "w", "repo": "r"},
            },
            {"id": "ht_BBBBBBBBBBBB", "task": "nope", "values": {}},
            {"id": "bad id", "task": "x", "values": {}},
            {
                "id": "ht_CCCCCCCCCCCC",
                "task": "twg.bitbucket.prs",
                "values": {"workspace": "w", "repo": "r"},
            },
        ]
    )

    def run(name: Any, values: Any) -> tuple[str, Any]:
        order.append(str(name))
        if values == {}:
            return crewhub.run_host_task(name, values)
        if len(order) == 3:
            raise RuntimeError("boom")
        return "ok", {"pullRequests": []}

    class Lead(FakeApi):
        def request(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
            if method == "GET" and path.endswith("/lead-starts"):
                order.append("lead-list")
                return {"requests": []}
            return super().request(method, path, body, timeout)

    lead = Lead(api.tasks)
    assert crewhub.watch_once(lead, tasks=lambda a: crewhub.answer_tasks(a, run)) == 0
    assert order[0] == "lead-list"  # the lead starts of the pass come first
    posts = {path.rsplit("/", 2)[-2]: body for path, body in lead.posts}
    assert posts["ht_AAAAAAAAAAAA"] == {"word": "ok", "version": 1, "result": {"pullRequests": []}}
    assert posts["ht_BBBBBBBBBBBB"] == {
        "word": "unknown_task",
        "version": 1,
    }  # no result without ok
    assert (
        "bad id" not in str(lead.posts) and len(lead.posts) == 2
    )  # the bad id is skipped; only the first three of the list are looked at in a pass, the fourth waits
    boom = FakeApi(
        [
            {
                "id": "ht_AAAAAAAAAAAA",
                "task": "twg.bitbucket.prs",
                "values": {"workspace": "w", "repo": "r"},
            }
        ]
    )
    assert crewhub.answer_tasks(boom, lambda n, v: (_ for _ in ()).throw(RuntimeError("boom"))) == 1
    assert boom.posts[0][1] == {
        "word": "failed",
        "version": 1,
    }  # a task that blows up is answered failed
    for status in (
        403,
        404,
    ):  # an older server, or one that does not open it: no tasks, and the pass goes on
        assert (
            crewhub.watch_once(
                FakeApi([], tasks_error=crewhub.CliError("no", 1, None, status)),
                tasks=crewhub.answer_tasks,
            )
            == 0
        )
    with pytest.raises(crewhub.CliError):  # a key that is not accepted ends the watcher, as before
        crewhub.watch_once(
            FakeApi([], tasks_error=crewhub.CliError("no", 3, None, 401)),
            tasks=crewhub.answer_tasks,
        )


def test_the_report_says_whether_twg_is_there_without_starting_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        crewhub, "_probe", lambda *_a, **_k: None
    )  # the report asks the programs for their versions: no real tool is started
    monkeypatch.setattr(crewhub, "find_twg", lambda: "/x/twg")
    assert crewhub.build_host_report([], "mac", 1)["twg"] == {"installed": True}
    monkeypatch.setattr(crewhub, "find_twg", lambda: None)
    assert crewhub.build_host_report([], "mac", 1)["twg"] == {"installed": False}


def test_a_malformed_tasks_answer_or_a_parser_failure_never_ends_the_watch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """F3: not an object, no list, a TypeError or a RecursionError while the answer is handled: no tasks, one line without content, the pass goes on."""
    for bad in ([], "x", {"tasks": "x"}, {"tasks": {"a": 1}}, None):
        api = FakeApi(bad)
        api.request = lambda method, path, body=None, timeout=30.0, bad=bad: (
            {"requests": []} if path.endswith("/lead-starts") else bad
        )  # type: ignore[method-assign]
        assert crewhub.watch_once(api, tasks=crewhub.answer_tasks) == 0
    for failure in (TypeError("x"), RecursionError("deep")):

        def tasks(api: Any, failure: Exception = failure) -> int:
            raise failure

        assert crewhub.watch_once(FakeApi([]), tasks=tasks) == 0
    err = capsys.readouterr().err
    assert "not a list" in err and "RecursionError" in err and "SECRET" not in err
    with pytest.raises(crewhub.CliError):  # a key that is not accepted still ends it
        crewhub.watch_once(
            FakeApi([]),
            tasks=lambda api: (_ for _ in ()).throw(crewhub.CliError("no", 3, None, 401)),
        )


def test_the_reduced_answer_stays_inside_the_servers_limits() -> None:
    """F8: an id must be below 2**53, and the WHOLE answer body (word, version, result) stays under 60 KB (the server takes 64)."""
    items = [{"id": 2**53, "title": "too big an id"}, {"id": 2**53 - 1, "title": "the largest"}]
    kept = crewhub.reduce_pull_requests(json.dumps(items).encode())
    assert kept is not None and [p["id"] for p in kept["pullRequests"]] == [2**53 - 1]
    wide = [
        {
            "id": n,
            "title": "t" * 300,
            "author": "a" * 200,
            "source": "s" * 200,
            "target": "g" * 200,
            "url": "https://bitbucket.org/" + "x" * 150,
        }
        for n in range(1, 120)
    ]
    reduced = crewhub.reduce_pull_requests(json.dumps(wide).encode())
    assert reduced is not None
    body = json.dumps({"word": "ok", "version": 1, "result": reduced}).encode()
    assert (
        len(reduced["pullRequests"]) <= 50
        and len(body) <= crewhub.TASK_BODY_BUDGET < crewhub.TASK_BODY_MAX_BYTES
    )


def test_a_child_that_cannot_be_killed_is_left_and_the_read_never_passes_the_room_that_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F9: the wait after kill is bounded: the answer is `timeout` and the pipe is closed. And at most cap + 1 bytes are ever read."""
    stuck = Child(hangs=True, unkillable=True)
    before = set(threading.enumerate())
    reapers: list[threading.Thread] = []
    try:
        assert crewhub.run_bounded(
            ["/x/twg"],
            spawn=spawner(stuck, []),
            wait_readable=lambda fd, t: False,
            clock=Clock(),
            timeout=0.0,
        ) == ("timeout", b"")
        assert stuck.events == ["terminate", "kill"] and stuck.stdout.closed
        reapers = [t for t in threading.enumerate() if t not in before]
        assert (
            len(reapers) == 1 and reapers[0].daemon and stuck.returncode is None
        )  # left to a reaper, not waited for
    finally:  # the child dies at last, whatever was asserted: the reaper collects it and ends (no thread is left to the next test)
        stuck.dies.set()
        for reaper in reapers:
            reaper.join(timeout=5)
    assert not any(reaper.is_alive() for reaper in reapers) and stuck.returncode == -9
    asked: list[int] = []
    real = os.read

    def spy(fd: int, size: int) -> bytes:
        asked.append(size)
        return real(fd, size)

    monkeypatch.setattr(os, "read", spy)
    assert (
        crewhub.run_bounded(
            ["/x/twg"],
            spawn=spawner(Child(b"x" * 100, close=False), []),
            wait_readable=lambda fd, t: True,
            cap=10,
        )[0]
        == "too_big"
    )
    assert (
        sum(asked) == 11 and max(asked) <= 11
    )  # cap + 1, in one read: never a whole 64 KiB chunk past the cap


def test_a_key_that_is_not_accepted_on_the_answer_ends_the_watch_and_other_failures_go_on() -> None:
    task = {"task": "twg.bitbucket.prs", "values": {"workspace": "w", "repo": "r"}}
    tasks = [{"id": "ht_AAAAAAAAAAAA", **task}, {"id": "ht_BBBBBBBBBBBB", **task}]

    def run(name: Any, values: Any) -> tuple[str, Any]:
        return "ok", {"pullRequests": []}

    class Refusing(FakeApi):
        def __init__(self, error: crewhub.CliError) -> None:
            super().__init__(tasks)
            self.error = error

        def request(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
            if method == "POST":
                raise self.error
            return super().request(method, path, body, timeout)

    for error in (
        crewhub.CliError("no", 3, None, 401),
        crewhub.CliError("no", 3, None, 403),
    ):  # EXIT_AUTH, or a 401
        with pytest.raises(crewhub.CliError):
            crewhub.answer_tasks(Refusing(error), run)
        with pytest.raises(crewhub.CliError):  # and through the pass: it ends host watch
            crewhub.watch_once(Refusing(error), tasks=lambda api: crewhub.answer_tasks(api, run))
    other = Refusing(
        crewhub.CliError("boom", 1, None, 500)
    )  # any other failure: not answered, and the next task is still tried
    assert crewhub.answer_tasks(other, run) == 0


def test_a_401_is_an_auth_error_whatever_its_body_does_and_a_normal_error_body_is_unchanged() -> (
    None
):
    nested = b"[" * 200_000 + b"]" * 200_000  # json.loads raises RecursionError on it
    got = crewhub.Api._raise(401, nested)
    assert (
        got.code == crewhub.EXIT_AUTH
        and got.status == 401
        and str(got) == "error: HTTP 401"
        and got.detail is None
    )
    assert (
        crewhub.Api._raise(500, nested).code == crewhub.EXIT_ERROR
    )  # no body, no auth: nothing hidden either way
    normal = json.dumps(
        {"error": {"code": "conflict", "message": "stale", "detail": {"a": 1}}}
    ).encode()
    got = crewhub.Api._raise(409, normal)
    assert (str(got), got.code, got.detail, got.status) == (
        "conflict: stale",
        crewhub.EXIT_ERROR,
        {"a": 1},
        409,
    )
    assert (
        crewhub.Api._raise(401, normal).code == crewhub.EXIT_AUTH
        and crewhub.Api._raise(
            403, json.dumps({"error": {"code": "invalid_api_key", "message": "m"}}).encode()
        ).code
        == crewhub.EXIT_AUTH
    )
