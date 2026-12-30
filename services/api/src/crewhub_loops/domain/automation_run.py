"""CL-312 S4: carrying automations out. Called from `write_tx` and nowhere else: after the caller's
body, BEFORE the commit, in the SAME transaction, so a ticket change and what the automations did
with it are one atomic fact.

What runs: for each event `Tx.emit` recorded as a candidate (ticket.created, ticket.moved with
from != to, ticket.archived, release.published = a release published, on its carrier ticket: the
SAME mapping as the preview; a draft's `release.created` is not one), the project's `on`
automations of a project whose switch is ON.
`plan()` (S2, pure) decides what each would do; this module only applies it, as the principal
`system`, with the closed verbs of `rules.ACTION_TYPES`: it never calls a public
route, so it cannot do more than the list, whatever a stored rule says (the never list is refused
again here).

Safety, in this order: idempotent (an `INSERT OR IGNORE` of the run row, UNIQUE (automation,
event), BEFORE acting: an event evaluated twice fires once); isolated (each automation in its own
SAVEPOINT: an exception rolls back that automation only and is recorded as a `failed` run; the
ticket change and the other automations go on, and a bug anywhere in this module is logged and
never blocks the write); no loop (everything an automation emits carries `payload.automation`,
and `Tx.emit` never records such an event as a candidate). Nothing here is a route or a request.
"""

import logging
import sqlite3
import time
from datetime import timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.progress import checked_progress_text
from crewhub_loops.domain import automation_decider, subtasks, waits
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.activity import excerpt
from crewhub_loops.domain.agent_validation import redact_copied, redact_key_like
from crewhub_loops.domain.ticket_write import (
    Assignment,
    TicketChange,
    change_assignee,
    change_ticket,
)
from crewhub_loops.domain.tx import Tx, dumps
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

logger = logging.getLogger(__name__)

SYSTEM = "system"
WHEN_OF = {
    "ticket.created": "created",
    "ticket.moved": "moved",
    "ticket.archived": "archived",
    "release.published": "release_published",  # CL-498 S4: was `release.created`, the draft
    "ticket.quiet": "quiet",  # CL-312 7a: emitted by the quiet job
    "ticket.assigned": "assigned",  # CL-312 7c: `Tx.emit` makes it from a ticket.updated
}
MAX_EVENTS = (
    50  # candidates handled per transaction; the rest are RECORDED as skipped, never dropped
)
MAX_ACTIONS = 20  # actions applied per event, across ALL its automations
OVERFLOW = f"too many events in one change ({MAX_EVENTS})"
LIMIT = f"the action limit per event ({MAX_ACTIONS})"
BENIGN = (
    "already sent by",
    rules.SAME_PERSON,
    "the ticket already has the label",
    "an earlier automation adds",
    rules.CHECKLIST_THERE,
)
_SKILL_FIELDS = {
    "add_label": {"type", "label"},
    "ask": {"type", "agent", "instruction", "skill"},
    "send_to": {"type", "agent"},
    "ask_person": {"type", "person", "question"},
    "add_checklist": {"type", "title", "items"},
    "write_report": {"type", "title", "summary"},
}


def run(tx: Tx) -> None:
    """The hook. Never raises: whatever goes wrong here is logged and the write goes on. Events
    beyond `MAX_EVENTS` are not dropped silently: ONE summary row (and ONE event) per matching
    automation says so, however many events there were (CL-380: the bookkeeping is bounded by the
    number of automations, not by the size of the change)."""
    candidates, tx.automation_candidates = tx.automation_candidates, []
    tx.in_automation = True
    try:
        for candidate in candidates[:MAX_EVENTS]:
            if tx.automation_deadline is not None and time.monotonic() >= tx.automation_deadline:
                logger.info("automations: out of time; the rest is offered again next tick")
                break
            _run_one(tx, candidate)
        if len(candidates) > MAX_EVENTS:
            tx.execute("SAVEPOINT automation_event")
            try:
                _skip_events(tx, candidates[MAX_EVENTS:])
                tx.execute("RELEASE SAVEPOINT automation_event")
            except Exception:
                logger.exception("automations: the overflow was not recorded; the write goes on")
                tx.execute("ROLLBACK TO SAVEPOINT automation_event")
                tx.execute("RELEASE SAVEPOINT automation_event")
    finally:
        tx.in_automation = False


def _run_one(tx: Tx, candidate: dict[str, Any]) -> bool:
    """One event as one unit. False: nothing of it is applied."""
    try:
        with tx.savepoint():
            _run_event(tx, candidate)
        return True
    except automation_decider.UndecidedError:
        _keep(tx, candidate)
    except Exception:
        logger.exception("automations: an event could not be handled; the write goes on")
    return False


def _keep(tx: Tx, candidate: dict[str, Any]) -> None:
    """The plugin gave no right answer: the event waits. A quiet ticket is found again by the quiet
    job, so it is never kept."""
    from crewhub_loops.domain import automation_recovery_store as store  # noqa: PLC0415 - a cycle
    from crewhub_loops.domain import automation_replay  # noqa: PLC0415 - the same cycle

    try:
        with tx.savepoint():
            saved = automation_replay.capture(tx, candidate)
            if saved is not None:
                store.retain(tx, saved)
    except Exception:
        logger.exception("automations: a waiting event was not recorded; the write goes on")


def run_again(tx: Tx, candidate: dict[str, Any]) -> bool:
    """A waiting event, with its original number, so no rule can run twice for it."""
    tx.in_automation = True
    try:
        return _run_one(tx, candidate)
    finally:
        tx.in_automation = False


def _refused(action: Any) -> str | None:
    """A sentence when a STORED action is not in the closed vocabulary (the never list, at run time
    too: the same rules as at save: a reserved label, a non-plain instruction)."""
    if not isinstance(action, dict) or action.get("type") not in rules.ACTION_TYPES:
        kind = action.get("type") if isinstance(action, dict) else None
        if not isinstance(kind, str) or kind == "unreadable":
            return f"refused: {rules.ACTIONS_UNREADABLE}"
        never = rules.NEVER_TYPES.get(kind.lower())
        return (
            f"refused: an automation can never {never}"
            if never
            else f"refused: '{kind}' is not an action"
        )
    if set(action) - _SKILL_FIELDS[action["type"]]:
        return "refused: the action has a field that is not part of it"
    if action["type"] == "add_label" and action.get("label") in rules.RESERVED_LABELS:
        return f"refused: '{action['label']}' is a reserved label"
    if action["type"] == "ask":
        text = action.get("instruction")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > rules.INSTRUCTION_MAX
            or not rules._is_plain(text)
        ):
            return "refused: the instruction is not plain text of at most 280 characters"
    if action["type"] == "add_checklist":
        if rules.checklist_problem(action.get("items"), action.get("title")) is not None:
            return "refused: the list is not 1 to 8 plain lines of at most 120 characters"
    if action["type"] == "write_report":
        why = rules.report_problem(action.get("title"), action.get("summary"))
        if why is not None:
            return f"refused: the report {why[0]} is not plain text with the allowed placeholders"
    if action["type"] == "ask_person":
        text = action.get("question")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > rules.INSTRUCTION_MAX
            or not rules._is_plain(text)
            or not isinstance(action.get("person"), str)
        ):
            return "refused: the question is not plain text of at most 280 characters"
    return None


def _rule_of(row: sqlite3.Row) -> rules.RuleView:
    return rules._rule_view(row)


def _project_and_rules(tx: Tx, project_id: str) -> tuple[sqlite3.Row, list[sqlite3.Row]] | None:
    """(the project, its `on` automations) when automations are in play for it (not archived, the
    switch ON, at least one `on`), else None."""
    project = tx.query_one("SELECT * FROM projects WHERE id = ?", (project_id,))
    if project is None or project["archived_at"] is not None:
        return None
    switch = tx.query_one(
        "SELECT enabled FROM automation_settings WHERE project_id = ?", (project["id"],)
    )
    if switch is None or not switch["enabled"]:
        return None  # a project works as today until a person turns automations on
    rows = tx.query(
        "SELECT * FROM automations WHERE project_id = ? AND state = 'on' AND deleted_at IS NULL",
        (project["id"],),
    )
    return (project, rows) if rows else None


def _context(
    tx: Tx, candidate: dict[str, Any], cache: dict[str, Any] | None = None
) -> tuple[sqlite3.Row, sqlite3.Row, rules.EventView, list[sqlite3.Row]] | None:
    """(ticket, project, event, the project's `on` automations) of a candidate, or None when
    automations are not in play for it (no ticket, an archived project, the switch off, none on)."""
    ticket_id = candidate["ticket_id"]
    if ticket_id is None:
        return None
    ticket_row = tx.query_one("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
    if ticket_row is None:
        return None
    project_id = ticket_row["project_id"]
    if cache is not None and project_id in cache:
        found = cache[project_id]
    else:
        found = _project_and_rules(tx, project_id)
        if cache is not None:
            cache[project_id] = found
    if found is None:
        return None
    project, rows = found
    payload = candidate["payload"]
    moved = candidate["type"] == "ticket.moved"
    extra: dict[str, Any] = {}
    if candidate["type"] == "ticket.assigned":  # who it was assigned to, read LIVE (kind and role)
        new = rules.assigned_new(payload)
        if new is None:
            return None
        actor = candidate.get("actor_id")
        extra = {
            "assignee_id": new,
            "assignee_old": (payload.get("assignee") or {}).get("old"),
            "actor_id": actor,
            **rules.assignment_facts(tx, new, actor),
        }
    if candidate["type"] == "ticket.quiet":
        extra = {"quiet_in": payload.get("status"), "quiet_minutes": payload.get("minutes")}
    event = rules.EventView(
        type=WHEN_OF[candidate["type"]],
        seq=int(candidate["seq"]),
        ts=now_iso(),
        from_status=payload.get("from") if moved else None,
        to_status=payload.get("to") if moved else None,
        **extra,
    )
    return ticket_row, project, event, rows


def _skip_events(tx: Tx, candidates: list[dict[str, Any]]) -> None:
    """The events beyond the per-change cap (CL-380): no plan, no comment. ONE summary run row per
    matching automation per transaction (outcome `partial`, `needs_you`, the number of events not
    handled in `parts_json`) and ONE `automation.ran` event for it, so a person can see that it did
    NOT act: the rows are bounded by the number of automations, never by the number of events."""
    cache: dict[str, Any] = {}
    views: dict[str, rules.RuleView | None] = {}  # each stored body is read once
    summary: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        context = _context(tx, candidate, cache)
        if context is None:
            continue
        ticket, project, event, rows = context
        for row in rows:
            rule_id = str(row["id"])
            if rule_id not in views:
                try:
                    views[rule_id] = _rule_of(row)
                except Exception:
                    logger.warning("automations: %s has a stored body that cannot be read", rule_id)
                    views[rule_id] = None
            view = views[rule_id]
            if view is None or not rules._when_matches(view, event):
                continue
            entry = summary.setdefault(
                rule_id,
                {"view": view, "project": project, "ticket": ticket, "event": event, "count": 0},
            )
            entry["count"] += 1
    for entry in summary.values():
        parts = [
            {
                "action": "run",
                "ok": False,
                "skipped": True,
                "reason": OVERFLOW,
                "notHandled": entry["count"],
            }
        ]
        run_id = _record(
            tx,
            entry["view"],
            entry["project"],
            entry["ticket"],
            entry["event"],
            "partial",
            parts,
            True,
        )
        if run_id is not None:
            _announce(tx, entry["view"], run_id, str(entry["ticket"]["id"]), "partial")


def _run_event(tx: Tx, candidate: dict[str, Any]) -> None:
    decider = tx.automation_decider
    context = _context(tx, candidate)
    if context is None:
        return
    ticket_row, project, event, rows = context
    ticket_id = str(ticket_row["id"])
    runnable: list[rules.RuleView] = []
    for row in rows:
        try:
            view = _rule_of(row)
        except Exception:
            logger.warning("automations: %s has a stored body that cannot be read", row["id"])
            continue
        if not rules._when_matches(view, event):
            continue
        if rules.paused_instead(tx, row, str(project["slug"]), actor_id=SYSTEM):
            continue
        bad = next((why for a in view.actions if (why := _refused(a)) is not None), None)
        if bad is None and rules.unreadable_filters(view.filters):
            bad = f"refused: {rules.FILTER_UNREADABLE}"
        if bad is None and decider is not None and decider.decides and not decider.accepts(view):
            bad = "refused: the automation plugin cannot read this rule"
        if bad is not None:  # the never list at run time: a failed run, nothing is done
            parts = [{"action": "refused", "ok": False, "reason": bad}]
            run_id = _record(tx, view, project, ticket_row, event, "failed", parts, False)
            if run_id is not None:
                _trace(tx, view, run_id, ticket_id, "failed", parts)
            continue
        runnable.append(view)
    if not runnable:
        return
    from crewhub_loops.api.routers.skills import (
        skills_dir,  # noqa: PLC0415 - where the reviewed skills live
    )

    ticket = rules._ticket_view(tx, ticket_id)
    facts = rules._project_view(tx, project, runnable, skills_dir())
    # A label or a send is reserved only by a rule that REALLY ran: when one is rolled back, the
    # rest are planned again without it (the plan is pure: the earlier ones come out the same).
    budget = [MAX_ACTIONS]
    finished: set[str] = set()
    excluded: set[str] = set()
    while True:
        live = [r for r in runnable if r.id not in excluded]
        if live and decider is not None:
            question = (str(project["id"]), live, event, ticket, facts)
            if decider.decides:
                decider.check(tx, *question)
            else:
                decider.compare(tx, *question)
        planned = rules.plan(live, event, ticket, facts)
        for item in planned:
            if item.result != "would_act" or item.rule.id in finished:
                continue
            finished.add(item.rule.id)
            if not _run_rule(tx, item, project, ticket_row, event, budget):
                excluded.add(item.rule.id)
                break  # plan again for the rest
        else:
            if event.type == "quiet":
                _record_stopped(tx, planned, project, ticket_row, event)
            return


def _record_stopped(
    tx: Tx,
    planned: list[rules.PlannedRule],
    project: sqlite3.Row,
    ticket: sqlite3.Row,
    event: rules.EventView,
) -> None:
    """CL-424: a rule that an earlier rule's `stopAfter` kept from running gets a run row of its
    own (ok, nothing done, no comment, no event). For the time trigger this row is the durable
    record "evaluated for this stretch": without it the quiet job would offer the event again
    every tick. It is written in the savepoint of the event, so it exists only when the hook
    itself finished."""
    for item in planned:
        if item.result == "stopped":
            parts = [{"action": "stopped", "ok": True, "skipped": True, "reason": item.reason}]
            _record(tx, item.rule, project, ticket, event, "ok", parts, False)


def _flag(rule: rules.RuleView) -> dict[str, Any]:
    return {"automation": {"id": rule.id, "name": rule.name}}


def _record(
    tx: Tx,
    rule: rules.RuleView,
    project: sqlite3.Row,
    ticket: sqlite3.Row,
    event: rules.EventView,
    outcome: str,
    parts: list[dict[str, Any]],
    needs_you: bool,
) -> str | None:
    """INSERT OR IGNORE the run row (UNIQUE automation + event): the id, or None when this event
    already ran."""
    run_id = new_id(PREFIXES["automation_run"])
    cur = tx.execute(
        "INSERT OR IGNORE INTO automation_runs (id, automation_id, project_id, ticket_id,"
        " event_seq, ts, outcome, parts_json, needs_you) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            rule.id,
            project["id"],
            ticket["id"],
            event.seq,
            now_iso(),
            outcome,
            dumps(parts),
            int(needs_you),
        ),
    )
    return run_id if cur.rowcount == 1 else None


def _run_rule(
    tx: Tx,
    planned: rules.PlannedRule,
    project: sqlite3.Row,
    ticket: sqlite3.Row,
    event: rules.EventView,
    budget: list[int],
) -> bool:
    """Run ONE automation in its own SAVEPOINT. True: it is released (committed with the write).
    False: it was rolled back and recorded as `failed`; it reserved nothing."""
    rule = planned.rule
    tx.execute("SAVEPOINT automation_rule")
    spent = 0
    try:
        run_id = _record(tx, rule, project, ticket, event, "ok", [], False)  # BEFORE acting
        if run_id is None:
            tx.execute("RELEASE SAVEPOINT automation_rule")
            return True  # this event already ran for this automation: once
        parts, problems, needs_you, done = [], 0, False, 0
        if rule.filters.get("template"):  # CL-373: the run record names the template it matched
            parts.append(
                {
                    "action": "matched",
                    "ok": True,
                    "skipped": True,
                    "template": rule.filters["template"],
                }
            )
        for planned_action in planned.actions:
            action = planned_action.action
            if planned_action.verdict == "skipped":
                benign = planned_action.reason is not None and planned_action.reason.startswith(
                    BENIGN
                )
                parts.append(
                    {
                        "action": action["type"],
                        "ok": benign,
                        "skipped": True,
                        "reason": planned_action.reason,
                    }
                )
                if not benign:
                    problems += 1
                    needs_you = needs_you or action["type"] in ("ask", "send_to", "ask_person")
                continue
            if budget[0] - spent <= 0:  # one cap per EVENT, across all its automations
                parts.append(
                    {"action": action["type"], "ok": False, "skipped": True, "reason": LIMIT}
                )
                problems += 1
                needs_you = needs_you or action["type"] in ("ask", "send_to", "ask_person")
                continue
            applied = _apply(tx, rule, action, str(ticket["id"]), project)
            parts.append(applied)
            spent += 1
            if applied.get("ok") is False:  # refused while applying: the run is partial
                problems += 1
                needs_you = needs_you or action["type"] in ("ask", "send_to", "ask_person")
            if not applied.get("skipped"):  # "already assigned" / "has the label": skipped
                done += 1
        outcome = "partial" if problems else "ok"
        tx.execute(
            "UPDATE automation_runs SET outcome = ?, parts_json = ?, needs_you = ? WHERE id = ?",
            (outcome, dumps(parts), int(needs_you), run_id),
        )
        # a run of skips only leaves no comment (CL-380)
        _trace(tx, rule, run_id, str(ticket["id"]), outcome, parts, comment=bool(done))
        tx.execute("RELEASE SAVEPOINT automation_rule")
        budget[0] -= spent
        return True
    except Exception as exc:
        logger.exception("automations: %s failed on %s", rule.id, ticket["key"])
        tx.execute("ROLLBACK TO SAVEPOINT automation_rule")
        tx.execute("RELEASE SAVEPOINT automation_rule")
        parts = [{"action": "run", "ok": False, "reason": f"it failed ({type(exc).__name__})"}]
        failed = _record(tx, rule, project, ticket, event, "failed", parts, False)
        if failed is not None:
            _trace(tx, rule, failed, str(ticket["id"]), "failed", parts)
        return False


# -- the closed verbs, as `system` ------------------------------------------------------------


def _event(
    tx: Tx, type_: str, rule: rules.RuleView, ticket_id: str, payload: dict[str, Any]
) -> int:
    return tx.emit(type_, actor_id=SYSTEM, ticket_id=ticket_id, payload={**payload, **_flag(rule)})


def _apply(
    tx: Tx, rule: rules.RuleView, action: dict[str, Any], ticket_id: str, project: sqlite3.Row
) -> dict[str, Any]:
    if action["type"] == "add_label":
        return _apply_add_label(tx, rule, action["label"], ticket_id, project)
    if action["type"] == "ask":
        return _apply_ask(tx, rule, action, ticket_id, project)
    if action["type"] == "ask_person":
        return _apply_ask_person(tx, rule, action, ticket_id)
    if action["type"] == "add_checklist":
        return _apply_add_checklist(tx, rule, action, ticket_id)
    if action["type"] == "write_report":
        return _apply_write_report(tx, rule, action, ticket_id, project)
    return _apply_send_to(tx, rule, action["agent"], ticket_id, project)


def _apply_add_label(
    tx: Tx, rule: rules.RuleView, label: str, ticket_id: str, project: sqlite3.Row
) -> dict[str, Any]:
    if label in rules.RESERVED_LABELS:  # the same refusal as at save (and `_refused` before this)
        return {"action": "add_label", "ok": False, "reason": f"'{label}' is a reserved label"}
    row = tx.query_one(
        "SELECT id FROM labels WHERE name = ? AND (project_id = ? OR project_id IS NULL)"
        " ORDER BY project_id IS NULL, id LIMIT 1",
        (label, project["id"]),
    )
    if row is None:
        return {
            "action": "add_label",
            "ok": False,
            "reason": f"the label {label} does not exist in this project",
        }
    before = sorted(
        r["name"]
        for r in tx.query(
            "SELECT l.name FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
            " WHERE tl.ticket_id = ?",
            (ticket_id,),
        )
    )
    if label in before:
        return {
            "action": "add_label",
            "ok": True,
            "skipped": True,
            "reason": "the ticket already has the label",
        }
    actions = ("add_label",)
    entry = Entry("ticket_labels", "insert", ticket_id, key=str(row["id"]), actions=actions)
    with authorize(tx, actions, (entry,)):
        tx.execute(
            "INSERT OR IGNORE INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
            (ticket_id, row["id"]),
        )
    bookkeeping = Entry(
        "tickets", "update", ticket_id, columns=frozenset({"bookkeeping"}), actions=actions
    )
    change_ticket(tx, ticket_id, intent=TicketChange(tx.write_identity, bookkeeping))
    tx.add_history(ticket_id, SYSTEM, "labels", before, sorted([*before, label]))
    _event(tx, "ticket.updated", rule, ticket_id, {"changed": ["labels"]})
    return {"action": "add_label", "ok": True, "detail": f"added the label {label}"}


def _apply_add_checklist(
    tx: Tx, rule: rules.RuleView, action: dict[str, Any], ticket_id: str
) -> dict[str, Any]:
    """CL-373 b: put the rule's list on the ticket ONCE (UNIQUE (ticket, rule): the same event
    twice, or another event of the same rule, adds nothing). The list is fixed from now on (the
    migration's triggers); the ticket's own text and version are not touched, and no history row
    is written (`ticket_history.field` is a closed list: widening it would rebuild a table, and
    this part is create-only)."""
    if tx.query_one(
        "SELECT 1 FROM ticket_checklists WHERE ticket_id = ? AND automation_id = ?",
        (ticket_id, rule.id),
    ):
        return {
            "action": "add_checklist",
            "ok": True,
            "skipped": True,
            "reason": rules.CHECKLIST_THERE,
        }
    now = now_iso()
    title = action.get("title") or rules.CHECKLIST_DEFAULT_TITLE
    list_id = new_id(PREFIXES["checklist"])
    tx.execute(
        "INSERT INTO ticket_checklists (id, ticket_id, automation_id, title, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (list_id, ticket_id, rule.id, title, now),
    )
    for position, line in enumerate(action["items"]):
        tx.execute(
            "INSERT INTO ticket_checklist_items (id, checklist_id, position, text)"
            " VALUES (?, ?, ?, ?)",
            (new_id(PREFIXES["checklist_item"]), list_id, position, line),
        )
    _event(tx, "ticket.updated", rule, ticket_id, {"changed": ["checklist"]})
    return {
        "action": "add_checklist",
        "ok": True,
        "detail": f"put the list '{title}' ({len(action['items'])} lines) on the ticket",
    }


def _apply_write_report(
    tx: Tx, rule: rules.RuleView, action: dict[str, Any], ticket_id: str, project: sqlite3.Row
) -> dict[str, Any]:
    """CL-498 S4: write ONE report in the project, as `system`, in the transaction of the event.
    The title and the summary take only the closed placeholders ({ticket}, {key}, {moment},
    {release}); each value is made one plain line first, so a ticket title cannot add markup or a
    second line. The body is FACTS (the rule's name, the moment, the ticket, the release), all text
    nodes. Created by the same function as every report (the validator, the key-like refusal, the
    cap of 100 automatic reports a day per project): a refusal is a part that is not ok."""
    from crewhub_loops.domain import reports  # noqa: PLC0415 - reports import comments, not us

    ticket = tx.query_one("SELECT key, title FROM tickets WHERE id = ?", (ticket_id,))
    release = tx.query_one(
        "SELECT version, title, number FROM releases WHERE ticket_id = ?", (ticket_id,)
    )
    if ticket is None:
        return {"action": "write_report", "ok": False, "reason": "the ticket is gone"}
    label = (
        ""
        if release is None
        else reports.copied(
            str(release["version"] or release["title"] or f"#{release['number']}"), 80
        )
    )
    values = {
        "ticket": reports.copied(ticket["title"], 80),
        "key": reports.plain(ticket["key"], 40),
        "moment": rule.moment.replace("_", " "),
        "release": label,
    }

    def fill(text: str, limit: int) -> str:
        # the COMPLETED expansion is redacted (a literal of the template, or a shape formed across a
        # placeholder), so what the validator refuses can never reach it
        return reports.copied(rules._TOKEN.sub(lambda m: values.get(m.group(1), ""), text), limit)

    lines = [
        f'Written by the automation "{redact_key_like(rules.display_name(rule.name))}"'
        f" when {values['moment']}.",
        f"Ticket: {values['key']} {values['ticket']}",
    ]
    if label:
        lines.append(f"Release: {label}")
    body, text = reports.facts_body(lines)
    try:
        row = reports.create_report_in_tx(
            tx,
            str(project["slug"]),
            actor_id=SYSTEM,
            title=fill(action["title"], reports.TITLE_MAX),
            summary=fill(action["summary"], rules.REPORT_SUMMARY_MAX),
            body=body,
            body_text=text,
            source="automation",
            source_ref=rule.id,
            payload_extra=_flag(rule),
        )
    except ApiError as err:
        return {"action": "write_report", "ok": False, "reason": err.message}
    return {
        "action": "write_report",
        "ok": True,
        "detail": f"wrote report {row['number']} in the project",
    }


def _lead_or(project: sqlite3.Row, agent: str) -> str:
    return str(project["lead_id"]) if agent == rules.LEAD else agent


def _apply_send_to(
    tx: Tx, rule: rules.RuleView, agent: str, ticket_id: str, project: sqlite3.Row
) -> dict[str, Any]:
    who = _lead_or(project, agent)
    ticket = tx.query_one(
        "SELECT assignee_id, parent_id, key FROM tickets WHERE id = ?", (ticket_id,)
    )
    assert ticket is not None
    if ticket["assignee_id"] == who:
        return {
            "action": "send_to",
            "ok": True,
            "skipped": True,
            "agent": who,
            "reason": f"already assigned to {who}",
        }
    assignment = Assignment(tx.write_identity, ticket_id, SYSTEM, who, ("send_to",))
    change_assignee(tx, ticket_id, SYSTEM, who, assignment=assignment)
    seq = _event(tx, "ticket.updated", rule, ticket_id, {"changed": ["assignee"]})
    tx.add_delivery(
        seq, who, ticket_id, "assigned"
    )  # the existing reason; the line says `from system: automation "<name>"`
    if subtasks.is_subtask(ticket):
        # CL-617: the parent is told, as by every other writer that gives a subtask an assignee
        # (its history row and its `ticket.updated`); flagged like all an automation emits (no loop)
        subtasks.note_change(
            tx,
            SYSTEM,
            str(ticket["parent_id"]),
            str(ticket["key"]),
            "assigned",
            ticket["assignee_id"],
            who,
            attribution=_flag(rule),
        )
    return {"action": "send_to", "ok": True, "agent": who, "detail": f"sent to {who}"}


def _apply_ask(
    tx: Tx, rule: rules.RuleView, action: dict[str, Any], ticket_id: str, project: sqlite3.Row
) -> dict[str, Any]:

    who = _lead_or(project, action["agent"])
    skill = action.get("skill")
    text = f'Automation "{rules.display_name(rule.name)}" asks {who}: {action["instruction"]}' + (
        f" Use the skill {skill}: crewhub skill show {skill}" if skill else ""
    )
    comment_id, comment_seq = _comment(tx, rule, ticket_id, text)
    ticket = tx.query_one("SELECT waiting_on_id FROM tickets WHERE id = ?", (ticket_id,))
    assert ticket is not None
    kept = None
    holder = ticket["waiting_on_id"]
    if holder is not None and holder != who and _is_person(tx, holder):
        kept = holder  # a question already waits on a person: not overwritten
    elif holder != who:
        entry = Entry(
            "tickets",
            "update",
            ticket_id,
            columns=frozenset({"wait", "bookkeeping"}),
            actions=("ask",),
        )
        fields = {"waiting_on_id": who}
        change_ticket(tx, ticket_id, fields, intent=TicketChange(tx.write_identity, entry, fields))
        tx.add_history(ticket_id, SYSTEM, "waiting_on", holder, who)
        _event(tx, "ticket.updated", rule, ticket_id, {"changed": ["waiting_on"]})
    tx.add_delivery(
        comment_seq, who, ticket_id, "comment", comment_id
    )  # the existing reason; never a reassignment
    detail = f"asked {who}" + (f" (the ticket keeps waiting on {kept})" if kept else "")
    return {"action": "ask", "ok": True, "agent": who, "detail": detail}


def _apply_ask_person(
    tx: Tx, rule: rules.RuleView, action: dict[str, Any], ticket_id: str
) -> dict[str, Any]:
    """CL-312 7b: ask a person through the card road (`waits.ask_with_card`, the named
    `automation=True` exception). Never overwrites a wait that exists, never touches the status
    (Done is never set); every refusal of the card road is a skipped part, not a crash."""
    ticket = tx.query_one("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
    assert ticket is not None
    wanted = None if action["person"] == rules.CREATOR else action["person"]
    try:
        person = waits.ask_with_card(tx, ticket, SYSTEM, wanted, automation=True)
    except ApiError as err:
        return {"action": "ask_person", "ok": False, "reason": err.message}
    if ticket["waiting_on_id"] == person:
        return {
            "action": "ask_person",
            "ok": True,
            "skipped": True,
            "reason": rules.SAME_PERSON,
        }
    if waits.is_person(tx, ticket["waiting_on_id"]):
        return {
            "action": "ask_person",
            "ok": False,
            "skipped": True,
            "reason": f"the ticket already waits on {ticket['waiting_on_id']}: not overwritten",
        }
    if _asked_lately(tx, rule, ticket_id, person):
        return {
            "action": "ask_person",
            "ok": True,
            "skipped": True,
            "reason": f"this rule already asked {person} on this ticket in the last 24 hours",
        }
    text = f'Automation "{rules.display_name(rule.name)}" asks {person}: {action["question"]}'

    intent = (
        waits.AskerIntent(ticket_id, SYSTEM, person, "ask_person") if tx.write_journal_on else None
    )
    if not waits.park_on(
        tx,
        ticket,
        SYSTEM,
        person,
        flag=_flag(rule),
        intent=intent,
    ):
        return {"action": "ask_person", "ok": False, "reason": "the ticket could not wait on them"}
    _comment(tx, rule, ticket_id, text)
    # the question in the form the person's Waiting page shows: a question card (CL-312 7b, the
    # outside review r1). CL-624: the stored rule text is COPIED: redacted first (the card and its
    # event), and the card is held to the progress route's own text check
    # (`contracts.progress.checked_progress_text`)
    card = checked_progress_text(
        excerpt(redact_copied(action["question"]), waits.QUESTION_CHARS) or "?"
    )
    cur = tx.execute(
        "INSERT INTO ticket_progress (ticket_id, agent_id, kind, text, source, worker, created_at)"
        " VALUES (?, ?, 'question', ?, 'cli', NULL, ?)",
        (ticket_id, SYSTEM, card, now_iso()),
    )
    _event(
        tx,
        "ticket.progress",
        rule,
        ticket_id,
        {
            "ticket": ticket["key"],
            "agent": SYSTEM,
            "kind": "question",
            "text": redact_copied(action["question"]),
        },
    )
    assert cur.lastrowid is not None
    return {"action": "ask_person", "ok": True, "person": person, "detail": f"asked {person}"}


ASK_AGAIN_AFTER = timedelta(hours=24)


def _asked_lately(tx: Tx, rule: rules.RuleView, ticket_id: str, person: str) -> bool:
    """The flood limit: ONE rule asks the same person about the same ticket at most once a day,
    whatever the events (a wait that is open already blocks a second ask; this holds after the
    person answered and the rule fires again). The database is asked for the last successful ask
    of THIS rule, ticket and person (a run part that names the person is a successful ask: the
    skipped and refused parts carry none), never a window of the latest runs: enough skipped runs
    cannot push the ask out of sight."""
    since = to_iso(utcnow() - ASK_AGAIN_AFTER)
    row = tx.query_one(
        "SELECT 1 FROM automation_runs r, json_each(r.parts_json) p"
        " WHERE r.ticket_id = ? AND r.automation_id = ? AND r.ts > ?"
        " AND json_extract(p.value, '$.action') = 'ask_person'"
        " AND json_extract(p.value, '$.person') = ? LIMIT 1",
        (ticket_id, rule.id, since, person),
    )
    return row is not None


def _is_person(tx: Tx, principal_id: str) -> bool:
    row = tx.query_one("SELECT kind FROM principals WHERE id = ?", (principal_id,))
    return row is not None and row["kind"] == "user"


def _comment(tx: Tx, rule: rules.RuleView, ticket_id: str, text: str) -> tuple[str, int]:
    """A plain comment by `system` (the system-comment kind has its own closed codes: not this).
    CL-624: the text COPIES the rule's name, instruction or question and the run's details: it is
    redacted first (`agent_validation.redact_copied`), so a stored rule text that looks like a key
    can never make a run fail; the body is built from the redacted text."""
    from crewhub_loops.domain.tickets import plain_doc  # noqa: PLC0415 - small helper

    text = redact_copied(text)
    body = plain_doc(text)
    comment_id = new_id(PREFIXES["comment"])
    tx.execute(
        "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json, body_text,"
        " created_at)"
        " VALUES (?, ?, ?, 'system', 'normal', ?, ?, ?)",
        (comment_id, ticket_id, comment_id, dumps(body), text, now_iso()),
    )
    seq = _event(
        tx, "comment.created", rule, ticket_id, {"commentId": comment_id, "parentId": None}
    )
    return comment_id, seq


def _announce(tx: Tx, rule: rules.RuleView, run_id: str, ticket_id: str, outcome: str) -> None:
    """ONE `automation.ran` event per run (flagged: it triggers nothing)."""
    _event(
        tx,
        "automation.ran",
        rule,
        ticket_id,
        {"runId": run_id, "automationId": rule.id, "outcome": outcome},
    )


def _trace(
    tx: Tx,
    rule: rules.RuleView,
    run_id: str,
    ticket_id: str,
    outcome: str,
    parts: list[dict[str, Any]],
    *,
    comment: bool = True,
) -> None:
    """Every run gets its event; a system comment only when something was done, failed or was
    refused (a run whose actions were all skipped leaves no noise on the ticket)."""

    if comment:
        said = [str(p["detail"]) for p in parts if p.get("detail")]
        could_not = [
            f"{p['action']}: {p['reason']}" for p in parts if not p.get("ok") and p.get("reason")
        ]
        text = f'Automation "{rules.display_name(rule.name)}" ran: ' + (
            "; ".join(said) or "nothing was needed"
        )
        if could_not:
            text += ". It could not: " + "; ".join(could_not)
        _comment(tx, rule, ticket_id, text)
    _announce(tx, rule, run_id, ticket_id, outcome)
