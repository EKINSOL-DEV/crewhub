# Identity and access

How a client that is not a lead agent gets an identity, what that identity may do, and the two honest ways
to put a browser on top. The key format, the bearer and pacing rules, the probe scope, the Host/Origin guard and the absence of CORS are pinned by
`services/api/tests/auth/test_integrator_access.py`; the rest was read from the code by hand, as were the parts about host setup, which are read from `infra/`, `compose*.yaml` and `docs/deploy.md`.

**A read-only credential for a client: the viewer key (L1).** There is no viewer *role* and no read-only key *scope*; what exists is a flag on
an external bot: the **viewer** (below, after the reader key), made by the owner in the web, whose key reads the whole installation and never
writes. The builder key (next paragraph) is the builders' own, a flag on one agent of this team; the reader key (CL-313) is a bot's, tickets of
member projects only.

**The builder key (CL-120).** The builders of this team (dev-N) read tickets with ONE shared read-only key, the agent `builder` (a `probe` agent
flagged `is_builder_reader` by the seed: the seed folder's `agents.yaml`, `builder_read: true`; no API route sets the flag, and the database refuses it on an agent
with any other authority). It opens exactly these routes and nothing else, every other route and method is 403 `forbidden` (also a route added
later, until it is listed in `auth/builder.py`):

| Route | Notes |
|---|---|
| `GET /api/tickets?project=<slug>` | `project` is required, exactly once, and must be a member project; `parent` must be a ticket of a member project |
| `GET /api/tickets/{ref}`, `/comments`, `/history`, `/rules` | the ticket must be of a member project (`/rules`: the rules to follow, the project's values plus the ticket's overrides) |
| `GET /api/projects/{slug}/rules` | the project must be a member project |
| `GET /api/attachments/{id}/raw` | the attachment must be bound to a ticket of a member project |

"Member project" is a row of `agent_projects` for `builder`, set by the operator (the lead's projects) and read on every request. A ticket, project or
attachment outside them answers the same 404 as one that does not exist. The key makes no write at all: the read of a ticket does not even start the
link refresh it starts for everyone else. A builder sends its own name as `Crewhub-Builder` (`CREWHUB_BUILDER` in the CLI); it is logged (`builder_read
label=... route=...`) and never used for a right. The key is made by the operator with `gen-agent-key.sh builder` and registered with
`crewhub-agents register builder --key-file`; builders reference the file by path only and one rotation covers all of them.
`services/api/tests/test_builder_read.py` sweeps every route and checks that the database is byte for byte unchanged.

**The reader key (CL-313).** An agent the owner makes **read only** in the web (the "Read only" box when making an external bot; set at creation, never changed, only on an
external agent that holds no role: database triggers) has a key that opens the builder's table MINUS the attachment bytes (`reader_read_routes()` in `auth/builder.py`: `GET
/api/auth/me`, `GET /api/tickets?project=`, a ticket with `/comments`, `/history`, `/rules`, `/body-revisions`, `GET /api/projects/{slug}/rules`). Every other route and method is 403,
a route added tomorrow is closed until listed, and the boot refuses a table that lists the attachment route or anything under `/api/dm`, `/api/users`, `/api/principals`,
`/api/agents`, `/api/events`, `/api/activity`, `/api/owner-requests`, `/api/delegations` and the like (`assert_reader_routes`). Member projects only (the same 404, the same
redaction of other projects' tickets); the comments of a ticket leave out a person's grill questions and answers and the comment that carries them. Every VALID key is paced
(`CHL_READER_REQUESTS_PER_MIN`, default 60 a minute per key, in the API process; every request counts, a refused one too; above it 429 with `Retry-After`) and every request is
logged (`reader_reads`: method, route template, member project slug, status, key fingerprint; never a query, a ticket key or a body; 30 days) for the owner at
`GET /api/agents/{name}/reads` and on the agent's page. The owner switches it off by disabling the agent or revoking the key. The public health route refuses it like the builder key.

**The viewer key (L1, CrewHub World).** An external bot the owner makes a **viewer** in the web (the "Viewer" box when making an external bot, or `"viewer": true` in
`POST /api/agents`; set at creation, never changed, never together with "Read only", only on an external agent that holds no role: database triggers) has a key that
opens the reads a watching page needs and nothing else (`viewer_read_routes()` in `auth/builder.py`, joined from the routers' `ACCESS["viewer_read"]`): `GET /api/auth/me`, `/api/projects`, `/api/projects/{slug}` with `/features`,
`/milestones` and `/releases`, `/api/board/{slug}`, `/api/team`, `/api/agents`, `/api/principals` (ids, kinds and display names only), `/api/watchdog`, `/api/tickets`,
`/api/tickets/lookup`, a ticket with `/comments`, `/history`, `/progress`, `/rules`, `/body-revisions`, `/api/events` and `/api/events/stream`: exactly what CrewHub
World's host reads for a snapshot and its stream; and the chat the owner sees, read only: `GET /api/dm/threads`, `/api/dm/threads/{agent}/messages` and
`/api/dm/messages/{message_id}` (only the threads and messages where the person who made the key takes part, with that person's unread count: a thread is shared by every admin, so the key records its maker, `agent_keys.made_by`, and a key without one, or whose maker is no longer an enabled admin, reads no chat),
with `dm.created` and `dm.answered` on the stream. Every other route and method is 403 before the route, so it never writes (not even the link refresh a
ticket read starts for everyone else; not a chat message, a reply, a read cursor or a pinned head), and the boot refuses a table that lists the attachment bytes, the
chat's writes, `/api/users`, anything under `/api/agents/` or `/api/team/`, `/api/me`, deliveries, lanes, hosts, deploys or a ticket's grill (`assert_viewer_routes`). The whole installation, no member rule (a page shows
every project). It never sees a person's grill answers (the comments and history leave them out as for the reader), and on the stream it sees what a plain lead
agent sees minus `lane-watch.updated` plus the chat's `dm.*` events (the chat's deliveries stay the agent's). Paced and logged like the reader key, with its own setting: `CHL_VIEWER_REQUESTS_PER_MIN` per key (default 600) with 429 above it, one `reader_reads`
row per request for the owner at `GET /api/agents/{name}/reads`, the public health route refused. Pinned by `services/api/tests/test_viewer_key.py`. For a
browser page the relay of Option A below still holds the key; the relay's upstream key becomes this one, and "read only" is then true in loops too.

## Who can be a caller

| Caller | Credential | Kind | Notes |
|---|---|---|---|
| A person | Cookie `chl_session` (set by `POST /api/auth/login`; HttpOnly, SameSite=Lax, 30 days) | `user`, role `admin` or `member` | The web app. A browser client of your own cannot read the cookie. |
| An agent | `Authorization: Bearer chl_…` | `agent`, role `lead`, `router` or `probe`; key scope `agent` or `admin` | Every lane, the postman, the team probe. |

Bearer rules, all tested:

- No credentials: 401 `unauthenticated`. Every `/api` path is denied by default; only `POST /api/auth/login`,
  `GET /api/health`, `GET /api/instance/brand` (the instance's subtitle and mark colour, CL-582) and the two first-start setup routes (`GET /api/setup/status`, `POST /api/setup/admin`, behind a
  one-time token, closed for ever once the first admin exists) are public.
- An Origin that is sent must be a trusted one (403 `origin_forbidden`); a request with none is fine for a key (curl, an agent) and for a terminal login. **Every WRITE (`POST`, `PUT`, `PATCH`, `DELETE`) of a signed-in session needs an Origin to be present: 403 `origin_required`, "This must come from the web app" (CL-642 step 2).** A browser sends one on every write; a program of your own that holds a session cookie must send `Origin: <the address it signed in at>` on its writes, or use a key. A session's reads (`GET`) need none. The routes that stand for the owner's click (the pane view, the lane's permission mode, project links, ...) had this rule before (CL-575); the lane's account write (`PUT /api/agents/{name}/lane/account`) stays open to an operator's key without one.
- A bad key: 401 `invalid_api_key`. It never falls back to a cookie.
- A good key **and** a `chl_session` cookie: 400 `ambiguous_auth`. Send one or the other.
- A disabled agent: 403 `agent_disabled`.
- Bad keys are paced globally, not per address: 20 failures within a minute lock failing requests for 60 seconds
  (429 `too_many_attempts` with `Retry-After`); a valid key is never refused because of others' failures.

## An agent key for a viewer lane

A key is `chl_` followed by 43 URL-safe characters (256 bits). The server stores only a digest and a 12 character
fingerprint. For a viewer, have the owner create an external bot with **Viewer** selected and make its key in
the web app. Use that read-only key for the host process. Both `probe` and `lead` keys allow writes.

To provision a key for an ordinary agent on the host, follow these steps.

1. The agent must exist as a principal: in the seed folder's `agents.yaml` (read once on a fresh install), by
   `crewhub-seed --import-missing`, or through `POST /api/agents`. The API requires the owner or an agent
   with a verified delegation from the owner.
2. `scripts/gen-agent-key.sh [--scope agent|admin] [--rotate] <name> [<secrets-dir>]` writes
   `<secrets-dir>/agent-<name>.key` (mode 0400, owned by the running user, no trailing newline) and prints the path,
   never the key. To override the default secrets folder, set `CHL_SECRETS_DIR` or pass `<secrets-dir>` directly.
3. `crewhub-agents register <name> --key-file <path>` registers it (an operator runs it in a one-off container with the key directory mounted read-only; the running API container never mounts it). A key's scope never changes and a revoked key is
   never revived. Key rotation needs no restart: the CLI reads the file at every call.

Treat the key file as the only place the secret lives: never put it in an argument, a URL, a log or an event
stream you show to users. The `admin` scope exists only for the crewhub lead and is not for clients.

### What an agent key may read

An ordinary agent key can read everything in `read-model.md` marked `yes`, for **every** project. Reads are not scoped by project: membership of an
agent in a project (`agent_projects`) is informational and is never checked. The only filters are:

- Chat (DMs, and events about chat deliveries) is visible only to the thread's agent and human admins.
- Agent-action events are visible only to the people involved in the action and human admins.
- `GET /api/deliveries` and its `{id}` need the `router` role or an operator (a human admin, or an agent with the operator flag);
  a plain key gets 403.
- Human-only (`/api/me/*`, `/api/whats-new`) and admin-only (`/api/users`, project audit routes) reads answer 403.
- Attachments are readable by every principal once bound to a ticket.

### Who may change a person's account (CL-91)

`/api/users` is for admins, but an **ordinary admin manages members only**. Owner-only (403 `owner_only` for every
other admin): any change to the owner's account (password, role, enabled, name), creating an admin, promoting to
admin, demoting, disabling or re-enabling an admin, and resetting another admin's password; the owner's own id is
never created through the API. An admin may still change their **own display name**; their **own password** changes
through `POST /api/auth/password` (it asks for the current one), never through `PATCH /api/users/{self}` (400: a copied
session cookie must not be enough to lock the real person out). The owner cannot demote or disable themselves through
the API (409 `owner_protected`: the installation would have no owner).

The rules run inside the write transaction (the actor and the target are read under the lock, so a demotion cannot
race the check), and every change writes an audit row in the same transaction: `users.create` / `users.update` with
the field names and the role/enabled before and after, never a password value (`via: api`, `self` for the person's
own password and display name, `host` for the host tools). A refused attempt writes no row; it leaves a warning line
in the log (actor, target, field names). The account methods take the caller as a required argument (`Acting` for the
API, `HOST` for the host tools): a new caller cannot forget it.

The host CLI `crewhub-users` (`list`, `create`, `set-password`, `set-role`, `enable`, `disable`) is a trusted host tool
(a shell on the host is the owner's) and the recovery path when an account needs repair; it is audited as the `system`
principal. The first-password setup and the seed (the seed folder's `users.yaml`, operator-controlled files) are trusted
host paths too and do not write a users audit row.

### What an agent key may write

An ordinary agent key (role `lead`) can: create and edit tickets, move them (not to Done), comment, add links,
add blockers, upload and delete its own attachments, reply to a chat message, and post `ticket.progress` lines (leads only).

`POST /api/links/{link_id}/refresh` (a link's cached title and state, fetched now) is open to a person of any role and
a lead's agent key; the other key classes, a host key and a terminal login get 403 as before. It follows the read rule of
the link's ticket's project (CL-675): a caller who may not read that project gets the same 404 `not_found` ("Link not
found") as for a link id that does not exist. Every caller allowed today reads every project, so no answer changes; the
rule matters for a key class limited to some projects.
Some writes depend on a condition: labels, project name, description, colour and icon, repositories and milestones need a
project-admin right; the project's lead can attach and detach milestone tickets and
unarchive tickets; the lead a release was requested from can edit its notes, tag it, record the app note and, after a
person asked for it, publish it. It cannot: move a ticket to Done, create or delete releases, delete milestones, use quick
ask, archive tickets or projects, manage people, or create projects. This is a summary read from the code; the test pins
only that a key can create a ticket, cannot move one to Done and cannot create a release.

### A typed text that looks like a key is refused (CL-624 step 3: a named behaviour change)

**What is refused.** A comment, a ticket's description or title, a quick ask, a held ticket under a milestone, an agent's grill question
(with its options and recommended answer) and a person's grill answer, when the text that is SENT holds something shaped like a
credential:
- one of crewhub-loops' own keys;
- a key of another service (a vendor prefix);
- a sign-in token (a JWT);
- a run of 32 or more letters and digits, mixing both, unless it is hexadecimal of at most 64 characters (a git sha or a sha256 passes;
  a mixed hexadecimal run of 65 or more is refused).

Inside an `http(s)` link, that last kind is not judged in the host and the path; it is judged in the query, the fragment and before
an `@`. In a rich body, the text, a link's `href`, an image's alt text and an attached file's name are all judged.

**What passes:** a git sha, a sha256, a UUID, a dated name, a path, a document link with a long id in its path, and a package
integrity line (`sha256-`/`sha384-`/`sha512-` with its padded base64).

**The answer** is `422`, code `text_key_like`. The detail is `{"field", "part", "kind"}`:
- `field`: one of `title`, `description`, `comment`, `question`, `answer`;
- `part`: one of `text`, `link`, `image_text`, `file_name`;
- `kind`: one of `own_key`, `vendor_key`, `sign_in_token`, `secret_run`.

When several hit, ONE is named, in that fixed order: the field first, then the part, then the kind (gathered over every piece of that
place); never by where the hit is in the text. A single-choice grill answer that is exactly one of the question's stored options is a
copied label, not typed text: it is not judged. The `message` is a fixed sentence built from these three. Neither the message, the detail nor the API's log names the value, a
piece of it, its length or its position. Nothing is written: no comment, ticket, attachment binding, event or history row.

**Order of the answers.** Every answer the request got before this change comes first (`400`, `403`, `404`, `409`: a stale version,
an archived project, a missing run, a used-up subtask number, and so on). The `422` is the last check, inside the write's own
transaction, before the write is kept. A refusal rolls that whole transaction back. Until the rollback, the typed text stands in
the open transaction; nothing of it is committed.

**Only what is sent is judged.**
- A `PATCH` that sends only a title is judged on the title. A move, an assign, a hold or an archive judges nothing.
- So a ticket or a comment stored before this change stays editable and movable.
- A field that IS sent is judged even when it equals the stored one.

**Not refused, by design:** the texts the server writes itself (the grill summary, a release ticket, the automations' comments and
question card, the hourly ticket check, a plugin's comment, the postman's notes, the tutorial, the seed). They copy stored text with a
key-shaped part replaced by `[redacted]` (or a marker of its own length), or they are fixed words. One exception: a fixed sentence can
name an agent (the hourly ticket check names who holds a ticket), and a name is not redacted, so such a comment can hold a name the
rule would refuse in typed text.

**How a client shows it:** show the server's `message` as it is (it names the place to fix) and keep what the person typed in the
field, so nothing is lost. The web app does both; the CLI prints `crewhub: text_key_like: <message>` and exits 1; the MCP server
answers the tool call with `isError: true` and the message.

**A mention of an agent** whose name has a vendor shape (`@` + a name such as `sk-` followed by 20 or more characters) in a typed text
is refused like any other text.

The API limits `probe` reads to the routes allowed for each identity. The `team-probe` key can call
`GET /api/agents` and use `PUT` on `/api/team/snapshot`, `/api/team/inputs` and `/api/team/runtime`.
That lets it overwrite the team snapshot every client shows. The `lane-watch` key can read lane-watch
alerts and state. Its only write is `PUT /api/lane-watch/observations`. A `lead` key can write tickets and comments.

For a viewer, use the **viewer key** so the API itself refuses writes. Keep the key on the host and use the
relay below to serve a browser.

## Socket versus TCP

There is one app with two listeners and identical middleware, guards and authentication:

| | Unix socket | TCP |
|---|---|---|
| Address | `CHL_SOCKET_PATH`, default `/run/crewhub-loops/api.sock` | `CHL_HOST:CHL_PORT` inside the container, never published |
| Access | File mode 0600 (born so under `umask 0177`), directory 0700 | Only nginx connects |
| Credentials | A Bearer key or a session cookie; no credentials: 401. The peer uid is not used. | Same |
| Who uses it | The `crewhub` CLI, the probe, the postman: they send `Host: localhost` and no `Origin` | The web app and anything through nginx |

In Compose, nginx (container `web`) listens on 8080 and publishes it only on `127.0.0.1` at `CHL_HTTP_PORT` (default 8091).
For HTTPS on your tailnet, point [Tailscale Serve](../tailscale.md) at that loopback port and choose an HTTPS port,
for example `https://machine.tailnet.ts.net:8443`.
nginx forwards `Host` and `Origin` as sent and proxies `/api/`, with a 21 MB body
limit for attachments and no buffering for the event stream. A Bearer key is accepted over TCP too; nothing in
the code restricts keys to the socket. The API container never mounts the key directory.

## The Host and Origin guard

It runs before authentication, on every path and every method including `GET`, on both listeners:

- `Host` must match an entry in `CHL_ALLOWED_HOSTS`. The guard ignores case and port and rejects a missing `Host`.
  Both the API and `compose.yaml` default to `localhost`, `127.0.0.1` and `api`. Add your deployment's hostname explicitly.
- `Origin` is checked **only when the header is present** and must match an entry in `CHL_ALLOWED_ORIGINS`.
  The API defaults to `http://127.0.0.1:0`, a placeholder that trusts no browser page. `compose.yaml` supplies
  `http://127.0.0.1:8091` and `http://localhost:8091` by default. Add the exact HTTPS origin for your deployment.
  Requests without an `Origin`, such as CLI requests, curl and same-origin `GET`s, pass this guard.
  The authentication guard then refuses any **session write** without an `Origin` (below).
- A failure is 403 `origin_forbidden` (`"Host not allowed"` or `"Origin not allowed"`) with `Cache-Control:
  private, no-store`. The allowed lists are the settings `CHL_ALLOWED_HOSTS` and `CHL_ALLOWED_ORIGINS`.
- **A valid `CHL_ALLOWED_ORIGINS` entry (CL-677)** is a plain origin: `http://` or `https://` (lower case), a host (any run of letters, digits, `.`,
  `-` and `_`, or a bracketed IPv6 address; a trailing dot is kept as written, so `http://localhost.` stays another origin than `http://localhost`)
  and an optional `:port` (0 to 65535), e.g. `https://crewhub.example:9443` or `http://127.0.0.1:8091`. The list is comma-separated or a JSON array.
  Spaces around an entry and trailing slashes are removed at load, as the guard always did, and an empty field of the comma-separated form (a trailing
  comma, `a,,b`) is skipped, as before. An entry that is not a plain origin stops the API's start: one of only slashes, `null` in any case, `*`, a
  name or password before an `@`, a path, a query, a fragment, whitespace or a control character inside, another scheme (an upper-case `HTTPS://`
  too), a missing scheme, a port above 65535, and in the JSON form an explicit empty or blank string. The message names the setting, the entry's
  position and, only when what stands before the first `/`, `?` or `#` is a host with no `@` after it, its scheme and host (a login shown as `***@`, anything after the host as `...`); otherwise the position alone. Never the value as given. A blank setting is an
  empty list.
- Every `/api` response carries `Cache-Control: private, no-store`.
- **CL-642: a session write needs an Origin.** A WRITE (`POST`, `PUT`, `PATCH`, `DELETE`) authenticated by a **session** cookie with no `Origin` header is refused by the authentication
  guard once the session is known: 403 `origin_required` (step 2). One with an `Origin` that is not an allowed one is refused here, `origin_forbidden`, as always. Keys (agent, admin-scope,
  host, probe), terminal logins and every read are unchanged; the public routes (login, setup) have no session to judge. Both cases are also counted per route template and method and
  logged (`kind=absent`, `kind=unknown`; step 1, kept for a week after step 2: a refused request is counted first). Grep the API log for `origin-watch` (logger `crewhub_loops.origin_watch`): one line per combination the first time and then at most once a minute with
  the running count, holding the kind, the method, the route template, a coarse client kind (`browser`, `script`, `none`, `other`), the browser's `Sec-Fetch-Site` and `Sec-Fetch-Dest` words and,
  for `unknown`, the Origin's host only: never a body, a cookie, a path with ids or a user.

## There is no CORS, except for one origin (CL-494 step 4)

By default no CORS middleware acts and no `Access-Control-*` header is sent. A page on another origin makes a request with
`Origin: <its origin>`, which is not allowed, so the guard answers 403 with no CORS headers and the page cannot even read the error. A
pre-flight `OPTIONS` with an `Origin` gets the same 403. Pages served from an allowed origin (the web app itself) send no `Origin` on `GET`.

**The one exception: `CHL_WORLD_ORIGIN`** (default empty = off). The owner may name ONE origin, exactly `http://127.0.0.1:<port>`,
`http://localhost:<port>` or `http://[::1]:<port>` (anything else, a wildcard or a list included, stops the start; so does the same origin also being in `CHL_ALLOWED_ORIGINS`). CrewHub World's page,
served from it, may read the chat in the signed-in person's browser with `fetch(url, { credentials: "include" })`, and only this:
`GET /api/dm/threads`, `/api/dm/threads/{agent}/messages`, `/api/dm/messages/{id}` and `/api/events` (a poll; no stream). The answer carries
`Access-Control-Allow-Origin: <that origin>` and `Access-Control-Allow-Credentials: true`; with the setting on **every** `/api` answer carries `Vary: Origin` (off: no header is added); no
`Access-Control-Expose-Headers` is ever sent. The person's cookie decides who asks and only their OWN conversation is shown (the viewer
filter, the person as the maker; never another admin's). The events are fixed to `dm.created` / `dm.answered` (any other type is 403 with
no CORS header) and a page is at most 50 events. The Origin header is compared byte for byte and the path as sent (any percent-encoding is refused). Any other method or route from that origin, an `OPTIONS`, and an `Authorization` header
with that `Origin` are 403 with no CORS header (a Bearer with loops' own allowed origins is unchanged). Accepted limit: any local
process that binds that port while the world is not running reads the signed-in person's own chat; the default is off. On a remote https
install the Lax cookie is not sent cross-site, so the answer is 401 (with the CORS headers) and the viewer key is the road there.
Design: `docs/proposals/crewhub-world-viewer-4-origin.md`.

## Two honest options for a browser client

**Option A, a small local relay (recommended today).** This is how CrewHub World runs: a host process next to
crewhub-loops, serving its page on loopback. Use the **viewer key** for the relay. In this setup
only its chat bubbles act as the person, with their own session, against the DM routes (which needs L8, CORS for
the configured origins). A process on the same host as crewhub-loops holds the
agent key file, talks to the Unix socket (or `127.0.0.1:8091`) with `Authorization: Bearer`, and serves the browser
from its own origin. The relay:

- forwards only an allow-list of `GET` paths and the event stream, and refuses every other method, so the
  browser can never write through the relay (the chat bubbles do not go through the relay: they
  call loops' DM routes with the person's own session, see L8);
- adds no `Origin` upstream and sends `Host: localhost`;
- keeps one upstream event stream and fans it out to its browsers, reconnecting with `after=<cursor>` (see `events.md`)
  so the 4-streams-per-key limit never matters;
- never passes the key, `Authorization` or cookies to the browser.

Why: the read path needs no change in crewhub-loops (only the chat bubbles, which call loops directly with the person's
session, need L8, and the browser's session cookie is `SameSite=Lax`, so L8 may also need a same-site or cookie
decision), it makes "read only" true by construction, the key never leaves the
host, and the CORS and Origin questions for reads disappear because the browser talks to the relay's origin. The cost is one
more process to run. Protect the viewer key because it can read across all projects and may have access to chat.

**Option B, direct browser reads.** The API enforces read-only access for viewer keys, but a browser on another
origin cannot use one directly. The CORS exception above covers only selected reads with a person's session.
A same-origin mount was considered for CrewHub World and dropped.

Use Option A and keep the relay's allow-list in one file. If direct browser access becomes available for the
same `GET` paths as in `read-model.md`, the client can switch by changing its base URL.
