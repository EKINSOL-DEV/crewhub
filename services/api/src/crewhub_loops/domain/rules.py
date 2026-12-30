"""Review and process rules per project, with a per-ticket override (CL-115).

The project's values live in `project_features` (the CAS store of CL-21), under keys that only this
module's registry knows: the generic feature registry does not list them, so `PUT /features` cannot
write one. A ticket's overrides are one row of `ticket_rule_overrides` (migration 044). The server
stores, validates, audits and answers; it enforces nothing: the lead and the builders read the
effective rules and follow them.

Only people write (CL-115, the owner 1/10): every write here re-checks, inside its own transaction,
that the actor is an enabled person. A route check is not the only line, and no delegation reaches
these writes (`rules.set` and `rules.override` are in `delegations.NEVER_ACTIONS`).
"""

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, role_asks, settings_store
from crewhub_loops.domain.agent_access import is_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tickets import get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.timeutil import now_iso

Group = Literal["review", "tests", "gates"]
RuleValue = bool | int | str | list[str]
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
CHECK_LEVELS = ("none", "light", "fast", "full")
REVIEWERS = ("sol", "opus", "none")
MAX_CHANGES = 32


@dataclass(frozen=True)
class Rule:
    """`set` is a subset of `options` (stored sorted in the order of `options`); `str` is a label
    name (`LABEL_RE`); `bool`, `enum` and `int` as in `domain/features.py`."""

    key: str
    group: Group
    type: Literal["bool", "enum", "int", "set", "str"]
    default: RuleValue
    label: str
    options: tuple[str, ...] = ()
    minimum: int = 0
    maximum: int = 0


def _rules(*rules: Rule) -> dict[str, Rule]:
    return {r.key: r for r in rules}


# Today's values: DEV-RULES (6baf47c and additions) and AGENTS.md. Keys: <= 40 of [a-z0-9_-].
RULES: dict[str, Rule] = _rules(
    Rule("review_max_rounds", "review", "int", 2, "Review rounds per PR", minimum=1, maximum=10),
    Rule(
        "review_block_after_cap",
        "review",
        "enum",
        "p1",
        "Findings that block after the cap",
        ("p1", "p1_p2", "all"),
    ),
    Rule("review_followup_label", "review", "str", "review-rest", "Label of follow-up tickets"),
    Rule(
        "review_followup_bundle",
        "review",
        "enum",
        "daily",
        "Follow-up bundle cadence",
        ("daily", "weekly", "per_pr", "off"),
    ),
    Rule("review_selfcheck_required", "review", "bool", True, "Builder self-check before round 1"),
    Rule("review_delta_only", "review", "bool", True, "Later rounds review only the delta"),
    Rule("reviewer_server", "review", "enum", "sol", "Reviewer for server code", REVIEWERS),
    Rule("reviewer_security", "review", "enum", "sol", "Reviewer for security code", REVIEWERS),
    Rule("reviewer_host", "review", "enum", "sol", "Reviewer for host-writing code", REVIEWERS),
    Rule("reviewer_ui", "review", "enum", "opus", "Reviewer for UI", REVIEWERS),
    Rule("reviewer_docs", "review", "enum", "none", "Reviewer for docs", REVIEWERS),
    Rule(
        "e2e_repeat",
        "tests",
        "int",
        3,
        "Targeted e2e repeat count (0 = none)",
        minimum=0,
        maximum=20,
    ),
    Rule(
        "light_full_package_suite",
        "tests",
        "bool",
        True,
        "Whole package suite on a contract, map, migration or fixture change",
    ),
    Rule(
        "light_migration_tests", "tests", "bool", True, "Migration tests when a PR has a migration"
    ),
    Rule("pr_check", "gates", "enum", "light", "Check level per PR", CHECK_LEVELS),
    Rule(
        "release_gate", "gates", "enum", "full", "Gate level on the release candidate", CHECK_LEVELS
    ),
    Rule(
        "full_gate_when",
        "gates",
        "set",
        ["migration", "host", "infra", "gate_scripts"],
        "A PR touching these also runs the full gate",
        ("migration", "host", "infra", "gate_scripts"),
    ),
    Rule("deploy_releases_only", "gates", "bool", True, "Deploy only from releases"),
    Rule("hotfix_needs_gate", "gates", "bool", True, "A hotfix needs its own full gate"),
    Rule("release_freeze", "gates", "bool", True, "No feature PR between an RC cut and its deploy"),
)


def _bad(rule: Rule, text: str) -> ApiError:
    return ApiError("validation_error", f"{rule.label}: {text}", {"field": rule.key})


def check_value(rule: Rule, value: Any) -> RuleValue:
    """The value as stored, or 400 `validation_error` (`true` is no count)."""
    if rule.type == "bool":
        if not isinstance(value, bool):
            raise _bad(rule, "true or false")
        return value
    if rule.type == "enum":
        if not isinstance(value, str) or value not in rule.options:
            raise _bad(rule, f"one of {', '.join(rule.options)}")
        return value
    if rule.type == "int":
        if type(value) is not int or not rule.minimum <= value <= rule.maximum:
            raise _bad(rule, f"a whole number from {rule.minimum} to {rule.maximum}")
        return value
    if rule.type == "set":
        if (
            not isinstance(value, list)
            or not all(isinstance(v, str) and v in rule.options for v in value)
            or len(set(value)) != len(value)
        ):
            raise _bad(rule, f"a list drawn from {', '.join(rule.options)}, without repeats")
        return [o for o in rule.options if o in value]
    if not isinstance(value, str) or LABEL_RE.fullmatch(value) is None:
        raise _bad(rule, "a lowercase label name of up to 40 letters, digits, - and _")
    return value


def _stored(rule: Rule, raw: str) -> RuleValue:
    """A stored value that no longer fits reads as the default."""
    try:
        return check_value(rule, json.loads(raw))
    except (ApiError, ValueError):
        return rule.default


@dataclass(frozen=True)
class RuleState:
    rule: Rule
    value: RuleValue
    revision: int  # 0 = never set: the default applies
    updated_at: str | None
    updated_by: str | None


def list_rules(reader: Reader, project_id: str) -> list[RuleState]:
    marks = ",".join("?" * len(RULES))
    rows = {
        str(r["key"]): r
        for r in reader.query(
            f"SELECT * FROM project_features WHERE project_id = ? AND key IN ({marks})",  # noqa: S608
            (project_id, *RULES),
        )
    }
    out: list[RuleState] = []
    for rule in RULES.values():
        row = rows.get(rule.key)
        if row is None:
            out.append(RuleState(rule, rule.default, 0, None, None))
        else:
            out.append(
                RuleState(
                    rule,
                    _stored(rule, row["value"]),
                    int(row["revision"]),
                    row["updated_at"],
                    row["updated_by"],
                )
            )
    return out


def _require_person(tx: Tx, actor_id: str) -> None:
    """403 unless the actor is an enabled person (kind user): any agent or key fails here."""
    tx.assert_not_frozen(actor_id)
    row = tx.query_one(
        "SELECT u.disabled FROM users u JOIN principals p ON p.id = u.principal_id"
        " WHERE u.principal_id = ? AND p.kind = 'user'",
        (actor_id,),
    )
    if row is None or row["disabled"]:
        raise ApiError("overrides_people_only", "Only a person can change the rules", status=403)


def _require_admin(tx: Tx, actor_id: str) -> None:
    _require_person(tx, actor_id)
    if not is_human_admin(tx, actor_id):
        raise ApiError("forbidden", "Admin only")


@dataclass(frozen=True)
class RuleChange:
    key: str
    value: Any
    revision: int


def set_rules(
    db: Database, bus: Bus | None, slug: str, changes: Sequence[RuleChange], *, actor_id: str
) -> list[RuleState]:
    """Admin, all or nothing: each change is a compare-and-swap on the revision the caller saw (0
    for a rule never set); 409 `version_conflict` names the rule and its `currentRevision`.
    One `rules.set`
    audit row per rule, in the same transaction."""
    if not changes or len(changes) > MAX_CHANGES:
        raise ApiError("validation_error", f"Send 1 to {MAX_CHANGES} changes", {"field": "changes"})
    keys = [c.key for c in changes]
    if len(set(keys)) != len(keys):
        raise ApiError("validation_error", "A rule appears twice", {"field": "changes"})
    checked: list[tuple[Rule, RuleValue, int]] = []
    for c in changes:
        rule = RULES.get(c.key)
        if rule is None:
            raise ApiError("validation_error", "Unknown rule", {"field": "key"})
        checked.append((rule, check_value(rule, c.value), c.revision))
    now = now_iso()
    with write_tx(db, bus) as tx:
        _require_admin(tx, actor_id)
        project = get_project(tx, slug)
        project_id = str(project["id"])
        require_active_project(tx, project_id)
        current = {s.rule.key: s for s in list_rules(tx, project_id)}
        for rule, value, revision in checked:
            state = current[rule.key]
            new_revision = settings_store.cas_write(
                tx,
                "project_features",
                {"project_id": project_id, "key": rule.key},
                json.dumps(value),
                expected=revision,
                actor_id=actor_id,
                now=now,
                conflict="The rule was changed by someone else",
                detail={"key": rule.key},
            )
            audit.record(
                tx,
                actor_id=actor_id,
                action="rules.set",
                target_id=project_id,
                outcome="ok",
                evidence={
                    "key": rule.key,
                    "before": state.value,
                    "after": value,
                    "revision": new_revision,
                },
            )
        if checked:  # after the revisions, like every other question
            role_asks.ask(tx, actor_id, "project.rules", project_id)
        return list_rules(tx, project_id)


# -- the ticket's overrides ---------------------------------------------------------------------


def check_overrides(overrides: Mapping[str, Any]) -> dict[str, RuleValue]:
    if len(overrides) > len(RULES):
        raise ApiError("validation_error", "Too many rules", {"field": "overrides"})
    out: dict[str, RuleValue] = {}
    for key, value in overrides.items():
        rule = RULES.get(key)
        if rule is None:
            raise ApiError("validation_error", "Unknown rule", {"field": "overrides"})
        out[key] = check_value(rule, value)
    return out


def get_overrides(reader: Reader, ticket_id: str) -> sqlite3.Row | None:
    return reader.query_one("SELECT * FROM ticket_rule_overrides WHERE ticket_id = ?", (ticket_id,))


def loaded_overrides(row: sqlite3.Row | None) -> dict[str, RuleValue]:
    return _loads(row)


def _loads(row: sqlite3.Row | None) -> dict[str, RuleValue]:
    if row is None:
        return {}
    out: dict[str, RuleValue] = {}
    for key, value in json.loads(row["overrides"]).items():
        rule = RULES.get(key)
        if rule is not None:
            try:
                out[key] = check_value(rule, value)
            except ApiError:
                continue
    return out


def _write_overrides(
    tx: Tx,
    actor_id: str,
    ticket_id: str,
    overrides: dict[str, RuleValue],
    *,
    expected: int,
    notify: bool,
) -> None:
    row = get_overrides(tx, ticket_id)
    current = int(row["revision"]) if row is not None else 0
    if expected != current:
        raise ApiError(
            "version_conflict",
            "The overrides were changed by someone else",
            {"currentRevision": current},
        )
    before = _loads(row)
    if overrides == before:
        return
    now = now_iso()
    if not overrides:
        tx.execute("DELETE FROM ticket_rule_overrides WHERE ticket_id = ?", (ticket_id,))
        revision = 0  # the row is gone: "none" is revision 0 again
    elif row is None:
        tx.execute(
            "INSERT INTO ticket_rule_overrides (ticket_id, overrides, revision, set_by, set_at)"
            " VALUES (?, ?, 1, ?, ?)",
            (ticket_id, json.dumps(overrides, sort_keys=True), actor_id, now),
        )
        revision = 1
    else:
        tx.execute(
            "UPDATE ticket_rule_overrides SET overrides = ?, revision = revision + 1,"
            " set_by = ?, set_at = ?"
            " WHERE ticket_id = ?",
            (json.dumps(overrides, sort_keys=True), actor_id, now, ticket_id),
        )
        revision = current + 1
    audit.record(
        tx,
        actor_id=actor_id,
        action="rules.override",
        target_id=ticket_id,
        outcome="ok",
        evidence={
            "changed": sorted(
                k for k in {*before, *overrides} if before.get(k) != overrides.get(k)
            ),
            "before": before,
            "after": overrides,
            "revision": revision,
        },
    )
    if notify:  # a creation is announced by `ticket.created`; an edit is not a ticket-row change
        tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=ticket_id,
            payload={"changed": ["rule_overrides"], "keys": sorted(overrides)},
        )


def set_overrides_on_new_ticket(
    tx: Tx, actor_id: str, ticket_id: str, overrides: Mapping[str, Any]
) -> None:
    """In the creating transaction: any person who may create the ticket may override at creation.
    The person check is made here, so no caller can skip it."""
    _require_person(tx, actor_id)
    _write_overrides(tx, actor_id, ticket_id, check_overrides(overrides), expected=0, notify=False)


def set_ticket_overrides(
    db: Database,
    bus: Bus | None,
    ref: str,
    overrides: Mapping[str, Any],
    *,
    revision: int,
    actor_id: str,
) -> sqlite3.Row:
    """Admin only, after creation: replaces the set (empty clears). CAS on the revision."""
    checked = check_overrides(overrides)
    with write_tx(db, bus) as tx:
        _require_admin(tx, actor_id)
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))  # an archived project is read-only
        if ticket["archived_at"] is not None:
            raise ApiError("ticket_archived", "The ticket is archived")
        role_asks.ask(tx, actor_id, "ticket.override_rules", str(ticket["project_id"]))
        _write_overrides(tx, actor_id, str(ticket["id"]), checked, expected=revision, notify=True)
        return ticket


# -- what an agent follows ----------------------------------------------------------------------


@dataclass(frozen=True)
class EffectiveRule:
    rule: Rule
    value: RuleValue
    source: Literal["default", "project", "ticket"]
    project_value: RuleValue
    ticket_value: RuleValue | None


@dataclass(frozen=True)
class Effective:
    rules: list[EffectiveRule]
    overrides: dict[str, RuleValue]
    revision: int
    overridden_by: str | None
    overridden_at: str | None

    @property
    def values(self) -> dict[str, RuleValue]:
        return {e.rule.key: e.value for e in self.rules}

    @property
    def hash(self) -> str:
        """SHA-256 over the sorted effective map: a builder cites it, the lead recomputes it."""
        encoded = json.dumps(self.values, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode()).hexdigest()


def effective_rules(reader: Reader, ticket: sqlite3.Row) -> Effective:
    project = {s.rule.key: s for s in list_rules(reader, str(ticket["project_id"]))}
    row = get_overrides(reader, str(ticket["id"]))
    overrides = _loads(row)
    out: list[EffectiveRule] = []
    for key, rule in RULES.items():
        state = project[key]
        if key in overrides:
            out.append(EffectiveRule(rule, overrides[key], "ticket", state.value, overrides[key]))
        else:
            out.append(
                EffectiveRule(
                    rule, state.value, "project" if state.revision else "default", state.value, None
                )
            )
    return Effective(
        out,
        overrides,
        int(row["revision"]) if row is not None else 0,
        row["set_by"] if row is not None else None,
        row["set_at"] if row is not None else None,
    )
