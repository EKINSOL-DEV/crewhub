"""Feature flags: per project (CL-21, plan A1 row 2) and of the whole installation (CL-41 AG2), a
generic store with a registry of the keys.

A key without a row means "the default" at revision 0. `set_feature` is a compare-and-swap on the
revision the caller saw (0 for a key never set), so two admins cannot silently overwrite each other.
The registry is the only place a key, its type, its default and its label are named; the typed
release columns of `projects` say *how* a project releases, the `releases` flag says *whether*.

The flags of the installation (`GLOBAL_REGISTRY`, table `global_features`) follow the same rules,
with two differences: only the owner writes them, and a flag reads as off while the owner of
`CHL_OWNER_USER_ID` is not an enabled admin (PLAN-crewhub-loops-agents §2.1, §5.1). Every write
is audited.
"""

import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    boundary_list,
    delegations,
    request_ends,
    role_asks,
    settings_store,
)
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso

RELEASES = "releases"
DEPLOY = "deploy"  # CL-128: the Ready for deploy column and the Deploy request
MILESTONES = "milestones"
RELEASE_REPORT = (
    "release_report"  # CL-498: a report for every published release (on for new projects)
)
# CL-498 S9: reports older than this many days are ARCHIVED by the daily sweep (never deleted)
REPORT_RETENTION_DAYS = "report_retention_days"
REPORT_RETENTION_DEFAULT = 90
WATCHDOG_NUDGE = "watchdog_nudge"
AGENT_LIMIT = "agent_limit"
AGENT_LIMIT_TOTAL = "agent_limit_total"
AGENT_LIMIT_MAX = 256
# CL-118: builders one lead may run at once (read by the leads), and the slots of the machine's
# two gate semaphores (`ekinsol-gate-slot`: heavy gates, light checks), which the host applies.
AGENT_LIMIT_BUILDERS = "agent_limit_builders"
AGENT_LIMIT_BUILDERS_MAX = 64
AGENT_LIMIT_BUILDERS_DEFAULT = 16
GATE_SLOTS = "gate_slots"
DM_PER_HOUR = "dm_per_hour"  # CL-232: messages one author may send in one chat thread per hour
DM_PER_HOUR_DEFAULT = 120
DM_PER_HOUR_MIN = 10
DM_PER_HOUR_MAX = 1000
LIGHT_SLOTS = "light_slots"
SLOTS_MAX = 9  # the gate script takes one digit, 1-9


@dataclass(frozen=True)
class Feature:
    """`bool` is on or off; `enum` is one of `options` (the default among them); `int` is a whole
    number from `minimum` to `maximum`, or `null` for "no limit" (CL-88, the agent limits)."""

    key: str
    type: Literal["bool", "enum", "int"]
    default: bool | str | int | None
    label: str
    options: tuple[str, ...] = ()
    minimum: int = 0  # an `int` feature: the smallest and the largest value it takes (CL-88)
    maximum: int = 0
    nullable: bool = (
        True  # an `int` feature: `null` means no limit; False = always a number (CL-232)
    )


REGISTRY: dict[str, Feature] = {
    RELEASES: Feature(RELEASES, "bool", False, "Releases and versioning"),
    MILESTONES: Feature(MILESTONES, "bool", False, "Milestones"),
    # CL-498 (the owner, Q2): the registry default stays OFF so no existing project changes; a NEW
    # project gets the row written ON by `create_project_tx`
    RELEASE_REPORT: Feature(RELEASE_REPORT, "bool", False, "Write a report for every release"),
    # CL-498 S9 (the coordinator): the 90 days live HERE, as the default of the setting, and nowhere
    # else: the daily sweep reads the project's value. `null` = keep for ever. It archives, never
    # deletes.
    REPORT_RETENTION_DAYS: Feature(
        REPORT_RETENTION_DAYS,
        "int",
        REPORT_RETENTION_DEFAULT,
        "Archive reports after (days)",
        minimum=7,
        maximum=3650,
    ),
    WATCHDOG_NUDGE: Feature(WATCHDOG_NUDGE, "bool", False, "Stall watchdog nudges"),
    DEPLOY: Feature(DEPLOY, "bool", False, "Ready to put live, and Put live"),
    AGENT_LIMIT: Feature(
        AGENT_LIMIT, "int", None, "Simultaneous agents", minimum=0, maximum=AGENT_LIMIT_MAX
    ),
}


@dataclass(frozen=True)
class FeatureState:
    feature: Feature
    value: bool | str | int | None
    revision: int  # 0 = never set: the default applies
    updated_at: str | None
    updated_by: str | None


def _row(reader: Reader, project_id: str, key: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT * FROM project_features WHERE project_id = ? AND key = ?", (project_id, key)
    )


def _state(feature: Feature, row: sqlite3.Row | None) -> FeatureState:
    if row is None:
        return FeatureState(feature, feature.default, 0, None, None)
    stored = json.loads(row["value"])
    value: bool | str | int | None
    if feature.type == "int":
        value = _int_value(feature, stored)
    elif feature.type == "enum":
        # CL-689: as `_global_state` reads it: only one of the listed options counts, whatever else
        # the row holds reads as the default (before, the first project `enum` read back as `True`)
        value = stored if stored in feature.options else feature.default
    else:
        value = bool(stored)
    return FeatureState(feature, value, int(row["revision"]), row["updated_at"], row["updated_by"])


def _int_value(feature: Feature, stored: Any) -> int | None:
    """A stored whole number in range, or the stored `null` (no limit); anything else reads as
    the feature's default: a row never reads as something else."""
    if stored is None and feature.nullable:
        return None
    if type(stored) is int and feature.minimum <= stored <= feature.maximum:
        return stored
    return feature.default if type(feature.default) is int else None


def list_features(reader: Reader, project_id: str) -> list[FeatureState]:
    """Every registered feature of the project, set or not."""
    rows = {
        str(r["key"]): r
        for r in reader.query("SELECT * FROM project_features WHERE project_id = ?", (project_id,))
    }
    return [_state(f, rows.get(f.key)) for f in REGISTRY.values()]


def feature_value(reader: Reader, project_id: str, key: str) -> bool | str | int | None:
    """The project's value of a feature: its row, or the registry default when it has none."""
    return _state(REGISTRY[key], _row(reader, project_id, key)).value


def feature_enabled(reader: Reader, project_id: str, key: str) -> bool:
    feature = REGISTRY[key]
    return _state(feature, _row(reader, project_id, key)).value is True


def require_feature(reader: Reader, project_id: str, key: str) -> None:
    """409 `feature_off` when the project has the feature off."""
    if not feature_enabled(reader, project_id, key):
        raise ApiError(
            "feature_off",
            f"The {REGISTRY[key].label.lower()} feature is off for this project",
            {"feature": key},
        )


def _validate(feature: Feature, value: Any) -> None:
    if feature.type == "bool" and not isinstance(value, bool):
        raise ApiError(
            "validation_error", "This feature is on or off (true or false)", {"field": "value"}
        )
    if feature.type == "enum" and value not in feature.options:
        raise ApiError(
            "validation_error",
            f"This feature is one of: {', '.join(feature.options)}",
            {"field": "value"},
        )
    if feature.type == "int" and value is None and not feature.nullable:
        raise ApiError(
            "validation_error",
            f"This feature is a whole number from {feature.minimum} to {feature.maximum}",
            {"field": "value"},
        )
    if feature.type == "int" and value is not None:
        # `bool` is an `int` in Python: `true` is not a number of agents.
        if type(value) is not int or not feature.minimum <= value <= feature.maximum:
            raise ApiError(
                "validation_error",
                f"This feature is a whole number from {feature.minimum} to {feature.maximum},"
                " or null for no limit",
                {"field": "value"},
            )


def _checked(key: str, value: Any) -> tuple[Feature, Any]:
    feature = REGISTRY.get(key)
    if feature is None:
        raise ApiError("validation_error", "Unknown feature", {"field": "key"})
    _validate(feature, value)
    return feature, value


def milestones_in_use(reader: Reader, project_id: str) -> dict[str, int]:
    """What switching milestones off would strand: held tickets (prepared, not handed off yet) and
    hand-off deliveries nobody has started (`pending`, or `claimed` before the postman began the
    send). A withdrawn hand-off has nothing left to send, so it does not count."""
    held = reader.query_one(
        "SELECT count(*) AS n FROM tickets WHERE project_id = ? AND held_at IS NOT NULL",
        (project_id,),
    )
    unsent = reader.query_one(
        "SELECT count(*) AS n FROM milestone_handoff_tickets ht"
        " JOIN milestone_handoffs h ON h.id = ht.handoff_id"
        " JOIN milestones m ON m.id = h.milestone_id"
        " JOIN deliveries d ON d.id = ht.delivery_id"
        " WHERE m.project_id = ? AND h.withdrawn_at IS NULL"
        " AND (d.state = 'pending' OR (d.state = 'claimed' AND d.attempt_started_at IS NULL))",
        (project_id,),
    )
    return {
        "heldTickets": int(held["n"]) if held else 0,
        "unsentHandoffs": int(unsent["n"]) if unsent else 0,
    }


def open_deploy(reader: Reader, project_id: str) -> bool:
    """Match the one-open-deploy index, including cancellation awaiting confirmation."""
    return (
        reader.query_one(
            "SELECT 1 FROM deploys WHERE project_id = ?"
            " AND state IN ('requested', 'running', 'cancelling')",
            (project_id,),
        )
        is not None
    )


def draft_release(reader: Reader, project_id: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT id FROM releases WHERE project_id = ? AND state = 'draft'", (project_id,)
    )


def _require_unused(reader: Reader, project_id: str, key: str) -> None:
    if key == DEPLOY and open_deploy(reader, project_id):
        raise ApiError(
            "deploy_in_flight", "Finish or cancel the open deploy before switching Deploy off"
        )
    if key == RELEASES and draft_release(reader, project_id) is not None:
        raise ApiError(
            "draft_exists", "Publish or delete the draft release before switching Releases off"
        )
    if key == MILESTONES:
        use = milestones_in_use(reader, project_id)
        if any(use.values()):
            raise ApiError(
                "feature_in_use",
                "Milestones cannot be switched off while work is held or waiting to be sent",
                use,
            )


@delegated_write("features.set", "slug")
def set_feature(
    db: Database,
    bus: Bus | None,
    slug: str,
    key: str,
    value: Any,
    *,
    revision: int,
    actor_id: str,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> list[FeatureState]:
    """Compare-and-swap: `revision` is what the caller saw (0 for a key never set); any other is 409
    `version_conflict` with `detail.currentRevision`. Returns the project's features afterwards.

    CL-689 (step C): a PERSON's write (an admin, not an agent's delegated write) is audited in the
    same transaction, in the shape of `set_global_feature`'s row: the key, the revision, the value,
    and the value before and after. A write that changes nothing still writes it, as there. An
    agent's delegated write keeps its own row (`delegations.emit`) and its `feature.updated`
    event.

    CL-724: a person's write that CHANGES the value emits `feature.updated` for the project too
    (key and revision, never the value; an admin-only type), in the same transaction, so a second
    admin's open screen refreshes. A delegated write is left as it was: it emits even when the
    value did not change, because `delegations.emit` also holds its frozen-agent refusal and its
    audit row."""
    return _set_feature(
        db, bus, slug, key, value, revision=revision, actor_id=actor_id, authorization=authorization
    )


def switch_feature(
    db: Database,
    bus: Bus | None,
    slug: str,
    key: str,
    enabled: bool,
    *,
    revision: int,
    principal: Any,
) -> None:
    """`set_feature` for the one switch of a feature, which has a right of its own and is a
    person's: no agent, a confirmed one included."""
    if not principal.is_human:
        raise ApiError("forbidden", "Only a person can do this", status=403)
    _set_feature(
        db,
        bus,
        slug,
        key,
        enabled,
        revision=revision,
        actor_id=principal.id,
        authorization=principal,
        switch=True,
    )


def _set_feature(
    db: Database,
    bus: Bus | None,
    slug: str,
    key: str,
    value: Any,
    *,
    revision: int,
    actor_id: str,
    authorization: Any,
    switch: bool = False,
) -> list[FeatureState]:
    from crewhub_loops.domain import audit  # as in `set_global_feature`: the import cycle
    from crewhub_loops.domain.agent_access import require_human_admin

    feature, checked = _checked(key, value)
    now = now_iso()
    with write_tx(db, bus) as tx:
        delegated = isinstance(authorization, delegations.PreparedWrite) or bool(
            tx.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (actor_id,))
        )
        if delegated:
            from crewhub_loops.domain.delegations import authorize_mutation

            authorize_mutation(tx, authorization, actor_id)
        else:
            require_human_admin(tx, actor_id)
        project = get_project(tx, slug)
        project_id = str(project["id"])
        require_active_project(
            tx, project_id
        )  # an archived project's settings are frozen, for every key

        seen: dict[str, FeatureState] = {}

        def check_switch() -> None:
            """After the compare, before the write: a stale revision is answered first."""
            before = _state(feature, _row(tx, project_id, key))
            seen["before"] = before
            if checked is False and before.value is True:
                _require_unused(tx, project_id, key)

        new_revision = settings_store.cas_write(
            tx,
            "project_features",
            {"project_id": project_id, "key": feature.key},
            json.dumps(checked),
            expected=revision,
            actor_id=actor_id,
            now=now,
            conflict="The feature was changed by someone else",
            before_write=check_switch,
        )
        if switch:
            role_asks.ask(tx, actor_id, "project.feature_switch", project_id)
        else:
            role_asks.ask(tx, actor_id, "project.features", project_id)
        request_ends.setting_changed(tx, project_id, feature.key)
        if feature.key == RELEASES:
            # An admin decided: the one-time release seed must not overwrite it later.
            tx.execute(
                "UPDATE projects SET release_seeded_at = COALESCE(release_seeded_at, ?)"
                " WHERE id = ?",
                (now, project_id),
            )
        if not delegated:
            after = _state(feature, _row(tx, project_id, feature.key))
            audit.record(
                tx,
                actor_id=actor_id,
                action=audit.PROJECT_FEATURE_SET,
                target_id=project_id,
                evidence={"key": feature.key, "revision": after.revision, "value": after.value},
                transition=f"{json.dumps(seen['before'].value)} -> {json.dumps(after.value)}",
                outcome="set",
            )
            if after.value != seen["before"].value:  # CL-724: no event for an unchanged value
                tx.emit(
                    "feature.updated",
                    actor_id=actor_id,
                    project_id=project_id,
                    payload={"key": feature.key, "revision": after.revision},
                )
        if delegations.attribution(tx, actor_id):
            delegations.emit(
                tx,
                "feature.updated",
                actor_id=actor_id,
                project_id=project_id,
                payload={"key": key, "revision": new_revision},
            )
        return list_features(tx, project_id)


# -- the flags of the installation (CL-41 AG2) ---------------------------------------------------

BUBBLES = "bubbles"

LANE_WAKES = "lane_wakes"
LANE_WAKE_MODES = ("off", "observe", "nudge")
# `nudge` types a wake into a lead, which needs the held transport (K2b: busy lead, per-recipient
# lock, revalidation at claim). K2b sets this True in the commit that adds it; until then the flag
# refuses `nudge` on write and reads it as `observe`.
LANE_NUDGE_AVAILABLE = True

# CL-315: how an agent key's write is judged against membership. `log` (the default) records what
# `on` refuses and refuses nothing; `on` refuses it with the 404 of a missing target (the record
# stays the audit trail); `off` records nothing. Switching to `on` is a person's step (the owner's
# PUT), taken after the leads that need it are members.
AGENT_WRITE_BOUNDARY = "agent_write_boundary"
AGENT_WRITE_BOUNDARY_MODES = ("off", "log", "on")

# CL-344: whether the hourly ticket check POSTS a comment on a ticket for a new deviation. `off`
# (the default) is report only: the report, the API and the board line show everything, no comment.
CONSISTENCY_COMMENTS = "consistency_comments"
CONSISTENCY_COMMENT_MODES = ("off", "on")

# CL-497: THE EMERGENCY BRAKE of scheduled tasks, one per install. Two inputs, either one stops it:
# the owner's feature below (a setting in `global_features`, not a table of its own) and the
# operator's environment variable (`scheduled_tasks_forced_off`). The sweep reads it (slice S4).
SCHEDULED_TASKS_PAUSED = "scheduled_tasks_paused"

GLOBAL_REGISTRY: dict[str, Feature] = {
    # Chat is on by default (migration 059 seeds a NEW install on; a stored value, on or off,
    # is what an existing install keeps).
    BUBBLES: Feature(BUBBLES, "bool", True, "Chat bubbles"),
    # CL-88: the most agents live at once in the whole installation; `null` = no limit.
    AGENT_LIMIT_TOTAL: Feature(
        AGENT_LIMIT_TOTAL, "int", None, "Simultaneous agents", minimum=0, maximum=AGENT_LIMIT_MAX
    ),
    # CL-118: builders per lead; a lead reads it before it starts one. `null` = no limit.
    AGENT_LIMIT_BUILDERS: Feature(
        AGENT_LIMIT_BUILDERS,
        "int",
        AGENT_LIMIT_BUILDERS_DEFAULT,
        "Builders per lead",
        minimum=1,
        maximum=AGENT_LIMIT_BUILDERS_MAX,
    ),
    # CL-232: the chat limit per author, thread and hour (it was the constant 120); always a number.
    DM_PER_HOUR: Feature(
        DM_PER_HOUR,
        "int",
        DM_PER_HOUR_DEFAULT,
        "Chat messages per hour",
        minimum=DM_PER_HOUR_MIN,
        maximum=DM_PER_HOUR_MAX,
        nullable=False,
    ),
    # CL-118: the slots the host should run (`null` = crewhub says nothing, the host file is left
    # as it is). The host writes them as the guard's `target`; the load guard stays authoritative.
    GATE_SLOTS: Feature(GATE_SLOTS, "int", None, "Gate slots", minimum=1, maximum=SLOTS_MAX),
    LIGHT_SLOTS: Feature(
        LIGHT_SLOTS, "int", None, "Light-check slots", minimum=1, maximum=SLOTS_MAX
    ),
    # CL-82: wake a lead when a worker lane stops, asks or hits a dialog. `observe` records alerts
    # and sends nothing; `nudge` also queues the wake line for the leads allowed to get one.
    LANE_WAKES: Feature(LANE_WAKES, "enum", "off", "Lane wakes", LANE_WAKE_MODES),
    CONSISTENCY_COMMENTS: Feature(
        CONSISTENCY_COMMENTS, "enum", "off", "Ticket check comments", CONSISTENCY_COMMENT_MODES
    ),
    AGENT_WRITE_BOUNDARY: Feature(
        AGENT_WRITE_BOUNDARY,
        "enum",
        "log",
        "Agent write boundary",
        AGENT_WRITE_BOUNDARY_MODES,
    ),
    SCHEDULED_TASKS_PAUSED: Feature(SCHEDULED_TASKS_PAUSED, "bool", False, "Pause scheduled tasks"),
}


def _global_feature(key: str) -> Feature:
    feature = GLOBAL_REGISTRY.get(key)
    if feature is None:
        raise ApiError("not_found", "Feature not found")
    return feature


def _global_row(reader: Reader, key: str) -> sqlite3.Row | None:
    return reader.query_one("SELECT * FROM global_features WHERE key = ?", (key,))


def _global_state(feature: Feature, row: sqlite3.Row | None) -> FeatureState:
    if row is None:
        return FeatureState(feature, feature.default, 0, None, None)
    stored = json.loads(row["value"])
    if feature.type == "int":
        return FeatureState(
            feature,
            _int_value(feature, stored),
            int(row["revision"]),
            row["updated_at"],
            row["updated_by"],
        )
    if feature.type == "enum":
        # Only one of the listed options counts: whatever else the row holds reads as the default.
        value: bool | str | int | None = stored if stored in feature.options else feature.default
        return FeatureState(
            feature, value, int(row["revision"]), row["updated_at"], row["updated_by"]
        )
    # Only a stored `true` is on: whatever else the row holds reads as off.
    value = stored is True
    return FeatureState(feature, value, int(row["revision"]), row["updated_at"], row["updated_by"])


def get_global_feature(reader: Reader, key: str) -> FeatureState:
    """The flag as it is stored. 404 for a key the registry does not name."""
    feature = _global_feature(key)
    return _global_state(feature, _global_row(reader, key))


def global_feature_enabled(reader: Reader, key: str, *, owner_user_id: str) -> bool:
    """The flag is stored as on AND the owner is an enabled admin. Without such an owner nobody
    could confirm or refuse what these features do, so they stay off (fail closed)."""
    # Imported here: `agent_validation` reaches this module again through `team` and `tickets`.
    from crewhub_loops.domain.agent_validation import owner_problem

    state = get_global_feature(reader, key)
    if state.feature.type != "bool":
        raise ValueError(f"{key} is not an on/off feature: ask `global_feature_mode`")
    if not state.value:
        return False
    return owner_problem(reader, owner_user_id) is None


def lane_wakes_forced_off() -> bool:
    """THE OPERATOR'S EMERGENCY BRAKE for lane wakes (`CHL_LANE_WAKES_FORCE_OFF=1`, CL-467): no
    wake is opened, claimed or summarised, whatever the owner's switch says (the switch itself is
    left as it is). It can only switch things OFF. Read at every judgement; `global_feature_mode`
    and `deliveries._mode_is_nudge` are the two places the mode of a lane wake is read, and both
    ask this."""
    return os.environ.get("CHL_LANE_WAKES_FORCE_OFF", "") == "1"


_BRAKE_VALUES_SAID: set[str] = set()


def scheduled_tasks_forced_off() -> bool:
    """THE OPERATOR'S EMERGENCY BRAKE for scheduled tasks (`CHL_SCHEDULED_TASKS_FORCE_OFF=1`,
    CL-497): no scheduled run starts, whatever the owner's switch says (nothing stored is
    changed). It can only switch things OFF. Read at every judgement. 1/true/yes/on (any case) is
    ON; empty and 0/false/no/off are off; ANY OTHER value is ON too (a typo must not let runs
    through), with one log line."""
    raw = os.environ.get("CHL_SCHEDULED_TASKS_FORCE_OFF", "")
    value = raw.strip().lower()
    if value in ("", "0", "false", "no", "off"):
        return False
    if value not in ("1", "true", "yes", "on") and value not in _BRAKE_VALUES_SAID:
        _BRAKE_VALUES_SAID.add(value)  # one line per odd value, never the value itself
        logging.getLogger(__name__).warning(
            "CHL_SCHEDULED_TASKS_FORCE_OFF has a value that is not on or off: treated as ON"
        )
    return True  # anything but a plain off is ON: the brake fails closed


def scheduled_tasks_paused(reader: Reader) -> bool:
    """True while the brake is on: the operator's variable OR the owner's feature. The owner's
    feature is read as it is stored (no owner check): a brake fails towards STOPPED."""
    return (
        scheduled_tasks_forced_off()
        or get_global_feature(reader, SCHEDULED_TASKS_PAUSED).value is True
    )


def global_feature_mode(reader: Reader, key: str, *, owner_user_id: str) -> str:
    """The stored option of an enum flag; the default (`off` for every mode flag) while the owner
    is no enabled admin (fail closed, as `global_feature_enabled`)."""
    from crewhub_loops.domain.agent_validation import owner_problem

    state = get_global_feature(reader, key)
    if state.feature.type != "enum":
        raise ValueError(f"{key} is not a mode feature: ask `global_feature_enabled`")
    if owner_problem(reader, owner_user_id) is not None:
        return str(state.feature.default)
    if key == LANE_WAKES and state.value == "nudge" and not LANE_NUDGE_AVAILABLE:
        return "observe"
    if key == LANE_WAKES and state.value == "nudge" and lane_wakes_forced_off():
        return "observe"  # the operator's brake: alerts are still recorded, nobody is woken
    return str(state.value)


def write_boundary_held(reader: Reader) -> Literal["roles", "unreadable"] | None:
    """Why the setting of the agent write boundary does not decide now, for whoever shows it."""
    from crewhub_loops.domain import project_access  # noqa: PLC0415 - import cycle

    on = project_access.in_force(reader)
    return "unreadable" if on is None else "roles" if on else None


def write_boundary_mode(reader: Reader, *, owner_user_id: str) -> str:
    """The mode the agent write boundary works in. While the project roles are on it is `on`: they
    count on the rule per ticket, so neither the setting nor the state of the owner's account takes
    it away. Raises `SwitchUnreadableError` when nobody can read whether the roles are on."""
    from crewhub_loops.domain import project_access  # noqa: PLC0415 - import cycle

    if project_access.position(reader) == "on":
        return "on"
    return global_feature_mode(reader, AGENT_WRITE_BOUNDARY, owner_user_id=owner_user_id)


def require_global_feature(reader: Reader, key: str, *, owner_user_id: str) -> None:
    """409 `feature_off` while the flag is off."""
    if not global_feature_enabled(reader, key, owner_user_id=owner_user_id):
        raise ApiError(
            "feature_off",
            f"The {GLOBAL_REGISTRY[key].label.lower()} feature is off",
            {"feature": key},
        )


def owner_ready(reader: Reader, owner_user_id: str) -> bool:
    """Agents management runs for every installation; what it still needs is an owner who is an
    enabled admin: without one nobody could confirm or refuse what it does (fail closed)."""
    # Imported here: `agent_validation` reaches this module again through `team` and `tickets`.
    from crewhub_loops.domain.agent_validation import owner_problem

    return owner_problem(reader, owner_user_id) is None


def require_owner_ready(reader: Reader, owner_user_id: str) -> None:
    """409 `owner_unavailable` (with the reason) while the owner is no enabled admin."""
    from crewhub_loops.domain.agent_validation import owner_problem

    problem = owner_problem(reader, owner_user_id)
    if problem is not None:
        raise ApiError(
            "owner_unavailable",
            "Agents management has no owner who is an enabled admin",
            {"reason": f"owner_{problem}"},
        )


def set_global_feature(
    db: Database,
    bus: Bus | None,
    key: str,
    value: Any,
    *,
    revision: int,
    actor_id: str,
    owner_user_id: str,
    shown: boundary_list.Shown | None = None,
) -> FeatureState:
    """The owner sets one flag. Compare-and-swap on `revision` like `set_feature` (the seeded flags
    are at revision 1); the audit entry is written in the same transaction. A write that changes
    nothing still takes a revision: the caller asked and was answered.

    CL-724: a write that CHANGES the value emits `feature.updated` without a project (key and
    revision, never the value; an admin-only type) in the same transaction, so a second admin's
    open screen refreshes. An unchanged value emits none, though its revision still moves.

    CL-315: the write boundary goes to `on` only with the list of agents that the owner was
    `shown`. `off` and `log` never look at it, nor does any other flag."""
    from crewhub_loops.domain import audit  # as in `global_feature_enabled`: the import cycle
    from crewhub_loops.domain.agent_access import require_owner

    feature = _global_feature(key)
    _validate(feature, value)
    if key == LANE_WAKES and value == "nudge" and not LANE_NUDGE_AVAILABLE:
        raise ApiError(
            "conflict",
            "Nudge needs the held lane transport, which is not installed yet",
            {"field": "value", "reason": "transport_absent"},
        )
    check = None
    if key == AGENT_WRITE_BOUNDARY and value == "on":
        check = boundary_list.before_on(db, shown)  # the long read, outside the write
    now = now_iso()
    with write_tx(db, bus) as tx:
        require_owner(tx, actor_id, owner_user_id)
        if check is not None:
            check.in_write(tx)
        before = _global_state(feature, _global_row(tx, key))
        settings_store.cas_write(
            tx,
            "global_features",
            {"key": feature.key},
            json.dumps(value),
            expected=revision,
            actor_id=actor_id,
            now=now,
            conflict="The feature was changed by someone else",
        )
        after = _global_state(feature, _global_row(tx, key))
        audit.record(
            tx,
            actor_id=actor_id,
            action=audit.GLOBAL_FEATURE_SET,
            target_id=feature.key,
            evidence={"revision": after.revision, "value": after.value},
            transition=f"{json.dumps(before.value)} -> {json.dumps(after.value)}",
            outcome="set",
        )
        if after.value != before.value:  # CL-724: no event for an unchanged value
            tx.emit(
                "feature.updated",
                actor_id=actor_id,
                payload={"key": feature.key, "revision": after.revision},
            )
        return after
