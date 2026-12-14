"""Owner-controlled source transition. No shell, host writes, or automatic cutover.

Approval binds a generation, its diff, inventory snapshot and the owner's offline
rehearsal attestation. Activation is a separate deliberate request. Host facts are
attested by the owner: the server cannot prove a local service was stopped.
"""

import json
from datetime import timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import export as ex
from crewhub_loops.domain import inventory as inv
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso, parse_iso

REVISION_KEY = "lanes_cutover_revision"


APPROVAL_KEY = "lanes_cutover_approval"
SCRIPTS = ("herdr-restore-agents.sh", "herdr-fix-plugin-panes.sh")


def digest(value: object) -> str:
    return ex.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")))


def require_owner(reader: Reader, actor_id: str, owner_user_id: str) -> None:
    # Do not accept an agent key, another admin, or an acting-for delegation.
    if not owner_user_id or actor_id != owner_user_id:
        raise ApiError("owner_only", "Only the owner may change inventory authority")
    ex.require_access(reader, actor_id, is_admin=True, owner_user_id=owner_user_id)


def authority(reader: Reader) -> str:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (inv.AUTHORITY_KEY,))
    return "files" if row is None else str(row["value"])


def _binding(reader: Reader, generation: str, now: str) -> dict[str, Any]:
    got = ex.get(reader, generation)
    info, diff = got["generation"], got["diff"]
    if info["authority"] != "files" or got.get("files") is None:
        raise ApiError("conflict", "Approval needs a retained export made while files decide")
    if diff.get("equivalent") is not True or diff.get("problems") or diff.get("semantic"):
        raise ApiError("export_mismatch", "All policy must be data and the export equivalent")
    return {
        "generation": generation,
        "diffHash": digest(diff),
        "checksums": info["checksums"],
        "sources": info["sources"],
        "inventoryHash": digest(ex.snapshot(ex.load(reader, now))),
    }


def revision(reader: Reader) -> int:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (REVISION_KEY,))
    return 0 if row is None else int(row["value"])


def advance(reader: Tx, expected: int, now: str) -> int:
    if revision(reader) != expected:
        raise ApiError("version_conflict", "Cutover revision changed")
    reader.execute(
        "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
        (REVISION_KEY, str(expected + 1), now),
    )
    return expected + 1


def plugin_hash(text: str) -> str:
    if len(text.encode()) > ex.MAX_BYTES:
        raise ApiError("validation_error", "Plugin manifest is too large")
    return ex.sha256(text)


def status(db: Database, actor_id: str, *, owner_user_id: str) -> dict[str, Any]:
    with db.write() as conn:
        reader = Tx(conn)
        require_owner(reader, actor_id, owner_user_id)
        row = reader.query_one("SELECT value FROM meta WHERE key = ?", (APPROVAL_KEY,))
        return {
            "authority": authority(reader),
            "revision": revision(reader),
            "approval": None if row is None else json.loads(row["value"]),
        }


def approve(
    db: Database,
    actor_id: str,
    generation: str,
    diff_hash: str,
    source_texts: dict[str, str],
    rehearsals: dict[str, dict[str, Any]],
    *,
    owner_user_id: str,
    expected_revision: int,
    plugin_text: str,
    now: str | None = None,
) -> dict[str, Any]:
    now = now or now_iso()
    with db.write() as conn:
        reader = Tx(conn)
        require_owner(reader, actor_id, owner_user_id)
        if authority(reader) != "files":
            raise ApiError("conflict", "The inventory is already managed")
        new_revision = advance(reader, expected_revision, now)
        if (
            reader.query_one(
                "SELECT id FROM audit_entries WHERE action = 'inventory.cutover.approve'"
                " AND target_id = ?",
                (generation,),
            )
            is not None
        ):
            raise ApiError("version_conflict", "This export generation has already been spent")
        if reader.query_one("SELECT value FROM meta WHERE key = ?", (APPROVAL_KEY,)) is not None:
            raise ApiError(
                "version_conflict", "An approval already exists; rollback before a new attempt"
            )
        plugin_checksum = plugin_hash(plugin_text)
        bound = _binding(reader, generation, now)
        sources = ex.check_texts(source_texts)
        rebuilt = ex.build(ex.load(reader, now), sources, now)
        if (
            rebuilt.checksums != bound["checksums"]
            or rebuilt.sources != bound["sources"]
            or rebuilt.diff.get("equivalent") is not True
        ):
            raise ApiError("version_conflict", "Source files or inventory changed since export")
        if diff_hash != bound["diffHash"]:
            raise ApiError(
                "version_conflict", "Approve the exact diff and current source checksums"
            )
        if set(rehearsals) != set(SCRIPTS) or any(
            r
            != {
                "exitCode": 0,
                "apiStopped": True,
                "checksums": bound["checksums"],
                "pluginChecksum": plugin_checksum,
            }
            for r in rehearsals.values()
        ):
            raise ApiError(
                "export_mismatch", "Both offline restore rehearsals must pass for this bundle"
            )
        approval = bound | {
            "by": actor_id,
            "approvedAt": now,
            "expiresAt": (parse_iso(now) + timedelta(hours=1)).isoformat(),
            "rehearsals": rehearsals,
            "pluginChecksum": plugin_checksum,
        }
        approval["id"] = digest(approval)
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
            (APPROVAL_KEY, json.dumps(approval, sort_keys=True), now),
        )
        ex._audit(
            conn,
            now,
            actor_id,
            "inventory.cutover.approve",
            generation,
            {
                "approval": approval["id"],
                "diffHash": diff_hash,
                "sources": bound["sources"],
                "checksums": bound["checksums"],
                "rehearsals": rehearsals,
            },
            "approved",
        )
        return {"authority": "files", "approval": approval, "revision": new_revision}


def activate(
    db: Database,
    actor_id: str,
    approval_id: str,
    source_texts: dict[str, str],
    *,
    owner_user_id: str,
    expected_revision: int,
    plugin_text: str,
    now: str | None = None,
) -> dict[str, Any]:
    """Change database authority only. A person installs through AG4a afterwards."""
    now = now or now_iso()
    with db.write() as conn:
        reader = Tx(conn)
        require_owner(reader, actor_id, owner_user_id)
        new_revision = advance(reader, expected_revision, now)
        source_checksums = {
            name: ex.sha256(text) for name, text in ex.check_texts(source_texts).items()
        }
        row = reader.query_one("SELECT value FROM meta WHERE key = ?", (APPROVAL_KEY,))
        if authority(reader) != "files" or row is None:
            raise ApiError("conflict", "An owner approval is required while files decide")
        approval = json.loads(row["value"])
        if (
            approval["id"] != approval_id
            or approval["by"] != actor_id
            or parse_iso(approval["expiresAt"]) <= parse_iso(now)
        ):
            raise ApiError("version_conflict", "Approval is stale or belongs to another owner")
        plugin_checksum = plugin_hash(plugin_text)
        if plugin_checksum != approval["pluginChecksum"]:
            raise ApiError("version_conflict", "Plugin manifest changed since rehearsal")
        bound = _binding(reader, approval["generation"], now)
        if any(approval[k] != v for k, v in bound.items()) or source_checksums != bound["sources"]:
            raise ApiError(
                "version_conflict", "Inventory, source files or diff changed; rehearse again"
            )
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, 'db', ?)",
            (inv.AUTHORITY_KEY, now),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, 'cutover', ?)",
            (inv.AUTHORITY_ORIGIN_KEY, now),
        )  # the owner approved it: the host's files were adopted
        conn.execute("DELETE FROM meta WHERE key = ?", (APPROVAL_KEY,))
        ex._audit(
            conn,
            now,
            actor_id,
            "inventory.cutover",
            approval["generation"],
            {
                "approval": approval_id,
                "checksums": bound["checksums"],
                "pluginChecksum": plugin_checksum,
            },
            "db",
        )
        return {"authority": "db", "approval": None, "revision": new_revision}


def rollback(
    db: Database, actor_id: str, *, owner_user_id: str, expected_revision: int
) -> dict[str, Any]:
    """Return authority to files; AG4a restore-backups is the separate offline host step."""
    now = now_iso()
    with db.write() as conn:
        reader = Tx(conn)
        require_owner(reader, actor_id, owner_user_id)
        new_revision = advance(reader, expected_revision, now)
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, 'files', ?)",
            (inv.AUTHORITY_KEY, now),
        )
        conn.execute("DELETE FROM meta WHERE key = ?", (APPROVAL_KEY,))
        ex._audit(
            conn,
            now_iso(),
            actor_id,
            "inventory.cutover.rollback",
            "inventory",
            {"authority": "files"},
            "files",
        )
        return {"authority": "files", "approval": None, "revision": new_revision}
