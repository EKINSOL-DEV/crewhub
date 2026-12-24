"""Milestone rows to DTOs (CL-37): summaries batched per page, the full milestone with its
description."""

import sqlite3
from collections.abc import Sequence
from typing import Any

from crewhub_loops.api.serializers import Lookup, body_out
from crewhub_loops.contracts.milestones import Milestone, MilestoneSummary
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.milestones import milestone_key, today, zone


def _summary_fields(row: sqlite3.Row, lookup: Lookup) -> dict[str, Any]:
    project = lookup.project(str(row["project_id"]))
    return {
        "id": row["id"],
        "key": milestone_key(project.key, int(row["number"])),
        "number": row["number"],
        "title": row["title"],
        "state": row["state"],
        "project": project,
        "target_date": row["target_date"],
        "position": row["position"],
        "owner": lookup.principal(row["owner_id"]),
        "owner_off": lookup.off(row["owner_id"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
        "archived_at": row["archived_at"],
        "revision": row["revision"],
        "zone": str(zone()),
        "today": today(),
    }


def milestone_summaries(reader: Reader, rows: Sequence[sqlite3.Row]) -> list[MilestoneSummary]:
    lookup = Lookup(reader)
    return [MilestoneSummary(**_summary_fields(row, lookup)) for row in rows]


def milestone_out(reader: Reader, row: sqlite3.Row) -> Milestone:
    """The full milestone: the summary, the description (envelope and Markdown) and the people."""
    lookup = Lookup(reader)
    envelope, markdown = body_out(row["description_json"])
    return Milestone(
        **_summary_fields(row, lookup),
        description=envelope,  # type: ignore[arg-type]
        description_markdown=markdown,
        created_by=lookup.require_principal(str(row["created_by"])),
        archived_by=lookup.principal(row["archived_by"]),
    )
