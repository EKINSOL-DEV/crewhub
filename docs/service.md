# The crewhub service (Linux and WSL with systemd, and macOS with launchd)

For a source installation with a macOS LaunchAgent, see the
[macOS source service guide](install-macos-service.md). The signed-release
service described below is a separate installation with additional agent jobs.

This guide covers running crewhub as a user service. It serves the API and built web app on `127.0.0.1` and manages a local database.
Linux and WSL use systemd user units. macOS uses launchd.

A service install requires a signed release archive. Verify and extract it before running `crewhub service install`.
This guide does not cover how releases are made. To run a checkout locally, see [Build from source](build-from-source.md).

## Commands

```
crewhub service install [--release-dir DIR] [--port N] [--uploads-backup on|off]   # from the verified, extracted signed archive
crewhub service start | stop | restart | status | logs [-f]
crewhub service setup-code                              # a new one-time setup code for the browser's first-run page (on a terminal only)
crewhub service backup [--uploads-backup on|off|once]                               # make the daily backup now; the uploaded files too: every day (on), or only now (once)
crewhub service backup --list-names                                              # list the uploads file names a backup refuses (own terminal only, escaped)
crewhub service update crewhub-loops-<tag>.tar.gz      # to a newer release, from a SIGNED tarball (SHA256SUMS and SHA256SUMS.minisig beside it)
crewhub service update crewhub-loops-<tag>.tar.gz --leave-out PLUGIN   # go on without a plugin that is not in the new release
crewhub service update                                  # (no argument) finish an update that was interrupted
crewhub service restore <snapshot folder | crewhub-backup-*.tar | uploads-*.tar>   # put a backup back; what it replaces is moved aside
crewhub service uninstall [--purge-data]               # a dry run unless you are at a terminal and type the install id; see "Uninstall and purge"
crewhub service purge-my-data [--all]                 # list your data (uploads, backups, adopt.log, the database) with sizes; at a terminal, delete it; see "Purge my data"
crewhub migrate --adopt                                                             # the owner marks an existing state folder (explicit, logged)
crewhub service owner <id>                              # name the FIRST owner of an install that has none (see "An install with no owner")
```

On macOS, `stop` waits for the old LaunchAgents and database owner to exit.
When the system returns no socket list, `start` and `restart` can take about a minute while macOS releases old connections.
CrewHub checks both ports and refuses to share them with an existing listener.
A failed start leaves the installation in place. Check `~/.local/bin/crewhub service status` and
`~/.local/bin/crewhub service logs` before retrying.

`status` shows what runs, the release and install id, the ports (main 8420, sharing 8421), the data folder, who owns the database, the last backup and its age,
and `uploads: no daily copy` when the uploads copy is off, with the newest copy of the uploaded files and the commands that make one. It exits 1 and prints `RED:` lines when something is wrong.
It also has one `team probe:` line (CL-736) after the two watch jobs. The line never guesses: `ran well, last run at <time>` needs a successful run with a real time (a Mac has no run time and says the last exit and the number of runs),
`never ran yet` needs the manager to report no run (an empty or `n/a` time on Linux; a loaded agent with 0 runs on a Mac), `FAILED at <time>, exit 1 (it could not read herdr or the API refused: run crewhub service logs)` needs a failed run
that the manager reported with its exit status (exit 2: its configuration is bad), and `running now` a run in progress. Anything else is `unknown (<a short reason>)`: the manager did not answer or raised an error, a field was missing or not
recognised (an absent time property is not an empty one; a Mac agent whose state launchd did not print is not "not running"), or the time was not a time. A Mac agent that is not loaded says `not loaded`. `NOT INSTALLED` is an install made before the probe existed (`crewhub service update` rewrites the unit files an install has and does not place a
missing one). The line is never a `RED:` line and never changes the exit code, also when reading it fails: one run fails at every restart of the API. If the Team page stays empty, read that line, then `crewhub service logs`
(on a Mac the probe's log file is included once it exists).
When the service's key task finds a key file the jobs need (the host key, `builder`, `postman`, `team-probe`) that this install's database does not know, it writes the file NAMES (never a key) to
`run/keys-attention` and removes that file as soon as the jobs have their keys (CL-762). `status` then prints one line, `keys: ATTENTION: <names> in <the secrets folder> are not known to this install's database, so the host watch and
the postman do not start. ...`. Keys left by an earlier install whose data was purged (`uninstall --purge-data`, then a new install): move those files out of the secrets folder, and the service makes new
ones within seconds. After a restore: stop and ask first (see "After a restore into a NEW service install" below). Since the second half of CL-762 the line comes with
`RED: the host watch and the postman wait for their keys (see the keys: line)`, and `status` exits 1: the two jobs never start until a person acts.

**An install with no owner (CL-491).** An install whose setup was closed by `system` (a database that had a person before the browser setup:
an adopted or restored older database, or an account made by a command) and whose owner id names no enabled admin has NO owner: restarting,
renaming and confirming agents are off. It says so in one line at every start, and `status` prints one `owner: NONE` line, red (`status` then
exits 1). `crewhub service owner <id>` names the first owner, ONCE:
- run it on the install's own computer, as the person who owns its data folder, at a terminal, with the service STOPPED (`crewhub service stop`);
- `<id>` must be an existing, enabled admin, who types their password at the prompt (three tries at most); one sentence answers every failed proof;
- it writes one entry in the database and one row in the audit log, then says to start the service again.

**Release 1 (CL-752): the built-in owner id names no one.** An install whose owner came only from the built-in owner id (a database adopted,
restored or made by a command, where nobody named an owner) has NO owner after this update: restarting, renaming and confirming agents are off,
and `crewhub service status` says `owner: NONE`. Name the owner once on that computer with `crewhub service owner <id>` (the id of an enabled
admin, who types their password), then start the service again. An install that named a user with the exact id `owner-unset` as its owner
does not exist as far as we can count; if one did, it becomes "no owner" after this update, said loudly at the start and by `status`.

When no enabled admin has a password, it says how to set one first (`CHL_STATE_DIR=<data folder>/state CHL_CONFIG_DIR=<release>/config/generic
<release>/.venv/bin/crewhub-users set-password <id>`, where `<release>` is `~/.local/share/crewhub-loops/current`; the command prints the exact line). When the owner named this way is later disabled or demoted, the install has no owner again, and this command does not name
another: enable that person again with the same host command (`... crewhub-users enable <id>`, or `... set-role <id> admin`), with the service
stopped. The web cannot do that for an owner.

**What its password proof is, and is not:** the password proof of this command protects against an HONEST MISTAKE
(naming someone else, the only user becoming the owner by itself); it is NOT a boundary against whoever owns the data folder, because the host
tool `crewhub-users` sets roles without a password.

The daily backup (02:30, `crewhub-backup.timer`) writes `~/.local/state/crewhub-loops/backup/state-<date>-<time>-daily/` with `crewhub.db` and a `SHA256SUMS`,
the same shape as the manual snapshots of the production machine, and keeps the newest 7 of this database. With `--uploads-backup on` it also writes
`uploads-<date>-<time>.tar` (`--uploads-backup once`: only this time; not when the uploads folder is unchanged; never below twice the space; the newest 3 of this database kept).
**Copies of another database stay.** Every copy says when its database was made. When crewhub runs with a database that was made anew, the newest two backups of each other database stay (older ones go one by one, as new backups come), and the
newest two uploads files that were made beside it. `status` and the log say from the first night how many there are and how much room they take. Is your work gone? Then put the backup that is named there back.
Did you begin anew yourself? Then remove them when you no longer need them: crewhub does not do that. A backup that cannot be read is never removed. When your uploads folder is suddenly less than half as big,
the newest uploads file from before that stays too. Of each other database, the newest uploads file that misses the fewest files also stays, and when files are missing, so does the newest one with the most files, also when that makes more than two. Crewhub writes down how many files are missing when it makes such a file. For one made by an earlier version it does not know that, and a damaged one does not count.
Old daily backups and uploads files are removed only while crewhub answers. While it is stopped, or while an update or a restore runs, nothing is removed; `crewhub service status`
then says how many more than usual are kept, and the nightly backups after a start clean up step by step, at most two a night.
If crewhub is always off at 02:30, old backups are never removed at night. When `status` names more than usual, make a backup by hand while crewhub runs, `crewhub service backup`: each one removes up to two old ones.
If another backup is running at that moment, that command says that it made none and ends with exit 1. A new copy that is the same as the last one is not kept: `status` then
shows the older date and says that nothing has changed since. During an update or a restore the nightly backup waits, at most one hour; after that it fails and `status` is red.
A half folder, left by a power cut, does not count as a backup. crewhub does not remove a folder without its checksum file: `status` and the log say how many there are, where, and
how much room they take. When the clock of the computer went back, the backup just made is still kept, and `status` says it.
**A copy of the uploaded files is whole, or it is not made.** The uploads folder itself may be a link to another disk; a link inside it is not followed. When a folder cannot be read or is behind a link, or a file is removed during the backup, the copy of the database stays and `status` is red:
it says which folder it is and what to do. Such a folder is found before anything old is removed. An update makes the same copy first: it then does not start, and crewhub goes on with the version you had. The last copy of the uploads is made again when it cannot be read to its end or has no `.sha256`.
**Files that are gone.** `status` counts the uploaded files that crewhub knows and that are not there any more, and names the older uploads file that stays because it still holds them (of each file the newest one). Are none of the files there, or are 10 or more
missing since the last good copy, then the backup is red and an update does not start: the disk is perhaps not connected. Are they gone for good? Then run `crewhub service backup --uploads-backup once` at a terminal and type `FILES ARE GONE`.
From then on those are counted too, and the backup and the update go on. This removes nothing.
A start that has to change an older database, for instance after you put back an old backup on a new computer, does not wait for this: it copies the whole database first, says how many uploaded files are not in that copy, and starts.
The file that an update makes (`crewhub-backup-<version>-<time>.tar`) is never removed.
A backup now refuses to run when the uploads folder holds a file name that a restore could not put back (a path is accepted only when it is relative, no part of it is exactly `..`, and every part is made of the letters a-z and A-Z, the digits 0-9, spaces and `. _ @ + = , ~ -` and nothing else); the message says how many and how to list such names: `crewhub service backup --list-names`, on your own terminal (the names are never written to a log or the status file).

## macOS (launchd), CL-536 slice 7

On a Mac the same commands run the same service under **launchd**: `crewhub service install|start|stop|restart|status|logs|update|restore|backup|uninstall`, from an extracted, verified release, as your own user (no root, no sudo, no Docker anywhere on this road).
The launcher, the run profile, the folders (`~/.local/share/crewhub-loops`, `~/.config/crewhub-loops`, `~/.local/state/crewhub-loops`), the ports (8420/8421) and the database interlock are exactly the Linux ones. What differs:

- **Six launch agents** live in `~/Library/LaunchAgents`. The installer fills in absolute paths from `infra/service/launchd/`.
  The server (`dev.crewhub.service`) serves the API and web app. Three more jobs watch the host, postman and lane
  (`dev.crewhub.host-watch`, `dev.crewhub.postman-watch` and `dev.crewhub.lane-watch`).
  `dev.crewhub.team-probe` runs every 30 seconds. `dev.crewhub.backup` runs daily at 02:30.
  A backup missed during sleep runs on wake. A backup missed while powered off waits for the next scheduled run.
  Each managed plist carries the marker `crewhub-service:`. The installer leaves unmarked files alone.
- **launchctl, not systemctl.** `install` and `start` do `launchctl bootstrap gui/<uid> <plist>` (or `kickstart` for an agent that is loaded), `stop` and `uninstall` do `launchctl bootout gui/<uid>/<label>`, `status` reads `launchctl print`. It needs a login session of the desktop (a launch agent has none without it): over plain SSH the install refuses with that sentence.
  There is no lingering on a Mac: the agents run from your login on. `KeepAlive` with a 30 s throttle restarts a crash; launchd cannot tell a refusal (exit 2 or 6) from a crash, so such a refusal is tried again every 30 s and `crewhub service status` says why. `stop` lasts until your next login (the plists stay).
- **Logs** go to `~/.local/state/crewhub-loops/logs/<label>.log` (a 0700 folder). The server's output passes the launcher's scrubber; the three jobs run behind the same scrubber (`service_jobs.py scrub-run`, the active release's own), and a job whose scrubber cannot be loaded is not run.
- **Only its own agents are touched.** Before `kickstart` or `bootout` of a LOADED agent, the plist path `launchctl print` reports must be exactly this install's own marked plist under this HOME; otherwise the command refuses with one sentence and starts or stops nothing (another HOME's lab run with the same suffix, or somebody's agent of the same name). `crewhub service logs [-f]` tails them.
- **A lab run** sets `CREWHUB_LAB_SUFFIX=<word>` (letters, digits, dots and single dashes, never `--`; read on a Mac only; in every command of that run, with the lab's own throwaway `HOME`): every label and plist file becomes `dev.crewhub.<job>.<word>`, so a lab run never touches the real agents. The suffix is recorded in the manifest.
- **Uninstall and purge** are the Linux ones (below), on these paths: the plan names the six plists, `bootout` stops only the agents this install wrote, and `~/Library/LaunchAgents` itself is never removed.
- **Before installing on macOS**, make sure `minisign` is available. You can install it with `brew install minisign`. The installer uses the built-in `shasum` to verify checksums.
- **After a restart**, jobs that run before the API is ready can briefly show a failed probe.
  Check the status again after the next 30-second interval. If shutdown timed out, check the status
  and run `~/.local/bin/crewhub service start` once the previous process has exited.

**The machine's host key and the host watch (macOS).** The service makes the machine's key itself, a few seconds after it first starts, as `host-<label>.key` in `~/.config/crewhub-loops/secrets`; the label is the host name made plain (lower case, letters, digits and `-`: `EXAMPLEMAC-1.local` is `examplemac-1`), and the host watch reads the one `host-<label>.key` that is there (it derives no name of its own). In v2026.12.16.1 and earlier, launchd can start a watcher before the key exists. If that happens, check `crewhub service status` after the next 30-second retry.

**Watcher startup on macOS after v2026.12.16.1.** The three watchers wait up to 95 seconds for the local API and its service keys. The lane watcher also waits until its own key file is there (owner-only, mode 0400), no pending-registration marker is left, and the running service knows that key: right before the start, the launcher reads the lane state once with it from the local API, and does not start the watcher on a key the service refuses (401: unknown, revoked or replaced). A refused key is tried again after 2, 4, 8, 16 and 32 seconds, never more often: the service paces invalid keys in one limit for every caller (a valid key is never refused by it). The check does not prove that the key is lane-watch's own: another agent's valid key in that file starts the watcher, whose first report is then refused, and it stops with exit 3. On restart it gives the previous process up to five seconds to release the exclusive spool lock. Only the three installed watcher commands wait; a watcher you start by hand starts at once. If a wait times out, check `crewhub service status` and the watcher log for the missing prerequisite.

**The nightly backup (macOS).** The check of a daily folder wants exactly `crewhub.db` and `SHA256SUMS`. On macOS only, a `.DS_Store` or a `._<name>` file (what macOS adds) is ignored; any other extra or missing file fails the run, and the failure line now names it (`extra: ...`, `missing: ...`).

## The first run (Linux and WSL)

`crewhub service install` ends by printing the address and the **one-time setup code** on your terminal:

```
open http://127.0.0.1:8420 in a browser and type this setup code there (valid for ten minutes, single use):
    chs_...
```

1. **The code is shown on a terminal only.** It is asked of the running service over its own unix socket (`~/.local/state/crewhub-loops/run/api.sock`, in a
   folder only you can enter) and written to your screen: never to a file, a pipe or a log. If you run the install in a script, or with the output redirected, the
   code is not even asked for; run `crewhub service setup-code` in a terminal for a new one. Every start of the service drops a code that was shown before.
2. **In the browser:** `/setup` takes the code and makes **your** account (that account is the owner). Choose **Continue setup** on the dashboard. The wizard covers the computer,
   your assistant, optional Tailscale sharing, a first project, the tutorial and Inbox. Open **Settings → Setup** to return to a skipped step.
   Run the doctor command shown in the wizard to report available tools and check project folders.
   If another program owns `~/.local/bin/crewhub`, leave it in place. Copy the full line shown by the wizard.
   It uses the installed Python and connects to this service's socket. Sending the report skips the check
   of the `crewhub` command on PATH. Agent setup checks that command separately.
   For an empty project, select an existing folder or create the suggested folder before checking it again.
   You can use the board and tutorial before setting up agents. Until herdr is installed, background jobs that depend on it can show as failed.
   The desktop app can also open a shorter guided flow by passing its code directly.
3. **The keys make themselves, and the jobs wait for them.** The service itself (not the browser, not a second program) makes the key files it and its three jobs need in
   `~/.config/crewhub-loops/secrets/` within seconds: this machine's host key, the keys of `builder`, `postman` and `team-probe`, and, once you have an account and
   the crewhub lead exists, the lead's own key and its admin key. They are written with mode 0400, never replaced and never printed. The launcher and the service both drop `run/keys-ready` when a run starts, so a file of an earlier run never admits a job; the service writes it when the machine's and the agents' keys exist; the host watch and the postman wait for that file (at most 90 s per start) and, if a key is still missing or not yet accepted, they exit and systemd starts them again with a growing pause (up to 5 minutes, no start limit): a missing key is a retry, never a permanent stop. A key file without a
   registration is reported as `attention` in the service's log and left alone: look at it before you remove it.
4. **What you do yourself** (the page lists each as a checklist with the exact line to copy): install **herdr** and start a session, install **Claude Code** or
   Codex and **sign in with your own terminal**. Nothing logs in for you. The folder-trust question of Claude Code is answered by you in your own terminal: the
   page shows the one line to copy (`cd ~/crewhub-assistant && claude`) because there is no button for it on Linux and WSL.
5. **The assistant** is started by the page's button: the service runs one fixed program, the active release's own `crewhub setup`, with an environment built from
   scratch (your home, a fixed `PATH`, the service's socket, the folder of the keys, the lead's name and its herdr session): it presents the lead's admin key, not
   your browser's session.

### What the web page can do on a service, and from where

The routes of the desktop app that make sense on a service are kept, each with its own check; the rest is absent. A request that arrives on the **sharing** port is
told apart by the port it came in on, never by its `Host` header.

| Route | On a service | From the sharing port |
|---|---|---|
| `GET /api/desktop/jobs` | the three jobs' state in fixed words (the launcher refreshes `run/jobs-status.json` from systemd every 10 s) | yes (read only) |
| `GET /api/desktop/command`, `POST .../command/replace` | the `crewhub` command in `~/.local/bin`; the owner may replace a **dead** wrapper | no (404) |
| `GET /api/desktop/assistant`, `POST .../assistant/setup` | the assistant's start (above) | no (404) |
| `GET/POST /api/desktop/trust-terminal`, `.../claude-install[/retry]` | **macOS only**; on Linux and WSL they answer 404 `not_supported` | no (404) |
| `POST /api/desktop/lead/plan`, `/lead` | the first project lead from the page | no (404) |
| `GET/PUT /api/desktop/sharing` | the one `*.ts.net` name; switching it on first meets the ports guard (409 with the reason) | no (404) |
| `/api/desktop/proof`, any other `/api/desktop/*` | not on a service (404) | no (404) |

The `crewhub` command (`~/.local/bin/crewhub`) points the CLI at this install's own socket, `~/.local/state/crewhub-loops/run/api.sock`, unless `CREWHUB_SOCKET` is already set (CL-536); `crewhub service update` gives an install made earlier the new command. The same command names this install's keys folder, `~/.config/crewhub-loops/secrets`, in `CREWHUB_SECRETS_DIR` (unless you set it). Until that update an older command reads as `foreign` in `GET /api/desktop/command`.

Every route that is not read-only needs your signed-in **owner** session and an `Origin`; an agent key, an admin key and a terminal login are never accepted.

### Sharing to your other devices (Tailscale Serve)

Run `tailscale serve` yourself and point it at the **sharing port only** (`8421` when the service is on `8420`, always the main port + 1), never at the main port.
Then paste your machine's `<machine>.<tailnet>.ts.net` name on the page. The sharing port is open only while that name is stored and your account exists. After a
change of the port or of the name, `crewhub service restart` is the restart step; there is no Docker command.

### When many agents are busy: how often delivery looks

A message is never typed over a full input field or an open question. The delivery service then looks at that agent again after 5 minutes, one look for all that
waits for it, for as long as it takes. One run takes five messages, so with a postman lane the service wakes it again while there is something left to look at.
Measured on a test host with stand-ins for the terminals and the clock, one hour with nobody free among the busy ones:

| Agents busy at the same time | Wake-ups of the postman in that hour | A free agent behind them has its message within |
|---|---|---|
| 12 | 14 | 2 minutes |
| 22 | 16 | 4 minutes |
| 45 | 20 | 9 minutes |

A field that comes free among twelve busy ones has its message within 15 minutes. Looking costs a message nothing: it is not given up sooner. A postman that does
nothing gets one wake-up for the same messages, and what waits longer than 30 minutes stands above every page for an admin.

## Windows through WSL (CL-536 slice 8)

Windows runs the service inside **WSL with systemd** and nothing native. `crewhub service install` checks BOTH that `/etc/wsl.conf` has `[boot]` with `systemd=true` and that a systemd
user manager answers (`systemctl --user show-environment`). If either is missing it refuses with one sentence, `this WSL has no systemd: enable it in /etc/wsl.conf, then run wsl --shutdown`,
and installs nothing. With both, everything above applies unchanged (API, jobs, backup, restarts, lingering).

**Keeping the distro up.** A WSL distro stops when nothing uses it. The install therefore writes `~/.config/crewhub-loops/wsl-keepalive.xml` (UTF-16, the distro's name filled in, from
`infra/windows/crewhub-wsl-keepalive.xml`) and PRINTS the Windows commands for you to run; the install inside WSL never runs a Windows command itself:

```
schtasks /Create /TN "crewhub-wsl-keepalive" /XML "\\wsl.localhost\<distro>\home\<you>\.config\crewhub-loops\wsl-keepalive.xml"
schtasks /Run /TN "crewhub-wsl-keepalive"
```

The task runs `wsl.exe -d <distro> --exec /usr/bin/sleep infinity` from your Windows logon and starts it again if it ends. **Nothing starts before you log on to Windows.**
Stop it with `schtasks /End /TN "crewhub-wsl-keepalive"`, then `wsl --terminate <distro>`; remove it with `schtasks /Delete /TN "crewhub-wsl-keepalive" /F`.
`crewhub service status` on WSL adds one line, `WSL keep-alive: seen | not seen | unknown` (read-only, best effort; it never turns the status red).

**Lingering stays on.** The idle process is started with `--exec`, which opens no login session, so without `loginctl enable-linger` the systemd user manager (and the service)
would stop with the last terminal. Lingering is harmless on WSL, and the install turns it on as on Linux. UNPROVEN until the lab run: whether the distro and the jobs survive a closed
terminal for 15 minutes on a real Windows machine.

## Updating, and what happens if it is interrupted

`crewhub service update crewhub-loops-v2.tar.gz` requires a signed release archive with `SHA256SUMS` and `SHA256SUMS.minisig` beside it.
The command accepts an archive file only. It copies all three files into a private folder, verifies `SHA256SUMS` with `minisign` against the **key pinned at install**,
checks the tarball's digest against the signed list, runs the release member check (no links, no unexpected
top-level names, the required members, the size limits) and extracts it itself into a new folder beside the old release. Then, in this order: it **stops** the service (both ports
must refuse connections), takes the owner lock, makes a **verified backup** of the database and the uploads and makes it durable (no verified backup: nothing changed and the old
release starts again), migrates the database with the new release in the launcher's candidate mode (it never listens; the migrated database must pass SQLite's integrity check and
have the new schema), flips the one pointer `~/.local/share/crewhub-loops/current` by an atomic rename and an fsync of its folder, installs the new release's changed support files (the launcher and its siblings in `~/.local/share/crewhub-loops/bin`, and our unit files; each replaced durably, only where it differs, systemd told to re-read, always, before any unit starts; a failed re-read is red and starts nothing) and starts the new release. The recovery of a cut update fsyncs every support file it finds already in place. A release whose support files are missing or whose unit files are not in the expected form is refused before anything is stopped. Every phase is a line in
`~/.local/state/crewhub-loops/update/journal`, and while the update runs `update/IN-PROGRESS` makes every ordinary start refuse (it names `crewhub service update` as the way out).
Every change the update makes is fsynced together with its folder (the freshly built release too: its environment and proof files), so a power cut cannot lose a step that was already taken. Relative paths on the command line are taken from the current folder. A backup that fails puts the old release back and changes nothing.

**The assistant's setup on a Mac (CL-536).** `Start my assistant` runs the release's own `crewhub setup` with an environment built from scratch; on macOS ONLY it also carries `USER` and `LOGNAME` (from the password database, for the service's own user), the service's own `TMPDIR` (launchd gives a user agent its own) and `/opt/homebrew/bin` after the system folders, so the agent software finds its login (Claude Code keeps it in the Keychain) as in your own shell; no shell rc file is read, and Linux and WSL are unchanged. The answer of the run is shown on the page (`What happened`: the step, and `The last start ended with "<word>": <sentence>`) and written to the service log as `assistant setup: finished, answer <word>: <sentence>`.

**On macOS**, launchd can still be removing an agent after its process exits. The updater waits up to 30 seconds for the service and its three watchers to unload,
the launcher to exit and the database lock to be free. It checks that launchd has loaded the agents again after starting them. The scheduled backup and team probe stay loaded.
If the updater pauses during shutdown, check `crewhub service status` and run `crewhub service update` without arguments to recover.

When upgrading from v2026.12.15.1 with an existing database, the incoming release also waits for the four agents to unload before migrating.
The older updater skips that step if the database has never been created. In that case run `crewhub service stop` before updating.
If a watcher is missing after an older updater reported success, run `crewhub service restart` and check `crewhub service status` again.

**What the update checks.** The updater waits for shutdown before checking that the ports are free. On Linux it waits up to 30 seconds for the systemd service to be inactive and its main process to exit. A port that is still held after that is named in the sentence (pid and program: `lsof` on a Mac, `ss` on Linux), the old release is restored and nothing else changes. Wherever the update, its recovery or `crewhub service restore` says a release runs, a health request to `127.0.0.1:<port>/api/health` has named that release (polled for up to 95 seconds on macOS and 60 seconds on Linux); otherwise the sentence is `the old release did not come back: crewhub is stopped. Start it with `crewhub service start`, then `crewhub service status`.` and the exit is not 0.

**A plugin that the new release would not run stops the update (CL-915).** After building the new release and before stopping anything, the update asks it to judge the plugins against your database
([what does not fit](plugins.md#a-plugin-that-no-longer-fits-is-left-out)). If one does not fit, the update is refused: it names the plugin, the reason and what to do, removes the new release's folder and does not touch the old one, which keeps running if it ran. There is no option to go on without the plugin.
For a plugin crewhub ships itself that clashes with tables kept from a removed plugin, it names the kept tables that are in the way: report it with that output on the [issue page](https://github.com/EKINSOL-DEV/crewhub/issues).
An older `crewhub` that updates to the first release with this check does not ask yet; the new release then leaves the plugin out when it starts.

**A plugin that is not in the new release stops the update too (CL-937).** Before it builds anything, the update compares the plugins of the installed release with those of the new one. A plugin
that somebody put into the installed release by hand is not in the new one, so it would no longer run. The update names it, with the reason (not part of the new version, or also the old format), and stops. Nothing is changed.
Its data stays in the database. To go on without it, run the same update with `--leave-out PLUGIN` (repeat it for more plugins). An older `crewhub` that updates to the first release with this check does not do it yet.
Putting a plugin into this kind of installation by hand is not supported: a release with a file added to it is refused at the next start. For plugins of your own, use an [installation from source](install-source.md#your-own-plugins-and-changes).

**`crewhub service update --latest`** reads `/releases/latest` from the configured release server. Set `CREWHUB_RELEASE_BASE` to use a mirror.
The server must use HTTPS unless it runs on this computer. The command refuses older releases. If the installed version is current, it can refresh
the install's own `crewhub` wrapper and its inventory record without restarting the service or changing units or plists. It leaves unfamiliar wrappers alone.
For a newer release it downloads the archive, checksums and signature into a private folder under the service's `update/` directory,
with size limits and at most three HTTPS redirects. It then runs the same verification and update steps described above.
A download failure removes the temporary files and leaves the installation unchanged. On macOS the command also looks for `minisign` in
`/opt/homebrew/bin` after the system directories. Linux and WSL search only `/usr/bin` and `/usr/local/bin`.

**One at a time (CL-927).** While an update or a restore runs, a second `crewhub service update` or `crewhub service restore` is refused at once and changes nothing;
`crewhub service status` says that one is running. If the disk cannot lock a folder, the command says so and goes on: make sure yourself that no other one runs.
On a network disk the lock may count only within one computer. Nothing has to be cleaned up
after a crash. If an update was killed while it built the new release or migrated the data, the next one can be refused for a moment, until that has ended too. The first update to a release with this lock is still
done by the older `crewhub`, which does not have it.

If it is interrupted (a crash, a reboot, a power cut), run **`crewhub service update` with no argument**. It reads the pointer as the
disk has it:

- the pointer still names the **old** release: the new one never started. If the migration had been reached, the snapshot is put back (what it replaces is moved aside into
  `backup/replaced-<time>/`) and the old release starts; before the migration your data was never touched;
- the pointer names the **new** release: writes may exist, so nothing is ever restored over it; the pointer is made durable first, the release's environment proof is checked (missing: it refuses and starts nothing), then the update is finished forward (manifest, start);
- the update had finished but the service was not started yet, or systemd refused the start: it is started now; while the start keeps failing, the command says `RED`, exits non-zero and keeps the journal open (an update is only `done` when the units are running);
- anything else (an unreadable journal, a snapshot that does not verify): it refuses and starts nothing; look at `update/` by hand.

Every step of the recovery can itself be interrupted and the command run again. After the pointer moved there is no automatic rollback (people may have written): if the new release does
not come up, `crewhub service status` is red and the choices are to fix forward or to `restore` the update's snapshot (see below).

## Restoring

A backup knows nothing of what happened after it was made. Keys, accounts and roles that you ended since then work again after a restore: end them again before you let anybody back in. Only the database you have now knows which ones, so keep it, even when it looks broken. If crewhub still starts, first write down which ones you ended: Settings shows ended keys and switched-off accounts. For roles and agents, write down who and what there is now. After the restore, whatever is there but not on your list was ended or removed later: end it again. A key or an account made after the backup is gone, so make it again.

After the restore, the database you had is in `~/.local/state/crewhub-loops/backup/replaced-<time>/`: keep all the files in that folder. Did you restore more than once just now? Then the oldest of the folders you made just now has it. Is there a `crewhub.db-wal` in a newer folder and not in the oldest? Then lay it beside the `crewhub.db` of the oldest.

`crewhub service restore <file>` accepts the daily snapshot folder (`state-<date>-<time>-daily`, or one of the production machine's manual snapshots), the pre-update archive
(`crewhub-backup-<version>-<time>.tar`, database and uploads) or an uploads archive. **Stop the service first** (`crewhub service stop`): restore refuses while the service runs or
anyone holds the owner lock; it never stops anything itself. It checks the file (every component of the path without a link, digests, a database newer than the installed release is
refused), says how many of the uploaded files will be missing, if any, asks you to type the word `restore` at a terminal, and then makes the new files beside the old ones (copying the very bytes it verified, uploads too: the archive is copied once into a private file while hashed, and that copy is what is extracted), and **moves** the current
`crewhub.db`, `-journal`, `-wal`, `-shm` (and the uploads folder, when the backup has uploads) into `backup/replaced-<time>/`, where they stay until you remove them yourself. Nothing is deleted;
a run that was cut can simply be run again (a leftover `crewhub.db.restoring` or `uploads.restoring` is moved aside, never trusted). The service stays stopped; `crewhub service start`
starts it. Is the uploads folder itself a link to another disk, or is a disk mounted on it? Then a restore with uploaded files changes nothing and says what to do; one of only the database goes on. The exception: restoring the snapshot an update just took (after the new release was committed) also switches the pointer back to the previous release, durably, tells how
many audit rows were written since the commit, and starts that previous release.

The archive of an update has the name of the version you updated **to**, and holds what you had before it.

### Putting the daily backup back

The daily backup is a folder with the database. **The uploaded files are not in it.** They are in a file of their own, `uploads-DATE-TIME.tar`,
and only when you asked for it: every day with `crewhub service backup --uploads-backup on`, or now only with `crewhub service backup --uploads-backup once`.
Take the file with the date and about the time of your database backup. With a daily copy, no new file is made when nothing in the uploads changed: then take the newest one before it.

Fill in the times of the backup you want. While crewhub is stopped, no backup is removed.

Put both back before you start the service. Each restore asks you to type `restore`:

```sh
~/.local/bin/crewhub service stop
~/.local/bin/crewhub service restore ~/.local/state/crewhub-loops/backup/state-DATE-TIME-daily
~/.local/bin/crewhub service restore ~/.local/state/crewhub-loops/backup/uploads-DATE-TIME.tar
~/.local/bin/crewhub service start
```

Did you lose only files, and is the database good? Then leave out the restore of the `state-` folder.

### When the disk is full

An admin sees a notice on every page when less than 1 GB is left, or less than twice the size of the database. When
the disk is full, who is signed in can still look, but nobody can sign in and no change is saved. What was saved before
stays. **Free some space on the computer itself.** crewhub goes on by itself; a restart is not needed. Did it stop, then
start it when there is room: a start on a full disk ends with a sentence that names the folder.

- **Never remove** `crewhub.db`, `crewhub.db-wal`, `crewhub.db-shm` or `crewhub.db-journal` in `~/.local/state/crewhub-loops/state/`: your
  work is in there. Also leave the other files in that folder alone, and the uploaded files in `uploads` beside it.
- `~/.local/state/crewhub-loops/backup/` holds the daily copies (`state-...-daily`, and `uploads-...tar` with its
  `.sha256`) and the copies from before an update (`crewhub-backup-...tar`). crewhub removes older daily copies by
  itself, but never the ones from before an update. Remove one by hand only when you see in crewhub that all your work
  is there and no update is halfway, and keep the newest two of each kind. Leave a folder `replaced-...` there, and a
  folder `crewhub-rescued-...` in `state/` or your home folder: the only good copy of your work can be in it.
- Begin with what has nothing to do with crewhub: downloads, old logs, programs you no longer use.

Then look the next day whether a new daily copy was made: it needs room for the whole database.

### When the database file is gone

This is about the moment that `crewhub.db` was removed, moved or replaced **while crewhub runs**. crewhub sees it
within two minutes. It still has the real database open, but only until it stops. An admin sees a notice on every
page, and the log says `THE FILE OF THE DATABASE IS`.

**Do not restart crewhub yet.** crewhub saves a copy of the database, which it still has open, in a new folder
`crewhub-rescued-<time>` (UTC) in `~/.local/state/crewhub-loops/state`. It writes over nothing. As long as the notice is there, a newer copy
follows every 15 minutes, and the newest two stay. When the disk is full, crewhub tries your home folder, and otherwise the notice says
that nothing could be saved: make room, and wait for the next try.

1. Let nobody work in crewhub any more, and wait for the next copy. The notice says how old the newest one is.
2. Stop the service, put the copy back and start it. `restore` checks the copy, and moves what stands there now to `backup/replaced-<time>/`:

```sh
~/.local/bin/crewhub service stop
~/.local/bin/crewhub service restore ~/.local/state/crewhub-loops/state/crewhub-rescued-TIME
~/.local/bin/crewhub service start
```

The copy holds everything up to its own time. Uploaded files are not in it: they stay in their own folder. If the
uploads are gone too, take them from a backup. Look around in crewhub before you remove the other `crewhub-rescued-...`
folders: crewhub does not remove them after this, and `crewhub service uninstall --purge-data` leaves them too. Your whole database
is in each of them.

**Was it moved by mistake?** Then you can also move `crewhub.db`, with `crewhub.db-wal`, `crewhub.db-shm` and `crewhub.db-journal` when they were
moved too, back to its place while crewhub still runs. The notice then goes away by itself.

crewhub does not see it when somebody writes over the inside of the file (`cp other.db crewhub.db`): that damages the
database. Stop crewhub first, always, before you put a database in its place.

### Updating again to the same version

After you went back, or after an update that was cut off, run the same update again. The folder that the
earlier update left is moved aside by itself. Nothing in it is deleted, and the version that runs is not touched. The
answer names the new place: `~/.local/share/crewhub-loops/releases/VERSION-aside-TIME`. It can be some hundreds of
megabytes. When the new version works you can delete it; it is read-only, so run `chmod -R u+w` on it first.

If the folder cannot be moved, or no update made it, the update stops before it changes anything and shows
the command that renames it.

### Is your work gone?

crewhub runs, but asks for a first account while your work was here before? Do not create one yet. Stop it: `~/.local/bin/crewhub service stop`.
Then do step 3 of [when crewhub does not start because its database is not there](#when-crewhub-does-not-start-because-its-database-is-not-there): it says which copy to put back, and how.

The setup page names the day (UTC) of the newest copy of your earlier database. Take that one: a newer copy can be of the empty database.

### When crewhub does not start because its database is not there

The log then says `crewhub ran here before, but its database is not there`, and where it looked. crewhub does not begin
with an empty database by itself, because new work would then go into the wrong one. Nothing was changed. The
service tries again by itself. This shows the log: `~/.local/bin/crewhub service logs`.

1. **Is a disk not connected?** Connect it. crewhub then starts by itself.
2. **Was the file moved?** Put `crewhub.db` back, with `crewhub.db-wal`, `crewhub.db-shm` and `crewhub.db-journal` when they were moved too.
3. **Is it lost?** Then the newest copy has to go in its place. Look first in `~/.local/state/crewhub-loops/state` and in
   your home folder for a folder `crewhub-rescued-...`: crewhub saved that itself, so it is usually the newest. Put it back
   with `crewhub service restore` and the path of that folder. Is there none, or is the file in it called `damaged.db`, then
   [put the daily backup back](#putting-the-daily-backup-back). Never copy a database in its place by hand.

Never remove a `crewhub.db-wal` or `crewhub.db-journal` that is left: you can need it for your last changes. Does the log say that crewhub **cannot see
whether** its database is there? Then the database does not have to be gone: a disk is away, or crewhub may not read the
folder. Solve that first.

**Does crewhub still run while the file is gone? Do not restart it first.** It still has the database open until it stops:
see [when the database file is gone](#when-the-database-file-is-gone).

The log says all this once, and then at most one short line an hour.

**How it knows.** As soon as there is an account, crewhub writes a small note in its configuration folder, beside
`service.json`: where the database is, and since when. There is no secret in it. When it cannot be written, crewhub works
all the same and says so in the log. `crewhub service uninstall` keeps the note with your data; with `--purge-data` it goes.

### Beginning anew

Only when you really want to begin with nothing: no projects, tickets or accounts. Give these commands in a terminal. The
second one says what it will do and asks you to type `BEGIN ANEW`:

```sh
~/.local/bin/crewhub service stop
~/.local/bin/crewhub service begin-anew
~/.local/bin/crewhub service start
```

Nothing is thrown away. In `~/.local/state/crewhub-loops`, what is left of the old database moves to
`state/before-anew-<time>` and the uploaded files to `uploads/before-anew-<time>`. The folder `backup` stays. crewhub does
not remove these folders: you do, when you no longer need them. Is the folder `state` itself gone, then make it first.
Then create the first account again.

### What comes back, and what does not

**When the backup holds no uploads** (every daily snapshot folder: it has only the database), your current uploads folder stays in use.
**The uploads belong with the database.** Attachments are files in the uploads folder; the database only
knows their names. Back them up together, and **copy the current uploads folder before you put an
older database back**. The older database does not know the attachments that were added after it. CrewHub
then protects those files, but only for a while:

- They move to `.aside` inside the uploads folder, each day in its own folder. Put the newer database
  back, start CrewHub, and they return by themselves.
- **After 30 days in `.aside` they are removed for good.** The log gives the number. The days follow the
  computer's clock: one that is wrong by weeks, ahead or behind, can end them early.
- The clean-up stops by itself when the files may belong to another database: more than 10 files that the
  database does not know, any file that is older than the database itself, or files while the database knows
  none at all. That last one happens when the database was gone and CrewHub started with a new one. The log says
  `STOPPED` at the start and once a week. Put the right database back, or make the empty file `~/.local/state/crewhub-loops/uploads/.aside/LET-GO`
  to go on without them: at the next hourly round or start they move to `.aside`, where the 30 days begin.
- **A CrewHub version from before this protection removes such files at its first start.** When you
  go back to an older version, your own copy of the uploads folder is the only protection.

After you put a backup back, look in the log for STOPPED before anybody adds new files. As long as it says that,
crewhub removes no uploaded files: they may belong to the database you had before. Only what a person erases or
removes themselves still goes. Do not add files until you know which database is the right one. The log:
`~/.local/bin/crewhub service logs`.

What you find afterwards depends on what you put back:

- **The database and the uploads:** newer attachments are only in `backup/replaced-<time>/uploads`, where
  the restore moved them, so keep that folder.
  An attachment that was deleted after the backup is back: delete it again.
- **Only the database:** newer attachments are protected as above. An attachment that was deleted after the
  backup is in the list again, but its file is gone.

`crewhub service logs` shows the log.

**After a restore into a NEW service install (a backup of another install, for example the old container install's; CL-725).** The service made its keys at install, against the empty
database it had then, and the restore put another database in its place. Those keys are not known to the restored database and no step fixes that yet. **Stop and ask** before you start
the service when you see it in one of three places (`crewhub service status` shows its `keys: ATTENTION` line once the service ran, and is red): a warning near the end of the restore's output (a second `keys:` line can follow it), `keys: the restored database does not know these key files of
this computer: ...` (file names only; it compares the keys the replaced database knew with the restored one, and never opens a key file); a provision line with `attention` in
`crewhub service logs` (the host key says `attention` after such a restore); or `crewhub-host-watch` and `crewhub-postman-watch` waiting (`run/keys-ready` is not written while a key is
`attention`). An agent name the restored database holds with another key (the Mac docker road registered the lead, `builder`, `postman` and `team-probe`) stays silent in `crewhub service logs` (the
provision log never prints `kept`): the restore's warning is the place that names it. A database put back some other way than `crewhub service restore` gets no such line. Remove nothing.

## Uninstall and purge (CL-548)

```
crewhub service uninstall                 # the plan (a dry run), and, at a terminal, the delete after you type the install id
crewhub service uninstall --purge-data    # the same, and also the data and identity the install named
```

**The dry run comes first and is the default.** The command prints the plan (what it would delete, and what stays and why) and deletes nothing, unless your stdin AND stdout are
a terminal and you type the **full install id** (shown in the plan prompt and by `crewhub service status`). There is no flag that stands in for the typing. Run it once in a pipe or
with the output redirected to read the plan without any risk.

**It deletes exactly the plan.** Right before each entry goes, the entry is looked at again in the same open folder (its type, its inode and, for a file, its sha256; for a link its
target); a file that appeared or changed since the plan, or that has a second hard link, is **left in place and named** (the database is hashed again once the service is stopped and the lock is held, and checked again right before it goes), and a folder is removed only when it is empty (never a tree). Nothing is matched by a
pattern and no folder is "owned" because the install made its parent: only what the install's inventory names is deleted, and with `--purge-data` the two small records and the empty file `intake-closed` beside the database, by their fixed names.

- `uninstall`: the units this install wrote (only those are stopped and disabled), the launcher files, the `crewhub` wrapper, the release pointer and every release the install staged
  (accepted only when its files and its environment are still exactly what was staged), and the folders that are then empty. The **data stays**: the database, uploads, backups, the
  key, the manifest and the inventory (a later `install` brings the same install back with its data).
- `uninstall --purge-data` also deletes the database files in a state folder the install made (`crewhub.db`, and the three small records `write-boundary.db`, `permission-observer.db` and `role-counts.db`, each with its `-journal`, `-wal` and `-shm`; and the empty file `intake-closed` beside them), the owner-lock marker, the key the install
  made, the manifest and the inventory. **`--purge-data` never touches your uploads, your backups or `adopt.log`** (nor `run/`, `update/` or anything else the install did not record):
  they are not in the inventory, so they stay. After the plan and again after the delete, the output lists them under the heading **`your data is NOT gone:`**, one path per line.
  The same goes for `host.toml`, `lane.toml`, `claude/permissions.json` and any key the install did not make (those are named as left in place). Remove those by hand when you are sure.
  When uploaded files stay, an empty file `removed-on-purpose` stays in the state folder, so that the next installation starts; the first account removes it.
  The keys the running service made (its host key, `host.id`, the agents' keys and the lead's two) are not in the inventory: the service records each one itself when it makes
  it, in its database (`service_key_files`: the bare file name, the sha256 of the bytes it wrote and this install's id; CL-762), before it registers the key. A
  purge reads that record once the service is stopped and the owner lock is held (read-only, from the database it is about to remove; a database that was not
  closed cleanly is not read and every key stays), so a key made while the prompt waits is in it. It plans each recorded file of the secrets folder like the
  install's own key: removed only when the row names THIS install (a database restored from another install names that install, and its keys stay) and the file
  is still exactly the recorded one (a plain file, one link, the recorded sha256), checked again right before the delete. A record row that names anything but a bare key file name of that folder is named and never followed,
  and a secrets folder that is a link plans nothing. A key a person or another install made, or one made before the record existed, is never in it, so it stays: the result
  then says so in one sentence, `the keys the running service made stay in <the secrets folder> (<names>): they belong to the database that was just removed. Move them away
  before you install crewhub here again.` A new install that finds such a file cannot use it: `crewhub service status` says `keys: ATTENTION`, is red, and the host watch and
  the postman do not start until it is moved away.
  Removing the data is final: take a copy of the database first if you may need it.

**Is the database not there?** Then `uninstall --purge-data` and `purge-my-data` refuse, and remove nothing: the note that crewhub ran here (`has-run.json`, beside `service.json`) would go too, and it is what
still points to your data. Connect the disk or put the database back first. See
[when crewhub does not start because its database is not there](#when-crewhub-does-not-start-because-its-database-is-not-there).
When both are there, the note goes right before the database.

**It proves the service is stopped before it deletes.** The units are disabled and stopped (that must succeed), then the owner lock is **taken** (flock) through the folder chain
from your home with no link on any component. A lock file that is missing, is a link or is held by a server refuses, and nothing is removed (if the lock file is missing, start the service once
with `crewhub service start` so that it exists, then run uninstall again). It also refuses an inventory that is missing, was changed, or does not match the manifest's install id and hash.
The lock taken must be the very file the plan recorded (device and inode), and it is held until the last delete. A process of your own user that renames or replaces files while the command runs is outside what it can promise; it only narrows that window (open without following links, check the open file, delete through the folder, check afterwards). The result lists what was removed, says "only PARTLY removed" when anything was left, and a purge lists every path left in the data folder under `your data is NOT gone:`.
Lingering (`loginctl enable-linger`) was turned on by the install and is left on; `loginctl disable-linger` turns it off.

An install made before this command existed has no environment hash in its inventory: its release is left and named (remove it by hand, `chmod -R u+w` first, it is read-only).

## Purge my data (CL-568)

```
crewhub service purge-my-data          # the list of your data, with each file's size (a dry run)
crewhub service purge-my-data --all    # the same, every file on its own line
```

`uninstall --purge-data` never touches your uploads, your backups or `adopt.log`. `purge-my-data` is the separate, explicit way to remove that data **and the database**,
and only that: the install itself stays, stopped, so you can start again with an empty database (`crewhub service start`) or go on to `crewhub service uninstall --purge-data`.

**First the list.** The command prints, in four groups, every file of your data with its size, and the totals:

- **uploads**: every file under `~/.local/state/crewhub-loops/uploads`;
- **backups**: every file under `~/.local/state/crewhub-loops/backup` (the daily snapshots, the snapshots an update took, what a restore moved aside, the uploads archives and their check files);
- **adopt.log**: `~/.local/state/crewhub-loops/adopt.log`;
- **database**: `crewhub.db`, the write-boundary record `write-boundary.db` and the permission observer's record `permission-observer.db` and the counts of the project roles `role-counts.db` in `~/.local/state/crewhub-loops/state`, each with its `-journal`, `-wal` and `-shm`; and the empty file `intake-closed` beside them.

Each group shows its first files and counts the rest (`--all` prints every one); the totals always count every file. Only a plain file that is yours, with one hard link, is
listed. Anything else is **left and named** with the reason (`stays:`): a symbolic link (never followed, never deleted), a socket or other special file, a file with a second hard
link, a file or folder that is not yours, a folder nested too deeply. If a symbolic link stands in the way of one of these folders, or the data folder holds an unreasonable number
of entries, the command refuses and lists nothing. Under **`your data is NOT gone:`** it lists what the purge leaves in the data folder (`run/`, `update/`, the owner lock
and its marker, and everything left above). It never prints the content of a file, a key or a hash. It needs the install's manifest and inventory: no identity, no list.

**Not at a terminal, it stops there** (a dry run, exit 0): with stdin or stdout redirected, nothing is asked, stopped or deleted. No option and no environment variable stands in for a terminal.

**The delete, at a terminal.** It refuses at once, before it asks anything, while an update is in progress (`update/IN-PROGRESS`) or a restore was cut short
(`state/crewhub.db.restoring`, `uploads.restoring`, `uploads.tar.restoring`). Then:

1. you type the **full install id** (exactly: no spaces around it), then **`DELETE MY DATA`** (exactly: capitals and spaces). The second question names the number of files and their size, and says that your
   backups go too, so `crewhub service restore` will have nothing to restore. Any other answer stops: nothing is stopped or removed (exit 6);
2. it refuses when a container or volume of the local Docker daemon covers the data folder (as `migrate --adopt` does);
3. it **stops** every unit of this install: the server, the host watch, the postman watch, the lane watch, the team probe and the backup (their timers and their services; on a Mac the six
   agents). It **disables nothing**. It then waits (at most 30 s) until the server's own process is gone, and takes the owner lock (the very lock file the list saw) and holds it to
   the end, and looks again for an update or a cut restore that started meanwhile. On Linux it also refuses while any process of yours still has one of the listed files open (a stuck backup, for example). A Mac has no such list of open files: there the
   server's own process being gone and the lock are the proof;
4. it walks the folders again: a file that appeared after the list is **never** added (it is left and named); a listed file that is gone is noted;
5. **the keys the running service made for this install** in `~/.config/crewhub-loops/secrets` (the host key, `host.id`, the agents' keys) go with the database, but only as the
   service's own record in that database names them (read after step 6, and only while the database is still the very file of the list), for this install id, each with the sha256 it recorded: the same rule as `uninstall --purge-data`. A key the record does not
   name stays, and so does everything else of the host watch: its unit, its program, `host.toml`, `lane.toml`, `claude/permissions.json`, the manifest, the inventory and
   `plugin-secrets.key`. A key that stays is named after the delete;
6. every listed file is looked at again (the same file, yours, one link, the same size and the same modification time) and **hashed**, with progress (one line every two
   seconds, and one line before a file over 256 MB). A file that changed after the list, even one written again with the same size, is **left and named**. The database's
   files are the one exception to size and time (the service writes them until it is stopped, and you confirmed the database by name): they must still be the same files. Every other file is looked at again right after its hash and right before it is deleted: one touched or written again meanwhile stays and is named;
7. it **deletes**, one file at a time, each only if it is still that file with that hash (checked right before it goes), in this order: the note that crewhub ran here (`has-run.json`), the database (its `-journal`, `-wal` and `-shm`
   first, then the write-boundary record and the permission observer's record), the service's keys, `adopt.log`, the uploads, the backups. The note and the database go first, so a run that is cut short leaves a service that
   starts empty, never a database that names uploads that are gone; run it again to remove the rest. Then the folders under `uploads` and `backup` go, deepest first, each
   only when empty; `uploads`, `backup` and `state` themselves stay;
8. it reports what was removed per group, what was left and why (`left in place:`), and anything of the list still there under `your data is NOT gone:`. A run that left
   something, a file or a key, says `only PARTLY removed` and exits 1.

**After it, the service stays stopped.** Start it yourself with `crewhub service start` (it now also starts the team probe's and the backup's timers): it runs with an empty
database, you set up the owner account again as on a fresh install, and it makes new keys within seconds. The units stay enabled, so **a reboot before that starts it too**, with an
empty database. `crewhub service uninstall --purge-data` removes the install as well.
Is an older copy of a database still in the state folder (`before-anew-...` from an earlier `begin-anew`, or `crewhub-rescued-...`)? Then the purge did not list it, so it stays, and crewhub does not start beside it. The report says
`only PARTLY removed` and names the folder: remove it yourself, or run `crewhub service begin-anew`.

## How the server ends

After a stop signal the server has four seconds. A job that does not listen gets half a second more; then the server ends itself, with the database in hand. A write that is still open is waited for, everywhere: up to fifteen seconds in Docker and in the desktop app, twenty as a
service, thirty in an installation from source on a Mac. Every five seconds the log says how long already (`The database is still in use`). If it is still there after four seconds,
ask once more, with Ctrl-C or `kill`: that ends it at once. SQLite then undoes the write that was open, and the database stays whole. Asking again sooner can have no effect, and two signals
within one second are one. In Docker only `docker kill` ends it at once.

**A plugin that ignores the stop can keep the server there without a word**: the log ends with `Finished server process`, or stops before it, and the process stays. Docker, the desktop
app, systemd and launchd end it after the seconds above; in a terminal, ask once more after four seconds. If that does not help either, the plugin is inside one long call, and only `kill -9` ends the server.

When the desktop app itself is killed, its server notices that and stops by itself. Then it waits for an open write as long as that takes, or until you log out or shut down.

| Exit code | Meaning |
|---|---|
| 0 | The stop was asked for. With `The process ends itself` in the log, a job was cut off, but no open write |
| 1 or 3 | The start or the stop failed. The log says why |
| 137 | Docker ended it after fifteen seconds. With `The database is still in use` in the log, the database was still busy, with a long read or a write; a write that was not finished, if there was one, was undone. Without that line something is wrong |

This table is for Docker. As a service, in the desktop app or in a terminal the stop signal itself ends the server, after the same steps: systemd and launchd call that a clean stop when they
asked for it, and start the server again when they did not. When a write is still open after the twenty seconds, systemd ends the server and shows `failed (timeout)`: that write was undone.
