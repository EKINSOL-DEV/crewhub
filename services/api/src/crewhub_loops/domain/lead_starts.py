"""Lead-start requests (CL-233 step 2c): the owner asks, the machine's host key answers with ONE
fixed word.

The owner (a human admin) asks for a lead that is gone to be started: `request_start`. The
machine's `crewhub host watch` reads the open requests with its host key (`open_for_host`, which
claims them), runs `crewhub lead start <name>` and says how it went with `answer`, one word of
`ANSWERS`. The host sees a request's id and the lead's name (never a key, a path or a project),
the answer is never free text (the table has the list as a CHECK), and a host can only answer a
request it has claimed. At most one request per lead is open; a request nobody answered for
`OPEN_TTL` is closed as `expired` (the server's own word), at the owner's next click or a host's
next read (CL-733: never handed out more than OPEN_TTL + CLAIM_TTL after the click, except a new
lead's first start), and the owner may ask again; a claim nobody answered
for `CLAIM_TTL` is free for any host again.
"""

import json
import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import audit, delegations
from crewhub_loops.domain.agents import register_first_key_in_tx
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL, is_folders_only
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

# The fixed answers of the CLI (design CL-233): the same on every system and the only texts a host
# may send back.
ANSWERS = (
    "ok",
    "no_herdr",
    "no_program",
    "not_logged_in",
    "no_api",
    "no_key",
    "pane_busy",
    "name_taken",
    "not_your_team",
    "old_python",
    "folder_untrusted",
    "start_unproven",
    "no_lane",
    "no_session",
)
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
EXPIRED = "expired"  # the server's word for a request nobody answered in time
OPEN_TTL = timedelta(minutes=15)
CLAIM_TTL = timedelta(minutes=10)
FIRST_KEY_TTL = timedelta(
    minutes=10
)  # CL-421: how long a wizard request's host may register the lead's first key


def _held_sql(agent: str) -> str:
    """CL-530 part 2: a start is HELD while a project the lead leads still has its repo to clone
    (claude shows no trust dialog in an empty folder, and CL-528 keeps the skill out of it): the
    request waits, is neither claimed nor expired, and goes on when the clone is reported."""
    return (
        "EXISTS (SELECT 1 FROM projects p JOIN project_starts s ON s.project_id = p.id"  # noqa: S608 - fixed text, `agent` is one of our own column names or a `?`
        f" WHERE p.lead_id = {agent} AND p.archived_at IS NULL AND s.state != 'cloned')"
    )


# What a wizard click approves (CL-530 part 2, the outside review r1): the project and the lane's
# execution values. CL-768 (one device): no computer is approved any more; an approval stored before
# still carries a `host` key, which is ignored (never compared, never trusted).
APPROVED_LANE_KEYS = (
    "session",
    "kind",
    "model",
    "effort",
    "cwd",
    "account",
    "account_dir",
    "where",
)
Fetch = Callable[[str, tuple[Any, ...]], list[Any]]


def binding_of(fetch: Fetch, agent: str) -> dict[str, Any]:
    """The lead's binding AS IT STANDS NOW: its ONE live project (none when it leads none or
    several: `project` None) and the lane's execution values. `fetch` runs a read (a connection's
    or a reader's)."""
    projects = fetch(
        "SELECT id FROM projects WHERE lead_id = ? AND archived_at IS NULL",
        (agent,),
    )
    one = projects[0] if len(projects) == 1 else None
    lanes = fetch(
        "SELECT l.session, l.kind, l.desired_model, l.desired_effort, l.cwd, l.desired_account,"
        " l.placement, ca.config_dir FROM agent_lanes l"
        " LEFT JOIN claude_accounts ca ON ca.id = l.desired_account WHERE l.agent_id = ?",
        (agent,),
    )
    lane = lanes[0] if lanes else None
    return {
        "project": None if one is None else one["id"],
        "session": None if lane is None else lane["session"],
        "kind": None if lane is None else lane["kind"],
        "model": None if lane is None else lane["desired_model"],
        "effort": None if lane is None else lane["desired_effort"],
        "cwd": None if lane is None else lane["cwd"],
        "account": None if lane is None else lane["desired_account"],
        # the RESOLVED account folder: repointing the account after the click voids the request
        "account_dir": None if lane is None else lane["config_dir"],
        "where": None if lane is None else lane["placement"],
    }


def _working(fetch: Fetch) -> str | None:
    """THIS install's working host (`WORKING_HOST_SQL`), through a read."""
    rows = fetch(WORKING_HOST_SQL, (FOLDERS_ONLY_LABEL,))
    return str(rows[0]["id"]) if rows else None


def _drift(row: Any, now: dict[str, Any], working: str | None) -> str | None:
    """The fixed word that VOIDS a request whose approval no longer holds, else None. A request with
    an approval is judged against the CURRENT rows: the project (archived, or a second live one)
    and each execution value of the lane. A request without one has nothing to compare. CL-768: an
    approval made from now on names no computer (the host that acts is THIS install's working host,
    checked by the callers). An approval stored BEFORE the deploy may name one (`host`): when it
    names another host than the working host `working`, the owner never approved this computer, so
    the request is VOIDED (`not_your_team`) and never claimed: no first key, no answer. An approval
    that names the working host, or no host, holds as before."""
    if row["approved"] is None:
        return None
    wanted = json.loads(row["approved"])
    # an approval that lacks ANY value (a missing key, not an object) approves nothing: void
    if not isinstance(wanted, dict) or any(
        k not in wanted for k in ("project", *APPROVED_LANE_KEYS)
    ):
        return "not_your_team"
    if wanted.get("host") is not None and wanted["host"] != working:
        return "not_your_team"  # CL-768: a legacy approval of another computer
    if now["project"] != wanted["project"]:
        return "not_your_team"
    if any(now[k] != wanted[k] for k in APPROVED_LANE_KEYS):
        return "no_lane"
    return None


def _void(tx: Any, request_id: str, word: str) -> None:
    """The request ends with a fixed word: nothing is handed out, its first-key door is closed."""
    tx.execute(
        "UPDATE lead_start_requests SET answered_at = ?, answer = ?, first_key_until = NULL"
        " WHERE id = ? AND answered_at IS NULL",
        (now_iso(), word, request_id),
    )


def void_changed(tx: Any, fetch: Fetch) -> None:
    """Every unanswered request that carries an approval is compared with the current rows; a
    difference voids it (`_drift`). Run at the start of every host step."""
    unanswered = fetch(
        "SELECT * FROM lead_start_requests WHERE answered_at IS NULL AND approved IS NOT NULL", ()
    )
    for row in unanswered:
        word = _drift(row, binding_of(fetch, row["agent_id"]), _working(fetch))
        if word is not None:
            _void(tx, row["id"], word)


def is_held(reader: Reader, agent: str) -> bool:
    row = reader.query_one(f"SELECT {_held_sql('?')} AS held", (agent,))  # noqa: S608 - fixed text
    return row is not None and row["held"] == 1


def _view(row: Any) -> dict[str, Any]:
    state = "answered" if row["answered_at"] else "claimed" if row["claimed_at"] else "open"
    return {
        "id": row["id"],
        "agent": row["agent_id"],
        "state": state,
        "requested_at": row["requested_at"],
        "answered_at": row["answered_at"],
        "answer": row["answer"],
    }


def last_request(reader: Reader, agent: str) -> dict[str, Any] | None:
    """The newest request for `agent` (open, claimed or answered), or None."""
    row = reader.query_one(
        "SELECT * FROM lead_start_requests WHERE agent_id = ? ORDER BY rowid DESC LIMIT 1",
        (agent,),
    )
    return None if row is None else _view(row)


def open_request(
    conn: Any,
    agent: str,
    requested_by: str,
    *,
    first_key: bool = False,
    approve: bool = False,
) -> dict[str, Any]:
    """`request_start` on an open connection, in the CALLER's transaction (CL-421: the wizard makes
    the project, the lead, its lane and this request in one). Same rules: only an enabled lead;
    an open request is returned, never doubled; one that waited longer than `OPEN_TTL` is closed
    as `expired` first and a new one is made. `first_key` (the desktop wizard only, in the
    transaction that made the lead) opens the host's one-time, ten-minute door to register the
    lead's first key. `approve` (the server wizard's click only) stores what the owner approved, the
    binding as it stands in this very transaction, so that every later step compares it."""
    now = utcnow()
    target = conn.execute(
        "SELECT role, disabled FROM agents WHERE principal_id = ?", (agent,)
    ).fetchone()
    if target is None:
        raise ApiError("not_found", "No such agent")
    if target["role"] != "lead" or target["disabled"]:
        raise ApiError("validation_error", "Only an enabled lead can be asked to start")
    _refuse_no_working_host(conn)
    open_row = conn.execute(
        "SELECT * FROM lead_start_requests WHERE agent_id = ? AND answered_at IS NULL",
        (agent,),
    ).fetchone()
    if open_row is not None:
        held = conn.execute(f"SELECT {_held_sql('?')} AS held", (agent,)).fetchone()["held"] == 1
        if held or now - parse_iso(open_row["requested_at"]) <= OPEN_TTL:
            return _view(open_row)
        conn.execute(
            "UPDATE lead_start_requests SET answered_at = ?, answer = ? WHERE id = ?",
            (to_iso(now), EXPIRED, open_row["id"]),
        )
    request_id = new_id(PREFIXES["lead_start"])
    conn.execute(
        "INSERT INTO lead_start_requests"
        " (id, agent_id, requested_by, requested_at, first_key_until, approved)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            request_id,
            agent,
            requested_by,
            to_iso(now),
            to_iso(now + FIRST_KEY_TTL) if first_key else None,
            json.dumps(
                binding_of(lambda sql, params: conn.execute(sql, params).fetchall(), agent),
                sort_keys=True,
            )
            if approve
            else None,
        ),
    )
    made = conn.execute("SELECT * FROM lead_start_requests WHERE id = ?", (request_id,)).fetchone()
    return _view(made)


# CL-768 (one device): THE working host, on a bare connection (`open_request` runs in the caller's
# transaction): the one local row, enabled, not the folders-only key, with a live key
# (`hosts.working_host`, the same rule).
WORKING_HOST_SQL = (
    "SELECT h.id FROM hosts h WHERE h.is_local = 1 AND h.disabled = 0 AND h.label <> ? AND EXISTS"
    " (SELECT 1 FROM host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)"
)
NO_LOCAL_HOST = (
    "This computer cannot start leads: crewhub's background service on it has no live key (or is"
    " switched off). Run crewhub service install on this computer again, then click Start."
)


def _refuse_no_working_host(conn: Any) -> None:
    """CL-768 (it replaces CL-731's `no_claiming_host`): a request THIS install's computer can never
    claim is refused at the click: there is no working host (no local host, a disabled one, one
    whose keys are all revoked, or the folders-only key of the container road). A stored open
    request is left as it is."""
    if conn.execute(WORKING_HOST_SQL, (FOLDERS_ONLY_LABEL,)).fetchone() is None:
        raise ApiError("conflict", NO_LOCAL_HOST, {"reason": "no_local_host"})


def _is_working_host(conn: Any, host_id: str) -> bool:
    row = conn.execute(WORKING_HOST_SQL, (FOLDERS_ONLY_LABEL,)).fetchone()
    return row is not None and row["id"] == host_id


def request_start(db: Database, agent: str, requested_by: str) -> dict[str, Any]:
    """The owner asks for `agent` (an enabled LEAD) to be started (`open_request` in its own
    transaction)."""
    with db.write() as conn:
        return open_request(conn, agent, requested_by)


def _refuse_folders_only(reader: Reader, host_id: str) -> None:
    """The folders-only host key (`deploy-folders`, CL-183) reports folder checks and nothing
    else: it neither claims nor answers a lead start (an `ok` with a pane writes a lane row). The
    same status and words as its refusal on the host tasks and the gate settings."""
    if is_folders_only(reader, host_id):
        raise ApiError("forbidden", "This host key reports the folder checks only", status=403)


def open_for_host(db: Database, host_id: str) -> list[dict[str, Any]]:
    """What `host_id` is asked to start: the unanswered requests it has claimed. Reading claims
    the ones nobody holds and the ones whose claim is older than `CLAIM_TTL`. CL-768: only THIS
    install's working host claims (any other host is handed nothing). A request carries
    its id, the lead's name, the lead's last-seen time (the start is proven by it) and the lane
    the lead was started in (session, program, model, effort, folder), which is what a start
    needs: the host key reads nothing else of the lead, and never a key or a project."""
    _refuse_folders_only(db, host_id)
    now = utcnow()
    stale = to_iso(now - CLAIM_TTL)
    with db.write() as conn:
        if not _is_working_host(
            conn, host_id
        ):  # CL-768: another host's read hands out and changes nothing
            return []
        fetch: Fetch = lambda sql, params: conn.execute(sql, params).fetchall()  # noqa: E731
        void_changed(
            conn, fetch
        )  # an approval that no longer holds ends its request before anything is handed out
        agent = "lead_start_requests.agent_id"
        # CL-733: AFTER the release and BEFORE the claim (so a claim the release just cleared is
        # judged as none): a request older than `OPEN_TTL` is closed as `expired` (the word
        # `open_request` writes at the next click) unless it holds a claim younger than
        # `CLAIM_TTL` or it is HELD for its clone (it waits on purpose; once released, an old one
        # expires and the owner clicks again). A claim is never refreshed (the claim below skips
        # the claimant's own row), so a start in progress is protected only while its claim is
        # younger than `CLAIM_TTL`. Every claim is made here, after this check, on a request no
        # older than `OPEN_TTL`: none is handed out later than OPEN_TTL + CLAIM_TTL after the
        # click. EXEMPT: a new lead's first start, a request whose first-key door was never used
        # (the wizard's): expiring it would leave the new lead without a key and no road back (the
        # owner's button makes a request without the door, and a key is registered only through
        # the door), so a late claim still starts it, as before.
        conn.execute(
            "UPDATE lead_start_requests SET answered_at = ?, answer = ?"  # noqa: S608 - fixed text; the held fragment takes our own column name
            " WHERE answered_at IS NULL AND requested_at < ?"
            " AND (claimed_at IS NULL OR claimed_at < ?)"
            f" AND NOT {_held_sql(agent)}"
            " AND NOT (first_key_until IS NOT NULL AND first_key_used_at IS NULL)",
            (to_iso(now), EXPIRED, to_iso(now - OPEN_TTL), stale),
        )
        # a request is claimed only when it is not HELD (the repo to clone); a wizard request's
        # one-time door for the lead's first key is (re)opened for ten minutes from the claim, not
        # from the click
        conn.execute(
            "UPDATE lead_start_requests SET claimed_by = ?, claimed_at = ?,"  # noqa: S608 - fixed text; the fragments take our own column name
            " first_key_until = CASE WHEN first_key_until IS NOT NULL AND first_key_used_at IS NULL"
            " THEN ? ELSE first_key_until END"
            " WHERE answered_at IS NULL AND (claimed_at IS NULL OR claimed_at < ?)"
            " AND (claimed_by IS NULL OR claimed_by != ?)"
            f" AND NOT {_held_sql(agent)}",
            (host_id, to_iso(now), to_iso(now + FIRST_KEY_TTL), stale, host_id),
        )
        rows = conn.execute(
            "SELECT r.id, r.agent_id, r.approved, r.first_key_until, r.first_key_used_at,"  # noqa: S608 - fixed text; the held fragment takes our own column name
            " a.last_seen_at,"
            " a.role, a.disabled, a.external, a.is_builder_reader, l.desired_account,"
            # CL-538: the root folder of the lead's ONE live project (CL-768: the claimant is this
            # install's working host, so the project's folders are on it)
            " CASE WHEN (SELECT COUNT(*) FROM projects p WHERE p.lead_id = r.agent_id"
            " AND p.archived_at IS NULL) = 1 THEN (SELECT p.root_folder FROM projects p"
            " WHERE p.lead_id = r.agent_id AND p.archived_at IS NULL)"
            " END AS project_root,"
            " l.session, l.kind, l.desired_model,"
            " l.desired_effort, l.cwd, l.placement, l.desired_program_dir, ca.config_dir"
            " FROM lead_start_requests r"
            " JOIN agents a ON a.principal_id = r.agent_id"
            " LEFT JOIN agent_lanes l ON l.agent_id = r.agent_id"
            " LEFT JOIN claude_accounts ca ON ca.id = l.desired_account"
            " WHERE r.answered_at IS NULL AND r.claimed_by = ?"
            f" AND NOT {_held_sql('r.agent_id')}"
            " ORDER BY r.rowid",
            (host_id,),
        ).fetchall()
    # CL-530, the claim re-check: what a machine is handed to START is a lead and nothing else
    # (never a builder reader, an external bot or a disabled agent), as it stands NOW; else the
    # request ends
    ended = [
        r
        for r in rows
        if (r["role"] != "lead" or r["disabled"] or r["external"] or r["is_builder_reader"])
    ]
    # and a request that carries the owner's approval is judged again right here against the
    # CURRENT rows
    with db.write() as conn:
        fetch2: Fetch = lambda sql, params: conn.execute(sql, params).fetchall()  # noqa: E731
        for r in rows:
            word = _drift(r, binding_of(fetch2, r["agent_id"]), _working(fetch2))
            if word is not None:
                _void(conn, r["id"], word)
                ended.append(r)
    if ended:
        with db.write() as conn:
            for r in ended:
                conn.execute(
                    "UPDATE lead_start_requests SET answered_at = ?, answer = 'not_your_team'"
                    " WHERE id = ? AND answered_at IS NULL",
                    (to_iso(now), r["id"]),
                )
        gone = {r["id"] for r in ended}
        rows = [r for r in rows if r["id"] not in gone]
    return [
        {
            "id": r["id"],
            "agent": r["agent_id"],
            "last_seen_at": r["last_seen_at"],
            # the door is open: wizard-made, unused, in time (the route checks all again)
            "first_key": r["first_key_until"] is not None
            and r["first_key_used_at"] is None
            and r["first_key_until"] >= to_iso(now),
            "lane": None
            if r["kind"] is None
            else {
                "session": r["session"],
                "kind": r["kind"],
                "model": r["desired_model"],
                "effort": r["desired_effort"],
                "cwd": r["cwd"],
                "where": r["placement"],
                # a claude lead comes back on ITS account (the lane's desired account)
                "claude_config_dir": r["config_dir"] if r["kind"] == "claude" else None,
                # CL-530: the account's NUMBER: the runner's own lane.toml names its folder
                "account_id": r["desired_account"] if r["kind"] == "claude" else None,
                "project_root": r["project_root"],
                # CL-744: a codex lead comes back on ITS own codex home (the lane's saved folder)
                "program_dir": r["desired_program_dir"],
            },
        }
        for r in rows
    ]


def answer(
    db: Database, bus: Bus | None, host_id: str, request_id: str, word: str, pane: str | None = None
) -> None:
    """`host_id` says how its start went: one word of `ANSWERS`, for a request it has claimed. The
    same word again is fine (a retry); another word for an answered request, a request another
    host holds or an unknown one is refused. With `ok` a `pane` (the lead's NEW pane) may come
    along: it is written into THAT lead's existing lane row, in the same transaction (see
    `_write_pane`); nothing else of the lane can be changed through a host key."""
    _refuse_folders_only(db, host_id)
    if word not in ANSWERS:
        raise ApiError("validation_error", "The answer is one of the fixed words")
    if pane is not None:
        if word != "ok":
            raise ApiError("validation_error", "A pane comes with ok only")
        rules.validate_ident(pane, "pane")
    void: str | None = None
    with write_tx(db, bus) as tx:
        row = tx.query_one("SELECT * FROM lead_start_requests WHERE id = ?", (request_id,))
        if row is None or row["claimed_by"] != host_id:
            raise ApiError("not_found", "No such request for this host")
        if row["answered_at"] is not None:
            if row["answer"] == word:
                return
            raise ApiError("conflict", "The request is already answered")
        void = _guard(tx, row, host_id)
        if void is None:
            tx.execute(
                "UPDATE lead_start_requests SET answered_at = ?, answer = ? WHERE id = ?",
                (now_iso(), word, request_id),
            )
            if pane is not None:
                _write_pane(tx, row, pane, host_id)
    if void is not None:  # the void was committed above; this answer wrote nothing
        raise ApiError("conflict", NO_LONGER_VALID, {"reason": void})


NO_LONGER_VALID = "This start is no longer valid: ask again"


def _guard(tx: Any, row: Any, host_id: str) -> str | None:
    """Right before a host acts on a request (reads it, registers its first key, answers it): the
    host must be THIS install's working host (anyone else: 404, as for an unknown request, CL-768),
    and the approval is compared with the CURRENT rows. A difference VOIDS the request (the fixed
    word is returned, the caller commits and refuses)."""
    if not _is_working_host(tx.conn, host_id):
        raise ApiError("not_found", "No such request for this host")
    read: Fetch = lambda sql, params: list(tx.query(sql, params))  # noqa: E731
    word = _drift(row, binding_of(read, row["agent_id"]), _working(read))
    if word is not None:
        _void(tx, row["id"], word)
        return word
    return None


def _write_pane(tx: Tx, row: Any, pane: str, host_id: str) -> None:
    """The lane row of the lead says what runs: a start puts the lead in a NEW pane, so the row's
    pane (and its workspace) is made true, `revision` + 1, with one audit row `lanes.upsert`
    (changed: pane, host_id). `host_id` is set to THIS host (CL-532 slice A: the only place a
    lane gets its host, from the authenticated host key's own id, never from a body). The
    audit's actor must be a principal and a host is none (`hs_` ids are not principal ids), so
    it is the person who asked for the start; the host is named in the entry's transition. No
    lane row, or the files deciding the lanes (`lanes_authority`): nothing is written."""
    authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
    lane = tx.query_one("SELECT id FROM agent_lanes WHERE agent_id = ?", (row["agent_id"],))
    if lane is None or authority is None or authority["value"] != "db":
        return
    tx.execute(
        "UPDATE agent_lanes SET pane = ?, workspace = ?, host_id = ?,"
        " revision = revision + 1 WHERE id = ?",
        (pane, pane.split(":")[0], host_id, lane["id"]),
    )
    revision = tx.query_one("SELECT revision FROM agent_lanes WHERE id = ?", (lane["id"],))
    assert revision is not None
    audit.record(
        tx,
        actor_id=row["requested_by"],
        action="lanes.upsert",
        target_id=lane["id"],
        evidence={"changed": ["pane", "host_id"], "revision": revision["revision"]},
        outcome="updated",
        transition=f"pane via host {host_id}",
    )
    delegations.emit(
        tx, "lane.updated", actor_id=row["requested_by"], payload={"laneId": lane["id"]}
    )


def register_first_key(
    db: Database, bus: Bus | None, host_id: str, request_id: str, digest: str
) -> str:
    """CL-421 (the coordinator's frame): the host that CLAIMED a request the owner's wizard click
    made registers the digest of that lead's FIRST key. The key itself stays on the machine; only
    its sha256 comes here. ONE transaction holds every condition:
      1. the request exists and this host holds its claim (else 404);
      2. it is still unanswered (409);
      3. the wizard opened the door and the ten minutes are not over (403);
      4. the door was not used before (409: every second try);
      5. the lead has NEVER had a key, read from `agent_keys` here (409), and the existing
         `register_first_key_in_tx` refuses everything else it refuses (a lead that is not plain,
         a protected name, an external bot, a digest already used).
    The key is registered as the owner whose click made the request. Returns the fingerprint.
    The audit entry's actor must be a principal and a host is none (`hs_` ids are not principal ids:
    `audit_entries.actor_id` references `principals`), so it is the owner, as in `_write_pane`; the
    authenticated host is named in the entry's transition and evidence."""
    _refuse_folders_only(db, host_id)
    if not _DIGEST_RE.fullmatch(digest):
        raise ApiError("validation_error", "the digest is not a sha256 hex digest")
    void: str | None = None
    fingerprint = ""
    with write_tx(db, bus) as tx:
        row = tx.query_one("SELECT * FROM lead_start_requests WHERE id = ?", (request_id,))
        if row is None or row["claimed_by"] != host_id:
            raise ApiError("not_found", "No such request for this host")
        if row["answered_at"] is not None:
            raise ApiError("conflict", "The request is already answered")
        void = _guard(
            tx, row, host_id
        )  # the approval is compared with the CURRENT rows; a difference closes the door
        if void is None:
            if row["first_key_used_at"] is not None:  # BEFORE the expiry: every second try is a 409
                raise ApiError("conflict", "The first key of this request was registered already")
            if row["first_key_until"] is None or row["first_key_until"] < now_iso():
                raise ApiError(
                    "forbidden", "No first key may be registered for this request", status=403
                )
            if tx.query_one("SELECT 1 FROM agent_keys WHERE agent_id = ?", (row["agent_id"],)):
                raise ApiError(
                    "conflict", "This lead has or had a key: only its owner gives it a new one"
                )
            fingerprint = register_first_key_in_tx(
                tx, actor_id=row["requested_by"], name=row["agent_id"], digest=digest
            )
            tx.execute(
                "UPDATE lead_start_requests SET first_key_used_at = ? WHERE id = ?",
                (now_iso(), request_id),
            )
            audit.record(
                tx,
                actor_id=row["requested_by"],
                action="lead.first_key_by_host",
                target_id=row["agent_id"],
                evidence={"request": request_id, "host": host_id, "fingerprint": fingerprint},
                outcome="registered",
                transition=f"first key via host {host_id}",
            )
    if void is not None:  # the void was committed above: the door is closed, no key was registered
        raise ApiError("conflict", NO_LONGER_VALID, {"reason": void})
    return fingerprint
