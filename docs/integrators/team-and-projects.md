# Team and projects

What is stable for a project, who its lane and people are, and what a viewer may rely on in the team snapshot.
See `docs/team.schema.json` for the snapshot fields.

## A project

| Field | Stable? | Rule |
|---|---|---|
| `id` | yes, forever | `pr_` and 12 characters. |
| `slug` | **yes, never changes** | `^[a-z0-9][a-z0-9-]{0,63}$`, unique. `key-check` and `order` are reserved. Use it in URLs and as your key. |
| `key` | **no, but only while the project has no tickets** | `^[A-Z][A-Z0-9]{1,7}$` (2 to 8 characters), unique across all projects including archived ones. Once the project has had a ticket (an archived ticket counts) the key is locked: `keyLocked` is true and a change answers 409 `key_in_use`. Ticket keys are `KEY-n`. |
| `name`, `description`, `color`, `icon`, `herdrSession`, `rootFolder`, `extraFolders`, `appNote` | no | Editable. `color` is one of `coral`, `tangerine`, `circle`, `mist`, `ink`; `icon` one of `home`, `inbox`, `bot`, `spark`, `users`, `star`, `folder`. |
| `lead` | no | The lead lane (below). A change affects future routing only. |
| `archivedAt`, `archivedBy` | no | Archived projects leave the default lists; `GET /api/projects?includeArchived=true` (admins and viewer keys) brings them back. |
| `revision` | yes | Bumps on every change; used for compare-and-swap by writers. |

Hold a project by `slug`. If you cache the `key`, refresh it on `project.updated` events.

## The picture of a project and of an agent (CL-583, CL-584)

A project can have an uploaded picture instead of its icon, and an agent one instead of its letter.

| Where | What |
|---|---|
| `ProjectOut.imageUrl`, `AgentDetailOut.imageUrl` (`GET /api/projects`, `GET /api/projects/{slug}`, `GET /api/agents`) | `null` (no picture: show the icon or the letters as before) or `/api/projects/<slug>/image?v=<id>` / `/api/agents/<name>/image?v=<id>`. The id is in the URL: a new picture is a new URL; hold the URL as it is. |
| `GET /api/projects/{slug}/image`, `GET /api/agents/{name}/image` | Every signed-in principal that may read the project or agent list (a builder key and a reader key keep their own route tables, which do not list it). A PNG of 128 x 128 pixels, `Content-Type: image/png`, `Content-Disposition: inline`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`, an `ETag` that is the picture's id (`If-None-Match` answers 304). 404 while none is set. |
| `PUT /api/projects/{slug}/image`, `PUT /api/agents/{name}/image` | The OWNER's own signed-in session only (`owner_only` / `forbidden` for anyone else, an agent key included). Multipart, one `file` part: a PNG, JPEG or WebP of at most 1 MB, recognised by its first bytes (never by its name or declared type); an SVG or anything else is 415 with one sentence, a bigger file 413. The upload is checked by the decode worker and the picture that is stored is the worker's: the first frame, turned upright, cropped to a centred square, 128 x 128, a PNG made from the pixels alone (no metadata). Answers `{"imageUrl"}`. An archived project is 409 `project_archived`. |
| `DELETE /api/projects/{slug}/image`, `DELETE /api/agents/{name}/image` | The owner only; 204 (also when there was none). Removes the stored file with it. |

Every set and every removal is one audit row (`projects.image`, `agents.image`: the operation and the image id). The picture is a file in the uploads store (an `attachments` row bound at once, `projects.image_id` / `agents.image_id` point at it); changing it removes the old file. The row is marked `purpose = 'entity-image'`: the attachment routes and the ticket, chat and report binders do not see it, so no content can hold its file. Removing an agent soft-deletes its picture row in the same transaction (the janitor's orphan sweep takes the file later); an archived project keeps its picture.

## The lead lane and the other lanes

- **Each project has exactly one lead**: the agent in `lead` (`ProjectOut.lead`, a `PrincipalRef`). It must be an
  enabled agent with role `lead`. This is the lane the world should put in the centre of the building.
  `effectiveRoute` says which agent, in which herdr session, receives deliveries for the project.
- The **name** `<stem>-lead` is **not** what makes a lane the project lead: an agent named `triage` can lead
  a project too. The `<stem>-lead` naming does one job: it maps **workers** to a lead. A *worker* is a herdr
  agent that is not registered as a principal and is named `<stem>-<something>` in the same herdr session as the
  registered lead `<stem>-lead` (the longest matching stem wins). `GET /api/team` adds `lead` to such an agent:
  the lead it works for.
- **Other lanes** are the registered agents (roles `lead`, `router`, `probe`; `GET /api/agents`) and the workers
  above. Agent membership in a project (`agent_projects`) is informational: it does not limit what an agent reads or
  writes. **Not available:** a list of which workers belong to which project; a worker is tied to a lead, and a
  lead to projects.
- **Ending a membership hands the work back (CL-152).** `DELETE /api/agents/{name}/projects/{slug}` on an agent that had a
  membership row hands its open tickets of that project (not Done, not archived; held ones and subtasks included) to the
  project's lead, or unassigns them when the lead is that agent, disabled or missing, in the same transaction. Each is an
  ordinary reassignment (an `assignee` history row by the person who removed it, one `ticket.updated`, the parent's note for a
  subtask); a ticket in progress or in review also wakes an agent lead with the normal `assigned` delivery. A wait the agent asked
  is kept (it can no longer take it back), a wait ON the agent is left, and the deliveries to the agent that nobody started end
  as obsolete (`agent_removed`). The audit entry (`membership.remove`) carries the counts and ticket keys. **Not handled:** a
  milestone owner, a release carrier, the agent-action queue. An agent without a membership row is never "removed".
  It works in an archived project too (CL-957): the tickets are handed over and no agent is woken. Adding a member there stays
  409 `project_archived`. For an admin `GET /api/agents` names those projects in `projects.memberArchived` (null for others).
- Lane inventory with kind, desired and observed settings (`GET /api/lanes`) is for admins (see `agents-and-states.md`).

## People

People are principals of kind `user`, role `admin` or `member`; agents are kind `agent`; `system` is the actor of
the watchdog and of link refresh. `GET /api/principals` lists enabled people and agents as `{id, kind,
displayName}` (never `system`); that is the only list of people a non-admin may read. Principal ids match
`^[a-z0-9][a-z0-9-]{1,31}$` and do not change. `displayName` can.

**A new name that looks like a key is refused (CL-681).** Every road that creates a principal writes an audit entry
with the new name as its target, and the audit refuses a value that `agent_validation.key_like` takes for a credential.
The roads judge the name with the same rule at that same place, directly before that audit entry, and answer 400
`validation_error` with `detail` `{"field": <the road's field>, "reason": "name_key_like"}` and one fixed sentence per
kind, never the name. In a name only two kinds can occur: a vendor key's prefix (`sk-` and 8 or more characters, a chat
vendor's token prefix), at the start or after a `-`; and a name of 32 characters that mixes letters and digits. The
roads: `POST /api/agents`, `POST /api/users` and `crewhub-users create`, `crewhub lead new` (at the owner's approval),
the desktop lead's create, the setup lead, and the first account when its id is chosen freely. Every other answer of a
road (no right, a taken name, a stale plan, another field) comes first, as before. Nothing new is refused; two places
answer earlier, so that a request that cannot succeed never reaches a confirmation: `crewhub lead new` when the request
is made (the last check of the request) and the desktop lead's plan (its last check). A lead's delegated
`POST /api/agents` with such a name is refused when it is bound, as before ("Request contains key-like data"). Not
judged: the agents and people in the operator's config files (the seed folder's `agents.yaml` and `users.yaml`) and a configured
`CHL_OWNER_USER_ID`; a STORED name is never judged again (only its format is), so an existing agent with such a name is
still listed, assigned and named by automatic comments.

**An existing agent or person with such a name can be changed (CL-683).** The audit accepts a value that looks like a
key only when it is EXACTLY the id of a principal stored at that moment (the whole string, no trim, no case folding),
wherever the value stands: the target, the outcome, the transition, any evidence value or key, any element of a list.
So such an agent (it can come from the config files) can be edited, flagged, made a member, re-keyed, given rights,
written to, made a project's lead or the assistant, opened in a terminal and removed, and such a person can be changed
like any other. What does not change: a NEW name (the target of `agents.create`, `users.create`, `lead.choose` and
`desktop.lead_create` is never accepted this way, so the audit still refuses it, also behind the check above); a
configured `CHL_OWNER_USER_ID` that looks like a key (the first account is still refused at setup); a lead's delegated
write on such an agent (refused when it is bound: "Request contains key-like data"); and any other value that looks like
a key, refused with "A value looks like a key: nothing was changed" (`{"field": "evidence", "reason": "key_like"}`).

**Avatars: Not available.** There is no avatar field, upload or image on the server. The web app draws the first
character of the display name (round for people, square for agents). A client that wants pictures must
bring its own mapping from principal id to image.

## Milestones

A milestone groups tickets of one project towards a target; it needs the project's `milestones` feature (409
`feature_off` otherwise) and never changes its tickets by its own state.

- Id `ms_…`. **Key** `CL-M3`: the project key, `-M`, and the project's milestone number. The key is *derived* on
  every read and never stored, so when a project key changes (only possible while the project has no tickets) every
  milestone key of that project changes with it. Hold milestones by id.
- `state`: `planned`, `active`, `done`, `cancelled`. `planned` and `active` move both ways; either can go to `done`
  or `cancelled`, which freezes title, description, target date and owner; `done` and `cancelled` can reopen to
  `active`.
- **Archived** is separate from state: only a `done` or `cancelled` milestone can be archived; it is read-only
  until restored and restoring keeps its state. A milestone without any history can be deleted; otherwise cancel and
  archive it.
- **Hand-off**: a person hands a milestone's Backlog tickets to a lead agent. Each ticket moves to Planned,
  assigned to that lead, and gets one `planned` delivery. It can be withdrawn while every delivery is still
  pending. Events: `milestone.handoff`, `milestone.handoff_withdrawn`.
- Events for all of this are in `events.md`; progress and burn-up are `GET /api/milestones/{ref}/progress` and
  `/burnup`.

## Releases

A release hangs on one real **carrier ticket** and on the Done tickets it archives.

- Id `rl_…`; a per-project `number` that is never reused. `state`: `draft` or `published`. One open draft per project.
  The `version` is optional, unique per project, and follows the project's release scheme (`date` or `semver`) that
  was copied from its release repository when the draft was made.
- The carrier ticket is created with the draft, assigned to the lead, labelled `release`, and carries the one
  `release` delivery. Publishing moves it to Review. Recording the tag freezes the draft.
- Publishing is the lead's, after a person asked for it; a person deletes a draft; an admin **tombstones** a
  published release: its row stays (`deletedAt`), tickets stay archived, and `release.deleted` carries
  `tombstone: true`. Tombstones do not appear in lists.
- A tagged draft that is not published can be deleted by an admin only (any other person: 403). An open publish
  request is withdrawn first, in the same transaction; `release.deleted` then also carries the version, the tag URL
  and `publishRequestWithdrawn`.
- Releases need the project's `releases` feature (409 `feature_off` otherwise).

## The team snapshot: `GET /api/team`

```json
{"v":1,"ts":"2026-09-30T21:00:00Z","sessions":[{"name":"acme","agents":[
  {"name":"loop-lead","status":"working","paneId":"p1","workspaceId":"w1","contextLine":"CL-85: writing docs","lead":null,"unsentInput":null}]}]}
```

The snapshot is uploaded by the team probe (`scripts/team-probe.sh`, every 30 seconds) with
`PUT /api/team/snapshot`; `docs/team.schema.json` describes that **upload**. Until the first upload `GET` returns
`{"v":1,"ts":"","sessions":[]}`. A viewer may rely on the fields below.

| Field | Rely on it? | Notes |
|---|---|---|
| `v` | yes | Always 1. |
| `ts` | yes, as the probe's clock | ISO 8601 with a UTC offset. Freshness is decided on the server's own receive time, not `ts`; a snapshot older than 300 seconds counts as missing. |
| `sessions` | yes | The herdr sessions with a probe. At most 64. |
| `sessions[].name` | yes | A herdr session (`^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$`); unique. |
| `sessions[].agents` | yes | At most 512 per session. |
| `sessions[].agents[].name` | yes | Unique inside a session. |
| `…status` | yes, with `agents-and-states.md` | `working`, `idle`, `done`, `blocked`, `unknown`. |
| `…paneId` | yes, may be null | A herdr identifier; not stable across a herdr restart. |
| `…workspaceId` | yes, may be null | A herdr identifier; same caveat. |
| `…contextLine` | display only | At most 200 characters of the pane's own line, cleaned of control characters and secret-looking text. It is the agent's words, not a fact. |
| `…lead` | yes, may be null | Added by the server on `GET`: the registered lead a worker belongs to. **Not in** `team.schema.json`. |
| `…unsentInput` | display only | Added by the server: `typed`, `unknown` or null, for idle or done lanes whose input box holds text, shown for 5 minutes. **Not in** `team.schema.json`. Nothing is ever sent to the lane. |

The upload schema has `additionalProperties: false` at every level, so new fields arrive through a new `v` or
through server-side additions like `lead`. Ignore keys you do not know. The snapshot carries **no** model field and
no ticket: use `ticket.progress` and the board for that. A `team.updated` event is a signal to refetch; it has no
payload.

**A snapshot never says it is old.** `GET /api/team` returns the last snapshot however old it is: the server's receive
time is not in the answer, and `team.updated` fires only when something changed. If the probe stops, the last statuses
stay. A client must not keep drawing `working` for ever: treat a snapshot whose `ts` is older than about 5 minutes (the
server's own limit is 300 seconds) as unknown, and say so in the picture. `GET /api/watchdog` reports
`monitoring: unavailable:snapshot_stale` only while the watchdog is not off. **Not available:** a `receivedAt` or `fresh`
field on `GET /api/team`.

**Not available:** per-lane history (only the last snapshot is kept), a lane's pane text beyond `contextLine`.

## Sources and values

| Source | Value | Meaning |
|---|---|---|
| `domain.project_rules.PROJECT_SLUG_RE` | `^[a-z0-9][a-z0-9-]{0,63}$` | Project slug |
| `domain.project_rules.PROJECT_KEY_RE` | `^[A-Z][A-Z0-9]{1,7}$` | Project key |
| `ids.TICKET_KEY_RE` | `^[A-Z][A-Z0-9]{1,7}-[1-9][0-9]{0,8}(\.[1-9][0-9]{0,2})?$` | Ticket key; `CL-111.2` is a subtask of `CL-111` |
| `ids.MILESTONE_KEY_RE` | `^[A-Z][A-Z0-9]{1,7}-M[1-9][0-9]{0,5}$` | Milestone key |
| `ids.PRINCIPAL_ID_RE` | `^[a-z0-9][a-z0-9-]{1,31}$` | Principal id |
| `contracts.projects.ProjectOut.color` | `coral` `tangerine` `circle` `mist` `ink` | Project colour |
| `contracts.projects.ProjectOut.icon` | `home` `inbox` `bot` `spark` `users` `star` `folder` | Project icon |
| `contracts.milestones.MilestoneState` | `planned` `active` `done` `cancelled` | Milestone state |
| `contracts.releases.ReleaseState` | `draft` `published` | Release state |
| `contracts.releases.ReleaseScheme` | `date` `semver` | Release version scheme |
| `contracts.common.PrincipalKind` | `user` `agent` `system` | Principal kinds |
| `contracts.common.AgentRole` | `lead` `router` `probe` | Agent roles |
| `contracts.common.UserRole` | `admin` `member` | User roles |
| `contracts.team.TeamAgent.unsent_input` | `typed` `unknown` | Values of `unsentInput` besides null |
| `domain.team.CONTEXT_LINE_MAX` | `200` | Characters of `contextLine` |
| `domain.team.INPUT_FRESH_S` | `300` | Seconds `unsentInput` is shown |
| `domain.team.MAX_BODY_BYTES` | `262144` | Bytes of an upload |
