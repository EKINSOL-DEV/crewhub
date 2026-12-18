# The roles shadow: what the proposed roles would say about real writes (CL-865)

**Nothing here changes what anyone may do.** Today's guards alone decide every request. The observer only watches.

## What it records

For every write request on `/api` (POST, PUT, PATCH, DELETE) it records, per day, project, principal, catalogue action:

- **what today's guard did**: from the response status alone. `2xx` is `allowed`, `403` is `refused`, `404` is `not_found` (never a refusal),
  anything else is `other`;
- **what the catalogue says** (`auth/permission_check.py`): `allow`, `deny`, `conditional` (a `C` or `O` letter, never counted as a yes or a no);
- **what the proposed roles would say** (`auth/permission_roles.py`, cut to the caller kind's ceiling): `allow`, `deny`, `conditional`, `unknown`.

A **finding** is a difference between the guard and the catalogue: a write that was allowed where the ceiling says no, or refused where the
ceiling says yes and the caller is a member. Findings are a capped sample (50 rows).

## Not verified

**The counts never claim to be verified.** The catalogue and the proposed roles are typed by hand, and the parity test
(`tests/test_permission_parity.py`) still lists cells it could not probe. The read route answers `"verified": false` with a note, and
`VERIFIED` follows `permission_check.ENFORCING`, which stays false exactly while that list is not empty.

## What it does not see

- Writes that do not come through a request: the postman, the watchdog, scheduled runs and the `system` actor.
- An indirect transition (a release, a deploy, a milestone) shows only as the request that caused it.
- A write whose project is in the request body (a ticket create) has no project in the path: it is counted with the project `-` and as
  `unknown`, never as a loss.
- This does not meet the CL-850 acceptance line "every write goes through one check in the core functions". That stays open for step 8.

## How it stays off the request path

- One pure ASGI middleware (`api/permission_observer_mw.py`) forwards every message unchanged. After the response has been sent it reads
  attributes only (route template, status, a few facts of the principal, the project slug and ticket reference of the path) and calls
  `put_nowait` on a bounded in-memory queue (1000). **A full queue drops the event** and counts it (`droppedQueueFull`). Nothing waits.
- An exception in the observer is swallowed there; it cannot change a status, a body, a header or a latency.
- The event holds no body, query, header, ticket text, message or key. The route is the TEMPLATE, never the real path.
- **One worker thread** (`auth/permission_observer.py`), started and stopped by the app's lifespan, judges the event and writes it to its
  **own file** `<state folder>/permission-observer.db` (with `-wal` and `-shm`). It shares no queue, thread, lock, counter or file with the
  write-boundary record (CL-315), which is unchanged.
- The worker reads the main database only through **its own read-only connection** (`mode=ro`, `query_only`, 50 ms timeout), one narrow
  query at a time, never retried. The main database runs in WAL mode (`db/connection.py`), where a reader never blocks the writer; the reader
  refuses to open when the file is not in WAL mode. A lookup that fails makes the cell `unknown`.
- A worker that cannot start or crashes: the state shows `failed`, events are dropped and counted, the app keeps running, nothing restarts in
  a request.

## The file (for whoever deploys)

A new file in the data folder, **not** in the backup's must-have list, safe to delete at any time (the counts start empty again). No
migration in the main database. Rows older than 30 days go once a day; above 20 000 count rows the **oldest day** goes first (`capped`).

## The read route

`GET /api/permissions/observed?days=7` (1 to 90), **human admins only** (an operator agent is refused). It answers the health of the observer
and the counts per project, per principal and per action (`writes`, `allowed`, `refused`, `notFound`, `wouldLose`, `wouldGain`,
`conditional`, `undetermined`, `mismatches`), plus the findings sample.
