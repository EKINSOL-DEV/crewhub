# Lane wakes: when a wake goes out as a nudge

The lane watch (CL-82) turns a worker lane that is blocked, at capacity or asking a question into an alert. Whether that alert
**wakes** its lead (a delivery of reason `lane`, typed into the lead's pane) is decided in `domain/lanes.py`, `_suppression`, and
judged again by the rules of NOW every time the wake is about to be typed (`domain/deliveries.py`, `lane_allowed`).

A wake goes out as a nudge only when **all three** hold:

| Rule | Setting | Default |
|---|---|---|
| The mode is `nudge` | the global feature `lane_wakes` (`observe` or `nudge`) | `observe` |
| The lane's name is on the allowlist | `CHL_LANE_NUDGE_LANES`, CSV of lane names | **empty = every lane** |
| Its lead is on the lead list | `CHL_LANE_NUDGE_LEADS`, CSV of agent names | **empty = every lead** |

**An empty list is no limit (CL-467).** A new install: the switch on and an empty list means every lead gets wakes. "Every lead" is
only the agents of the role `lead` in this installation's inventory that are switched on, not external bots, not builder readers and
not superseded by a successor (`LEAD_AGENT_SQL` in `domain/deliveries.py`): never a builder, a worker, a probe, a router or a
stand-in. A **non-empty** list is still a limit: only those lanes, only those leads. What stays whatever the lists say: a lead hears
only about its OWN helpers, the caps below (one wake per lane per 10 minutes, the per-lead hour cap), the held transport, the
per-recipient lock, the check again at the claim and quiet/ack. An empty list can **no longer mean nobody**: the only way to switch
wakes off is the switch itself (Settings, Features, "Keep your leads going", Off) or the mode `observe`. To let only the lanes of a
rehearsal wake their lead: `CHL_LANE_NUDGE_LANES=cl-rehearsal-1` and `CHL_LANE_NUDGE_LEADS=loop-lead`; every other lane stays suppressed.

**Two brakes.** Brake **#1 is the operator's**: `CHL_LANE_WAKES_FORCE_OFF=1` (in `.env.prod`, passed by `compose.yaml`; needs the api container recreated) stops ALL lane wakes, whatever the owner's switch says: no wake is opened, none is claimed or typed, and the held-back summary goes out with them. It can only switch things off; alerts are still recorded (as in `observe`). The owner's switch in Settings is left exactly as it was, and its card says "Paused by the operator. Your switch is kept." `/api/health` shows one boolean, `laneWakesForcedOff`, to everybody (no secret); the server logs one fixed line at start while it is on. Brake **#2 is the owner's switch** (Settings, Features, "Keep your leads going", Off, or the mode `observe`), which needs the owner's session. The brake is read where the mode of a lane wake is judged (`features.global_feature_mode` for the open and the summary, `deliveries._mode_is_nudge` for the claim and the send), so no road goes past it.

**Parsing.** Comma separated; spaces around a name and empty items are ignored; names are exact, **case included**
(`CL-Rehearsal-1` is not `cl-rehearsal-1`). There is **no wildcard**: `*` or `cl-*` only match a lane literally named that, which
no lane is.

**Where to set it.** In `.env.prod` on the host (`CHL_LANE_NUDGE_LANES`, `CHL_LANE_NUDGE_LEADS`); `compose.yaml` passes both to the
`api` service with an empty default for the lanes. The API reads them at start, so a change needs the **api container recreated**
(`docker compose up -d api`), not a restart of the lane-watch or the postman.

**A queued wake is judged by the rules of the moment it is typed.** Lane-due, the claim and `/started` all check the mode, the lane
and the lead again with the current settings. A wake they no longer allow (a lane removed from the list, a lead no longer in a
non-empty list after a restart, the mode back to `observe`) ends `obsolete` with `last_error: not_allowed`, is never claimed or typed, and does not keep
`lane-due` true.

**Old episodes are not promoted.** An alert that was suppressed when it opened (mode `observe`, a lane or lead not allowed) stays
suppressed for the rest of its episode, even if the rules change later: no surprise wake for something that happened before the
change. Only a NEW episode (the lane works again and gets blocked again) is judged by the new rules.

**Suppression code.** A lane or lead that is not allowed is stored as a suppressed alert with `suppressedReason: "not_nudge_lead"`.
There is no separate `not_nudge_lane` code: `lane_alerts.suppressed_reason` is a closed set in a CHECK constraint of migration 033,
and a new value would mean rebuilding the table. The one code stands for "this lane is not one that is nudged"; the rule order is
mode, recipient, lead and lane allowlist, per-lane cap, per-lead cap.

## Quiet alerts (K3b)

A lane that has been `idle` or `done` for 180 s, whose background jobs read as zero in the last 30 s, that waits on no
gate-queue command of its own, and that nobody acknowledged, wakes its lead once: `lane: [lv N] <name> idle since M min
[| ticket KEY] | last line: waiting | reported done | question | no report | background jobs: 0 | pane ...`.

- The probe reads the job count (the lane's mode line: `N shell(s)`, `N monitor(s)`) 181 s into the quiet and again every 30 s
  while it is positive or unknown. A line it does not recognise is `unknown`, never zero. A Codex lane stays `unknown`: no
  quiet wakes for it.
- A lane waiting in the gate queue is found by PID only: a process of `ekinsol-gate-slot --status` that descends from the
  pane's shell. A label that looks like the lane's name proves nothing.
- Evidence that says "not quiet" is a suppressed history row (`background`, `jobs_unknown`, `gate_waiting`, `quieted`, `acked`);
  when the evidence later satisfies the rule, a NEW row opens (`generation` + 1). One alert per episode wakes.
- `crewhub lane ack NAME [--session S]`: this quiet episode is acknowledged (an ack ends with the episode).
  `crewhub lane quiet NAME --for 60m` (`m` or `h`, at most 240m): no quiet wake for that long, for the lane's current session.
  Allowed for the lane's lead, an admin and the coordinator (the agent with the `is_coordinator` flag). A wake already queued
  when the mark is set ends `obsolete` (`lane_acked` / `lane_quieted`) and nothing is typed.

## After the lead's own input: `crewhub lane prompt` (CL-173)

A worker lane that its lead has just prompted (a broadcast, a 1:1) goes quiet when the work is done: that quiet is expected, and
waking the lead for it is noise. The server cannot see a bare `herdr agent prompt`, so a lead prompts a worker with

```
crewhub lane prompt dev-1 "continue with CL-9" [--session S]
```

It sends the prompt exactly like `herdr agent prompt` (a text may not start with `-`, at most 8000 characters), and then tells the
server that the lane's lead just gave it input: a **hold** on the lane's quiet wake for **15 minutes** (a `quiet` mark with `hold` = 1,
set by the lead). The prompt goes first; a lane that could not be prompted is not marked, and a mark that is refused (not the
lane's lead, an admin or the coordinator; two lanes of the name) leaves the prompt SENT and says so (do not send it again).

- A hold only **delays** the decision. While it runs, a quiet lane opens no alert and wakes nobody. A quiet that **outlives** the hold
  wakes the lead as any quiet does (a lead-started quiet of more than 15 minutes is a real one). A lane that works again ends the
  quiet and wakes nobody.
- `crewhub lane quiet NAME --for 60m` is the other thing: a mark set by hand **decides** the episode for good (the hold-less
  `quieted` of the quiet alerts above). When both run side by side, the hand-set one wins.
- A wake that is already queued when the hold is set is still typed, once (cancelling it would leave its alert open and the lane
  would never wake again). A mark set by hand with `lane quiet` does cancel a queued wake (`obsolete`, `lane_quieted`).
- A prompt typed with a bare `herdr agent prompt` is not seen: until the leads use `crewhub lane prompt` those quiets wake as before.
  (Workers have no crewhub key and receive no crewhub deliveries, so there is no server-side record of a lead's input to use.)

## When the lead cap holds wakes back: one summary an hour (CL-173)

A lead gets at most 6 wakes in a rolling hour (and a lane one per 10 minutes). What the lead cap holds back is stored as a suppressed
alert (`suppressedReason: "cap"`) and used to be lost. Now, once the hour has **room** again, **one** summary wake tells the lead which
lanes were held:

```
lane: [lv 31] held back by the cap: dev-71 x3, dev-64 x1
```

(the lane and the number of held alerts of the last hour, most first, at most 8 lanes). The summary is the newest held-back alert turned
into an open one (no extra table or column), so it **counts as one of the 6 wakes** of the hour and can never storm; there is at most one
summary an hour per lead, and none in `observe` mode or for a lead that is not a nudge lead. It is about several lanes: the lane it rides
on working again, or an ack or quiet mark of that lane, does not end it, and it is no wake of that lane for the per-lane cap (that lane's own
asking, dialog or stopped alert still wakes). It is resolved when it was typed, or after its hour. The carrier row keeps its original time
and reason in `evidence.heldFrom`; **a count of wakes or of held alerts excludes category `held back`** (the summary is not an alert of a
lane). The asking, dialog and stopped alerts are unchanged.

## Blocked alerts: what the line means

A lane that is `blocked` (herdr's own status for a tool waiting on a person) wakes its lead with one line, built by the server from
ids, numbers and closed categories only (`domain/lane_lines.py`), never from screen text:

```
lane: [lv 12] dev-1 blocked since 4 min | ticket AP-7 | last line: approval dialog | background jobs: 0 | pane w1:p1
```

| Part | Meaning |
|---|---|
| `[lv 12]` | The alert's own running number (`displaySeq`), to find it in the lane-watch state and in the alert history. |
| `dev-1 blocked` | The lane's name and its status. For this alert the status is `blocked`; a quiet alert says `idle` or `done`. |
| `since 4 min` | Whole minutes in this status, from stored times (a fresh block reads `0 min`). |
| `ticket AP-7` | The ticket the lane's own status line names, when it is one of its lead's in-progress tickets. When the status line names none of its lead's in-progress tickets, the field is **left out** of the line (CL-173: no `unknown`, and no guess from the lead's only in-progress ticket). |
| `last line: approval dialog` | What the lane is waiting for, from a closed set: `approval dialog` (the tool asks a person to approve something), `question form`, `at capacity`, `model switch`, `error`; a blocked lane whose screen shows none of these says `blocked`. |
| `background jobs: 0` | Background shells and monitors of the lane (`N`, `0`, or `unknown` when the count could not be read). |
| `pane w1:p1` | The herdr pane to look at. |

A `(reminder)` after the category marks a reminder of an earlier blocked alert. The alert kind exists in the schema and in the line
builder; the server does not open one yet.

**When it goes out.** A blocked alert needs the lane to be seen `blocked` on at least two observations, and, when a signal such as
the approval dialog is on the screen, that signal on at least two observations too: one glance at a dialog is not an alert. A
confirmed `blocked` passes the per-lane cap once (a lane wakes its lead at most once per 10 minutes, a lead at most 6 times per hour
across all its lanes), and it is judged by the same three rules as every wake (mode `nudge`, lane allowlist, lead list). In `observe`
mode the alert is stored with `suppressedReason: "mode_observe"` and nobody is woken.

**What to do.** Look at the pane. An `approval dialog` or `question form` needs a person's answer in that lane; `at capacity` or `model
switch` is the lane's own account or model limit; `error` is a failed tool. Nothing here acknowledges a blocked alert: it ends when
the lane works again, and a lane that is blocked again later is a new episode. (`crewhub lane ack` and `lane quiet` are for the quiet
alerts above.)

## The lane-watch unit (how it is installed, stopped and checked)

The lane watch is the host side of all of this: `scripts/lane-watch`, run by the systemd **user** unit `infra/crewhub-lane-watch.service`
as the agent `lane-watch`. It sweeps `herdr agent list` every 3 s, reads the screen of the lanes that need it, and PUTs the states to
`/api/lane-watch/observations`. It is read-only on the host: only `herdr agent list`, `agent read` and `pane process-info`, and
`ekinsol-gate-slot --status`; it never prompts, types, starts or focuses anything. A builder never installs it: it is a host step
(CL-98 K4), by the host's owner.

**Install** (on the host, from the deployed checkout):

```
cp infra/crewhub-lane-watch.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now crewhub-lane-watch
```

- **Session defaults.** Without `CHL_LANE_SESSIONS`, the watcher uses `CHL_INSTANCE`, the installation name,
  which defaults to `crewhub`. The installation name must match `^[a-z0-9][a-z0-9-]{0,31}$`. An empty value
  is invalid. Watched sessions must start with a letter, so set `CHL_LANE_SESSIONS` explicitly if the
  installation name starts with a digit. The checkout unit above uses these defaults.
  The service install sets `CHL_LANE_SESSIONS=default` and follows the server.
  The spool location is independent of the installation name.
- **Environment** comes from `~/.config/crewhub/lane-watch.env` (optional, `KEY=value` per line): `CREWHUB_SOCKET`,
  `CREWHUB_SECRETS_DIR` (the directory only: the key `agent-lane-watch.key` stays in its file, 0400, and is never printed),
  and the following watcher settings.
  - Set `CHL_LANE_SESSIONS` to a comma-separated list of this installation's real herdr sessions in the
    environment file or a unit drop-in. A session the watcher cannot list has no lane observations, wakes,
    labels or cleanup. At startup the watcher prints the session names and its reporting name. It logs the
    first failure to list each session.
  - In fixed-list mode, after the first answered PUT, the watcher reports each session the server knows
    from an agent or project that the list omits, including why a name cannot be watched when applicable.
    It reports again only when that set changes and leaves the configured list alone.
  - `CHL_LANE_WATCH_HOST` defaults to the hostname. It identifies the watcher the server binds the key to
    and stays fixed after the first PUT. The server uses the installation's working host to decide which
    lanes a gone pane clears.
  - `CHL_LANE_SPOOL` defaults to `~/.local/state/crewhub/lane-spool.jsonl`, mode 0600 in a 0700 directory.
    The watcher locks that directory itself (and the spool's `.lock` file), so one directory holds one watcher's spool:
    give a second watcher on the same machine a spool in a directory of its own.
- **The checkout** the unit runs is `~/Work/crewhub-loops`. If the deploy checkout is elsewhere, do not edit the unit: use a drop-in
  (`systemctl --user edit crewhub-lane-watch`) that sets `WorkingDirectory=` and a cleared-then-new `ExecStart=`. A drop-in is also the
  place for `Nice=10` and `CPUQuota=20%`.
- **Before the key exists** the agent `lane-watch` (role `probe`) must have been created by an admin and `lane_wakes` set (start with
  `observe`: alerts are stored as `mode_observe`, nobody is woken).

**The sandbox.** The unit has `PrivateTmp=true`, so it runs in a user namespace: inside it root's directories (`/`, `/run`, `/run/user`) are
unmapped and show up as the overflow uid (65534). The recipient lock of the postman (`$XDG_RUNTIME_DIR/crewhub-lanes`) judges its route with
that in mind: the overflow uid counts as root for an ancestor of the runtime directory only inside a real namespace, never as "ours", and
never for the runtime directory or `crewhub-lanes` themselves. (The ordinary ticket deliveries are typed by the postman agent's own
process, outside the namespace; the watcher types the lane wakes, the DMs and the coordinator notifications.)

**Stop and roll back.** `systemctl --user stop crewhub-lane-watch` stops the sweeps (the spool stays and is drained at the next
start); `systemctl --user disable --now crewhub-lane-watch` also keeps it from starting at login. To switch the wakes themselves
off set `lane_wakes` back to `off` (or `observe`): the data stays for analysis, and a wake already queued is judged again by the
rules of the moment it would be typed (see above).

**What to check after a start** (and every hour on a first night):

- `systemctl --user status crewhub-lane-watch`: active, `NRestarts` 0; `journalctl --user -u crewhub-lane-watch` has no errors and no key text.
- `GET /api/lane-watch/state` (an operator): the watched sessions' lanes are listed and `watcherAgeS` is below 10; `/api/health` shows
  `checks.laneWatch.state = ok`.
- In `observe` mode: no delivery of reason `lane` exists, and every lane alert has `suppressedReason: "mode_observe"`.
- The watcher's CPU over a few minutes, and the herdr log: only list and read calls, no prompt or send-keys.
- Spool health: the journal line "the spool compacted N unchanged rows" (the exact count), no `overflow`, no sequence gaps.

**Exit codes.** `0` ok; `1` a `--once` run could not deliver; `3` authentication or configuration (a 401/403, a missing key or a bad
setting): the unit does **not** restart on 3 (`RestartPreventExitStatus=3`), so a unit that stays dead after a start is
read from the journal, not restarted in a loop. A manual check: `python3 scripts/lane-watch --once` sweeps once and drains
the spool.
