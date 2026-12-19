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
class SystemAction:
    """One automation action type: its handler (`module path:function`) and the catalogue actions
    its writes are permitted by."""

    handler: str
    actions: tuple[str, ...]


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
EXEMPT: dict[str, str] = {
    "sqlite_sequence": "SQLite's own counter table",
    "events": "the event log: written only by `Tx.emit`, never a decision of a person",
    "ticket_history": "the ticket's audit trail, written beside the change it records",
    "deliveries": "derived from events by `Tx.add_delivery`",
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

# Tables a handler writes only as bookkeeping beside its change: never a permission of their own.
BOOKKEEPING: frozenset[str] = frozenset(
    {"events", "ticket_history", "ticket_history_fields", "deliveries", "automation_runs"}
)

# The tables each catalogue action may write (the part S4a needs for SYSTEM_ACTIONS; grows with
# S4b).
ACTION_TABLES: dict[str, tuple[str, ...]] = {
    "ticket.set_fields": ("tickets", "ticket_labels"),
    "ticket.assign": ("tickets", "audit_entries"),
    "ticket.progress": ("ticket_progress",),
    "ticket.set_wait": ("tickets",),
    "ticket.checklist": ("ticket_checklists", "ticket_checklist_items"),
    "comment.create": ("comments",),
    "card.ask": ("tickets", "comments"),
    "project.reports": ("reports", "report_revisions", "audit_entries"),
}

# The automation action types and the handler each runs (`domain/automation_run.py` `_apply`).
SYSTEM_ACTIONS: dict[str, SystemAction] = {
    "add_label": SystemAction("domain/automation_run.py:_apply_add_label", ("ticket.set_fields",)),
    "ask": SystemAction(
        "domain/automation_run.py:_apply_ask", ("card.ask", "ticket.set_wait", "comment.create")
    ),
    "send_to": SystemAction(
        "domain/automation_run.py:_apply_send_to", ("ticket.assign", "comment.create")
    ),
    "ask_person": SystemAction(
        "domain/automation_run.py:_apply_ask_person",
        ("card.ask", "ticket.set_wait", "comment.create", "ticket.progress"),
    ),
    "add_checklist": SystemAction(
        "domain/automation_run.py:_apply_add_checklist", ("ticket.checklist",)
    ),
    "write_report": SystemAction(
        "domain/automation_run.py:_apply_write_report", ("project.reports",)
    ),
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
}
