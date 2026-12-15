# Team overview (T12)

A live picture of every herdr session, lane and worker. The data source for the `/team` page and for crewhub2's
Three.js world: a clean JSON endpoint plus one event.

```
herdr sessions ──(team-probe.sh, every 30 s)──▶ PUT /api/team/snapshot ──▶ team_snapshot (one row)
                                                                           │  └─ event team.updated
                                            GET /api/team ◀────────────────┘
```

## Endpoints

| Method | Path | Who | Notes |
|---|---|---|---|
| GET | `/api/team` | any signed-in human or agent (session cookie or agent key) | `{v: 1, ts: "", sessions: []}` until the probe reported once |
| PUT | `/api/team/snapshot` | agent role `probe` only (`team-probe`), everyone else 403 | 204; body limit 256 KiB (413) |
| PUT | `/api/team/inputs` | agent role `probe` only | 204; body limit 64 KiB (413); schema `docs/team-inputs.schema.json` |

The probe key is scoped in `auth/deps.py` (writes) and `auth/probe.py` (reads, CL-295). It may write `PUT /api/team/snapshot`, `/inputs`, `/runtime` (and the lane watch its own
`PUT /api/lane-watch/observations`), and gets 403 `forbidden` on every other write.

**What a probe may read (deny by default, by identity, matched on the route template).** The team probe: `GET /api/agents` (the bash probe's runtime pass; the Python probe reads
nothing). The lane watch: `GET /api/lane-watch/state`, `/alerts`, `/alerts/{ident}` (the three reads the server already scopes to it). Any other probe agent: nothing. Everything else,
a ticket, a project, the event feed, `GET /api/team`, `GET /api/auth/me` included, is 403 with the sentence "A probe key reads its own routes only". The builder key (`auth/builder.py`) and
the gate-sync key (`auth/gate_sync.py`) are probe-role agents with tables of their own, unchanged. **`crewhub me` (or any `crewhub <read>`) by hand with a probe identity is not a supported use**: it answers `forbidden: A probe key reads its own routes only` (HTTP 403, exit 1). `crewhub doctor` sends no request with the key (it checks the key file and the public health route), so it is unchanged. This list is what every shipped version of the probes calls (checked in the git history of both scripts); a
probe that needs a new read needs a line in the `ACCESS["probe_read"]` of the router that owns the route (joined by `probe_read_routes()`), which `assert_probe_routes` checks against the mounted routes at boot.

## Event

`team.updated` on the event stream and `GET /api/events`: an ordinary envelope with `project: null`,
`ticket: null`, `actor: {id: "team-probe", kind: "agent"}` and an **empty** `payload`. It carries no team data:
re-read `GET /api/team`. It is emitted when the `sessions` part of the snapshot changed; a PUT that only moves `ts`
stores the row without an event (an idle team would otherwise write 2880 events a day). Poll `GET /api/team` at
least every 30 s to keep `ts` fresh.

The comparison covers the whole `sessions` tree, so any change of status, context line, pane, agent or session emits
the event.

## JSON schema

The machine-readable schema is `docs/team.schema.json`, generated from the model
(`cd services/api && uv run python ../../scripts/gen_schemas.py`, which also writes `docs/team-inputs.schema.json`;
`check.sh` is red when a file and its model drift). camelCase; unknown keys are rejected (400 `validation_error`).

**Required keys:** every key is required, the nullable ones (`paneId`, `workspaceId`, `contextLine`) must be present
and may be `null`. The one exception is `v`, which defaults to `1` on PUT and is always present on GET.

```jsonc
{
  "v": 1,                                   // contract version, always 1 for now
  "ts": "2026-09-29T10:00:00Z",             // ISO-8601 date-time WITH an offset (Z or +02:00); naive times are rejected
  "sessions": [                             // ≤ 64, session names unique
    {
      "name": "acme",                    // herdr session name
      "agents": [                           // ≤ 512 per session, agent names unique within the session
        {
          "name": "loop-lead",                // herdr agent name (the pane id when unnamed)
          "status": "working",              // working | idle | done | blocked | unknown
          "paneId": "wT:p1",                // string | null
          "workspaceId": "wT",              // string | null
          "contextLine": "building T12"     // string ≤ 200 chars | null; tokens.context, else the terminal title
        }
      ]
    }
  ]
}
```

- **Identifiers** (session `name`, agent `name`, `paneId`, `workspaceId`) match `^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$`.
- **An agent is identified by `session.name` + `name`.** `paneId` is only a locator and changes when a pane is recreated.
- `contextLine` is rejected when it holds a C0/C1 control character (newline and tab included), a zero-width or
  bidi control, or a `chl_…` key. The probe strips ANSI sequences and controls and redacts key/token-like text
  (the product's own tokens `chl_`, `chp_`, `chh_`, `chs_`, GitHub, GitLab, Linear, Slack, AWS, JWT, `Bearer …`, `password=`/`api_key=`…) before it sends.
  The server also redacts, whatever the probe did (an old probe included): the user-info of a URL (`scheme://user:pass@host` → `scheme://[redacted]@host`), a PEM block (`-----BEGIN …`
  to the end of the line) and a long opaque token (24+ URL-safe characters with an upper-case letter, a lower-case letter and a digit). **Known limit:** this is best effort. A secret in
  free text that no pattern knows (a short password in a sentence) is stored and shown as the terminal reported it; the Team page says so in one line.
- `status` is herdr's `agent_status`; any value herdr adds later arrives as `unknown`.

### Versioning

`v` is the contract version. Additive, backwards-compatible changes (a new optional key on a response, a new status
value mapped to `unknown`) keep `v: 1`. Anything a consumer could trip over (a removed or renamed key, a changed
meaning, a new required key on PUT) bumps `v` and is announced here first. Consumers must check `v` and ignore
unknown keys on GET; the PUT side accepts only `v: 1` and rejects unknown keys.

### Lanes and workers

Sessions are the top level. Inside a session a lead lane is an agent, its workers are the agents whose name starts
with `<lead>-`, or `<stem>-` when the lead is called `<stem>-lead` (`loop-lead` leads `loop-dev-2`, `loop-dev-3`). The
server does not group; the page does (`apps/web/src/components/team/lanes.ts`), so crewhub2 can apply its own rule.

## The probe

`scripts/team-probe.sh`, run as the agent `team-probe` (role `probe`, registered in the seed folder's `agents.yaml`):

1. sessions from `herdr session list --json` (running ones; falls back to `default`), or the space-separated
   `CHL_TEAM_SESSIONS`;
2. `timeout 5 herdr --session <s> agent list` for each (every herdr call is bounded to 5 s and to 1 MiB of output, and at most 64 sessions are queried, CL-295; the Python probe `scripts/team-probe.py` has the same bounds, its herdr reads stop at 10 s of its one 18 s run deadline, CL-781), parsed as JSON by `python3` (herdr output is never evaluated by a
   shell; session names are checked against `[A-Za-z0-9._-]` before they reach argv);
   If no session's output parses, the probe exits non-zero and sends nothing (it never PUTs an empty team from garbage).
3. PUT over the API socket with `curl --unix-socket`; the key is read from its file at call time and handed to curl
   on stdin (never argv, env or a log).

4. **Second pass, after the snapshot PUT** (W6a; the snapshot is never delayed, and a failure here never changes the
   exit status): for a rotating slice of the `idle`/`done` lanes (sorted, lane *i* when *i* mod *k* = slot mod *k*,
   *k* = ceil(lanes / 12), one slot per 30 s), `herdr --session <s> agent read <name> --source visible --format ansi
   --lines 12` is piped straight into `clients/crewhub_input.py --lane` (at most 2 s per read). **No screen is
   written to disk or held in a shell variable**; a screen over 64 KiB, or with any unfinished, unexpected or absurd
   escape sequence, is `unknown` for that lane only, and a failing pipe (herdr error or timeout) contributes nothing.
   Reads, parsing and upload share **one deadline** (8 s, measured on `/proc/uptime`) with remaining-time timeouts.
   The parser decides per lane whether the input box is `empty`, `ghost` (faint suggestion), `typed`, `dialog` (no
   box, but a question of the tool: the folder-trust, login or update screen of a starting Claude) or `unknown`.
   Only `typed` and `unknown` lanes **that hold at least one character** are sent to `PUT /api/team/inputs`, as
   `{session, name, pane, status, state, hash, length}`: **no text, no preview**. 0 characters is never unsent
   text (T67): a screen without a box (a shell prompt, a pane too small to show the box, a working agent's partial
   screen), a dialog, and a screen the parser refuses (hostile escapes, over 64 KiB) are not reported. `unknown`
   with a length is a box that holds something the parser cannot read (a wrapped Codex message). The server drops
   a report of length 0 as well, and one for a lane that is not `idle` or `done` in the stored snapshot. The `hash` is HMAC-SHA256 (16 hex characters) with a key that stays on
   the probe machine, `${XDG_STATE_HOME:-~/.local/state}/crewhub/probe-input.key` (0600, directory 0700, created on
   first use, read at every call, never printed), so a short draft such as `yes` cannot be guessed from it.

   The server accepts only lanes that are in the **current stored snapshot** (others are dropped and counted) and
   keeps at most 20 sightings per lane in `lane_inputs`. When the same (session, name, pane, hash) is seen at least
   30 s apart the lane is confirmed (the chip shows) and one `possible_unsent_input` notification per recipient is
   written for the coordinator and, for a worker `<stem>-*`, the registered `<stem>-lead` of the same herdr session (a lead
   lane or an unregistered one: the coordinator only; never the lane itself). Caps, enforced in the inserting transaction:
   one notification per recipient and pane per 10 minutes, 6 per recipient per hour, and at most 10 lanes raising
   notifications per PUT; the excess is dropped and logged. `GET /api/team` puts `unsentInput: typed|unknown` on that
   agent while the probe keeps seeing it (5 minutes). The Team page shows a chip. Nothing is ever sent to the lane:
   reporting only.

Env: `CREWHUB_AGENT` (default `team-probe`), `CHL_SECRETS_DIR` (default: the script's built-in secrets folder, `scripts/team-probe.sh`; set it to your own),
`CREWHUB_KEY_FILE` (default `$CHL_SECRETS_DIR/agent-$CREWHUB_AGENT.key`), `CREWHUB_SOCKET` (default
`/run/crewhub-loops/api.sock`; when the API's socket folder on the host is another one, the `api.sock` in that folder),
`CHL_TEAM_SESSIONS`; second pass: `CHL_PROBE_INPUTS` (default 1, 0 = off; the parser is always
`clients/crewhub_input.py` next to `scripts/`), `CHL_PROBE_INPUT_BATCH` (12), `CHL_PROBE_INPUT_BUDGET_S` (8),
`CHL_PROBE_SLOT_S` (30).

### Install (user units, same uid as herdr)

```bash
scripts/gen-agent-key.sh team-probe          # once; register the key as described in docs/integrators/identity-and-access.md
install -Dm644 infra/crewhub-team-probe.{service,timer} -t ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now crewhub-team-probe.timer
systemctl --user status crewhub-team-probe.service   # last run
```

Point the service's `ExecStart` at `scripts/team-probe.sh` in the checkout the probe should run from.

The unit is sandboxed (`ProtectHome=read-only`), yet the input pass must write its key to
`~/.local/state/crewhub/probe-input.key`. So the unit opens exactly `%h/.local/state/crewhub` for writing
(`ReadWritePaths=`) and an `ExecStartPre=+` creates that directory 0700 outside the sandbox first (it refuses a
symlink). Without that the log says `crewhub_input: cannot use ~/.local/state/crewhub: OSError` and the input pass is
skipped; the snapshot is unaffected. Do not use `StateDirectory=crewhub`: on the user manager it becomes a symlink to
`~/.config/crewhub`, which the script refuses. After updating the unit file: `systemctl --user daemon-reload`.

## Runtime observations (CL-52 / AG3 spike)

`PUT /api/team/runtime` is reserved for authenticated agents with role `probe`, behind
the enabled-admin owner check. The probe's write scope adds exactly this PUT;
other writes remain refused. The request is capped at 64 KiB before parsing (including streamed
bodies), 200 unique `(session, name)` rows, with unknown fields refused:

```json
{"v": 1, "lanes": [{"session": "acme", "name": "example", "kind": "codex",
  "model": "gpt-6-astra", "effort": "high", "account": null,
  "permissionMode": null, "sessionId": "3f0e8a52-1111-4222-8333-444455556666", "pane": "w1:p2"}]}
```

All observation fields are required and nullable. `null` means **unknown**, including omitted
argv flags: the probe never infers a model, effort, permission mode or account from defaults or
from the desired inventory. `GET /api/lanes` (admins and the crewhub lead; the lead without cwd, env,
resume ids) and the `GET /api/agents` additions expose
these values as `observed`, with `observedAt`, `source`, and drift only for known values.

The third pass follows the snapshot and input passes. It reads a rotating slice of registered named
panes using only `herdr --session SESSION pane process-info --pane PANE`. It does not send keys,
change panes, switch models, resume or restart agents. Raw process-info remains in a bounded pipe
(64 KiB per read), never in a temporary file or a log. Only a uniquely identified foreground
`claude`, `codex` or `opencode` executable is recognised. Wrapper processes, multiple candidates,
malformed JSON, mismatched pane ids, failed reads and timeouts report unknown. It parses model,
effort and Claude permission flags by allowlist, skips known start options, stops at prompts or
unknown flags, and treats duplicate flags as unknown. Conversation ids come from agent-list
metadata and are accepted only as canonical lowercase UUIDs. No argv, process environment, screen text or credential file is sent or stored.

Settings: `CHL_PROBE_RUNTIME=0` disables the pass (default 1).
`CHL_PROBE_RUNTIME_BATCH` defaults to 12 (1–200); `CHL_PROBE_RUNTIME_BUDGET_S` defaults to 3
(1–3 seconds including parsing and upload). The existing `CHL_PROBE_SLOT` / `CHL_PROBE_SLOT_S`
rotation hooks apply. Each process-info call has a 0.6-second timeout with a 0.1-second KILL grace.
Reads stop early to reserve upload time; unread panes in the selected slice report unknown.
Failure never changes the successful snapshot's exit status. A 409 is expected while the feature
is off; error response bodies are not printed.

**Spike finding (2026-09-30):** a transient user service with the installed probe's read-only
sandbox properties (`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`,
`ProtectHome=read-only`, kernel/control-group protections and `UMask=0077`) successfully read the
builder's own process-info (`process_info_readable=True`, exit 0). The actual probe service and
live API/data were not changed. Process-info does **not** expose `CLAUDE_CONFIG_DIR`. Reading
`/proc/PID/environ` or credential files to resolve an account is outside this spike's safe read
boundary, so account observations remain unknown.

An actual executor start record in `agent_observed` may instead be displayed **“as last started”**
with `source = started`. The probe cannot submit that source. If a report cannot observe any runtime
values, an existing start record is retained only when both pane and non-null conversation id
match; its original timestamp is preserved. A changed or unverified conversation becomes unknown.
Rows unseen for 24 hours are pruned on the next runtime PUT, including start records. This spike
does not manufacture start records from `agents.tsv`, desired values or model/account policy;
those describe configuration, not a proven start. AG7's trusted executor can populate actual
start records later. Partial observations (for example known model, unknown account) use
`source = probe` and keep the unobserved fields null.

The route updates only `agent_observed` and emits a payload-free `team.updated` event when values
change; its actor comes only from authentication. It never updates lanes, desired configuration,
rights, accounts or policy. Runtime observations are evidence for display, never authority for
privileged operations.

AG3's model value uses two allowlists (the second reviewer's final-head rulings, 2026-09-30): the probe emits
only lowercase ids matching `^(claude|gpt|o[0-9]|gemini)-[a-z0-9.-]{1,48}$`; other model argv
values become null before serialization. The API applies the same shape filter, then stores a
model only if its exact id appears in imported profiles or live policy overrides. An empty
inventory means model unknown; there is no bootstrap fallback. Provider-prefixed OpenCode ids
outside this shape remain unknown in this spike.

The third pass first reads the existing `GET /api/agents` as the probe, within the same deadline.
That response stays in a capped pipe (64 KiB); only registered names and known sessions are kept.
Names must be registered agents with the principal-name shape; unknown names are dropped.
Sessions must match `^[a-z][a-z0-9_-]{0,31}$` and be known from the registered agents or their
linked lanes. The server independently checks its agents/lanes inventory in the write transaction.
A name or session that is not known cannot form an observation's database key and is dropped.
Conversation ids accept canonical lowercase UUIDs only; panes accept
`^w[0-9A-Za-z]{1,6}:p[0-9A-Za-z]{1,8}$` only (herdr's workspace ids have letters too: `wT:p1`, `w17:p3A`). Invalid conversation ids and panes become null, at both
boundaries. A missing/failed roster lookup skips the pass safely. Unregistered inventory lanes
still appear in the read API, with no runtime observation from this spike.

## The probe on a Mac (CL-285 piece A)

`scripts/team-probe.sh` (bash, GNU `timeout`, `mapfile`, a unix socket) cannot run on a Mac. `scripts/team-probe.py` is its Python twin for a machine like that: ONE pass, run every 30 s by a launchd agent (the agent and the key are piece B, not here). It reads herdr only (`herdr session list --json` and `herdr --session <s> agent list`, through the client library's bounded helpers), reduces what it read exactly as the bash probe does (the five status words, plain ids, one short context line without escapes, control characters or anything shaped like a secret) and PUTs the snapshot as the agent `team-probe` through `clients/crewhub.py`'s `Api`: the key is read from its 0400 file at the moment of the call, goes only in the Authorization header, and on a Mac the loopback peer is checked before anything is sent. The probe never sees, prints or stores the key, never writes to herdr, never reads a screen and never sends a key press into a pane. `blocked` is herdr's own word for an agent that waits on a question in its pane.

**The unsent-input pass on the service road (CL-781 A).** The service install (Linux and Mac) runs `scripts/team-probe.py`, and since CL-781 it also does the second pass above (W6a), after a snapshot the API took and with the same rules: the idle/done lanes of that snapshot in the same rotating slice (`CHL_PROBE_INPUT_BATCH`, `CHL_PROBE_SLOT_S`), each read once with `herdr --session <s> agent read <name> --source visible --format ansi --lines 12` (at most 2 s and 64 KiB; a failed read or a flood gives nothing; a screen is judged as herdr gave it, so a draft holding a literal U+FFFD is a draft, as in bash; the one difference: the client decodes with replacement, so a byte that is not UTF-8 is judged as U+FFFD text, where the bash parser gives no row), judged in the probe's own process by `clients/crewhub_input.py`, and only `typed` or `unknown` boxes are PUT to `/api/team/inputs`: ids, a keyed hash and a length, never the text. No screen is written to disk or printed. `CHL_PROBE_INPUTS=0` turns it off; a failure is one stderr line and never changes the exit status. Differences from the container road: the hash key is the install's own, `probe-input.key` in the install's secrets folder (`CREWHUB_SECRETS_DIR`), **0400**, made on first use and never printed or logged (the container road keeps `~/.local/state/crewhub/probe-input.key`, 0600); and the run has ONE 18 s deadline (inside the unit's 20 s): the snapshot's herdr reads stop at 10 s, its PUT gets what is left, and the input pass (at most `CHL_PROBE_INPUT_BUDGET_S`, default 8 s) starts only with at least 1 s left, so no PUT is cut off by the unit. Every API call of the run has an ENFORCED absolute deadline: the client's own wait for a missing or refusing socket (CL-205, up to 20 s on its own) ends at it, the socket timeout is at most the time left, and one alarm at the deadline stops anything still blocking; out of time, the pass is skipped and said once (the snapshot: exit 1). `crewhub service uninstall --purge-data` and `purge-my-data` do not name this key file yet.

**The runtime pass on the service road (CL-781 B).** After the input pass, `scripts/team-probe.py` also does the third pass above with the same rules: `GET /api/agents` gives the registered agent ids and their herdr sessions (nothing else is kept; an answer over 64 KiB skips the pass, as in bash), the registered lanes of this snapshot are taken in the same rotating slice (`CHL_PROBE_RUNTIME_BATCH`, default 12), and each pane's foreground process is read with `herdr --session <s> pane process-info --pane <pane>` (at most 0.6 s and 64 KiB each; the reads stop after 1.2 s and the rest of the slice says unknown). Only the allowlisted values the program's own flags give, each given exactly once (kind, model, effort, permission mode), and the conversation id from `agent list` are PUT to `/api/team/runtime`: no argv, environment or screen leaves the probe. **One rule the bash probe does not have (the coordinator, 6/12):** when no pane answered at all in a pass (a machine where herdr cannot read process info), nothing is sent that round, so rows of unknowns never overwrite what is known. A 409 (no owner who is an enabled admin yet) is silent; `CHL_PROBE_RUNTIME=0` turns the pass off; `CHL_PROBE_RUNTIME_BUDGET_S` is 1 to 3 s (default 3); a failure is one stderr line and never changes the exit status.
