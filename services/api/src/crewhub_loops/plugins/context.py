"""What a plugin's `register(ctx)` is given (CL-259). It is the plugin's ONLY gateway to the server:

- `ctx.router`: an APIRouter under `/api/plugins/<id>`, every route of it behind a signed-in
person (a key is
  refused) and, when the path has `{slug}` or `{ref}`, behind the project's switch: the project of
  a ticket route is
  resolved from the ticket HERE, so a plugin cannot forget it (409 `plugin_off`).
- `ctx.read`: a reader (it may read any table); `ctx.write()`: a write transaction whose
statements may only change
  the plugin's OWN tables (`p_<id>_...`), checked per statement.
- `ctx.comment(...)`: adds a comment through the comment domain function, as the caller (history,
deliveries
  and versions stay right). No raw SQL on core tables, ever.
- `ctx.secret(name)`: a function bound at load to THIS plugin's id and its declared names; it
  returns the value of a secret the plugin declares in plugin.json (a human admin set it on the
  Settings screen), refuses any other name, and gives None when it is not set or cannot be
  opened. The context holds no store, no key and no key path. This removes the handle; it is not a
  wall: trusted Python in the API process can still inspect closures, import the server's modules
  and reach the app state, so a plugin is read like any pull request before it is installed.
- `ctx.http()`: an httpx client that calls only the hosts the plugin declares (https, no proxy from
  the environment, every redirect hop checked). A plugin that declares a secret must declare hosts.
- `ctx.every(seconds, fn)`: runs `fn()` on a timer, at least 60 s apart (CL-501 S2). The loader owns
  one asyncio task per registration; `fn` runs in a worker thread, never overlaps itself (the wait
  starts when it ends), and a `fn` that raises is logged (plugin id and exception name only) and
  does not stop the timer. At most 4 timers per plugin; they stop with the app.
- `ctx.on_unload(undo)`: every registration comes with its undo, run in reverse when the plugin is
unloaded.
- `ctx.this_machine()`: THIS computer (CL-768: crewhub runs on one device), the install's working
  host, or None. The SDK has no other computer: `usable_machine`, `usable_machines`,
  `usable_machine_from`, `machine_label` and `EnabledProject.folders_host_id` were removed; a plugin
  made for the older SDK that calls one meets a refusal in words (409 in a route, the same refusal
  logged in a timer, a stopped start in `register`).

A plugin is TRUSTED Python: these are rules the loader and review check, not a wall."""

import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any, NoReturn

import httpx
from fastapi import APIRouter

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import (
    Database,
    NestedWriteBlockError,
    block_owner,
    plugin_writer,
)
from crewhub_loops.domain import comments, feature_enablement, host_tasks, write_journal
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.hosts import working_host
from crewhub_loops.domain.projects import get_project, get_project_by_id, require_active_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins import loader_state
from crewhub_loops.plugins.errors import CoreRefusal, PluginError
from crewhub_loops.plugins.http import plugin_client
from crewhub_loops.plugins.migrations import prefix_of
from crewhub_loops.plugins.reviewed import ReviewedManifest
from crewhub_loops.plugins.sql_guard import authorized
from crewhub_loops.plugins.window import Window, WindowControl
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

EVERY_MIN_SECONDS = 60
EVERY_MAX_SECONDS = 86400
EVERY_MAX_PER_PLUGIN = 4

# The SHAPE of a write through `execute` (it must BEGIN with a write on an own table): a first,
# plain message only. The rule itself is SQLite's authorizer (`plugins/sql_guard.py`), which every
# method here runs under.
_WRITE = re.compile(
    r"""^\s*(?:insert\s+(?:or\s+\w+\s+)?into|replace\s+into|update(?:\s+or\s+\w+)?|delete\s+from)\s+["`\[]?([\w.]+)""",
    re.I,
)

# CL-768: what a plugin made for the older SDK meets when it calls a name that was removed (crewhub
# runs on one computer). The sentence is fixed: no value of the plugin's own is in it.
REMOVED_SENTENCE = "This plugin is made for an older crewhub: update it"


def _in_own_tables(prefix: str, name: str) -> bool:
    """A table name (no schema dot) that begins with the plugin's own prefix `p_<id>_`: the rule of
    the plugin's writes."""
    return "." not in name and name.lower().startswith(prefix.lower())


@dataclass(frozen=True)
class ThisMachine:
    """THIS computer as a plugin may see it (CL-768): the working host's id and whether its report
    says `twg` is installed (None: not known). No label: there is no other computer to tell it
    from."""

    id: str
    twg_installed: bool | None


@dataclass(frozen=True)
class Machine:
    """Kept importable only (CL-768): nothing of the SDK returns it any more. It goes with the next
    SDK version."""

    id: str
    label: str


@dataclass(frozen=True)
class MachineTwg:
    """Kept importable only (CL-768), as `Machine`."""

    id: str
    label: str
    twg_installed: bool | None


@dataclass(frozen=True)
class RepoRef:
    """A project's repository as a plugin may see it."""

    owner: str
    name: str
    default_branch: str


@dataclass(frozen=True)
class User:
    """A person's account as a plugin may see it: exactly what the account query selected
    (`disabled` as the database holds it, 0 or 1)."""

    role: str
    disabled: int
    display_name: str


@dataclass(frozen=True)
class EnabledProject:
    """A live project this plugin is switched on for, and who switched it on."""

    id: str
    updated_by: str
    refuse: Callable[[str], NoReturn] = field(repr=False, compare=False)

    @property
    def folders_host_id(self) -> NoReturn:
        """Removed in CL-768 (crewhub runs on one computer): a refusal in words."""
        self.refuse("EnabledProject.folders_host_id")


class WriteResult:
    """What `tx.execute` gives back (CL-877): a read-only, cursor-shaped result over the rows the
    statement produced (a `RETURNING`): iteration, `fetchone`, `fetchmany`, `fetchall`,
    `description`, `rowcount` and `lastrowid`, as a cursor reads them. It has NO `execute`,
    `executemany`, `executescript` or `connection`: a raw cursor could run another statement after
    the authorizer was put back. The rows were fetched inside the window."""

    __slots__ = ("_at", "_rows", "description", "lastrowid", "rowcount")

    def __init__(
        self,
        rowcount: int,
        lastrowid: int | None,
        rows: list[sqlite3.Row],
        description: tuple[tuple[Any, ...], ...] | None,
    ) -> None:
        self.rowcount = rowcount
        self.lastrowid = lastrowid
        self.description = description
        self._rows = rows
        self._at = 0

    def __iter__(self) -> "WriteResult":
        return self

    def __next__(self) -> sqlite3.Row:
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    def fetchone(self) -> sqlite3.Row | None:
        if self._at >= len(self._rows):
            return None
        self._at += 1
        return self._rows[self._at - 1]

    def fetchmany(self, size: int = 1) -> list[sqlite3.Row]:
        rows = self._rows[self._at : self._at + max(size, 0)]
        self._at += len(rows)
        return rows

    def fetchall(self) -> list[sqlite3.Row]:
        rows = self._rows[self._at :]
        self._at = len(self._rows)
        return rows


class OwnTables:
    """A write transaction of a plugin: reads anywhere, writes only `p_<id>_...` tables. It belongs
    to the thread that made it and to its `with` block: another thread, or any use after the block,
    is refused."""

    def __init__(self, tx: Tx, plugin_id: str, db: Database) -> None:
        if not db.owns(tx.conn):  # the rule is set on the connection the statement runs on
            raise PluginError(f"plugin {plugin_id}: a write transaction of another database")
        self._tx = tx
        self._plugin_id = plugin_id
        self._prefix = prefix_of(plugin_id)
        self._db = db
        self._owner = threading.get_ident()
        self._dead = False  # set the moment SQLite ends the transaction itself

    @contextmanager
    def _window(self) -> Iterator[None]:
        if threading.get_ident() != self._owner or self._tx.ended:
            raise PluginError(
                f"plugin {self._plugin_id}: a write transaction is used inside its own"
                " `with` block and by the thread that opened it only"
            )
        # SQLite can end the transaction itself (`INSERT OR ROLLBACK`). It is marked dead at that
        # moment (below), not read from the connection later: a second `ctx.write()` opened by the
        # plugin inside this block puts the connection back in a transaction, and this handle must
        # stay refused.
        if self._dead or not self._tx.conn.in_transaction:
            self._dead = True
            write_journal.end(self._tx)
            raise PluginError(
                f"plugin {self._plugin_id}: this write transaction was ended by SQLite (a"
                " ROLLBACK): nothing more can be written in it"
            )
        with authorized(self._db, self._plugin_id, self._prefix, may_write=True):
            try:
                yield
            finally:
                # this statement may have ended it (the window's lock is still held)
                with suppress(
                    sqlite3.Error
                ):  # (a closed connection: the statement's own error stays)
                    if not self._tx.conn.in_transaction:
                        self._dead = True
                        write_journal.end(self._tx)

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> WriteResult:
        found = _WRITE.match(sql)
        name = found.group(1) if found is not None else ""
        if found is None or not _in_own_tables(self._prefix, name):
            raise PluginError(
                f"plugin {self._plugin_id}: a write holds INSERT, UPDATE or DELETE"
                f" of a table named {self._prefix}... only"
            )
        with self._window():
            cursor = self._tx.execute(sql, params)
            rows = cursor.fetchall()  # inside the window: a RETURNING is read here
            return WriteResult(
                cursor.rowcount,
                cursor.lastrowid,
                rows,
                None if cursor.description is None else tuple(cursor.description),
            )

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        with self._window():
            return self._tx.query(sql, params)

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        with self._window():
            return self._tx.query_one(sql, params)


class PluginReader:
    """`ctx.read` (CL-877): reads anywhere and writes nothing, whatever the statement says (an
    `UPDATE ... RETURNING` is refused). `authorized` takes the database lock around its one
    statement."""

    def __init__(self, db: Database, plugin_id: str) -> None:
        self._db = db
        self._plugin_id = plugin_id
        self._prefix = prefix_of(plugin_id)

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        with authorized(self._db, self._plugin_id, self._prefix, may_write=False):
            return self._db.query(sql, params)

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        with authorized(self._db, self._plugin_id, self._prefix, may_write=False):
            return self._db.query_one(sql, params)


def _gate(ctx: "ContextBase") -> None:
    """Called before EVERY use of the database. While the database is shut it refuses here, in
    one place, for every name present and future (a plugin that registered before its tables
    exist must not touch the database, so the start stops with `hooks_invalid`). It reads the
    loader's table, never an attribute of the context."""
    state = loader_state.of(ctx)
    if state.shut_until_opened and state.control.state is not Window.OPEN:
        raise core_refusal(
            state,
            f"plugin {state.plugin_id}: the database is not open yet: use it in a route or"
            " a timer, not while register(ctx) runs",
            "hooks_invalid",
        )


def core_refusal(state: "loader_state.State", message: str, reason: str = "refused") -> CoreRefusal:
    """A refusal made by core's own code of `ctx`: a `CoreRefusal`, noted on the context's window at
    the moment it is made (CL-859 R1a). The loader never isolates one, whatever the plugin's code
    does with it afterwards, and from whatever thread it was made."""
    refusal = CoreRefusal(message, reason=reason, plugin=state.plugin_id)
    state.control.record(refusal)
    return refusal


def _declared_host_tasks(reviewed: ReviewedManifest) -> tuple[str, ...]:
    """The host tasks a plugin may ask for: SDK 1 its manifest's list; SDK 2 the list only with
    the command `host_task.ask` (both from the frozen copy)."""
    if reviewed.sdk == 1 or "host_task.ask" in reviewed.commands:
        return reviewed.host_tasks
    return ()


class NestedWriteError(PluginError, ApiError):
    """CL-880: `ctx.write()` opened inside another `ctx.write()` of the same plugin on the same
    thread. A `PluginError` (the plugin's own mistake) that a route also answers as a 409 with
    this sentence, never a 500. CL-885: also an SDK method that opens a core write of its own
    (`method`: comment, host_task, host_task_result) inside a write block, and a write block of
    another task on this thread held across an await (`other_task`), each with its sentence."""

    def __init__(
        self, plugin_id: str, method: str | None = None, *, other_task: bool = False
    ) -> None:
        if other_task:
            message = (
                f"plugin {plugin_id}: ctx.{method or 'write'}() is called while a write block of"
                " another task on this thread is still open (held across an await): no write may"
                " wait inside a write block"
            )
        elif method is not None:
            message = (
                f"plugin {plugin_id}: ctx.{method}() is called inside a ctx.write() block: it"
                " opens a write of its own, so finish the block first (or call it after the block)"
            )
        else:
            message = (
                f"plugin {plugin_id}: ctx.write() is opened inside another ctx.write():"
                " finish the first block before the second begins (or use ctx.read inside a block)"
            )
        Exception.__init__(self, message)  # not the two parents' own: their signatures differ
        self.reason, self.plugin = "nested_write", plugin_id
        self.status, self.code, self.message = 409, "conflict", message
        self.detail, self.headers = {"plugin": plugin_id}, None


class ContextBase:
    """What a plugin context gives under every SDK: the router, the readers and writers, the
    helpers, the timers and the secret handle. The context DECIDES nothing by itself: the plugin
    id, the frozen reviewed manifest, the router, the secret reader and the registration window
    live in the loader's table (`loader_state`), keyed by this object. The window is ONE state
    (`window.Window`), moved only through the control the table holds (the window around
    `register(ctx)`, then the opening after validation and migrations). `_SHUT_UNTIL_OPENED` is
    the policy of a class, read once when the context is built: a context that registers BEFORE its
    migrations ran (the SDK 2 contexts) refuses every database road, `ctx.secret` included, until
    the window is OPEN. An SDK 1 context never refuses: its migrations ran before `register`."""

    _SHUT_UNTIL_OPENED = True  # a base context starts shut; `PluginContext` (SDK 1) never is

    def __init__(
        self,
        manifest: PluginManifest,
        db: Database,
        bus: Bus,
        router: APIRouter,
        secret: Callable[[str], str | None],
        transport: httpx.BaseTransport | None = None,
        feature_states: FeatureStateStore | None = None,
    ) -> None:
        self.id = manifest.id  # the plugin's to read; nothing decides from it
        loader_state.register(
            self,
            loader_state.State(
                manifest.id,
                ReviewedManifest.of(manifest),
                router,
                secret,
                WindowControl(),
                type(self)._SHUT_UNTIL_OPENED,
            ),
        )
        # CL-852 (S3): who is switched on where is read through the feature state store; a context
        # built without the app's own (a test) gets one of its own, which checks as it reads
        self._states = feature_states if feature_states is not None else FeatureStateStore()
        self._transport = transport
        self.manifest = manifest
        self._database = db  # reached only through `_db` (the one gate), see below
        self._bus = bus
        self.timers: list[tuple[int, Callable[[], None]]] = []  # started by the loader (CL-501 S2)
        self._warned: set[str] = set()
        # the threads inside one of this plugin's `ctx.write()`, each with the asyncio task (or
        # None) that opened it (CL-885: another task of the same thread is not nesting)
        self._writing: dict[int, object] = {}

    @property
    def _st(self) -> loader_state.State:
        """The loader's record of this context (a property: assigning to it does nothing)."""
        return loader_state.of(self)

    @property
    def router(self) -> APIRouter:
        return self._st.router

    @property
    def _in_register(self) -> bool:
        return self._st.control.state is Window.REGISTERING

    def secret(self, name: str) -> str | None:
        """The value of a secret this plugin declares (a human admin set it on the Settings
        screen), None when it is not set or cannot be opened; any other name is refused. It reads
        the secret store, so it passes the same gate as every database road."""
        _gate(self)
        return self._st.secret(name)

    @property
    def _db(self) -> Database:
        """The database, the ONLY way a context reaches it (a test reads the source for any other
        use of `_database`)."""
        _gate(self)
        return self._database

    def _removed(self, name: str) -> NoReturn:
        """A name the SDK removed in CL-768, called by a plugin made for the older SDK: ONE warning
        per plugin and name (the plugin's id from its manifest, the name from our own code), then a
        refusal in words: in `register(ctx)` the start stops with `sdk_removed`, as for a plugin
        made for another sdk; anywhere else (a route, a timer) a 409 with the sentence, never a
        500."""
        if name not in self._warned:
            self._warned.add(name)
            log.warning(
                "plugin %s: %s was removed in CL-768 (crewhub runs on one computer):"
                " use ctx.this_machine()",
                self._st.plugin_id,
                name,
            )
        if self._in_register:
            raise core_refusal(
                self._st,
                f"plugin {self._st.plugin_id}: {REMOVED_SENTENCE}"
                f" (it uses {name}, removed in CL-768)",
                "sdk_removed",
            )
        raise ApiError(
            "conflict", REMOVED_SENTENCE, {"plugin": self._st.plugin_id, "removed": name}
        )

    @property
    def read(self) -> Reader:
        return PluginReader(self._db, self._st.plugin_id)

    @contextmanager
    def write(self) -> Iterator[OwnTables]:
        me = threading.get_ident()
        if me in self._writing:  # CL-880: the inner commit would end the outer's transaction
            # CL-885: a block of ANOTHER task of this thread was held across an await
            raise NestedWriteError(
                self._st.plugin_id, other_task=self._writing[me] is not block_owner()
            )
        self._writing[me] = block_owner()
        try:
            with ExitStack() as stack:
                # CL-885: the ENTRY is a plugin's (refused, not observed, inside another block), and
                # only the entry is translated
                token = plugin_writer.set(self._st.plugin_id)
                try:
                    tx = stack.enter_context(write_tx(self._db, self._bus))
                except NestedWriteBlockError as error:
                    raise NestedWriteError(
                        self._st.plugin_id, other_task=error.other_task
                    ) from None
                finally:
                    plugin_writer.reset(token)
                yield OwnTables(tx, self._st.plugin_id, self._db)
        finally:
            del self._writing[me]

    @contextmanager
    def _core_write(self, method: str) -> Iterator[None]:
        """CL-885: an SDK method that opens a core write of its own, called inside a write block
        on this thread, is the plugin's mistake: the 409 naming the method, never a 500 (its write
        is a plugin's: refused, not only observed)."""
        token = plugin_writer.set(self._st.plugin_id)
        try:
            yield
        except NestedWriteBlockError as error:
            raise NestedWriteError(
                self._st.plugin_id, method, other_task=error.other_task
            ) from None
        finally:
            plugin_writer.reset(token)

    def project(self, slug: str) -> sqlite3.Row:
        """The project row of a slug (404 when there is none)."""
        return get_project(self._db, slug)

    def ticket(self, ref: str) -> sqlite3.Row:
        """The ticket row of a key or id (404 when there is none); its `project_id` is the project
        it belongs to."""
        return get_ticket(self._db, ref)

    def now(self) -> str:
        return now_iso()

    @property
    def person(self) -> Callable[..., Principal]:
        """A route dependency (`Depends(ctx.person)`): the signed-in person who calls."""
        return require_human

    def active_project(self, project_id: str) -> sqlite3.Row:
        """The project row, refused (409) when it is archived: a plugin writes into a live project
        only."""
        require_active_project(self._db, project_id)
        return get_project_by_id(self._db, project_id)

    def comment(self, ref: str, *, actor_id: str, text: str, copied: bool = False) -> sqlite3.Row:
        """One comment on a ticket, as `actor_id`, through the comment function (never a table
        write). CL-624: a plugin's text is COMPOSED by its code (the hello plugin copies a stored
        greeting into it): redacted first (`agent_validation.redact_copied`). Set `copied` when
        forwarding stored text so handles in it do not address anyone."""
        reviewed = self._st.reviewed
        if reviewed.sdk != 1 and "comment.create" not in reviewed.commands:
            raise core_refusal(
                self._st,
                f"plugin {reviewed.id}: it does not declare the command comment.create"
                " in plugin.json",
            )
        body, body_text = comments.plugin_text_envelope(text, copied=copied)
        with self._core_write("comment"):
            return comments.create_comment(
                self._db, self._bus, ref, actor_id=actor_id, body=body, body_text=body_text
            )

    def twg_installed(self, host_id: str) -> bool | None:
        """Whether the computer's latest report says `twg` is installed: None when it has no report
        or the report does not know (never "not installed" by guess). CL-713."""
        row = self._db.query_one(
            "SELECT twg_installed FROM host_reports WHERE host_id = ?", (host_id,)
        )
        return None if row is None or row["twg_installed"] is None else bool(row["twg_installed"])

    def this_machine(self) -> ThisMachine | None:
        """THIS computer (CL-768: crewhub runs on one device): the install's working host
        (`hosts.working_host`: the local row, enabled, not the folders-only key, a live key), with
        what its report says of `twg`; None when there is none (no computer enrolled yet, or the
        container road, whose local key only reports folders). The core's host tasks go to that
        host only."""
        host = working_host(self._db)
        if host is None:
            return None
        return ThisMachine(id=host, twg_installed=self.twg_installed(host))

    def first_repo(self, project_id: str) -> RepoRef | None:
        """The project's first live repository: the release target first, then by position; None
        when it has none. CL-713."""
        row = self._db.query_one(
            "SELECT owner, name, default_branch FROM project_repos"
            " WHERE project_id = ? AND retired_at IS NULL"
            " ORDER BY is_release_target DESC, position, created_at LIMIT 1",
            (project_id,),
        )
        if row is None:
            return None
        return RepoRef(owner=row["owner"], name=row["name"], default_branch=row["default_branch"])

    def user(self, user_id: str) -> User | None:
        """The person account `user_id` (a principal id of a user), or None. A disabled account is
        returned as it is: the caller decides. CL-713."""
        row = self._db.query_one(
            "SELECT u.role, u.disabled, p.display_name FROM users u"
            " JOIN principals p ON p.id = u.principal_id WHERE u.principal_id = ?",
            (user_id,),
        )
        if row is None:
            return None
        return User(role=row["role"], disabled=row["disabled"], display_name=row["display_name"])

    def enabled_projects(self, limit: int) -> list[EnabledProject]:
        """The live projects THIS plugin is switched on for, by project id, at most `limit`.
        CL-713. Read through the feature state store (CL-852 S3): the same rows as before."""
        return [
            EnabledProject(id=r.project_id, updated_by=r.updated_by, refuse=self._removed)
            for r in feature_enablement.enabled_in(
                self._db, self._states, self._st.plugin_id, limit
            )
        ]

    def enabled_by(self, project_id: str) -> str | None:
        """Who switched THIS plugin on (or last changed it) for the project, enabled or not; None
        when there is no row. CL-713."""
        return feature_enablement.enabled_by(self._db, self._states, project_id, self._st.plugin_id)

    def host_task(
        self,
        name: str,
        values: dict[str, str],
        host: str | None = None,
        *,
        asked_by: Principal,
    ) -> dict[str, Any]:
        """Ask THIS computer for a fixed task (CL-768: `host` is None; a plugin made for the older
        SDK that names this computer's id still works, and any other id is the core's `not_found`
        "No such host", as an unknown host always was). Only a task this
        plugin declares in plugin.json (`hostTasks`) AND the core's closed list knows; the
        core checks the values by its own rule for that task; a plugin never names a command, a
        path or an argument. At most ONE unanswered task per plugin per host: a second ask
        returns the open one, with ITS values. `asked_by` is the person whose request this is (the
        route's own principal): a person, else refused. `asked_by` is not proof against a hostile
        plugin: plugins are trusted code."""
        with self._core_write("host_task"):
            host = host_tasks.plugin_ask_host(
                self._db,
                plugin=self._st.plugin_id,
                declared=_declared_host_tasks(self._st.reviewed),
                task=name,
                is_human=asked_by.is_human,
                host=host,
            )
            return host_tasks.ask(
                self._db,
                self._bus,
                plugin=self._st.plugin_id,
                task=name,
                values=values,
                host_id=host,
                asked_by=asked_by.id,
            )

    def host_task_result(self, task_id: str) -> dict[str, Any] | None:
        """One of THIS plugin's tasks as it stands now (`state`, `answer`, and with `ok` its
        `version` and `result`), or None (an unknown id, or another plugin's)."""
        with self._core_write("host_task_result"):  # it expires old tasks first: a write
            return host_tasks.result_of(self._db, self._st.plugin_id, task_id)

    def http(self) -> httpx.Client:
        """An HTTP client that reaches only the hosts declared in plugin.json."""
        return plugin_client(
            self._st.plugin_id,
            list(self._st.reviewed.hosts),
            self._transport,
            lambda message: core_refusal(self._st, message),
        )

    def every(self, seconds: int, fn: Callable[[], None]) -> None:
        """Run `fn()` every `seconds` (60 to 86400), called from `register(ctx)`. The timer is
        started by the loader after every plugin loaded, and stops with the app. `fn` is plain
        sync code (the database is synchronous): it runs in a worker thread, one run at a time."""
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise core_refusal(
                self._st, f"plugin {self._st.plugin_id}: ctx.every takes a whole number of seconds"
            )
        if not EVERY_MIN_SECONDS <= seconds <= EVERY_MAX_SECONDS:
            raise core_refusal(
                self._st,
                f"plugin {self._st.plugin_id}: ctx.every runs at most once a minute and at least"
                " once a day"
                f" ({EVERY_MIN_SECONDS} to {EVERY_MAX_SECONDS} seconds), not {seconds}",
            )
        if not callable(fn):
            raise core_refusal(
                self._st, f"plugin {self._st.plugin_id}: ctx.every takes a function to call"
            )
        if len(self.timers) >= EVERY_MAX_PER_PLUGIN:
            raise core_refusal(
                self._st, f"plugin {self._st.plugin_id}: at most {EVERY_MAX_PER_PLUGIN} timers"
            )
        self.timers.append((seconds, fn))


class PluginContext(ContextBase):
    """The SDK 1 context: everything `ContextBase` gives, plus `ctx.on_unload` and the names CL-768
    removed (a refusal in words, for a plugin made for the older SDK). Its behaviour is exactly what
    `PluginContext` was before it was split. Its database is open from the start."""

    _SHUT_UNTIL_OPENED = False

    def __init__(
        self,
        manifest: PluginManifest,
        db: Database,
        bus: Bus,
        router: APIRouter,
        secret: Callable[[str], str | None],
        transport: httpx.BaseTransport | None = None,
        feature_states: FeatureStateStore | None = None,
    ) -> None:
        super().__init__(manifest, db, bus, router, secret, transport, feature_states)
        self.undo: list[Callable[[], None]] = []

    @property
    def in_register(self) -> bool:
        """True while the loader runs this plugin's `register(ctx)` (CL-768: a name the SDK removed
        refuses with `sdk_removed` there). Read-only: the window is the loader's."""
        return self._in_register

    def on_unload(self, undo: Callable[[], None]) -> None:
        self.undo.append(undo)

    def usable_machine(self, *_: object, **__: object) -> NoReturn:
        """Removed in CL-768: `this_machine()`."""
        self._removed("ctx.usable_machine")

    def usable_machine_from(self, *_: object, **__: object) -> NoReturn:
        """Removed in CL-768: `this_machine()`."""
        self._removed("ctx.usable_machine_from")

    def usable_machines(self, *_: object, **__: object) -> NoReturn:
        """Removed in CL-768: `this_machine()`."""
        self._removed("ctx.usable_machines")

    def machine_label(self, *_: object, **__: object) -> NoReturn:
        """Removed in CL-768: there is one computer, `this_machine()`."""
        self._removed("ctx.machine_label")
