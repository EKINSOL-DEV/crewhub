"""CL-861: the built-in plugin judges the due slots of scheduled tasks. Core keeps the slot, the pauses, the limits and every write."""

import importlib.util
import itertools
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.scheduled_tasks import list_tasks
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import scheduled_tasks as tasks
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.plugins import bundled, hook_load, loader
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import parse_iso, to_iso
from crewhub_loops.watchdog import scheduled_setup
from lifecycle_world import compared
from test_hooks_loading import bare

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "plugins" / "scheduled-tasks"
ADMIN = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
RAW = {
    "name": "Check the queue",
    "agent": "@lead",
    "instruction": "Review the queue",
    "schedule": {"kind": "every_hours", "n": 1},
    "state": "on",
    "mayProduce": ["ticket"],
}


def package_module():
    """As the loader reads it: no `__pycache__` in the package, which would make it another one."""
    source = loader._SourceOnly("_checked_scheduled", str(PACKAGE / "plugin.py"))
    entry = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("_checked_scheduled", source)
    )
    source.exec_module(entry)
    return entry


@pytest.fixture(scope="module")
def dispatcher():
    """The shipped package, through the real loader's own steps."""
    found = loader.discover_plugins(PACKAGE.parent)
    manifest = loader.read_manifest(PACKAGE)
    entry = package_module()
    prepared = hook_load.prepare(
        manifests=[manifest],
        sdk2=[(PACKAGE, manifest)],
        make_context=bare,
        load_module=lambda *_: entry,
        isolated=found.genuine,
        decisions_open=True,
    )
    made = Dispatcher(prepared.registry)
    made.enablement_graph = prepared.graph
    return made


@pytest.fixture
def world(project_db, dispatcher, monkeypatch):
    """One task every hour in a project whose switch is on, and the server's state around it."""
    monkeypatch.delenv("CHL_SCHEDULED_TASKS_FORCE_OFF", raising=False)
    monkeypatch.setattr(tasks, "_tick_no", [0])
    monkeypatch.setattr(tasks, "_failing", {})
    tasks.put_settings(project_db, None, principal=ADMIN, slug="alpha", enabled=True, version=0)
    task = tasks.create_task(
        project_db, None, principal=ADMIN, slug="alpha", raw=RAW, skills_dir=Path()
    )
    state = SimpleNamespace(
        db=project_db,
        feature_states=FeatureStateStore(),
        services={"hooks": dispatcher, "plugins": SimpleNamespace(builtins=[])},
    )
    project = tasks.get_project(project_db, "alpha")
    return SimpleNamespace(
        db=project_db,
        state=state,
        due=parse_iso(task["nextRunAt"]),
        runs=lambda: tasks.runs_of(project_db, project, task["id"]),
        next=lambda: tasks.list_tasks(project_db, project)[0]["nextRunAt"],
    )


def decider(world, mode="plugin", **more):
    return scheduled_setup.make_decider(world.state, Settings(scheduled_decider=mode, **more))


def test_the_plugin_gives_core_s_answer_for_every_kind_of_slot(world):
    judge = decider(world)
    with write_tx(world.db) as tx:
        for interval, problem, target, is_open, hour, day in itertools.product(
            (60, 1799, 1800), (None, "agent_disabled"), ("free", "busy", "not_running"),
            (False, True), (59, 60), (1999, 2000),
        ):  # fmt: skip
            facts = tasks.SlotFacts(interval, problem, target, is_open, hour, day)
            own = next(iter(tasks.slot_reasons(facts)), None)
            assert judge.judge(tx, {"id": "st_1", "project_id": "pr_1"}, facts) == own, facts


def test_the_plugin_finds_the_same_rules_broken_in_a_task_and_a_proposal(world):
    judge = decider(world, "compare")
    kinds = [
        tasks.TaskFacts(name, plain, text, text_plain, builder, produce, others, hour, day)
        for name, plain, text, text_plain, builder, produce, others, hour, day in itertools.product(
            (0, 60, 61), (True, False), (0, 2000, 2001), (True, False), (True, False), (0, 1),
            (19, 20), (0, 60, 61), (2000, 2001),
        )
    ]  # fmt: skip
    kinds += [tasks.ProposalFacts(*n) for n in itertools.product((4, 5), (9, 10), (19, 20))]
    ask = judge._check
    assert ask(kinds[0])() == tasks.task_rules(kinds[0])
    rules = package_module()
    for facts in kinds:  # the rules themselves: through the dispatcher only once of each kind
        if isinstance(facts, tasks.TaskFacts):
            assert tuple(rules.broken_rules(facts)) == tasks.task_rules(facts), facts
        else:
            assert tuple(rules.full(facts)) == tasks.proposal_rules(facts), facts
    assert ask(tasks.ProposalFacts(5, 0, 20))() == ("open", "project")


def test_a_task_can_be_switched_off_while_the_plugin_differs_or_fails(world, caplog):
    def fails():
        raise RuntimeError("no answer")

    row = tasks.list_tasks(world.db, tasks.get_project(world.db, "alpha"))[0]
    for answer in (fails, lambda: ("name_invalid",)):
        judge = tasks.Decider(None, decides=True, check=lambda facts, ask=answer: ask)
        row = tasks.update_task(
            world.db,
            None,
            principal=ADMIN,
            slug="alpha",
            task_id=row["id"],
            version=row["version"],
            raw=RAW | {"state": "off"},
            skills_dir=Path(),
            decider=judge,
        )
        assert row["state"] == "off" and compared(judge) == (1, 1, 0)
    assert "the plugin differs from core" in caplog.text


def test_a_due_slot_runs_once_through_the_plugin(world):
    judge = decider(world)
    assert tasks.tick(world.db, None, now=world.due, decider=judge) == 1
    assert tasks.tick(world.db, None, now=world.due, decider=judge) == 0
    assert [r["state"] for r in world.runs()] == ["pending"]
    # an hour later the first run is still open: the plugin's reason is the one in the history
    with world.db.write() as conn:
        conn.execute("UPDATE scheduled_task_runs SET state = 'running'")
    later = world.due + timedelta(hours=1)
    assert tasks.tick(world.db, None, now=later, decider=judge) == 1
    assert world.runs()[0]["reason"] == "previous_run_open"


def test_a_run_of_the_plugin_makes_no_more_than_the_limit(world):
    assert tasks.tick(world.db, None, now=world.due, decider=decider(world)) == 1
    with world.db.write() as conn:
        conn.execute("UPDATE scheduled_task_runs SET state = 'running'")
    run = world.db.query_one(
        "SELECT r.id, r.project_id, d.recipient_id FROM scheduled_task_runs r"
        " JOIN deliveries d ON d.id = r.delivery_id"
    )
    lead = Principal(id=run["recipient_id"], kind="agent", display_name="L", via="key")

    def make(kind, ref, project=run["project_id"]):
        with write_tx(world.db) as tx:
            tasks.account_output(tx, lead, run["id"], kind, project, ref)

    for n in range(tasks.RUN_TICKETS_MAX):
        make("ticket", f"tk_{n}")
    for refused, more in (("too_many_requests", ()), ("forbidden", ("pr_other",))):
        with pytest.raises(ApiError) as error:
            make("ticket", "tk_more", *more)
        assert error.value.code == refused
    with pytest.raises(ApiError, match="may not make a report"):  # the task does not list it
        make("report", "rp_1")
    made = world.db.query("SELECT kind FROM scheduled_run_outputs WHERE run_id = ?", (run["id"],))
    assert [r["kind"] for r in made] == ["ticket"] * tasks.RUN_TICKETS_MAX


@pytest.mark.parametrize("answer", [None, "hourly_cap"])
def test_an_answer_the_facts_do_not_support_starts_and_skips_nothing(world, answer):
    """ "Run" while a run is open, and a skip for a reason that is not true: the slot stays due."""
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO scheduled_task_runs (id, task_id, project_id, due_at, state, started_at)"
            " SELECT 'sr_open', id, project_id, ?, 'running', ? FROM scheduled_tasks",
            (to_iso(world.due - timedelta(minutes=1)), to_iso(world.due)),
        )
    before = world.next()
    wrong = tasks.Decider(lambda *_: lambda: answer, decides=True)
    assert tasks.tick(world.db, None, now=world.due, decider=wrong) == 0
    assert [r["id"] for r in world.runs()] == ["sr_open"] and world.next() == before


def test_without_the_plugin_nothing_new_starts_and_the_newest_slot_runs_when_it_is_back(world):
    world.state.services["hooks"] = Dispatcher(hook_load.Registry(hook_load.SPECS))
    world.state.services["plugins"].builtins = [bundled.BuiltinState("scheduled-tasks", "removed")]
    gone = decider(world)
    assert gone.unavailable
    shown = SimpleNamespace(db=world.db, services={"scheduled_decider": gone})
    page = list_tasks("alpha", ADMIN, shown)
    assert page.scheduler_unavailable and len(page.tasks) == 1
    late, before = world.due + timedelta(hours=4), world.next()
    assert tasks.tick(world.db, None, now=late, decider=gone) == 0
    assert world.runs() == [] and world.next() == before
    assert tasks.tick(world.db, None, now=late) == 1
    newest, missed = world.runs()
    assert (newest["dueAt"], newest["state"]) == (to_iso(late), "pending")
    assert (missed["dueAt"], missed["reason"]) == (to_iso(world.due), "missed")


@pytest.mark.parametrize("fails", ["no answer", "an answer that is not true"])
def test_the_page_says_that_nothing_starts_while_the_plugin_gives_no_answer(world, fails):
    answers = [lambda: 1 / 0 if fails == "no answer" else "hourly_cap", lambda: None]
    judge = tasks.Decider(lambda *_: answers[0], decides=True)

    def said():
        shown = SimpleNamespace(db=world.db, services={"scheduled_decider": judge})
        page = list_tasks("alpha", ADMIN, shown)
        assert not page.scheduler_unavailable  # the package is there
        return page.unanswered == [t.id for t in page.tasks]

    assert not said()  # nobody was asked yet
    assert tasks.tick(world.db, None, now=world.due, decider=judge) == 0
    assert said() and world.runs() == []
    answers.pop(0)
    later = world.due + timedelta(hours=1)
    while not tasks.tick(world.db, None, now=later, decider=judge):  # it waits after a failure
        assert said()
    assert not said() and world.runs()[0]["state"] == "pending"


def test_only_the_project_of_the_task_without_an_answer_says_it_and_not_when_that_is_off(world):
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " SELECT 'p_beta', 'beta', 'BE', 'beta', lead_id, created_at, updated_at"
            " FROM projects WHERE slug = 'alpha'"
        )
    make = {"principal": ADMIN, "slug": "beta"}
    tasks.put_settings(world.db, None, enabled=True, version=0, **make)
    tasks.create_task(world.db, None, raw=RAW, skills_dir=Path(), **make)
    judge = tasks.Decider(
        lambda _, project, __: lambda: None if project == "p_beta" else 1 / 0, decides=True
    )
    shown = SimpleNamespace(db=world.db, services={"scheduled_decider": judge})

    def said():
        return [len(list_tasks(p, ADMIN, shown).unanswered) for p in ("alpha", "beta")]

    # beta answers in the same pass, and its answer takes nothing away from alpha
    assert tasks.tick(world.db, None, now=world.due + timedelta(hours=1), decider=judge) == 1
    assert said() == [1, 0]
    row = tasks.list_tasks(world.db, tasks.get_project(world.db, "alpha"))[0]
    off = {"task_id": row["id"], "version": row["version"], "raw": RAW | {"state": "off"}}
    tasks.update_task(world.db, None, principal=ADMIN, slug="alpha", skills_dir=Path(), **off)
    assert said() == [0, 0]


def test_the_brake_is_core_s_and_the_plugin_is_not_asked(world, monkeypatch):
    monkeypatch.setenv("CHL_SCHEDULED_TASKS_FORCE_OFF", "1")
    for judge in (
        tasks.Decider(None, decides=True),
        tasks.Decider(lambda *_: lambda: 1 / 0, decides=True),
    ):
        assert tasks.tick(world.db, None, now=parse_iso(world.next()), decider=judge) == 1
        assert world.runs()[0]["reason"] == "paused"


def test_who_decides_by_default_in_a_comparison_and_in_a_folder_without_the_package(
    world, tmp_path
):
    assert scheduled_setup.make_decider(world.state, Settings()) is None  # nothing is switched on
    both = decider(world, "compare")
    assert tasks.tick(world.db, None, now=world.due, decider=both) == 1
    assert compared(both) == (1, 0, 0)
    wrong = tasks.Decider(lambda *_: lambda: "daily_cap", decides=False)
    assert tasks.tick(world.db, None, now=world.due + timedelta(hours=2), decider=wrong) == 1
    assert compared(wrong) == (1, 1, 0)
    world.state.services["hooks"] = None
    assert decider(world, plugins_dir=tmp_path) is None  # somebody's own folder: core goes on
    world.state.services["plugins"].builtins = [
        bundled.BuiltinState("scheduled-tasks", "unavailable", "register_failed")
    ]
    assert decider(world, plugins_dir=tmp_path).unavailable  # it was there and it broke


def test_saving_a_task_takes_the_mark_of_its_last_answer_away(world):
    judge = tasks.Decider(lambda *_: lambda: 1 / 0, decides=True)
    shown = SimpleNamespace(db=world.db, services={"scheduled_decider": judge})
    tasks.tick(world.db, None, now=world.due, decider=judge)
    [task] = list_tasks("alpha", ADMIN, shown).tasks
    assert list_tasks("alpha", ADMIN, shown).unanswered == [task.id]
    save = {"principal": ADMIN, "slug": "alpha", "skills_dir": Path(), "decider": judge}
    save |= {"task_id": task.id, "raw": RAW}
    with pytest.raises(ApiError):  # refused: nothing was saved
        tasks.update_task(world.db, None, version=task.version + 1, **save)
    assert list_tasks("alpha", ADMIN, shown).unanswered == [task.id]
    tasks.update_task(world.db, None, version=task.version, **save)
    assert list_tasks("alpha", ADMIN, shown).unanswered == []
