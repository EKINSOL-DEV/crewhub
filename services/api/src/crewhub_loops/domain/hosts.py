"""The host report and the Tools read model (CL-43 O3a, PLAN-crewhub-loops-onboarding §3.1, §4.4).

`store_report` runs in ONE write transaction: the report row is replaced only when its `seq` is
greater than the stored one (compare-and-set in the UPDATE itself: a replay, an equal or a lower
counter is 409 `report_stale` and refreshes nothing, not even `received_at`); the tool rows are
replaced with it. The server's receipt time decides staleness, never the machine's clock; the
machine's `observedAt` only has to be near the server's. `host.reported` is emitted only when the
CONTENT changed (an unchanged report still stores the new `seq` and `received_at`, silently).

O7: a v2 report also carries the machine's check of the projects' folders. They are stored with
the report (replaced as the tool rows are; a v1 report leaves them as they were) and READ through
`project_folders`, where a check is void when the folders changed since
(`projects.folders_revision`), when the path is no longer the project's, or when it did not come
from the folders host (`folders_host`, CL-768: the install's one computer, or until slice 6 the
container road's `deploy-folders` reporter).
"""

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.agents import ExecutorFact
from crewhub_loops.contracts.hosts import MAX_CLOCK_SKEW, MAX_FOLDERS, HostReport, HostReportV2
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.folders import extra_folders_of
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, Entry, authorize
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

STALE_AFTER = timedelta(hours=1)
# one accepted report per host in this long: a leaked key or a buggy doctor cannot flood the writer
MIN_INTERVAL = timedelta(seconds=5)
KEY_TOUCH_S = 60


# CL-183: a DEPLOY host (no install, no doctor) reports the machine's folder checks and nothing
# else. Its host key is pinned to that BY THE HOST'S LABEL, the way the gate-sync key is pinned by
# its agent's name (auth/gate_sync.py): the operator enrols it under this label (crewhub-hosts
# enroll --label deploy-folders --local --digest-stdin), and from then on the server accepts from
# that host only a v2 report whose non-folder parts are empty or null, and refuses its settings
# read. No storage: the label is the pin; a host that happens to use the label is only restricted,
# never widened.
FOLDERS_ONLY_LABEL = "deploy-folders"


# CL-731: THE rule for a computer that can do work (start a lead, be a project's folder computer):
# enrolled, not disabled, not the folders-only key, with at least one key that is not revoked (a
# revoked-only host is gone). One SQL text: `lead_starts.open_request` runs it on a bare connection.
CAN_START_LEADS_SQL = (
    "SELECT 1 FROM hosts h WHERE h.id = ? AND h.disabled = 0 AND h.label <> ? AND EXISTS"
    " (SELECT 1 FROM host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)"
)


def can_start_leads(reader: Reader, host_id: str) -> bool:
    return reader.query_one(CAN_START_LEADS_SQL, (host_id, FOLDERS_ONLY_LABEL)) is not None


# CL-768 (one device): the install's ONE computer decides. Two notions, until slice 6 removes the
# folders-only key:
# * the WORKING host: the one `is_local` row (uq_hosts_local), when it can work
#   (`CAN_START_LEADS_SQL` on that row: enabled, not the folders-only key, a live key). It claims
#   lead starts, runs host tasks, serves the pane view and vouches lanes.
# * the FOLDERS host: the enabled row labelled `deploy-folders` when one exists (by its LABEL, never
#   by `is_local`: on the container road it reports the folder checks), else the local host when it
#   is enabled with a live key. Its checks are the ones read for every active project.
# On a service or desktop install (one local row, no folders-only key) both are that one row.
LOCAL_HOST_SQL = "SELECT id, label, disabled FROM hosts WHERE is_local = 1"


def local_host(reader: Reader) -> Any | None:
    """The install's own computer: the one `is_local` row, or None (an install with no computer of
    its own yet)."""
    return reader.query_one(LOCAL_HOST_SQL)


def working_host(reader: Reader) -> str | None:
    """The id of the local host when it can work (start leads, run host tasks, serve the pane view),
    else None."""
    local = local_host(reader)
    return (
        str(local["id"])
        if local is not None and can_start_leads(reader, str(local["id"]))
        else None
    )


def folders_host(reader: Reader) -> str | None:
    """The id of the host whose folder checks count: the enabled `deploy-folders` row with a live
    key when one exists (the container road, until slice 6), else the local host when it is enabled
    with a live key, else None."""
    row = reader.query_one(
        "SELECT h.id FROM hosts h WHERE h.label = ? AND h.disabled = 0 AND EXISTS"
        " (SELECT 1 FROM host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)",
        (FOLDERS_ONLY_LABEL,),
    )
    if row is not None:
        return str(row["id"])
    local = reader.query_one(
        "SELECT h.id FROM hosts h WHERE h.is_local = 1 AND h.disabled = 0 AND EXISTS"
        " (SELECT 1 FROM host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)"
    )
    return None if local is None else str(local["id"])


def is_folders_only(reader: Reader, host_id: str) -> bool:
    row = reader.query_one("SELECT label FROM hosts WHERE id = ?", (host_id,))
    return row is not None and row["label"] == FOLDERS_ONLY_LABEL


def require_folders_only_report(report: HostReport | HostReportV2) -> None:
    """403 unless the report says nothing but folders: v2, no tools, no herdr/docker/tailscale
    facts (all `installed: null`, no versions, no sessions, not serving), no executors. What the
    machine's tools and executors are steers executor facts and the Tools page: this key never
    writes them.
    """
    clean = (
        isinstance(report, HostReportV2)
        and not report.tools
        and report.executors is None
        and report.twg is None
        and report.herdr.installed is None
        and report.herdr.version is None
        and not report.herdr.sessions
        and report.docker.installed is None
        and report.docker.version is None
        and report.tailscale.installed is None
        and report.tailscale.version is None
        and not report.tailscale.serving
    )
    if not clean:
        raise ApiError(
            "forbidden", "This host key reports the machine's folder checks only", status=403
        )


def _tri(value: bool | None) -> int | None:
    """Tri-state to a column: NULL = the lookup itself failed."""
    return None if value is None else int(value)


def _flag(value: int | None) -> bool | None:
    return None if value is None else bool(value)


def check_clock(report: HostReport | HostReportV2, now: datetime | None = None) -> None:
    """`observedAt` more than ten minutes from the server's clock: 400 `report_clock`."""
    if abs((now or utcnow()) - parse_iso(report.observed_at)) > MAX_CLOCK_SKEW:
        raise ApiError("report_clock", "observedAt is more than 10 minutes from the server's clock")


def content_hash(report: HostReport | HostReportV2) -> str:
    canonical = json.dumps(report.content(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _touch_key(tx: Tx, host_id: str, fingerprint: str, received: str) -> None:
    """Last use, at most once a minute, in the host's own report only (never in another read)."""
    used = Entry("host_keys", UPDATE, host_id, fingerprint, frozenset({"use"}))
    with authorize(tx, (), (used,), own_state=True):
        tx.execute(
            "UPDATE host_keys SET last_used_at = ? WHERE fingerprint = ? AND host_id = ?"
            " AND (last_used_at IS NULL OR last_used_at <= ?)",
            (received, fingerprint, host_id, to_iso(utcnow() - timedelta(seconds=KEY_TOUCH_S))),
        )


def store_report(
    db: Database, bus: Bus | None, host_id: str, fingerprint: str, report: HostReport | HostReportV2
) -> bool:
    """Store the report of `host_id`; True when the content changed (`host.reported` went out)."""
    check_clock(report)
    digest = content_hash(report)
    received = now_iso()
    row = {
        "v": report.v,
        "seq": report.seq,
        "os": report.host.os,
        "arch": report.host.arch,
        "doctor_version": report.doctor_version,
        "herdr_installed": _tri(report.herdr.installed),
        "herdr_version": report.herdr.version,
        "herdr_sessions": json.dumps(
            [s.model_dump(mode="json") for s in report.herdr.sessions], separators=(",", ":")
        ),
        "docker_installed": _tri(report.docker.installed),
        "docker_version": report.docker.version,
        "tailscale_installed": _tri(report.tailscale.installed),
        "tailscale_version": report.tailscale.version,
        "tailscale_serving": int(report.tailscale.serving),
        "twg_installed": None if report.twg is None else int(report.twg.installed),
        "executors": None
        if report.executors is None
        else json.dumps(report.executors.model_dump(mode="json"), separators=(",", ":")),
        "observed_at": report.observed_at,
        "received_at": received,
        "content_sha256": digest,
    }
    with write_tx(db, bus) as tx:
        before = tx.query_one(
            "SELECT content_sha256, received_at, seq FROM host_reports WHERE host_id = ?",
            (host_id,),
        )
        if before is not None and report.seq <= before["seq"]:  # a replay is a replay, however soon
            raise ApiError("report_stale", "A newer report is stored already", status=409)
        if before is not None and utcnow() - parse_iso(before["received_at"]) < MIN_INTERVAL:
            raise ApiError(
                "report_rate",
                "One report in five seconds per host",
                headers={"Retry-After": str(int(MIN_INTERVAL.total_seconds()))},
            )
        if before is None:
            columns = ", ".join(["host_id", *row])
            marks = ", ".join("?" for _ in range(len(row) + 1))
            cur = tx.execute(
                f"INSERT INTO host_reports ({columns}) VALUES ({marks})",  # noqa: S608
                (host_id, *row.values()),
            )
        else:
            sets = ", ".join(f"{column} = ?" for column in row)
            cur = tx.execute(
                f"UPDATE host_reports SET {sets} WHERE host_id = ? AND seq < ?",  # noqa: S608
                (*row.values(), host_id, report.seq),
            )
        if cur.rowcount != 1:
            raise ApiError("report_stale", "A newer report is stored already", status=409)
        tx.execute("DELETE FROM host_tools WHERE host_id = ?", (host_id,))
        for tool in report.tools:
            tx.execute(
                "INSERT INTO host_tools (host_id, tool, profile, installed, version, auth,"
                " auth_method, providers, capabilities, error_code, observed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    host_id,
                    tool.tool,
                    tool.profile,
                    _tri(tool.installed),
                    tool.version,
                    tool.auth,
                    tool.auth_method,
                    json.dumps(tool.providers),
                    json.dumps(tool.capabilities),
                    tool.error_code,
                    report.observed_at,
                ),
            )
        if isinstance(report, HostReportV2):
            _store_folders(tx, host_id, report)
        _touch_key(tx, host_id, fingerprint, received)
        changed = before is None or before["content_sha256"] != digest
        if changed:
            tx.emit("host.reported", actor_id="system", payload={})
    return changed


def host_settings(reader: Reader) -> dict[str, Any]:
    """CL-118: the slot counts of the machine's gate semaphores, as the owner stored them. A host
    pulls them and writes the guard's `target`; the server never touches a host file."""
    from crewhub_loops.domain import features

    gate = features.get_global_feature(reader, features.GATE_SLOTS).value
    light = features.get_global_feature(reader, features.LIGHT_SLOTS).value
    return {
        "gate_slots": gate if type(gate) is int else None,
        "light_slots": light if type(light) is int else None,
    }


def _folder_lines(project: Any) -> list[tuple[str, str]]:
    """The root, then the extra folders, of a project row."""
    lines = [("root", str(project["root_folder"]))] if project["root_folder"] else []
    return lines + [("extra", path) for path in extra_folders_of(project["extra_folders"])]


def _store_folders(tx: Tx, host_id: str, report: HostReportV2) -> None:
    """Replace the host's folder checks. A line is kept only when it is about an ACTIVE project and
    one of its CURRENT folders (the doctor's list may be a few seconds older than the project: that
    is a race, not an error). CL-768: the checks of the FOLDERS host (`folders_host`) are the ones
    read. Neither the core nor a plugin reads or writes `folders_host_id` or `folders_bound_by` any
    more (slice 4 ended the plugin bridge: the Git plugin asks this computer)."""
    tx.execute("DELETE FROM host_folder_checks WHERE host_id = ?", (host_id,))
    for item in report.folders:
        project = tx.query_one(
            "SELECT id, revision, root_folder, extra_folders FROM projects"
            " WHERE slug = ? AND archived_at IS NULL",
            (item.project,),
        )
        if project is None or (item.role, item.path) not in _folder_lines(project):
            continue
        if item.project_revision > project["revision"]:
            continue  # a revision the project has not reached: never an honest list, never a check
        tx.execute(
            "INSERT INTO host_folder_checks (host_id, project_id, path, role, project_revision,"
            " ok, problem, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                host_id,
                project["id"],
                item.path,
                item.role,
                item.project_revision,
                int(item.ok),
                item.problem,
                report.observed_at,
            ),
        )


def host_folders(reader: Reader, host_id: str) -> dict[str, Any]:
    """`GET /api/hosts/{id}/folders` (the host's own key): the root, then the extra folders, of
    EVERY active project when `host_id` is the folders host (`folders_host`, CL-768: one device; the
    owner's "No computer" opt-out is gone), projects by slug, at most `MAX_FOLDERS` lines
    (`truncated` says there were more); any other host is asked nothing."""
    folders: list[dict[str, Any]] = []
    truncated = False
    if host_id != folders_host(reader):
        return {"folders": folders, "truncated": truncated}
    for p in reader.query(
        "SELECT p.slug, p.revision, p.root_folder, p.extra_folders FROM projects p"
        " WHERE p.archived_at IS NULL ORDER BY p.slug"
    ):
        for role, path in _folder_lines(p):
            if len(folders) >= MAX_FOLDERS:
                truncated = True
                break
            folders.append(
                {
                    "project": p["slug"],
                    "project_revision": p["revision"],
                    "role": role,
                    "path": path,
                }
            )
    return {"folders": folders, "truncated": truncated}


def project_folders(reader: Reader, slug: str) -> dict[str, Any] | None:
    """`GET /api/projects/{slug}/folders`: each folder of the project and where its check stands;
    None for an unknown slug. `unchecked` covers a folder nobody checked, a check made BEFORE the
    folders last changed (older revision), a check of another path and one that did not come from
    the folders host (`folders_host`, CL-768)."""
    p = reader.query_one(
        "SELECT id, revision, root_folder, extra_folders, folders_revision"
        " FROM projects WHERE slug = ?",
        (slug,),
    )
    if p is None:
        return None
    checker = folders_host(reader)
    out: list[dict[str, Any]] = []
    for role, path in _folder_lines(p):
        row = (
            None
            if checker is None
            else reader.query_one(
                "SELECT * FROM host_folder_checks WHERE host_id = ? AND project_id = ?"
                " AND path = ?",
                (checker, p["id"], path),
            )
        )
        if (
            row is None
            or row["role"] != role
            or not p["folders_revision"] <= row["project_revision"] <= p["revision"]
        ):
            out.append(
                {
                    "role": role,
                    "path": path,
                    "state": "unchecked",
                    "problem": None,
                    "observed_at": None,
                }
            )
            continue
        out.append(
            {
                "role": role,
                "path": path,
                "state": "ok" if row["ok"] else "problem",
                "problem": row["problem"],
                "observed_at": row["observed_at"],
            }
        )
    return {"folders": out}


def executor_fact(
    reader: Reader, kind: str, create: bool, now: datetime | None = None
) -> dict[str, Any]:
    """The fact as the wire shows it, validated through the contract model `ExecutorFact`: a value
    outside its enums is a bug here, never something the page has to guess about."""
    return ExecutorFact.model_validate(_executor_fact(reader, kind, create, now)).dump()


def _executor_fact(
    reader: Reader, kind: str, create: bool, now: datetime | None = None
) -> dict[str, Any]:
    """CL-131: can the machine that runs this lane's actions execute one? `available` is "yes",
    "no" or "unknown" and `reason` says why in a code (`unit_missing`, `no_report`, `stale_report`,
    `not_reported`, `no_user_manager`); `automatic` is whether something starts a confirmed action
    by itself (only a create with the launcher timer: an ordinary action waits for somebody to run
    `agentctl self <id>`). The LOCAL host is the one (the one an executor runs on). Advisory:
    nothing is refused because of it, and "unknown" is never "no" (an older doctor, a missing
    report, a stale one)."""
    now = now or utcnow()
    unknown = {"available": "unknown", "automatic": None}
    local = reader.query_one("SELECT id FROM hosts WHERE is_local = 1")
    report = (
        None
        if local is None
        else reader.query_one(
            "SELECT executors, received_at FROM host_reports WHERE host_id = ?", (local["id"],)
        )
    )
    if report is None:
        return {**unknown, "reason": "no_report"}
    if _stale(report["received_at"], now):
        return {**unknown, "reason": "stale_report"}
    if report["executors"] is None:
        return {**unknown, "reason": "not_reported"}
    found = json.loads(report["executors"])
    unit = found.get("create" if create else "ordinary")
    if unit is None:
        return {**unknown, "reason": "no_user_manager"}
    launcher = found.get("launcher")
    automatic = bool(unit and launcher) if create else False
    if not unit:
        return {"available": "no", "reason": "unit_missing", "automatic": False}
    return {"available": "yes", "reason": None, "automatic": automatic}


def _stale(received_at: str | None, now: datetime) -> bool:
    return received_at is None or now - parse_iso(received_at) > STALE_AFTER


def other_computers(reader: Reader) -> int:
    """CL-768 line 5: how many OTHER computers this install recorded (rows that are not the local
    host, revoked or not). The `deploy-folders` row is not one: it is the container road's folder
    reporter, still at work until slice 6. Read only."""
    row = reader.query_one(
        "SELECT count(*) AS n FROM hosts WHERE is_local = 0 AND label <> ?", (FOLDERS_ONLY_LABEL,)
    )
    return 0 if row is None else int(row["n"])


def tools_view(reader: Reader, now: datetime | None = None) -> dict[str, Any]:
    """`GET /api/tools` (CL-768, v2): THIS install's computer (the local host) with its latest
    report, tools and keys (fingerprints only, for Revoke), or `machine: null` before it is
    enrolled. No other host and no label; only the COUNT of other computers (`others`,
    `other_computers`), for the one notice that says they are no longer shown or used."""
    now = now or utcnow()
    hosts: list[dict[str, Any]] = []
    for h in reader.query("SELECT * FROM hosts WHERE is_local = 1"):
        report = reader.query_one("SELECT * FROM host_reports WHERE host_id = ?", (h["id"],))
        tools = reader.query(
            "SELECT * FROM host_tools WHERE host_id = ? ORDER BY tool, profile", (h["id"],)
        )
        keys = reader.query(
            "SELECT fingerprint, created_at, revoked_at, last_used_at FROM host_keys"
            " WHERE host_id = ? ORDER BY created_at, fingerprint",
            (h["id"],),
        )
        hosts.append(
            {
                "id": h["id"],
                "disabled": bool(h["disabled"]),
                "folders_only": h["label"]
                == FOLDERS_ONLY_LABEL,  # until slice 6 (the container road)
                "received_at": None if report is None else report["received_at"],
                "observed_at": None if report is None else report["observed_at"],
                "stale": _stale(None if report is None else report["received_at"], now),
                "doctor_version": None if report is None else report["doctor_version"],
                "os": None if report is None else report["os"],
                "arch": None if report is None else report["arch"],
                "herdr": None
                if report is None
                else {
                    "installed": _flag(report["herdr_installed"]),
                    "version": report["herdr_version"],
                    "sessions": json.loads(report["herdr_sessions"]),
                },
                "docker": None
                if report is None
                else {
                    "installed": _flag(report["docker_installed"]),
                    "version": report["docker_version"],
                },
                "tailscale": None
                if report is None
                else {
                    "installed": _flag(report["tailscale_installed"]),
                    "version": report["tailscale_version"],
                    "serving": bool(report["tailscale_serving"]),
                },
                "twg": None if report is None else {"installed": _flag(report["twg_installed"])},
                "tools": [
                    {
                        "tool": t["tool"],
                        "profile": t["profile"],
                        "installed": _flag(t["installed"]),
                        "version": t["version"],
                        "auth": t["auth"],
                        "auth_method": t["auth_method"],
                        "providers": json.loads(t["providers"]),
                        "capabilities": json.loads(t["capabilities"]),
                        "error_code": t["error_code"],
                    }
                    for t in tools
                ],
                "keys": [dict(k) for k in keys],
            }
        )
    return {"v": 2, "machine": hosts[0] if hosts else None, "others": other_computers(reader)}
