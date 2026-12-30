# Agents and states

What a client can know about what an agent is doing, where each fact comes from, and what it does not prove.
The table at the end lists the source of each value.

**A state never proves that a task succeeded.** No state below, and no event, says that work is correct,
finished, merged or accepted. A ticket is finished when a person moves it to Done.

## There is no single agent state

crewhub-loops does not keep one "agent state" with values such as idle or working. What exists is three
separate things from three different sources. Do not merge them into one label.

| Kind | Values | Who decides | Where you read it |
|---|---|---|---|
| **Lane status** (what herdr sees in a pane) | `working`, `idle`, `done`, `blocked`, `unknown` | herdr, passed on by the probe. The server never computes it. | `GET /api/team`, per agent |
| **Ticket watch state** | `stalled`, `attention`, or none | The watchdog, on the server, from the lane status and the ticket's activity. | `stall` and `stallDetail` on a ticket, `GET /api/watchdog`, `ticket.stalled` and `ticket.resumed` events |
| **Ticket facts** | `agentWorking`, `waitingOn`, `waitingOnHuman`, `blocked`, `status` | The server, from the ticket and the snapshot. | Every ticket summary |

Not found in the code: an "offline", "dead" or "crashed" state, a "waiting on a person" state of an agent, and
an agent state computed by the watchdog. A lane that is missing from the snapshot is unknown, not offline.

## Lane status (from herdr, via the probe)

The probe (`scripts/team-probe.sh`) reads `herdr agent list` every 30 seconds and uploads a snapshot with
`PUT /api/team/snapshot`; a value herdr adds later arrives as `unknown`. `GET /api/team` returns the last
snapshot: `{v, ts, sessions: [...]}` with, per agent, `name`, `status`, `paneId`, `workspaceId`,
`contextLine`, `lead` (the lead a worker belongs to) and `unsentInput` (see `team-and-projects.md`).
The snapshot has two clocks: `ts` is the probe's, the server keeps its own receive time and judges
freshness by that.

| Status | Means | A client may conclude | A client may not conclude |
|---|---|---|---|
| `working` | herdr reports the agent in the pane as active right now. | The pane is busy at snapshot time. | That it works on a particular ticket, makes progress, or will succeed. A worker's line counts only for the ticket whose key it names (for none if the key is another lead's); only a worker line with no key counts for all of its lead's tickets. |
| `idle` | herdr reports the agent waiting for input. | Nothing is running in that pane at snapshot time. | That the task is done, or that the agent is healthy. |
| `done` | herdr's own pane status. | Only what herdr means by it. | That the **ticket** is done. Ticket Done is a ticket status a person sets. |
| `blocked` | herdr reports the agent stuck on a prompt. The watchdog reads it as an approval dialog. | The agent cannot continue without input. | That a ticket is blocked (that is `blockedBy` on the ticket), or what the prompt asks. |
| `unknown` | herdr could not tell (often a starting agent). | Nothing. | Anything. The watchdog gives no verdict for a lead with an unknown member. |

**Freshness.** A snapshot older than 300 seconds (by the server's receive time) counts as no snapshot: every
`agentWorking` becomes `false` and the watchdog is unavailable. So `agentWorking: false` with a silent probe does
not mean idle. `GET /api/watchdog` says so in `monitoring` (below).

## Ticket facts

- `agentWorking`: the ticket is `in_progress`, its assignee is an agent, and in a fresh snapshot the assignee's lane
  (or one of its workers for that ticket) is `working`. A worker whose line names a ticket key counts only for that
  ticket; a worker without one counts for all the lead's tickets.
- `waitingOn`, `waitingOnHuman`: who has to act next. `waitingOnHuman` is true for an `in_progress` ticket waiting
  on a person. "Waiting on a person" exists only here, on the ticket. A progress line of kind `question` does
  **not** set it.
- `blocked`, `blockedBy`, `blocking`: ticket relations, created by `crewhub ticket block` or the UI.
- `status`: `backlog`, `planned`, `in_progress`, `review`, `done`. Agents cannot move a ticket to Done.
- `resolution`, `resolutionReason`: how a `done` ticket closed. `null` is done as planned; `rejected` is "won't do",
  a person's act like Done (agents get 403 `human_only_done`), with a required reason of 1 to 280 characters. A
  rejected ticket stays `status: "done"`, so every rule that treats Done as closed still holds (it waits on nobody,
  it can be archived, the open counts and the watchdog skip it). What differs: a milestone does not count it as
  scope or completed (`rejected` counts it apart; the burn-up replays the resolution history, so a ticket counts again from the day it was reopened and never for the days it was rejected, rejected work was never delivered), a release never takes it, and **a rejected blocker never
  releases** the tickets it blocks: they stay `blocked`, their `blockedBy` row says `rejected: true`, and a person
  removes the relation or reopens the blocker (`rejected` is set on `blockedBy` rows; a rejected ticket cannot be
  added as a blocker: 409 `conflict`). Moving the ticket out of Done clears the resolution, and only a person may do
  that (an agent gets 403 `human_only_done`); the history keeps it.

## The watchdog: `stalled` and `attention`

The watchdog is a thread in the API process. The numbers in this section are the defaults; an installation sets them with `CHL_*` settings. It ticks every 120 seconds (mode `observe` by default; `off` stops the
thread; `nudge` also sends messages, and only for projects that switched the `watchdog_nudge` feature on).

**Which tickets it looks at.** Only tickets in `in_progress` whose assignee is an enabled agent with role
`lead`. Excluded, first match wins: not in progress, archived, project archived, no lead assignee, waiting on a
person, blocked by a blocker a *person* created, labelled `awaiting-deploy` in a project with Deploy on,
labelled `smoke`.

**How it decides.** It looks at the assignee's lane and the lane's workers (same herdr session, `<stem>-*` of
`<stem>-lead`) in a fresh snapshot. A member *attends* the ticket when it is `working` and is a worker, or is the
lead whose `contextLine` names this ticket's key or names none of its open tickets. The code's own caveat: this is
"ticket-scoping inference, not proof".

| Result | When | What happens |
|---|---|---|
| `attention` | Nobody attends, no member is `working`, and at least one is `blocked`. | Opens **at once**, without waiting. Only a change of the verdict, reassignment or an exclusion closes it: ordinary activity does not. No message to the lead; in `nudge` mode one notification to the coordinator. |
| `stalled` | Nobody attends, continuously for 10 minutes by observation, **and** no allow-listed activity on the ticket for 20 minutes. | Opens. In `nudge` mode the lead gets a `stalled` delivery (at most 2 nudges, the second at least 30 minutes after the first); an unanswered second nudge is reported to the coordinator after another 15 minutes. |
| no verdict | The snapshot is missing or stale, the lead is unregistered or restarting, the lane or session is missing, a member is `unknown`. | Nothing opens, nothing advances. |

Activity that ends a `stalled` episode: a change of status, assignee, waiting-on, title or body; a normal comment
(posted, edited or deleted); a progress line from either source; a bound attachment; the first add of a new
link target. Not counted: deliveries, system comments, anything the watchdog writes. A lane that becomes `working`
also ends either state (`attending`). Sends are also limited: a 30 minute cooldown per ticket, 3 stall nudges per
agent per hour, 5 per tick, one grouped delivery per lead and tick. Detection never waits for those limits.

After a short restart of the server (a deploy) nothing opens or sends for about 4 minutes, so a state can appear a
little late.

**What you may conclude.** `stalled`: nobody was observed working on it for a while and nothing was recorded.
Not proof that the agent died, nor that no work happens. `attention`: a lane was stuck on a prompt while nobody else
worked. **What you may not conclude.** The absence of a state is not health: monitoring can be off, stale or
partial, tickets may be excluded, and the default mode only observes. `ticket.resumed` with resolution `activity`
or `attending` does not say the work is right or finished.

### `GET /api/watchdog`

Admins and any agent key may read it (403 for a member). It returns the health block (the same block rides
`/api/health` for a signed-in caller) plus the open states:

```
mode: "off" | "observe" | "nudge"
lastTickAt: string | null          finish time of the newest tick (an error tick counts)
stopped: boolean                   mode is not off and no tick for 3 x the interval
lastError: string | null           class name of the newest error, only if no good tick since
monitoring: "ok" | "unavailable:off" | "unavailable:snapshot_missing" | "unavailable:snapshot_stale" | "partial:<unmonitored>/<candidates>"
transport: {oldestPendingDeliveryS, unsentNotifications, inputObstructed}
openStalled, openAttention: integer
open: [{ticket: TicketSummary, stall: StallDetail}]    oldest quiet first, at most 200
```

`stall` (also `stallDetail` on a ticket) is `{state, quietSince, detectedAt, quietMinutes, nudges, lastNudgeAt,
deliveryRecipientId, escalatedAt, escalationOutcome}`; `quietMinutes` is computed at request time and `nudges`
counts nudges actually made. An open state is shown only while the ticket is `in_progress` and not archived, read
live, so the screen does not wait for the next tick. The events are `ticket.stalled` and `ticket.resumed`
(`events.md`). An escalation to the coordinator is a notification and has no event.

## `ticket.progress` lines

A progress line is a short status text (at most 200 characters) that a lead lane attaches to one of its tickets.
It is the agent's own claim: nothing checks it.

- Two writers, one store. `crewhub ticket progress REF "text" [--kind start|update|done|question] [--on PERSON]` (lead agents
  only; `POST /api/tickets/{ref}/progress`), source `cli`. A `question` card with `--on` (body field `addressee`; default: the ticket's creator
  when a person, else 400) starts a wait on that person unless the ticket already waits on a person. The response includes
  `waitingOn` and `waitChanged`. See "Asking a person" in `docs/agents.md`. Question cards are being retired (CL-272).
  They still work this release. Use `crewhub ticket ask` to ask a round of questions on any ticket. The probe turns a lane's
  `contextLine` into a line (source `herdr`) on the ticket whose key it names, else on the agent's only
  `in_progress` ticket; a worker's line is shown as `<worker>: <line>` on its lead's ticket.
- `kind` is what the writer says, or a guess from the text: a leading `word:` (`klaar:`, `bezig:`, `vraag:`…), the first
  words (`done`, `merged`, `live`, `shipped`, `waiting`, `blocked`, …) or a trailing `?`. **A `done` line is a word in a
  sentence, not evidence that the work is done.**
- Each ticket, agent and worker combination can store one line every 180 seconds, or every 60 seconds for `done` or
  `question` after a different kind. Repeating the last text returns the stored line with HTTP 200. A different line sent
  too soon gets HTTP 429 `progress_rate`. The API gives the delay in seconds in `Retry-After` and `error.detail.retryAfter`.
  The CLI prints a note and exits 0.
- A rate-limited explicit question card (`kind: question`) stores no new progress line. In the 429 response,
  `error.detail.waitingOn` names the person the ticket
  now waits on. `error.detail.asked` is true only when this request started that wait. It is false when the ticket kept an existing
  wait, even if the request named the same person. A question inferred from the text alone never starts a wait
  and has no `asked` or `waitingOn` fields in its rate-limit response.
- Every stored line is activity for the watchdog and ends a `stalled` episode.
- Read them with `GET /api/tickets/{ref}/progress` (newest first, pages of 50, max 100):
  `{progress: [{id, agent, kind, text, worker, source, createdAt}], nextCursor}`, or follow `ticket.progress`
  events (`{ticket, agent, kind, text}`, actor the lead lane). `for=me` leaves them out unless `types` asks.
  They are not in the activity feed and wake nobody.

## Configured versus observed model

| | Configured (desired) | Observed |
|---|---|---|
| What | What the lane's profile or settings say: `model`, `effort`, `account`, `permissionMode`, `kind`. Policy overrides are configuration too. | What the probe saw in the pane's process: the same fields, plus `source` (`probe` or `started`) and `observedAt`. |
| Where | `desired` on each lane of `GET /api/lanes`, and `lane` on each agent of `GET /api/agents`. | `observed` on the same objects. |
| Needs | An admin (`GET /api/lanes`; the crewhub lead's admin key reads it without cwd, env and resume ids). `GET /api/agents` always carries `lane`. | The same, and the probe's third pass (`PUT /api/team/runtime`). |

The team snapshot (`GET /api/team`) carries **no** model field. `drift` lists the names of fields where both sides are
known and differ; `drift: null` means the lane was never observed, `[]` means observed with no known difference.
An unknown side is never drift, and unknown is not "the same". An observed model is shown only when its id is in the
profile or override inventory, otherwise it is null. `source: "started"` is what a start used, not proof of what
runs now. Observations not seen for 24 hours are pruned. Treat a model as a label to display, never as
authority.

## Sources and values

| Source | Value | Meaning |
|---|---|---|
| `domain.team.AGENT_STATUSES` | `working` `idle` `done` `blocked` `unknown` | Lane status |
| `domain.watchdog.KNOWN_STATUSES` | `working` `idle` `done` `blocked` | Statuses the watchdog judges; `unknown` gives no verdict |
| `contracts.tickets.StallState` | `stalled` `attention` | Ticket watch state |
| `contracts.events.TicketStalledPayload.reason` | `stalled` `attention` | Reason on `ticket.stalled` |
| `contracts.events.TicketResumedPayload.resolution` | `activity` `attending` `excluded` `reassigned` | Resolution on `ticket.resumed` |
| `domain.watchdog_read.StateFilter` | `stalled` `attention` `waiting` `deploy` `blocked` | Values of `state=` on `GET /api/tickets` |
| `contracts.common.STATUSES` | `backlog` `planned` `in_progress` `review` `done` | Ticket status |
| `contracts.progress.ProgressKind` | `start` `update` `done` `question` | Kind of a progress line |
| `contracts.progress.PROGRESS_TEXT_MAX` | `200` | Characters per progress line |
| `domain.progress.RATE_SECONDS` | `180` | Seconds between two stored lines |
| `domain.progress.FLOOR_SECONDS` | `60` | Seconds for `done` and `question` after another kind |
| `domain.team.INPUT_FRESH_S` | `300` | Seconds `unsentInput` is shown |
| `domain.team.CONTEXT_LINE_MAX` | `200` | Characters of `contextLine` |
| `domain.watchdog.WatchdogConfig.mode` | `observe` | Default mode |
| `domain.watchdog.WatchdogConfig.interval_s` | `120` | Seconds between ticks |
| `domain.watchdog.WatchdogConfig.unattended_min` | `10` | Minutes unattended before `stalled` |
| `domain.watchdog.WatchdogConfig.quiet_min` | `20` | Minutes without activity before `stalled` |
| `domain.watchdog.WatchdogConfig.renudge_min` | `30` | Minutes between nudges |
| `domain.watchdog.WatchdogConfig.max_nudges` | `2` | Nudges per episode |
| `domain.watchdog.WatchdogConfig.escalate_after_nudge_min` | `15` | Minutes before an unanswered nudge is escalated |
| `domain.watchdog.WatchdogConfig.agent_cap_per_hour` | `3` | Stall nudges per agent per hour |
| `domain.watchdog.WatchdogConfig.tick_cap` | `5` | Nudges per tick |
| `domain.watchdog.WatchdogConfig.snapshot_max_age_s` | `300` | Seconds until a snapshot is stale |
| `domain.watchdog.WatchdogConfig.restart_grace_s` | `300` | Seconds a restart keeps continuity |
| `domain.watchdog.RESTART_GRACE_TICKS` | `2` | Ticks without sending after a short restart |
| `domain.watchdog.MAX_OPEN_EPISODES` | `200` | Open episodes handled per tick |
| `domain.runtime.PRUNE_S` | `86400` | Seconds until an unseen observation is pruned |
