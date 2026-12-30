"""CL-853 S4 (§2.7): what the write journal governs, and the lists the three generated checks read.

DORMANT AND OBSERVING: nothing here refuses a write. `domain/write_journal.py` journals the rows of
the GOVERNED tables and, at COMMIT, only LOGS the rows no authorized scope covers (observe mode).
The lists below are checked against the migrated schema (the plugins' migrations included) by
`scripts/check_write_inventory.py`. It also checks application writers, system actions and
the reference tables populated only by migrations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NewType


@dataclass(frozen=True)
class Governed:
    """A governed table: the column that names the object a row belongs to, the column that is the
    row's key inside that object (None: the row is the object), and the column whose NEW value the
    journal records (a status write carries its value, §2.7). A table whose rows take more than one
    column to name has them all in `key_col`: the journal then writes one text the database makes of
    them, and a scope gets the same text from `write_journal.row_key`."""

    object_col: str
    key_col: str | tuple[str, ...] | None
    value_col: str | None
    # the column groups a scope names (every column in exactly one group, checked against the
    # schema); a table without groups has one group per column
    groups: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def key_cols(self) -> tuple[str, ...]:
        if self.key_col is None:
            return ()
        return (self.key_col,) if isinstance(self.key_col, str) else self.key_col

    def key_problems(self, types: dict[str, str]) -> list[str]:
        """What is wrong with a key of several columns; `types`: the table's columns with their
        declared type. Raw bytes cannot be in the text of a key, so a column that is made for them
        is refused here and never at a write."""
        if self.key_col is None or isinstance(self.key_col, str):
            return []
        found = []
        if len(self.key_col) < 2 or len({self.object_col, *self.key_col}) <= len(self.key_col):
            found.append(
                "a key of several columns names two or more, each once, without the object"
            )
        for col in self.key_col:
            if col in types and (not types[col] or "BLOB" in types[col].upper()):
                found.append(f"the key column {col} can hold raw bytes")
        return found


@dataclass(frozen=True)
class Exempt:
    """A table that is not governed: why, and the columns it holds (checked against the schema, so a
    column added later is seen)."""

    reason: str
    columns: tuple[str, ...]


# THE governed tables. A table joins here in the slice that wraps ALL its writers in a scope.
GOVERNED: dict[str, Governed] = {
    "automation_recovery": Governed("project_id", "revision", "result"),
    "plugin_permission_receipts": Governed("project_id", "receipt_id", "decision"),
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
                    "status_changed_at",
                    "closed_at",
                    "resolution",
                    "resolution_reason",
                ),
            ),
            ("position", ("position",)),
            ("wait", ("waiting_on_id", "waiting_asker_id")),
            ("assign", ("assignee_id",)),
            ("text", ("title", "body_json", "body_text")),
            ("fields", ("kind", "priority", "grill")),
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
    # What a role may do in one project, and what a move of a ticket needs there. A row is born in
    # one revision and ends in a later one; a rule carries the action the move asks for.
    "project_own_roles": Governed("project_id", ("role", "from_rev"), None),
    "project_own_role_actions": Governed("project_id", ("role", "action", "from_rev"), None),
    "project_status_rules": Governed("project_id", ("change", "from_rev"), "action"),
    # Who has which role in one project, and the history of its access. A role is born in one
    # revision and ends in a later one; a revision carries the kind of change that made it.
    "project_access_revisions": Governed("project_id", "revision", "plan_kind"),
    "project_roles": Governed("project_id", ("principal_id", "role", "source", "from_rev"), None),
    # A key's row is the fact that it exists, was used or was revoked. The journal keeps no value
    # of these tables: the row is named by its owner and its short fingerprint, never the digest.
    "host_keys": Governed(
        "host_id",
        "fingerprint",
        None,
        (
            ("use", ("last_used_at",)),
            ("revoke", ("revoked_at",)),
            ("identity", ("fingerprint", "host_id", "digest", "created_at")),
        ),
    ),
    "hosts": Governed("id", None, None),
    "principals": Governed("id", None, None),
    "users": Governed("principal_id", None, None),
    "agents": Governed("principal_id", None, None),
    # Which agents an external bot wakes, and how much it writes in an hour (CL-314).
    "external_agent_limits": Governed("agent_id", None, None),
    "external_agent_wakes": Governed("agent_id", "lead_id", None),
    # Threads (CL-969): a conversation of a project, its messages, and how far each one has read.
    "threads": Governed("id", None, None),
    "thread_messages": Governed("thread_id", "number", None),
    "thread_reads": Governed("thread_id", "reader_id", None),
    "agent_keys": Governed(
        "agent_id",
        "fingerprint",
        None,
        (
            ("use", ("last_used_at",)),
            ("revoke", ("revoked_at",)),
            ("identity", ("fingerprint", "agent_id", "digest", "created_at", "scope", "made_by")),
        ),
    ),
}

# By which action a write is made, handed on from the change to the function that writes. A type of
# its own, so that a plain text or tuple is refused by the type check; `write_journal.approval`
# makes one, in crewhub's own code of a known word only.
Approval = NewType("Approval", tuple[str, ...])
# What a scope round a write of a key, a host, a person or an account names. The permission
# catalogue has no action for these: it exempts their routes under this reason
# (`permission_catalogue.EXEMPT`), and their own guards decide.
IDENTITY = Approval(("identity_and_host",))

# Plugin storage that needs the same journal and coverage as governed core data.
# The plugin migration owns the tables. No payload, actor text or comment enters a journal row.
GOVERNED_PLUGINS: dict[str, Governed] = {
    "p_intake_requests": Governed(
        "project_id", "request_id", None, (("identity", ("project_id", "request_id", "number")),)
    ),
    "p_intake_history": Governed(
        "project_id",
        "event_id",
        "kind",
        (
            ("identity", ("project_id", "event_id", "stream_id", "revision")),
            ("event", ("kind", "actor_id", "payload", "created_at")),
        ),
    ),
    "p_intake_files": Governed(
        "project_id",
        "file_id",
        None,
        (
            (
                "file",
                (
                    "project_id",
                    "file_id",
                    "uploader_id",
                    "filename",
                    "mime",
                    "size",
                    "sha256",
                    "storage_key",
                    "created_at",
                ),
            ),
            ("message", ("request_id", "revision", "sent_at")),
        ),
    ),
    "p_intake_texts": Governed(
        "request_id",
        "id",
        None,
        (
            ("identity", ("id", "project_id", "request_id", "revision", "field")),
            ("words", ("text",)),
        ),
    ),
    "p_intake_file_names": Governed(
        "file_id",
        "id",
        None,
        (("identity", ("id", "project_id", "file_id")), ("words", ("filename",))),
    ),
    "p_intake_removals": Governed(
        "project_id",
        "removal_id",
        "what",
        (
            ("identity", ("project_id", "removal_id", "request_id")),
            ("what", ("what", "through", "file_id", "storage_key", "actor_id", "created_at")),
        ),
    ),
}


def governed_tables() -> dict[str, Governed]:
    return {**GOVERNED, **GOVERNED_PLUGINS}


# Exemptions with reasons and exact columns, checked against the migrated schema.
EXEMPT: dict[str, Exempt] = {
    "builtin_shadow_boots": Exempt(
        "CL-859 W3e: a built-in shadow's evidence; only `domain/shadow_evidence.py` writes it",
        (
            "boot_id",
            "started_at",
            "stopped_at",
            "accounted_at",
            "feature_id",
            "report_confirmed_count",
        ),
    ),
    "builtin_shadow": Exempt(
        "CL-859 W3e: counters of the shadow's comparisons; only raised, by trigger",
        ("feature_id", "hook", "kind", "outcome", "day", "boot_id", "count"),
    ),
    "builtin_shadow_cases": Exempt(
        "CL-859 W3e: one digest per non-equal or slow comparison; append-only by trigger",
        (
            "id",
            "feature_id",
            "hook",
            "kind",
            "outcome",
            "slow",
            "digest",
            "day",
            "boot_id",
            "created_at",
        ),
    ),
    "builtin_shadow_taints": Exempt(
        "CL-859 W3e: evidence that was lost (a taint stops a window's approval); append-only",
        ("id", "feature_id", "reason", "day", "boot_id", "created_at"),
    ),
    "sqlite_sequence": Exempt("SQLite's own counter table", ("name", "seq")),
    "plugin_event_marks": Exempt(
        "CL-936: how far each plugin was told of saved events; only raised, by the server",
        ("plugin_id", "seq"),
    ),
    "plugin_setting_drafts": Exempt(
        "CL-936: an admin's draft: it counts nowhere; only `domain/plugin_settings.py` writes it",
        (
            "plugin_id", "section", "project_id", "draft_rev",
            "body_json", "based_on", "saved_by", "saved_at",
        ),
    ),
    "plugin_setting_revisions": Exempt(
        "CL-936: published settings of a plugin, no right of anybody; append-only by trigger;"
        " only `domain/plugin_settings.py` writes it, for an admin's own session",
        (
            "plugin_id", "section", "project_id", "revision", "body_json",
            "plugin_version", "back_to", "reason", "published_by", "published_at",
        ),
    ),
    "ticket_plugin_status": Exempt(
        "CL-854: a plugin's word on top of a ticket's own status, which it never changes; no right"
        " of anybody; only `domain/plugin_status.py` writes it, with a move or `ticket.set_fields`",
        ("ticket_id", "plugin_id", "status_id", "since", "set_by", "set_at"),
    ),
    "events": Exempt(
        "the event log: written only by `Tx.emit`, never a decision of a person",
        ("seq", "ts", "type", "project_id", "ticket_id", "actor_id", "payload"),
    ),
    "ticket_history": Exempt(
        "the ticket's audit trail, written beside the change it records; only `comment_erase` ever"
        " empties a text in it",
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
    # EDIT_HISTORY checks each sole writer. The source records retain their own disposition.
    "ticket_body_revisions": Exempt(
        "body_revisions.keep copies the previous ticket description alongside the edit",
        ("id", "ticket_id", "version", "actor_id", "ts", "body_json", "body_text"),
    ),
    "report_revisions": Exempt(
        "reports.keep copies the previous report text for history and export",
        (
            "id", "report_id", "version", "actor_id", "ts",
            "title", "summary", "body_json", "body_text",
        ),
    ),
    "project_type_revisions": Exempt(
        "project_type_store._revision records the state of a project type before an edit",
        (
            "id", "type_id", "version", "actor_id", "ts",
            "label", "explainer", "skills_json", "archived_at",
        ),
    ),
    "ticket_template_revisions": Exempt(
        "ticket_template_store._revision records the template version an edit replaces",
        (
            "id", "template_name", "version", "actor_id", "ts",
            "label", "kinds_json", "body_json", "hints_json",
        ),
    ),
    "automation_revisions": Exempt(
        "automations._revision logs the before and after values of a rule change",
        ("id", "automation_id", "version", "actor_id", "ts", "before_json", "after_json"),
    ),
    "scheduled_task_revisions": Exempt(
        "scheduled_tasks._revision logs the before and after values of a task change",
        ("id", "task_id", "version", "actor_id", "ts", "before_json", "after_json"),
    ),
    # REFERENCE_TABLES checks all four for their sole migration seed and no product writers.
    "automation_when_types": Exempt(
        "Migration 075 seeds the fixed automation trigger names", ("id",)
    ),
    "owner_request_operations": Exempt(
        "Migration 098 seeds the operation names, including two retired names", ("id",)
    ),
    "ticket_history_fields": Exempt(
        "Migrations 106, 128 and 131 seed the names accepted by the ticket history foreign key",
        ("id",),
    ),
    "delivery_reasons": Exempt(
        "Migration 106 seeds the names accepted by the delivery foreign key", ("id",)
    ),
    # FROZEN_TABLES requires the original schema history and no path that writes a row.
    # Existing installations may retain records. No installation data is inspected.
    "agent_actions": Exempt(
        "Migration 055 retired the executor. Audit and inventory still read old actions.",
        (
            "id", "kind", "lane_id", "target_agent_id", "params", "params_hash",
            "expected_revision", "state", "requested_by", "delegation_id", "ticket_id",
            "confirmed_by", "confirmed_at", "quiet_by", "quiet_at", "crons", "executor",
            "attempt", "attempt_id", "lease_until", "before", "after", "result", "created_at",
            "finished_at", "client_id", "lease_boot_expires", "lease_boot_id",
        ),
    ),
    "remote_sessions": Exempt(
        "Remote work sessions were retired. The table from migration 082 remains.",
        (
            "session", "host_id", "alias", "label", "state", "problem", "task_id", "added_by",
            "added_at", "verified_at",
        ),
    ),
    "import_ledger": Exempt(
        "The legacy import ledger from migration 001 is currently unused.",
        ("source_key", "ticket_id", "checksum", "imported_at"),
    ),
}  # fmt: skip

# A plugin's own tables (the migrations of `plugins/<id>/migrations`): each is named `p_<id>_...`
# (the plugin's own prefix, which `plugins/migrations.py` enforces), is written only through the
# plugin SDK's `OwnTables`, and is declared here with its columns. A new plugin table, or a new
# column of one, is a new line here.
PLUGIN_TABLES: dict[str, Exempt] = {
    "p_bitbucket_repos": Exempt(
        "plugin bitbucket: written only through OwnTables",
        (
            "project_id",
            "workspace",
            "repo",
            "updated_at",
            "updated_by",
        ),
    ),
    "p_bitbucket_machine": Exempt(
        "plugin bitbucket: written only through OwnTables",
        (
            "id",
            "host_id",
            "updated_at",
            "updated_by",
        ),
    ),
    "p_bitbucket_last": Exempt(
        "plugin bitbucket: written only through OwnTables",
        (
            "project_id",
            "task_id",
            "asked_at",
            "kept_result",
            "kept_at",
            "last_word",
            "last_word_at",
        ),
    ),
    "p_git_last": Exempt(
        "plugin git: written only through OwnTables",
        (
            "project_id",
            "kind",
            "page",
            "repo_key",
            "task_id",
            "asked_at",
            "kept_result",
            "kept_at",
            "last_word",
            "last_word_at",
            "fails",
        ),
    ),
    "p_git_rate": Exempt(
        "plugin git: written only through OwnTables",
        (
            "host_id",
            "core_remaining",
            "core_reset",
            "graphql_remaining",
            "graphql_reset",
            "read_at",
            "task_id",
            "asked_at",
            "last_word",
            "last_word_at",
        ),
    ),
    "p_git_search": Exempt(
        "plugin git: written only through OwnTables",
        (
            "project_id",
            "ticket_key",
            "repo_key",
            "task_id",
            "asked_at",
            "kept_result",
            "kept_at",
            "last_word",
            "last_word_at",
        ),
    ),
    "p_hello_greetings": Exempt(
        "plugin hello: written only through OwnTables",
        (
            "project_id",
            "text",
            "updated_at",
            "updated_by",
        ),
    ),
}

# Every other table of the schema: governed by a later slice (S4b onward), listed so none is
# forgotten.
PENDING: frozenset[str] = frozenset(
    {
        "agent_lanes",
        "agent_login_state",
        "agent_observed",
        "agent_profiles",
        "agent_projects",
        "agent_rights",
        "attachments",
        "audit_entries",
        "automation_layouts",
        "automation_runs",
        "automation_settings",
        "automations",
        "bundled_removals",
        "claude_account_checks",
        "claude_accounts",
        "cli_login_codes",
        "cli_login_failures",
        "cli_logins",
        "comments",
        "delegations",
        "deploy_tickets",
        "deploys",
        "dm_messages",
        "dm_reads",
        "dm_threads",
        "export_generations",
        "global_features",
        "grill_summaries",
        "host_folder_checks",
        "host_reports",
        "host_tasks",
        "host_tools",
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
        "owner_requests",
        "planned_notice",
        "plugin_schema",
        "plugin_secrets",
        "policy_overrides",
        "project_feature_state",
        "project_access_seed",
        "project_features",
        "project_links",
        "project_plugins",
        "project_repos",
        "project_starts",
        "project_types_made",
        "projects",
        "reader_reads",
        "release_tickets",
        "releases",
        "restriction_events",
        "report_comments",
        "reports",
        "scheduled_run_outputs",
        "scheduled_task_runs",
        "scheduled_tasks",
        "scheduled_tasks_settings",
        "service_key_files",
        "sessions",
        "team_snapshot",
        "ticket_checklist_items",
        "ticket_checklists",
        "ticket_grill",
        "ticket_progress",
        "ticket_reads",
        "ticket_relations",
        "ticket_rule_overrides",
        "ticket_template_assignments",
        "ticket_template_type_marks",
        "ticket_template_use",
        "ticket_templates",
        "ticket_watch",
        "tutorial_run_tickets",
        "tutorial_runs",
        "user_panel_prefs",
        "user_project_prefs",
        "watchdog_reset_pending",
        "watchdog_restart",
        "watchdog_runs",
    }
)
