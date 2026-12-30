/* The query keys of the shell (the session, the lists every page reads, the desktop cards). The hooks that use them are in the api module of their router. */
export const keys = {
  me: ["me"] as const,
  projects: ["projects"] as const,
  users: ["users"] as const,
  agents: ["agents"] as const,
  sidebar: ["sidebar"] as const,
  tools: ["tools"] as const,
  desktopJobs: ["desktop-jobs"] as const,
  desktopSharing: ["desktop-sharing"] as const,
  desktopCommand: ["desktop-command"] as const,
};

/* The ticket page's keys. Every one starts with ["ticket", ref], so the live event that invalidates ["ticket", ref] (state/events.tsx) refreshes the ticket and what hangs under it. */
export const ticketKeys = {
  all: ["ticket"] as const,
  one: (ref: string) => ["ticket", ref] as const,
  comments: (ref: string) => ["ticket", ref, "comments"] as const,
  history: (ref: string) => ["ticket", ref, "history"] as const,
  progress: (ref: string) => ["ticket", ref, "progress"] as const,
  grill: (ref: string) => ["ticket", ref, "grill"] as const,
  request: (ref: string) => ["ticket", ref, "request"] as const,
  subtasks: (parentKey: string) => ["ticket", parentKey, "subtasks"] as const,
  latestProgress: (ref: string) => ["ticket", ref, "progress", "latest"] as const,
  latestHistory: (ref: string) => ["ticket", ref, "history", "latest"] as const,
  latestComment: (ref: string) => ["ticket", ref, "comments", "latest"] as const,
};

/* The ticket lists' keys (the board's list view, the pickers, the top bar search, the sidebar strips). */
export const ticketListKeys = {
  all: ["tickets"] as const,
  project: (slug: string) => ["tickets", slug] as const,
  list: (slug: string, qs: string) => ["tickets", slug, qs] as const,
  picker: (project: string | null, milestone: string | null, kind: string | null, q: string | null, limit: number) =>
    ["tickets", "picker", project, milestone, kind, q, limit] as const,
  topbarSearch: (kind: string | null, q: string | null) => ["tickets", "topbar-search", kind, q] as const,
  sidebarStrips: (slug: string, status: string) => ["tickets", "sidebar-strips", slug, status] as const,
};

/* The board's keys: one board per project and filter query, so ["board", slug] covers every filter of it. */
export const boardKeys = {
  all: ["board"] as const,
  project: (slug: string) => ["board", slug] as const,
  view: (slug: string, qs: string) => ["board", slug, qs] as const,
};

/* The project keys: all sit under ["projects"], so the event stream and every save refresh them with the shell's list. */
export const projectKeys = {
  all: keys.projects,
  admin: (archived: boolean) => ["projects", "admin", archived] as const,
  adminAll: ["projects", "admin"] as const,
  one: (slug: string) => ["projects", "one", slug] as const,
  start: (slug: string) => ["projects", "start", slug] as const,
  links: (slug: string) => ["projects", "links", slug] as const,
};

/* The agent keys: `GET /api/agents` is ONE entry, ["agents"], whoever asks (each hook keeps its own enabled, staleTime, retry and poll); the inventory of the settings page is another read. */
export const agentKeys = {
  all: keys.agents,
  inventory: ["agents-inventory"] as const,
  profiles: ["agent-profiles"] as const, // CL-605: the role profiles (Settings > Agents > Roles)
  changesAll: ["agent-changes"] as const,
  changes: (agentId: string, limit: number) => ["agent-changes", agentId, limit] as const,
  readerReads: (agentId: string) => ["reader-reads", agentId] as const,
};

/* The first-run setup state (before there is a user). */
export const setupKeys = {
  status: ["setup", "status"] as const,
};

/* The label keys: a project's list (its labels plus the global ones), and the global list. */
export const labelKeys = {
  all: ["labels"] as const,
  project: (slug: string) => ["labels", slug] as const,
  global: ["labels", "@global"] as const,
};

/* The chat keys (the pins, the threads, one thread, the drafts, the agent summaries). */
export const dmKeys = {
  pins: ["bubbles-pins"] as const,
  threads: ["dm-threads"] as const,
  messages: (agent: string) => ["dm-messages", agent] as const,
  messagesAll: ["dm-messages"] as const,
  draft: (person: string, agent: string) => ["dm-draft", person, agent] as const,
  summary: (agent: string) => ["dm-summary", agent] as const,
  summaryAll: ["dm-summary"] as const,
};

/* The milestone keys. The page is opened by key ("CL-M3") and written by id, so the bare ["milestone"] covers both spellings of its key. */
export const milestoneKeys = {
  all: ["milestone"] as const,
  options: (slug: string) => ["milestones", slug, "options"] as const,
  list: (slug: string, archived: boolean) => ["milestones", slug, archived] as const,
  project: (slug: string) => ["milestones", slug] as const,
  progress: (slug: string) => ["milestone-progress", slug] as const,
  one: (ref: string) => ["milestone", ref] as const,
  oneProgress: (ref: string) => ["milestone", ref, "progress"] as const,
  tickets: (ref: string) => ["milestone", ref, "tickets"] as const,
  burnup: (ref: string) => ["milestone", ref, "burnup"] as const,
  handoffs: (id: string) => ["milestone-handoffs", id] as const,
  handoffPreview: (id: string, recipientId: string) => ["milestone", id, "handoff-preview", recipientId] as const,
  handoffTickets: (id: string) => ["milestone", id, "handoff-tickets"] as const,
  lists: ["milestones"] as const,
  progressAll: ["milestone-progress"] as const,
  handoffsAll: ["milestone-handoffs"] as const,
};

/* The release keys (the list of a project, sorted or not; one release) and the archive preview its carrier uses. */
export const releaseKeys = {
  all: ["releases"] as const,
  project: (slug: string) => ["releases", slug] as const,
  sorted: (slug: string, col: string, dir: string) => ["releases", slug, "sorted", col, dir] as const,
  one: (id: string) => ["release", id] as const,
  archivePreview: (slug: string) => ["archive-preview", slug, "release"] as const,
};

/* The report keys. */
export const reportKeys = {
  all: ["reports"] as const,
  oneAll: ["report"] as const,
  commentsAll: ["report-comments"] as const,
  revisionsAll: ["report-revisions"] as const,
  project: (slug: string) => ["reports", slug] as const,
  list: (slug: string, source: string, archived: boolean) => ["reports", slug, source, archived] as const,
  one: (slug: string, number: number) => ["report", slug, number] as const,
  comments: (slug: string, number: number) => ["report-comments", slug, number] as const,
  revisions: (slug: string, number: number) => ["report-revisions", slug, number] as const,
};

/* The archive tab (archived tickets of a project), its preview, the activity feed and the waiting list. */
export const archiveKeys = {
  all: ["archive"] as const,
  list: (slug: string, qs: string) => ["archive", slug, qs] as const,
  project: (slug: string) => ["archive", slug] as const,
  preview: (slug: string) => ["archive-preview", slug] as const,
};
export const activityKeys = {
  all: ["activity"] as const,
  feed: (filters: unknown) => ["activity", "feed", filters] as const,
};
export const waitingKeys = {
  all: ["waiting"] as const,
  context: (key: readonly string[]) => ["waiting", "context", key] as const,
};

/* The rest of the project-side keys: the History, the folders' check, the key check of the new-project form, the lead impact, the feature flags. */
export const projectExtraKeys = {
  keyCheck: (key: string) => ["key-check", key] as const,
  leadImpact: (slug: string, leadId: string) => ["lead-impact", slug, leadId] as const,
  history: (slug: string) => ["project-history", slug] as const,
  historyAll: ["project-history"] as const,
  folders: (slug: string) => ["project-folders", slug] as const,
  foldersAll: ["project-folders"] as const,
};
/* The feature keys: a project's flags are ONE entry per project (`GET /api/projects/{slug}/features`, read through a `select` per screen); a global flag is one entry per flag. */
export const featureKeys = {
  project: (slug: string) => ["features", slug] as const,
  global: (key: string) => ["global-feature", key] as const,
  capacity: ["capacity"] as const,
};
/* CL-849: the project's feature table, `GET /api/projects/{slug}/feature-states` (the catalogue of the four switch systems). */
export const featureStateKeys = {
  all: ["feature-states"] as const,
  project: (slug: string) => ["feature-states", slug] as const,
};
/* CL-853: where the switch of the project roles stands (`GET /api/access/state`). */
export const rolesSwitchKey = ["roles-switch"] as const;
/* What Log and On still need; under the switch, so a change of the switch refreshes it too. */
export const rolesReadyKey = ["roles-switch", "missing"] as const;
/** What the roles would have said, per day: under the switch, so a click there asks it again. */
export const roleCountsKey = ["roles-switch", "counts"] as const;
export const projectRoleKeys = {
  all: ["project-roles"] as const,
  project: (slug: string) => ["project-roles", slug] as const,
  contents: (slug: string) => ["project-roles", slug, "contents"] as const,
};
export const healthKeys = {
  watchdog: ["watchdog"] as const,
  laneWakes: ["health", "lane-wakes"] as const,
  writeJournal: ["health", "write-journal"] as const,
  rolesUnreadable: ["health", "roles-unreadable"] as const,
  databaseFile: ["health", "database-file"] as const,
  diskLow: ["health", "disk-low"] as const,
  noFirstVersion: ["health", "no-first-version"] as const,
};
export const automationKeys = {
  schema: ["automations", "schema"] as const,
  project: (slug: string) => ["automations", slug] as const,
  drafts: (slug: string) => ["automations", slug, "drafts"] as const,
  layout: (slug: string) => ["automations", slug, "layout"] as const,
  recovery: (slug: string) => ["automations", slug, "recovery"] as const,
  typeDrafts: (type: string) => ["automation-drafts", "type", type] as const,
};
export const projectTypeKeys = {
  all: ["project-types"] as const,
  admin: (admin: boolean) => ["project-types", "all", admin] as const,
  skills: ["project-types", "skills"] as const,
  export: (id: string) => ["project-types", "export", id] as const,
};
export const templateKeys = {
  all: ["ticket-templates"] as const,
  list: (archived: boolean) => ["ticket-templates", "list", archived] as const,
  one: (name: string) => ["ticket-templates", "one", name] as const,
  resolved: (slug: string, kind: string) => ["ticket-templates", "resolved", slug, kind] as const,
};
export const repoKeys = {
  all: ["repos"] as const,
  project: (slug: string) => ["repos", slug] as const,
  list: (slug: string, includeRetired: boolean) => ["repos", slug, includeRetired] as const,
};
export const ruleKeys = {
  project: (slug: string) => ["rules", slug] as const,
  ticketAll: ["ticket-rules"] as const,
  ticket: (key: string) => ["ticket-rules", key] as const,
};
export const scheduledKeys = {
  all: ["scheduled"] as const,
  project: (slug: string) => ["scheduled", slug] as const,
  runs: (slug: string, id: string) => ["scheduled", slug, "runs", id] as const,
};
export const threadKeys = {
  all: ["threads"] as const,
  list: (slug: string, closed: boolean) => ["threads", "list", slug, closed] as const,
  search: (slug: string, words: string) => ["threads", "search", slug, words] as const,
  one: (id: string) => ["threads", "one", id] as const,
};
export const miscKeys = {
  principals: ["principals"] as const,
  team: ["team"] as const,
  models: ["models"] as const,
  instanceBrand: ["instance", "brand"] as const,
};

/* The deploy panel's list of a project, the notices' four reads, the desktop's Claude reads and the onboarding state. */
export const deployKeys = {
  all: ["deploys"] as const,
  project: (slug: string) => ["deploys", slug] as const,
  /* CL-947: what a press would put live. Not under "deploys": an event or a poll must not swap the commit under an open window. */
  next: (slug: string) => ["deploy-next", slug] as const,
};
export const noticeKeys = {
  consistency: ["consistency"] as const,
  postman: ["postman"] as const,
  needsLogin: ["needs-login"] as const,
  late: ["deliveries-late"] as const,
};
export const claudeKeys = {
  install: ["claude-install"] as const,
  accounts: ["claude-accounts"] as const,
  trustCard: (agent: string) => ["desktop-trust-card", agent] as const,
};
export const onboardingKey = ["onboarding"] as const;
export const tutorialKey = ["tutorial"] as const;
