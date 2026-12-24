"""Board seed (PLAN §6): feature tickets from `config/seed/features.yaml`.

Idempotent by `(project, seedId)`: a ticket that exists is left alone (edits on the board win, a
moved or renamed seed ticket is never reset). New ones are created as `system`, so they route
nowhere. Run at start-up and by `crewhub-seed features <file> [--dry-run]`.

    acme-press:                       # project slug
      - seedId: acme-press-orders     # stable, unique within the project
        title: Orders overview
        body: |                    # Markdown
          - [ ] list view
        status: planned            # default backlog
        labels: [orders]           # created in the project when missing
"""

import argparse
import logging
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from crewhub_loops import backup_gate, has_run, owner_lock
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.common import Kind, Priority, Status
from crewhub_loops.db.connection import Database
from crewhub_loops.db.drain import DrainRequired
from crewhub_loops.db.migrate import SchemaNewer, exit_newer
from crewhub_loops.domain import journal_days
from crewhub_loops.domain.labels import (
    DEFAULT_LABEL_COLOR,
    create_label,
    global_label,
    is_reserved,
)
from crewhub_loops.domain.projects import get_project
from crewhub_loops.domain.tickets import FEATURE_SEED_PATTERN, create_ticket_in_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.richtext.markdown_in import markdown_to_sanitized
from crewhub_loops.richtext.sanitize import RichTextError, to_api_error
from crewhub_loops.seed.config_loader import ConfigError, problems
from crewhub_loops.seed.importer import import_missing, plan_readonly
from crewhub_loops.settings import Settings

logger = logging.getLogger(__name__)

SEED_ACTOR = "system"
DEFAULT_FILE = "seed/features.yaml"


class SeedFeature(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    seed_id: str = Field(alias="seedId", pattern=FEATURE_SEED_PATTERN)
    title: str = Field(min_length=1, max_length=200)
    body: str = ""
    status: Status = "backlog"
    kind: Kind = "feature"
    priority: Priority = "normal"
    labels: list[str] = []


@dataclass
class SeedReport:
    created: list[str] = field(default_factory=list)  # "<slug>/<seedId>"
    existing: list[str] = field(default_factory=list)
    unknown_projects: list[str] = field(default_factory=list)
    archived_projects: list[str] = field(default_factory=list)  # skipped: read-only

    def summary(self) -> str:
        return (
            f"created {len(self.created)}, already present {len(self.existing)}, "
            f"unknown projects {len(self.unknown_projects)}, "
            f"archived projects {len(self.archived_projects)}"
        )


def load_features(path: Path) -> dict[str, list[SeedFeature]]:
    """Parse and validate the file; raises `ValueError` naming the project and the problem."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:  # its message quotes the file: say only that it is not YAML
        raise ValueError(f"{path}: not valid YAML") from None
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a mapping of project slug to a list of features")
    out: dict[str, list[SeedFeature]] = {}
    for slug, items in raw.items():
        if not isinstance(items, list):
            raise ValueError(f"{path}: {slug}: expected a list")
        try:
            features = [SeedFeature.model_validate(item) for item in items]
        except ValidationError as exc:
            raise ValueError(f"{path}: {slug}: {problems(exc)}") from None
        ids = [f.seed_id for f in features]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{path}: {slug}: duplicate seedId")
        out[str(slug)] = features
    return out


def _label_ids(db: Database, slug: str, names: Sequence[str], *, create: bool) -> list[str]:
    project = get_project(db, slug)
    ids: list[str] = []
    for name in names:
        if is_reserved(
            name
        ):  # the system's names are the global labels: found, never created per project
            row = global_label(db, name)
            if row is not None:
                ids.append(str(row["id"]))
            continue
        row = db.query_one(
            "SELECT id FROM labels WHERE name = ? AND (project_id = ? OR project_id IS NULL)"
            " ORDER BY project_id IS NULL LIMIT 1",
            (name, project["id"]),
        )
        if row is None and create:
            row = create_label(db, name=name, color=DEFAULT_LABEL_COLOR, project_slug=slug)
        if row is not None:
            ids.append(str(row["id"]))
    return ids


def seed_features(
    db: Database, path: Path, *, bus: Bus | None = None, dry_run: bool = False
) -> SeedReport:
    """Create the missing seed tickets. Within a project the file order is the column order."""
    report = SeedReport()
    for slug, features in load_features(path).items():
        try:
            project = get_project(db, slug)
        except ApiError:
            report.unknown_projects.append(slug)
            continue
        if project["archived_at"] is not None:
            # An archived project is read-only: skipped before any label or ticket is made.
            report.archived_projects.append(slug)
            continue
        missing: list[SeedFeature] = []
        for feature in features:
            exists = db.query_one(
                "SELECT 1 FROM tickets WHERE project_id = ? AND seed_id = ?",
                (project["id"], feature.seed_id),
            )
            (report.existing if exists else report.created).append(f"{slug}/{feature.seed_id}")
            if not exists:
                missing.append(feature)
        if dry_run:
            continue
        # a new ticket goes to the top of its column: create the last one first
        for feature in reversed(missing):
            try:
                sanitized = markdown_to_sanitized(feature.body) if feature.body.strip() else None
            except RichTextError as exc:
                raise to_api_error(exc) from exc
            labels = _label_ids(db, slug, feature.labels, create=True)
            with write_tx(db, bus) as tx:
                create_ticket_in_tx(
                    tx,
                    creation_road="feature_seed",
                    actor_id=SEED_ACTOR,
                    project=slug,
                    title=feature.title,
                    body=None if sanitized is None else sanitized.envelope,
                    body_text="" if sanitized is None else sanitized.body_text,
                    kind=feature.kind,
                    priority=feature.priority,
                    status=feature.status,
                    label_ids=labels,
                    seed_id=feature.seed_id,
                )
    return report


def _safe(exc: Exception) -> str:
    """What a CLI error may say: names, field paths and error kinds, never a value or an excerpt."""
    if isinstance(exc, ConfigError | ValueError | ApiError):
        return str(exc)
    if isinstance(exc, DrainRequired):
        # ids, states and lane names of the blocking actions and what to do: no value, no excerpt
        return str(exc)
    if isinstance(exc, OSError):
        return exc.strerror or "os error"
    if isinstance(exc, yaml.YAMLError):
        return "not valid YAML"
    return type(exc).__name__


def _import_missing(dry_run: bool) -> int:
    """`crewhub-seed --import-missing [--dry-run]`: insert the projects and agents the YAML files
    hold and the database lacks (never an update, a re-enable or an unarchive)."""
    settings = Settings()
    try:
        if dry_run:  # read-only: no migration, no new database file
            plan = plan_readonly(settings.db_path, settings.config_dir)
        else:
            owner_lock.hold_for_tool(settings)  # CL-536: the service profile: never beside the API
            db = has_run.open_database(settings)
            try:
                # CL-444: this command may create the database; CL-536: behind the backup gate
                with db.exclusive("command line: the gated migration, one process") as conn:
                    backup_gate.migrate(conn, settings)
                journal_days.command_begins(db)
                plan = import_missing(db, settings.config_dir)
            finally:
                journal_days.command_ends(db)
                db.close()
    except SchemaNewer as exc:  # CL-292: refused before any write, exit 3
        exit_newer(exc)
    except (owner_lock.OwnerLockError, backup_gate.BackupGateRefused) as exc:  # CL-536
        print(f"crewhub-seed: {exc}", file=sys.stderr)
        return 6
    except has_run.NotThere as exc:  # CL-962
        print(f"crewhub-seed: {exc}", file=sys.stderr)
        return has_run.EXIT_NOT_THERE
    except (
        ConfigError,
        DrainRequired,
        ValueError,
        ApiError,
        OSError,
        sqlite3.Error,
        yaml.YAMLError,
    ) as exc:
        print(f"crewhub-seed: {_safe(exc)}", file=sys.stderr)
        return 1
    verb = "would add" if dry_run else "added"
    prefix = "dry run: " if dry_run else ""
    print(f"{prefix}{verb} {len(plan.projects)} project(s) and {len(plan.agents)} agent(s)")
    for line in plan.lines():
        print(f"  {line}", file=sys.stderr if line.startswith("conflict") else sys.stdout)
    return 1 if plan.conflicts else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crewhub-seed")
    parser.add_argument(
        "--import-missing",
        action="store_true",
        help="add the projects and agents of the YAML files that the database lacks",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="with --import-missing: list, write nothing"
    )
    sub = parser.add_subparsers(dest="command")
    cmd = sub.add_parser("features", help="seed feature tickets from a YAML file")
    cmd.add_argument("file", type=Path)
    cmd.add_argument(
        "--dry-run", action="store_true", dest="features_dry_run", help="report only, write nothing"
    )
    args = parser.parse_args(argv)
    if args.import_missing:
        if args.command is not None:
            parser.error("--import-missing does not take a command")
        return _import_missing(args.dry_run)
    if args.command != "features":
        parser.error("a command (features) or --import-missing is required")
    if args.dry_run:
        parser.error("--dry-run goes after the command: crewhub-seed features FILE --dry-run")

    settings = Settings()
    try:
        owner_lock.hold_for_tool(settings)  # CL-536: the service profile: never beside the API
        db = has_run.open_database(settings)
    except owner_lock.OwnerLockError as exc:
        print(f"crewhub-seed: {exc}", file=sys.stderr)
        return 6
    except has_run.NotThere as exc:  # CL-962
        print(f"crewhub-seed: {exc}", file=sys.stderr)
        return has_run.EXIT_NOT_THERE
    except SchemaNewer as exc:  # CL-292: refused before any write, exit 3
        exit_newer(exc)
    try:
        # CL-444: this command may create the database; CL-536: behind the backup gate
        with db.exclusive("command line: the gated migration, one process") as conn:
            backup_gate.migrate(conn, settings)
        journal_days.command_begins(db)
        report = seed_features(db, args.file, dry_run=args.features_dry_run)
    except backup_gate.BackupGateRefused as exc:  # CL-536: no backup proof, no migration
        print(f"crewhub-seed: {exc}", file=sys.stderr)
        return 6
    except (DrainRequired, ValueError, ApiError, OSError, yaml.YAMLError) as exc:
        print(f"crewhub-seed: {_safe(exc)}", file=sys.stderr)
        return 1
    finally:
        journal_days.command_ends(db)
        db.close()
    prefix = "dry run: " if args.features_dry_run else ""
    print(prefix + report.summary())
    for name in report.unknown_projects:
        print(f"unknown project: {name}", file=sys.stderr)
    return 1 if report.unknown_projects else 0


if __name__ == "__main__":
    raise SystemExit(main())
