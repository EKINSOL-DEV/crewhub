"""CL-853 S4 (§2.7): what the write journal governs, and the lists the three generated checks read.

DORMANT AND OBSERVING: nothing here refuses a write. `domain/write_journal.py` journals the rows of
the GOVERNED tables and, at COMMIT, only LOGS the rows no authorized scope covers (observe mode).
The lists below are checked against the code and the migrated schema by
`scripts/check_write_inventory.py`
(GOVERNED_TABLES, WRITE_INVENTORY, SYSTEM_ACTIONS, each with its bite).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Governed:
    """A governed table: the column that names the object a row belongs to, the column that is the
    row's key inside that object (None: the row is the object), and the column whose NEW value the
    journal records (a status write carries its value, §2.7)."""

    object_col: str
    key_col: str | None
    value_col: str | None
    # the column groups a scope names (every column in exactly one group, checked against the
    # schema); a table without groups has one group per column
    groups: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Exempt:
    """A table that is not governed: why, and the columns it holds (checked against the schema, so a
    column added later is seen)."""

    reason: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class SystemAction:
    """One automation action type: its handler (`module path:function`) and, for EVERY table its
    writes reach (the triggers' included, bookkeeping excepted), the catalogue action that permits
    that table: `(table, action)`. A table maps to one action, never to "any of the actions"."""

    handler: str
    writes: tuple[tuple[str, str], ...]

    @property
    def actions(self) -> tuple[str, ...]:
        return tuple(sorted({a for _, a in self.writes}))


# THE governed tables. A table joins here in the slice that wraps ALL its writers in a scope.
GOVERNED: dict[str, Governed] = {
    "tickets": Governed(
        "id",
        None,
        "status",
        (
            ("bookkeeping", ("version", "updated_at")),
            (
                "move",
                (
                    "status",
                    "position",
                    "status_changed_at",
                    "closed_at",
                    "resolution",
                    "resolution_reason",
                ),
            ),
            ("wait", ("waiting_on_id", "waiting_asker_id")),
            ("assign", ("assignee_id",)),
            ("text", ("title", "body_json", "body_text", "kind", "priority", "grill")),
            (
                "park",
                (
                    "parked_until",
                    "parked_reason",
                    "parked_by",
                    "parked_at",
                    "parked_kept_at",
                    "parked_kept_for",
                ),
            ),
            (
                "structure",
                ("parent_id", "sub_number", "milestone_id", "held_at", "archived_at", "seed_id"),
            ),
            ("identity", ("id", "key", "project_id", "number", "created_by", "created_at")),
        ),
    ),
    "ticket_labels": Governed("ticket_id", "label_id", None),
}

# Not governed, with the reason (the event log and the rows derived from it, §2.7 item 7).
EXEMPT: dict[str, Exempt] = {
    "sqlite_sequence": Exempt("SQLite's own counter table", ("name", "seq")),
    "events": Exempt(
        "the event log: written only by `Tx.emit`, never a decision of a person",
        ("seq", "ts", "type", "project_id", "ticket_id", "actor_id", "payload"),
    ),
    "ticket_history": Exempt(
        "the ticket's audit trail, written beside the change it records",
        ("id", "ticket_id", "actor_id", "field", "old", "new", "ts"),
    ),
    "deliveries": Exempt(
        "derived from events by `Tx.add_delivery`",
        (
            "id", "event_seq", "recipient_id", "ticket_id", "comment_id", "reason", "state",
            "attempts", "attempt_id", "attempt_started_at", "lease_until", "next_attempt_at",
            "last_error", "gman_notified_at", "seen_at", "created_at", "updated_at",
            "attempted_session", "dm_message_id", "lane_alert_id", "report_id",
            "report_comment_id", "scheduled_run_id",
        ),
    ),
}  # fmt: skip

# A plugin's own tables (migrations of `plugins/*/migrations`) are named `p_<id>_...` and written
# only through the plugin SDK's `OwnTables`, which refuses any other name (plugins/context.py).
EXEMPT_PREFIXES: dict[str, str] = {
    "p_": "a plugin's own table: written only through OwnTables (any other name is refused)",
}

# Every other table of the schema: governed by a later slice (S4b onward), listed so none is
# forgotten.
PENDING: frozenset[str] = frozenset(
    {
        "agent_actions",
        "agent_keys",
        "agent_lanes",
        "agent_login_state",
        "agent_observed",
        "agent_profiles",
        "agent_projects",
        "agent_rights",
        "agents",
        "attachments",
        "audit_entries",
        "automation_layouts",
        "automation_revisions",
        "automation_runs",
        "automation_settings",
        "automation_when_types",
        "automations",
        "claude_account_checks",
        "claude_accounts",
        "cli_login_codes",
        "cli_login_failures",
        "cli_logins",
        "comments",
        "delegations",
        "delivery_reasons",
        "deploy_tickets",
        "deploys",
        "dm_messages",
        "dm_reads",
        "dm_threads",
        "export_generations",
        "global_features",
        "grill_summaries",
        "host_folder_checks",
        "host_keys",
        "host_reports",
        "host_tasks",
        "host_tools",
        "hosts",
        "import_ledger",
        "inventory_files",
        "labels",
        "lane_alerts",
        "lane_inputs",
        "lane_marks",
        "lane_observations",
        "lane_watch_health",
        "lane_watch_sessions",
        "lead_start_requests",
        "links",
        "meta",
        "milestone_handoff_tickets",
        "milestone_handoffs",
        "milestone_members_log",
        "milestone_progress_days",
        "milestones",
        "nameplate_entries",
        "notifications",
        "onboarding_steps",
        "owner_request_operations",
        "owner_requests",
        "planned_notice",
        "plugin_schema",
        "plugin_secrets",
        "policy_overrides",
        "principals",
        "project_feature_state",
        "project_features",
        "project_links",
        "project_plugins",
        "project_repos",
        "project_starts",
        "project_type_revisions",
        "project_types_made",
        "projects",
        "reader_reads",
        "release_tickets",
        "releases",
        "remote_sessions",
        "report_comments",
        "report_revisions",
        "reports",
        "scheduled_run_outputs",
        "scheduled_task_revisions",
        "scheduled_task_runs",
        "scheduled_tasks",
        "scheduled_tasks_settings",
        "service_key_files",
        "sessions",
        "team_snapshot",
        "ticket_body_revisions",
        "ticket_checklist_items",
        "ticket_checklists",
        "ticket_grill",
        "ticket_history_fields",
        "ticket_progress",
        "ticket_reads",
        "ticket_relations",
        "ticket_rule_overrides",
        "ticket_template_assignments",
        "ticket_template_revisions",
        "ticket_template_type_marks",
        "ticket_template_use",
        "ticket_templates",
        "ticket_watch",
        "tutorial_run_tickets",
        "tutorial_runs",
        "user_panel_prefs",
        "user_project_prefs",
        "users",
        "watchdog_reset_pending",
        "watchdog_restart",
        "watchdog_runs",
    }
)

# The ratchet: PENDING only shrinks. A slice that governs a table lowers this number in the same
# change; a table cannot join PENDING without this number being raised in a visible line.
PENDING_CEILING = 113
PENDING_WRITERS_CEILING = 41  # the `pending` entries of WRITERS below: only ever lower

# Tables a handler writes only as bookkeeping beside its change: never a permission of their own.
BOOKKEEPING: frozenset[str] = frozenset(
    {"events", "ticket_history", "ticket_history_fields", "deliveries", "automation_runs"}
)

# The tables each catalogue action may write (grows with S4b). Tables a trigger fills beside a
# permitted write are listed under the action of the write that fires the trigger.
ACTION_TABLES: dict[str, tuple[str, ...]] = {
    "ticket.set_fields": ("tickets", "ticket_labels", "tutorial_run_tickets"),
    "ticket.assign": ("tickets", "audit_entries", "ticket_labels", "tutorial_run_tickets"),
    "ticket.progress": ("ticket_progress",),
    "ticket.set_wait": ("tickets", "ticket_labels", "tutorial_run_tickets"),
    "ticket.checklist": ("ticket_checklists", "ticket_checklist_items"),
    "comment.create": ("comments", "grill_summaries"),
    "card.ask": ("tickets", "comments", "grill_summaries"),
    "project.reports": ("reports", "report_revisions", "audit_entries"),
}

# The automation action types and the handler each runs (`domain/automation_run.py` `_apply`, whose
# dispatch the check reads), with the action that permits each table the handler reaches.
SYSTEM_ACTIONS: dict[str, SystemAction] = {
    "add_label": SystemAction(
        "domain/automation_run.py:_apply_add_label",
        (
            ("tickets", "ticket.set_fields"),
            ("ticket_labels", "ticket.set_fields"),
            ("tutorial_run_tickets", "ticket.set_fields"),
        ),
    ),
    "ask": SystemAction(
        "domain/automation_run.py:_apply_ask",
        (
            ("tickets", "ticket.set_wait"),
            ("ticket_labels", "ticket.set_wait"),
            ("tutorial_run_tickets", "ticket.set_wait"),
            ("comments", "card.ask"),
            ("grill_summaries", "card.ask"),
        ),
    ),
    "send_to": SystemAction(
        "domain/automation_run.py:_apply_send_to",
        (
            ("tickets", "ticket.assign"),
            ("ticket_labels", "ticket.assign"),
            ("tutorial_run_tickets", "ticket.assign"),
            ("audit_entries", "ticket.assign"),
        ),
    ),
    "ask_person": SystemAction(
        "domain/automation_run.py:_apply_ask_person",
        (
            ("tickets", "ticket.set_wait"),
            ("ticket_labels", "ticket.set_wait"),
            ("tutorial_run_tickets", "ticket.set_wait"),
            ("comments", "card.ask"),
            ("grill_summaries", "card.ask"),
            ("ticket_progress", "ticket.progress"),
        ),
    ),
    "add_checklist": SystemAction(
        "domain/automation_run.py:_apply_add_checklist",
        (("ticket_checklists", "ticket.checklist"), ("ticket_checklist_items", "ticket.checklist")),
    ),
    "write_report": SystemAction(
        "domain/automation_run.py:_apply_write_report",
        (("reports", "project.reports"), ("audit_entries", "project.reports")),
    ),
}

# Every run, whatever its actions, writes its trace comment (`_trace` -> `_comment`).
RUN_TRACE = SystemAction(
    "domain/automation_run.py:_trace",
    (("comments", "comment.create"), ("grill_summaries", "comment.create")),
)

# The one dispatch function of the action types (the check reads its `if action["type"] == ...`).
DISPATCH = "domain/automation_run.py:_apply"

# `write_tx` runs the automation hook after every transaction: reaching that is SYSTEM_ACTIONS'
# job, so a writer search does not follow `write_tx` into it.
BARRIERS: frozenset[str] = frozenset({"domain/tx.py:write_tx"})

# Triggers (of the migrated schema) that write a governed table, with what the journal does:
TRIGGERS: dict[str, tuple[str, str]] = {
    "trg_tickets_park_clear": (
        "authorize",
        "clears the park columns of the moved ticket: the move's footprint holds the `park` group",
    ),
    "trg_tickets_park_to_parker": (
        "pending",
        "clears the park of a ticket handed to its parker: S4b (assign) names the `park` group",
    ),
    "trg_ticket_waiting_asker_clear": (
        "pending",
        "clears `waiting_asker_id` when the wait goes: S4b (waits) names the `wait` group",
    ),
    "trg_tutorial_ticket_join": (
        "pending",
        "a tutorial ticket gets its tutorial label row: S4b (tutorial) scopes the creation",
    ),
}

# `execute` calls whose SQL text the scanner cannot resolve: each is a pass-through of the
# caller's SQL (whose own call is scanned) or a SELECT, never a governed write. A new one fails.
UNRESOLVED_OK: dict[str, str] = {
    "api/routers/owner_requests.py:execute": "a route function named execute, not SQL",
    "auth/agents.py:frozen_guard": "a SELECT through the caller's callback",
    "auth/agents.py:AgentKeys.touch": "the agent_keys last-used UPDATE through a passed statement",
    "auth/setup_token.py:get": "a SELECT on `meta`",
    "db/connection.py:Database.query": "the read wrapper: the caller's SELECT",
    "db/connection.py:Database.query_one": "the read wrapper: the caller's SELECT",
    "db/migrate.py:_apply": "a migration's own statements",
    "db/reading.py:ReadTx.query": "the read wrapper: the caller's SELECT",
    "db/reading.py:ReadTx.query_one": "the read wrapper: the caller's SELECT",
    "db/reading.py:ReadTx.query_tuples": "the read wrapper: the caller's SELECT",
    "domain/agent_admin.py:set_agent_flag": "an UPDATE of `agents` from a closed dict",
    "domain/inventory.py:_Rows.query": "the read wrapper: the caller's SELECT",
    "domain/inventory.py:_Rows.query_one": "the read wrapper: the caller's SELECT",
    "domain/lead_starts.py:open_request": "SELECTs of the lead-start tables through a statement",
    "domain/lead_starts.py:open_for_host": "SELECTs of the lead-start tables through a statement",
    "domain/tx.py:Tx.execute": "the transaction's executor: the caller's statement is scanned",
    "domain/tx.py:Tx.query": "the read wrapper: the caller's SELECT",
    "domain/tx.py:Tx.query_one": "the read wrapper: the caller's SELECT",
    "domain/write_journal.py:_run": "the journal's own statements on its TEMP tables",
    "plugins/context.py:OwnTables.execute": "the plugin SDK: a name outside `p_<id>_` is refused",
    "plugins/migrations.py:apply": "a plugin's own migration statements (prefix-checked)",
}

# Tables written in a database that is NOT the main schema: the permission observer's and the
# write-boundary recorder's own files, and the journal's TEMP tables.
OTHER_DATABASE_TABLES: dict[str, str] = {
    "counts": "the permission observer's own database",
    "findings": "the permission observer's own database",
    "capped": "the write-boundary recorder's own database",
    "hits": "the write-boundary recorder's own database",
    "write_journal": "the write journal's TEMP table",
    "write_scope_open": "the write journal's TEMP table",
    "write_state": "the write journal's TEMP table",
}

# A function that builds a table name at run time: the closed set it can name.
CLOSED_SETS: dict[str, tuple[str, ...]] = {
    "domain/inventory.py:_write": (
        "claude_accounts",
        "agent_profiles",
        "agent_lanes",
        "nameplate_entries",
    ),
    "domain/settings_store.py:cas_write": (
        "project_features",
        "global_features",
        "project_plugins",
    ),
    "uploads/entity_images.py:_swap": ("projects", "agents"),
    "uploads/entity_images.py:remove_image": ("projects", "agents"),
}

# Every function that writes a governed table with its own SQL: (disposition, reason).
WRITERS: dict[str, tuple[str, str]] = {
    "domain/board.py:_apply_move": (
        "authorize",
        "the move's scope: the status write and the Ready clearing (S4a)",
    ),
    "domain/labels.py:clear_awaiting_deploy": (
        "authorize",
        "the caller's scope: the move's footprint, or `ticket.mark_ready` in the Ready route (S4a)",
    ),
    "domain/labels.py:set_awaiting_deploy": (
        "authorize",
        "the caller's scope: `ticket.mark_ready` in `ready_for_deploy.set_ready` (S4a)",
    ),
    "domain/tickets.py:_write_labels": (
        "authorize",
        "the label set difference, one scope: set_fields, mark_ready for the Ready label (S4a)",
    ),
    "domain/tickets.py:update_ticket": ("pending", "the field writes of the generic edit: S4b"),
    "domain/ticket_write.py:change_ticket": (
        "pending",
        "the version bump every ticket writer calls; covered by each caller's scope (S4b)",
    ),
    "domain/automation_run.py:_apply_add_label": ("pending", "automation (system) writes: S4b"),
    "domain/board.py:_renumber": ("pending", "position renumbering inside a move: S4b"),
    "domain/body_revisions.py:replace_body": ("pending", "text edits: S4b"),
    "domain/comments.py:create_comment_in_tx": ("pending", "comments: S4b"),
    "domain/milestone_handoff.py:_hand_off_ticket": ("pending", "milestone hand-off: S4b"),
    "domain/release_actions.py:_sync_carrier": ("pending", "release carrier: S4b"),
    "domain/release_actions.py:_to_review": ("pending", "release carrier: S4b"),
    "domain/tickets.py:create_ticket_in_tx": ("pending", "creation: S4b"),
    "domain/waits.py:record_asker": ("pending", "waits: S4b"),
    "api/main.py:create_app": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "api/routers/tickets.py:add_ticket_progress": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "api/routers/tickets.py:withdraw_wait": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/agents.py:set_membership": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/archive.py:archive_done": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/archive.py:archive_one": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/archive.py:unarchive": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/comments.py:create_comment": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/deploys.py:report_deploy": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/grill.py:answer": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/grill.py:post_questions": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/grill.py:send": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/grill.py:withdraw_round": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/milestone_handoff.py:hand_off": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/milestone_handoff.py:withdraw": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/milestone_members.py:attach_tickets": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/milestone_members.py:create_held_ticket": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/milestone_members.py:detach_tickets": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/park.py:park": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/park.py:unpark": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/relations.py:add_block": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/relations.py:remove_block": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/release_actions.py:patch_release": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/release_actions.py:publish_release": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/releases.py:create_release": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/releases.py:delete_release": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/tickets.py:create_ticket": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/tutorial.py:remove": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/tutorial.py:start": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "seed/features.py:main": (
        "pending",
        "holds the transaction and reaches a governed write: its area slice (S4b)",
    ),
    "domain/board.py:move_ticket": (
        "authorize",
        "holds the move's transaction: `_apply_move` writes inside `_move_scope` (S4a)",
    ),
    "domain/ready_for_deploy.py:set_ready": (
        "authorize",
        "holds the Ready transaction: the label writes are inside `ticket.mark_ready` (S4a)",
    ),
}
