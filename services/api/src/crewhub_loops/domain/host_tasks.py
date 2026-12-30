"""Host tasks (CL-259 step 5): a plugin asks the MACHINE for one fixed task of the core's closed
list (`plugins/host_tasks.py`), the machine's `crewhub host watch` reads it with its
host key and answers with one word and, with `ok`, a bounded result that is parsed strictly before
it is stored.

The twin of `domain/lead_starts.py`, with these differences: a task is ASSIGNED to one host when
it is made, and a host reads and answers only its own (another host's id or task is
the same refusal as an unknown one); at most ONE unanswered task per plugin per host PER TASK
NAME (CL-501; a second ask returns the open one, with its values); a task nobody answered in
2 minutes closes as `expired`; reading hands a task out ONCE (open -> claimed). A host is no
principal, so the audit's actor is the person who asked, and the host is named in the
entry's transition. The result is never in an audit row, an event or a log line."""

import json
import sqlite3
from collections.abc import Callable, Collection
from datetime import timedelta
from typing import Any

from pydantic import ValidationError

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import still
from crewhub_loops.contracts.host_tasks import WORDS
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.hosts import is_folders_only, working_host
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.host_tasks import CORE_ONLY_TASKS, CORE_PLUGIN, CORE_TASKS
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

# the machine answers three a pass (the CLI's own limit): the rest stay open for the next read
MAX_PER_READ = 3
OPEN_TTL = timedelta(minutes=2)  # asked, not answered: closed as `expired`
# CL-529: a clone has its own 10 minutes on the machine (`CLONE_TIMEOUT_S`) plus the look at the
# folder: a CLAIMED `git.clone` is closed after this, not after 2 minutes (an unclaimed one is)
CLONE_TASK = "git.clone"
CLAIMED_CLONE_TTL = timedelta(minutes=12)


def sweep(tx: Tx) -> None:
    """Close what nobody answered in time, IN the caller's transaction: every ask, read and
    answer here, and a road outside that looks at the table right after (a refusal later on that
    road undoes the sweep with the rest, as it always did). `expire` is the same sweep in its OWN
    transaction, committed first, for a caller whose later refusal must not undo it. (CL-694:
    public; it was `_sweep`, which three other modules called.)"""
    now = to_iso(utcnow())
    tx.execute(
        "UPDATE host_tasks SET state = 'answered', answer = 'expired', answered_at = ?"
        " WHERE state <> 'answered' AND requested_at < ?"
        " AND NOT (task = ? AND state = 'claimed' AND claimed_at >= ?)",
        (now, to_iso(utcnow() - OPEN_TTL), CLONE_TASK, to_iso(utcnow() - CLAIMED_CLONE_TTL)),
    )


def expire(db: Database, bus: Bus | None, *, plugin: str | None = None) -> None:
    """The sweep in its OWN transaction, first: a refusal later in a request must not undo it."""
    with still.tidying(), write_tx(db, bus) as tx:
        if plugin is not None:
            _require_unscoped(tx, plugin)
        sweep(tx)


# -- named reads of the table for the core's other roads (CL-694): each is the statement its
# caller ran itself, moved here with its exact text, so no other module reads `host_tasks` for
# these questions


def clone_open(reader: Reader, project_id: str) -> bool:
    """A `git.clone` of this project is asked and not answered (the web's "Clone now" is already
    asking: `owner_requests._checkout_facts`)."""
    return (
        reader.query_one(
            "SELECT 1 FROM host_tasks WHERE plugin = 'crewhub-core' AND task = 'git.clone'"
            " AND state <> 'answered' AND json_extract(task_values, '$.project') = ?",
            (project_id,),
        )
        is not None
    )


def unanswered_clones(reader: Reader, project_id: str) -> list[sqlite3.Row]:
    """This project's unanswered clones, on ANY computer (`id`, `host_id`, `state`)."""
    return reader.query(
        "SELECT id, host_id, state FROM host_tasks WHERE plugin = ? AND task = ?"
        " AND json_extract(task_values, '$.project') = ? AND state <> 'answered'",
        (CORE_PLUGIN, CLONE_TASK, project_id),
    )


def latest_clone(reader: Reader, project_id: str) -> sqlite3.Row | None:
    """The newest `git.clone` task of this project, answered or not, on any computer (`state`,
    `answer`, `requested_at`, `claimed_at`), or None (CL-713: moved from `project_starts`)."""
    return reader.query_one(
        "SELECT state, answer, requested_at, claimed_at FROM host_tasks"
        " WHERE plugin = ? AND task = ? AND json_extract(task_values, '$.project') = ?"
        " ORDER BY requested_at DESC, rowid DESC LIMIT 1",
        (CORE_PLUGIN, CLONE_TASK, project_id),
    )


def host_cloning(reader: Reader, host_id: str) -> bool:
    """This computer has an unanswered clone (of any project)."""
    return (
        reader.query_one(
            "SELECT 1 FROM host_tasks WHERE plugin = ? AND task = ? AND host_id = ?"
            " AND state <> 'answered'",
            (CORE_PLUGIN, CLONE_TASK, host_id),
        )
        is not None
    )


def void_open(tx: Tx, task_id: str) -> None:
    """An OPEN (unclaimed) task is closed as `expired` (a clone on a changed folders computer)."""
    tx.execute(
        "UPDATE host_tasks SET state = 'answered', answer = 'expired', answered_at = ?"
        " WHERE id = ? AND state = 'open'",
        (now_iso(), task_id),
    )


def view(row: Any) -> dict[str, Any]:
    """What a plugin sees of a task: never a key or a path; the result only after an `ok`."""
    return {
        "id": row["id"],
        "task": row["task"],
        "host": row["host_id"],
        "values": json.loads(row["task_values"]),
        "state": row["state"],
        "answer": row["answer"],
        "version": row["version"],
        "result": None if row["result"] is None else json.loads(row["result"]),
        "requested_at": row["requested_at"],
        "answered_at": row["answered_at"],
    }


class UnscopedHostTaskError(PluginError, ApiError):
    """A refused plugin task is also a normal HTTP refusal when called from a route."""

    def __init__(self, plugin: str) -> None:
        ApiError.__init__(
            self,
            "forbidden",
            "A plugin with prior project access cannot request unscoped host tasks"
            " or read their results.",
        )
        self.reason, self.plugin = "refused", plugin


def _require_unscoped(reader: Reader, plugin: str) -> None:
    # A host task belongs to the installation. It has no project against which to
    # check a narrower decision, even if a later release omits its declaration.
    if (
        reader.query_one(
            "SELECT 1 FROM plugin_permission_receipts WHERE plugin_id=? LIMIT 1", (plugin,)
        )
        is not None
    ):
        raise UnscopedHostTaskError(plugin)


def plugin_ask_host(
    reader: Reader,
    *,
    plugin: str,
    declared: Collection[str],
    task: str,
    is_human: bool,
    host: str | None,
) -> str:
    """The ONE place the rules of a plugin's host-task ask live (`ctx.host_task`
    and the `host_task.ask` command of a feature): the task is one the plugin declared AND the
    core's closed list knows and is not core-only; a person asks; the host is THIS computer
    (`host` None) or its explicit id (anything but this
    computer is the core's `not_found`, checked again by the ask). Returns the host id to ask.
    `plugin` is the plugin's ID, which is the feature ID of that plugin (`hook_load`)."""
    if task not in declared or task not in CORE_TASKS or task in CORE_ONLY_TASKS:
        raise PluginError(
            f"plugin {plugin}: {task!r} is not a host task it declares in plugin.json"
        )
    if not is_human:
        raise ApiError("forbidden", "A person asks for a host task")
    _require_unscoped(reader, plugin)
    found = working_host(reader) if host is None else host
    if found is None:
        raise ApiError("not_found", "No such host")
    return found


def ask_tx(
    tx: Tx, *, plugin: str, task: str, values: dict[str, Any], host_id: str, asked_by: str
) -> dict[str, Any]:
    """`ask` inside a transaction the CALLER holds (a project start makes its row and the
    machine's task in ONE transaction: a task is never claimed before its row exists)."""
    definition = CORE_TASKS.get(task)
    if definition is None:
        raise ApiError("validation_error", "The core knows no such task")
    checked = definition.check_values(values)
    if plugin != CORE_PLUGIN:
        _require_unscoped(tx, plugin)
    sweep(tx)
    # CL-768 (one device): a task goes to THIS install's working host only (never the folders-only
    # key, never another host); anything else is the same `not_found` as an unknown host
    if host_id != working_host(tx):
        raise ApiError("not_found", "No such host")
    found = tx.query_one(
        "SELECT * FROM host_tasks WHERE plugin = ? AND host_id = ? AND task = ?"
        " AND state <> 'answered'",
        (plugin, host_id, task),
    )
    if found is not None:
        return view(found)
    task_id = new_id(PREFIXES["host_task"])
    tx.execute(
        "INSERT INTO host_tasks"
        " (id, host_id, plugin, task, task_values, asked_by, state, requested_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 'open', ?)",
        (
            task_id,
            host_id,
            plugin,
            task,
            json.dumps(checked, separators=(",", ":")),
            asked_by,
            now_iso(),
        ),
    )
    audit.record(
        tx,
        actor_id=asked_by,
        action="host_tasks.ask",
        target_id=task_id,
        outcome="asked",
        evidence={"plugin": plugin, "task": task},
        transition=f"host {host_id}",
    )
    made = tx.query_one("SELECT * FROM host_tasks WHERE id = ?", (task_id,))
    assert made is not None
    return view(made)


def ask(
    db: Database,
    bus: Bus | None,
    *,
    plugin: str,
    task: str,
    values: dict[str, Any],
    host_id: str,
    asked_by: str,
    may: Callable[[Tx], None] = lambda _: None,
) -> dict[str, Any]:
    """The task for `host_id`, or the one already open for this plugin and host (returned WITH its
    values, even if they differ from these). The caller checked the plugin
    declares the task; the values are checked here by the core's own rule for it.
    `may` is asked first inside the write, and refuses by raising."""
    definition = CORE_TASKS.get(task)
    if definition is None:
        raise ApiError("validation_error", "The core knows no such task")
    definition.check_values(values)  # refused before anything is written
    expire(db, bus, plugin=plugin)
    with write_tx(db, bus) as tx:
        may(tx)
        return ask_tx(
            tx, plugin=plugin, task=task, values=values, host_id=host_id, asked_by=asked_by
        )


def result_of(db: Database, plugin: str, task_id: str) -> dict[str, Any] | None:
    """A task of THIS plugin as it stands now (another plugin's is None, as an unknown one is)."""
    expire(db, None, plugin=plugin)
    with db.reading() as reader:
        _require_unscoped(reader, plugin)
        row = reader.query_one(
            "SELECT * FROM host_tasks WHERE id = ? AND plugin = ?", (task_id, plugin)
        )
    return None if row is None else view(row)


def claim_for_host(
    db: Database, host_id: str, left_out: Collection[str] = ()
) -> list[dict[str, Any]]:
    """The tasks assigned to `host_id` that were open: they become claimed and are handed out
    ONCE. Only `id`, `task` and `values` leave. A plugin that is `left_out` (installed, but it does
    not fit this version) may have asked before the update: its task is never handed out and
    closes as `expired` like any other that nobody answered."""
    silent = json.dumps(sorted(set(left_out) - {CORE_PLUGIN}))
    expire(db, None)
    with write_tx(db, None) as tx:
        if is_folders_only(tx, host_id):
            raise ApiError("forbidden", "This host key reports the folder checks only", status=403)
        rows = tx.query(
            "SELECT id, task, task_values FROM host_tasks"
            " WHERE host_id = ? AND state = 'open'"
            " AND plugin NOT IN (SELECT value FROM json_each(?)) ORDER BY rowid LIMIT ?",
            (host_id, silent, MAX_PER_READ),
        )
        handed: list[dict[str, Any]] = []
        for row in rows:
            values = json.loads(row["task_values"])
            if row["task"] == CLONE_TASK:
                from crewhub_loops.domain import project_starts

                if not project_starts.clone_still_valid(tx, values, host_id):
                    # CL-529: the project's folders computer or folder changed since the click:
                    # this machine is no longer the one to write there
                    tx.execute(
                        "UPDATE host_tasks SET state = 'answered', answer = 'expired',"
                        " answered_at = ? WHERE id = ? AND state = 'open'",
                        (now_iso(), row["id"]),
                    )
                    continue
            tx.execute(
                "UPDATE host_tasks SET state = 'claimed', claimed_at = ?"
                " WHERE id = ? AND host_id = ? AND state = 'open'",
                (now_iso(), row["id"], host_id),
            )
            handed.append({"id": row["id"], "task": row["task"], "values": values})
    return handed


def answer(
    db: Database,
    bus: Bus | None,
    host_id: str,
    task_id: str,
    word: str,
    version: int,
    result: dict[str, Any] | None,
) -> None:
    """`host_id` answers its own claimed task: one fixed word and, with `ok` only, a result of the
    task's version that parses strictly. Anything wrong is refused (422) and the
    task stays claimed until it expires. The same word again for an answered task is fine (a
    retry); another word, a task of another host or an unknown one is refused."""
    if word not in WORDS or word == "expired":
        raise ApiError("validation_error", "The answer is one of the fixed words")
    expire(db, bus)
    with write_tx(db, bus) as tx:
        if is_folders_only(tx, host_id):
            raise ApiError("forbidden", "This host key reports the folder checks only", status=403)
        row = tx.query_one(
            "SELECT * FROM host_tasks WHERE id = ? AND host_id = ?", (task_id, host_id)
        )
        if row is None or row["state"] == "open":
            raise ApiError("not_found", "No such task for this host")
        definition = CORE_TASKS.get(row["task"])
        stored: str | None = None
        if word == "ok":
            if definition is None or result is None or version != definition.version:
                raise ApiError(
                    "validation_error", "The answer does not match the task's result", status=422
                )
            try:
                checked = definition.check_result(result, json.loads(row["task_values"]))
            except (ValueError, ValidationError):
                raise ApiError(
                    "validation_error", "The answer does not match the task's result", status=422
                ) from None
            stored = json.dumps(checked, separators=(",", ":"))
        elif result is not None:
            raise ApiError("validation_error", "Only ok comes with a result", status=422)
        if row["state"] == "answered":
            if row["answer"] == word:
                return
            raise ApiError("conflict", "The task is already answered")
        tx.execute(
            "UPDATE host_tasks SET state = 'answered', answer = ?, answered_at = ?,"
            " version = ?, result = ? WHERE id = ?",
            (word, now_iso(), version if word == "ok" else None, stored, task_id),
        )
        audit.record(
            tx,
            actor_id=row["asked_by"],
            action="host_tasks.answer",
            target_id=task_id,
            outcome=word,
            evidence={"plugin": row["plugin"], "task": row["task"], "word": word},
            transition=f"host {host_id}",
        )
        if row["task"] == CLONE_TASK:  # CL-529: the project's start records how the clone went
            from crewhub_loops.domain import project_starts

            project_starts.settle_clone(
                tx,
                json.loads(row["task_values"]),
                host_id,
                str(row["asked_by"]),
                word,
                None if stored is None else json.loads(stored),
            )
