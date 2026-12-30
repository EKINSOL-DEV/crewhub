"""CL-852 (S4): the closed table of domain commands and a feature's declaration of which it reaches.
A command does no more than the same actor could do through the normal route. In memory; four
tests."""

import json
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.domain import boundary_list, held_roles, project_access, ties
from crewhub_loops.domain.features import get_global_feature, set_global_feature
from crewhub_loops.domain.hook_commands import COMMANDS, TxContext
from crewhub_loops.domain.tickets import create_ticket_in_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher, Registration, Registry
from crewhub_loops.hooks.commands import COMMAND_NAMES, CommandRefused
from crewhub_loops.hooks.dispatch import Session
from crewhub_loops.hooks.errors import HookError, HookRegistrationError
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins.errors import PluginError

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
LEADER = Principal(id="leader", kind="agent", display_name="Leader", via="key", agent_role="lead")
STRANGER = Principal(id="stranger", kind="agent", display_name="S", via="key", agent_role="router")
PROBE = Principal(id="probe", kind="agent", display_name="P", via="key", agent_role="probe")
ADMIN_KEY = Principal(
    id="leader", kind="agent", display_name="L", via="key", agent_role="lead", key_scope="admin"
)
READER = Principal(id="ada", kind="user", display_name="Ada", via="key", reader=True)
TASK = "twg.bitbucket.prs"
VALUES = {"workspace": "ws", "repo": "repo"}
GH = {"owner": "o", "repo": "r", "branch": "main", "page": "1"}
PROJECT = "pr_1"  # the project of the `project_db` fixture
AUDIT = {"target_id": PROJECT, "outcome": "ok", "command": "x"}


def _shown(db: Any) -> boundary_list.Shown:
    """What the owner's page has on it now."""
    body = boundary_list.read(db).body()
    return boundary_list.Shown(body["since"], body["mark"])


def dispatcher(*regs: Registration, table: Any = COMMANDS) -> Dispatcher:
    registry = Registry(SPECS)
    registry.publish(regs)
    return Dispatcher(registry, commands=table)


def unit(d: Dispatcher, tx: Any, *features: str, owner: str | None = "ada") -> Session:
    """A session on a write transaction where `features` are effective in every project."""
    return d.session(TxContext(tx, lambda _project: frozenset(features), lambda: owner))


class Reader:
    """A unit of work with no `write`: a reader."""

    def enabled(self, project_id: str) -> frozenset[str]:
        return frozenset({"aa"})

    def isolated(self) -> Any:
        raise RuntimeError("a reader has no savepoint")


def test_a_feature_reaches_only_the_commands_it_declared_here_and_while_the_unit_lives(
    project_db: Any,
) -> None:
    assert COMMAND_NAMES == set(COMMANDS)  # the names of the package and the core's wrappers agree
    d = dispatcher(Registration("aa", commands=("audit.record",)), Registration("bb"))
    with write_tx(project_db, None) as tx:
        with unit(d, tx, "aa", "bb") as s:
            mine = s.commands("aa", ADA, PROJECT)
            for name in ("comment.create", "host_task.ask", "nope"):  # `aa` did not declare them
                with pytest.raises(CommandRefused, match="did not declare"):
                    mine.execute(name, ref="AL-1", text="x")
            for feature in ("bb", "unknown"):  # declared nothing, and not registered at all
                with pytest.raises(CommandRefused, match="did not declare"):
                    s.commands(feature, ADA, PROJECT).execute("audit.record", **AUDIT)
            with pytest.raises(CommandRefused, match="inputs"):  # an actor is never an input
                mine.execute("audit.record", **AUDIT, actor_id="x")
            with pytest.raises(CommandRefused, match="inputs"):  # nor is the name's own word
                mine.execute("audit.record", **AUDIT, name="x")
            mine.execute("audit.record", **AUDIT)
        with pytest.raises(CommandRefused, match="has ended"):  # the unit of work is over
            mine.execute("audit.record", **AUDIT)
        with unit(d, tx) as off:  # not effective for the project: refused
            with pytest.raises(CommandRefused, match="not on"):
                off.commands("aa", ADA, PROJECT).execute("audit.record", **AUDIT)
        with d.session(Reader()) as ro:  # a unit that cannot write refuses up front
            with pytest.raises(CommandRefused, match="cannot write"):
                ro.commands("aa", ADA, PROJECT).execute("audit.record", **AUDIT)
    # the transaction ends (commit OR rollback): a delayed call refuses and opens no savepoint
    with write_tx(project_db, None) as tx:
        late = unit(d, tx, "aa").commands("aa", ADA, PROJECT)  # the session is never closed
    with pytest.raises(CommandRefused, match="has ended"):
        late.execute("audit.record", **AUDIT)
    with pytest.raises(RuntimeError, match="rolled back"):
        with write_tx(project_db, None) as tx:
            doomed = unit(d, tx, "aa").commands("aa", ADA, PROJECT)
            raise RuntimeError("rolled back")
    with pytest.raises(CommandRefused, match="has ended"):
        doomed.execute("audit.record", **AUDIT)
    with pytest.raises(RuntimeError, match="has ended"):  # nor does the transaction itself open one
        with tx.savepoint():
            pass
    # the table is the core's, closed and read-only: one that misses a name is refused at
    # construction, and the dispatcher keeps a copy that no caller can edit
    with pytest.raises(HookError, match="exactly"):
        dispatcher(table={"audit.record": COMMANDS["audit.record"]})
    with pytest.raises(TypeError):
        COMMANDS["audit.record"] = COMMANDS["comment.create"]  # type: ignore[index]
    own = dict(COMMANDS)
    d2 = dispatcher(Registration("aa", commands=("audit.record",)), table=own)
    own["audit.record"] = COMMANDS["comment.create"]  # editing the caller's dict changes nothing
    with write_tx(project_db, None) as tx:
        unit(d2, tx, "aa").commands("aa", ADA, PROJECT).execute("audit.record", **AUDIT)
    for bad in (
        Registration("xx", commands=("drop.table",)),  # not in the closed table
        Registration("xx", commands=("audit.record", "audit.record")),
        Registration("xx", commands=("audit.record",), host_tasks=(TASK,)),  # tasks need the ask
        Registration("xx", commands=("host_task.ask",)),  # the ask needs its tasks
    ):
        with pytest.raises(HookRegistrationError) as refused:
            dispatcher(bad)
        assert refused.value.feature_id == "xx"
    data = d.registry.describe_installed()
    assert json.loads(json.dumps(data)) == data
    assert data["capabilities"] == [
        {"feature": "aa", "commands": ["audit.record"], "host_tasks": []}
    ]


@pytest.mark.parametrize(
    "text", ["Saved greeting: hello `@ada`", "Example:\n\n    @ada", "Example:\n\n\t@ada"]
)
def test_a_plugin_copying_a_greeting_does_not_notify_the_named_person(
    project_db: Any, text: str
) -> None:
    from comment_notices import has_mention

    d = dispatcher(Registration("aa", commands=("comment.create",)))
    with write_tx(project_db, None) as tx:
        key = create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")["key"]
        row = (
            unit(d, tx, "aa")
            .commands("aa", LEADER, PROJECT)
            .execute("comment.create", ref=key, text=text)
        )
    assert "@ada" in row["body_text"]
    assert not has_mention(project_db, row["id"], "ada")


def test_a_plugin_can_still_address_someone_outside_its_example(project_db: Any) -> None:
    from comment_notices import has_mention

    d = dispatcher(Registration("aa", commands=("comment.create",)))
    text = "Example: `@ada`. Please review @ada"
    with write_tx(project_db, None) as tx:
        key = create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")["key"]
        row = (
            unit(d, tx, "aa")
            .commands("aa", LEADER, PROJECT)
            .execute("comment.create", ref=key, text=text)
        )
    assert row["body_text"] == text
    assert has_mention(project_db, row["id"], "ada")


def test_comment_create_is_the_comment_route_for_the_actor_in_this_project_only(
    project_db: Any,
) -> None:
    d = dispatcher(Registration("aa", commands=("comment.create",)))
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_2', 'beta', 'BE', 'Beta', 'leader', 'x', 'x')"
        )
    with write_tx(project_db, None) as tx:
        key = create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")["key"]
        elsewhere = create_ticket_in_tx(tx, actor_id="ada", project="beta", title="U")["key"]
        s = unit(d, tx, "aa")
        row = s.commands("aa", LEADER, PROJECT).execute("comment.create", ref=key, text="hello")
        assert row["author_id"] == "leader"  # the command's actor, not a name the feature gave
        for ref in (elsewhere, "AL-99"):  # another project's ticket, and one that is not there
            with pytest.raises(ApiError) as missing:
                s.commands("aa", LEADER, PROJECT).execute("comment.create", ref=ref, text="x")
            assert missing.value.code == "not_found"
        with pytest.raises(ApiError) as limited:  # a key that only reads writes nothing
            s.commands("aa", READER, PROJECT).execute("comment.create", ref=key, text="x")
        assert limited.value.code == "forbidden"
        for key_holder in (PROBE, ADMIN_KEY):  # the route's key scope: probe and admin keys
            with pytest.raises(ApiError) as scoped:
                s.commands("aa", key_holder, PROJECT).execute("comment.create", ref=key, text="x")
            assert scoped.value.code == "forbidden"
        s.commands("aa", ADA, PROJECT).execute("comment.create", ref=key, text="a person")
    # the owner's real setting, read the way the route reads it: ON refuses an agent with no
    # standing with the route's 404; an owner that cannot be read refuses (503), never "log"
    flag = get_global_feature(project_db, "agent_write_boundary")
    set_global_feature(
        project_db,
        None,
        "agent_write_boundary",
        "on",
        revision=flag.revision,
        actor_id="ada",
        owner_user_id="ada",
        shown=_shown(project_db),
    )
    with write_tx(project_db, None) as tx:
        for owner, code in (("ada", "not_found"), (None, "unavailable")):
            lone = unit(d, tx, "aa", owner=owner).commands("aa", STRANGER, PROJECT)
            with pytest.raises(ApiError) as outside:
                lone.execute("comment.create", ref=key, text="x")
            assert outside.value.code == code
        unit(d, tx, "aa").commands("aa", LEADER, PROJECT).execute(
            "comment.create", ref=key, text="a lead"
        )
    texts = [r["body_text"] for r in project_db.query("SELECT body_text FROM comments")]
    assert sorted(texts) == ["a lead", "a person", "hello"]  # every refusal left nothing behind


def test_a_comment_of_a_plugin_asks_the_roles_of_who_acts(
    project_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-853: through the command of a feature."""
    d = dispatcher(Registration("aa", commands=("comment.create",)))
    monkeypatch.setattr(held_roles, "kinds", lambda *_: ())
    with write_tx(project_db, None) as tx:
        key = create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="T")["key"]
        monkeypatch.setattr(project_access, "position", lambda _: "on")
        with pytest.raises(ApiError) as refused:
            unit(d, tx, "aa").commands("aa", LEADER, PROJECT).execute(
                "comment.create", ref=key, text="hello"
            )
        assert refused.value.detail == {"reason": "no_role", "action": "comment.create"}
        on = ("ticket", tx.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"])
        monkeypatch.setattr(held_roles, "kinds", lambda *_: ("agent",))
        monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: ())
        monkeypatch.setattr(ties, "held", lambda *asked: "mention" if asked[-1] == on else None)
        unit(d, tx, "aa").commands("aa", LEADER, PROJECT).execute(
            "comment.create", ref=key, text="hello"
        )


def test_host_task_ask_keeps_its_own_refusals_and_a_refusal_leaves_nothing(
    project_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = dispatcher(
        Registration(
            "aa",
            commands=("host_task.ask",),
            host_tasks=(TASK, "unknown.task", "git.clone", "git.gh.commits"),
        )
    )
    with write_tx(project_db, None) as tx:
        s = unit(d, tx, "aa")
        asking = s.commands("aa", ADA, PROJECT)
        # declared but not in the core's list, core-only, and not declared at all
        for task in ("unknown.task", "git.clone", "not.declared"):
            with pytest.raises(PluginError):
                asking.execute("host_task.ask", task=task, values=VALUES)
        with pytest.raises(ApiError) as agent:  # a person asks
            s.commands("aa", LEADER, PROJECT).execute("host_task.ask", task=TASK, values=VALUES)
        assert agent.value.code == "forbidden"
        with pytest.raises(ApiError) as nobody:  # no working computer yet
            asking.execute("host_task.ask", task=TASK, values=VALUES)
        assert nobody.value.code == "not_found"
    HostKeys(project_db).enroll("mac", host_key_digest("chh_" + "T" * 43), local=True)
    with write_tx(project_db, None) as tx:
        asking = unit(d, tx, "aa").commands("aa", ADA, PROJECT)
        with pytest.raises(ApiError) as bad:  # the core checks the values by its own rule
            asking.execute("host_task.ask", task=TASK, values={"workspace": "ws"})
        assert bad.value.code == "validation_error"
        first = asking.execute("host_task.ask", task=TASK, values=VALUES)
        # one open task per plugin, host and task name: the second ask returns the open one
        again = asking.execute("host_task.ask", task=TASK, values=VALUES)
    assert first["task"] == TASK and again["id"] == first["id"]
    assert project_db.query_one("SELECT COUNT(*) AS n FROM host_tasks")["n"] == 1

    def refuse(*_: Any, **__: Any) -> None:
        raise ApiError("validation_error", "refused")

    # a refusal INSIDE the command (here the audit, after the task row is written) leaves no task
    monkeypatch.setattr("crewhub_loops.domain.host_tasks.audit.record", refuse)
    with write_tx(project_db, None) as tx:
        other = unit(d, tx, "aa").commands("aa", ADA, PROJECT)
        with pytest.raises(ApiError):
            other.execute("host_task.ask", task="git.gh.commits", values=GH)
        assert len(tx.query("SELECT id FROM host_tasks")) == 1  # undone inside the unit
    assert project_db.query_one("SELECT COUNT(*) AS n FROM host_tasks")["n"] == 1


def test_audit_record_takes_only_short_identifiers_and_writes_one_entry_by_the_actor(
    project_db: Any,
) -> None:
    d = dispatcher(Registration("aa", commands=("audit.record",)))
    with write_tx(project_db, None) as tx:
        record = unit(d, tx, "aa").commands("aa", ADA, PROJECT).execute
        record("audit.record", target_id=PROJECT, outcome="done", command="nudged")
        for field, value in (
            ("command", {"nested": "x"}),  # a structure
            ("outcome", "free text with spaces and a long story " * 4),
            ("target_id", "x" * 200),
            ("command", "Upper Case"),
        ):
            inputs = {"target_id": PROJECT, "outcome": "done", "command": "nudged", field: value}
            with pytest.raises(ApiError) as bad:
                record("audit.record", **inputs)
            assert bad.value.code == "validation_error"
    rows = project_db.query(
        "SELECT actor_id, target_id, outcome, evidence FROM audit_entries"
        " WHERE action = 'plugins.feature.command'"
    )
    assert len(rows) == 1
    assert (rows[0]["actor_id"], rows[0]["target_id"], rows[0]["outcome"]) == (
        "ada",
        PROJECT,
        "done",
    )
    assert json.loads(rows[0]["evidence"]) == {"feature": "aa", "command": "nudged"}


def test_a_reviewed_plugin_writes_no_audit_entry_outside_its_access(project_db: Any) -> None:
    with project_db.write() as conn:  # a withdrawn review stays a review
        conn.execute(
            "INSERT INTO plugin_permission_receipts"
            " VALUES (?,'aa:stable:1','aa','stable',1,'revoke','ada','t',NULL)",
            (PROJECT,),
        )
    d = dispatcher(Registration("aa", commands=("audit.record",)))
    with write_tx(project_db, None) as tx:
        with pytest.raises(ApiError, match="Prior project access"):
            unit(d, tx, "aa").commands("aa", ADA, PROJECT).execute("audit.record", **AUDIT)
    assert not project_db.query("SELECT 1 FROM audit_entries WHERE action LIKE 'plugins.feature%'")
