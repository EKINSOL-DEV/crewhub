# The roles shadow: what the proposed roles would say about real writes (CL-865)

**Nothing here changes what anyone may do.** Today's guards alone decide every request. The observer only watches.

## What it records

For every write request on `/api` (POST, PUT, PATCH, DELETE) it records ONE judgement, per day, project, principal and catalogue action:

- **what today's guard did**, from the response status alone: `2xx` is `allowed`, `403` is `refused` (**a 403 for any reason** on a matched route, not
  always the permission guard: an expired or invalid delegation also gives 403), `404` is `not_found` (never a refusal; the write boundary's membership
  refusal is a 404, so it is counted here), anything else `other`. A disabled account is refused before routing and is not counted at all;
- **what the catalogue says** (`auth/permission_check.py` `decide`): `allow`, `deny`, `conditional` (a `C` or `O` letter, never counted as a yes or a no);
- **what the proposed roles would say** (`permission_check.decide_by_roles`, the one function step 8 enforces, fed by `permission_roles.roles_for`).
  A kind is either a role kind or a no-role kind (`permission_catalogue.ROLE_KINDS`, `NO_ROLE_KINDS`; the start refuses a kind in both or in
  neither, and a kind in neither is a deny). A `-` letter is a deny; an explicit-only action needs a role holding it for every kind, a human admin
  included; otherwise an installation-scope action and a no-role kind (`admin`, `admin_key`, `builder`, `reader`, `service`) keep the ceiling's
  own outcome, and a role kind needs a role holding the action: then `Y` is an allow and `C` or `O` stays `conditional`, without one each is a
  deny (CL-853 §2.1); the project-admin grant of an agent counts (an `agent_rights` row only: the crewhub
  lead flag is no grant, since today that agent passes only with a delegation for each write).

The worker stores its own verdict (`delta`: `lose`, `gain`, `conditional`, `undetermined`, `none`; `finding`); the read route only sums what was stored.

- **A road with several actions** (a ticket move, a ticket create) is ONE request. A `delta` of `lose` or `gain` and a finding exist only when EVERY action
  of the road gives the same answer; otherwise the row is `undetermined` and is stored once under the road (`PATCH /api/tickets/{ref}`).
- **Unknown, never a refusal:** an agent whose kind depends on its standing in the project (an ordinary agent, an operator, a router) gets `unknown` when
  the project, its membership, its lead or its project-admin right could not be read. A write whose project is in the body (a ticket create) is `unknown`.
- A **finding** is a difference between the guard and the catalogue: allowed where the ceiling says no, or refused (a 403) where the ceiling says yes and
  whoever the caller is, a non-member agent or router included, with ONE named exception (`MEMBERSHIP_403_ACTIONS` in
  `auth/permission_observer.py`): `project.reports` and `ticket.create`. There a scheduled run's output is counted in its own transaction
  (`domain/scheduled_tasks.py` `account_output` -> `_own_run`), which refuses with 403 an agent that is no longer an enabled lead of the project
  (`lead_problem`: membership or lead), so a non-member ordinary agent's or router's 403 on those two actions is today's rule, not a finding. Everywhere
  else: the membership rule (`auth/write_boundary.py`) answers a 404 in `on` and lets the write pass in `log` and `off`, and the other 403s that read the
  caller's membership (the wait withdraw, an automation proposal) are on `C` rows, which are never a finding. The sample holds the newest 50.

## Not verified

**The counts never claim to be verified.** The catalogue and the proposed roles are typed by hand, and the parity test
(`tests/test_permission_parity.py`) still lists cells it could not probe. The read route answers `"verified": false` with a note. `VERIFIED` is a
literal, changed by hand together with the note when the owner accepts the roles.

## What it does not see

- Writes that do not come through a request: the postman, the watchdog, scheduled runs and the `system` actor.
- An indirect transition (a release, a deploy, a milestone) shows only as the request that caused it. A milestone reference never resolves to a project
  here, so a milestone write of an ordinary agent is `unknown` and the rest are counted under the project `-`.
- The standing is read after the response: a request that itself changes a lead or a membership is judged against the new state.
- A ticket reference is looked up only on the `/api/tickets/{ref}` family; any other `{ref}` (a milestone, a release) gives `unknown` standing.
- The observer counts the shipped Hello comment route as `plugin.hello.say_hello` and uses the ticket to resolve
  the project. Other plugin routes covered by the catalogue exemption stay outside the counts.
- A request refused before routing (the security middlewares answer before a route is matched: authentication, a disabled account, origin) has no
  route template and is not counted. A membership refusal of the write boundary (mode `on`) is a 404 on a matched route: it is counted as `not_found`,
  never as `refused`.
- Roads that carry no project in the path: `/api/releases/{release_id}`, `/api/labels/{label_id}`, `/api/comments/{comment_id}`, `/api/deploys/{ident}`
  and `/api/attachments/{attachment_id}` (and the milestones above). An agent whose kind depends on its project standing (an ordinary agent, a router,
  an operator) is `unknown` there; a person, and a credential of a fixed kind (the agent no-role kinds: `admin_key`, `builder`, `reader`, `service`), is judged and counted
  under the project `-`.
- Nearly every ticket move, ticket PATCH and ticket create of an agent whose kind depends on its standing is `undetermined` (actions on one road that
  give different answers, or the project in the body), so that part of the report is thin. A credential of a fixed kind is judged there like a person. A later step can pass the action actually performed from the core function.
- This does not meet the CL-850 acceptance line "every write goes through one check in the core functions". That stays open for step 8.

## How it stays off the request path

- One pure ASGI middleware (`api/permission_observer_mw.py`) forwards every message unchanged. After the response has been sent it reads attributes only
  (route template, status, a few facts of the principal, the path's project slug and ticket reference, each capped at 64 characters) and calls
  `Observer.submit`. **`submit` takes no lock at all:** it compares the length of a deque, appends to it (both atomic) and increments a counter that only
  the event-loop thread writes. The queue holds 1000 events; **a full queue drops the event** and counts it (`droppedQueueFull`). The worker polls every
  100 ms, so nothing signals it. The locks the request thread can touch through the observer: none.
- An exception in the observer is swallowed there; it cannot change a status, a body, a header or a latency.
- The event holds no body, query, header, ticket text, message or key. The route is the TEMPLATE, never the real path. **The path segments are never
  stored:** the worker validates them (project slug and ticket reference rules) before a lookup, and the file holds only the canonical slug of a project
  row, or `-`.
- **One worker thread** (`auth/permission_observer.py`), started and stopped by the app's lifespan, judges the event and writes it to its **own file**
  `<state folder>/permission-observer.db` (with `-wal` and `-shm`). It shares no queue, thread, lock, counter or file with the write-boundary record
  (CL-315), which is unchanged. Before it opens anything the file is compared (resolved path and inode) with the main database and the boundary file; on a
  collision the observer is off (`failed`, with the reason in the health answer). The check covers the base file and the `-wal`, `-shm` and `-journal` side files of the three files, and it runs again before EVERY read of the report, which then answers failed health without opening the file.
- The worker reads the main database only through **its own read-only connection** (`mode=ro`, `query_only`, 50 ms timeout), one narrow query at a time,
  never retried. The main database runs in WAL mode (`db/connection.py`), where a reader never blocks the writer; the reader refuses to open when the
  file is not in WAL mode. A lookup that fails makes the cell `unknown`.
- Stop: an independent stop signal, checked every turn of the worker, which closes both connections when it leaves. A worker that dies makes the observer
  `failed`; what is sent to it afterwards is counted (`droppedFailed`). A worker that cannot start or open its file never stops the app.

## The file (for whoever deploys)

A new file in the data folder, **not** in the backup's must-have list, safe to delete at any time (the counts start empty again). No migration in the
main database. Rows older than 30 days go once a day; above 20 000 count rows the **oldest day** goes first, with its findings, in one transaction (`capped`); when every key is from today a
new key is refused instead, never today's rows deleted. Such a refused key is counted only in `capped`, not in `written` or the counts; if it was a
finding, the finding still enters the sample (it has its own cap of 50), so the sample can hold a finding with no matching `mismatches` count.

## The read route

`GET /api/permissions/observed?days=7` (1 to 90; `days` UTC dates, today included), **human admins only** (an operator agent is refused). It answers the
health of the observer and the counts per project, per principal and per action, all four answers from ONE read snapshot (`writes`, `allowed`, `refused`, `notFound`, `wouldLose`, `wouldGain`,
`conditional`, `undetermined`, `mismatches`), plus the findings sample. A file that cannot be read gives `readFailed`, not an error.

## When it goes

The observer is a leaf. It is **deleted one observation window after the step 8 switch**: once the roles enforce, "what today's guard did" and "what the
roles would say" are the same function and the comparison tells nothing. `decide_by_roles` stays; the middleware, the worker, the route, the route-access
line, this note and the state file go.

## The kept counts of the project roles (CL-853)

While the project roles stand on Log, every write still goes on. crewhub adds up per day what the roles would have said, in a small file of
its own: `role-counts.db` in the data folder (with `-wal` and `-shm`). An admin reads it under Settings, Features, or with
`GET /api/permissions/role-counts` (human admins only).

- **What is in it:** per day the project, the action, the kind of account, the roles it held, the answer, and how often. The **account** stands
  beside it only when the roles say no, when a role could not be read, when only a tie allowed it, and in the few cases that are counted apart.
  Never a ticket, a title, a text or a key.
- **What counts:** only what was really saved, and a refusal by the roles once they are on. The same question twice in one write counts once.
- **When a day counts (UTC):** the roles stood on Log or on all day; the write journal watched that day whole; the counter kept everything from
  midnight to midnight; and agents asked at least 150 questions. A quieter day is skipped. A day that is not whole starts the count again, and
  the page says why. One such day is needed, within the last 21.
- **After 90 days** a day is removed, also from the bytes of the file. When crewhub is off nothing is removed until it starts again.
- The file has a fixed limit of 16 MB. A full file stops counting and says so; it never throws an old day away. A fault in the counter costs
  that day, never a write.

The backup that crewhub makes itself does not hold these counts. A copy of the whole data folder does: with the names of accounts, for the last 90 days before the copy was made. crewhub cannot remove them from a copy, so keep such a copy as carefully as the folder itself, and no longer than you need it.

## The write journal and its off switch (CL-853 S4)

Like the observer, the write journal only WATCHES. It records which rows of the governed tables (`GOVERNED` in `auth/write_catalogue.py`) a write
changed, and at the end of each write transaction counts the rows that no authorized scope covers. It never refuses a write, and nothing a person
sees changes. It lives in the connection's TEMP schema, never in the database file.
The log names each new combination of table, operation, column group and action once per start, never a value, a name or an id:
`write journal: table tickets, update, group fields, action release.edit: 1 row(s) outside an authorized scope`.
The action `none` is a write without any approval, `own` the caller's own row, `unknown` a word that is in none of our lists.

**Edit history.** Ticket descriptions, reports, project types and ticket templates keep
the version replaced by an edit. Automations and scheduled tasks record before and after
values. These six history tables have one writer each. The inventory checks for a single
INSERT that leaves the revision ID to SQLite, and rejects other writers, migration writes,
trigger writes and cascading changes to those rows. The edit and its history share a
transaction. Only the history copies have this exemption. The live records keep their own
access checks.

**Fixed names used by foreign keys.** Migrations 075, 098, 106, 128 and 131 populate `automation_when_types`,
`owner_request_operations`, `ticket_history_fields` and `delivery_reasons`. These four tables
hold names only. The inventory checks their exact seed statements, rows and single `id` key.
It rejects application writers, writes through triggers and foreign key actions that could
change a name. Any new name or writer requires a fresh review. This exemption covers only
the names. Operations such as creating an owner request keep their own checks.

**Legacy tables without writers.** Audit and inventory still read old `agent_actions` records after
the executor was removed. Remote work sessions were retired, leaving `remote_sessions` in the
schema. The import ledger (`import_ledger`) is currently unused. Existing rows can stay in all
three. The inventory checks a fresh in-memory schema for empty tables, their original columns
and keys, triggers and foreign key actions. It checks application and migration SQL for new
writes or schema changes, including changes later undone in the same migration. Introducing a
writer requires a new review of the affected table. The check never opens an installed database.

**Turning it off (no new image).** Set `CHL_WRITE_JOURNAL=off` for the API (`compose.yaml` passes it on: put it in the env file or the shell
that starts compose, then recreate the api service). Any other value, or none, leaves it on. It is read at every write, but a running container
keeps the environment it was created with, so in practice it takes effect at the **next start** of the api container.

**What off skips.** The journal tables and triggers are not created, no scope is judged, nothing is counted or logged: every write does exactly
what it did before the journal existed. Nothing is removed from the database, so switching it back on needs nothing but a restart.

**How to see that it is off.** The first write after the start logs one line: `write journal: switched off by CHL_WRITE_JOURNAL=off`.
**When the journal itself fails** it switches itself off until the next start, and the write goes on. When its own step made a statement fail, that
statement runs once more without the journal. So a broken journal never stops somebody from revoking a key or switching an agent off. A real error (a
key that exists already, a wrong column) stays that error, and the journal stays on. The log says so once, at level ERROR when it broke a change:
`write journal: it failed at a change of agent_keys and is switched off for this process; the change was made without it (statement, SQLITE_ERROR)`.
The last word is the kind of fault, never its text. It also goes off when a table has lost its watch, and names that table.
**Its memory has a limit.** What it notes of one change stays in memory, 16 MB at most (more than 100,000 rows in one change), and never goes to the
folder of temporary files. A larger change goes on without the journal, which is `failed` from then on. A full disk stays an error of its own.
**A plugin's table that does not fit** what crewhub expects is not watched. The log names it once, `unwatched` in the health answer counts such tables, and
those days do not count for the roles. The journal goes on for every other table.
**Where an admin sees it.** `GET /api/health` gives a signed-in human admin `writeJournal`: `state` (`on`, `off` by the setting, `failed`), `since` and
`table`, `shape` (that table does not have the shape expected, so a restart does not help) and `unwatched`. The dashboard shows one line when it is
`failed`, and one when a plugin's table is not watched. It never makes `ok` false.

**The full day.** **Settings, Features** shows an admin whether the journal watched a full day, from midnight to midnight (UTC); the roles need
one. What asks somebody to do something stands on the dashboard: that something else wrote in the database (until seven
good days came after it), or that restarts were too slow to compare. A roll-out that keeps
crewhub stopped for longer than ten minutes, or a version that watches other tables, lets the count begin again. So plan no roll-out on that
day without knowing this. A short, clean restart joins the day.

When it is on, the first write that no scope covers logs one line per table, per process: the table, the operation and a row count, never a
value or a name.
