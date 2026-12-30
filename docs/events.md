# Events, the stream and the agent CLI

> Building a separate client (a viewer, a 3D world)? Read `docs/integrators/` instead: it lists every event type and the rules for resuming a stream.

One FastAPI app, one uvicorn server, **two prebound listeners** (`serve.py`): a Unix socket at
`CHL_SOCKET_PATH` (default `/run/crewhub-loops/api.sock`, mode 0600) and TCP `CHL_HOST:CHL_PORT`.
Same middleware, same guards, one lifespan, one bus. TCP is never published; nginx exposes it at
`127.0.0.1:8091/api`. On the host the socket dir may differ (preview:
`/home/<user>/Work/crewhub-loops-data/run`); nothing hardcodes the path, the CLI reads `CREWHUB_SOCKET`.

## Socket file safety

The directory must be a real directory (not a symlink) owned by the server's user and not writable by
group or others, else exit 1 (a missing one is created 0700). A `flock` on `<socket>.lock` in that
directory admits one starting or running server per path. Then, before binding: a path that exists and is **not a socket** (file, directory, symlink) is
never touched and the server exits 1; a socket that accepts a `connect()` is another live server, exit 1;
a socket nobody listens on is stale and removed, but only if it still is the inode that was inspected. The
bind runs under `umask 0177`, so the file is born 0600 (uvicorn's own `--uds` would create it 0666); there
is no pathname `chmod` afterwards. On a clean exit the file is removed only if it still is the inode this
server created (the lock file stays).

A client on the socket sends `Host: localhost` and no Origin; the host/Origin guard and the auth guard
apply exactly as on TCP, so **Bearer is required on the socket too** (no credentials: 401). The peer uid is
not used (ASGI has no socket handle, and every lane is the same uid).

## `GET /api/events` and `GET /api/events/stream`

Auth: session or agent key. Query: `after` (int ≥ 0), `limit` (1–500, list only), `project` (slug),
`types` (comma separated or repeated; unknown → 400 `validation_error`), `for=me`.

- `for=me`: events whose `recipientIds` contain the caller, or that touch a ticket assigned to the caller.
  `ticket.progress` (an agent's short status line, payload `{ticket, agent, kind, text}`, no recipients) is left
  out unless `types` asks for it: a lane does not read its own status lines back.
- `/api/events` → `{events:[Envelope], lastSeq}`. `lastSeq` is the value to send as the next `after`: the
  `seq` of the last row returned, else the `after` you sent. It **never passes an event you may not see**
  (the log's tail would show that hidden activity happened); rows the filter dropped are scanned again on
  the next call, not skipped.
- `/api/events/stream` → NDJSON (`application/x-ndjson`, `Cache-Control: private, no-store`,
  `X-Accel-Buffering: no`). **Start contract:** without `after` the stream starts **live at the newest
  event you may see** (no history is replayed); with `after=N` it replays every `seq > N` (filtered) in batches of
  500 and then goes live. `after=0` replays the whole log. Browsers that need history call
  `/api/events` first and open the stream with its `lastSeq`; `GET /api/events?from=tail` answers the cursor of "now" for the caller (its newest visible `seq`) without events.

**Sealed cursor (CL-406).** Every `/api/events` answer (and `from=tail`) and every stream heartbeat also carries `cursor`: an opaque token (ChaCha20-Poly1305, fresh nonce, fixed width) holding the caller, the filter, `S` (the newest visible `seq`) and `W` (the log's tail when the server had judged that nothing visible lies in `(S, W]`). `cursor=<token>` (or a `Last-Event-ID` that is not an integer: any such value is judged as a cursor) resumes at `seq > W`: an exact "now", no look-back; `cursor` and `after` together are a 400. The key is a **labelled HMAC-SHA256 of `device-cookie.key`** (label `crewhub-loops/events-cursor/v1`; the raw key is never used for it), so **a rotation of `device-cookie.key` also resets every cursor** (clients get the 410 below and resync). Every failure (forged, damaged, another caller's or another filter's token, an old key, `W` above the log's tail after a restore) is the same `410 cursor_expired`. `lastSeq` of `from=tail`, and the `seq` of the heartbeat of a stream opened without `after`, are the newest visible `seq` or 0 (no rounded edge of the log); only the cursor carries the tail.

Envelope: `{v:1, seq, ts, type, project:{slug,key}|null, ticket:{id,key,title}|null, actor:{id,kind},
recipientIds, payload}`. `recipientIds` are the recipients of the deliveries the event caused (for
`delivery.created`, also its own recipient). Payloads carry no credentials and no bodies. A line
`{"v":1,"type":"heartbeat","seq":N,"ts":…}` is a heartbeat.

### Stream loop (`api/stream.py`)

1. Replay `seq > after` (filtered) in batches of 500 until caught up.
2. Live: read `bus.version`, query `seq > last_sent`; rows → send and query again; none → wait until the
   version changes **or 5 s**, then query again. A commit between the query and the wait bumps the version
   first, so nothing is lost; the 5 s recheck covers writes that did not notify the bus.
3. Heartbeat every 15 s of silence. Its `seq` is the seq of the **last envelope sent** (`after` before the
   first one), never ahead of it, so storing it as a cursor can not skip an event. A filtered stream's
   heartbeat does not vouch for events the filter dropped.
4. Every 60 s the principal is resolved again from the request's credentials (key not revoked, agent or
   user not disabled, session valid, same identity). A failure ends the stream (the client's reconnect gets
   the 401/403).
5. The server ends every stream after 300 s; clients reconnect with `after=<last seq>`.

The 300 s and 60 s deadlines are checked **before every event**, not only between batches, so a slow
reader can not outrun them; every write is bounded by 10 s (a stalled reader is dropped) and the whole
response by 310 s. On a send timeout the connection is **aborted** (`transport.abort`, handed to the app by
`serve.AbortingHttpProtocol`), not closed gracefully: a graceful close would wait for output the client never
reads and keep the connection. A dropped or ended stream is noticed on the next write (at the latest the next
heartbeat), which frees its slot.

**Admission:** at most 4 open streams per principal and 64 in total (`api/stream.py`), reserved before the
response starts, else 429 `too_many_streams` with `Retry-After`. Slots are released on completion,
cancellation, disconnect and error. Both caps sit far below uvicorn's `limit_concurrency` (256), which
ordinary requests on both transports share.

At shutdown the server ends every open stream at once (`serve.Server.shutdown` closes the bus; a stream just ends, no error line, and the web client reconnects with `after=<last seq>`); what is still in flight gets `timeout_graceful_shutdown` (3 s). Admission is bounded
(`limit_concurrency` 256, then 503). Events commit with their change, so a restart loses none.
Later retention would answer 410 `cursor_expired`.

## `/api/health`

Public. `{ok, version, checks:{db, uploads, socket, tcp}, principal?}`; `ok` is the database check, and
`checks` are real probes (db query, uploads dir writable, the socket path is a socket that accepts a
connection, TCP accepts a connection). The container check (`python -m crewhub_loops.healthcheck`) asks
both listeners, refuses redirects and proxies, and needs `ok` and every check true.

## CLI: `clients/crewhub.py` (`~/.local/bin/crewhub`)

Single file, stdlib only, host `python3`.

| Env | Meaning |
|---|---|
| `CREWHUB_AGENT` | agent name (required) |
| `CREWHUB_SOCKET` | socket path, default `/run/crewhub-loops/api.sock` |
| `CREWHUB_SECRETS_DIR` | default: the built-in secrets folder (`clients/hostpath.py`); set it to your own; key file `agent-$CREWHUB_AGENT.key` |
| `CREWHUB_CACHE_DIR` | default `~/.cache/crewhub` (cursor files) |

The key is read at every call and goes into the `Authorization` header only: never argv, URL, env,
output or a log line (errors name the file, never its content). The key file is opened with
`O_NOFOLLOW|O_NONBLOCK` and must be a regular file owned by the current user with mode exactly 0400
(as `gen-agent-key.sh` writes it) holding one `chl_` + 43 URL-safe characters; anything else is exit 3.

```
crewhub me | queue
crewhub ticket new --project SLUG --title T [--body MD | --body-file F|-] [--kind K] [--priority P] [--assignee A] [--status S]
crewhub ticket show REF
crewhub ticket comment REF (--body MD | --body-file F|-) [--parent COMMENT_ID]
crewhub ticket move REF STATUS [--after TICKET_ID] [--plugin-status PLUGIN:ID|none]
crewhub ticket assign REF (AGENT|none)
crewhub link add REF (TEXT | --type T --ref R)
crewhub release show|tickets|notes|tagged|app-note|publish REF   crewhub release list --project SLUG   (docs/agents.md § Releases)
crewhub watch --label NAME [--for me] [--types a,b] [--project SLUG] [--json] [--limit N] [--no-reconnect]
```

`--json` prints the API's JSON, otherwise one short line. Exit codes: 0 ok, 1 request failed, 2 usage,
**3 authentication or configuration** (no agent, no key file, 401, disabled agent).

`watch` keeps one cursor file per subscription, `~/.cache/crewhub/<agent>.<label>.seq` (0600, atomic
rename). The cursor is written *after* an event was printed, so a crash repeats an event and never loses
one. Heartbeats advance it. With no file the first connection starts at the tail. When the server ends the
stream (300 s) it reconnects at once from the cursor; on errors it backs off 1 → 30 s; exit 3 on auth errors.
Two watchers with different filters need two labels. (CL-406) It also keeps the newest sealed `cursor` of a heartbeat in
`~/.cache/crewhub/<agent>.<label>.cursor` (0600, `<integer cursor> <token>`) and sends it back as `cursor=` instead of
`after` while no event came after it; once one did, `after` is the exact position again. A 410 `cursor_expired` clears BOTH the
token and the integer position (the token is also never sent again in that run, even if its file cannot be deleted), says so on stderr,
backs off like any retry and goes live from the tail, as the web does. The web client does the same with the heartbeats of its
stream (`apps/web/src/api/stream.ts`).

`deliver` and `deliveries` commands belong to T10a.

## Subtasks (CL-111)

A subtask is a ticket with a parent, so its events are ticket events with its own key (`CL-111.2`) in the envelope's `ticket`: `ticket.created`,
`ticket.moved`, `comment.created`, `delivery.created` (an agent assigned to it gets its own delivery) and the rest need no special reading. The
envelope does not name the parent: read it from the ticket (`GET /api/tickets/CL-111.2` has `parentKey`), or from the key (everything before
the dot). A watcher with `--types ticket.created` therefore also sees subtask creations. Events that fold a parent's subtasks into one line
(`ticket.updated` with `changed: ["subtasks"]`) belong to the rules step of CL-111 and are listed here when they ship; treat any such payload
field as optional.

## Archive and release events (CL-21)

Payloads carry ids and counts only, never titles, notes or bodies. Two exceptions carry release metadata: `release.published`
carries the version, and the deletion of a tagged draft (an admin's, CL-835) adds `tagged: true`, the `version`, the `tagUrl`
and `publishRequestWithdrawn` to `release.deleted`, as its audit.

| Type | On | Payload |
|---|---|---|
| `ticket.archived` | each archived ticket | `{batchId, batchSize, releaseId, reason}`; `reason` is `archive_all`, `single`, `release` or `release_deleted`; `batchSize` is the whole batch (null for a single archive) |
| `ticket.unarchived` | each unarchived ticket | `{batchId, releaseId}` |
| `release.created` | the carrier ticket | `{releaseId, number, count}` (the `release` delivery hangs off it) |
| `release.updated` | the carrier ticket | `{releaseId, revision, changed: [...]}` |
| `release.published` | the carrier ticket | `{releaseId, revision, version}` |
| `release.deleted` | the carrier ticket | `{releaseId, tombstone}`; an admin's delete of a tagged draft also carries `{tagged: true, version, tagUrl, publishRequestWithdrawn}` |

An archive of many tickets is one event per ticket sharing a `batchId`; readers fold them. `crewhub watch --types`
accepts these types.
