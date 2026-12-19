"""CL-286 piece A: where a NEW agent's pane is made (`split`, `tab`, `space`), a closed list, against a fake herdr_call that records the argv. Nothing real runs."""

from pathlib import Path
from typing import Any

import pytest

from test_start_proof import Harness


def home() -> str:
    """CL-638: the test's own private, empty HOME (conftest's `private_home`, CL-836: the tests that start a lead ask for it): the folder a lead start is made in. It is read here, when a test runs: never the
    real home of the machine that runs the suite."""
    return str(Path.home())


ANCHOR = {"name": "boss", "pane_id": "w3:p1", "workspace_id": "w3"}


def made(h: Harness) -> list[list[str]]:
    return [
        c
        for c in h.calls
        if c[:2] in (["pane", "split"], ["tab", "create"], ["workspace", "create"])
    ]


def person_start(h: Harness, where: str | None) -> tuple[str, str, dict]:
    h.agents = [ANCHOR]
    h.reply = h.key_moves = True
    return h.start(pane=None, where=where)  # the caller is `boss` (CREWHUB_ADMIN)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_three_places_make_exactly_these_herdr_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for where, argv in (
        (None, ["pane", "split", "--pane", "w3:p1", "--direction", "right", "--cwd", home()]),
        ("split", ["pane", "split", "--pane", "w3:p1", "--direction", "right", "--cwd", home()]),
        (
            "tab",
            [
                "tab",
                "create",
                "--workspace",
                "w3",
                "--cwd",
                home(),
                "--label",
                "boing",
                "--no-focus",
            ],
        ),
        ("space", ["workspace", "create", "--cwd", home(), "--label", "boing", "--no-focus"]),
    ):
        h = Harness(tmp_path / str(where), monkeypatch, "boing")
        word, detail, facts = person_start(h, where)
        assert word == "ok", (where, detail)
        assert made(h) == [argv] and facts["pane"] in (
            "w9:p5",
            "w9:p6",
        )  # the label is the agent id, nothing else is free
        (body,) = (
            h.lane_writes
        )  # kept in the lane (a later restart by host watch uses it) only when it is not the default
        assert ("where" in body) == (where in ("tab", "space")) and body.get(
            "where", where
        ) == where


def test_a_word_outside_the_list_is_refused_before_any_herdr_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for bad in ("window", "SPLIT", "tab;rm", "", "space --cwd /", "../x"):
        if bad == "":
            continue  # empty = absent = split
        h = Harness(tmp_path / f"b{abs(hash(bad))}", monkeypatch, "boing")
        h.agents = [ANCHOR]
        with pytest.raises(h.cli.CliError, match="--where is one of split, tab, space"):
            h.start(pane=None, where=bad)
        assert h.calls == []  # not even a typed variable


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_space_needs_no_anchor_but_split_and_tab_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alone = Harness(tmp_path / "a", monkeypatch, "boing")
    alone.reply = alone.key_moves = True
    assert alone.start(pane=None, where="space")[0] == "ok"  # a person with no pane of their own
    for where in ("split", "tab"):
        nobody = Harness(tmp_path / where, monkeypatch, "boing")
        with pytest.raises(nobody.cli.CliError, match="--where space"):
            nobody.start(pane=None, where=where)
    flag = Harness(tmp_path / "f", monkeypatch, "boing")
    flag.agents = [
        {"name": "boss", "pane_id": "--no-focus", "workspace_id": "w3"}
    ]  # an id from herdr's output that could be read as an option
    assert flag.start(pane=None, where="tab")[0] == "no_herdr"
    flag.agents = [{"name": "boss", "pane_id": "w3:p1", "workspace_id": "--label"}]
    assert flag.start(pane=None, where="tab")[0] == "no_herdr"
    assert not made(flag)
    with pytest.raises(flag.cli.CliError, match="hyphen"):
        flag.start(pane=None, where="space", session="-s")


@pytest.mark.usefixtures("private_home")  # CL-836: the lead's folder is the home, which must exist
def test_the_lead_start_road_takes_where_from_the_lane_and_refuses_another_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane = {"session": "s1", "kind": "claude", "model": "opus", "effort": "medium", "cwd": home()}
    for where, first in (("tab", "tab"), ("space", "workspace"), ("split", "pane"), (None, "pane")):
        h = Harness(tmp_path / str(where), monkeypatch, "boing")
        h.agents = [ANCHOR]
        h.reply = True
        monkeypatch.setattr(h.cli, "python_ok", lambda: True)
        word, pane = h.cli.start_lead(
            "boing", {**lane, **({"where": where} if where else {})}, proof=lambda: True
        )
        assert word == "ok" and made(h)[0][0] == first and pane in ("w9:p5", "w9:p6")
    bad = Harness(tmp_path / "bad", monkeypatch, "boing")
    monkeypatch.setattr(bad.cli, "python_ok", lambda: True)
    assert bad.cli.start_lead("boing", {**lane, "where": "window"}, proof=lambda: True) == (
        "no_lane",
        None,
    )
    assert bad.calls == []


def test_host_watch_never_starts_a_session_a_session_that_is_not_running_is_no_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(tmp_path, monkeypatch, "boing")
    # herdr answers, the session does not run: check_herdr(session) says no_herdr, check_herdr() says ok
    monkeypatch.setattr(h.cli, "check_herdr", lambda session=None: "no_herdr" if session else "ok")
    h.agents = [ANCHOR]
    word, detail, _ = h.start(pane=None, where="space", lead_start=True, proof=lambda: True)
    assert (
        word == "no_session"
        and "run this in your terminal:\n    crewhub setup --session s1" in detail
    )
    assert h.calls == []  # no `server`, no create, nothing typed
    monkeypatch.setattr(
        h.cli, "check_herdr", lambda session=None: "no_herdr"
    )  # herdr itself is down: the old word
    assert h.start(pane=None, lead_start=True, proof=lambda: True)[0] == "no_herdr"

    class OlderServer:
        host_id = "hs_x"
        posted: list[Any] = []

        def request(self, method: str, path: str, body: Any = None) -> Any:
            if method == "GET":
                return {"requests": [{"id": "ls_ABCDEF012345", "agent": "boing", "lane": {}}]}
            self.posted.append(body["answer"])
            if body["answer"] == "no_session":
                raise h.cli.CliError(
                    "unknown answer", 1, None, 422
                )  # an older server refuses a word it does not know
            return {}

    server = OlderServer()
    assert h.cli.watch_once(server, start=lambda *_a: ("no_session", None)) == 1
    assert server.posted == ["no_session", "no_herdr"]  # ONCE, the old word
