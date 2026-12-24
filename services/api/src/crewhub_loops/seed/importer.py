"""`crewhub-seed --import-missing [--dry-run]` (CL-26 T48a): add what the YAML files hold and the
database lacks.

An operator's explicit action on the host; nothing runs it implicitly. It only ever **inserts**:

- a project whose slug **and** key are both absent (a project where only one of them is taken is a
  conflict: listed, not inserted);
- an agent whose name is absent (a name that is a person or the system is a conflict).

It never updates a row, re-enables an agent or unarchives a project, and it never touches
`agent_keys`. A project's lead must be an enabled lead agent once the agents are in (else a
conflict).
`--dry-run` lists the same plan and writes nothing. The files are validated as a whole first
(`load_config`), like a fresh bootstrap, so a bad file writes nothing.
"""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import SchemaNewer, current_version, discover, newer_allowed
from crewhub_loops.domain.common import Reader, require_lead_agent
from crewhub_loops.domain.project_rules import RESERVED_SLUGS
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import SETUP
from crewhub_loops.seed.config_loader import (
    AgentSeed,
    ConfigError,
    ProjectSeed,
    SeedConfig,
    insert_agent,
    insert_project,
    load_config,
)
from crewhub_loops.timeutil import now_iso


@dataclass
class ImportPlan:
    projects: list[ProjectSeed] = field(default_factory=list)
    agents: list[AgentSeed] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"project {p.slug} ({p.key})" for p in self.projects]
        out += [f"agent {a.name} ({a.role})" for a in self.agents]
        out += [f"conflict: {c}" for c in self.conflicts]
        return out


def _lead_ok(reader: Reader, lead: str, new_agents: dict[str, str]) -> bool:
    """A lead is an enabled agent with the role `lead`: judged on the database's own row, or, for an
    agent this import adds, on the role the file gives it (a person, a router, a probe, the system
    and a disabled agent are refused, like `PATCH /api/projects/{slug}`)."""
    if lead in new_agents:
        return new_agents[lead] == "lead"
    try:
        require_lead_agent(reader, lead)
    except ApiError:
        return False
    return True


def plan_missing(reader: Reader, config: SeedConfig) -> ImportPlan:
    """What an import would add, and what it would refuse. Reads only."""
    plan = ImportPlan()
    known = {str(r["id"]): str(r["kind"]) for r in reader.query("SELECT id, kind FROM principals")}
    new_agents: dict[str, str] = {}  # name -> role, of the agents this import would add
    for agent in config.agents:
        kind = known.get(agent.name)
        if kind is None:
            plan.agents.append(agent)
            new_agents[agent.name] = agent.role
        elif kind != "agent":
            plan.conflicts.append(f"agent {agent.name!r} is a {kind}")
    for project in config.projects:
        by_slug = reader.query_one("SELECT key FROM projects WHERE slug = ?", (project.slug,))
        by_key = reader.query_one("SELECT slug FROM projects WHERE key = ?", (project.key,))
        if by_slug is None and by_key is None:
            if (
                project.slug in RESERVED_SLUGS
            ):  # an existing one is grandfathered above; a new one is refused
                plan.conflicts.append(f"project {project.slug!r}: the slug is reserved")
            elif not _lead_ok(reader, project.lead, new_agents):
                plan.conflicts.append(
                    f"project {project.slug!r}: lead {project.lead!r} is not an enabled lead agent"
                )
            else:
                plan.projects.append(project)
        elif by_slug is None or by_key is None or by_slug["key"] != project.key:
            plan.conflicts.append(
                f"project {project.slug!r} ({project.key}): the slug or the key is taken"
            )
    return plan


def import_missing(db: Database, config_dir: Path, *, dry_run: bool = False) -> ImportPlan:
    """Insert (or, with `dry_run`, only list) the missing agents and projects in one transaction."""
    config = load_config(config_dir, existing_ok=True)
    now = now_iso()
    with write_tx(db) as tx:
        plan = plan_missing(tx, config)
        if dry_run:
            return plan
        for agent in plan.agents:
            insert_agent(tx, agent, now, action=SETUP)
        for project in plan.projects:
            insert_project(tx, project, now, action=SETUP)
    return plan


def plan_readonly(db_path: Path, config_dir: Path) -> ImportPlan:
    """`--dry-run` for the operator: the plan against the database file as it is, and nothing else.

    The file is opened read-only (`mode=ro`), so a missing database is an error rather than a new
    empty file, and nothing is migrated: a database that is not at the schema this build knows
    (older: the API has not migrated it yet; newer: another build wrote it) is refused, because the
    plan would be read from tables this code does not expect."""
    config = load_config(config_dir, existing_ok=True)
    if not db_path.is_file():
        raise ConfigError(f"{db_path.name}: no such database (a dry run never creates one)")
    # `as_uri` percent-encodes the path: `#`, `?` and `%` in a directory name are names, not syntax
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        known = current_version(conn)
        wanted = discover()[-1][0]
        if known > wanted and not newer_allowed():
            raise SchemaNewer(known, wanted)  # CL-292: the one sentence, exit 3 (not a ConfigError)
        if known != wanted:
            raise ConfigError(
                f"the database is at schema {known}, this build expects {wanted}: "
                "start the API (it migrates) or use the matching build; a dry run does not migrate"
            )
        return plan_missing(Tx(conn), config)
    finally:
        conn.close()
