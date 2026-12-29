"""Bootstrap from the seed folder's `{users,agents,projects}.yaml` (CL-26 T48a): the database is the
truth. An install's seed folder is `config/generic`; the repository's root `config/` holds no
register of its own (CL-491.2 PR-2d: the tests' world is `tests/fixtures/seed-world/`).

- **users**: inserted when missing, never touched again (no passwords in the file), at every start;
  a seed folder without `users.yaml` seeds none.
- **projects and agents** are read from the files **once**, to bootstrap a new install:
  - the marker `meta.seed_adopted_at` is present: the files are **not opened**, so a stale or broken
    `projects.yaml`/`agents.yaml` can never block a start, and nothing in them changes a role,
    re-enables
    an agent or moves a lead;
  - no marker and both tables empty (a fresh database): everything is inserted and the marker
    is written in **the same transaction** (a crash in between leaves neither);
  - no marker and the database already holds projects or agents (every install before this
    change): the rows are **adopted unchanged**. The marker is written and nothing is inserted;
    what the files would add is only logged, and `crewhub-seed --import-missing` adds it on
    request (`seed/importer.py`).
- `agent_keys` is never touched, so a revoked key stays revoked.
- A new project's optional `release:` key (scheme, repo, appNote, enabled) goes in with it, once:
  the repo becomes the project's release target in `project_repos` (T44a), with the scheme on it.

the host's Linear team keys (`CHL_LINEAR_TEAMS`, plus `linear.team_keys` of the seed folder's
`links.yaml` when present; none built in, CL-491.2) are refused as project keys: `ABC-1` must
stay a Linear reference.
"""

import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.store import add_account, add_principal
from crewhub_loops.auth.write_catalogue import IDENTITY, Approval
from crewhub_loops.contracts.releases import AppNoteMode, ReleaseRepo, ReleaseScheme
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, inventory, removed_agents, restriction
from crewhub_loops.domain.features import RELEASES
from crewhub_loops.domain.project_rules import validate_project_key, validate_slug
from crewhub_loops.domain.repos import insert_repo, report_backfill, split_full_name
from crewhub_loops.domain.tx import DISPATCH_KEY, Tx, write_tx
from crewhub_loops.domain.write_journal import INSERT, SETUP, authorize, one_row
from crewhub_loops.ids import OWNER_UNSET, PREFIXES, PRINCIPAL_ID_RE, new_id
from crewhub_loops.settings import LEAD_NAME_PATTERN, LEAD_SESSION_PATTERN, Settings
from crewhub_loops.timeutil import now_iso

# `meta`: who decides the lane configuration, the files (the default) or the database: the keys
# are `inventory.AUTHORITY_KEY` and `inventory.AUTHORITY_ORIGIN_KEY`
ADOPTED_KEY = "seed_adopted_at"

log = logging.getLogger(__name__)


class ConfigError(Exception):
    """The seed files are invalid; the message names the file, the field path and the kind of
    problem.

    It never carries a value or an excerpt of a file: a secret pasted into the wrong field must not
    reach a log, a terminal or a bug report through an error message."""


class SeedFileMissingError(ConfigError):
    """A seed file is not in the seed folder. Only `users.yaml` may be missing (CL-491.2 PR-2d): an
    install's users come from its own database, so a folder without the file seeds no user. A
    missing `agents.yaml` or `projects.yaml` still refuses a FRESH bootstrap (a fresh production
    database is a restore, never a bootstrap from files); an existing database never opens them."""


# The only names that may appear in a reported field path: the fields the seed files define. Any
# other component (a mapping key of the file, whatever type YAML made of it) is text from the file
# and is reported as `<key>`; a list index is a number and is safe.
_KNOWN_FIELDS = frozenset(
    {
        "users", "agents", "projects", "id", "displayName", "display_name", "role", "name",
        "session", "slug", "key", "lead", "release", "enabled", "scheme", "repo", "appNote",
        "app_note", "coordinator", "operator", "builder_read",
    }
)  # fmt: skip


_LISTS = frozenset({"users", "agents", "projects"})  # the only places the schema has a list


def _path(loc: tuple[int | str, ...]) -> str:
    """A location as text. A component is shown only when it is (a) one of the files' own field
    names, or (b) an integer right after a TOP-LEVEL list field, where it is a list index. Every
    other component, an integer included, is a mapping key of the file (`invalid_key` reports
    them, and YAML can spell a secret as a number) and shows as `<key>`."""
    shown: list[str] = []
    for i, part in enumerate(loc):
        after_list = (
            i == 1 and loc[0] in _LISTS
        )  # the top level only: a nested key may be named alike
        if isinstance(part, str) and part in _KNOWN_FIELDS:
            shown.append(part)
        elif isinstance(part, int) and not isinstance(part, bool) and after_list:
            shown.append(str(part))
        else:
            shown.append("<key>")
    return ".".join(shown)


def problems(exc: ValidationError) -> str:
    """Field paths and error types of a validation error: never the offending input, and never a
    path component that is not one of the files' own field names (an allowlist, not a filter of
    error types: any error can carry a key of the file in its location, e.g. `invalid_key`)."""
    found: list[str] = []
    for err in exc.errors(include_input=False, include_url=False, include_context=False):
        found.append(f"{_path(err['loc']) or '<top level>'}: {err['type']}")
    return "; ".join(found)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class UserSeed(_Model):
    id: str
    display_name: Annotated[str, Field(alias="displayName", min_length=1, max_length=80)]
    role: Literal["admin", "member"]


class AgentSeed(_Model):
    name: str
    session: Annotated[str, Field(min_length=1, max_length=64)]
    role: Literal["lead", "router", "probe"]
    coordinator: bool = False  # at most one agent: the alert recipient (CL-43 O6a)
    operator: bool = False  # may act as an operator (CL-43 O6a)
    builder_read: bool = (
        False  # the shared read-only builder key (CL-120): a probe with no other authority
    )
    # CL-268: the ONE lead of the generic config, which a fresh database names after
    # CHL_LEAD_NAME, puts in CHL_LEAD_SESSION and flags as the crewhub lead.
    crewhub_lead: bool = False


class ReleaseSeed(_Model):
    """`release: {enabled: true, scheme: date, repo: owner/repo, appNote: crewhub}`.

    `enabled` is the `releases` feature (default off); scheme and repo say how a project releases,
    appNote where its note goes. The scheme belongs to the repo (the release target), so a scheme
    without a repo is refused (`load_config`)."""

    enabled: bool = False
    scheme: ReleaseScheme | None = None
    repo: ReleaseRepo | None = None
    app_note: Annotated[AppNoteMode, Field(alias="appNote")] = "none"


class ProjectSeed(_Model):
    slug: str
    key: str
    name: Annotated[str, Field(min_length=1, max_length=80)]
    lead: str
    session: str | None = None
    release: ReleaseSeed | None = None


class _UsersFile(_Model):
    users: list[UserSeed]


_RESERVED = ("system", "legacy-import", OWNER_UNSET)  # CL-752: and the built-in owner id


class SeedConfig(_Model):
    users: list[UserSeed]
    agents: list[AgentSeed]
    projects: list[ProjectSeed]


def _read(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except FileNotFoundError:
        raise SeedFileMissingError(f"{path.name}: not in the seed folder") from None
    except OSError as exc:
        raise ConfigError(f"{path.name}: cannot be read ({exc.strerror or 'os error'})") from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)  # line and column only: the excerpt is the file
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
        raise ConfigError(f"{path.name}: not valid YAML{where}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: expected a mapping at the top level")
    return data


def linear_team_keys(config_dir: Path) -> frozenset[str]:
    """The host's Linear team keys: `CHL_LINEAR_TEAMS` and the keys under `linear.team_keys` in
    `links.yaml` (T4), if present. None built in (CL-491.2: they are a host's own). A bad
    `CHL_LINEAR_TEAMS` is ignored HERE (the links service refuses it at start, by name)."""
    from crewhub_loops.links.config import env_team_keys

    try:
        keys = set(env_team_keys() or ())
    except ValueError:
        keys = set()
    links = config_dir / "links.yaml"
    if links.exists():
        linear = _read(links).get("linear")
        extra = linear.get("team_keys") if isinstance(linear, dict) else None
        if isinstance(extra, list):
            keys.update(str(k).upper() for k in extra)
    return frozenset(keys)


def _read_users(config_dir: Path) -> Any:
    """The `users` of `users.yaml`, or none when the seed folder has no such file (CL-491.2 PR-2d:
    the repository's root config/ no longer holds one; config/generic still does)."""
    try:
        return _read(config_dir / "users.yaml").get("users")
    except SeedFileMissingError:
        return []


def load_config(config_dir: Path, *, existing_ok: bool = False) -> SeedConfig:
    """`existing_ok`: the files may list projects that already exist (an import, the adoption
    report), so a slug reserved after they were made (`new`) is not an error here;
    `plan_missing` refuses to ADD one."""
    raw = {
        "users": _read_users(config_dir),
        **{name: _read(config_dir / f"{name}.yaml").get(name) for name in ("agents", "projects")},
    }
    try:
        config = SeedConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"invalid seed config: {problems(exc)}") from None
    principals: set[str] = set()
    named = [(f"users.{i}.id", u.id) for i, u in enumerate(config.users)]
    named += [(f"agents.{i}.name", a.name) for i, a in enumerate(config.agents)]
    for where, pid in named:
        if not PRINCIPAL_ID_RE.match(pid) or pid in principals or pid in _RESERVED:
            raise ConfigError(f"bad or duplicate principal id at {where}")
        principals.add(pid)
    if sum(a.coordinator for a in config.agents) > 1:
        raise ConfigError("at most one agent may be the coordinator (agents.*.coordinator)")
    for agent in config.agents:
        if agent.builder_read and (agent.role != "probe" or agent.operator or agent.coordinator):
            raise ConfigError(
                "builder_read is for a probe agent with no other authority (agents.*.builder_read)"
            )
    if sum(a.crewhub_lead for a in config.agents) > 1 or any(
        a.crewhub_lead and a.role != "lead" for a in config.agents
    ):
        raise ConfigError(
            "at most one agent may be the crewhub lead, and it is a lead (agents.*.crewhub_lead)"
        )
    if sum(a.builder_read for a in config.agents) > 1:
        raise ConfigError("at most one agent may be the builder reader (agents.*.builder_read)")
    blocked = linear_team_keys(config_dir)
    slugs: set[str] = set()
    keys: set[str] = set()
    for i, project in enumerate(config.projects):
        at = f"projects.{i}"
        # The shared rules (full match: a trailing newline is not a slug or a key).
        try:
            validate_slug(project.slug, existing=existing_ok)
        except ApiError:
            raise ConfigError(f"bad or reserved project slug at {at}.slug") from None
        if project.slug in slugs:
            raise ConfigError(f"duplicate project slug at {at}.slug")
        try:
            validate_project_key(project.key, blocked, keys)
        except ApiError as exc:
            if exc.code == "key_reserved":
                raise ConfigError(f"project key at {at}.key is a Linear team key") from None
            raise ConfigError(f"bad or duplicate project key at {at}.key") from None
        if project.lead not in principals:
            raise ConfigError(f"unknown lead at {at}.lead")
        if project.release is not None:
            if project.release.repo is None and project.release.scheme is not None:
                raise ConfigError(f"a release scheme needs a repo at {at}.release.repo")
            if project.release.repo is not None:
                try:
                    split_full_name(project.release.repo)
                except ApiError:
                    raise ConfigError(f"bad release repo at {at}.release.repo") from None
        slugs.add(project.slug)
        keys.add(project.key)
    return config


def load_users(config_dir: Path) -> list[UserSeed]:
    """`users.yaml` alone: the users are seeded at every start, whatever the other files hold. A
    seed folder without the file seeds no user (the start goes on)."""
    try:
        users = _UsersFile.model_validate({"users": _read_users(config_dir)}).users
    except ValidationError as exc:
        raise ConfigError(f"invalid seed config: {problems(exc)}") from None
    seen: set[str] = set()
    for i, user in enumerate(users):
        if not PRINCIPAL_ID_RE.match(user.id) or user.id in seen or user.id in _RESERVED:
            raise ConfigError(f"bad or duplicate principal id at users.{i}.id")
        seen.add(user.id)
    return users


@dataclass(frozen=True)
class SeedOutcome:
    """What `seed_all` did with projects and agents: `bootstrapped` (a fresh database), `adopted` (a
    populated one without the marker) or `marked` (the marker was there: files not opened)."""

    mode: str
    projects: int = 0
    agents: int = 0


def _write_marker(conn: sqlite3.Connection, now: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING",
        (ADOPTED_KEY, now, now),
    )


def insert_users(tx: Tx, users: list[UserSeed], now: str, *, action: Approval) -> int:
    added = 0
    for user in users:
        if tx.execute("SELECT 1 FROM principals WHERE id = ?", (user.id,)).fetchone():
            continue
        add_principal(tx, user.id, "user", user.display_name, now)
        add_account(tx, user.id, user.role, None, now)
        restriction.standing_given(tx, user.id, actor_id="system", action=action)
        added += 1
    return added


def insert_agent(tx: Tx, agent: AgentSeed, now: str, *, action: Approval) -> bool:
    """Insert a missing agent; an existing agent is left exactly as it is (role, session, disabled).
    A name that is already a person or the system is a `ConfigError`."""
    existing = tx.execute("SELECT kind FROM principals WHERE id = ?", (agent.name,)).fetchone()
    if existing is not None:
        if existing["kind"] != "agent":
            raise ConfigError(f"agent {agent.name!r} collides with a {existing['kind']}")
        return False
    add_principal(tx, agent.name, "agent", agent.name, now)
    with authorize(tx, IDENTITY, one_row("agents", INSERT, agent.name)):
        tx.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_coordinator, is_operator,"
            " is_builder_reader, is_crewhub_lead) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                agent.name,
                agent.session,
                agent.role,
                int(agent.coordinator),
                int(agent.operator),
                int(agent.builder_read),
                int(agent.crewhub_lead),
            ),
        )
    restriction.standing_given(tx, agent.name, actor_id="system", action=action)
    removed_agents.new_name(tx, agent.name, actor_id="system")
    return True


def insert_project(
    tx: Tx, project: ProjectSeed, now: str, *, action: Approval, actor_id: str = "system"
) -> None:
    """Insert a project at the end of the admin order, with its release settings if it has any."""
    from crewhub_loops.domain import project_access_seed

    sort = tx.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM projects").fetchone()[0]
    project_id = new_id(PREFIXES["project"])
    tx.execute(
        "INSERT INTO projects (id, slug, key, name, lead_id, herdr_session, sort,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            project_id,
            project.slug,
            project.key,
            project.name,
            project.lead,
            project.session,
            sort,
            now,
            now,
        ),
    )
    if project.release is not None:
        _seed_release(tx.conn, project_id, project.release, now)
    project_access_seed.new_project(tx, project_id, actor_id=actor_id, saved=now, action=action)


# A database is only "fresh" enough to be gated when none of these holds a row (a database of an
# earlier install, even one with only an admin, keeps routing).
_STATE_TABLES = ("users", "agents", "projects", "tickets", "dm_threads", "dm_messages")


def installation_data(conn: sqlite3.Connection) -> list[str]:
    """CL-303: the tables that hold MORE rows than a database straight from the migrations does. The
    deferred seed waits for the owner only on a database that holds no installation data at all
    (a host, its keys, a plugin, an audit row, a setting, a person, a lane, anything an install
    writes); the migrations' own defaults (the Claude accounts, the labels, the onboarding steps,
    the global feature defaults, the two system principals, the meta defaults) are what the
    baseline counts, taken from a scratch database made by the same migrations, so a new default row
    in a migration can never make a fresh database look used."""
    from crewhub_loops.db.migrate import migrate  # noqa: PLC0415

    scratch = Database(":memory:")
    with scratch.exclusive(
        "a private in-memory database: its migration and its baseline"
    ) as scratch_conn:
        migrate(scratch_conn)
        tables = [
            str(r[0])
            for r in scratch_conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        used: list[str] = []
        for table in tables:
            have = conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]  # noqa: S608
            base = scratch_conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]  # noqa: S608
            if have > base:
                used.append(table)
    return used


def _holds_nothing(conn: sqlite3.Connection) -> bool:
    # A missing table raises: a renamed table must not silently count as empty.
    return not any(
        conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()  # noqa: S608
        for table in _STATE_TABLES
    )


_ROLES_ON = "The project roles are on: this is the first start of an empty database."
_ROLES_OFF = "The project roles stay off: crewhub is not sure that this database is empty ({why})."


def _why_not_empty(conn: sqlite3.Connection, *, must_know: bool) -> str | None:
    """For the project roles, which go on by themselves only in an EMPTY database: None when nothing
    of an installation is there. What cannot be read is a doubt, and a doubt leaves them off.
    `must_know`: something else hangs on the answer too, so then it stops the start."""
    try:
        used = installation_data(conn)
    except sqlite3.Error as exc:
        if must_know or not conn.in_transaction:  # or SQLite ended it: nothing can be saved
            raise
        return f"whether it is empty could not be read: {type(exc).__name__}"
    return f"something stands in {', '.join(used)}" if used else None


# Names the seed will not give the lead of a fresh database: the system's, the people's
# (`delegations.PROTECTED_NAMES`), the other seeded agents' and the owner's own id.
_LEAD_NAME_TAKEN = (
    frozenset({"system", "legacy-import", "export", "cutover", "builder", "gate-sync"})
    | delegations.PROTECTED_NAMES
)


def check_lead_name(name: str, owner_user_id: str, session: str | None = None) -> None:
    """CL-268: refused at START, before anything is read or written, with one sentence. The name
    and session are held to the patterns of the Settings fields (a caller of `seed_all` cannot
    seed what the env could not), and the name is not one the system, the people or the owner
    keep."""
    if re.fullmatch(LEAD_NAME_PATTERN, name) is None:
        raise ConfigError(
            f"CHL_LEAD_NAME {name!r} is not a name: 2 to 32 of a-z, 0-9 and '-', not starting"
            " with '-'"
        )
    if session is not None and re.fullmatch(LEAD_SESSION_PATTERN, session) is None:
        raise ConfigError(f"CHL_LEAD_SESSION {session!r} is not a herdr session name")
    if (
        name in _LEAD_NAME_TAKEN or name == owner_user_id or name == OWNER_UNSET
    ):  # CL-752: the value
        raise ConfigError(
            f"CHL_LEAD_NAME cannot be {name!r}: that name belongs to the system, to another agent"
            " or to the owner; choose another"
        )


LEAD_PENDING_KEY = (
    "lead_pending"  # `meta`: '1' while a fresh database waits for its lead to be named (CL-303)
)


def defer_lead(config: SeedConfig) -> SeedConfig:
    """CL-303: the config WITHOUT the rows that depend on the lead's name: the `crewhub_lead` agent
    and every project that names it as its lead. The other agents keep the config's placeholder
    session until the lead is named (`domain/setup_lead.py` moves them with the chosen session, as
    `with_chosen_lead` does at once). A config with no `crewhub_lead` row is returned as it is."""
    marked = [a for a in config.agents if a.crewhub_lead]
    if not marked:
        return config
    old = marked[0].name
    return config.model_copy(
        update={
            "agents": [a for a in config.agents if not a.crewhub_lead],
            "projects": [p for p in config.projects if p.lead != old],
        }
    )


def with_chosen_lead(config: SeedConfig, name: str, session: str, *, fresh: bool) -> SeedConfig:
    """A FRESH database's seed (`fresh`: the bootstrap of a database that holds nothing): the
    config's `crewhub_lead` row takes the chosen name and session, and every project that named it
    as its lead follows, so there is one row, one name, no rename later; the other agents of the
    config that sit in the lead's session move to the chosen session with it. A database that is
    not fresh gets the rows as they are, without the flag."""
    marked = [a for a in config.agents if a.crewhub_lead]
    if not marked:
        return config
    old = marked[0].name
    # Every agent the config puts in the lead's ORIGINAL session follows the chosen session (the
    # postman is a lane in the same space as the lead, and a lane write is refused when the
    # session is not the agent's own); an agent the config puts in another session keeps it.
    old_session = marked[0].session
    agents = [
        a.model_copy(update={"name": name, "session": session})
        if a.crewhub_lead
        else a.model_copy(update={"session": session})
        if a.session == old_session
        else a
        for a in config.agents
    ]
    if not fresh:
        agents = [a.model_copy(update={"crewhub_lead": False}) for a in config.agents]
        return config.model_copy(update={"agents": agents})
    # The name must be new in the config it lands in: not another agent's, not a person's (the
    # users file included). Project slugs and keys are not principal ids (a project's lead
    # REFERENCES a principal; no table shares a namespace with `principals`): they cannot clash.
    for other in config.agents:
        if not other.crewhub_lead and other.name == name:
            raise ConfigError(
                f"CHL_LEAD_NAME {name!r} is already the name of another agent in the seed config;"
                " choose another"
            )
    if any(user.id == name for user in config.users):
        raise ConfigError(
            f"CHL_LEAD_NAME {name!r} is already the id of a user in the seed config; choose another"
        )
    projects = [
        p.model_copy(update={"lead": name}) if p.lead == old else p for p in config.projects
    ]
    return config.model_copy(update={"agents": agents, "projects": projects})


def _note_lead_env(conn: sqlite3.Connection, settings: Settings, name: str, session: str) -> None:
    """A database that exists decides: when CHL_LEAD_NAME / CHL_LEAD_SESSION was set explicitly and
    differs from the crewhub lead it has, one line says so and nothing changes."""
    row = conn.execute(
        "SELECT principal_id, herdr_session FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
    ).fetchone()
    if row is None:
        return
    differs = ("lead_name" in settings.model_fields_set and row["principal_id"] != name) or (
        "lead_session" in settings.model_fields_set and row["herdr_session"] != session
    )
    if differs:
        log.info(
            "seed: CHL_LEAD_NAME / CHL_LEAD_SESSION differ from the crewhub lead this database has:"
            " the database decides, nothing was changed"
        )


def seed_all(
    db: Database,
    config_dir: Path,
    dispatch_initial: str | None = None,
    *,
    lead_name: str | None = None,
    lead_session: str | None = None,
) -> SeedOutcome:
    """Seed the users and bootstrap or adopt the projects and agents (see the module docstring).
    Raises `ConfigError` before writing when the files it has to read are invalid.

    `dispatch_initial` (default: `CHL_DISPATCH_INITIAL`, "open"): "gated" makes a FRESH bootstrap
    (no seed marker and no row in users, agents, projects, tickets or the DM tables) write
    `meta.dispatch_enabled = 0` in its transaction. Any other database never gets it touched."""
    settings = Settings()
    if dispatch_initial is None:
        dispatch_initial = settings.dispatch_initial
    chosen_name = settings.lead_name if lead_name is None else lead_name
    chosen_session = settings.lead_session if lead_session is None else lead_session
    # CL-303: nobody named the lead (no argument, no CHL_LEAD_NAME or CHL_LEAD_SESSION in the env):
    # a FRESH database waits for the owner to name it in the web (`POST /api/setup/lead`) instead of
    # taking the defaults. Every environment that sets a name behaves as before.
    # EITHER one given (the name OR the session) means "names set": today's rows. An existing Linux
    # install that sets only CHL_LEAD_SESSION seeds `crewhub-lead` in that session today.
    names_given = (
        lead_name is not None
        or lead_session is not None
        or "lead_name" in settings.model_fields_set
        or "lead_session" in settings.model_fields_set
    )
    check_lead_name(
        chosen_name, settings.owner_user_id, chosen_session
    )  # before anything is read or written
    if dispatch_initial not in ("open", "gated"):
        raise ConfigError("dispatch_initial must be 'open' or 'gated'")
    users = load_users(config_dir)
    report_backfill(db)  # what the project_repos migration skipped, logged once
    now = now_iso()
    outcome: SeedOutcome
    from crewhub_loops.domain import project_access_seed  # import cycle through features

    roles: str | None = None  # what the log says about the project roles; None: nothing to say
    # One `BEGIN IMMEDIATE` decides and writes: two starts at once cannot both see "no marker" and
    # "empty" and then both bootstrap, and a start cannot mark a database another one just filled.
    with write_tx(db) as tx:
        conn = tx.conn
        if conn.execute("SELECT 1 FROM meta WHERE key = ?", (ADOPTED_KEY,)).fetchone() is not None:
            insert_users(tx, users, now, action=SETUP)
            _note_lead_env(conn, settings, chosen_name, chosen_session)
            return SeedOutcome("marked")
        held = conn.execute(
            "SELECT (SELECT count(*) FROM projects) + (SELECT count(*) FROM agents) AS n"
        ).fetchone()
        pristine = held["n"] == 0 and _holds_nothing(conn)  # before the bootstrap inserts anything
        if held["n"] != 0:
            insert_users(tx, users, now, action=SETUP)
            _write_marker(conn, now)
            outcome = SeedOutcome("adopted")
            roles = _ROLES_OFF.format(why="it holds projects or agents")
        else:
            config = load_config(config_dir)  # invalid: raises, and nothing is written
            unnamed = pristine and not names_given and any(a.crewhub_lead for a in config.agents)
            doubt = (
                _why_not_empty(conn, must_know=unnamed)
                if pristine
                else "it holds people, tickets or messages"
            )
            # waits for the owner only when NOTHING of an installation is there (every table)
            deferred = unnamed and doubt is None
            config = (
                defer_lead(config)
                if deferred
                else with_chosen_lead(config, chosen_name, chosen_session, fresh=pristine)
            )
            if doubt is None:  # before the first person, agent and project
                project_access_seed.first_start(tx, now)
                roles = _ROLES_ON
            else:
                roles = _ROLES_OFF.format(why=doubt)
            insert_users(tx, config.users, now, action=SETUP)
            agents = sum(insert_agent(tx, a, now, action=SETUP) for a in config.agents)
            for project in config.projects:
                insert_project(tx, project, now, action=SETUP)
            _write_marker(conn, now)
            if deferred:
                conn.execute(
                    "INSERT INTO meta (key, value, updated_at) VALUES (?, '1', ?)"
                    " ON CONFLICT(key) DO NOTHING",
                    (LEAD_PENDING_KEY, now),
                )
            if pristine:
                # CL-268: a database seeded FRESH (no marker, nothing in any state table) has no
                # inventory files to adopt, so it owns its lanes from the start: the lead road
                # (agent start, lead new, setup) writes a lane row. Written in the same
                # transaction as the marker (a restart reads "marked" first and never gets here),
                # never over a row that is there, never for a database that holds anything.
                conn.execute(
                    "INSERT INTO meta (key, value, updated_at) VALUES (?, 'db', ?)"
                    " ON CONFLICT(key) DO NOTHING",
                    (inventory.AUTHORITY_KEY, now),
                )
                # HOW it became `db`: nobody adopted the host's inventory files
                conn.execute(
                    "INSERT INTO meta (key, value, updated_at) VALUES (?, 'fresh', ?)"
                    " ON CONFLICT(key) DO NOTHING",
                    (inventory.AUTHORITY_ORIGIN_KEY, now),
                )
            if dispatch_initial == "gated" and pristine:
                conn.execute(
                    "INSERT INTO meta (key, value, updated_at) VALUES (?, '0', ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = '0', updated_at = excluded.updated_at",
                    (DISPATCH_KEY, now),
                )
            outcome = SeedOutcome("bootstrapped", projects=len(config.projects), agents=agents)
    if roles is not None:  # saved: a start that was broken off says nothing
        if roles == _ROLES_ON:
            log.info(roles)
        else:  # a command shows only what is a warning or worse
            log.warning(roles)
    if outcome.mode == "adopted":
        _report_adoption(db, config_dir)
    return outcome


def _report_adoption(db: Database, config_dir: Path) -> None:
    """Log what the files hold that the database lacks. A broken file is a warning, not an error."""
    from crewhub_loops.seed.importer import (
        plan_missing,  # noqa: PLC0415  (importer builds on this module)
    )

    try:
        plan = plan_missing(db, load_config(config_dir, existing_ok=True))
    except ConfigError as exc:
        # the class only (CL-450): a field path is the person's own key; `crewhub-seed` prints the
        # full sentence in a terminal
        log.warning(
            "seed adoption: the project and agent files are not read (%s)", type(exc).__name__
        )
        return
    log.info(
        "seed adoption: existing projects and agents kept unchanged; %d project(s) and %d agent(s) "
        "in the files are not in the database (crewhub-seed --import-missing adds them)",
        len(plan.projects),
        len(plan.agents),
    )


def _seed_release(conn: sqlite3.Connection, project_id: str, seed: ReleaseSeed, now: str) -> None:
    """Put the release settings and the `releases` flag in; the project is then marked as seeded.
    The repo goes to `project_repos` as the release target, the scheme with it."""
    conn.execute(
        "UPDATE projects SET app_note = ?, release_seeded_at = ? WHERE id = ?",
        (seed.app_note, now, project_id),
    )
    if seed.repo is not None:
        owner, name = split_full_name(seed.repo)
        insert_repo(
            conn,
            project_id,
            owner=owner,
            name=name,
            now=now,
            release_scheme=seed.scheme,
            is_release_target=True,
        )
    if seed.enabled:
        conn.execute(
            "INSERT OR IGNORE INTO project_features (project_id, key, value, revision, updated_at,"
            " updated_by) VALUES (?, ?, 'true', 1, ?, 'system')",
            (project_id, RELEASES, now),
        )
