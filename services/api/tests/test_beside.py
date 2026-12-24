"""CL-862: a built-in plugin that only runs along costs a write nothing: the write is saved and answers whatever the
plugin does, and every question is asked afterwards about the moment of the write, or counted as fallen away. In memory;
a plugin that hangs waits for an event of the test."""

import logging
import threading
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import beside, features, lifecycle, milestones, release_actions, releases
from crewhub_loops.domain import scheduled_tasks as tasks
from crewhub_loops.domain.feature_enablement import KnownContext
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.hooks.dispatch import Session
from crewhub_loops.hooks.nudge_views import DeployDecision, DeployFacts
from crewhub_loops.plugins import who_decides
from crewhub_loops.timeutil import parse_iso
from lifecycle_world import compared, decide_with, dispatcher_of
from test_lifecycle_deploy import claim
from test_lifecycle_deploy import world as deploy_asked  # noqa: F401 - a fixture
from test_scheduled_builtin import ADMIN, RAW


def deploy(db, use, request):
    judge = use("deploy")
    request.getfixturevalue("deploy_asked")
    return judge, lambda: claim(db)["state"] == "running"


def release(db, use, request):
    features.set_feature(db, None, "alpha", "releases", True, revision=0, actor_id="ada")
    done = create_ticket(db, None, actor_id="ada", project="alpha", title="T", status="done")
    draft = releases.create_release(
        db, None, "alpha", actor_id="ada", snapshot=[(done["id"], done["version"])],
        public_url="https://example.invalid",
    )  # fmt: skip
    judge = use("releases")
    return judge, lambda: release_actions.request_publish(
        db, None, draft["id"], actor_id="ada", revision=draft["revision"]
    )["publish_requested_at"]


def milestone(db, use, request):
    features.set_feature(db, None, "alpha", "milestones", True, revision=0, actor_id="ada")
    made = milestones.create_milestone(db, None, "alpha", actor_id="ada", title="Delivery")
    judge = use("milestones")
    return judge, lambda: milestones.patch_milestone(
        db, None, made["id"], actor_id="ada", revision=made["revision"], changes={"state": "active"}
    )["state"] == "active"  # fmt: skip


def slot(db, use, request):
    judge = use("slot")
    due = parse_iso(save(db, None)["nextRunAt"])
    return judge, lambda: tasks.tick(db, None, now=due + timedelta(minutes=1), decider=judge) == 1


def saved_task(db, use, request):
    judge = use("check")
    return judge, lambda: save(db, judge)["state"] == "on"


def save(db, judge):
    tasks.put_settings(db, None, principal=ADMIN, slug="alpha", enabled=True, version=0)
    return tasks.create_task(
        db, None, principal=ADMIN, slug="alpha", raw=RAW, skills_dir=Path(), decider=judge
    )


def question(ask):
    """One of a test, that agrees whatever it does."""

    def answer():
        ask()
        return "running"

    return beside.Question("claim", "running", answer)


FOUR = [deploy, release, milestone, slot, saved_task]


@pytest.fixture
def world(project_db, request, monkeypatch):
    """`start(write, plugin)`: this plugin runs along with that write. Its thread is let go at the end."""
    monkeypatch.delenv("CHL_SCHEDULED_TASKS_FORCE_OFF", raising=False)
    monkeypatch.setattr(tasks, "_tick_no", [0])
    go, judges = threading.Event(), []

    def start(write, plugin):
        def use(name):
            if name == "slot":
                judge = tasks.Decider(lambda *_: plugin, decides=False)
            elif name == "check":  # asked also when the plugin decides the slots
                judge = tasks.Decider(None, decides=True, check=lambda _: plugin)
            else:
                judge = decide_with(project_db, name, "compare", ask=lambda *_: plugin())
            judges.append(judge)
            return judge

        return write(project_db, use, request)

    yield SimpleNamespace(db=project_db, start=start, go=go)
    go.set()
    assert all(judge.beside.settle(5) for judge in judges)
    lifecycle.use(project_db, {})


@pytest.mark.parametrize("write", FOUR)
@pytest.mark.parametrize("fault", [RuntimeError, SystemExit])
def test_a_plugin_that_fails_changes_nothing_and_is_asked_again(world, write, fault):
    def fails():
        raise fault

    judge, act = world.start(write, fails)
    assert act()
    assert compared(judge) == (1, 1, 0)


@pytest.mark.parametrize("write", FOUR)
def test_a_write_answers_while_the_plugin_hangs_and_nothing_of_it_runs_in_its_thread(world, write):
    threads, asked = [], threading.Event()

    def hangs():
        threads.append(threading.get_ident())
        asked.set()
        world.go.wait(5)

    judge, act = world.start(write, hangs)
    assert act()  # saved and answered
    assert asked.wait(5) and judge.beside.asked == 0  # the plugin still has it
    with write_tx(world.db) as tx:  # and holds up nobody else
        tx.execute("UPDATE projects SET name = name")
    world.go.set()
    assert compared(judge)[0] == 1
    assert threads and threading.get_ident() not in threads


def test_a_step_that_was_refused_is_asked_too(world):
    judge, act = world.start(deploy, lambda: (None, "not_claimable"))
    assert act()
    with pytest.raises(ApiError):
        claim(world.db, 2)  # it runs already
    assert compared(judge)[0] == 2


def test_the_question_is_about_the_moment_of_the_write(world, request):
    """The package that ships: neither the facts nor the switch may change under a question that waits."""
    judge = decide_with(world.db, "deploy", "compare")
    request.getfixturevalue("deploy_asked")
    facts = {
        "operation": "claim", "current": "requested", "report_state": "", "outcome": None,
        "claimed_by_actor": False, "matches_pin": True,
    }  # fmt: skip
    judge.beside.put(question(lambda: world.go.wait(5)))
    with write_tx(world.db) as tx:
        assert lifecycle.decide(
            world.db, tx, "deploy", "pr_1", facts, lifecycle.Choices("running", ()), new_work=False
        ) is None  # fmt: skip
        facts["current"] = "done"
        tx.execute("DELETE FROM deploys")
    features.set_feature(world.db, None, "alpha", "deploy", False, revision=1, actor_id="ada")
    held = [o for q in judge.beside._waiting for o in reachable(q[1].ask)]
    assert not any(isinstance(o, Tx) for o in held)  # no transaction goes along
    world.go.set()
    assert compared(judge) == (2, 0, 0)


def reachable(question):
    seen, todo = [], [question]
    while todo:
        o = todo.pop()
        if callable(o) and getattr(o, "__closure__", None):
            todo += [c.cell_contents for c in o.__closure__]
        seen.append(o)
        todo += vars(o).values() if type(o).__name__ in ("KnownContext", "ReaderContext") else []
    return seen


def test_a_note_that_cannot_be_made_does_not_stop_the_write(world, caplog):
    judge, act = world.start(deploy, lambda: None)
    judge._ask = lambda *_: 1 / 0
    assert act()
    assert compared(judge) == (0, 0, 1)
    assert "does not count as a day of running along" in caplog.text


def test_a_full_queue_drops_counts_and_says_so_once_a_day(world, caplog):
    queue, taken = beside.Beside("deploy", most=2), threading.Event()
    queue.put(question(lambda: taken.set() or world.go.wait(5)))
    assert taken.wait(5)
    for _ in range(5):
        queue.put(question(lambda: True))
    assert queue.lost == 3
    assert caplog.text.count("does not count as a day of running along") == 1
    world.go.set()
    assert queue.settle(5) and (queue.asked, queue.differed) == (3, 0)


def test_who_puts_a_question_in_says_that_an_older_one_hangs_for_the_day_it_was_asked(
    world, caplog, monkeypatch
):
    now, taken = [0.0], threading.Event()
    queue = beside.Beside("deploy", most=1, clock=lambda: now[0])
    monkeypatch.setattr(beside, "now_iso", lambda: "2026-12-01T23:59:00.000Z")
    queue.put(question(lambda: taken.set() or world.go.wait(5)))
    assert taken.wait(5)
    monkeypatch.setattr(beside, "now_iso", lambda: "2026-12-02T00:01:00.000Z")
    now[0] = beside.HANGS_S
    queue.put(question(lambda: True))
    assert "2026-12-01 does not count" in caplog.text and "2026-12-02" not in caplog.text
    queue.put(lambda: True)  # and this one finds the queue full: its own day does not count either
    assert "2026-12-02 does not count" in caplog.text
    world.go.set()
    assert queue.settle(5)


def test_the_log_tells_no_difference_from_never_asked(caplog):
    now = [0.0]
    queue = beside.Beside("deploy", clock=lambda: now[0])
    with caplog.at_level(logging.INFO):
        queue.put(question(lambda: True))
        assert queue.settle(5) and "since the start" not in caplog.text
        now[0] = beside.REPORT_EVERY_S
        queue.put(question(lambda: True))
        assert queue.settle(5)
    assert "since the start 2 asked, 0 different, 0 fallen away" in caplog.text


def test_the_log_tells_per_day_how_long_the_plugin_took(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    now, day = [0.0], ["2026-12-23T10:00:00Z"]
    monkeypatch.setattr(beside, "now_iso", lambda: day[0])
    queue = beside.Beside("deploy", clock=lambda: now[0])

    def takes(seconds):
        def ask():
            now[0] += seconds
            return "yes"

        queue.put(question(ask))
        assert queue.settle(5)

    for seconds in (0.002, 0.001, 0.7, 0.003):
        takes(seconds)
    day[0] = "2026-12-24T10:00:00Z"
    takes(0.004)
    queue.close()
    lines = [r.getMessage() for r in caplog.records if "times of" in r.getMessage()]
    assert lines == [
        "deploy: times of running along, 2026-12-23: 4 asked, middle 3.0 ms, slowest 700.0 ms,"
        " 1 took more than half a second",
        "deploy: times of running along, 2026-12-24 so far: 1 asked, middle 4.0 ms,"
        " slowest 4.0 ms, 0 took more than half a second",
    ]


def test_the_stop_waits_for_no_plugin_and_writes_the_last_line(world, caplog):
    taken = threading.Event()
    judge, act = world.start(deploy, lambda: taken.set() or world.go.wait(5) or ("running", None))
    assert act() and taken.wait(5)
    judge.beside.put(question(lambda: True))
    with caplog.at_level(logging.INFO):
        who_decides.last_lines({}, world.db)  # returns while the plugin hangs
    assert not world.go.is_set()
    assert "the last line of this run: 0 asked, 0 different, 2 fallen away" in caplog.text
    assert caplog.text.count("does not count as a day of running along") == 1
    world.go.set()
    assert compared(judge) == (0, 0, 2)  # an answer after the last line is not counted


@pytest.mark.parametrize("trouble", ["log", "lock"])
def test_the_stop_goes_on_with_a_log_that_is_gone_and_a_lock_that_is_taken(
    world, monkeypatch, caplog, trouble
):
    judge, _ = world.start(deploy, lambda: ("running", None))
    held, free = threading.Event(), threading.Event()

    def holds():
        with judge.beside._cond:
            held.set()
            free.wait(5)

    if trouble == "log":
        monkeypatch.setattr(
            beside.log, "log", lambda *_: (_ for _ in ()).throw(OSError(28, "full"))
        )
        who_decides.last_lines({}, world.db)
        return
    other = threading.Thread(target=holds)
    other.start()
    assert held.wait(5)
    with caplog.at_level(logging.INFO):
        who_decides.last_lines({}, world.db)
    free.set()
    other.join(5)
    assert "the last line" not in caplog.text  # so the days since the start do not count


def test_a_difference_is_explained_in_fixed_words_with_the_day_it_was_asked(
    world, caplog, monkeypatch
):
    judge, act = world.start(deploy, lambda: world.go.wait(5) and (None, "not_claimer"))
    monkeypatch.setattr(beside, "now_iso", lambda: "2026-12-01T23:59:00.000Z")
    assert act()
    monkeypatch.setattr(beside, "now_iso", lambda: "2026-12-02T00:01:00.000Z")
    world.go.set()
    assert compared(judge) == (1, 1, 0)
    assert (
        "deploy: the plugin differs from core, claim of 2026-12-01: core running, plugin not_claimer"
        in caplog.text
    )


@pytest.mark.parametrize("write, answer", [(slot, "Call Ada"), (saved_task, ("Call Ada", "open"))])
def test_a_word_that_core_does_not_have_never_reaches_the_log(world, caplog, write, answer):
    judge, act = world.start(write, lambda: answer)
    assert act()
    assert compared(judge) == (1, 1, 0)
    assert "plugin unknown_word (" in caplog.text and "Ada" not in caplog.text


def test_of_two_long_answers_only_what_differs_is_said(caplog):
    queue = beside.Beside("automations")
    plan, other = "0:would_act:x- 1:stopped", "0:would_act:xx 1:stopped"
    queue.put(beside.Question("created", plan, lambda: other))
    queue.put(beside.Question("created", plan, lambda: "1:stopped"))
    assert queue.settle(5)
    assert "core 0:would_act:x-, plugin 0:would_act:xx (1 of 1)" in caplog.text
    assert "core 0:would_act:x-, plugin nothing_more (2 of 2)" in caplog.text
    queue.put(beside.Question("created", plan, lambda: "1:stopped 0:would_act:x-"))
    assert queue.settle(5)  # the order is part of the answer
    assert f"core {plan}, plugin 1:stopped 0:would_act:x- (3 of 3)" in caplog.text


def test_an_answer_that_is_no_text_does_not_end_the_asking(caplog):
    queue = beside.Beside("deploy")
    for answer in (None, 7, "running"):
        queue.put(beside.Question("claim", "running", lambda answer=answer: answer))
    assert queue.settle(5) and (queue.asked, queue.differed) == (3, 2)
    assert "plugin no_answer:failed (2 of 2)" in caplog.text


def test_a_lifecycle_answer_with_a_word_core_does_not_have_is_no_answer(
    world, request, monkeypatch, caplog
):
    """The package that ships, with an answer whose own check was gone round."""
    judge = decide_with(world.db, "deploy", "compare")
    request.getfixturevalue("deploy_asked")
    answer = DeployDecision(state="running")
    object.__setattr__(answer, "state", "Call Ada")
    monkeypatch.setattr(
        Session, "run_targeted", lambda *_, **__: SimpleNamespace(status="ok", value=answer)
    )
    assert claim(world.db)["state"] == "running"
    assert compared(judge) == (1, 1, 0)
    assert "plugin no_answer:malformed" in caplog.text and "Ada" not in caplog.text


def test_the_last_line_is_written_when_the_lock_comes_free_between_two_looks(caplog):
    queue = beside.Beside("deploy")
    lock, looks = queue._cond, []

    class Busy:
        """Taken by the thread for the first looks."""

        def acquire(self, blocking=True):
            looks.append(blocking)
            return len(looks) > 5 and lock.acquire(blocking=blocking)

        release = lock.release

    queue._cond = Busy()
    with caplog.at_level(logging.INFO):
        queue.close()
    assert looks == [False] * 6 and "the last line of this run" in caplog.text


@pytest.mark.parametrize("end", [None, ZeroDivisionError])
def test_a_write_keeps_its_own_end_when_handing_over_goes_wrong(world, monkeypatch, end):
    judge, _ = world.start(deploy, lambda: ("running", None))

    def full(_question):
        raise MemoryError

    monkeypatch.setattr(judge.beside, "put", full)

    def write():
        with write_tx(world.db) as tx:
            judge.compare(tx, "pr_1", {"operation": "claim"}, lifecycle.Choices("running"))
            tx.execute("UPDATE projects SET name = 'Saved'")
            if end is not None:
                raise end

    if end is None:
        write()
    else:
        with pytest.raises(end):
            write()
    names = {row["name"] for row in world.db.query("SELECT name FROM projects")}
    assert ("Saved" in names) == (end is None)
    assert judge.beside.lost == 1  # and it is counted


def test_two_sessions_of_one_dispatcher_at_once_do_not_touch_each_other(world):
    """The package that ships: one session hangs inside the plugin, others are refused and answered meanwhile."""
    dispatcher = dispatcher_of("deploy")
    (impl,) = dispatcher.registry.table.impls["plan_deploy"]
    inside, before = threading.Event(), dispatcher.observation.snapshot()["targeted_failures"]
    facts = DeployFacts(operation="claim", current="requested")

    def ask(enabled, facts):
        with dispatcher.session(KnownContext("p", enabled)) as session:
            return session.run_targeted("plan_deploy", "deploy", project_id="p", facts=facts)

    class Slow:
        def __getattr__(self, name):
            inside.set()
            world.go.wait(5)
            return getattr(facts, name)

    late = []
    hangs = threading.Thread(target=lambda: late.append(ask({"deploy"}, Slow())))
    hangs.start()
    assert inside.wait(5)
    failing = [
        threading.Thread(target=lambda: [ask({"deploy"}, None) for _ in range(50)])
        for _ in range(4)
    ]
    for thread in failing:
        thread.start()
    for thread in failing:
        thread.join(5)
    assert not any(thread.is_alive() for thread in failing) and hangs.is_alive()
    assert ask(set(), facts).reason == "not_enabled"  # its own switches, not those of the other
    assert ask({"deploy"}, facts).value.state == "running"  # and 200 faults switch nothing off
    assert dispatcher.observation.snapshot()["targeted_failures"] - before == 200
    world.go.set()
    hangs.join(5)
    assert late[0].value.state == "running"
