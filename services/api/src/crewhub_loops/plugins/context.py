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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, NoReturn

import httpx
from fastapi import APIRouter

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import comments, feature_enablement, host_tasks
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.hosts import working_host
from crewhub_loops.domain.projects import get_project, get_project_by_id, require_active_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.http import plugin_client
from crewhub_loops.plugins.migrations import prefix_of
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

EVERY_MIN_SECONDS = 60
EVERY_MAX_SECONDS = 86400
EVERY_MAX_PER_PLUGIN = 4

_WRITE = re.compile(
    r"""^\s*(?:insert\s+(?:or\s+\w+\s+)?into|replace\s+into|update(?:\s+or\s+\w+)?|delete\s+from)\s+["`\[]?([\w.]+)""",
    re.I,
)

# CL-877: a write that sits INSIDE a statement a read method was given (`UPDATE ... RETURNING`, a
# `WITH ... DELETE`). The statement is read after its string literals and comments are taken out and
# after `ON CONFLICT DO UPDATE SET` (an upsert of the statement's own table) is taken out, so a
# word in a text or a column named `updated_at` never counts.
_LITERAL = re.compile(r"'(?:[^']|'')*'")
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_UPSERT = re.compile(r"\bdo\s+update\s+set\b", re.I)
_WRITE_ANYWHERE = re.compile(
    r"""\b(?:insert\s+(?:or\s+\w+\s+)?into|replace\s+into|update(?:\s+or\s+\w+)?|delete\s+from)\s+["`\[]?([\w.]+)""",
    re.I,
)


def _write_targets(sql: str) -> list[str]:
    """The tables a statement writes to, wherever in the statement the write sits."""
    bare = _COMMENT.sub(" ", _LITERAL.sub("''", sql))
    return _WRITE_ANYWHERE.findall(_UPSERT.sub(" ", bare))


# CL-768: what a plugin made for the older SDK meets when it calls a name that was removed (crewhub
# runs on one computer). The sentence is fixed: no value of the plugin's own is in it.
REMOVED_SENTENCE = "This plugin is made for an older crewhub: update it"


def _in_own_tables(prefix: str, name: str) -> bool:
    """A table name (no schema dot) that begins with the plugin's own prefix `p_<id>_`: the rule of
    the plugin's writes."""
    return "." not in name and name.startswith(prefix)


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


class OwnTables:
    """A write transaction of a plugin: reads anywhere, writes only `p_<id>_...` tables."""

    def __init__(self, tx: Tx, plugin_id: str) -> None:
        self._tx = tx
        self._plugin_id = plugin_id
        self._prefix = prefix_of(plugin_id)

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Cursor:
        found = _WRITE.match(sql)
        name = found.group(1) if found is not None else ""
        if found is None or not _in_own_tables(self._prefix, name):
            raise PluginError(
                f"plugin {self._plugin_id}: a write holds INSERT, UPDATE or DELETE"
                f" of a table named {self._prefix}... only"
            )
        return self._tx.execute(sql, params)

    def _held_to_own_tables(self, sql: str) -> None:
        """CL-877: a read method holds the same rule as `execute`: a statement that writes (and
        returns rows, `UPDATE ... RETURNING`) may write to the plugin's own tables only."""
        if any(not _in_own_tables(self._prefix, name) for name in _write_targets(sql)):
            raise PluginError(
                f"plugin {self._plugin_id}: a statement that writes holds a table named"
                f" {self._prefix}... only"
            )

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        self._held_to_own_tables(sql)
        return self._tx.query(sql, params)

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        self._held_to_own_tables(sql)
        return self._tx.query_one(sql, params)


class ContextBase:
    """What a plugin context gives under every SDK: the router, the readers and writers, the
    helpers, the timers and the secret handle. Two private facts about WHEN, both set by the loader
    and never by a plugin's own call: the registration window (`registering()`: `in_register` is
    true only inside it, and it closes in a `finally`), and whether the database is open yet.
    `SHUT_UNTIL_OPENED` is the policy of a class: a context that starts with the database shut
    (the SDK 2 contexts of S3: they register BEFORE their migrations ran) refuses every database
    road, `ctx.secret` included, until the loader calls `_open_database()` after the plugin was
    validated and migrated. An SDK 1 context starts open: its migrations ran before `register`."""

    SHUT_UNTIL_OPENED = True  # a base context starts shut; `PluginContext` (SDK 1) starts open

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
        self.id = manifest.id
        # CL-852 (S3): who is switched on where is read through the feature state store; a context
        # built without the app's own (a test) gets one of its own, which checks as it reads
        self._states = feature_states if feature_states is not None else FeatureStateStore()
        # bound at load to this plugin's id and declared names (secrets.py); it reads the secret
        # store's own database handle, so `ctx.secret` goes through the same gate as every road
        self._secret = secret
        self._transport = transport
        self.manifest = manifest
        self.router = router
        self._database = db  # reached only through `_db` (the one gate), see below
        self._bus = bus
        self.timers: list[tuple[int, Callable[[], None]]] = []  # started by the loader (CL-501 S2)
        self._registering = False  # true only inside `registering()` (CL-768's `in_register`)
        self._shut = self.SHUT_UNTIL_OPENED
        self._warned: set[str] = set()

    @property
    def in_register(self) -> bool:
        """True while the loader runs this plugin's `register(ctx)` (CL-768: a name the SDK removed
        refuses with `sdk_removed` there). Read-only: the window is the loader's."""
        return self._registering

    @contextmanager
    def registering(self) -> Iterator[None]:
        """The loader's registration window: open for exactly the call of `register(ctx)`, closed
        in a `finally` whatever happens inside."""
        self._registering = True
        try:
            yield
        finally:
            self._registering = False

    def _open_database(self) -> None:
        """The loader's, once the plugin was validated and its migrations ran (S3). Nothing a
        plugin does reaches this: it is not part of the SDK's names."""
        self._shut = False

    def _gate(self) -> None:
        """Called before EVERY use of the database. While the database is shut it refuses here, in
        one place, for every name present and future (a plugin that registered before its tables
        exist must not touch the database, so the start stops with `hooks_invalid`)."""
        if self._shut:
            raise PluginError(
                f"plugin {self.id}: the database is not open yet: use it in a route or a timer,"
                " not while register(ctx) runs",
                reason="hooks_invalid",
                plugin=self.id,
            )

    def secret(self, name: str) -> str | None:
        """The value of a secret this plugin declares (a human admin set it on the Settings
        screen), None when it is not set or cannot be opened; any other name is refused. It reads
        the secret store, so it passes the same gate as every database road."""
        self._gate()
        return self._secret(name)

    @property
    def _db(self) -> Database:
        """The database, the ONLY way a context reaches it (a test reads the source for any other
        use of `_database`)."""
        self._gate()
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
                self.id,
                name,
            )
        if self.in_register:
            raise PluginError(
                f"plugin {self.id}: {REMOVED_SENTENCE} (it uses {name}, removed in CL-768)",
                reason="sdk_removed",
                plugin=self.id,
            )
        raise ApiError("conflict", REMOVED_SENTENCE, {"plugin": self.id, "removed": name})

    @property
    def read(self) -> Reader:
        return self._db

    @contextmanager
    def write(self) -> Iterator[OwnTables]:
        with write_tx(self._db, self._bus) as tx:
            yield OwnTables(tx, self.id)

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

    def comment(self, ref: str, *, actor_id: str, text: str) -> sqlite3.Row:
        """One comment on a ticket, as `actor_id`, through the comment function (never a table
        write). CL-624: a plugin's text is COMPOSED by its code (the hello plugin copies a stored
        greeting into it): redacted first (`agent_validation.redact_copied`)."""
        body, body_text = comments.plugin_text_envelope(text)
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
            for r in feature_enablement.enabled_in(self._db, self._states, self.id, limit)
        ]

    def enabled_by(self, project_id: str) -> str | None:
        """Who switched THIS plugin on (or last changed it) for the project, enabled or not; None
        when there is no row. CL-713."""
        return feature_enablement.enabled_by(self._db, self._states, project_id, self.id)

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
        host = host_tasks.plugin_ask_host(
            self._db,
            plugin=self.id,
            declared=self.manifest.host_tasks,
            task=name,
            is_human=asked_by.is_human,
            host=host,
        )
        return host_tasks.ask(
            self._db,
            self._bus,
            plugin=self.id,
            task=name,
            values=values,
            host_id=host,
            asked_by=asked_by.id,
        )

    def host_task_result(self, task_id: str) -> dict[str, Any] | None:
        """One of THIS plugin's tasks as it stands now (`state`, `answer`, and with `ok` its
        `version` and `result`), or None (an unknown id, or another plugin's)."""
        return host_tasks.result_of(self._db, self.id, task_id)

    def http(self) -> httpx.Client:
        """An HTTP client that reaches only the hosts declared in plugin.json."""
        return plugin_client(self.id, self.manifest.hosts, self._transport)

    def every(self, seconds: int, fn: Callable[[], None]) -> None:
        """Run `fn()` every `seconds` (60 to 86400), called from `register(ctx)`. The timer is
        started by the loader after every plugin loaded, and stops with the app. `fn` is plain
        sync code (the database is synchronous): it runs in a worker thread, one run at a time."""
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise PluginError(f"plugin {self.id}: ctx.every takes a whole number of seconds")
        if not EVERY_MIN_SECONDS <= seconds <= EVERY_MAX_SECONDS:
            raise PluginError(
                f"plugin {self.id}: ctx.every runs at most once a minute and at least once a day"
                f" ({EVERY_MIN_SECONDS} to {EVERY_MAX_SECONDS} seconds), not {seconds}"
            )
        if not callable(fn):
            raise PluginError(f"plugin {self.id}: ctx.every takes a function to call")
        if len(self.timers) >= EVERY_MAX_PER_PLUGIN:
            raise PluginError(f"plugin {self.id}: at most {EVERY_MAX_PER_PLUGIN} timers")
        self.timers.append((seconds, fn))


class PluginContext(ContextBase):
    """The SDK 1 context: everything `ContextBase` gives, plus `ctx.on_unload` and the names CL-768
    removed (a refusal in words, for a plugin made for the older SDK). Its behaviour is exactly what
    `PluginContext` was before it was split. Its database is open from the start."""

    SHUT_UNTIL_OPENED = False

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
