"""The writer of `audit_entries` (CL-41, PLAN-crewhub-loops-agents §8): one row per change, in the
transaction of the change, so a change without its row and a row without its change cannot exist.

What a caller may say is narrow on purpose (the AG1a review):
  * the actor is the authenticated principal: routes hand in `principal.id` and nothing else. There
    is no `on_behalf_of` here: acting for a person needs a verified delegation, which AG6 brings
    together with the parameter.
  * the action is one of `EVIDENCE_KEYS` (declared in the router files, CL-592.1), and its evidence
    holds only the keys listed there.
  * a value is a string, a number, a boolean, nothing, or a list or an object of those; a string
    that looks like a key refuses the write.

The table is append-only by trigger (migration 024): this module only inserts.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import approval_context, intake_mark
from crewhub_loops.domain.agent_validation import key_like
from crewhub_loops.domain.tx import Tx, dumps
from crewhub_loops.textsafe import BAD_CHARS
from crewhub_loops.timeutil import now_iso

MEMBERSHIP_ADD = "membership.add"
MEMBERSHIP_REMOVE = "membership.remove"
GLOBAL_FEATURE_SET = "feature.global.set"
PROJECT_FEATURE_SET = "feature.project.set"  # CL-689: a person's switch of a project feature
CLAUDE_ACCOUNT_UPDATE = "claude-account.update"


class _Registry(Mapping[str, frozenset[str]]):
    """CL-592.1: the audit actions and the evidence keys each may hold. Each router file declares
    the actions its writes record (`AUDIT`, `AUDIT_DELEGATED`); `api.declare.audit_registry` joins
    them on first use. Read-only, and lazy because the routers import this module."""

    def __init__(self) -> None:
        self._table: dict[str, frozenset[str]] | None = None

    def load(self) -> None:
        """Join and check the declarations now (`create_app` calls this, so a bad declaration stops
        the boot instead of failing a later write)."""
        self._get()

    def _get(self) -> dict[str, frozenset[str]]:
        if self._table is None:
            from crewhub_loops.api.declare import audit_registry

            self._table = audit_registry()
        return self._table

    def __getitem__(self, action: str) -> frozenset[str]:
        return self._get()[action]

    def __iter__(self) -> Iterator[str]:
        return iter(self._get())

    def __len__(self) -> int:
        return len(self._get())


EVIDENCE_KEYS = _Registry()

# CL-683: the actions that create the principal named by their target (each road inserts the row
# before its record). A guard test reads every function that inserts into `principals` and calls
# `record`, and checks its action is here.
CREATING = frozenset({"agents.create", "users.create", "lead.choose", "desktop.lead_create"})

VALUE_MAX = 500
DEPTH_MAX = 3


def _refuse_secret() -> ApiError:
    return ApiError(
        "validation_error",
        "A value looks like a key: nothing was changed",
        {"field": "evidence", "reason": "key_like"},
    )


def _stored_principal(tx: Tx) -> Callable[[str], bool]:
    """CL-683: is `value` EXACTLY the id of a principal stored in this transaction's view? One
    indexed SELECT on the primary key, the value bound (never built into the statement); `=` on
    the column's BINARY collation, so no trim, no case folding, no partial match."""

    def stored(value: str) -> bool:
        return tx.query_one("SELECT 1 FROM principals WHERE id = ?", (value,)) is not None

    return stored


def _never(value: str) -> bool:
    return False


def _check(value: Any, depth: int = 0, *, stored: Callable[[str], bool] = _never) -> None:
    """A programming error (a shape this writer does not take) is a `ValueError`; a key-shaped
    string is the caller's 400, and the transaction rolls back with it.

    CL-683 (the coordinator's rule): a string `key_like` refuses is accepted only when it is
    EXACTLY the id of a stored principal (`stored`): such a value tells the audit nothing the
    `principals` table does not hold. One rule for every string judged here, at every depth, dict
    keys included; `stored` is asked only when `key_like` is true, so an ordinary value costs no
    query."""
    if value is None or isinstance(value, bool | int):
        return
    if isinstance(value, str):
        if len(value) > VALUE_MAX or BAD_CHARS.search(value):
            raise ValueError("audit evidence: a string is short and holds no control character")
        if key_like(value) and not stored(value):
            raise _refuse_secret()
        return
    if depth >= DEPTH_MAX:
        raise ValueError("audit evidence: nested too deep")
    if isinstance(value, list):
        for item in value:
            _check(item, depth + 1, stored=stored)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("audit evidence: a key is a string")
            _check(key, depth + 1, stored=stored)
            _check(item, depth + 1, stored=stored)
        return
    raise ValueError(f"audit evidence: {type(value).__name__} is not a value")


def record(
    tx: Tx,
    *,
    actor_id: str,
    action: str,
    target_id: str,
    outcome: str,
    evidence: dict[str, Any] | None = None,
    transition: str | None = None,
    delegation: Any = None,
    action_id: str | None = None,
) -> int:
    """Append one entry and return its id. `actor_id` is the authenticated principal."""
    if delegation is None:
        from crewhub_loops.domain.delegations import attribution

        delegation = attribution(tx, actor_id)
    on_behalf_of = None
    delegation_id = None
    if delegation is not None:
        from crewhub_loops.domain.delegations import VerifiedDelegation

        if not isinstance(delegation, VerifiedDelegation) or delegation.actor_id != actor_id:
            raise ValueError("audit: attribution requires a verified delegation")
        verified = tx.query_one(
            "SELECT d.*, m.author_id, t.agent_id FROM delegations d"
            " JOIN dm_messages m ON m.id = d.message_id"
            " JOIN dm_threads t ON t.id = m.thread_id WHERE d.id = ?",
            (delegation.id,),
        )
        if verified is None or (
            verified["user_id"],
            verified["author_id"],
            verified["agent_id"],
            verified["message_id"],
            verified["payload_hash"],
            verified["expected_revision"],
        ) != (
            delegation.user_id,
            delegation.user_id,
            actor_id,
            delegation.message_id,
            delegation.payload_hash,
            delegation.revision,
        ):
            raise ValueError("audit: attribution must match the verified message and delegation")
        delegation_id = delegation.id
        on_behalf_of = delegation.user_id
    allowed = EVIDENCE_KEYS.get(action)
    if allowed is None:
        raise ValueError(f"audit: unknown action {action!r}")
    evidence = evidence or {}
    extra = set(evidence) - allowed
    if extra:
        raise ValueError(f"audit: {action} takes no evidence {sorted(extra)}")
    checked = dict(evidence)
    if "payloadHash" in checked:
        digest = checked.pop("payloadHash")
        bound = None
        if action_id is not None:
            bound = tx.query_one(
                "SELECT params_hash AS digest FROM agent_actions WHERE id = ?", (action_id,)
            )
        elif delegation_id is not None:
            bound = tx.query_one(
                "SELECT payload_hash AS digest FROM delegations WHERE id = ?", (delegation_id,)
            )
        elif action in {"delegation.confirm", "delegation.decline"}:
            bound = tx.query_one(
                "SELECT payload_hash AS digest FROM delegations WHERE message_id = ?",
                (evidence.get("messageId"),),
            )
        if bound is None or digest != bound["digest"]:
            raise ValueError("audit: payload hash must come from the bound request")
    stored = _stored_principal(tx)
    _check(checked, stored=stored)
    # the target of an action that CREATES the principal it names is never exempted: in this
    # transaction's view the new row exists already (each creation road inserts it first), and a
    # new name the audit refuses must stay refused (CL-683, condition 4)
    # depth 1, as when it stood in one list with the outcome and the transition: a malformed
    # (nested) target gets the same answer as before
    _check(target_id, 1, stored=_never if action in CREATING else stored)
    _check([outcome, transition], stored=stored)
    approval = approval_context.current(tx)
    if approval is not None:  # an owner's approved request is being executed (CL-246)
        evidence = {
            **evidence,
            "requestId": approval.request_id,
            "loginId": approval.login_id,
        }
    cur = tx.execute(
        "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, transition, outcome,"
        " on_behalf_of, delegation_id, action_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            now_iso(),
            actor_id,
            action,
            target_id,
            dumps(evidence),
            transition,
            outcome,
            on_behalf_of,
            delegation_id,
            action_id,
        ),
    )
    assert cur.lastrowid is not None
    if intake_mark.closes(action, target_id, evidence):
        intake_mark.closing(tx)
    return cur.lastrowid


# CL-337: what the agent's page shows of the trail: the changes of ONE agent's project
# memberships and its coordinator / operator flags (CL-336 writes them). Only who, when and what
# leave the server: the actor, the time, the action word, its outcome and the project's slug.
# Never the evidence as it is (it can hold ticket keys), no key, no digest.
CHANGE_ACTIONS = (MEMBERSHIP_ADD, MEMBERSHIP_REMOVE, "agents.coordinator", "agents.operator")
CHANGES_CAP = 50


def agent_changes(reader: Any, name: str, limit: int = 20) -> list[dict[str, Any]]:
    """The last changes of memberships and flags of agent `name`, newest first, at most `limit`
    (never more than CHANGES_CAP)."""
    marks = ",".join("?" * len(CHANGE_ACTIONS))
    rows = reader.query(
        "SELECT a.id, a.ts, a.actor_id, p.display_name AS actor_name,"  # noqa: S608
        " p.kind AS actor_kind, a.action, a.outcome,"
        " a.evidence FROM audit_entries a JOIN principals p ON p.id = a.actor_id"
        f" WHERE a.target_id = ? AND a.action IN ({marks})"
        " ORDER BY a.id DESC LIMIT ?",
        (name, *CHANGE_ACTIONS, max(1, min(int(limit), CHANGES_CAP))),
    )
    changes: list[dict[str, Any]] = []
    for row in rows:
        try:
            evidence = json.loads(row["evidence"])
        except ValueError:
            evidence = {}
        slug = evidence.get("projectSlug") if isinstance(evidence, dict) else None
        changes.append(
            {
                "id": row["id"],
                "at": row["ts"],
                "actorId": row["actor_id"],
                "actorName": row["actor_name"],
                "actorKind": row["actor_kind"],
                "actorNow": None,
                "action": row["action"],
                "outcome": row["outcome"],
                "project": slug if isinstance(slug, str) else None,
            }
        )
    return changes
