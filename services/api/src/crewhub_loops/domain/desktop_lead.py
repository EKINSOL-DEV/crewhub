"""CL-421 (CL-413 B1, design note CL-413-B): the first project lead made straight from the desktop
wizard's own click.

The owner's click is the confirm gate: the owner's signed-in session, with an Origin, on a card
that shows exactly what will be made, bound by a plan digest. In ONE transaction, as the owner,
and through functions that already exist, it makes the project, the lead's agent row, the lead's
lane row (pane empty) and one lead-start request. Nothing else:

  * the SERVER makes, reads, stores and sees NO key. The key and the pane are made on the machine by
    the existing road (`lead_starts`: the app's host watch claims the request and runs `crewhub lead
    start`, which makes `agent-<name>.key` 0400 in the lead's own secrets folder and sends only its
    digest);
  * nothing is started here: a request is queued for the job that already serves such requests;
  * the click makes a PLAIN lead (role `lead`, no coordinator, operator, launcher or crewhub-lead
    flag, not a protected name, not external);
  * `planDigest` covers the fields AND what only the server knows and could change under the owner's
    eyes (is the lead name, the slug, the key still free; does the server own the lanes). A click on
    a plan that moved writes nothing (409 `stale`).

The Confirm card (CL-240) stays for a lead asking from the chat: nothing of that road changes here.
"""

import hashlib
import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.models import ModelOut
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import (
    audit,
    automation_drafts,
    delegations,
    lead_starts,
    project_starts,
    projects,
)
from crewhub_loops.domain import models as model_list
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.agents import write_lane_in_tx
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.folders import validate_folder
from crewhub_loops.domain.hosts import working_host
from crewhub_loops.domain.owner_requests import AGENT_COLUMNS
from crewhub_loops.domain.tx import write_tx

PROBLEMS = (
    "name_taken",
    "slug_taken",
    "key_taken",
    "key_reserved",
    "files_authority",
    "no_host",
    "no_session",
)


def normalize(
    fields: dict[str, Any], known_types: Collection[str], models: list[ModelOut]
) -> dict[str, Any]:
    """The fields as they will be written, checked with the validators the lane write and
    `lead.new` use (a model starts with a letter or a digit, so it can never be a flag). CL-665: the
    effort is one the form offers for this program and model (`models.check_effort` over `models`,
    the list `GET /api/models` serves)."""
    name = rules.validate_lane_name(fields["lead_name"], field="leadName")
    if name in delegations.PROTECTED_NAMES:
        raise ApiError("not_your_team", "That name is reserved", status=403)
    rules.validate_kind(fields["kind"])
    rules.validate_model(fields["model"])
    rules.validate_ident(fields["session"], "session")
    rules.validate_cwd(fields["folder"])
    rules.validate_where(fields["where"])
    if fields["effort"] is not None:
        model_list.check_effort(models, fields["kind"], fields["model"], fields["effort"])
    if fields["project_type"] is not None:
        projects.validate_project_type(fields["project_type"], known_types)
    if (
        fields["install_drafts"] and fields["project_type"] is None
    ):  # CL-437b: the drafts belong to a type
        raise ApiError(
            "validation_error",
            "Choose a project type first: the draft rules belong to a type",
            {"field": "installDrafts", "reason": "needs_type"},
        )
    if fields["root_folder"] is not None:
        validate_folder(fields["root_folder"])
    # CL-530 part 2: only a SERVER install's click carries `start_from` (None or a repo); CL-768: it
    # names no computer
    server = "start_from" in fields
    start = fields.get("start_from")
    extra: dict[str, Any] = {}
    if server:
        if fields["root_folder"] is None or fields["root_folder"] != fields["folder"]:
            raise ApiError(
                "validation_error",
                "The lead works in the project's root folder: give the same folder for both",
                {"field": "folder"},
            )
    if start is not None:
        if not server:
            raise ApiError(
                "validation_error", "Only a web click names a repo", {"field": "startFrom"}
            )
        parsed = project_starts.parse_start_from(start["repo"], start.get("branch"))
        extra["start_from"] = {"repo": f"{parsed.owner}/{parsed.repo}", "branch": parsed.branch}
    elif "start_from" in fields:
        extra["start_from"] = None
    account = fields["account_id"]
    if fields["kind"] == "claude":
        account = 1 if account is None else account  # a claude lane needs an account (CL-388)
    elif account is not None:
        raise ApiError("conflict", "only a claude lane has an account", status=409)
    return {**fields, "lead_name": name, "account_id": account, **extra}


def problems_of(reader: Reader, fields: dict[str, Any], reserved: Collection[str]) -> list[str]:
    """What only the server knows, as fixed words."""
    found: list[str] = []
    if reader.query_one("SELECT 1 FROM principals WHERE id = ?", (fields["lead_name"],)):
        found.append("name_taken")
    if reader.query_one("SELECT 1 FROM projects WHERE slug = ?", (fields["project_slug"],)):
        found.append("slug_taken")
    check = projects.key_check(reader, fields["project_key"], reserved)
    if check["taken"]:
        found.append("key_taken")
    if check["reserved"]:
        found.append("key_reserved")
    authority = reader.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
    if authority is None or authority["value"] != "db":
        found.append("files_authority")
    if (
        "start_from" in fields
    ):  # a server click (CL-530 part 2); CL-768: THIS install's computer must be able to run it
        host = working_host(reader)
        if host is None:
            found.append("no_host")
        elif not session_ok(reader, host, fields["session"]):
            found.append("no_session")
    return found


def session_ok(reader: Reader, host_id: str, session: str) -> bool:
    """The computer's own report names a RUNNING herdr session of that name (a computer that has
    not reported yet cannot say: not refused here, the start says `no_session`)."""
    report = reader.query_one(
        "SELECT herdr_sessions FROM host_reports WHERE host_id = ?", (host_id,)
    )
    if report is None:
        return True
    try:
        sessions = json.loads(report["herdr_sessions"])
    except ValueError:
        return True
    return any(
        isinstance(s, dict) and s.get("name") == session and s.get("running") for s in sessions
    )


def resolve_account(reader: Reader, fields: dict[str, Any]) -> dict[str, Any] | None:
    """The account the lane will get, RESOLVED now: its number and its config folder (None = the
    standard account). The digest covers the folder, not just the number (CL-421, the outside
    review): an account re-pointed between the card and the click is `stale`. None for a lane with
    no account; 409 when the number names no account."""
    if fields["account_id"] is None:
        return None
    row = reader.query_one(
        "SELECT id, config_dir FROM claude_accounts WHERE id = ?", (fields["account_id"],)
    )
    if row is None:
        raise ApiError("conflict", "there is no claude account with that number", status=409)
    return {
        "id": int(row["id"]),
        "configDir": None if row["config_dir"] is None else str(row["config_dir"]),
    }


def draft_snapshot(fields: dict[str, Any], config_dir: Path | None) -> list[dict[str, Any]]:
    """CL-437b: the drafts the click will install, READ ONCE and complete (name, when, filters,
    actions, why, as the Automations tab's button reads them from the drafts file): none when the
    owner did not choose the template. The digest covers all of it and the click installs exactly
    this list, so a draft edited after the card is `stale` and never installed in another form."""
    if not fields["install_drafts"] or config_dir is None:
        return []
    return list(automation_drafts.for_type(config_dir, fields["project_type"])["drafts"])


def digest_of(
    fields: dict[str, Any],
    problems: list[str],
    account: dict[str, Any] | None,
    drafts: list[dict[str, Any]],
) -> str:
    canonical = json.dumps(
        {"v": 4, "fields": fields, "problems": problems, "account": account, "drafts": drafts},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _plan(
    reader: Reader,
    fields: dict[str, Any],
    reserved: Collection[str],
    known_types: Collection[str],
    config_dir: Path | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The card and the draft snapshot its digest covers (the drafts file is read here, once)."""
    # CL-665: the model list as `GET /api/models` reads it (the same function, the same folder)
    models = [] if config_dir is None else model_list.read_models(config_dir)
    clean = normalize(fields, known_types, models)
    found = problems_of(reader, clean, reserved)
    account = resolve_account(reader, clean)
    snapshot = draft_snapshot(clean, config_dir)
    card = {
        "fields": clean,
        "problems": found,
        "account": account,
        "drafts": [str(d["name"]) for d in snapshot],
        "digest": digest_of(clean, found, account, snapshot),
    }
    return card, snapshot


def plan(
    reader: Reader,
    fields: dict[str, Any],
    reserved: Collection[str],
    known_types: Collection[str],
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """The card: the normalized fields, the server's problems (fixed words), the names of the drafts
    the click would install and the digest (it covers the drafts IN FULL)."""
    card = _plan(reader, fields, reserved, known_types, config_dir)[0]
    # CL-681 (a named exception, the coordinator's word): a lead name that looks like a key is
    # refused by the create's audit for certain, so the plan says so instead of a 200; the LAST
    # check, after every refusal of the plan itself
    rules.validate_new_name(card["fields"]["lead_name"], field="leadName")
    return card


def create(
    db: Database,
    bus: Bus | None,
    principal: Principal,
    fields: dict[str, Any],
    digest: str,
    *,
    reserved: Collection[str],
    known_types: Collection[str],
    config_dir: Path | None = None,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """The owner's click. A plan that moved (a changed choice of the rule template included) is 409
    `stale` before anything is written; then ONE transaction makes everything or nothing
    (`exists` / `conflict` from the functions it calls roll all of it back). A draft rule the
    validator refuses is REPORTED, never a reason to stop the project or the lead."""
    current, snapshot = _plan(db, fields, reserved, known_types, config_dir)
    if digest != current["digest"]:
        raise ApiError("stale", "The plan changed since it was shown: look at it again", status=409)
    if current["problems"]:
        word = current["problems"][0]
        raise ApiError(
            "conflict" if word == "files_authority" else "exists",
            "This cannot be made now",
            {"reason": word},
            status=409,
        )
    f = current["fields"]
    owner = principal.id
    with write_tx(db, bus) as tx:
        if resolve_account(tx, f) != current["account"]:  # re-checked in the transaction itself
            raise ApiError("stale", "The account changed since the plan was shown", status=409)
        create_agent_rows(
            tx,
            actor_id=owner,
            name=f["lead_name"],
            display_name=f["lead_name"],
            herdr_session=f["session"],
            role="lead",
        )
        start = f.get("start_from")
        projects.create_project_tx(
            tx,
            action=projects.CREATE_ARCHIVE,
            slug=f["project_slug"],
            key=f["project_key"],
            name=f["project_name"],
            lead_id=f["lead_name"],
            herdr_session=f["session"],
            actor_id=owner,
            root_folder=f["root_folder"],
            reserved=reserved,
            strict_lead=True,
            authorization=principal,
            type=f["project_type"],
            known_types=known_types,
            start_from=None
            if start is None
            else project_starts.parse_start_from(start["repo"], start["branch"]),
        )
        installed = None
        if f["install_drafts"] and config_dir is not None and skills_dir is not None:
            # the SAME install function as the Automations tab's button, inside this transaction:
            # drafts, the project's automations switch untouched (OFF)
            installed = automation_drafts.install_in_tx(
                tx,
                principal=principal,
                slug=f["project_slug"],
                config_dir=config_dir,
                skills_dir=skills_dir,
                drafts=snapshot,  # exactly what the digest covered: no second read of the file
            )
        agent = tx.query_one(
            f"SELECT {AGENT_COLUMNS} FROM agents WHERE principal_id = ?",  # noqa: S608 - fixed text
            (f["lead_name"],),
        )
        assert agent is not None
        write_lane_in_tx(
            tx,
            actor_id=owner,
            name=f["lead_name"],
            agent=agent,
            session=f["session"],
            pane=None,
            kind=f["kind"],
            model=f["model"],
            effort=f["effort"],
            cwd=f["folder"],
            account_dir=None,
            account_id=f["account_id"],
            where=f["where"],
            expect_absent=True,
        )
        server_click = "start_from" in f
        request = lead_starts.open_request(
            tx.conn,
            f["lead_name"],
            owner,
            first_key=True,
            approve=server_click,  # the web click: what the owner approved stays on it
        )
        audit.record(
            tx,
            actor_id=owner,
            action="desktop.lead_create",
            target_id=f["lead_name"],
            evidence={"project": f["project_slug"], "program": f["kind"]},
            outcome="created",
        )
    return {
        "project_slug": f["project_slug"],
        "project_key": f["project_key"],
        "lead": f["lead_name"],
        "request": request,
        "drafts": installed,
    }
