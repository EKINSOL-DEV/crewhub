"""CL-759: an `Answer` never ends a command as a traceback. `project archive --message` with a missing admin key says `no_key` in one line with this road's
exit code; a net in `_dispatch` says any Answer a handler lets escape as its word and its one line; a command that catches its answers itself is unchanged.
Threat model: an honest mistake (a handler that forgets to catch). In memory: the parser and `_dispatch` run as for a person, every request is a fake; no
key, no socket, nothing started."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


@pytest.fixture(scope="module")
def crewhub() -> Any:
    path = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    spec = importlib.util.spec_from_file_location("crewhub_cli_answer_net", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def no_admin_key(crewhub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The admin key road as it ends when the key file is missing: the request raises the client's missing-key error (no answer from a server)."""
    monkeypatch.delenv("CREWHUB_LOGIN", raising=False)
    monkeypatch.setenv("CREWHUB_AGENT", "crewhub-lead")

    def missing(_self: Any, *_a: Any, **_k: Any) -> Any:
        raise crewhub.CliError("the admin key file is missing", crewhub.EXIT_AUTH)

    monkeypatch.setattr(crewhub.AdminApi, "request", missing)


@pytest.mark.parametrize("json_flag", [False, True], ids=["text", "json"])
def test_project_archive_with_a_missing_admin_key_says_no_key(
    crewhub: Any, no_admin_key: None, capsys: pytest.CaptureFixture[str], json_flag: bool
) -> None:
    """The ticket's case: `no_key`, one line, exit EXIT_AUTH (the code every admin command gives `no_key`, and a missing key on the plain road), no traceback."""
    code = crewhub.main(
        ["project", "archive", "demo", "--message", "m1", *(["--json"] if json_flag else [])]
    )
    out, err = capsys.readouterr()
    assert code == crewhub.EXIT_AUTH == crewhub.ANSWER_EXIT["no_key"]
    assert "Traceback" not in out + err
    if json_flag:
        said = json.loads(out)
        assert said["answer"] == "no_key" and said["project"] == "demo" and said["detail"]
    else:
        assert out == "no_key\n"
        assert err.startswith("crewhub: ") and len(err.strip().splitlines()) == 1


def test_a_command_that_catches_its_answer_is_unchanged(
    crewhub: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`agent remove` catches its answers itself (`say_answer`): its word, its sentence and its exit code are exactly what they were."""

    def refused(_args: Any) -> Any:
        raise crewhub.Answer("not_your_team", "the server said no")

    monkeypatch.setattr(crewhub, "agent_remove", refused)
    code = crewhub.main(["agent", "remove", "somebody"])
    out, err = capsys.readouterr()
    assert (code, out, err) == (
        crewhub.EXIT_AUTH,
        "not_your_team\n",
        "crewhub: the server said no\n",
    )
    code = crewhub.main(["agent", "remove", "somebody", "--json"])
    out, _err = capsys.readouterr()
    assert code == crewhub.EXIT_AUTH
    assert json.loads(out) == {
        "answer": "not_your_team",
        "detail": "the server said no",
        "agent": "somebody",
    }


@pytest.mark.parametrize(
    ("word", "code_name"),
    [("no_key", "EXIT_AUTH"), ("no_herdr", "EXIT_ERROR"), ("stale", "EXIT_ERROR")],
    ids=["a-word-with-its-own-code", "no-herdr", "a-word-without-one"],
)
def test_the_net_says_an_escaped_answer_as_its_word_and_line(
    crewhub: Any, capsys: pytest.CaptureFixture[str], word: str, code_name: str
) -> None:
    """An invented handler that lets an Answer escape: `_dispatch` says its word (stdout) and its one line (stderr), with its word's exit code."""

    def careless(_api: Any, _args: Any) -> int:
        raise crewhub.Answer(word, "what went wrong, in one line")

    code = crewhub._dispatch(SimpleNamespace(run=careless, offline=True, json=False))
    out, err = capsys.readouterr()
    assert (code, out, err) == (
        getattr(crewhub, code_name),
        word + "\n",
        "crewhub: what went wrong, in one line\n",
    )
    code = crewhub._dispatch(SimpleNamespace(run=careless, offline=True, json=True))
    out, _err = capsys.readouterr()
    assert code == getattr(crewhub, code_name)
    assert json.loads(out) == {"answer": word, "detail": "what went wrong, in one line"}


def test_the_net_leaves_a_cli_error_as_it_was(
    crewhub: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(_api: Any, _args: Any) -> int:
        raise crewhub.CliError("a plain refusal", crewhub.EXIT_USAGE)

    assert (
        crewhub._dispatch(SimpleNamespace(run=failing, offline=True, json=False))
        == crewhub.EXIT_USAGE
    )
    assert capsys.readouterr() == ("", "crewhub: a plain refusal\n")


def test_a_write_refused_because_the_roles_cannot_be_read_is_sent_once(
    crewhub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server answered, so the command line says its sentence and does not try again (CL-853)."""
    said = (
        "The roles of this project cannot be read, so nothing was saved. Tell an admin of crewhub."
    )
    url, sent = "/api/tickets/X-1/comments", []

    class Answer:
        status = 503

        def read(self, _: int) -> bytes:
            return json.dumps({"error": {"code": "roles_unreadable", "message": said}}).encode()

    class Line:
        def request(self, method: str, path: str, **_: Any) -> None:
            sent.append((method, path))

        def getresponse(self) -> Answer:
            return Answer()

        def close(self) -> None: ...

    monkeypatch.setattr(crewhub, "api_connection", lambda _: Line())
    monkeypatch.setattr(crewhub, "_sleep", lambda _: pytest.fail("it waits to try again"))
    with pytest.raises(crewhub.CliError, match="Tell an admin of crewhub") as told:
        crewhub.Api("worker", bearer=None).request("POST", url, {})
    assert (told.value.status, sent) == (503, [("POST", url)])


@pytest.mark.parametrize(
    ("asked", "back", "said"), [(90, 30, True), (7, 7, False), (90, None, False)]
)
def test_the_write_boundary_list_says_when_it_looks_back_less_than_asked(
    crewhub: Any, capsys: pytest.CaptureFixture[str], asked: int, back: int | None, said: bool
) -> None:
    answer = {"mode": "log", "rows": []} | ({} if back is None else {"days": back})
    api = SimpleNamespace(request=lambda *_: answer)
    assert crewhub.cmd_write_boundary(api, SimpleNamespace(days=asked, json=False)) == 0
    sentence = "This looks back 30 days, not 90: older lines are removed from this record."
    assert (sentence in capsys.readouterr().out.splitlines()) is said


@pytest.mark.parametrize(
    ("mode", "first"),
    [
        (
            "off",
            "The write boundary is off: it checks, refuses and records nothing now."
            " Lines below are from before it was turned off.",
        ),
        (
            "log",
            "The write boundary only records: it refuses nothing now."
            " Lines below are writes that it would refuse if it were on.",
        ),
        (
            "on",
            "The write boundary is on: it refuses a write that an agent may not do there."
            " Lines below from before it was turned on were only recorded.",
        ),
        ("later", "mode later  (what it does is not known here)"),
    ],
)
def test_the_write_boundary_list_says_what_its_mode_does_and_when_it_could_not_be_read(
    crewhub: Any, capsys: pytest.CaptureFixture[str], mode: str, first: str
) -> None:
    for failed in (False, True):
        answer = {"mode": mode, "rows": [], "readFailed": failed}
        api = SimpleNamespace(request=lambda *_, answer=answer: answer)
        assert crewhub.cmd_write_boundary(api, SimpleNamespace(days=7, json=False)) == 0
        said = capsys.readouterr().out.splitlines()
        assert said[0] == first
        assert ("nothing recorded in this period" in said) is not failed
        unread = "The record could not be read, so this list may miss lines."
        assert (unread in said) is failed
