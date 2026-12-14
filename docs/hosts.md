# Hosts, host keys and the host report (CL-43 O3a)

A **host** is the machine crewhub runs on, telling crewhub-loops what is installed on it (herdr, docker, tailscale, the agent tools). crewhub runs on ONE
computer (CL-768): there is one local host, the one the service install makes.
It is not an agent: it has a **host key** that opens only the routes listed below and can never authorize control, create or run an
action, or approve a folder root. The plan is `PLAN-crewhub-loops-onboarding.md` §3.1 and §4.4.

## The key

`chh_` + 43 urlsafe characters, made by the machine, kept in a `0400` file. The server only ever sees its sha256
**digest**; the key is never sent, stored, logged or printed. The host id (`hs_…`) is the server's.

**The service makes it** (`crewhub service install`): a few seconds after the API first starts it writes `host-<label>.key` and `host.id` in
`~/.config/crewhub-loops/secrets` and enrols the machine as THE local host (`docs/service.md`). Nobody enrols a computer by hand; a second host is
refused (CL-768). The one road by hand that remains is the container deploy's folders-only key (`deploy-folders`, see "The folder check of a deploy
host" below; **builders never run this against production, the operator does**):

    docker compose … exec -T api crewhub-hosts enroll --label deploy-folders --digest-stdin --local < digest.txt

It prints `enrolled host hs_… (key <fingerprint>)`; the machine reports as that id. The command is idempotent for the same
digest and label, refuses a taken label whose host still has a live key, a second `--local` host, `--local` on a host that is
not the local one, a NEW host without `--local` (CL-768: crewhub works with one computer), and a revoked key (a revoked key
never revives). **Recovery:** after the admin revoked every key of a host,
enrol a NEW key under the SAME label: the host keeps its id (and stays local); nothing else changes. Like `crewhub-agents`, refuses while a migration is pending and an agent action is in flight
(the drain rule of `docs/deploy.md`).

## What a host key may do

| Request | Answer |
|---|---|
| `PUT /api/hosts/{its own id}/report`, exact path, no query | the report (below) |
| `GET /api/hosts/{its own id}/folders`, exact path, no query | the folders of EVERY active project when this host is the folders host, else none (below) |
| `GET /api/hosts/{its own id}/settings`, exact path, no query | the two gate-slot numbers (read only); not for the folders-only key |
| `GET /api/hosts/{its own id}/lead-starts`, `POST .../lead-starts/{request id}/answer` | the start requests the owner made for a lead that is gone, and ONE fixed word back (CL-233); `docs/cli-user-guide.md` §3; not for the folders-only key |
| `GET /api/hosts/{its own id}/tasks` (CL-259 step 5) | the fixed tasks a plugin asked THIS machine (`id`, `task`, `values` only). Reading hands a task out ONCE (open to claimed); only tasks assigned to this host; not for the folders-only key |
| `POST /api/hosts/{its own id}/tasks/{task id}/answer` (CL-259 step 5) | how a claimed task of this host went: ONE fixed word (`ok`, `no_twg`, `not_signed_in`, `timeout`, `too_big`, `failed`, `unknown_task`, `bad_values`), a `version` and, with `ok` only, a `result` that is parsed strictly. Body at most 64 KB (`413`), a body that does not match the shape or a result with an extra key, a url that is not https on `bitbucket.org`, more than 50 pull requests: `422`, nothing echoed, the task stays claimed. Another host's task, an unknown one or one not yet read: `404`, the same answer. A task nobody answered in 2 minutes is closed as `expired` by the server |
| anything else: another method or path, another host's id (existing or not), a trailing slash, other case, an escaped character, a query string | `403 host_not_allowed`, from the middleware, before any route runs |
| any request that carries a `chh_` bearer to a public route (login, setup) | `403` for a valid key, `401` for an invalid one: a host key never takes the public shortcut |
| `/api/health` | the one public route that answers it, as an anonymous caller |

**One computer (CL-768).** Only THIS install's computer (the local host) passes `require_host`. Any other recorded host's key
is `403 host_not_local` on every route above, with one sentence: "crewhub runs on this computer only: other computers recorded
in this install are no longer used, and their keys open nothing". **Until slice 6** one exception stands, resting on the LABEL,
never on `is_local`: a key of the host labelled `deploy-folders` (the container road's folder reporter) passes for exactly
`GET /api/hosts/{id}/folders` and `PUT /api/hosts/{id}/report`, and its report must still be folders-only.

The allowlist is `host_routes()` in `api/security.py`, joined from the `ACCESS["host"]` declarations in the router files. `current_principal` itself refuses a host, so no other route can accept
one; `require_host` is the one dependency that does. At boot, `assert_host_routes` fails the start when the allowlist and the
routes that use `require_host` differ. A bad `chh_` key is `401` through the same global limiter as agent keys; a host key together
with ANY `Cookie` header, of any name, is `400 ambiguous_auth`; an agent key or a person on the report route is `403`.

## The report, v1 and v2

`docs/host-report.schema.json` (generated from `contracts/hosts.py` by `scripts/gen_schemas.py`; `check.sh` is red on drift). Types are strict: `true` is not a version or a counter, `"2"` is not 2. `installed` is tri-state for tools, herdr, docker and tailscale: `null` means the lookup itself failed and is stored and shown as such, never as "not installed". Version 1 has **no folders**: a
`folders` key, or any unknown key, is `400`. Version 2 (CL-43 O7) is version 1 plus `folders`; the server accepts both, told apart by the integer `v`
(`true`, `1.0`, `"2"`, another number or none is `400`). Bounds: 64 KiB body (`413`), 8 profiles per tool, 64 sessions, 64 tools. Every
string is a short token, not free text: names and codes match `[a-z0-9][a-z0-9._-]{0,63}`, versions `[A-Za-z0-9][A-Za-z0-9.+~:-]{0,63}`,
OS words a short word; nothing with a control or bidirectional character, shaped like a key or a known secret prefix
of a vendor, or an unbroken token of 32 characters or more, so an e-mail address, an account id or a path
has no field to hide in. No environment, file content, organisation, socket path or token. The enrolment label is the host's name: `host.label` in the report is validated
and ignored.

| Rule | Detail |
|---|---|
| Replay | `seq` must be greater than the stored one (checked first: an equal or lower one is `409` even within the five seconds), checked in the same statement that stores it: otherwise `409 report_stale` and nothing is refreshed. The doctor sends `max(stored + 1, unix milliseconds)`. |
| Rate | One accepted report per host in five seconds: `429 report_rate` with `Retry-After: 5`, before anything is written. |
| Clock | `observedAt` more than 10 minutes from the server's clock: `400 report_clock`. Staleness uses the server's receipt time (stale after one hour). |
| Unchanged content | Stored with the new `seq` and `received_at`; no event. A changed report emits `host.reported` (admins and operators, empty payload). |
| Last use | `host_keys.last_used_at`, at most once a minute, written in the host's own report only. |

## Executors (CL-131), removed

The old executor road is gone (CL-233): a doctor no longer reads or sends `executors`. The optional field is still accepted and stored from an older doctor, and nothing shows it.

## Project folders (CL-43 O7)

The API never sees the machine's files: it stores a project's root folder and extra folders after a syntax check, and the machine checks the
folders themselves. `GET /api/hosts/{id}/folders` (the host's own key) answers `{folders: [{project, projectRevision, role, path}], truncated}`: the
root, then the extra folders, of every active project when this host is the folders host ("The host" below; any other host gets none), projects by slug, at most 110 lines (`truncated` says there were more). The doctor checks each
(exists, a directory, readable, owned by the user, no symbolic link on the way, inside an approved root) and sends the results as `folders` of a v2 report:
`{project, projectRevision, role, path, ok, problem}` with `problem` one of `missing`, `not_directory`, `unreadable`, `symlink`, `not_owned`,
`outside_roots` (`ok` exactly when there is none). A path is judged by the API's own folder syntax, not by the report's token filter.

| Rule | Detail |
|---|---|
| What is kept | A line about an active project and one of its CURRENT folders, in the role it has. Anything else is dropped without an error: the doctor's list may be a few seconds older than the project. |
| A v1 report | Leaves the stored checks as they are (an older doctor does not wipe them). A v2 report with `folders: []` clears the host's checks. |
| The host | CL-768 (one device): the FOLDERS host checks. It is the container road's `deploy-folders` host (found by its label) when it has a live key, else this install's own computer (the local host). It is asked for the folders of EVERY active project, and only its checks are shown. Nothing reads or writes `projects.folders_host_id` or `folders_bound_by` any more: the plugins ask this install's computer, the WORKING host (CL-768 slice 4). |
| Void | `projects.folders_revision` is the revision at which the root or the extra folders last changed. A check made at an OLDER revision is "not checked yet"; an edit of the name or description does not void it. |
| The page | `GET /api/projects/{slug}/folders` (human admins and admin-scope lead agents): `{folders: [{role, path, state: ok\|problem\|unchecked, problem, observedAt}]}`. |
| Launch | Display only: saving an unverified folder is allowed, and no start waits for a check (the `folder_unverified` refusal went with #514; its dead helper `folder_verified` went with CL-768). |

**Other computers recorded earlier (CL-768 line 5).** When the install holds hosts other than the local one (the
`deploy-folders` row is not counted), the API says so in ONE warning line at every start, with the count and no label;
on the service profile it writes `others N` to the word-only file `hosts-state` in the run folder, and `crewhub service
status` prints one `hosts:` line from it (never red: the install works). The file is removed when there are none, and on
any doubt. Settings > This computer shows the same count in one notice. Their rows, keys, reports and checks stay untouched.

**The owner's choice (CL-514), removed (CL-768).** crewhub works with one computer, so a project's folders are this computer's. The web no longer shows the field "The project's folder is on" nor its "No computer" opt-out, and the API refuses `foldersHostId` on `PATCH /api/projects/{slug}` (`400 validation_error`, like any unknown field); `ProjectOut` no longer carries `foldersHostId` or `foldersBoundBy`. Every active project is checked, a project once set to "No computer" or bound to another computer included. The stored columns stay, unread (the plugins stopped reading `folders_host_id` in CL-768 slice 4).

## Reading and revoking (admin)

`GET /api/tools` (v2, CL-768) shows THIS install's computer: `{v: 2, machine, others}`, where `machine` is the local host with its latest report, tools and key fingerprints (no label; `null` before it is enrolled) and `others` only COUNTS the other recorded hosts. `POST /api/hosts/{id}/keys/{fingerprint}/revoke`
(`204`, a repeat is a no-op, `404` for an unknown key, a key of another host, or any host that is not this computer, audited as `hosts.revoke`) takes effect on the
next request: the lookup excludes revoked keys, there is no cache. **Recovery:** on this computer, move the revoked `host-<label>.key` out of the secrets folder;
the service makes a new key within seconds and enrols it under the same label, so the machine keeps its id (`crewhub service status` names the file on its
`keys:` line until then). The folders-only key of a deploy host: a new key and a new enrolment under the same label (above).

## The doctor (CL-43 O3b)

**Every machine (CL-263):** `crewhub doctor --report` (`clients/crewhub.py`) sends the same checks as a v1 report. It reads ONE `host-<label>.key` and `host.id` from the secrets folder (made and enrolled by the crewhub service, `crewhub service install`; or by `crewhub-hosts enroll`), writes a counter `host-seq` beside them, and PUTs with the host key. Plain `crewhub doctor` (and `--json`) sends nothing and reads no host key. It also asks `GET /api/hosts/<id>/folders` and, when the API answers, sends a v2 report: each asked folder checked with the same rule as `check_folder` below (ported side by side, `clients/crewhub.py`), with ONE approved root, the user's home resolved once as a real path (no `host.toml`, no list; compared by path parts, case-sensitively: a differently-cased path is `outside_roots`). A `host.toml` of the old program is not looked at (CL-768). It is refused where a host key lies beside no `host.id` (the key was not made for this command; judged from the folder listing, before any key is opened), with `--kind`, and with none or two host keys. The rest of this section is the old program of the installs made with the old installer, retired by CL-672 step 2 (see below).

`crewhub-loops doctor` (in `clients/crewhub_host.py`) reads what is installed on the machine and reports it as the v1 report above, or (CL-43 O7) as a v2 report with the check of the project folders. **Retired with the container install (CL-672 step 2):** it now answers one sentence and exit 6 (`docs/install.md`); the description below is of the road as it was.

| Command | Does |
|---|---|
| `doctor` | probes, prints one line per tool, sends the report to this machine's own API (`PUT /api/hosts/{id}/report`) |
| `doctor --json` | probes and prints the EXACT body a PUT would send (one line, byte for byte, with the counter it would use); **sends nothing**: no credential read, no counter written, no `host.toml` touched, no network. It is a v1 body: it asks the server for no folders (use `folders check` for those) |
| `folders check [--json]` | asks this machine's API which folders it is to check (`GET /api/hosts/{id}/folders`), checks each HERE and prints the result; **sends nothing** (exit 0 all fine, 1 a folder has a problem, 4 no list from the server) |
| `doctor --resolve` | asks the login shell once per tool and remembers the absolute paths in `XC/host.toml` `[tools]`; sends nothing |
| `doctor --rotate-key` | makes a NEW report key for this machine and enrols it (CL-105, below); changes the install, so it takes the install lock; cannot be combined with `--json` or `--resolve` (exit 2) |


**Rotating the key (CL-105).** The admin revokes the old key FIRST (Settings > Tools): the server refuses a new key under the label while a live one exists, so this is the recovery rule of O3a, not a choice of the CLI. The CLI never revokes (a host key may not). From then on the host's reports are refused (403) and Tools shows it stale after an hour; **reports pause until the new key is enrolled**, which is harmless: the key only carries the doctor's report. Then, on the machine:

    crewhub-loops doctor --rotate-key

It makes `chh_…` as `XC/secrets/.host.key.rotating` (0400, exclusive, no link followed), enrols its sha256 digest through the install's own `crewhub-hosts enroll --label LABEL --local --digest-stdin` (the digest is the child's stdin; the key is never in an argument, the environment, a log or the output), and only after the enrolment succeeded renames it over `host.key` (atomic). Then it sends one report with the new key (exit 0 when the server accepted it; exit 4 when the key is in place but no report went through yet). **A run that stops is resumed by running the same command again**: the leftover `.host.key.rotating` is reused (enrolment is idempotent for the same digest). If the server does not enrol it (the old key is still live: exit 1 of the enrol command, which docker and the drain rule also use), `host.key` is unchanged, the new key is KEPT (enrolling the same digest again is idempotent, so a key that did get enrolled is never orphaned) and the exit code is 4: revoke the old key, run the command again. A leftover that is ours but half written (not of the shape of a key) is replaced. **Stopped after the rename:** once the digest is enrolled the CLI writes `XC/secrets/.host.key.rotated` (the digest, 0400) BEFORE the rename and removes it when a report with the new key was accepted, so a rerun finds the new key installed, makes no second key (the server would refuse it: the new key is live), enrols nothing and only reports. If that report is refused (401/403: the installed key was revoked since) the marker is dropped and a fresh rotation starts. A pending key that is resumed is flushed (file and directory) before its digest is sent. A `host.key` or `.rotating` that is a link, has more than one link, is not 0400 or not this user's, or a `secrets` directory that is not 0700, is refused before the server is asked. A machine whose `host.key` is gone can rotate too. The old file is replaced, not wiped: a copy of it (a backup) is dead because the server revoked it. Not covered, by design: root, other processes of this user (they can read the key anyway).

**Folders (O7).** A `doctor` run first asks for the folders (`GET /api/hosts/{id}/folders`, the same credential, loopback only) and checks each on this machine,
then sends a **v2** report with `folders`. When the server gives no list (an older server: `404`; no answer; anything not well formed; a line
the doctor does not understand is skipped) it sends **v1** as before. The check (`check_folder`) is, in this order: the path is the API's folder syntax and
lies below an **approved root** (`outside_roots`, decided before any file system call, so the answer never tells what exists elsewhere); then each component
is opened from `/` without following a link: `missing`, `symlink` (a link at any component), `not_directory`, `unreadable`; then the folder is owned by the user
running the doctor (`not_owned`) and can be read and searched (`unreadable`). Nothing is created or changed.

**Approved roots** are set by hand on the machine, in `XC/host.toml`; no API, key or report changes them:

```toml
[folders]
approved_roots = ["/home/ann/Work", "/srv/projects"]   # CHL_APPROVED_ROOTS in the plan; each an absolute, normalised path, at most 16
```

Without the file, or without the key, the root is the user's home. ANYTHING invalid is **no root at all** (every folder is then `outside_roots`, in the doctor and in agentctl alike): a file that cannot be read or parsed, `folders` that is not a table, a value that is not a list of at most 16 valid paths (a relative one, a trailing slash, a string, a table). A typo never widens what is allowed. `doctor --resolve` keeps a list of strings as it is and **refuses** (exit 6, nothing written) when the file or the setting is something it cannot write back unchanged.

**Probes** (argv lists run by the one process starter of the CLI, never a shell except the login-shell lookup): `herdr --version` and
`herdr session list --json` (name and running only); `claude --version` and `claude auth status --json` (`loggedIn` and `authMethod`
only: the account's own fields are never read into a variable); `codex --version` and `codex login status` (the text decides);
`opencode --version` and `opencode auth list` (provider names and the count); Docker's client version; Tailscale's version and whether
`serve` is on. Each: 10 s, output bounded to 64 KiB **while it is read** (then the process is stopped), ANSI stripped, the value taken from
the line that matches its pattern (a warning line before the version changes nothing). Raw output is never stored, logged or sent;
credential files are never opened; nothing signs in and no prompt is sent. `codex doctor --json` is not called in v1.

**The report is validated, fail closed.** Every string in it comes from an allowlist or a pattern (the fixed tool names, the enums, versions, regex-checked names and words) and the key set is exact; anything else is refused (exit 5) before it is printed or sent. That is why `--json` prints the body as it is (it is not passed through the redactor, which would blank a legitimate `api_key`); every other line the CLI prints (errors, notices, the table) is redacted as before.

**The label** in the report is held to the standard of a name: `^[a-z0-9][a-z0-9.-]{0,62}$` and no secret word; a label that fails (`password=x`, an upper-case or spaced one) is reported as `local`, and a report that carries one is refused by the validation.

**States.** `installed` is `true`, `false`, or `null` when the lookup itself failed (never "not installed"); `auth` is `configured` (credentials
present, **not** proof the provider accepts them), `not_authenticated`, `missing` (not installed) or `unknown`; `errorCode` is `timeout`,
`unparsable`, `too_large`, `exit_N` or `unresolved`. The text or JSON decides, not the exit code alone.

**Where a tool is (mise).** A user unit does not see the login shell's search path, so a tool installed with mise would look missing. A run
uses the path stored by `--resolve` while it still works, else the search path of the process, else it asks the login shell
(`$SHELL -lc 'command -v NAME'`, with only HOME, USER, SHELL and LANG in its environment; `$SHELL` must be an absolute path to bash, zsh, fish
or sh; NAME comes from a fixed list in the code, never from input). Only the login shell saying there is no such command (`command -v` ending with exit 1 and exactly zero bytes of output: whitespace is not zero) makes a tool
`missing`; a shell that fails, times out or answers with something that is no path makes it `unknown` with `unresolved`. The directories of
the tools found, and of mise (a shim runs `mise`), go in front of the search path of each probe.

**Sending.** `seq` is `max(stored + 1, unix milliseconds)` in `XS/doctor.seq`, written before the PUT (a crash after sending never reuses
one; a lost file cannot lock the host out). The credential is read from `XC/secrets/host.key` (opened without following a link, a regular
file of this user with mode 0400, of the right shape; never printed) and is sent to **127.0.0.1 only**. The host id is the installer's (`[host]`
in `host.toml`); a machine without one, or without a credential, is a prerequisite (exit 3): the doctor never makes a credential or enrols.
`204` is sent; `429` (one report in five seconds) and `409` (a newer one is stored) are quiet; `401`/`403` is refused (exit 6, the credential may
be revoked); no answer or a server error is exit 4 (the timer is the retry). One doctor at a time (`XS/doctor.lock`).

**The timer: removed (CL-728).** `infra/user/crewhub-doctor.{service,timer}` (every 15 minutes) were placed by the container install, which is retired (CL-672); no step places them and `crewhub-loops doctor` now only prints the retired sentence (exit 6).

## Gate-slot sync (CL-118; deploy mode CL-156)

The owner can set gate slots and light-check slots independently under Settings → Agents. Each value is 1 to 9 or
unset. `crewhub-loops gate-sync --deploy --socket PATH --key-file PATH` reads both settings over the local API's
Unix socket. It needs no install manifest or `host.toml`. Plain `gate-sync` retired with the container install
(CL-672) and exits 6. Use only one sync timer per host.

The bundled seed omits `gate-sync`. To create the probe, add
`- { name: gate-sync, session: default, role: probe }` to the `agents` list in your seed folder's
`agents.yaml` (`CHL_CONFIG_DIR`). For an existing database, run `crewhub-seed --import-missing` with that
folder configured. Then register the dedicated agent key with `crewhub-agents register gate-sync --digest-stdin`,
passing its SHA-256 digest on standard input. The API restricts the agent by name to
`GET /api/features/global/gate_slots` and `GET /api/features/global/light_slots`. Other requests return 403.
If either response has the wrong feature name, shape or value, sync exits 4 without writing either target.

Each configured value replaces the manual target on the next sync. Clearing a setting leaves that pool untouched.
Sync reports what it applies and writes one digit and a newline to `gate-slots/target` or `light-slots/target`
under `CHL_GATE_STATE_ROOT`. If unset, the gate uses `~/.local/state/<instance>`. Set `CHL_INSTANCE` to the
installation name, which defaults to `crewhub`. If your installation already keeps its gate and export
state in another folder under `~/.local/state`, set `CHL_INSTANCE` to that folder's name in both services
before upgrading. No files move automatically. The export watch uses the `verify-export-watch` subdirectory
unless given `--state-dir`.

The minimum targets are two gate slots and one
light-check slot. The load guard controls the actual `slots` count, reducing it under load and restoring it
towards the target as capacity allows.

**Paths for both deploy commands.** Supply absolute paths without `..` for the socket and key file. The socket
must belong to the current user or root. For a socket under the user's home, the path from the home directory
down must belong to that user and be protected against writes by others. Outside the home, the user namespace
exception for socket directories applies only to the standard runtime directory.

Keep each key in a private directory under the user's home, for example `~/.config/crewhub-loops/secrets/`
(mode `0700`). Pass only the file path to the command. The key must be a regular file owned by the user, mode
`0400`, with one hard link and only the key plus an optional line ending. No path component may be a symlink
or writable by others. The sandboxed user units refuse unsafe key paths and keys outside the home (exit 6).

## The folder check of a deploy host (CL-183)

Folder checks are for display only. Lane creation can proceed even when the folder is still shown as
`unchecked`. A service install enrols the local host automatically and keeps
`host.id` and `host-<label>.key` in `~/.config/crewhub-loops/secrets/`.

For a container deployment without a doctor, the operator generates a separate **host key** and enrols its
SHA-256 digest as the local host with the exact label `deploy-folders` (see [The key](#the-key)). Keep the
key on the host and use the returned `hs_…` identifier for `--host-id`. An agent key cannot be used here.

`crewhub-loops folders report --deploy --socket PATH --key-file PATH --host-id ID` reads
`GET /api/hosts/<id>/folders` over the local Unix socket. It checks approved roots before accessing the
filesystem and walks each path without following links. Without `host.toml`, only the user's home is approved.
The command prints the results and sends a v2 report. A successful submission exits 0 even if a folder has a
problem. Add `--dry-run` or use `folders check --deploy` with the same connection arguments to print the
checks without submitting a report. Both exit 1 if any folder has a problem.

The API restricts the `deploy-folders` host to its own folder list and reports. It returns 403 for settings,
lead-start and task routes, and for reports other than v2 folder reports with empty or null tool, herdr,
Docker, Tailscale and executor data. It stores results only for an active project's current folder at a
revision the project has reached. The owner can revoke the key in Settings → Tools.

The deploy timer checks every minute, so a changed folder can take about a minute to verify. Run the report
directly for an immediate check. Do not run this timer alongside a doctor timer.
