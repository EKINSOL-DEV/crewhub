// TypeScript mirror of services/api/src/crewhub_loops/contracts/*. JSON is camelCase.
// The interfaces the contracts give exactly are GENERATED into types.generated.ts (scripts/gen_types_ts.py, which `check.sh` runs with --check;
// scripts/gen_types_ts_config.py names them) and re-exported below. What is still written by hand here is being moved over (CL-592.2); until
// then a change to one of these Python classes is made here by hand, and nothing checks it.
// Requests use optional (`?`) for fields the server defaults; responses always carry every field.

import type {
  AgentRole,
  AutomationLayoutPoint,
  DeployState,
  Kind,
  PendingRequestsResponse,
  PrincipalRef,
  Priority,
  ProjectStartWord,
  RichBody,
  Status,
  SystemCommentBody,
  UserRole,
} from './types.generated'

// The interfaces the contracts give exactly are generated (CL-592.2), and so are the word lists that are a contract Literal of the same name
// (CL-610.2: Status, Priority, Kind, EventType ...; EXPORT_ALIASES in the config); the names keep their place in this module's exports.
export * from './types.generated'

/* `Resolution` = how a Done ticket closed (CL-89): absent/null = done as planned, `rejected` = a person decided not to do it (won't do). */
export const MAX_REASON = 280
export type PrincipalRole = UserRole | AgentRole

export const STATUSES: readonly Status[] = ['backlog', 'planned', 'in_progress', 'review', 'done']
// An agent's name, as the server takes it (ids.PRINCIPAL_ID_RE): the one rule every form and the notifier read.
export const AGENT_NAME = /^[a-z0-9][a-z0-9-]{1,31}$/
// A lead that is switched on: the agents a person can pick, open or start a chat with.
export const isLiveLead = (a: { role: AgentRole; disabled: boolean }): boolean => a.role === "lead" && !a.disabled
export const KINDS: readonly Kind[] = ['task', 'feature', 'bug', 'question', 'grill']
// The display order of the priorities, most urgent first (the one list every filter, menu and form uses).
export const PRIORITIES: readonly Priority[] = ['urgent', 'high', 'normal', 'low']

// A comment body is a rich body or (system comments) a SystemCommentBody; tell them apart with 'system' in body.
export type CommentBody = RichBody | SystemCommentBody

// Every error response body: `ApiErrorCode` (every key of the server's STATUS_BY_CODE) is in types.generated.ts.

/* GET /api/automations/drafts?type= (CL-437): the draft set of a project type, before a project of it exists. */
export interface TypeDraftsResponse {
  type: string | null
  drafts: { name: string; why: string }[]
}

/* GET /api/projects/{slug}/automations/drafts (CL-312 step 7, CL-487): the drafts of the project's type and which of them the project has already. */
export interface ProjectRuleDraftsResponse {
  type: string | null
  /* CL-489: `refused` = why the install would refuse this draft now (the validator's sentence); null = it would be added. */
  drafts: { name: string; why: string; installed: boolean; refused: string | null }[]
}

export interface ProjectStartFrom {
  repo: string // owner/name
  branch?: string | null // null or absent = the repo's default
}

// CL-500: the start row as GET /api/projects/{slug}/start answers it; `ProjectStartWord` (generated: the server's `CloneWord`) is the closed words of a clone's report.
export interface ProjectStartOut {
  owner: string
  repo: string
  branch: string | null
  state: "pending" | "cloned" | "stopped" | "failed"
  word: ProjectStartWord | null
  branchDone: string | null
  head: string | null // 12 hex, only when cloned
  reportedAt: string | null
  rootFolder: string | null // the folder crewhub lead new clones into, as the server states it
  clone: "waiting" | "expired" | null // CL-529: "Clone now" asked and the computer has not answered yet / did not answer in time
}
export interface ProjectStartResponse {
  start: ProjectStartOut | null // null: the project was not made from a repo
}

// CL-115: the review and process rules of a project and the overrides of one ticket.
export type RuleGroup = 'review' | 'tests' | 'gates'
export type RuleValue = boolean | number | string | string[]

export type WatchdogMode = 'off' | 'observe' | 'nudge'

/* CL-373 b: "Required by a rule": a list an automation put on a ticket; only a person ticks a line. */
export interface ChecklistItem {
  id: string
  text: string
  done: boolean
  doneBy: PrincipalRef | null
  doneAt: string | null
}
export interface Checklist {
  id: string
  title: string
  automation: { id: string; name: string }
  createdAt: string
  items: ChecklistItem[]
}

// 409 snapshot_stale detail: the ids that changed and the current totals.
export type SnapshotStaleDetail = { changed: string[]; count: number; olderCount: number }

export type TicketStateFilter = 'stalled' | 'attention' | 'waiting' | 'deploy' | 'blocked'

/** CL-498: the report a report row of the feed is about. */
export interface ActivityReport {
  number: number
  title: string
  summary: string
}

// Agents Management (CL-41 AG2): `GET /api/agents` answers `AgentsDetailResponse`.
export type LaneDriftField = 'kind' | 'model' | 'effort' | 'account' | 'permissionMode'
export type GlobalFeatureKey = 'bubbles' | 'lane_wakes' | 'agent_limit_total' | 'agent_limit_builders' | 'dm_per_hour' | 'gate_slots' | 'light_slots' | 'agent_write_boundary'

export interface ReaderReadOut {
  ts: string
  fingerprint: string
  method: string
  route: string
  project: string | null
  status: number
}

export interface ReaderReadsResponse {
  reads: ReaderReadOut[]
}

/** CL-240: a bound request that waits for the owner's click (`GET /api/delegations/pending`). */
export interface PendingRequest {
  id: string
  messageId: string
  agent: string
  agentName: string
  action: string
  target: string
  expiresAt: string
  text: string
  /** the plain lines of the exact body the request is bound to (a few actions), e.g. the running lead of a project to archive */
  facts?: { name: string; value: string; full?: string | null }[] | null
  /** CL-947: why the server refuses a confirm, so the owner can only decline */
  onlyDecline?: "no_lines" | "unclear" | "changed" | null
  /** CL-958: the short name of the project it is about, "all projects", or none */
  project?: string | null
  /** when the owner wrote the message it is bound to */
  messageAt?: string | null
}

/** CL-949: a request that the owner confirmed and nobody used yet. */
export type ConfirmedRequest = PendingRequestsResponse["confirmed"][number]

/* AG4b: no host execution in these contracts. Rehearsal evidence is the owner's attestation. */
export type CutoverFiles = Record<'agents.tsv' | 'MODELS.md' | 'nameplates.toml', string>;
export type CutoverApproval = {
  id: string; generation: string; by: string; approvedAt: string; expiresAt: string;
  sources: CutoverFiles; checksums: CutoverFiles; diffHash: string; pluginChecksum: string;
}
export type CutoverStatus = { revision: number; authority: 'files' | 'db'; approval: CutoverApproval | null }
export type CutoverDiff = {
  generation: { id: string; authority: 'files' | 'db'; checksums: CutoverFiles; sources: CutoverFiles };
  diff: { equivalent: boolean; problems: unknown[]; semantic: unknown[]; normalised: unknown[]; text: Record<string, { lines: string[]; truncated: boolean }> };
  diffHash: string;
}
export type CutoverApproveRequest = {
  generation: string; diffHash: string; files: CutoverFiles; pluginText: string; revision: number;
  rehearsals: Record<string, { exitCode: 0; apiStopped: true; checksums: CutoverFiles; pluginChecksum: string }>;
}

// Ready for deploy and Deploy requests (CL-128): contracts/deploys.py, contracts/tickets.py
export const OPEN_DEPLOY_STATES: readonly DeployState[] = ['requested', 'running', 'cancelling']

/* GET /api/ticket-templates (CL-293): the named ticket templates. A section's `hint` is placeholder help in the editor and is never stored in a ticket;
   `kinds` are the ticket kinds the template is offered for by default. A project type (CL-294) names a template by `name`. */
export interface TemplateSection {
  id: string
  title: string
  hint: string | null
}
export interface TicketTemplate {
  name: string
  label: string
  kinds: ('task' | 'feature' | 'bug' | 'question' | 'grill')[]
  sections: TemplateSection[]
  /* CL-369 part 2: the stored template (an older server sends none of these). */
  archived?: boolean
  version?: number
  usedBy?: string[]
}
/* GET/POST/PUT/DELETE /api/ticket-templates/{name}: the template with its body (the ticket editor's own envelope), its hints (heading text -> hint) and its revisions. */
export interface TemplateRevision {
  version: number
  actorId: string
  ts: string
}
export interface TemplateFull extends TicketTemplate {
  version: number
  archived: boolean
  usedBy: string[]
  body: { v: 1; profile: 'ticket'; doc: Record<string, unknown> }
  hints: Record<string, string>
  revisions: TemplateRevision[]
}
export interface TemplateResponse {
  template: TemplateFull
}
export interface TemplateWrite {
  label: string
  kinds: TicketTemplate['kinds']
  body: TemplateFull['body']
  hints: Record<string, string>
}
export interface PutTemplateRequest extends TemplateWrite {
  version: number
}

/* CL-312 S1: the Automations tab (tasks/CL-312-S1-api-contract.md). Stored and shown, On/Off per project; nothing runs. `moment` is the server's own derived field. */
export type AutomationMoment = 'created' | 'assigned' | 'planned' | 'in_progress' | 'review' | 'done' | 'archived' | 'release' | 'quiet'
export type AutomationStatus = 'backlog' | 'planned' | 'in_progress' | 'review' | 'done'
export type AutomationWhen =
  | { type: 'created' }
  | { type: 'assigned' }
  | { type: 'moved'; from: AutomationStatus | null; to: 'planned' | 'in_progress' | 'review' | 'done' }
  | { type: 'archived' }
  | { type: 'release_published' }
  | { type: 'quiet'; in: 'planned' | 'in_progress' | 'review'; minutes: number }
export interface AutomationFilters {
  kind?: Kind
  priority?: Priority
  label?: string
  madeBy?: { kind: 'user' | 'agent' } | { id: string }
  template?: string
  /* CL-312 7c, only with when 'assigned': who it was assigned TO (the role is read live) and who assigned it */
  to?: { kind?: 'user' | 'agent'; role?: string }
  by?: { kind: 'user' | 'agent' } | { id: string }
}
export type AutomationAction =
  | { type: 'add_label'; label: string }
  | { type: 'ask'; agent: string; instruction: string; skill?: string }
  | { type: 'send_to'; agent: string }
  | { type: 'ask_person'; person: string; question: string }
  | { type: 'add_checklist'; title?: string; items: string[] }
  | { type: 'write_report'; title: string; summary: string }
export interface AutomationSettings {
  enabled: boolean
  version: number
  updatedBy: string | null
  updatedAt: string | null
}
export interface PutAutomationLayoutRequest {
  nodes: Record<string, AutomationLayoutPoint>
  version: number
}
export interface AutomationSchema {
  version: number
  moments: AutomationMoment[]
  statuses: AutomationStatus[]
  kinds: Kind[]
  priorities: Priority[]
  whenTypes: { id: 'created' | 'assigned' | 'moved' | 'archived' | 'release_published' | 'quiet'; moment: AutomationMoment | null }[]
  movedTo: ('planned' | 'in_progress' | 'review' | 'done')[]
  actionTypes: { id: 'add_label' | 'ask' | 'send_to' | 'ask_person' | 'add_checklist' | 'write_report'; fields: { name: string; type: string; required: boolean; max?: number; min?: number; lineMax?: number }[] }[]
  limits: { nameMax: number; labelMax: number; instructionMax: number; actionsMax: number; sendToMax: number; askPersonMax?: number; checklistItemsMax?: number; checklistLineMax?: number; checklistTitleMax?: number; reportTitleMax?: number; reportSummaryMax?: number; automationsPerProject: number }
  agentTokens: string[]
  agentRoles?: string[]
  filters?: string[]
  neverDo: string[]
}
export interface PutAutomationSettingsRequest {
  enabled: boolean
  version: number
}
/* PUT {id} is a FULL replace: the body of a POST plus the version that was read. */
export interface PutAutomationRequest {
  name: string
  when: AutomationWhen
  filters: AutomationFilters
  actions: AutomationAction[]
  stopAfter: boolean
  state: 'draft' | 'on' | 'off'
  position: number
  version: number
}
/* S5: open and decline take the version that was read (CAS). */
export interface ProposalDecisionRequest {
  version: number
}

/* CL-312 S3: validate (S1) and the preview (S2, contract section 13). Both are POSTs that write nothing; `ok: false` carries the errors. */
export interface AutomationErrorItem {
  path: string
  code: string
  message: string
}
export interface AutomationBody {
  name?: string
  when: AutomationWhen
  filters?: AutomationFilters
  actions: AutomationAction[]
  stopAfter?: boolean
  state?: 'draft' | 'on' | 'off'
}
export interface ValidateAutomationRequest {
  automation: Record<string, unknown>
  id?: string
}
export interface ValidateAutomationResponse {
  ok: boolean
  automation: AutomationBody | null
  errors: AutomationErrorItem[]
}
export interface PreviewAction {
  type: 'add_label' | 'ask' | 'send_to' | 'ask_person'
  label?: string
  agent?: string
  skill?: string
  verdict: 'would' | 'skipped'
  reason: string | null
  text: string
}
export interface PreviewEntry {
  ticket: { key: string; title: string; status: AutomationStatus; kind: Kind; priority: Priority }
  event: { type: 'created' | 'assigned' | 'moved' | 'archived' | 'release_published'; seq: number; ts: string; from: AutomationStatus | null; to: AutomationStatus | null; assignee?: { old: string | null; new: string | null } | null }
  result: 'would_act' | 'not_touched' | 'stopped'
  reason: string | null
  actions: PreviewAction[]
  others: { id: string; name: string; acts: boolean; sends: boolean }[]
}
export interface PreviewOut {
  ok: boolean
  errors: AutomationErrorItem[]
  automation: AutomationBody | null
  projectEnabled: boolean
  window: { events: number; limit: number; scanned?: number; scanCap?: number; cut?: boolean }
  entries: PreviewEntry[]
  counts: { wouldAct: number; notTouched: number; stopped: number }
}
export interface CreateAutomationRequest {
  name: string
  when: AutomationWhen
  filters: AutomationFilters
  actions: AutomationAction[]
  stopAfter: boolean
  state: 'draft' | 'on' | 'off'
}

/* `PostmanState` (CL-416), GET /api/postman: ONE fixed word for every page (no name, pane, host or path). `unknown` = no watcher has reported yet: nothing is said. */

/* CL-497 S6: scheduled tasks of a project (`/api/projects/{slug}/scheduled-tasks`). The schedule is the server's closed form. */
export type ScheduleDay = 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat' | 'sun'
export type ScheduleSpec =
  | { kind: 'every_minutes'; n: number }
  | { kind: 'every_hours'; n: number }
  | { kind: 'daily'; at: string }
  | { kind: 'weekdays'; at: string }
  | { kind: 'weekly'; day: ScheduleDay; at: string }
export type ScheduledProduce = 'ticket' | 'report' | 'chat'
export interface ScheduledTaskCounts {
  hourRuns: number
  hourSkips: number
  dayRuns: number
  daySkips: number
}
export interface ScheduledTaskBody {
  name: string
  state: 'draft' | 'on' | 'off'
  agent: string
  instruction: string
  skill?: string | null
  schedule: ScheduleSpec
  mayProduce: ScheduledProduce[]
}
export interface ScheduledRunOutput {
  kind: 'ticket' | 'report' | 'chat'
  id: string
  key: string | number | null
}
export interface ScheduledRunOut {
  id: string
  taskId: string
  dueAt: string
  state: 'pending' | 'running' | 'done' | 'nothing' | 'failed' | 'skipped' | 'timed_out'
  reason: string | null
  note: string | null
  startedAt: string | null
  finishedAt: string | null
  summary: string | null
  tickets: number
  reports: number
  chats: number
  outputs: ScheduledRunOutput[]
}
export interface ScheduledRunsResponse {
  runs: ScheduledRunOut[]
}
