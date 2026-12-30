"""CL-556 (in memory, a fake herdr): once the start road has made the lead's pane, EVERY herdr call for that start goes to the PANE ID; a name is used only where herdr offers nothing else (`agent start`, and the
notice to another agent, which is first resolved with `agent get` to a pane id and never sent to the pane being started); the lead being started never gets its own notice; and a refusal of `agent start` is kept,
judged and never swallowed unless it positively is a readiness refusal."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from test_lane_runner import TOML, Runner
from test_start_proof import Harness, load_crewhub


def pane_ids(calls: list[list[str]], verb: str) -> list[str]:
    return [c[2] for c in calls if c[:2] == ["agent", verb]]


@pytest.mark.usefixtures("private_home")  # CL-836: the lead's folder is the home, which must exist
def test_every_call_after_the_pane_exists_addresses_the_pane_id_and_a_seat_that_is_not_the_agent_gets_no_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(tmp_path / "a", monkeypatch, "boing")
    asked: list[str] = []
    real = h.status
    monkeypatch.setattr(
        h.cli, "herdr_agent_status", lambda s, who: asked.append(who) or real(s, who)
    )
    h.reply, h.key_moves = True, True
    word, detail, _ = h.start(lead_start=True)
    assert word == "ok", detail
    prompts = pane_ids(h.calls, "prompt")
    assert (
        prompts == ["w1:p1"] and asked and set(asked) == {"w1:p1"}
    )  # the proof line and every status read: the pane id, never `boing`
    assert not [c for c in h.calls if c[:2] == ["agent", "prompt"] and c[2] == "boing"]
    # what stands in that pane is another agent (a name that moved): nothing is typed
    other = Harness(tmp_path / "b", monkeypatch, "boing")
    real_entry = other.cli.herdr_agent_entry
    monkeypatch.setattr(
        other.cli,
        "herdr_agent_entry",
        lambda s, who, timeout=None: (
            {"name": "someone-else", "pane_id": who} if who == "w1:p1" else real_entry(s, who)
        ),
    )
    other.reply, other.key_moves = True, True
    word, detail, _ = other.start(lead_start=True)
    assert (
        word == "start_unproven"
        and "could not be confirmed as boing" in detail
        and pane_ids(other.calls, "prompt") == []
    )


def test_the_notice_goes_to_another_agent_by_the_pane_id_agent_get_resolved_and_never_to_the_pane_being_started_or_the_lead_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Runner(tmp_path / "a", monkeypatch)
    h.reply_from = 1
    word, _detail, facts, _line = h.run()
    assert word == "ok" and facts["pane"] == "w9:p6"
    assert [c for c in h.calls if c[:2] == ["agent", "get"]] == [
        ["agent", "get", "triage-lead"]
    ]  # the name form, once, to learn its pane
    assert [
        c[2] for c in h.calls if c[:2] == ["agent", "prompt"] and "claude-opus-5-5" in c[-1]
    ] == ["w3:p9"]  # then the prompt: its pane id
    # a name that resolves to the pane being started gets no call; an agent that is not there gets none either
    for number, resolved in enumerate(
        ({"result": {"agent": {"name": "triage-lead", "pane_id": "w9:p6"}}}, {})
    ):
        g = Runner(tmp_path / f"b{number}", monkeypatch)
        g.reply_from = 1
        base = g.herdr

        def herdr(
            session: str, args: list[str], timeout: float = 30.0, g=g, base=base, resolved=resolved
        ) -> Any:
            if args[:3] == ["agent", "get", "triage-lead"]:
                g.calls.append(args)
                return resolved
            return base(session, args, timeout)

        monkeypatch.setattr(g.cli, "herdr_call", herdr)
        word, _detail, _facts, _line = g.run()
        assert word == "ok" and not [
            c for c in g.calls if c[:2] == ["agent", "prompt"] and "claude-opus-5-5" in c[-1]
        ]
    # the lead itself in [notify.agents]: skipped, not even resolved
    h = Runner(
        tmp_path / "c",
        monkeypatch,
        toml=TOML + '[[notify.agents]]\nname = "cw-lead"\nsession = "s1"\n',
    )
    h.reply_from = 1
    word, _detail, _facts, _line = h.run()
    assert word == "ok"
    assert ["agent", "get", "cw-lead"] not in h.calls and not [
        c
        for c in h.calls
        if c[:2] == ["agent", "prompt"]
        and "claude-opus-5-5"
        in c[-1]  # the notice's text (the proof line to the lead's pane is not a notice)
        and c[2] in ("cw-lead", "w9:p6")
    ]
    assert ["agent", "get", "triage-lead"] in h.calls  # the other name still gets its notice


def refusal(cli: Any, code: str, text: str) -> Exception:
    return cli.Answer("no_herdr", "herdr refused: agent start", code=code, text=text)


@pytest.mark.usefixtures("private_home")  # CL-836: the lead's folder is the home, which must exist
def test_a_refusal_of_agent_start_is_kept_judged_and_never_swallowed_unless_it_is_a_readiness_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def start(
        label: str, code: str, text: str, list_down: bool = False, elsewhere: bool = False
    ) -> tuple[Harness, str, str]:
        h = Harness(tmp_path / label, monkeypatch, "boing")
        h.start_refusal = refusal(h.cli, code, text)
        h.trusts: list[str] = []  # type: ignore[misc]
        if list_down:
            listed = h.cli.herdr_agents

            def down(session: str, **_k: Any) -> list[dict[str, Any]]:
                if any(
                    c[:2] == ["agent", "start"] for c in h.calls
                ):  # the list works until herdr has refused the start
                    raise h.cli.HerdrDown
                return listed(session)

            monkeypatch.setattr(h.cli, "herdr_agents", down)
        elif elsewhere:
            h.agents.append(
                {"name": "boing", "pane_id": "w9:p1"}
            )  # the same name already stands in ANOTHER pane
        word, detail, _ = h.start(
            lead_start=True, trust_step=lambda s, p: h.trusts.append(p) or "answered"
        )
        return h, word, detail

    # a duplicate-name refusal, with a trust step: name_taken, herdr's words kept, the trust step never runs, nothing typed
    for label, code, text in (
        ("a", "agent_name_taken", "agent name boing is already taken"),
        ("b", "", "a duplicate name: boing already exists"),
    ):
        h, word, detail = start(label, code, text)
        assert (
            word == "name_taken"
            and "boing" in detail
            and h.trusts == []
            and pane_ids(h.calls, "prompt") == []
        ), label
    assert (
        "herdr: agent name boing is already taken"
        in start("c", "agent_name_taken", "agent name boing is already taken")[2]
    )
    # the same refusal while the agent list cannot be read afterwards: its words still decide
    h, word, _ = start("d", "", "name already in use", list_down=True)
    assert word == "name_taken" and h.trusts == []
    # a refusal that says nothing and cannot be judged (list lost, no code): the start STOPS, the trust step is not run
    h, word, detail = start("e", "", "", list_down=True)
    assert word == "no_herdr" and h.trusts == [] and pane_ids(h.calls, "prompt") == []
    h, word, _ = start("f", "something_else", "an unknown refusal")
    assert word == "no_herdr" and h.trusts == []
    # the name stands in another pane in herdr's list, whatever the refusal says (even a timeout): name_taken
    h, word, _ = start("g", "timeout", "", elsewhere=True)
    assert word == "name_taken" and h.trusts == []
    # ONLY a readiness refusal (herdr's `timeout` / `agent_not_ready`, or our own deadline for the call) goes on to the trust step
    for label, code in (("h", "timeout"), ("i", "agent_not_ready")):
        h, word, _ = start(label, code, "program not ready")
        assert h.trusts == ["w1:p1"], label
    # without a trust step: herdr's OWN `agent_not_ready` answer is `start_unproven` (it answered; CL-588), never `no_herdr`; herdr's `timeout`, our own deadline and any other refusal stop the start as they always did
    h = Harness(tmp_path / "j", monkeypatch, "boing")
    h.start_refusal = refusal(h.cli, "agent_not_ready", "")
    assert h.start(lead_start=True)[0] == "start_unproven"
    for label, code in (("k", "timeout"), ("l", "something_else")):
        h = Harness(tmp_path / label, monkeypatch, "boing")
        h.start_refusal = refusal(h.cli, code, "")
        assert h.start(lead_start=True)[0] == "no_herdr", label
    h = Harness(tmp_path / "m", monkeypatch, "boing")
    h.start_refusal = h.cli.Answer("no_herdr", "herdr did not answer", code="timeout", ours=True)
    assert h.start(lead_start=True)[0] == "no_herdr"


def test_herdr_keeps_what_it_said_when_it_refuses_the_code_as_a_plain_word_and_the_text_as_one_bounded_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = load_crewhub()
    body = json.dumps(
        {
            "id": "cli:agent:start",
            "error": {
                "code": "agent_not_ready",
                "message": "the agent\nwas not ready\x1b[31m in time " + "x" * 400,
            },
        }
    )
    assert (
        cli.herdr_refusal(body, "")[0] == "agent_not_ready"
        and "\n" not in cli.herdr_refusal(body)[1]
        and len(cli.herdr_refusal(body)[1]) == 300
        and "\x1b" not in cli.herdr_refusal(body)[1]
    )
    for odd in (
        "",
        "plain words",
        '{"error": 3}',
        '{"error": {"code": "Bad Code!", "message": 4}}',
        "[1]",
        None,
    ):
        code, text = cli.herdr_refusal(odd)
        assert code == "" and isinstance(text, str) and len(text) <= 300
    # the real call keeps it on the Answer
    done = subprocess.CompletedProcess(["herdr"], 1, "", body)
    monkeypatch.setattr(cli, "run_herdr", lambda argv, timeout, max_bytes=None: done)
    with pytest.raises(cli.Answer) as raised:
        cli.herdr_call("s", ["agent", "start", "x"])
    assert (
        raised.value.code == "agent_not_ready"
        and raised.value.word == "no_herdr"
        and "was not ready" in raised.value.text
    )

    # our own deadline running out is a `timeout`, nothing else is
    def slow(argv: list[str], timeout: float, max_bytes: int | None = None) -> Any:
        raise subprocess.TimeoutExpired("herdr", timeout)

    monkeypatch.setattr(cli, "run_herdr", slow)
    with pytest.raises(cli.Answer) as raised:
        cli.herdr_call("s", ["agent", "start", "x"])
    assert raised.value.code == "timeout"


def test_the_trust_steps_status_reads_go_to_the_pane_id_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Runner(tmp_path, monkeypatch, trusted=False)
    h.dialog_on_start = True
    h.reply_from = 1
    asked: list[str] = []
    real = h.status
    monkeypatch.setattr(
        h.cli, "herdr_agent_status", lambda s, who: asked.append(who) or real(s, who)
    )
    word, detail, _facts, _line = h.run()
    assert word == "ok" and h.keys() == ["Down", "Enter"], detail
    assert asked and set(asked) == {
        "w9:p6"
    }  # the state-change proof reads herdr's status by the pane id, never by `cw-lead`


def _notice_prompts(h: Runner) -> list[list[str]]:
    return [c for c in h.calls if c[:2] == ["agent", "prompt"] and "claude-opus-5-5" in c[-1]]


def _resolves_to_the_started_pane(h: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    base = h.herdr

    def herdr(session: str, args: list[str], timeout: float = 30.0) -> Any:
        if args[:3] == ["agent", "get", "triage-lead"]:
            h.calls.append(args)
            return {
                "result": {"agent": {"name": "triage-lead", "pane_id": "w9:p6"}}
            }  # the name now leads to the pane the start made
        return base(session, args, timeout)

    monkeypatch.setattr(h.cli, "herdr_call", herdr)


def test_a_start_that_fails_after_its_pane_exists_keeps_the_pane_and_the_refusal_text_and_no_notice_reaches_that_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # agent_blocked at the proof prompt: the Answer leaves `start_lead` through its except, which used to replace the facts with {}
    h = Runner(tmp_path / "a", monkeypatch)
    h.reply_from = 1
    _resolves_to_the_started_pane(h, monkeypatch)
    inner = h.cli.herdr_call

    def blocked(session: str, args: list[str], timeout: float = 30.0) -> Any:
        if args[:2] == ["agent", "prompt"] and "crewhub me --proof " in args[-1]:
            h.calls.append(args)
            raise h.cli.Answer(
                "no_herdr",
                "herdr refused: agent prompt (agent_blocked)",
                code="agent_blocked",
                text="the agent is waiting on a question",
            )
        return inner(session, args, timeout)

    monkeypatch.setattr(h.cli, "herdr_call", blocked)
    word, detail, facts, line = h.run()
    assert word == "no_herdr" and facts.get("pane") == "w9:p6"  # the pane survives the failure
    assert "the agent is waiting on a question" in detail  # and so does herdr's text
    assert ["agent", "get", "triage-lead"] in h.calls and _notice_prompts(
        h
    ) == []  # the notice name resolves to the started pane: no notice reaches it
    # something else raised after the pane was made (not an Answer): the runner's own except keeps the pane too
    g = Runner(tmp_path / "b", monkeypatch)
    _resolves_to_the_started_pane(g, monkeypatch)

    def explode(args: Any) -> Any:
        args.start_result.pane = "w9:p6"
        raise RuntimeError("boom")

    monkeypatch.setattr(g.cli, "agent_start", explode)
    word, detail, facts, _line = g.run()
    assert (
        word == "start_unproven"
        and "RuntimeError" in detail
        and facts.get("pane") == "w9:p6"
        and _notice_prompts(g) == []
    )
