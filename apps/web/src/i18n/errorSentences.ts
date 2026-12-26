/* CL-663 (part 2): every server error code has a sentence in `en/`, or is named in the ONE list below. The owner (11/11): "Keep the server's
   sentence for all 77". A code on that list shows the server's own message in the toast (Toast.tsx falls back to it when `error.<code>` is
   missing); nothing a person sees changes. A NEW server code (it joins `ApiErrorCode` through types.generated.ts) does not compile until it gets an
   `error.<code>` sentence in one of the areas read below, or joins the list. This file is type-level only: nothing imports it, so the bundle is
   unchanged. A sentence written in an area that is not read below must be added to `SentenceKey`. */
import type { ApiErrorCode } from "../api/types";
import type agents from "./en/agents";
import type deploy from "./en/deploy";
import type enums from "./en/enums";
import type milestones from "./en/milestones";
import type ticket from "./en/ticket";

/** The codes whose sentence is the server's own message (in the order the server table lists them). */
export const USES_SERVER_SENTENCE = [
  "access_changed", // still signed in: the server says that nothing was saved
  "host_not_allowed",
  "host_not_local", // CL-768: only another computer's host watch meets it; the server's line-5 sentence
  "host_disabled",
  "report_clock",
  "report_stale",
  "report_rate",
  "text_key_like", // CL-624 step 3: the server names the kind and the place; never the value
  "image_check_unavailable",
  "export_mismatch",
  "skill_version_mismatch",
  "pairing_not_allowed",
  "login_ended",
  "code_invalid",
  "too_many_codes",
  "origin_required",
  "request_stale",
  "request_used",
  "request_ended",
  "not_approved",
  "too_many_requests",
  "operation_unsupported",
  "action_in_flight",
  "admin_scope_required",
  "agent_renamed",
  "ambiguous_root",
  "bad_values",
  "builtin_type",
  "channel_off",
  "choice_missing",
  "client_too_old",
  "confirmation_required",
  "control_off",
  "credential_changed",
  "delegation_expired",
  "delegation_invalid",
  "delegation_used",
  "delegation_not_consumed",
  "effort_not_offered",
  "external_agent",
  "file_damaged",
  "file_too_new",
  "folder_invalid",
  "folder_link",
  "folder_missing",
  "folder_not_dir",
  "folder_outside_home",
  "folder_unsafe",
  "host_mismatch",
  "human_only",
  "human_only_tick",
  "identity_frozen",
  "no_dialog",
  "no_host",
  "no_lead",
  "no_trust_needed",
  "not_a_crewhub_file",
  "not_desktop",
  "not_a_member",
  "not_mac",
  "not_ready",
  "not_untrusted",
  "not_your_team",
  "open_elsewhere",
  "open_failed",
  "pending_create",
  "plugin_off",
  "plugin_secrets_unavailable",
  "policy_violation",
  "rate_limited",
  "replace_failed",
  "revision_required",
  "running",
  "self_change",
  "send_busy",
  "slow_down",
  "stale",
  "template_archived",
  "ticket_required",
  "too_many_streams",
  "unavailable",
  "roles_unreadable", // CL-853: the roles are on and cannot be read
  "roles_switch_unreadable", // CL-853: whether the project roles are on cannot be read
  "use_trust",
  "view_closed",
] as const satisfies readonly ApiErrorCode[];

type Listed = (typeof USES_SERVER_SENTENCE)[number];
type SentenceKey = keyof typeof agents | keyof typeof deploy | keyof typeof enums | keyof typeof milestones | keyof typeof ticket;
type CodeOf<K> = K extends `error.${infer C}` ? C : never; // distributes over the union of keys
type Sentenced = Extract<ApiErrorCode, CodeOf<SentenceKey>>;

/** Compile-time proof, in both directions. When it breaks, the compiler names the codes that break it. */
type Unanswered = Exclude<ApiErrorCode, Sentenced | Listed>; // a code with neither a sentence nor a place on the list
type Doubled = Extract<Listed, Sentenced>; // a code on the list that has a sentence after all: take it off the list
export const ERROR_CODES_ANSWERED: [Unanswered, Doubled] extends [never, never] ? true : { unanswered: Unanswered; doubled: Doubled } = true;
