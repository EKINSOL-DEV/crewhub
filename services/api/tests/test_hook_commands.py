"""CL-852 (S4): the closed table of domain commands and a feature's declaration of which it reaches.
In memory; four tests."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.domain.hook_commands import COMMANDS
from crewhub_loops.domain.tickets import create_ticket_in_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher, Registration, Registry
from crewhub_loops.hooks.commands import COMMAND_NAMES, CommandRefused
from crewhub_loops.hooks.errors import HookRegistrationError
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins.errors import PluginError

ADA = SimpleNamespace(id="ada", is_human=True)
LEADER = SimpleNamespace(id="leader", is_human=False)
TASK = "twg.bitbucket.prs"
VALUES = {"workspace": "ws", "repo": "repo"}


def dispatcher(*regs: Registration) -> Dispatcher:
    registry = Registry(SPECS)
    registry.publish(regs)
    return Dispatcher(registry)


def test_a_feature_reaches_only_the_commands_it_declared(project_db: Any) -> None:
    assert COMMAND_NAMES == set(COMMANDS)  # the names of the package and the core's wrappers agree
    d = dispatcher(
        Registration("a", commands=("audit.record",)),
        Registration("b"),
    )
    with write_tx(project_db, None) as tx:
        mine = d.commands("a", tx, ADA, COMMANDS)
        for name in ("comment.create", "host_task.ask", "nope"):  # not declared by `a`
            with pytest.raises(CommandRefused, match="did not declare"):
                mine.execute(name, ref="AL-1", text="x")
        for feature in ("b", "unknown"):  # declared nothing, and not registered at all
            with pytest.raises(CommandRefused, match="did not declare"):
                d.commands(feature, tx, ADA, COMMANDS).execute("audit.record")
        with pytest.raises(CommandRefused, match="inputs"):  # an actor is never an input
            mine.execute("audit.record", target_id="pr_1", outcome="ok", what="x", actor_id="x")
        with pytest.raises(CommandRefused, match="no command"):  # declared, but no core wrapper
            d.commands("a", tx, ADA, {}).execute("audit.record")
    for bad in (
        Registration("x", commands=("drop.table",)),  # not in the closed table
        Registration("x", commands=("audit.record", "audit.record")),
        Registration("x", commands=("audit.record",), host_tasks=(TASK,)),  # tasks need the ask
        Registration("x", commands=("host_task.ask",)),  # the ask needs its tasks
    ):
        with pytest.raises(HookRegistrationError) as refused:
            dispatcher(bad)
        assert refused.value.feature_id == "x"
    data = d.registry.describe()
    assert json.loads(json.dumps(data)) == data
    assert data["capabilities"] == [
        {"feature": "a", "commands": ["audit.record"], "host_tasks": []}
    ]
    with pytest.raises(TypeError):
        d.registry.table.capabilities["z"] = None  # type: ignore[index]


def test_comment_create_writes_as_the_commands_actor_through_the_comment_function(
    project_db: Any,
) -> None:
    d = dispatcher(Registration("a", commands=("comment.create",)))
    with write_tx(project_db, None) as tx:
        key = create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")["key"]
        row = d.commands("a", tx, LEADER, COMMANDS).execute("comment.create", ref=key, text="hello")
        assert row["author_id"] == "leader"  # the command's actor, not a name the feature gave
        with pytest.raises(ApiError) as missing:  # the comment function's own refusals stand
            d.commands("a", tx, LEADER, COMMANDS).execute("comment.create", ref="AL-99", text="x")
        assert missing.value.code == "not_found"
    stored = project_db.query_one(
        "SELECT author_id, body_text FROM comments WHERE id = ?", (row["id"],)
    )
    assert (stored["author_id"], stored["body_text"]) == ("leader", "hello")


def test_host_task_ask_keeps_its_own_refusals(project_db: Any) -> None:
    d = dispatcher(Registration("aa", commands=("host_task.ask",), host_tasks=(TASK, "git.clone")))
    with write_tx(project_db, None) as tx:
        asking = d.commands("aa", tx, ADA, COMMANDS)
        for task in (
            "git.gh.commits",
            "unknown.task",
            "git.clone",
        ):  # not declared / not core / core-only
            with pytest.raises(PluginError):
                asking.execute("host_task.ask", task=task, values=VALUES)
        with pytest.raises(ApiError) as agent:  # a person asks
            d.commands("aa", tx, LEADER, COMMANDS).execute(
                "host_task.ask", task=TASK, values=VALUES
            )
        assert agent.value.code == "forbidden"
        with pytest.raises(ApiError) as nobody:  # no working computer yet
            asking.execute("host_task.ask", task=TASK, values=VALUES)
        assert nobody.value.code == "not_found"
    HostKeys(project_db).enroll("mac", host_key_digest("chh_" + "T" * 43), local=True)
    with write_tx(project_db, None) as tx:
        asking = d.commands("aa", tx, ADA, COMMANDS)
        with pytest.raises(ApiError) as bad:  # the core checks the values by its own rule
            asking.execute("host_task.ask", task=TASK, values={"workspace": "ws"})
        assert bad.value.code == "validation_error"
        first = asking.execute("host_task.ask", task=TASK, values=VALUES)
        again = asking.execute("host_task.ask", task=TASK, values=VALUES)
    assert first["task"] == TASK and again["id"] == first["id"]  # one open task per plugin


def test_audit_record_writes_one_entry_by_the_actor_naming_the_feature(project_db: Any) -> None:
    d = dispatcher(Registration("a", commands=("audit.record",)))
    with write_tx(project_db, None) as tx:
        d.commands("a", tx, ADA, COMMANDS).execute(
            "audit.record", target_id="pr_1", outcome="done", what="nudged"
        )
    row = project_db.query_one(
        "SELECT actor_id, action, target_id, outcome, evidence FROM audit_entries"
        " WHERE action = 'plugins.feature.command'"
    )
    assert (row["actor_id"], row["target_id"], row["outcome"]) == ("ada", "pr_1", "done")
    assert json.loads(row["evidence"]) == {"feature": "a", "command": "nudged"}
