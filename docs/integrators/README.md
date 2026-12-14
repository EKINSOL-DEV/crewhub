# Integrating with crewhub-loops

For people building a **separate client** on crewhub-loops as the driving service: for example CrewHub World, a
browser-based 3D world that shows every project as a building, the lead lane in the middle, and agents moving as
tickets change state. The existing docs (`docs/agents.md`, `docs/events.md`, `docs/team.md`) are written for a lead agent at the command line. This set is for integrators and
assumes you have not read the source.

An **integrator** is a program that is neither the web app nor a lane: it reads what crewhub-loops knows and shows or
uses it. The first one is read-mostly and must never invent state crewhub-loops does not have. That rule shapes
these documents: each one says what is a fact, where it comes from and what it does not prove, and marks
**Not available** where the code does not do something yet. Everything was read from `main`. Tests pin what can be pinned (event types and their filter and
emitted columns, every `GET` route with its query parameters and response model, the listed constants, the CLI
examples, the snapshot fields); the prose around them was checked by hand and by review, not by a test.

## The two access surfaces

| | The `crewhub` CLI | The HTTP API |
|---|---|---|
| How | `clients/crewhub.py` on the host: Unix socket, agent key read from a file | `/api/...` JSON over HTTP: through the same socket, through nginx on `127.0.0.1:8091` or the production URL |
| Identity | An agent key (`CREWHUB_AGENT`, key file) | The same agent key as `Authorization: Bearer`, or a person's session cookie |
| Reads | `me`, `queue`, one ticket and its comments, releases, milestones, chat, `watch` | Everything in `read-model.md` |
| Stream | `crewhub watch --json`: events as lines, with a resumable cursor file | `GET /api/events/stream`: NDJSON, resume with `after=` |
| Machine output | `--json` (not always the raw API answer) | JSON |
| Needs | A process on the host with the key file | A way to reach the port and pass the Host/Origin guard; **no CORS**, so not from a browser page on another origin (proposal L8 adds it for the chat routes) |

Which one for what:

- **A snapshot and then a stream** (what a world client does): the HTTP API. The CLI has no command to list
  projects or tickets.
- **Following events from a local process with the least code:** `crewhub watch --json --label <yours>`. It handles
  the 300 second stream end, the reconnect and the cursor for you.
- **A browser:** never directly for reads. Put a small local relay in front; see `identity-and-access.md`. The chat bubbles
  of CrewHub World read the chat through the relay's viewer key (`GET /api/dm/...`, read only, the `dm.*` events); the chat
  itself is loops' own web app in a frame (`?chat=<agent id>` opens one agent's chat; the HTML says who may frame it).

## Reading order

1. This file, for the map and the open points.
2. `identity-and-access.md`: how you get a key, what it may do, and why a browser needs a relay.
3. `read-model.md`: the snapshot you load.
4. `events.md`: the stream you follow, and how to resume without a gap.
5. `agents-and-states.md`: what "working", "stalled" and the others mean, and what they do not prove.
6. `team-and-projects.md`: what is stable per project, lanes, people and the team snapshot.
7. `cli.md`: the CLI, if you use it.
8. `stability.md`: what may change and how you will hear about it.

A state never proves that a task succeeded. Keep that sentence in mind for everything you draw.

## Not available today

Short list; the details are in each file.

- A read-only credential, and a credential limited to some projects (`identity-and-access.md`).
- A way for a browser on another origin to call the API (`identity-and-access.md`).
- A tail-of-the-log value and a one-call snapshot (`read-model.md`, `events.md`).
- Machine-readable event payload schemas and a type registry (`events.md`).
- `attachment.added` as an event (accepted as a filter, never emitted).
- Avatars (`team-and-projects.md`).
- Whether a person is online.
- A cheap way to read the current event tail (a host opens the stream before it loads; see `events.md`).
- Which ticket a worker is on, other than through its status line (`contextLine`, `ticket.progress`).
- A Claude Code lane's real token usage.
- CLI commands to list projects, tickets, agents or the team, and to read the watchdog (`cli.md`).
- An API version, a changelog, deprecation headers (`stability.md`).

## Proposed changes

These need a code change, so they are **not** built in this task. Each is a candidate ticket for the integrator
team.

**How the first integrator runs.** CrewHub World is a small host process next to crewhub-loops on the same machine.
It reads loops over the Unix socket with a read-only agent key (the viewer key, L1, `identity-and-access.md`), holds one event stream,
never writes to loops, and serves the 3D world to the browser on loopback. Only the chat bubbles in the world's page
act as the person, with their own loops session, against loops' own DM routes. That is Option A in
`identity-and-access.md`, with the relay being the host process. Nothing below blocks phase 1.

### From the CrewHub World plan

| # | Proposal | Reason | Needed by |
|---|---|---|---|
| L1 | **Done:** the viewer key, an external bot flag (`agents.viewer`): an exact table of GET routes, no write at all, paced and logged (`identity-and-access.md`, "The viewer key"). | A `probe` key reads nothing since CL-295 and a `lead` key can write tickets; the host needed a key that cannot. | Before production |
| L2 | Publish JSON Schemas (or generated TypeScript types) for `Envelope`, `ProjectOut`, `TicketCard`, `BoardResponse`, `TeamSnapshot`, `AgentOut`, with a drift test, as done for `team.schema.json`. | OpenAPI is disabled (`api/main.py`, `openapi_url=None`). The host validates every response at runtime. | Phase 1 (hand-written validators until then) |
| L3 | `TeamAgent.ticketKey` (derived, nullable): the in-progress ticket a lane or worker is on, using the server's existing key rule. | The server already credits workers to tickets (`domain/progress.py`); re-parsing `contextLine` in CrewHub duplicates a rule that can drift. | Phase 3 |
| L4 | `ticket.updated` payload: the new `assigneeId` and `waitingOnId` when those changed. | Saves a ticket re-read for the two changes that move agents and objects. | Phase 3 (optional) |
| L5 | Payload-free DM envelopes (`dm.created`, `dm.answered`: agent id and thread id only) visible to the `viewer` role. | Without it the world shows no DM activity (`api/stream.py`). Accepted for now. | Optional |
| L6 | An explicit role attribute on agents, or a documented convention, that a client can read. | Rooms by role then rest on a fact instead of a name rule (`<stem>-dev-n`, `<stem>-analyst-n`, `<stem>-design-n`). | Optional |
| L7 | One line in `docs/agents-briefing-snippet.md` pointing to `crewhub-world where`. | Agents learn that they can look themselves up. | Phase 6 |
| L8 (done, CL-494 step 4: `CHL_WORLD_ORIGIN`, one origin, four GET routes, the person's own chat; see `identity-and-access.md`) | CORS for the configured CrewHub origins: `Access-Control-Allow-Origin` (never `*`) with credentials, for the bubble routes and the person's event stream only, reusing `CHL_ALLOWED_ORIGINS`. | The chat bubbles run in the world's page with the person's own session; without CORS the browser refuses the responses. | Phase 2 |

Open point for L8: the session cookie is `SameSite=Lax`. A world page on loopback and loops on the production URL are
different sites, so the browser will not send the cookie on a cross-site `fetch`; CORS alone may not be enough.
Loopback to loopback (`127.0.0.1:8091`) is same-site, but its origin must then be in `CHL_ALLOWED_ORIGINS`.

Not proposed, because they were dropped: a `/world/` mount in nginx, a sign-in `next` path, server-side world storage
(`/api/world/layout`), and `crewhub world` CLI commands (the lookup becomes a CrewHub-side tool, `crewhub-world where`).

### Further findings from reading the code for these documents

The same integrator would meet these. They are not in the plan above.

1. **An event type registry.** One list in code that every `tx.emit` is checked against, used by the `types`
   filter, the envelope model and the docs. Why: `attachment.added` is accepted by `types=` but never emitted, and a
   literal type given to `emit` is only checked by a test (`test_no_emitted_type_is_outside_the_filter_list_and_the_readme_says_so`,
   CL-124, which closed the ten administration types that were written but missing from the contract). The registry
   would also hold per-type payload schemas (L2 covers the envelope and the read models).
2. **A tail value and a consistent snapshot.** Give every snapshot endpoint (or one `GET /api/snapshot`) a `seq` it is
   consistent with, and add `GET /api/events/tail`. Why: today a client reads the tail with a filter that matches
   nothing (`events.md`), or opens the stream before it loads and replays overlapping events.
3. **Uniform `--json` in the CLI.** Make `--json` always the raw API answer (`ticket show` keeps only 5 comments;
   several commands combine calls), print errors as JSON when `--json` is set, and add read commands for projects,
   tickets, agents, the team and the watchdog, plus a one-shot `events` command. Why: `cli.md` lists what an
   integrator cannot do without HTTP.
4. **Events for changes that emit none.** An admin's membership or feature change, deleting an attachment, and
   creating or changing users write no event (only delegated agent writes emit the first two). Emit them so a client
   following events sees them.
5. **Reads that write.** `GET /api/deliveries`, `GET /api/deliveries/dm-due` (lease sweep) and
   `GET /api/agent-actions` (expiry escalation) write events. Move that to a background job so a read is a read.
6. **Milestone keys follow the project key.** The key is derived on read, so a project key change (allowed while the
   project has no tickets) renames every milestone key. Either lock the project key once milestones exist or store
   the milestone key.
7. **Avatars.** An avatar field or endpoint for people and agents, if a client is to show pictures.
8. **Stability tooling.** An API version header, a changelog for `docs/integrators/`, `Deprecation` and `Sunset`
   headers on deprecated routes, and a generated OpenAPI file (`openapi_url` is `None`) kept in sync by a test
   (`stability.md`, `read-model.md`).
9. **Model and lane state for a non-admin.** The configured and observed model are on `GET /api/lanes`, which is for
   admins (and, redacted, the crewhub lead); if another client should show them, expose the observed model on
   `GET /api/team` or a read-only endpoint.
10. **Say when the team snapshot is old.** Put the server's receive time (or a `fresh` flag) on `GET /api/team`, and
    make `monitoring` report a stale snapshot also when the watchdog mode is `off`. Why: today a dead probe leaves
    every lane looking `working` for ever.
11. **Document fix.** `docs/team.md` lists two probe writes; the probe may also `PUT /api/team/runtime`.
    (`docs/team.md` is an existing document owned by the agents team; changing it is not part of this task.)
