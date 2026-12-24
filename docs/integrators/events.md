# Events: the complete catalogue

Most changes in crewhub-loops arrive as an event; a few do not (see "Changes that emit no event"). This file lists every
event type the code can write, the envelope around it, and the rules for following the stream without
missing or repeating anything. Ignore payload keys you do not recognize.

Read `docs/integrators/read-model.md` for the snapshot you load before you follow the stream.

## The envelope

One JSON object per event, the same on `GET /api/events` and on the NDJSON stream:

```json
{"v":1,"seq":4711,"ts":"2026-09-30T21:13:18.591Z","type":"ticket.moved",
 "project":{"slug":"crewhub-loops","key":"CL"},"ticket":{"id":"tk_…","key":"CL-85","title":"…"},
 "actor":{"id":"loop-lead","kind":"agent"},"recipientIds":[],"payload":{"from":"planned","to":"in_progress","position":1.5}}
```

| Field | Type | Meaning |
|---|---|---|
| `v` | `1` | Envelope version. See `stability.md`. |
| `seq` | integer | Position in the one global log. Strictly increasing. Never reused while the database is only ever appended to: restoring a backup by file copy issues `seq` values again (see the resume rules). Gaps are normal (a filter drops rows, other projects). |
| `ts` | ISO 8601 string | When the row was written (UTC). Order by `seq`, never by `ts`. |
| `type` | string | One of the types below. |
| `project` | `{slug, key}` or `null` | `null` for events that belong to no project (`team.updated`, `project.reordered`, global labels, most agent events). |
| `ticket` | `{id, key, title}` or `null` | The ticket at the time you read the event, not at the time of the change: the `title` is joined in when the event is served. |
| `actor` | `{id, kind}` | Who caused it. `kind` is `user`, `agent` or `system`. The watchdog and link refresh act as `system`. |
| `recipientIds` | list of principal ids | The recipients of the **deliveries this event caused** (see below). Usually `[]`. |
| `payload` | object | Per type, see the catalogue. Ids and small values only: no credentials, no bodies, no titles of releases or notes. |
| `notify` | string | Only on streams opened with `notify=1` (people only). Not needed by a viewer. |

A payload can carry `onBehalfOf` and `delegationId` when an agent wrote through a confirmed delegation,
and `viaRight` when an agent wrote through a project-admin right. A client may ignore both.

**`recipientIds` is not "who should look at this".** It lists the agents that got a *delivery* (a message
for a lead lane to act on) from exactly this event. Most types never have one. For `delivery.created` it is
always exactly the one agent named in `payload.recipientId`. A delivery hung on a sibling event does not
fill this event's list (a hand-off's per-ticket deliveries hang on each ticket's `ticket.moved`).

A line `{"v":1,"type":"heartbeat","seq":N,"ts":"…"}` on the stream is not an event: see below.

## Ordering and replay guarantees

- Events are written in the same database transaction as the change they describe. A client never sees an
  event for a change that was rolled back, and a change that emits an event has it once committed. Not every change emits one.
- `seq` is one global sequence. Within one response or stream, events arrive in increasing `seq`.
- Replay is exact: asking for `after=N` returns every visible event with `seq > N`, each once, in order.
  One type is not kept: a `lane-watch.updated` is removed seven days after it was sent (CL-965). It only says that
  there is something new to read, so nothing is missed: `after=0` replays every other event. Later retention of another
  type would answer 410 `cursor_expired`.
- **Visibility is per reader.** Chat events (`dm.*`, and any event about a chat delivery) are served only to
  the thread's agent and to human admins; a viewer key (L1, `identity-and-access.md`) sees the `dm.*` events of every
  thread as an admin does, not the chat's delivery events. `agent_action.ambiguous`, `agent_action.expired` and `agent-action.updated` are served only
  to the people involved in the action and to human admins. A viewer key that is not in those groups
  never sees them, and their `seq` values are simply missing.
- **The values of a changed project, repository or label are for human admins**, who can also open the project history.
  In `project.*`, `repo.*` and `label.*` everybody else gets `changed` (the names of the fields) and the ids, without
  `old`, `new`, `leadId` and `fullName`. This also holds for events that were written earlier. Read the project, its
  repositories or its labels again to get what they are now.
- Filters (`project`, `types`, `for=me`) drop rows; they are scanned again on the next call and dropped again (see `lastSeq`).

## Reading: `GET /api/events` and `GET /api/events/stream`

Both need authentication (session or agent key, see `identity-and-access.md`).

| Query | Meaning |
|---|---|
| `after` | integer ≥ 0. Only events with a larger `seq`. |
| `limit` | 1 to 500, default 500. `GET /api/events` only (the stream accepts it and ignores it). |
| `project` | a project slug. |
| `ticket` | a ticket ref, the global `tk_…` id or the display key (`CL-85`, any case): only that ticket's events. A ref that names no ticket is 404 `not_found`, as on the ticket routes. It combines with the other filters; visibility is untouched. A sealed `cursor` made with `ticket` opens only with the same `ticket`. |
| `types` | comma separated or repeated. A type outside the list of the "Filter" column below answers 400 `validation_error`. |
| `for=me` | only events that matter to the caller: `recipientIds` contains the caller, or the event touches a ticket assigned to the caller, or it is a chat event whose thread belongs to the caller as the agent (`payload.agentId`). A person's own chat events never match `for=me`. `ticket.progress` is left out unless `types` names it. |

`GET /api/events` answers `{"events":[Envelope…],"lastSeq":N}`. `lastSeq` is the `after` for your next call:
the `seq` of the last row returned, else the `after` you sent. It never passes an event you may not see (the
log's tail would show that hidden activity happened), so it can stay put while other people's events pile up;
rows the filter dropped are scanned again next time. Keep asking while the page is full.

### The sealed cursor (`cursor`, CL-406)

The integer cursor above can only say "the newest event you may see". To start at "now" without a number that depends on the log's tail, every `GET /api/events` answer (and `?from=tail`) and every stream heartbeat also carries an opaque string, `cursor`. Store the newest one and send it back as `cursor=<token>` (query, on `/api/events` and `/api/events/stream`) instead of `after`, or as the `Last-Event-ID` header (a non-negative integer is `after`, as before; ANY other value is judged as a cursor). Send `cursor` or `after`, not both (400): that is the only 400 here.

- It is **opaque**: about 60 URL-safe characters, authenticated encryption (ChaCha20-Poly1305) with a fresh random nonce, so two cursors for the same position differ and its length is fixed. Do not parse it, compare it or derive anything from it. It is bound to **your identity and to the filter** (`project`, `types`, `for`, `notify`) it was made for.
- Resuming from it scans only what came after the point the server had already judged for you: exact "skip to now", nothing you may see is skipped, no look-back window.
- **One answer for every failure: `410 cursor_expired`** (the same steps and the same answer: a cursor of any length, a truncated one, a header that is not an integer): a cursor that is forged, damaged, made for someone else or for another filter, made with an older server key, or newer than the log (a restored backup). Treat it like any `cursor_expired`: fetch the events again (`from=tail` or `after=0`) and continue from the new cursor.
- `from=tail` answers `lastSeq` = the newest event you may see **or 0 when none lies in the recent past** (never a rounded edge of the log), and the heartbeat's `seq` is likewise the last event you may see (0 if none): only the sealed `cursor` carries the real tail. Otherwise `lastSeq` and the heartbeat's `seq` are unchanged: always the newest event you may see, never the log's tail. A client that ignores `cursor` works as before.

`GET /api/events/stream` answers NDJSON (`application/x-ndjson`). **Without `after` it starts live at the
newest event you may see: nothing is replayed.** With `after=N` it replays `seq > N` in batches of 500 and then goes live.
**A `Last-Event-ID: N` header is honoured as `after=N`** (a client that reconnects by the SSE convention sends it; the `after` query wins when both are given). A `Last-Event-ID` that is not a non-negative integer is judged as a sealed cursor (below): if it does not open it answers `410 cursor_expired`; it never opens a live stream, which would skip the events committed while you were away.
Every 15 seconds of silence the server writes a heartbeat whose `seq` is the last envelope sent on this stream
(`after` before the first), never ahead of it, so storing it as your cursor cannot skip an event. On a
filtered stream a heartbeat does not vouch for rows the filter dropped. The server ends every stream after
300 seconds, re-checks the credentials every 60 seconds (a revoked key ends the stream), drops a reader
that stalls for 10 seconds, and allows 4 open streams per principal and 64 in total (429
`too_many_streams`, `Retry-After: 5`).

## How to resume without a gap or a duplicate

1. Read your cursor **before** you load the snapshot: `GET /api/events?from=tail` answers
   `{"events":[],"lastSeq":N}` where `N` is the `seq` of the newest event **you may see** (0 when there is none).
   It is never the log's tail: that would show you that events you may not see happened (CL-390). The look-back is
   bounded (the last 10 000 to 20 000 events): with none you may see in it, `N` is a window edge below which you
   would have seen nothing anyway. Keep `N` as your
   cursor. Then load the snapshot (`read-model.md`). The snapshot may already include changes newer than the
   cursor; replaying them is harmless when you treat an event as "this object changed, refetch it" and not as a delta.
2. Open the stream with `after=<cursor>`.
3. After each line, store its `seq` (a heartbeat's too) as the new cursor, **after** you have applied it.
   A crash then repeats an event and never loses one; drop any event with `seq <= cursor`.
4. When the stream ends (the 300 second end, a network error), reconnect at once with `after=<cursor>`.
   On errors back off 1 s, doubling to 30 s. On 401 stop: the key is gone or wrong. A 403 is not always that: `origin_forbidden` is configuration, `agent_disabled` means the key still exists, `forbidden` can mean an option you sent (`notify=1` is for people). Read `error.code`, do not retry blindly.
5. If you were away for long, `GET /api/events?after=<cursor>` in pages until a page is not full, then
   open the stream.
6. If `from=tail` returns a `lastSeq` **lower** than your stored cursor, the database was restored from a backup: drop your cursor and reload the snapshot.
7. Never open the stream without `after` to "catch up": it starts at the tail and the gap is lost.

## Catalogue

Columns: **Filter** says whether `types=` accepts the type (`yes`) or answers 400 (`no`); **Emitted** says
whether the code writes it (`never` means the type is accepted as a filter but nothing emits it today).
**Recipients** says whether `recipientIds` can be non-empty. All payload keys are camelCase on the wire.
"Changed" lists are the names of the fields that changed.

### Tickets, comments, links, chat, deliveries

| Type | Filter | Emitted | When | Actors | Payload | Recipients |
|---|---|---|---|---|---|---|
| `ticket.created` | yes | yes | A ticket is created (API, quick ask, held ticket in a milestone, release carrier, seed). | user, agent, system (seed) | `{kind, status, assigneeId}` (`assigneeId` may be null) | Sometimes: a `new_ticket` or `quick_ask` delivery to the assignee lead or the project lead. None for held tickets, carriers, smoke tickets. |
| `ticket.updated` | yes | yes | A ticket field, relation or milestone membership changes. One type, several payload shapes (below). | user, agent | see "ticket.updated payloads" | Sometimes: an assignee change to a lead (`assigned`), a held ticket released (`new_ticket`), an unblock (`unblocked`). |
| `ticket.moved` | yes | yes | A ticket changes column or position, a review reply sends it back, a release publish sends the carrier to Review, a hand-off or its withdrawal moves it. | user, agent | `{from, to, position, renumbered?, waitingOnCleared?, labelsCleared?, resolution?, resolutionReason?, resolutionCleared?, reason?, code?, milestoneId?, handoffId?}`; `from == to` is a reorder, or a Done ticket closed as rejected; `resolution` (`rejected`) and `resolutionReason` are present only on the move that closes the ticket as rejected (won't do; a reorder of a rejected ticket does not repeat them), `resolutionCleared` when a move out of Done took a rejection back; `reason` is `review_reply`; `code` is `milestone_handoff` or `milestone_handoff_withdrawn` | Sometimes: a person moving a ticket to planned (`planned` delivery); a hand-off move. |
| `comment.created` | yes | yes | A comment is posted; a system comment (delivery forwarded, retrying) is posted. | user, agent, system | `{commentId, parentId}` (`parentId` may be null) | Sometimes: `comment` and `mention` deliveries to eligible leads. Never for system comments. |
| `comment.updated` | yes | yes | The author edits a comment (an unchanged body emits nothing). | user, agent | `{commentId, parentId}` | No |
| `comment.deleted` | yes | yes | The author or an admin deletes a comment. | user, agent | `{commentId, parentId}` | No |
| `link.added` | yes | yes | A link is attached to a ticket. | user, agent | `{linkId, type}` | No |
| `link.updated` | yes | yes | The background refresh of a link changed its title, status or fetch error. | system | `{linkId, type}` | No |
| `link.removed` | yes | yes | A link is removed. | user, agent | `{linkId, type}` | No |
| `attachment.added` | yes | never | Accepted as a filter, but no event is written: an upload only adds a line to the ticket history. **Not available.** | none | none | No |
| `dm.created` | yes | yes | A person sends a chat message to an agent; an agent replies; a delegated action writes its system line. | user, agent | `{threadId, messageId, agentId}`; the system line adds `recipientIds` (inside the payload) and `onBehalfOf` | Yes for a person's message: the thread's agent (`dm` delivery). No for replies and system lines. |
| `dm.answered` | yes | yes | An agent replies to a message; written together with the reply's `dm.created`. | agent | `{threadId, messageId, agentId}`; `messageId` is the **parent** message that was answered | No |
| `delivery.created` | yes | yes | A delivery is created for an agent (the parent event's actor is the actor). | user, agent, system | `{deliveryId, recipientId, reason, dmThreadId?}`; `reason` is one of `new_ticket`, `assigned`, `comment`, `mention`, `quick_ask`, `planned`, `release`, `stalled`, `unblocked`, `dm` | Always exactly `[payload.recipientId]`. |
| `delivery.updated` | yes | yes | A delivery changes state (claimed, forwarded, retry, uncertain, unroutable, obsolete, requeued, lease expiry). | agent (router lane, operator), user, system | `{deliveryId, state, dmThreadId?, code?}`; `state` is `claimed`, `pending`, `forwarded`, `uncertain`, `unroutable` or `obsolete`; `code` is `settled_without_delivery` when an operator ended a waiting notice unsent, `read_by_recipient` when its agent declared it as read (the state is then `obsolete`) | No |
| `ticket.progress` | yes | yes | A lead lane's short status line: from `crewhub ticket progress`, or extracted from the team snapshot the probe uploads. | agent (the lead, also when the probe uploaded it) | `{ticket, agent, kind, text}`; `kind` is `start`, `update`, `done` or `question`; a worker line reads `"<worker>: <line>"`; `ticket` is the ticket key | No |
| `ticket.archived` | yes | yes | A ticket is archived (single, archive all Done, into a release, release deleted). One event per ticket. | user | `{batchId, batchSize, releaseId, reason}`; `reason` is `single`, `archive_all`, `release` or `release_deleted`; `batchId` and `batchSize` are null for a single archive | No |
| `ticket.unarchived` | yes | yes | A ticket is unarchived, or leaves a release. | user, agent (the project lead) | `{batchId, releaseId}` (`batchId` is always null) | No |
| `ticket.stalled` | yes | yes | The watchdog opens a stall or attention episode on a ticket, and once per later nudge. | system | `{ticket, agent, episode, reason, quietSince, quietMinutes, members, nudge}`; `reason` is `stalled` or `attention`; `members` is `[{name, status}]` | Only a `stalled` event, and only one ticket per lead and project per tick carries the `stalled` delivery. |
| `ticket.resumed` | yes | yes | The watchdog closes the episode. | system | `{ticket, agent, episode, resolution, minutes, deliveryId?}`; `resolution` is `activity`, `attending`, `excluded` or `reassigned` | No |

`ticket.updated` payloads, by cause:

| Cause | Payload |
|---|---|
| Field edit (`PATCH /api/tickets/{ref}`) | `{changed, newMentions?, milestone?}`; `changed` names among `title`, `kind`, `priority`, `assignee`, `waiting_on`, `body`, `labels`, `held`, `milestone` |
| A lead takes an unassigned ticket | `{changed: ["assignee"]}` |
| A question parks the ticket on a person (CL-134: a question card or an agent's `@person VRAAG` comment line) | `{changed: ["waiting_on"], reason: "question"}` |
| A question is withdrawn (`POST /api/tickets/{ref}/withdraw`, CL-134) | `{changed: ["waiting_on"], reason: "withdrawn"}` |
| A person replies to a ticket that waits for an answer | `{changed: ["waiting_on"], reason: "wait_reply"}` |
| Blocker added or removed | `{changed: ["relation"], relation: {blockedBy or blocking, until, op}}` (one event per ticket) |
| A blocker was released | `{changed: ["blocked"], unblockedBy, how}`; `how` is `review` or `removed` |
| Milestone attach or detach | `{changed: ["milestone"], milestone: {old, new}}` |
| A subtask of the ticket is created, assigned or moved (CL-111) | `{changed: ["subtasks"], subtask, change, total, done}`; `change` is `created`, `assigned` or `moved`; the counts are the parent's; no delivery, no version bump |
| A person edits or clears a ticket's rule overrides (CL-115) | `{changed: ["rule_overrides"], keys}`; `keys` are the rules now overridden (empty when cleared); no delivery, no version bump and no `updatedAt` move, so a catch-up by `updatedSince` does not see it: re-read `GET /api/tickets/{ref}/rules` and compare `rulesHash`; the history is the audit row `rules.override` (a creation is announced by `ticket.created`) |
| Hand-off withdrawn | `{changed: ["assignee"?, "held"?], code: "milestone_handoff_withdrawn"}` |
| A file is removed from the ticket (CL-966) | `{changed: ["attachments"]}`; no delivery, no version bump. When its comment goes too there is only `comment.deleted` |
| An admin erased the text of a comment or of a question for good (CL-967) | `{changed: ["comments"]}`; no delivery, no version bump. For a comment of a report it is `report.comment_updated` |

### Releases

Releases hang on a *carrier ticket*, so these events have a `ticket`. Payloads carry ids and counts only, with two exceptions:
`release.published` carries the version, and the deletion of a tagged draft adds `tagged: true`, the `version`, the `tagUrl` and
`publishRequestWithdrawn` to `release.deleted` (the audit of that deletion).

| Type | Filter | Emitted | When | Actors | Payload | Recipients |
|---|---|---|---|---|---|---|
| `release.created` | yes | yes | A release draft is created. | user | `{releaseId, number, count}` | Yes, normally: a `release` delivery to the requested lead (none for smoke releases). |
| `release.updated` | yes | yes | Title, version, notes, members, requested lead, publish request, tag or app note changed, or a member left a draft by unarchive. | user, agent (the requested or project lead, for some changes) | `{releaseId, revision, changed, code?}`; `changed` names among `title`, `version`, `notes`, `tickets`, `requestedLeadId`, `publishRequest`, `tag`, `appNote`; `code` is `publish_requested` or `publish_withdrawn` | Sometimes: a publish request, or a new requested lead. |
| `release.published` | yes | yes | A release is published. | agent (the requested lead), user (admin, forced) | `{releaseId, revision, version}` (`version` may be null) | No |
| `release.deleted` | yes | yes | A draft is deleted, or a published release becomes a tombstone. | user | `{releaseId, tombstone}`; a deleted tagged draft also carries `tagged: true`, `version`, `tagUrl` and `publishRequestWithdrawn` | No |
| `deploy.updated` | yes | yes | A Deploy request (CL-128) is requested (the owner pressed), claimed, reported on, ended or cancelled. | user (the owner), agent (the operator) | `{deployId, state, code}`; `code` is `requested`, `claimed`, `running`, `cancelling` (the owner cancelled a running deploy: the operator must stop), `done`, `failed`, `refused`, `cancelled` or `released` (the owner force-released a silent operator's slot). The sha and the report are not in the event: read `GET /api/deploys/{id}`. On `done` the moved tickets also write their own `ticket.moved` events (`code: deployed`). | No |

### Projects, labels, repositories, team

For `project.*`, `repo.*` and `label.*`, the payloads below are what a human admin gets. Every other reader gets only
`changed`, `slug`, `slugs`, `key`, `repoId`, `labelId`, `via`, `viaRight`, `onBehalfOf` and `delegationId` of them.

| Type | Filter | Emitted | When | Actors | Payload | Recipients |
|---|---|---|---|---|---|---|
| `team.updated` | yes | yes | The probe stored a changed snapshot, a newly confirmed input box, or changed runtime observations. A signal to refetch `GET /api/team`. | agent (role `probe`) | `{}` | No |
| `project.created` | yes | yes | A project is created. | user (admin), agent (delegated) | `{slug, key, leadId, changed, old, new}`; `new` has `name`, `key`, `leadId` and, when set, `herdrSession`, `color`, `icon`, `description` | No |
| `project.updated` | yes | yes | A project field changed, or its release target changed. | user (admin), agent (right or delegation) | `{changed, old, new}` with camelCase field names among `name`, `key`, `leadId`, `description`, `herdrSession`, `color`, `icon`, `rootFolder`, `extraFolders`, `appNote`; a release-target change adds `repoId` and uses `releaseRepo`, `releaseScheme` | No |
| `project.reordered` | yes | yes | The sidebar order of projects changed. | user (admin) | `{slugs}` (active slugs in the new order) | No |
| `project.archived` | yes | yes | A project is archived. | user (admin), agent (delegated) | `{changed: ["archivedAt"], old, new}` | No |
| `project.restored` | yes | yes | A project is restored. | user (admin), agent (delegated) | `{changed: ["archivedAt"], old, new}` | No |
| `label.created` | yes | yes | A label is created (`project` is null for a global label). | user (admin), agent (right or delegation) | `{labelId, changed, new: {name, color}}` | No |
| `label.updated` | yes | yes | A label is renamed or recoloured. | as above | `{labelId, changed, old, new}` | No |
| `label.deleted` | yes | yes | A label is deleted. | as above | `{labelId, changed, old: {name, color}}` | No |
| `repo.created` | yes | yes | A repository is added to a project. | user (admin), agent (right or delegation) | `{repoId, changed, new: {owner, name, defaultBranch, releaseScheme}}` | No |
| `repo.updated` | yes | yes | A repository field changed, or it became or stopped being the release target. | as above | `{repoId, changed, old, new}`; fields `defaultBranch`, `releaseScheme`, `position`, `isReleaseTarget` | No |
| `repo.retired` | yes | yes | A repository is retired. | user (admin), agent (delegated) | `{repoId, changed, old, new, fullName}` | No |
| `repo.unretired` | yes | yes | A retired repository is restored. | as above | `{repoId, changed, old, new, fullName}` | No |

### Milestones

Milestone events belong to a project and carry no ticket. Every payload starts with
`{milestoneId, key, title}` (`key` like `CL-M3`); the extra keys are listed.

| Type | Filter | Emitted | When | Actors | Extra payload | Recipients |
|---|---|---|---|---|---|---|
| `milestone.created` | yes | yes | A milestone is created. | user, agent (right or delegation) | none | No |
| `milestone.updated` | yes | yes | Title, description, target date, owner or state changed; or a milestone's position changed (one event for the moved milestone and one for each renumbered sibling). A close that changes nothing else emits only `milestone.completed` or `milestone.cancelled`. | as above | `{changed, old, new}`; `changed` among `title`, `description`, `targetDate`, `ownerId`, `state`, `position` (`description` has no `old` or `new` entry) | No |
| `milestone.completed` | yes | yes | State goes to `done`. | as above | none | No |
| `milestone.cancelled` | yes | yes | State goes to `cancelled`. | as above | none | No |
| `milestone.archived` | yes | yes | A done or cancelled milestone is archived. | as above | none | No |
| `milestone.restored` | yes | yes | An archived milestone is restored. | as above | none | No |
| `milestone.deleted` | yes | yes | A milestone without history is deleted. | user | none | No |
| `milestone.tickets_attached` | yes | yes | Tickets joined a milestone (one event per target milestone per call). | user, agent (the project lead or the milestone owner) | `{ticketIds}` | No |
| `milestone.tickets_detached` | yes | yes | Tickets left a milestone (one per source milestone per call). | as above | `{ticketIds, reason}`; `reason` is the detach reason, `moved to <KEY>` or `cleared` | No |
| `milestone.handoff` | yes | yes | A person handed a milestone's tickets to a lane. | user | `{handoffId, count, recipientId}` | No: the deliveries hang on each ticket's `ticket.moved`. |
| `milestone.handoff_withdrawn` | yes | yes | A hand-off was withdrawn. | user | `{handoffId, count, recipientId}` | No |

### Agent actions

| Type | Filter | Emitted | When | Actors | Payload | Recipients |
|---|---|---|---|---|---|---|
| `agent_action.ambiguous` | yes | yes | An action's outcome cannot be known (lease expired, executor lost). Served only to the people involved and to admins. | user, agent | `{actionId, laneId, agentId}` | No |
| `agent_action.expired` | yes | yes | The server cancelled a confirmed restart or switch that no executor claimed within 30 minutes (CL-204), requested by a person. Served only to the people involved and to admins; the requester's notify stream marks it `agent_action_expired`. | system | `{actionId, laneId, agentId}` | No |
| `agent-action.updated` | yes | yes | An action changes state. Served only to the people involved and to admins. | user, agent | `{actionId, state, onBehalfOf, delegationId}`; `state` is one of `requested`, `awaiting_confirmation`, `cancelled`, `lane_restarting`, `verified`, `failed`, `ambiguous`, `migrating`, `rolled_back` | No |

### Administration (agents, rights, profiles, policies, features, project access)

These types are accepted by `types=` and served to human admins only (a member, an agent or an operator agent never
receives them in `GET /api/events` or the stream); `GET /api/activity` hides them (audit, not feed). Payloads carry ids
only. Until CL-124 they were written but missing from the envelope contract, so the events routes failed once one was
in the log. They concern administration (people and agents with rights), not the ticket flow.

| Type | Filter | Emitted | When | Actors | Payload | Recipients |
|---|---|---|---|---|---|---|
| `agent.created` | yes | yes | An agent is created. | user (admin), agent (delegated) | `{agentId}` | Admins only. |
| `agent.updated` | yes | yes | An agent is changed, or the crewhub lead is set. | user (admin, owner), agent (delegated) | `{agentId}` | Admins only. |
| `agent-membership.updated` | yes | yes | An agent joined or left a project. Only written for a delegated write; an admin's change writes no event. | agent | `{agentId, member, onBehalfOf, delegationId}` | Admins only. |
| `agent-right.granted` | yes | yes | A project-admin right is granted. | user (owner), agent (delegated) | `{agentId, rightId, right, projectId}` (`projectId` null for a global right) | Admins only. |
| `agent-right.revoked` | yes | yes | A right is revoked. | as above | `{agentId, rightId, right, projectId}` | Admins only. |
| `lane.alert` | yes | yes | The lane watch opened, delivered, resolved or suppressed an alert about a worker lane. | agent (the lane-watch probe, the postman), system | `{id, displaySeq, session, name, kind, category, state, suppressedReason, leadId, ticketKey, ticketBasis}`; ids and closed categories, never screen text | No. Only admins, operators and the alert's `leadId` receive it. |
| `lane-watch.updated` | yes | yes | The lane state of a watcher host changed; the UI refetches `GET /api/lane-watch/state`. At most one per 5 s per host. Removed after seven days. | agent (the lane-watch probe) | `{host, changed}` | No. Only admins, operators and agents of role `lead` receive it. |
| `host.reported` | yes | yes | A host reported and its content changed (an unchanged report emits nothing); the UI refetches `GET /api/tools`. | system | `{}` | No. Only admins and operators receive it. |
| `owner-request.updated` | yes | no | A terminal login of a person asked for something that needs their click, or the request was decided; the UI refetches `GET /api/owner-requests/pending`. | user (the owner) | `{userId, requestId, state}` (`pending`, `approved` or `declined`; ids only, never the card) | No. Only that owner (a person) receives it: no agent, no operator, no other admin. |
| `onboarding.updated` | yes | yes | The first-start onboarding changed: a step moved, the wizard was dismissed or restarted; the UI refetches `GET /api/onboarding`. | user (admin) | `{step, state}` or `{action: "dismiss" \| "restart" \| "dispatch"}` (the lead step's create: `{step: "lead"}`) | No. Only human admins receive it (the operator flag does not count; no agent does). |
| `lane.updated` | yes | yes | A lane's settings changed. | user (owner), agent (delegated) | `{laneId}` | Admins only. |
| `profile.updated` | yes | yes | An agent profile changed. | as above | `{profileId}` | Admins only. |
| `policy.created` | yes | yes | A policy override was created. | as above | `{policyId}` | Admins only. |
| `feature.updated` | yes | yes | A project feature flag changed. Only written for a delegated agent; an admin's change writes no event. | agent | `{key, revision, onBehalfOf, delegationId}` | Admins only. |
| `delegation.consumed` | yes | yes | A delegation was used for a write. | agent | `{delegationId, onBehalfOf}` | Admins only. |
| `project-access.revised` | yes | yes (seed, new project, another lead, a changed membership or standing, a new or removed account, marking, conversion) | A project access revision was recorded. Possible values of `planKind` include `seed`, `new_project`, `new_person`, `demotion`, `promotion`, `save`, `restore`, `compat` (a legacy recomputation), `lead_triage`, `marking`, `conversion`, `definition`. Initialization records one revision per project. Projects created after initialization get their first revision in the creation transaction. | user (admin, owner), delegated agent, system | `{projectId, revision, planKind, operationId}` plus `onBehalfOf` and `delegationId` for a delegated write | Admins only. |
| `project-access.lead_triage` | yes | not yet | Lead triage was granted to or ended for a project's designated lead agent. Registered ahead of the writer. | system (in the fact change's transaction) | `{projectId, agentId, change: "granted" \| "ended", trigger}` | Admins only. |
| `project-access.definition_saved` | yes | not yet | A role's contents or a status rule of a project were saved. Registered ahead of the writer. | user (admin) | `{projectId, revision}` | Admins only. |
| `restriction.updated` | yes | yes | A person was marked restricted (`set`) or converted back (`cleared`); an account created restricted writes `set` in its own transaction. The owner gets it as the `access_restriction` notification. | user (admin) | `{principalId, event: "set" \| "cleared", seq}` | Admins only. |
| `plugin.left_out` | yes | yes | The server started without an installed plugin that no longer fits this version. Once per plugin and version. An admin with crewhub open in a browser at that moment gets it as the `plugin_left_out` notification. | system | `{pluginId, version, reason}` (`reserved_id`, `prefix_overlap`, `hook_version`, `sdk_version` or `requires_left_out`) | Admins only. |
| `intake.notice` | yes | yes | Something happened to an Intake request (a new one for each triager; a question, a decision, what was chosen for a reply after the acceptance, a rejection of the ticket after the acceptance or the end of it, or a visible comment for its requester; for each triager: the requester answered or followed up; for a triager who is also a sensitive reviewer: only they can accept it; for each sensitive reviewer: a correction waits for a yes or no, or was taken back; for each triager, and for who had to decide on an open correction: the requester withdrew it; for the triager who proposed a correction: it was confirmed or refused, or it lapsed because the requester replied; for that triager and for each sensitive reviewer who had to decide: it lapsed because an admin erased the request; for the admins of the installation: something that was erased still stands in the files of the server, because something has been reading the database for a day), or somebody else published the guardrails or the triage text (for the owner), or new guardrails ask less for a class than before (for the owner and each sensitive reviewer, not for who published them), or this server stopped keeping its record of changes, so Intake stands still (once for each human admin). They get it as the `intake` notification. | system; at a publication the admin who published | `{recipientId, what, key}` (`what`: `request`, `question`, `accepted`, `declined`, `reply`, `answered`, `followup`, `reply_kept`, `reply_new`, `reply_refused`, `ticket_rejected`, `ticket_reopened`, `person_needed`, `correction_waiting`, `correction_retracted`, `withdrawn`, `correction_confirmed`, `correction_refused`, `correction_lapsed`, `correction_erased`, `policy_published`, `prompt_published`, `rules_looser`, `record_stopped`, `record_off` or `erase_waits`; the number only, never a title or a text; `key` is null at a publication and for the record; with `rules_looser` also `classes`, the names that ask less now, and `held`, how many open requests still have a class that asks for a person) | No. Only that person receives it: no agent, no operator, no other admin. A restricted person has no stream and reads theirs in `GET /api/intake`. |

## Changes that emit no event

An event is written by the code that makes a change. These changes write none, so a client that follows only the
stream will not see them; refetch on a timer or when a related event arrives:

- An admin's change of an agent's project membership, and of a project's feature flags (only a delegated agent's
  write emits `agent-membership.updated` and `feature.updated`).
- Deleting an attachment. (Adding one is part of the ticket or comment write, which emits.)
- Creating or changing people (users), including display names, and registering or revoking agent keys.
- Anything that is computed when you ask: `agentWorking` turns false when the team snapshot gets older than 300
  seconds, and `quietMinutes` of a stall is computed at request time.

## What a client may rely on

- The envelope fields and the payload keys above, for the types above. New optional payload keys can appear
  (see `stability.md`): ignore keys you do not know.
- A state change is in the log only as an event or as a change visible in the read model. An event says
  "something happened to this object": when the payload does not carry what you need, refetch the object.
- **Not available:** a registry of event types in code. The list the filter accepts (`EVENT_TYPES`) and
  the types the code emits are maintained separately.
- **Not available:** per-type JSON Schemas. The payloads above are read from the emitting code.
