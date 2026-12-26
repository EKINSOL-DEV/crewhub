# Read model: load a snapshot, then follow the stream

A client builds its picture of crewhub-loops in two steps: load a complete snapshot with `GET` calls, then
follow `GET /api/events/stream` (see `events.md`) and refetch what an event says has changed. The API is
JSON over HTTP; the CLI does not cover reading (see `cli.md`), so a snapshot is an HTTP job.
The app disables OpenAPI (`openapi_url=None`). Use the tables below to find each route and its response model.

Conventions, all verified by reading the routers:

- Every field name on the wire is camelCase. Timestamps are ISO 8601 strings in UTC.
- Errors are `{"error": {"code": "…", "message": "…", "detail": …}}` with an HTTP status. Codes you will meet
  on reads: `unauthenticated` 401, `invalid_api_key` 401, `forbidden` 403, `not_found` 404,
  `validation_error` 400, `feature_off` 409 (see "Feature flags").
- Pages: `limit` and `cursor` query parameters; the response has an opaque `nextCursor`, `null` on the last page.
  Pass it back unchanged. `limit` maximums differ per route (tickets 200, comments 100, activity 100).
- A `GET` is a read of committed state. Exceptions: `GET /api/deliveries`, `GET /api/deliveries/dm-due` and `GET /api/deliveries/lane-due` first settle expired delivery
  leases, which can write `delivery.updated` events, and `GET /api/agent-actions` can write
  `agent_action.ambiguous` and `agent-action.updated` for an expired action.

## Who may call what

The **Agent key** column is what a plain agent key (role `lead`) gets; a `probe` key reads only its own few routes since CL-295
(`auth/probe.py`), and the read-only credential for a client is the **viewer key** (`identity-and-access.md`, "The viewer key": an exact table
of GET routes, every other route 403). Nothing in the list
is scoped to a project: any key that may read a route reads it for **every** project. `no` means 403.
`router` means the agent role `router` (the postman lane) or an operator (a human admin, or the agents of the coordinator and
the lead).

## Endpoints

| Endpoint | Query | Response | Agent key | What it is |
|---|---|---|---|---|
| `GET /api/auth/me` | none | dict | yes | The caller: `{principal: {id, kind, displayName, role, theme, themeDefault}}`. |
| `GET /api/health` | none | dict | yes | `{ok, version, checks: {db, uploads, socket, tcp, laneWatch}, principal, watchdog}`. Public. `laneWatch` is information (`state` ok/stale/overflow/off, `ageS`, counts), never a probe: the container check ignores it. Its `compactedRows` is a lower bound (a crash or out-of-order delivery may undercount); the exact count is the watcher's journal. |
| `GET /api/projects` | `includeArchived` | `ProjectsResponse` | yes | Every project with counts per status, lead, colour, icon, repo count. Ordered as the sidebar. |
| `GET /api/projects/by-root` | `folder` (absolute, plain names), `real` (optional, the same folder resolved on the computer) | `ByRootResponse` | no | CL-528. The owner's terminal login ONLY (a person's session, an agent key, a reader, viewer or host key: `403 owner_only`). Which project has that folder as its stored root: ONE match `{slug, startState}` (`startState` null when the project was not made from a repo) or `{match: null}`; never a list, no path echoed. Either value is compared as an exact string with the stored root (the server reads no folder). Two live projects with that root: `409 ambiguous_root`. |
| `GET /api/projects/{slug}` | none | `ProjectResponse` | yes | One project. |
| `GET /api/projects/{slug}/features` | none | `FeaturesResponse` | yes | The per-project feature flags (`releases`, `milestones`, `watchdog_nudge`). |
| `GET /api/projects/{slug}/rules` | none | `RulesResponse` | yes | The project's review and process rules (CL-115): key, group, type, default, value, revision. Read-only for an agent: only people write them. |
| `GET /api/tickets/{ref}/rules` | none | `TicketRulesResponse` | yes | The rules to follow for one ticket: `effective` (the flat map), each rule's `source` (`default`, `project`, `ticket`), the ticket's overrides and `rulesHash`. |
| `GET /api/projects/{slug}/labels` | none | `LabelsResponse` | yes | Labels of the project (and the global ones). |
| `GET /api/labels` | `scope` | `LabelsResponse` | yes | The global labels (`scope=global`, the only value and the default). |
| `GET /api/projects/{slug}/repos` | `includeRetired` | `ReposResponse` | yes | The repositories of the project and which one is the release target. |
| `GET /api/links/types` | none | `LinkTypesResponse` | yes | The link types a ticket can carry. |
| `GET /api/tickets` | `project`, `limit`, `cursor`, `status`, `assignee`, `label`, `priority`, `kind`, `waitingOn`, `state`, `milestone`, `subtasks`, `parent`, `resolution`, `pluginStatus`, `q`, `closedSince`, `updatedSince` | `TicketsResponse` | yes | Ticket summaries, most recently updated first, 50 per page (max 200). `assignee=me` and `waitingOn=me` mean the caller. `state` filters on watchdog state. `resolution` is `rejected` and/or `none` (done as planned; any of). `pluginStatus` is a plugin's word on the status (`demo:parts`; any of). Archived tickets are left out. Subtasks (a ticket with a `parentKey`, key `CL-111.2`) are left out unless `subtasks=include` (with the tickets) or `subtasks=only`; `parent=<key or id>` lists the subtasks of one ticket. |
| `GET /api/tickets/lookup` | `keys` | `TicketLookupResponse` | yes | The title and state behind ticket keys (a comma list of at most 1150 characters: fifty maximal keys), for the link and card of a key in a text. The first 50 distinct valid keys are answered and the rest left out (never an error). EXACTLY these fields per ticket: `key`, `title`, `status`, `resolution` (rejected or null), `priority`, `archived`: never a body, comments, links, a person or a project. A key that does not exist, is not a key or cannot be read is absent, so a caller cannot tell the two apart. A read: it changes nothing and refreshes nothing. |
| `GET /api/tickets/{ref}` | none | `TicketResponse` | yes | One ticket: body (rich and Markdown), links, attachments, relations, stall detail. `ref` is the key (`CL-85`) or the id (`tk_…`). A ticket, a comment or a history line with text from outside needs a header, or the answer is 409 `client_too_old`: "Text from outside" in `../external-bot.md`. |
| `GET /api/tickets/{ref}/grill` | | `GrillResponse` | yes | CL-245: the questions of a `grill` ticket in order, each with its answer (a reply comment) and whether it was sent. |
| `GET /api/tickets/{ref}/comments` | `limit`, `cursor` | `CommentsResponse` | yes | Comments, oldest first (50, max 100). |
| `GET /api/tickets/{ref}/history` | `limit`, `cursor` | `HistoryResponse` | yes | Field changes of the ticket. The `displayName` of an agent is the one it had at that moment, or its `id` when that is not known; `now` is its id of today when it was given another one. |
| `GET /api/tickets/{ref}/progress` | `limit`, `cursor` | `ProgressResponse` | yes | The `ticket.progress` lines of the ticket (see `agents-and-states.md`). |
| `GET /api/board/{slug}` | `status`, `assignee`, `label`, `priority`, `kind`, `waitingOn`, `state`, `milestone`, `subtasks`, `resolution`, `pluginStatus`, `q`, `closedSince`, `updatedSince` | `BoardResponse` | yes | The five columns of a project, each with its tickets in board order. Not paged; the filters are those of `GET /api/tickets`. The Done column holds the last 30 days unless `closedSince` says otherwise. |
| `GET /api/activity` | `limit`, `cursor`, `project`, `types`, `actorKind`, `excludeSystem` | `ActivityFeed` | yes | A readable feed of what happened, for people. Prefer events for machines. |
| `GET /api/projects/{slug}/milestones` | `state`, `archived`, `limit`, `cursor` | `MilestonesResponse` | yes | Milestones of a project. 409 `feature_off` unless the project has `milestones` on. |
| `GET /api/projects/{slug}/milestones/progress` | `archived` | `MilestonesProgressResponse` | yes | Counts per milestone. Same flag. |
| `GET /api/milestones/{ref}` | none | `MilestoneResponse` | yes | One milestone; `ref` is `ms_…` or the key (`CL-M3`). |
| `GET /api/milestones/{ref}/tickets` | `status`, `limit`, `cursor` | `TicketsResponse` | yes | Member tickets. |
| `GET /api/milestones/{ref}/progress` | none | `MilestoneProgressResponse` | yes | Done versus total. |
| `GET /api/milestones/{ref}/burnup` | `from` | `BurnupResponse` | yes | Daily series. |
| `GET /api/milestones/{ref}/handoffs` | `limit`, `cursor` | `HandoffsResponse` | yes | Hand-offs of the milestone's tickets to a lane. |
| `GET /api/projects/{slug}/releases` | `state`, `limit`, `cursor` | `ReleasesResponse` | yes | Releases of a project (409 `feature_off` unless `releases` is on). |
| `GET /api/releases/{release_id}` | none | `ReleaseResponse` | yes | One release with its tickets and notes. |
| `GET /api/deploys` | `project`, `open`, `limit` | `DeployList` | yes | Deploy requests, newest first (CL-128): the pinned sha, the tickets that go out, the operator's report. `open=true`: requested or running only. |
| `GET /api/deploys/{ident}` | none | `DeployResponse` | yes | One deploy request. |
| `GET /api/agents` | none | dict | yes | `{agents: [{id, displayName, role, herdrSession, disabled, lastSeenAt, keys}], lanesAuthority}` (`files` until the agents cutover, then `db`; a new agent can be added only with `db`): every agent principal; `keys` is null unless the caller is a human admin. Each agent also carries `isCrewhubLead`, `isCoordinator`, `isOperator`, `isLauncher`, `isBuilderReader`, `successorId`, `projects`, `lane`, `rights` and `revision`. |
| `GET /api/principals` | none | dict | yes | `{principals: [{id, kind, displayName}]}`: every **enabled** person and agent; `system` and disabled principals are not listed, so an actor id in an old event may not resolve. The only list of people a non-admin can read. |
| `GET /api/team` | none | `TeamSnapshot` | yes | The last snapshot the probe uploaded: sessions, lanes, workers, status. See `team-and-projects.md`. |
| `GET /api/agents/me/can` | none | `AgentCanResponse` | no | What the caller can do in each of its own projects now. About Threads only, for now: tickets and comments are not in it. Agents only. |
| `GET /api/agents/me/queue` | none | `QueueResponse` | yes | The caller's own open deliveries and tickets. Agents only. |
| `GET /api/deliveries` | `state`, `due`, `limit`, `reason`, `newest` | `DeliveriesResponse` | router | Deliveries (messages for lead lanes), oldest first; `newest=1`: newest first. A plain agent key gets 403. |
| `GET /api/deliveries/{delivery_id}` | none | `DeliveryOut` | router | One delivery. |
| `GET /api/dm/threads` | none | `DmThreadsResponse` | yes | The chat threads the caller takes part in. An agent sees its own thread only. 409 `feature_off` while the global flag `bubbles` is off. |
| `GET /api/dm/threads/{agent}/messages` | `before`, `limit` | `DmMessagesResponse` | yes | Messages of one thread; 403 for someone who is not in it. |
| `GET /api/dm/messages/{message_id}` | none | `DmMessageResponse` | yes | One message; same participant rule. |
| `GET /api/watchdog` | none | `WatchdogResponse` | yes | The watchdog's health and every open stall or attention state. Admins and agents only; a member gets 403. |
| `GET /api/events` | `after`, `limit`, `project`, `types`, `for`, `notify` | dict | yes | The event list; see `events.md`. |

**Subtasks (CL-111).** A subtask is a ticket with a parent: key `CL-111.2` (the parent's key and a counter), `parentKey` on its summary and
detail, `subtasks: {total, done}` on a parent that has some. The ticket lists and the board leave subtasks out unless `subtasks=include`
or `only`; `parent=<key or id>` on `GET /api/tickets` lists the subtasks of one ticket, whatever `subtasks` says. A subtask is created with
`POST /api/tickets` (a write: see the CLI `crewhub ticket subtask add`, `docs/agents.md`) by sending `parent` (a ticket key or id) with the
parent's `project`; it is a ticket in every other respect (comments, links, deliveries, events, `GET /api/tickets/CL-111.2`), one level deep,
and the parent can only be Done once every subtask is Done or rejected (409 `subtasks_open`). Both fields are optional in the read model: a
server without subtasks sends neither.


The per-feature 409s are real answers, not errors in your client: `GET /api/projects/{slug}/features` and
`GET /api/features/global/{key}` tell you which flags are on before you ask.

### Endpoints not covered here

These routes serve other purposes or require different access.

| Endpoint | Why it is not part of the read model |
|---|---|
| `/api/events/stream` | The stream, in `events.md`. |
| `/api/onboarding` | Admin only: the first-start onboarding steps with their live facts (the wizard's state). |
| `/api/tutorial` | Admin only: the onboarding tutorial's run and checklist (a sample project that reaches no agent). |
| `/api/setup/status` | Public first-start setup: `needsSetup`, `leadChosen` and, only while there is no account at all, `earlierCopy`: the day of the newest copy from before this database, or `null`. |
| `/api/instance/brand` | Public (the login page shows it before sign-in): the instance's `{subtitle, markColour}` and nothing else (CL-582). `PUT` is the owner's own session only. |
| `/api/users` | Admin only (people with their roles). Use `/api/principals`. |
| `/api/projects/key-check` | Admin only, used by the project form. |
| `/api/projects/{slug}/lead-impact` | Admin only, used by the project form. |
| `/api/projects/{slug}/history` | Admin only audit of project settings. |
| `/api/projects/{slug}/archive` | The archive list; a live view does not need it. |
| `/api/projects/{slug}/archive-preview` | Form helper for archiving. |
| `/api/whats-new` | People only (a release feed for the UI). |
| `/api/activity/context` | People only. Each item may carry `question` (CL-142): the one clean line (at most 200 characters) that the ticket asks the CALLER, from a question card or an `@person VRAAG\|QUESTION\|Q:` comment line, with who asked and when. It is only sent for an open ticket that waits on the caller. |
| `/api/me/waiting` | People only. |
| `/api/me/notifications` | People only (personal preferences). |
| `/api/me/sidebar` | People only (personal preferences). |
| `/api/me/panels`, `/api/me/panels/{panel}` | People only (personal preferences: the folded cards of the ticket page). An agent, a reader key and a viewer key are refused `403`. |
| `/api/me/bubbles` | Admin only, chat bubbles of a person. |
| `/api/notifications` | Router lane only. |
| `/api/deliveries/dm-due` | Router lane only. |
| `/api/deliveries/late` | Operators only: per agent how much has been due for longer than 30 minutes, since when, when a ticket notice last reached it, what is in its way and why; apart from that what stands still on purpose, whether the coordinator was told, and since when the service that delivers has not asked for work, once that is 15 minutes (`{late: [{agent, count, since, delivered, inTheWay, why}], apart: [{agent, count, since, why}], coordinator, watcherSilentSince}`). |
| `/api/lane-watch/state` | Operators and leads (a lead: its own workers and itself); the lane-watch probe: its own host. No screen text. |
| `/api/lane-watch/alerts` | Operators and leads (a lead: its own alerts). Newest first, with evidence, decision and delivery. |
| `/api/lane-watch/alerts/{ident}` | The same, one alert by `lv_…` id or by the number of `[lv N]`; another lead's is `404`. |
| `/api/deliveries/lane-due` | Router lane only: one boolean, true while a lane wake is due and its lead is idle. |
| `/api/agents/{name}/summary` | Admin only. |
| `/api/models` | Any signed-in principal: the `models` array of the bundled `config/models.json` (`kind`, `model`, `label`, `efforts`; a help for choosing, never a whitelist; nothing else of the file). A missing or unreadable file is an empty list. |
| `/api/tools` | Admin only (v2, CL-768): this machine (`machine`: its latest report, tools and key fingerprints, no label; `null` before it is enrolled) and `others`, only a count of the other recorded hosts. |
| `/api/projects/{slug}/folders` | Human admins and admin-scope lead agents. Each folder of the project (root, then extras) and where the machine's check stands: `ok`, `problem` (one of six words) or `unchecked` (never checked, or made before the folders last changed). The time of the check; nothing of the host. |
| `/api/hosts/{host_id}/folders` | A host key, its own host only (`403` for anything else; a key of another computer recorded earlier is `403 host_not_local`, the `deploy-folders` host excepted until slice 6): the folders of every active project when this host is the folders host (the `deploy-folders` host with a live key, else the local host; the other of the two gets none), `{folders: [{project, projectRevision, role, path}], truncated}`. See `docs/hosts.md`. |
| `/api/agent-actions/launchable` | The launcher agent only (an enabled router or probe the owner flagged `is_launcher`; anyone else `403`). The confirmed, unclaimed lane creates the machine may start now, newest first, at most five: `{launchable: [{actionId, laneId}]}`, ids only. |
| `/api/capacity` | Admins and the operator agents (the coordinator, the lead); anyone else `403`. The server's thread count, the suggested agent limits (one agent per four threads), the limits, and the live count per project. Read only. |
| `/api/limits` | Any signed-in caller (a host key is `403`). What a lead checks before it starts a builder: `{buildersPerLead, youRun, simultaneousAgents: {limit, live}}`, `null` = no limit; `youRun` is the live builders crewhub knows for the caller (null when it leads no project). Nothing about other projects or the machine. Read only. |
| `/api/hosts/{host_id}/settings` | A host key, its own host only: `{gateSlots, lightSlots}` (1 to 9, or `null` = not managed). The machine pulls them and writes the gate guard's `target`; the server never writes a host file. See `docs/hosts.md`. |
| `/api/lane-creates` | Human admins and the operator agents (the coordinator, the lead); a member or any other agent is `403`. Where each lane create stands (the New project wizard's "new agent"): the action's state, the last announced step, a failure code, an advisory `residue` of a failed or ambiguous create (closed enums: what the executor reported it made, how sure the record is, the cause, its own word on a failed identity check; never proof of what is on the machine now), the lane's revision and times, newest first, paged by `cursor` (`nextCursor`, as the other lists; `open=true` leaves out the verified ones, `limit` 1 to 100). Never a plan, a path, a key or a digest. |
| `/api/lane-creates/{action_id}` | The same, one create; `404` for any action that is not a lane create. |
| `/api/lanes` | Administration of agents: the lane inventory with desired and observed settings. Admins; the crewhub lead's admin key reads it without cwd, env and resume ids. |
| `/api/agent-profiles` | Administration of agents (admins; the crewhub lead's admin key). |
| `/api/policy-overrides` | Administration of agents. |
| `/api/claude-accounts` | Administration of agents. |
| `/api/agent-rights` | Administration of agents. |
| `/api/agent-actions` | Administration of agents. |
| `/api/agent-actions/{ident}/plan` | Administration of agents. |
| `/api/agent-actions/{ident}/recovery` | Administration of agents. |
| `/api/lanes/{ident}/cross-kind-acceptance` | Administration of agents. |
| `/api/features/global/{key}` | Installation flags. |
| `/api/agents/export` | Operator tooling. |
| `/api/agents/export/diff` | Operator tooling. |
| `/api/agents/cutover` | Operator tooling. |
| `/api/agents/cutover/diff` | Operator tooling. |
| `/api/attachments/{attachment_id}/raw` | A file download, not JSON. |
| `/api/skills/{name}` | A skill bundle download for lanes. |

## Feature flags

Three things change what a read answers. A client must treat `409 feature_off` as "this part of the world is
not switched on here", never as a failure.

- Per project (`GET /api/projects/{slug}/features`): `releases`, `milestones`, `watchdog_nudge`, `deploy` (all default off) and
  `agent_limit` (type `int`, 0 to 256, default `null` = no limit: the most agents live at once in the project).
- Global (`bubbles` only): default off, and it reads as off while the installation owner is not an enabled admin.
  `bubbles` gates the chat endpoints. `agent_limit_builders` (type `int`, 1 to 64, default 16, `null` = no limit) is how many builders one lead may run at once; leads read it with `crewhub agents limits`. `gate_slots` and `light_slots` (type `int`, 1 to 9, default `null` = not managed) are the slots of the machine's heavy-gate and light-check semaphores; the host applies them. `agent_limit_total` (type `int`, default `null` = no limit) is the same limit
  for the whole installation; a start the server would put over either limit answers 409 `agent_limit`. Lanes
  without an observation count as live. The earlier transition switches (`agents_admin`, `cross_kind_switch`,
  `auto_activate_model_rules`) are gone: Agents management is always on and needs a usable owner (409
  `owner_unavailable` otherwise).

## Loading a snapshot

1. Read the tail of the event log and keep it as your cursor (`events.md`, "How to resume").
2. `GET /api/projects` (`includeArchived=true` is for human admins and viewer keys: any other agent key gets 403; an archived project is readable one by one through `GET /api/projects/{slug}`). This gives the buildings.
3. For each project `GET /api/board/{slug}`: all open tickets in five columns, with assignee, `agentWorking`,
   `stall`, `waitingOnHuman`, `blocked`, milestone and labels on each card. Use `GET /api/tickets?project=…`
   with `limit` and `cursor` instead when you want pages or a filter such as `updatedSince`.
4. `GET /api/principals` and `GET /api/agents` for the people and the agents, `GET /api/team` for what the
   lanes are doing right now, `GET /api/watchdog` for open stalls.
5. Milestones and releases per project when their flag is on.
6. Comments, history and progress per ticket only when a view opens that ticket: they are not in the board.
7. Open the stream with `after=<cursor>`. On an event, refetch the smallest object it names: a `ticket.*`
   or `comment.*` event names a ticket (refetch `GET /api/tickets/{ref}`), `project.*` a project,
   `team.updated` the team snapshot (and also refetch it on a timer: an old snapshot never announces itself, see `team-and-projects.md`), `ticket.stalled` and `ticket.resumed` the watchdog.

**Not available:** a single "everything" snapshot call; the tail of the event log as a value (use the recipe in
`events.md`); a project-scoped event stream key. **Not available:** server-side push of the team snapshot;
`team.updated` is a signal, refetch `GET /api/team`.

## Deliveries, DMs and the watchdog for a viewer

- **Deliveries** are the messages that wake a lead lane (`new_ticket`, `assigned`, `comment`, …). A plain key
  cannot list them. A viewer learns that a delivery exists from `delivery.created` events (recipient and reason in
  the payload), and its state from `delivery.updated`.
- **DMs** are chat between a person and one agent. They are visible only to that agent and to human admins,
  also in events. A viewer key sees neither.
- **Watchdog**: `GET /api/watchdog` answers health plus one item per open stall or attention state.

## Schemas

The blocks below summarize the response models. `?` marks an optional key with a default, and `null` means the value can be null.
The table above describes the `dict` endpoints.

<!-- schemas:start -->

#### `ProjectsResponse`

```
projects: [ProjectOut]
orderRevision?: integer
linkTypesVersion?: string
```

#### `ProjectOut`

```
id: string
slug: string
key: string
name: string
lead: PrincipalRef
herdrSession?: string | null
counts: {"backlog" | "planned" | "in_progress" | "review" | "done": integer}
assigneeCounts?: {string: integer}
releaseScheme?: "date" | "semver" | null
releaseRepo?: string | null
appNote?: "none" | "crewhub" | "own"
rootFolder?: string | null
extraFolders?: [string]
revision?: integer
color?: "coral" | "tangerine" | "circle" | "mist" | "ink" | null
icon?: "home" | "inbox" | "bot" | "spark" | "users" | "star" | "folder" | null
description?: string
archivedAt?: string | null
archivedBy?: PrincipalRef | null
effectiveRoute: EffectiveRoute
repoCount?: integer
ticketTotal?: integer
keyLocked?: boolean
```

#### `PrincipalRef`

```
id: string
kind: "user" | "agent" | "system"
displayName: string
```

#### `EffectiveRoute`

```
agent: string
session?: string | null
source?: "agent" | "project" | null
```

#### `ProjectResponse`

```
project: ProjectOut
lead?: NewLeadOut | null
```

#### `NewLeadOut`

```
agentId: string
laneId: string
actionId: string
state: string
```

#### `FeaturesResponse`

```
features: [FeatureOut]
```

#### `FeatureOut`

```
key: string
label: string
type: "bool" | "enum" | "int"
value: JsonValue
default: JsonValue
options?: [string] | null
minimum?: integer | null
maximum?: integer | null
revision: integer
updatedAt?: string | null
updatedBy?: string | null
```

#### `RulesResponse`

```
rules: [RuleOut]
```

#### `RuleOut`

```
key: string
group: "review" | "tests" | "gates"
label: string
type: "bool" | "enum" | "int" | "set" | "str"
options?: [string] | null
minimum?: integer | null
maximum?: integer | null
default: JsonValue
value: JsonValue
revision: integer
updatedAt?: string | null
updatedBy?: string | null
```

#### `TicketRulesResponse`

```
ticket: string
project: string
effective: {string: JsonValue}
rules: [TicketRuleOut]
overridden: boolean
overrides: {string: JsonValue}
overriddenBy?: string | null
overriddenAt?: string | null
revision: integer
rulesHash: string
```

#### `TicketRuleOut`

```
key: string
group: "review" | "tests" | "gates"
label: string
value: JsonValue
source: "default" | "project" | "ticket"
projectValue: JsonValue
ticketValue?: JsonValue
```

#### `LabelsResponse`

```
labels: [LabelOut]
```

#### `LabelOut`

```
id: string
projectId?: string | null
name: string
color: "coral" | "tangerine" | "circle" | "mist" | "ink"
revision?: integer
usage?: integer | null
```

#### `ReposResponse`

```
repos: [RepoOut]
projectRevision: integer
```

#### `RepoOut`

```
id: string
owner: string
name: string
fullName: string
url: string
defaultBranch: string
releaseScheme?: "date" | "semver" | null
versioned: boolean
isReleaseTarget: boolean
position: integer
retiredAt?: string | null
revision: integer
```

#### `LinkTypesResponse`

```
types: [LinkTypeOut]
version: string
```

#### `LinkTypeOut`

```
id: string
label: string
icon: string
pattern: string
flags: string
chip: string
priority: integer
```

#### `TicketsResponse`

```
nextCursor?: string | null
tickets: [TicketSummary]
```

#### `TicketSummary`

```
id: string
key: string
title: string
kind: "task" | "feature" | "bug" | "question"
status: "backlog" | "planned" | "in_progress" | "review" | "done"
pluginStatus?: { id: string, title: string, color: "coral" | "tangerine" | "circle" | "mist" | "ink" } | null
resolution?: "rejected" | null
resolutionReason?: string | null
priority: "urgent" | "high" | "normal" | "low"
position: number
version: integer
assignee?: PrincipalRef | null
waitingOn?: PrincipalRef | null
labels?: [LabelOut]
commentCount?: integer
attachmentCount?: integer
agentWorking?: boolean
stall?: StallSummary | null
waitingOnHuman?: boolean
milestone?: MilestoneRef | null
held?: boolean
blocked?: boolean
hasRuleOverrides?: boolean
parked?: ParkOut | null
parentKey?: string | null
subtasks?: SubtaskCounts | null
updatedAt: string
statusChangedAt: string
project: ProjectRef
createdAt: string
closedAt?: string | null
links?: [LinkChip]
```

#### `StallSummary`

```
state: "stalled" | "attention"
quietSince: string
nudges?: integer
```

#### `MilestoneRef`

```
id: string
key: string
number: integer
title: string
state: "planned" | "active" | "done" | "cancelled"
```

#### `ParkOut`

```
until: string
reason: string
by?: PrincipalRef | null
at: string
active: boolean
keptFor?: PrincipalRef | null
keptAt?: string | null
```

#### `SubtaskCounts`

```
total: integer
done: integer
```

#### `ProjectRef`

```
slug: string
key: string
```

#### `LinkChip`

```
type: string
ref: string
title?: string | null
status?: string | null
```

#### `TicketLookupResponse`

```
tickets: [TicketLookupItem]
```

#### `TicketLookupItem`

```
key: string
title: string
status: "backlog" | "planned" | "in_progress" | "review" | "done"
resolution?: "rejected" | null
priority: "urgent" | "high" | "normal" | "low"
archived?: boolean
```

#### `TicketResponse`

```
ticket: Ticket
```

#### `Ticket`

```
id: string
key: string
title: string
kind: "task" | "feature" | "bug" | "question"
status: "backlog" | "planned" | "in_progress" | "review" | "done"
pluginStatus?: { id: string, title: string, color: "coral" | "tangerine" | "circle" | "mist" | "ink" } | null
resolution?: "rejected" | null
resolutionReason?: string | null
priority: "urgent" | "high" | "normal" | "low"
position: number
version: integer
assignee?: PrincipalRef | null
waitingOn?: PrincipalRef | null
labels?: [LabelOut]
commentCount?: integer
attachmentCount?: integer
agentWorking?: boolean
stall?: StallSummary | null
waitingOnHuman?: boolean
milestone?: MilestoneRef | null
held?: boolean
blocked?: boolean
hasRuleOverrides?: boolean
parked?: ParkOut | null
parentKey?: string | null
subtasks?: SubtaskCounts | null
updatedAt: string
statusChangedAt: string
project: ProjectRef
createdAt: string
closedAt?: string | null
archivedAt?: string | null
readyForDeploy?: boolean
release?: ReleaseRef | null
stallDetail?: StallDetail | null
blockedBy?: [RelationRef]
blocking?: [RelationRef]
links?: [LinkOut]
body?: RichBody | null
bodyMarkdown?: string | null
attachments?: [AttachmentOut]
createdBy: PrincipalRef
seedId?: string | null
ruleOverrides?: RuleOverrides | null
```

#### `ReleaseRef`

```
id: string
number: integer
version?: string | null
title: string
state: "draft" | "published"
deletedAt?: string | null
```

#### `StallDetail`

```
state: "stalled" | "attention"
quietSince: string
detectedAt: string
quietMinutes: integer
nudges?: integer
lastNudgeAt?: string | null
deliveryRecipientId?: string | null
escalatedAt?: string | null
escalationOutcome?: "pending" | "sent" | "uncertain" | null
```

#### `RelationRef`

```
id: string
key: string
title: string
status: "backlog" | "planned" | "in_progress" | "review" | "done"
active: boolean
rejected?: boolean
```

#### `LinkOut`

```
id: string
ticketId: string
type: string
ref: string
url: string
title?: string | null
status?: string | null
fetchedAt?: string | null
fetchError?: string | null
addedBy: PrincipalRef
createdAt: string
```

#### `RichBody`

```
v?: "1"
profile?: "ticket"
doc: {string: Any}
```

#### `AttachmentOut`

```
id: string
filename: string
mime: string
size: integer
width?: integer | null
height?: integer | null
url: string
```

#### `RuleOverrides`

```
count: integer
keys: [string]
by: string
at: string
revision: integer
```

#### `CommentsResponse`

```
nextCursor?: string | null
comments: [CommentOut]
```

#### `CommentOut`

```
id: string
ticketId: string
parentId?: string | null
rootId: string
author: PrincipalRef
kind: "normal" | "system"
systemCode?: "forwarded" | "retrying" | "uncertain" | "unroutable" | null
deliveryId?: string | null
body?: RichBody | SystemCommentBody | null
bodyMarkdown?: string | null
attachments?: [AttachmentOut]
createdAt: string
editedAt?: string | null
deletedAt?: string | null
```

#### `SystemCommentBody`

```
v?: "1"
system: SystemCommentInfo
```

#### `SystemCommentInfo`

```
code: "forwarded" | "retrying" | "uncertain" | "unroutable"
lead: string
detail?: string | null
```

#### `HistoryResponse`

```
nextCursor?: string | null
history: [HistoryItem]
```

#### `HistoryItem`

```
actor: PrincipalRef
field: string
old?: Any
new?: Any
ts: string
```

#### `ProgressResponse`

```
nextCursor?: string | null
progress: [ProgressItem]
```

#### `ProgressItem`

```
id: integer
agent: PrincipalRef
kind: "start" | "update" | "done" | "question"
text: string
worker?: string | null
source: "herdr" | "cli"
createdAt: string
ticketKey?: string | null
```

#### `BoardResponse`

```
columns: [BoardColumn]
```

#### `BoardColumn`

```
status: "backlog" | "planned" | "in_progress" | "review" | "done"
column: string
tickets: [TicketCard]
```

#### `TicketCard`

```
id: string
key: string
title: string
kind: "task" | "feature" | "bug" | "question"
status: "backlog" | "planned" | "in_progress" | "review" | "done"
pluginStatus?: { id: string, title: string, color: "coral" | "tangerine" | "circle" | "mist" | "ink" } | null
resolution?: "rejected" | null
resolutionReason?: string | null
priority: "urgent" | "high" | "normal" | "low"
position: number
version: integer
assignee?: PrincipalRef | null
waitingOn?: PrincipalRef | null
labels?: [LabelOut]
commentCount?: integer
attachmentCount?: integer
agentWorking?: boolean
stall?: StallSummary | null
waitingOnHuman?: boolean
milestone?: MilestoneRef | null
held?: boolean
blocked?: boolean
hasRuleOverrides?: boolean
parked?: ParkOut | null
parentKey?: string | null
subtasks?: SubtaskCounts | null
updatedAt: string
statusChangedAt: string
links?: [LinkChip]
```

#### `ActivityFeed`

```
items: [ActivityItem]
nextCursor?: string | null
```

#### `ActivityItem`

```
v?: "1"
seq: integer
ts: string
type: "ticket.created" | "ticket.updated" | "ticket.moved" | "comment.created" | "comment.updated" | "comment.deleted" | "link.added" | "link.updated" | "link.removed" | "attachment.added" | "dm.created" | "dm.answered" | "delivery.created" | "delivery.updated" | "team.updated" | "agent_action.ambiguous" | "agent_action.expired" | "agent-action.updated" | "ticket.progress" | "ticket.archived" | "ticket.unarchived" | "release.created" | "release.updated" | "release.published" | "release.deleted" | "deploy.updated" | "ticket.stalled" | "ticket.resumed" | "project.created" | "project.updated" | "project.reordered" | "project.archived" | "project.restored" | "label.created" | "label.updated" | "label.deleted" | "repo.created" | "repo.updated" | "repo.retired" | "repo.unretired" | "milestone.created" | "milestone.updated" | "milestone.completed" | "milestone.cancelled" | "milestone.archived" | "milestone.restored" | "milestone.deleted" | "milestone.tickets_attached" | "milestone.tickets_detached" | "milestone.handoff" | "milestone.handoff_withdrawn" | "lane.alert" | "lane-watch.updated" | "host.reported" | "onboarding.updated" | "agent.created" | "agent.updated" | "agent-membership.updated" | "agent-right.granted" | "agent-right.revoked" | "lane.updated" | "profile.updated" | "policy.created" | "feature.updated" | "delegation.consumed"
project?: ProjectRef | null
ticket?: TicketRef | null
actor: ActorRef
recipientIds?: [string]
payload?: {string: Any}
notify?: "new_ticket" | "waiting_on_me" | "comment_on_mine" | "mention" | "status_mine" | "agent_done_question" | "watchdog" | "agent_action_ambiguous" | "agent_action_expired" | null
excerpt?: string | null
change?: ActivityChange | null
systemCode?: "forwarded" | "retrying" | "uncertain" | "unroutable" | null
```

#### `TicketRef`

```
id: string
key: string
title: string
```

#### `ActorRef`

```
id: string
kind: "user" | "agent" | "system"
```

#### `ActivityChange`

```
field: "status" | "assignee" | "priority" | "waiting_on" | "title" | "kind" | "project"
previous?: string | null
current?: string | null
```

#### `MilestonesResponse`

```
nextCursor?: string | null
milestones: [MilestoneSummary]
```

#### `MilestoneSummary`

```
id: string
key: string
number: integer
title: string
state: "planned" | "active" | "done" | "cancelled"
project: ProjectRef
targetDate?: string | null
position: number
owner?: PrincipalRef | null
createdAt: string
updatedAt: string
startedAt?: string | null
completedAt?: string | null
archivedAt?: string | null
revision: integer
```

#### `MilestonesProgressResponse`

```
progress: {string: MilestoneCounts}
```

#### `MilestoneCounts`

```
scope: integer
byStatus: {"backlog" | "planned" | "in_progress" | "review" | "done": integer}
inFlight: integer
started: integer
completed: integer
percent: integer
held: integer
rejected?: integer
```

#### `MilestoneResponse`

```
milestone: Milestone
```

#### `Milestone`

```
id: string
key: string
number: integer
title: string
state: "planned" | "active" | "done" | "cancelled"
project: ProjectRef
targetDate?: string | null
position: number
owner?: PrincipalRef | null
createdAt: string
updatedAt: string
startedAt?: string | null
completedAt?: string | null
archivedAt?: string | null
revision: integer
description?: RichBody | null
descriptionMarkdown?: string | null
createdBy: PrincipalRef
archivedBy?: PrincipalRef | null
```

#### `MilestoneProgressResponse`

```
counts: MilestoneCounts
byAssignee: [AssigneeCounts]
byLabel: [LabelCounts]
```

#### `AssigneeCounts`

```
scope: integer
byStatus: {"backlog" | "planned" | "in_progress" | "review" | "done": integer}
inFlight: integer
started: integer
completed: integer
percent: integer
held: integer
rejected?: integer
assignee?: PrincipalRef | null
```

#### `LabelCounts`

```
scope: integer
byStatus: {"backlog" | "planned" | "in_progress" | "review" | "done": integer}
inFlight: integer
started: integer
completed: integer
percent: integer
held: integer
rejected?: integer
label?: LabelOut | null
```

#### `BurnupResponse`

```
days: [BurnupDay]
markers: [BurnupMarker]
tz: string
```

#### `BurnupDay`

```
day: string
scope: integer
started: integer
completed: integer
```

#### `BurnupMarker`

```
day: string
kind: "handoff" | "target"
```

#### `HandoffsResponse`

```
nextCursor?: string | null
handoffs: [HandoffOut]
```

#### `HandoffOut`

```
id: string
milestoneId: string
recipient: PrincipalRef
requestId: string
count: integer
createdBy: PrincipalRef
createdAt: string
withdrawnAt?: string | null
withdrawnBy?: PrincipalRef | null
withdrawable: boolean
tickets: [HandoffTicket]
```

#### `HandoffTicket`

```
id: string
key: string
title: string
version: integer
eventSeq: integer
deliveryId?: string | null
deliveryState?: "pending" | "claimed" | "forwarded" | "uncertain" | "unroutable" | "obsolete" | null
deliveryError?: string | null
```

#### `ReleasesResponse`

```
nextCursor?: string | null
releases: [ReleaseSummary]
```

#### `ReleaseSummary`

```
id: string
number: integer
version?: string | null
title: string
state: "draft" | "published"
deletedAt?: string | null
project: ProjectRef
ticketCount: integer
createdAt: string
publishedAt?: string | null
githubTagUrl?: string | null
tagSha?: string | null
appNote: ReleaseAppNote
```

#### `ReleaseAppNote`

```
state: "n/a" | "pending" | "posted" | "skipped"
url?: string | null
reason?: string | null
```

#### `ReleaseResponse`

```
release: Release
```

#### `Release`

```
id: string
number: integer
version?: string | null
title: string
state: "draft" | "published"
deletedAt?: string | null
project: ProjectRef
ticketCount: integer
createdAt: string
publishedAt?: string | null
githubTagUrl?: string | null
tagSha?: string | null
appNote: ReleaseAppNote
body?: RichBody | null
bodyMarkdown?: string | null
tickets: [ReleaseTicket]
carrier: TicketRef
requestedLead: PrincipalRef
createdBy: PrincipalRef
publishedBy?: PrincipalRef | null
revision: integer
frozen: boolean
versioning?: ReleaseVersioning | null
suggestedVersion?: string | null
checklist: [ReleaseChecklistItem]
publishRequest?: PublishRequestInfo | null
```

#### `ReleaseTicket`

```
id: string
key: string
title: string
kind: "task" | "feature" | "bug" | "question"
closedAt?: string | null
position: integer
status: "backlog" | "planned" | "in_progress" | "review" | "done"
archivedAt?: string | null
```

#### `ReleaseVersioning`

```
scheme: "date" | "semver"
repo?: string | null
defaultBranch?: string | null
backfilled?: boolean
```

#### `ReleaseChecklistItem`

```
step: "notes" | "version" | "tag" | "appNote" | "publish"
state: "done" | "pending" | "n/a"
```

#### `PublishRequestInfo`

```
at: string
by: PrincipalRef
```

#### `DeployList`

```
deploys: [Deploy]
```

#### `Deploy`

```
id: string
project: string
state: "requested" | "running" | "cancelling" | "done" | "failed" | "refused" | "cancelled"
repo: string
branch: string
sha: string
requestedBy: PrincipalRef
requestedAt: string
claimedBy?: PrincipalRef | null
claimedAt?: string | null
leaseExpiresAt?: string | null
finishedAt?: string | null
outcome?: "check_ok" | "check_red" | "drain" | "deploy_failed" | "smoke_failed" | "sha_mismatch" | "deploy_in_progress_on_host" | "released" | "cancelled" | "other" | null
report?: string
failing?: [string]
passed?: integer | null
failed?: integer | null
tickets?: [DeployTicket]
moved?: integer | null
skipped?: integer | null
revision: integer
```

#### `DeployTicket`

```
ticketId: string
key: string
title: string
```

#### `DeployResponse`

```
deploy: Deploy
```

#### `TeamSnapshot`

```
v?: "1"
ts: string
sessions: [TeamSession]
```

#### `TeamSession`

```
name: string
agents: [TeamAgent]
```

#### `TeamAgent`

```
name: string
status: string
paneId?: string | null
workspaceId?: string | null
contextLine?: string | null
lead?: string | null
unsentInput?: "typed" | "unknown" | null
```

#### `QueueResponse`

```
deliveries: [DeliveryOut]
tickets: [TicketSummary]
```

#### `DeliveryOut`

```
id: string
eventSeq: integer
recipientId: string
ticketId: string | null
dmMessageId?: string | null
laneAlertId?: string | null
commentId?: string | null
reason: "new_ticket" | "assigned" | "comment" | "mention" | "quick_ask" | "planned" | "release" | "stalled" | "unblocked" | "dm" | "lane"
state: "pending" | "claimed" | "forwarded" | "uncertain" | "unroutable" | "obsolete"
attempts: integer
attemptId?: string | null
attemptedSession?: string | null
leaseUntil?: string | null
nextAttemptAt?: string | null
lastError?: string | null
seenAt?: string | null
createdAt: string
updatedAt: string
```

#### `DeliveriesResponse`

```
deliveries: [DeliveryOut]
```

#### `DmThreadsResponse`

```
threads: [DmThread]
```

#### `DmThread`

```
id: string
agentId: string
createdAt: string
lastMessageAt: string
unreadCount: integer
```

#### `DmMessagesResponse`

```
messages: [DmMessage]
nextCursor: string | null
```

#### `DmMessage`

```
id: string
threadId: string
author: PrincipalRef
body: RichBody
bodyMarkdown: string
bodyText: string
attachments: [DmAttachment]
replyTo: string | null
clientId: string
createdAt: string
deliveryId: string | null
deliveryState: "pending" | "claimed" | "forwarded" | "uncertain" | "unroutable" | "obsolete" | null
deliveryError: string | null
answeredAt: string | null
state: "queued" | "delivered" | "answered"
```

#### `DmAttachment`

```
id: string
name: string
mime: string
size: integer
width: integer | null
height: integer | null
url: string
```

#### `DmMessageResponse`

```
message: DmMessage
```

#### `WatchdogResponse`

```
mode: "off" | "observe" | "nudge"
lastTickAt?: string | null
stopped?: boolean
lastError?: string | null
monitoring?: string
transport?: WatchdogTransport
openStalled?: integer
openAttention?: integer
parked?: integer
open?: [WatchdogItem]
```

#### `WatchdogTransport`

```
oldestPendingDeliveryS?: integer | null
unsentNotifications?: integer
inputObstructed?: integer
```

#### `WatchdogItem`

```
ticket: TicketSummary
stall: StallDetail
```

<!-- schemas:end -->
