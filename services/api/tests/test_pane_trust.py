"""CL-532 slice E (in memory: fake clock, fake herdr, no process): the closed `trust` item. The page never builds the trust sequence from separate keys; the host runs the lane runner's MERGED `answer_trust`
behind the same guard as every press (a budget, the server's lease check, the identity proof, a FINAL check right before each call, the call bounded to what is left). A read says `hint: trust` only for the
real dialog AND herdr's `blocked`; a slow status() right before Enter never presses; a cancelled view presses nothing more; the server's JSON and the host's parser meet for the item and its answer."""

import json
from typing import Any

from crewhub_loops.auth.service import SESSION_COOKIE
from test_lane_runner import NO, REAL_DIALOG, SEL_NO, SEL_YES, YES
from test_pane_channel import (  # noqa: F401 (the fixture is used by name)
    KEY_A,
    OPEN,
    PID,
    SESSION,
    SendApi,
    SendWorld,
    World,
    app,
    fake_host,
    send_item,
    world,
)

BEFORE = REAL_DIALOG.format(no=SEL_NO, yes=YES)  # `No, exit` selected first
AFTER = REAL_DIALOG.format(no=NO, yes=SEL_YES)  # one Down: the arrow moved
SECRET = "Secret-screen-text-4711"


class TrustWorld(SendWorld):
    """SendWorld + a pane that shows claude's trust dialog: a Down moves the arrow (unless `moves` is False), every press is recorded, and
    herdr's status of the agent is what the test says."""

    def __init__(self, cli: Any) -> None:
        super().__init__(cli)
        self.status, self.moves, self.screen = "blocked", True, BEFORE
        self.entry_delays: list[
            float
        ] = []  # the clock cost of the n-th identity proof's `agent list` call
        self.entries = 0
        self.status_delays: list[float] = []  # the clock cost of the n-th status read
        self.statuses: list[float] = []  # the timeout each status read was given
        self.keys: list[str] = []

    def entry(self, session: str, agent: str) -> dict[str, Any]:
        self.now[0] += (
            self.entry_delays[self.entries] if self.entries < len(self.entry_delays) else 0.0
        )
        self.entries += 1
        self.log.append(("identity", None))
        return {"pane_id": "w1:p1", "agent_status": self.status}

    def status_of(self, session: str, agent: str, timeout: float) -> str:
        self.now[0] += (
            self.status_delays[len(self.statuses)]
            if len(self.statuses) < len(self.status_delays)
            else 0.0
        )
        self.statuses.append(round(timeout, 2))
        return self.status

    def visible(self, session: str, pane: str, timeout: float = 3.0) -> list[str]:
        self.log.append(("read", round(timeout, 2)))
        return self.screen.splitlines()

    def call(self, session: str, args: list[str], timeout: float = 30.0) -> None:
        super().call(session, args, timeout)
        key = args[3]
        self.keys.append(key)
        if key == "Down" and self.moves:
            self.screen = AFTER

    def trust(self, item: dict[str, Any]) -> str:
        return str(
            self.cli.run_pane_trust(
                self.api, item, self.entry, 0.0, lambda: self.now[0], None, lambda s, p, a, k: dict(PID), self.call, self.visible, lambda s: None, self.status_of
            )
        )  # fmt: skip


def test_a_slow_status_right_before_enter_never_presses_enter_and_with_budget_left_the_sequence_completes() -> (
    None
):
    cli = fake_host()
    # budget left: ONE Down, the arrow moved, Enter on the verified line, answered; every status read got min(3 s, what is left)
    w = TrustWorld(cli)
    assert w.trust(send_item("trust", "", ageMs=4000)) == "answered" and w.keys == ["Down", "Enter"]
    assert w.posted[-1]["word"] == "answered" and w.posted[-1]["lines"] == []
    assert (
        w.statuses == [3.0, 3.0] and w.entries == 6
    )  # two status reads (before the Down, before Enter), the timeout the guard left reached the fake
    calls = w.entries
    # the lease check answers ok at 9.5 s of the item's 10 s; the status read right before Enter then takes 2 s: Enter is NOT sent, the answer is folder_untrusted
    w = TrustWorld(cli)
    w.status_delays = [0.0, 2.0]
    assert w.trust(send_item("trust", "", ageMs=9500)) == "folder_untrusted"
    assert w.keys == [
        "Down"
    ]  # NOT Enter, and not Escape either: a spent budget presses nothing more
    assert w.posted[-1]["word"] == "folder_untrusted"
    assert w.statuses == [
        0.5,
        0.5,
    ]  # the call was bounded to what was left (0.5 s), never herdr's own 5 s default
    # the same when it is the identity proof inside that status read that is slow, and when it is Enter's OWN guard whose identity proof is slow
    for slow in (calls - 2, calls - 1):
        w = TrustWorld(cli)
        w.entry_delays = [0.0] * slow + [2.0]
        assert w.trust(send_item("trust", "", ageMs=9500)) == "folder_untrusted" and w.keys == [
            "Down"
        ]


def test_a_cancelled_view_or_a_failed_proof_presses_nothing_more_or_only_the_helpers_own_escape() -> (
    None
):
    cli = fake_host()
    item = send_item("trust", "", ageMs=0)
    # it ends at the first check of the Down's own guard (4 checks belong to the read and the status before it): the Down is not pressed
    w = TrustWorld(cli)
    w.check_words = ["ok"] * 4 + ["ended"]
    assert w.trust(item) == "folder_untrusted" and w.keys == []
    # it ends at the FINAL check right before Enter (the 12th): Enter is not pressed
    w = TrustWorld(cli)
    w.check_words = ["ok"] * 11 + ["ended"]
    assert w.trust(item) == "folder_untrusted" and w.keys == ["Down"]
    # the view ends after the Down was pressed (the 7th lease check is the re-read's): nothing more, not even Escape
    w = TrustWorld(cli)
    w.check_words = ["ok"] * 6 + ["ended"]
    assert w.trust(item) == "folder_untrusted" and w.keys == ["Down"]
    # the view ended before anything: nothing pressed at all
    w = TrustWorld(cli)
    w.check_words = ["ended"]
    assert w.trust(item) == "folder_untrusted" and w.keys == []
    # a refusal by the dialog proof itself: the arrow did not move, so the helper's own Escape (through the guard) ends it
    w = TrustWorld(cli)
    w.moves = False
    assert w.trust(item) == "folder_untrusted" and w.keys == ["Down", "esc"]
    # another process in the pane: the end word, nothing pressed
    w = TrustWorld(cli)
    word = cli.run_pane_trust(
        w.api,
        item,
        w.entry,
        0.0,
        lambda: w.now[0],
        None,
        lambda *a: None,
        w.call,
        w.visible,
        lambda s: None,
        w.status_of,
    )
    assert word == "not_agent" and w.keys == []


def test_a_paste_of_the_dialogs_text_without_herdrs_blocked_gives_no_hint_and_no_answer() -> None:
    cli = fake_host()
    w = TrustWorld(cli)
    w.status = "idle"  # the text is on the screen (a paste into the input box) but herdr does not say `blocked`
    item = {**send_item("read", ""), "kind": "read", "ttlMs": 5000, "key": None, "text": None}
    assert cli.trust_hint(item, w.screen.splitlines(), w.entry) == "none"
    assert (
        cli.run_pane_read(
            w.api,
            item,
            w.visible,
            w.entry,
            0.0,
            lambda: w.now[0],
            None,
            lambda s, p, a, k: dict(PID),
        )
        == "ok"
    )
    assert w.posted[-1]["hint"] == "none"
    assert (
        w.trust(send_item("trust", "")) in ("not_shown", "folder_untrusted") and w.keys == []
    )  # not even a Down
    w.status = "blocked"  # the real thing: blocked AND the real dialog -> a hint; blocked with some other text -> none
    assert cli.trust_hint(item, w.screen.splitlines(), w.entry) == "trust"
    assert cli.trust_hint(item, ["Yes, I trust this folder", "No, exit"], w.entry) == "none"
    assert cli.trust_hint({**item, "program": "codex"}, w.screen.splitlines(), w.entry) == "none"


def test_a_plain_key_or_line_never_answers_the_trust_dialog_on_either_end() -> None:
    cli = fake_host()
    # host: Down, Enter, Escape and a text line each read the screen right before the press and are refused (`use_trust`) while the dialog shows: nothing pressed
    for kind, value in (("key", "Down"), ("key", "Enter"), ("key", "Escape"), ("text", "y")):
        w = TrustWorld(cli)
        word = cli.run_pane_send(
            w.api,
            send_item(kind, value),
            w.entry,
            0.0,
            lambda w=w: w.now[0],
            None,
            lambda s, p, a, k: dict(PID),
            w.call,
            w.visible,
        )
        assert word == "use_trust" and w.keys == [] and w.posted[-1]["word"] == "use_trust", (
            kind,
            value,
        )
    w = TrustWorld(cli)  # a pane that shows no dialog: the same key is pressed
    w.screen = "$ ls"
    assert cli.run_pane_send(
        w.api,
        send_item("key", "Down"),
        w.entry,
        0.0,
        lambda: w.now[0],
        None,
        lambda s, p, a, k: dict(PID),
        w.call,
        w.visible,
    ) == "sent" and w.keys == ["Down"]
    # a dialog that cannot be recognised for lack of the lane runner is refused too (fail closed)
    w = TrustWorld(cli)
    real, cli.lane_module = (
        cli.lane_module,
        lambda: (_ for _ in ()).throw(cli.CliError("crewhub_lane.py is missing", 3)),
    )
    try:
        assert (
            cli.run_pane_send(
                w.api,
                send_item("key", "Down"),
                w.entry,
                0.0,
                lambda: w.now[0],
                None,
                lambda s, p, a, k: dict(PID),
                w.call,
                w.visible,
            )
            == "refused"
            and w.keys == []
        )
    finally:
        cli.lane_module = real


def test_contract_the_trust_item_and_its_answers_cross_the_wire_unchanged(world: World) -> None:  # noqa: F811
    """Server -> host: the real poll JSON of a `trust` item into the host's parser and runner. Host -> server: the host's real answers (a read with `hint`, `answered`, `folder_untrusted`) into the server's model and channel.
    The server queues a trust only for a view with input on whose last read said `trust`. A renamed key (`hint`, `word`) fails here."""
    cli = fake_host()
    w = world
    lease = w.owner(OPEN).json()["lease"]
    base = f"{OPEN}/{lease}"
    api = SendApi(w)
    tw = TrustWorld(cli)

    def post(path: str, body: Any = None) -> Any:
        w.client.cookies.clear()
        w.client.cookies.set(SESSION_COOKIE, SESSION)
        return w.client.post(f"{base}/{path}", json=body or {}, headers={"origin": w.origin})

    def read_once() -> Any:
        post("heartbeat")  # the page is visible: the lease (20 s) is renewed
        w.clock.now += 2
        post("read")
        cli.pane_poll_once(
            api,
            None,
            lambda a, i, **k: cli.run_pane_read(
                a,
                i,
                tw.visible,
                tw.entry,
                k["received"],
                lambda: k["received"],
                None,
                lambda s, p, a2, kd: dict(PID),
            ),
        )
        w.clock.now += 2
        return post("read").json()["snapshot"]

    tw.status = "idle"  # the dialog's text is there, herdr does not say blocked: no hint
    assert read_once()["hint"] == "none"
    assert post("input").status_code == 204
    assert post("trust").status_code == 409  # no hint: the server queues nothing (`no_dialog`)
    tw.status = "blocked"
    snap = read_once()
    assert snap["hint"] == "trust" and snap["lines"][0] == "Accessing workspace:"
    # the server refuses a plain key or line for a view whose last read said `trust`: nothing is queued, nothing is logged as a key
    assert (
        post("key", {"key": "Down"}).status_code == 409
        and post("text", {"text": "y"}).status_code == 409
    )
    chan = w.client.app.state.chl.services["pane_channel"]  # type: ignore[attr-defined]
    assert (
        all(x.send is None for x in chan.leases.values())
        and w.db.query("SELECT 1 FROM audit_entries WHERE action = 'terminal.key'") == []
    )
    # the page asks: ONE closed item, no key in it
    w.clock.now += 2
    assert post("trust").status_code == 204
    [item] = w.poll(w.a, KEY_A)["items"]  # the route's own JSON
    assert (
        item["kind"] == "trust"
        and item["key"] is None
        and item["text"] is None
        and item["ttlMs"] == 10000
        and item["instance"] == PID
    )
    assert cli.pane_item_ok(item, w.a) is True, item
    assert post("trust").status_code == 409  # one send at a time (`send_busy`)
    word = cli.run_pane_trust(
        api,
        item,
        tw.entry,
        0.0,
        lambda: 0.0,
        None,
        lambda *x: dict(PID),
        tw.call,
        tw.visible,
        lambda s: None,
        tw.status_of,
    )
    assert word == "answered" and tw.keys == ["Down", "Enter"]
    assert (
        post("trust").status_code == 409
    )  # answered: a second click needs a new read that shows the dialog again
    # a trust that is not answered crosses the wire too (the arrow did not move: Down, then Escape)
    tw.screen, tw.moves, tw.keys = BEFORE, False, []
    read_once()
    w.clock.now += 2
    assert post("trust").status_code == 204
    [item] = w.poll(w.a, KEY_A)["items"]
    assert (
        cli.run_pane_trust(
            api,
            item,
            tw.entry,
            0.0,
            lambda: 0.0,
            None,
            lambda *x: dict(PID),
            tw.call,
            tw.visible,
            lambda s: None,
            tw.status_of,
        )
        == "folder_untrusted"
    )
    assert tw.keys == ["Down", "esc"]
    # the server did not know (the last read said `none`) but the host sees the dialog right before the press: refused with `use_trust`, nothing pressed, no key row, and the hint stays what the host's last read said
    tw.screen, tw.moves, tw.keys, tw.status = BEFORE, True, [], "idle"
    assert read_once()["hint"] == "none"
    w.clock.now += 2
    assert post("key", {"key": "Down"}).status_code == 204
    [item] = w.poll(w.a, KEY_A)["items"]
    plain = cli.run_pane_send(
        api, item, tw.entry, 0.0, lambda: 0.0, None, lambda *x: dict(PID), tw.call, tw.visible
    )
    assert plain == "use_trust" and tw.keys == []
    assert (
        post("read").json()["snapshot"]["hint"] == "none"
    )  # a refusal never sets the hint: only a read that says the dialog AND `blocked` does
    assert (
        w.db.query("SELECT 1 FROM audit_entries WHERE action = 'terminal.key'") == []
    )  # a refused plain key is no logged key
    rows = w.db.query(
        "SELECT action, outcome, evidence FROM audit_entries WHERE action = 'terminal.trust' ORDER BY id"
    )
    assert [(r["outcome"], json.loads(r["evidence"])) for r in rows] == [
        ("answered", {"outcome": "answered"}),
        ("folder_untrusted", {"outcome": "folder_untrusted"}),
    ]
    everything = json.dumps([dict(r) for r in w.db.query("SELECT * FROM audit_entries")])
    assert (
        "Quick safety check" not in everything and "Accessing workspace" not in everything
    )  # no screen in any audit row


def test_a_plain_press_reads_the_screen_last_and_fails_closed_when_it_cannot() -> None:
    cli = fake_host()

    def run(w: "TrustWorld", item: dict[str, Any], visible: Any = None) -> str:
        return str(
            cli.run_pane_send(
                w.api,
                item,
                w.entry,
                0.0,
                lambda: w.now[0],
                None,
                lambda s, p, a, k: dict(PID),
                w.call,
                visible or w.visible,
            )
        )

    # a screen that could not be read (herdr failed or timed out) is no proof that it is not the dialog: nothing is pressed, key or text
    for item in (send_item("key", "Down"), send_item("text", "hello")):
        w = TrustWorld(cli)
        w.screen = "$ ls"
        assert run(w, item, lambda s, p, t=3.0: None) == "refused" and w.keys == []
        assert w.posted[-1]["word"] == "refused"
    # the order: the budget and lease checks and the identity proof FIRST, the screen read LAST, the press right after it; for a text the same right before its Enter
    w = TrustWorld(cli)
    w.screen = "$ ls"
    assert run(w, send_item("text", "hello")) == "sent"
    assert [x[0] for x in w.log] == [
        "check",
        "identity",
        "check",
        "read",
        "herdr",
        "check",
        "identity",
        "check",
        "read",
        "herdr",
    ]
    w = TrustWorld(cli)
    w.screen = "$ ls"
    assert run(w, send_item("key", "Tab")) == "sent"
    assert [x[0] for x in w.log] == ["check", "identity", "check", "read", "herdr"]
    # the read itself uses up the budget (the lease was ok at 9.0 s of 10 s, the read takes 2 s): the press does not happen
    w = TrustWorld(cli)
    w.screen = "$ ls"
    slow = w.visible

    def slow_read(session: str, pane: str, timeout: float = 3.0) -> list[str]:
        w.now[0] += 2.0
        return slow(session, pane, timeout)

    assert run(w, send_item("key", "Tab", ageMs=9000), slow_read) == "refused" and w.keys == []
