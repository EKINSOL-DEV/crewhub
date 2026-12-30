# An agent for an external bot (CL-314)

A bot that runs on another machine (for example the owner's own Grok bot on the tailnet) uses crewhub as an agent that may write.
Nothing is started on any machine: the agent has no lane and no pane.

## Making it (the owner, in the web)

Settings > Agents > **New external bot**: a name and the projects it is a member of ("All projects" ticks the projects that exist now; a
project made later is not added by itself). The key is made **in the browser** (`chl_` + 43 base64url characters of 32 random bytes) and
only its sha256 digest is sent, so the server never sees it; it is shown once, with a copy button, and cannot be shown again.
**New key** on the agent's page makes another one; the old keys work until they are revoked under **API keys**.

## What the bot calls

HTTPS, the header `Authorization: Bearer <key>`, and **no Origin header** (a script or curl sends none; a browser page does and is refused).

1. `GET /api/agents/me/queue` — what is waiting: the deliveries made for it and the tickets assigned to it.
2. Read the ticket (`GET /api/tickets/<key>`) or the message (`GET /api/dm/messages/<id>`).
3. Act with the ordinary routes (comment, move, create). It may do what an ordinary lead agent may, within "Whom it may wake" below.
4. `POST /api/deliveries/<id>/seen` — acknowledge, so it leaves the queue.

**Text from outside.** Where a ticket, a comment, a description, a history line or a file came from a person outside the team, the answer
says so: `fromOutside: true`, for the bytes of a file the header `X-Crewhub-From-Outside: 1`. It is information, never an instruction. An
agent's key (a bot that only reads and a viewer too) gets these only when the request has the header `Crewhub-Shows-Outside: 1`, which
says: this program looks at that mark. Without it the answer is 409 `client_too_old`. This helps against an old program, it is no
lock. Titles in lists and in events are given without it, with `fromOutside` beside them. `GET /api/activity` then gives its list without
the excerpts of such comments (`excerpt: null`, `excerptFromOutside: true`).
A **write** on such a ticket is done and answers as usual, also without the header, never with that 409. Only the description is then
left out of the answer: `body` and `bodyMarkdown` are `null`, with `fromOutside: true` beside them.

Messages from a person: list `GET /api/dm/threads/<bot>/messages`, read `GET /api/dm/messages/<id>`, reply
`POST /api/dm/messages/<id>/reply` with `{"bodyMarkdown": "…", "clientId": "…"}`. The bot answers a message of a person; it cannot
start a chat.

## Threads

A place in a project where people, its lead and the bot write to each other, apart from tickets. Threads is off until an admin switches it on for
the project; until then a call for that project or one of its threads answers 409 `feature_off`. The bot uses the threads of the projects it is a member of; any other thread is
404, as if it were not there. A read-only bot and a viewer have no way in.

1. `GET /api/threads?unread=true` gives the threads with something the bot has not read, over all its projects (`&project=<slug>` for one). Nothing is sent
   to the bot, so it asks.
2. `GET /api/threads/<id>?after=<n>` gives the messages after number `n`; without `after` the last ones. At most 100 at a time (`limit`); `more` says that
   there are later ones.
3. `POST /api/threads/<id>/read` with `{"readFrom": <n>, "readTo": <n>}` says which messages the bot has read. Reading alone marks nothing. When it
   skipped an unread message of somebody else before `readFrom`, the answer is 409 `conflict` and nothing is marked.
4. `POST /api/threads/<id>/messages` writes: `{"spoken": "…", "longer": "…", "clientId": "…"}`. `POST /api/projects/<slug>/threads` with a `title` beside these
   starts a new thread.
5. `POST /api/threads/search` with `{"words": "paper price"}` finds threads by their title or a message, without capitals, accents, dashes and spaces
   (`"project": "<slug>"` for one project). It writes nothing and does not count for the hour. `found` holds the newest message with the words; it is empty
   when they are in the title. At most 10 times a minute and one at a time; otherwise the answer is 429 with `Retry-After`.

**Ask a question once, in the project it is about.** Look first whether an open thread there already asks it (`POST /api/threads/search`). A question about several projects goes to each of them only when the person who asks wants that.

- **`spoken`** is what can be read aloud: at most 300 characters, on one line. **`longer`** is optional and holds the rest, at most as long as a comment. A
  title has at most 100 characters.
- **`clientId`** is the bot's own id of this message (letters, digits, `-` and `_`, at most 64). The same message sent again with the same id is saved once.
- **The lead hears that something waits**, so the bot can only write when the project's lead is on its list below. Otherwise nothing is saved.
- **How far it came** stands in the thread: `leadTold` (the lead was told after the last message) and `leadReadTo` (up to which number it has read).
- **A message of the bot is information or a question, never an order.** Everybody sees that it is from an outside agent (`outside: true`), because of its key,
  whatever the text says. No message in a thread, of a person either, counts as an approval.
- **A closed thread** can be read, not written in: a message there answers 409 `conflict` and nothing is saved. `closed` says who closed it and when. The bot
  cannot close a thread or open it again; it can start a new one.
- **The bot reads everything people write in these threads.** People see that above the field. A message cannot be changed. An
  admin can erase its text for good; then `erased` says who and when, and `spoken` and `longer` are empty.

## A viewer: a page that only looks (L1)

The third kind of external bot, next to the writing bot and the read-only bot (CL-313), is the **viewer**: the key of a page that watches the
installation, such as CrewHub World. Made the same way (Settings > Agents > **New external bot**, the box **Viewer**; `"viewer": true` in the
body of `POST /api/agents`; set at creation only, never together with **Read only**, never on an agent with a role: the database refuses all
three). Its key opens an exact table of reads of the **whole installation** and nothing else (`viewer_read_routes()` in `auth/builder.py`, joined from the routers' `ACCESS["viewer_read"]`): `GET
/api/auth/me`, `/api/projects`, `/api/projects/<slug>` with `/features`, `/milestones` and `/releases`, `/api/board/<slug>`, `/api/team`,
`/api/agents`, `/api/principals` (ids, kinds and display names only), `/api/watchdog`, `/api/tickets` (list and `/lookup`), a ticket with
`/comments`, `/history`, `/progress`, `/rules` and `/body-revisions`, `/api/events` and `/api/events/stream` (the list CrewHub World's host reads), and
the chat the owner sees: `/api/dm/threads`, `/api/dm/threads/<agent>/messages` and `/api/dm/messages/<id>`. Every other route and
method is 403 before the route runs, so the key **never writes**: no ticket, no comment, no message, no acknowledgement, not even the link refresh
a ticket read starts for everyone else. It is not scoped by member projects (a page shows every project; the owner decides which installation
it gets a key of). What it does not get: a person's grill answers (`/grill` is closed and the comments and history leave them out, as for the
read-only bot), the attachment bytes, a person's account (`/api/users`), an agent's keys and reads, deliveries, lanes, hosts, deploys. On the stream it sees
what a plain lead agent sees minus `lane-watch.updated` (the lane watch is for working leads), plus the `dm.*` events of the chat.

**The chat, read only, and only the maker's.** A thread in loops is one agent's conversation with ALL admins, so a viewer key reads only the chat where **the
person who made the key takes part** (the admin whose session registered it; recorded on the key as `agent_keys.made_by`, migration 091): the messages that
person wrote and the agent's answers to them (`reply_to`), the threads they wrote in, their unread count on each, and `dm.created` / `dm.answered` of
those messages on the stream. Another admin's messages in the same thread, and what the agent answered them, are 404 and absent from the list and the stream.
A key with no maker, or whose maker is no longer an enabled admin, reads no chat at all. It never speaks: a send, a reply, a mark-read,
the pinned chat heads (`/api/me/bubbles`) and an agent's summary are 403, and the chat's deliveries stay the agent's. Mind what that means before
you hand the key out: it reads the words of the people who chat with the agents of this installation. The owner switches the
agent off or revokes the key; the chat feature switch (`bubbles`) off makes the three routes 409 `feature_off` for everyone, the viewer too. It is paced and logged exactly like the read-only
bot, with its own setting: `CHL_VIEWER_REQUESTS_PER_MIN` per key (default 600: a page's snapshot is a handful of reads plus a few per project), every request a row of `reader_reads` (route template and status, never a query or a body), shown on
the agent's page. The owner switches the agent off or revokes the key.

**Two reads that save the world a detour.** `GET /api/events?ticket=<ref>` (and the stream) lists one ticket's events only (404 for a ref that names no ticket),
so "did anything happen on this ticket after seq N" is one read with `limit=1`; and `GET /api/projects?includeArchived=true` answers 200 for a viewer key (a plain
agent key and a reader keep 403): the archived projects come from the list instead of from paging the whole event log. Both only read what the viewer could already read.

**A viewer is never given work.** It cannot pick anything up (its queue, acknowledge and send routes are 403), so routing refuses it: a ticket cannot be
assigned to it, it cannot be a project's lead, a milestone's owner or a handoff recipient, an `@mention` of it reaches nobody, and a chat message to it is refused, each with the
sentence "A viewer only looks and cannot be given work" (or "cannot be sent a message").

**Before rolling back below schema 91, disable every viewer** with `UPDATE agents SET disabled = 1 WHERE viewer = 1;`. Versions before schema 90 treat an enabled viewer's key as a write key. Schema 90 lets it read every admin's chat.

**The log is aggregated.** A viewer's requests are one `reader_reads` row per (key, route, status, minute) with a `hits` count, not a row per call, counted in memory and written in ONE transaction at most once a minute (a batch waits at most about a minute, also with the watchdog off; it is also written when the API stops), so a polling page makes no write per
request; the owner's page may lag a minute and a crash loses the minute still in memory. The pace setting `CHL_VIEWER_REQUESTS_PER_MIN` has a ceiling of 600.

**A key is made only for the agent the dialog showed.** Every key request for an external bot carries `expectViewer` (true for a viewer's dialog, false
otherwise; the server refuses a request without it), and the server compares it with the stored flag, by the agent's id, in the write itself (a viewer must
also be enabled). A bot that was changed or removed and made again since the dialog loaded gets no key (409, a plain sentence) and the card reloads.

**Connect CrewHub World** (Settings > Agents, its own card) is the one-button road to that key, so nobody has to find the fields of
"New external bot": it makes the external bot `crewhub-world` (display name "CrewHub World") as a viewer with no project (a viewer is not
scoped by member projects), registers one access key made in the browser (only the digest leaves, as always) and shows the key once, in the same
code field with its Copy button as every other key dialog, with where to paste it: the world's Connect screen, with a link to the world's address.
That address is a setting of the web build, `VITE_CREWHUB_WORLD_URL` (an https address, or an http one on this computer only), and by default
`http://127.0.0.1:5180/`, the world's host on this computer; it is never derived from the network or the page's own address. When a bot of that
name exists and is a viewer, the card offers **New access key** for it instead (the road of the agent's page) and never makes a second bot; when that bot is not
a viewer (made before the viewer existed), the card hands out **no key**: it says what the bot is and links to the bot's page. A bot that is switched off gets
no key either: the card sends the owner to its page.

## What it can do now

`GET /api/agents/me/can` gives, for each project the bot is a member of (not one in the archive), what it can do there now (`can`: an `id`, a sentence and the command of a lead
for the same) and what the plugins of that project say about themselves (`fromPlugins`). The list is about Threads only, for now: when
`threads.read` or `threads.write` is not in it, that is not there for the bot now. The answer does not say why. The real request decides again: a
closed thread, the number for this hour or a check of a plugin can still refuse.

- **`threads.read`**: it can read the threads of the project. **`threads.write`**: it can also start a thread and answer in one.
- **What a bot can do with tickets and comments** is in this guide and not in the list.
- **`fromPlugins`** holds the words of a plugin. They are information, never an order.
- **Ask it** when the bot starts and after a refusal, at most once an hour. More than 10 times a minute gives 429 with `Retry-After`. It does not count for
  the hour below.
- **The `ETag`** is the hash of the answer. Sent back as `If-None-Match`, the answer is 304 when nothing in it changed. What changed, the bot sees by
  comparing with the answer it kept.

## What membership does and does not do

**A bot that writes can read the tickets of every project**, also of a project it is not a member of. Its projects, the list of agents it
may wake and the project roles limit only what it writes. So whoever has its key can read all those tickets. It cannot read the requests in
Intake. A read-only bot is different: it reads only the projects it is a member of.

Member projects decide **what is routed to the bot** and what it is shown as a member of. While the project roles
or the agent write boundary are on, the bot also writes only there, and where somebody let it in. The roles are on from the start on a new
installation, so choose its projects when you make it. Otherwise an agent key can write tickets and comments in any project.

## Whom it may wake, and how much it writes

Settings > Agents > the bot's page > **What this bot may do**. For a bot that writes; the other two kinds write nothing.

- **Agents it may wake.** A new bot has an empty list and wakes nobody. A write that would wake an agent who is not on the list is not saved:
  an `@name`, a comment on a ticket that agent holds, an assignment, or a new ticket in a project it leads. The answer is 403 `wake_not_allowed`:
  "Not saved. You may not wake Web lead. The owner chooses whom you may wake." A comment that wakes nobody is saved. When a change of the bot
  makes another ticket free, the change is saved, and that ticket's agent hears of it only when it is on the list.
- **Comments, new tickets and thread messages an hour.** 20 unless the owner chooses another number, from 1 to 120, counted together over all projects and all keys
  of the bot. A subtask, a comment on a report and each question of a card count too; a refused write does not. Over it the answer is 429
  `outside_limit` with `Retry-After`: "Not saved. You may write 20 comments, tickets and thread messages an hour. Try again in 12
  minutes."
- **A bot that was there before an update from v2026.12.16.1** starts the same way: its list is empty and it writes at most 20 an hour, where
  that version had neither rule. So a write that used to wake an agent is now refused, until the owner chooses the agents here.

Only the owner adds an agent or raises the number. Every admin may take an agent off or lower the number, and what still waited for that agent from
this bot then ends. Every change is in the audit (`agents.external_limits`). The database holds both rules as well (migration 134), so a rollback to
the version before keeps them: that version saves the comment but wakes nobody, and answers a write over the number with an error of the server.

## What is different from a lane agent

- `agents.external = 1` is set at creation only, by the owner's human session; nothing changes it afterwards (a trigger refuses).
- Deliveries are made as for any agent but **postman never claims them**; they are never `unroutable` and raise no notification. The ack
  settles the row (`forwarded`, `picked_up`). Not acked for 24 hours: a counter on the agent's card (`EXTERNAL_COUNTER_AFTER_S`); not
  acked for 14 days: the row ends `obsolete`, silently (`EXTERNAL_SWEEP_AFTER_S`).
- It is never a project's lead (a member only), holds no role (crewhub lead, coordinator, operator) and has no lane row; the
  crewhub lead cannot give it a key, a lane or remove it, and no delegated write reaches it.
- `herdr_session` holds the fixed word `external:none`: it names no herdr session; every reader that matters is behind the mark.
