# crewhub desktop app (CL-297, phase 1)

The Mac app = a Tauri shell (`src-tauri/`, S3) around ONE frozen program, the sidecar (`sidecar/`, S2), which is the API and the jobs. The window loads
the API's own web app on `http://127.0.0.1:<port>`; the page gets no Tauri capability, ever.

| Folder | What | Slice |
|---|---|---|
| `sidecar/entry.py` | the multiplexer: `serve`, `cli`, `host-watch`, `postman-watch`, `team-probe`, `check-schema`, `backup`, `selftest`; also the decode worker and the self-start forms | S2 |
| `sidecar/crewhub-sidecar.spec` | PyInstaller onedir spec | S2 |
| `scripts/build-sidecar.sh` | venv + locked dependencies + PyInstaller; everything under `--out`, caches under `--cache` | S2 |
| `src-tauri/` | the shell | S3 |

`serve` expects the API to serve the web build when `CHL_WEB_DIR` names one (CL-297 S1); without S1 the app serves `/api` only.
Not part of `scripts/check.sh` (no Rust build there): `services/api/tests/test_desktop_sidecar.py` covers the entry point.

## What the app's engine does on a click, and the guided road (CL-350, CL-413, CL-419, CL-421)

CL-233's line, rewritten: **a server's web never operates the machine; the desktop app's own engine runs a fixed program only on the owner's click.** Those programs, each with a fixed argument list and no shell:
`crewhub-sidecar cli setup` (`domain/desktop_assistant.py`, one run at a time, a status file, fixed answer words), Terminal opened on a `.command` file for the folder trust (`domain/desktop_trust.py`), and the one-line replacement of a dead
`crewhub` wrapper (`domain/desktop_command.py`). Each route is the owner's signed-in session with an Origin, loopback Host only, a plan digest; a server answers 404 `not_desktop`, and an agent or admin key never reaches them (`NEVER_ACTIONS`).
`POST /api/desktop/lead` (CL-421) is NOT a fourth program: one transaction writes the project, the lead's agent and lane rows and one lead-start request; the app's `host-watch` job serves the request with `crewhub lead start`. The server makes no key.

The page for all of this is `/start` (`apps/web/src/pages/Start.tsx`, outside the shell, desktop only): a rail of five steps (account, assistant, trust, first project lead, first task), one card, one main button. Its state between visits is the
browser's `crewhub.road` (stage, lead made, assistant choice, "Later", task done); the server holds none of it. "Later" puts **Getting started** in the sidebar (`apps/web/src/components/guided/GettingStartedCard.tsx`). Screens and words: `apps/web/src/i18n/en/guided.ts`;
the user's view of it: `docs/cli-user-guide.md` §1a.

## Images on a Mac (the decode watchdog)

The API checks every uploaded image in a separate worker process with a memory limit. **macOS accepts no such limit** (`setrlimit` for `RLIMIT_AS`,
`RLIMIT_DATA` and `RLIMIT_RSS` is refused), so on a Mac the app switches on the API's own watchdog (`CHL_DECODE_WATCHDOG`, set by the sidecar on macOS
only; an inherited value never counts): it reads the checker's memory while a job runs and stops the checker above its idle size + 1 GiB. This is a
**soft ceiling** with a short poll, not an OS limit: on a Mac the checker was measured to be stopped after 87 ms, 38 MB over the ceiling. **Images over
16 megapixels are refused there.** Linux keeps the OS limit and never uses the watchdog.

## The data folder rule, and where the CLI and the jobs write (S5c)

The rule is the numbered list at the top of `sidecar/entry.py` and `src-tauri/src/datadir.rs` (same words). Its last line, as decided:

> The refusal guards what is found at each start and every link on the path. A race by processes of the same user that swap folders while the app runs is
> outside the threat model: whoever can do that can change the data directly.

The CLI (`crewhub`) and the jobs write, so they run only when `CHL_APP_DATA` names an existing folder that is the app's own, and before they start the
sidecar sets every place they write to a path INSIDE that folder, overriding the environment:

| Variable | Set to | What it is |
|---|---|---|
| `CREWHUB_CACHE_DIR` | `<data>/cache` | the CLI's cursors and downloaded attachments |
| `XDG_RUNTIME_DIR` | `<data>/runtime` | the CLI's runtime folder and its locks (`crewhub-lanes/...`) |
| `POSTMAN_RECEIPTS_DIR` | `<data>/postman/receipts` | the postman's receipts (and in direct mode its lock under `locks/`) |
| `POSTMAN_WATCH_STATE` | `<data>/postman/watch-state.json` | what the postman last prompted |

Nothing of them lands under the real HOME except what S5 defines (the secrets folder and `~/.local/bin/crewhub`).

## The background jobs (S7)

`crewhub-sidecar supervise` (sidecar/supervisor.py) is ONE child of the app that starts, watches and stops the three jobs; the shell starts it after the API
answers and stops it first when the app quits (SIGTERM, 15 s, SIGKILL, by the saved pid). The server is stopped after it, also with
at most 15 s: a ceiling, its ordinary stop takes under a second. Logging out or shutting down can be stricter than the app: macOS and Linux decide
themselves how long a program gets, and a computer that ends the app or the server earlier can cut off a write that is still open. That
write is then undone; the database stays whole.

| Job | Starts when | Environment (besides the fixed names) | Reads which key |
|---|---|---|---|
| host-watch | the host key and `host.id` exist | port, secrets folder | the host report key only |
| postman-watch | its own key exists and the lead is named | `CREWHUB_AGENT=postman`, `POSTMAN_MODE=lane`, `POSTMAN_HERDR_SESSION` (read from the database), receipts folder | `agent-postman.key` only |
| team-probe | its own key exists | `CREWHUB_AGENT=team-probe` | `agent-team-probe.key` only; one process every 30 s |

Restart 1, 2, 4 ... 60 s; 5 crashes in 5 minutes = stopped, one line in `<data>/jobs-status.json`; exit 3 (key not accepted) = needs attention, not restarted.
Each job runs in its own session and is stopped by its saved process group. `<data>/jobs.lock` keeps a second supervisor from starting a second set.
A job whose OLD launchd agent (`~/Library/LaunchAgents/dev.crewhub.<job>.plist` with the installer's mark) exists is not started (`old agent present`);
the supervisor only READS those file names and calls no `launchctl`. Writes: only `<data>/{jobs.lock,jobs-status.json,logs/*,postman/*,cache,runtime}`;
nothing under the real HOME.

## The status page (S8)

**Where it lives:** Settings → Background jobs (`/settings/jobs`, owner/admin), an ordinary page of the web app. The app window has no capability
of its own, so the page does not read a file: it asks the API, signed in as the owner, like every other page.

**The route:** `GET /api/desktop/jobs` (admin only). The sidecar's `serve` mode sets `CHL_JOBS_STATUS_FILE=<data>/jobs-status.json`; the route reads
that one file (a regular file of this user, one link, at most 64 KiB, opened without following a link or blocking) and answers
`{v: 1, file: ok|not_desktop|missing|unreadable, jobs: [{name, state, reason, since, restarts, lastExit}]}`. On an API that is not the desktop app's the
setting is empty and the answer is `not_desktop`.

**Fixed words only:** `name` is one of the three jobs; `state` one of `waiting running backoff stopped needs attention finished old agent present
unknown`; `reason` one of eight codes (or null), derived from the supervisor's exact sentences, and a sentence with anything extra in it gives no reason
at all. The page has the English text for each code.

**It shows:** each job's name and what it does, its state, one sentence for the state (what happened, what to do), how long it has run, how often it
restarted, a non-zero last exit code, and a link to Tools (the doctor's card: herdr, Claude Code, Codex).

**It never shows:** a pid, a path, a command line or argument, an environment value, a log line, a key, or the supervisor's free text. The API does not
send them, so the page cannot show them. The log files stay in the data folder (`logs/`, 0600); the page only says where.

## The copy before an update: `copy-data` (S9b)

`crewhub-sidecar copy-data --data-dir DIR` makes the copy that the updater (S9c) takes before it replaces anything. The data folder must already be the
app's own (rule 7: nothing is claimed or adopted here; a folder that is not the app's is refused, exit 6, with nothing written). No database yet is "nothing to
copy" (exit 0). Nothing outside `<data>/backup/` (0700: the copies, the work folder `.work` and `install-id`) is made, changed or removed.
- **How the database is read:** with NO `crewhub.db-wal` and NO `crewhub.db-shm` beside it nobody has it open and no committed frame lives outside the main file: it is
  COPIED AS A FILE by descriptor and SQLite only opens the COPY (a read-only SQLite connection on a WAL database creates an empty `-wal` and a `-shm` next to the source and
  leaves them). The copy is bracketed by the source's size, mtime and inode and by the side files still being absent; if anything moved
  it falls back to the other way. With a side file THERE (the API is running, or a crash left it) the source is opened `mode=ro` and SQLite's online backup reads it: the only
  correct read of a live WAL database, and with BOTH side files there it creates nothing new (SQLite only uses the coordination files that already exist); with exactly ONE there (a crash) it creates the other (a `-wal` alone gets a 32 KiB `-shm`, a `-shm` alone gets an empty `-wal`): the only two names this mode can ever make outside `backup/`, and never on the first way. S9c stops the jobs and the sidecar before it
  copies, so the first way is the normal one.

- **Format:** the Linux backup format that `clients/service_backup.py` writes and verifies (`verify_archive`): one tar `crewhub-backup-<version>-<UTC>[-n].tar` with exactly
  `crewhub.db`, `uploads.tar` and `BACKUP.json` (schema 1: version, commit, install_id, user_version, created_at, sha256 and size of each part). Never the
  secrets, the env or the config.
- **Before anything is written:** the uploads folder (missing = an empty tar; a link or a plain file there refuses; an unreadable folder or file refuses, so
  a copy never silently lacks files) and the disk check (twice the LOGICAL database, WAL included, plus the archive headers, plus 200 MiB).
- **Folders by descriptor:** `backup/` and `backup/.work` are made and opened relative to the data folder's descriptor with O_NOFOLLOW and judged on their
  descriptors (ours, a folder, 0700). A link, a file or somebody else's folder there refuses the copy and nothing is touched. Every file in them is made and
  read through a descriptor. SQLite and tarfile need a path: the process works INSIDE the verified work folder (`fchdir`) for the length of the work and
  they get the plain name of a file made exclusively a moment before, so no link can be on the way. The database being copied is read through the path the
  data-folder rule claimed; a race by processes of the same user that swap folders while the app runs is outside the threat model (rule 8).
- **Order:** SQLite's online backup (integrity-checked, journal mode DELETE), the uploads as a tar of plain files and folders, the tar made in the work folder
  and LINKED to its final name (an existing copy is never overwritten), then **read back and verified** the way a stranger would read it. Everything after
  the link is inside the block that removes the copy again on any failure; exit 4 and one sentence on stderr.
- **`install-id`:** 32 random hex characters in `backup/install-id`, not a secret, made once (a temporary name, then a no-replace link), 0600, never
  rewritten. A link, another type, a wrong shape or an unreadable file is a failure, never a silent new value. An install from before this change has no
  such file and no copy of this kind: the first run makes it. A copy of another install (or a docker install's copy) put in the folder has another id.
- **Keeping:** the newest 5 VERIFIED copies OF THIS INSTALL (same `install_id` in `BACKUP.json`). All that counts for the database of now:
  of each other database (when the app started with a new, empty one) the newest 2 stay, and stderr says how many and how much room they take. Only such a copy is counted or removed; never the one just
  made, a damaged file, a copy of another install, or a file that is not a copy. A failure to remove an older copy after the new one verified is a second
  sentence on stderr with exit 0: the new copy is there.
  A copy that misses uploaded files its own database knows (all, or ten or more) is counted apart. In each of these groups the newest copy that misses the fewest files stays, on top of the count, and where any are missing also the newest with the most files.
- **`--if-migrating` (CL-248 step 2):** the app's own copy before it migrates: with the flag the mode reads the schema from the database's 100-byte header (`user_version`, offset 60) through the copy's own folder walk (`state/` no link, ours, 0700; `crewhub.db` opened O_NOFOLLOW and judged on the descriptor): SQLite is NOT opened, so nothing is created beside the database, and a link, a foreign or short file or a bad magic is exit 4; a `-wal`, `-shm` or `-journal` beside it (the header can be stale) means COPY. It copies ONLY when the schema is older than the highest migration this program ships; the same schema prints `copy-data: not needed (schema N is current)` and makes nothing (not even `backup/`), newer data exits 3 and copies nothing, an unreadable database exits 4 (never "not needed"). "No database" is "nothing to copy" only on a truly fresh data folder (no `crewhub.db*` name in `state/`, nothing in `uploads/`); data that lost its database is exit 4 (CL-430). The space check never opens SQLite with a lone `-wal` or `-shm` (it would create the other); a disk that fills up WHILE writing is the same exit 8 with the same line. Without the flag it always copies (a copy a person makes by hand). A copy holds the database and the uploads only: the app's keys (`<data>/secrets`, `keys.json`) are never in it, and no route lists `backup/`. A copy cut off by a quit leaves only the work names this program makes; the next run removes exactly those and refuses anything else in `backup/.work`.
- **Newer database:** its refusal stays `check-schema`; a copy of any database is allowed and records its `user_version`.
- `apps/desktop/scripts/prove-copy-data.py` checks the copy with real files, a concurrent writer, a linked work folder, an unreadable uploads folder and the Linux verifier.

## The bundle: `tauri build` (D1, D3)

The standard Tauri road (the coordinator, 10 October): `tauri build` makes the `.app` and the `.dmg` (and, for an update build, the signed update archive), with the frozen
sidecar as a bundle resource. Notarisation is the owner's later choice.

```sh
# Set OUT to an absolute output directory and choose one build.
/usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc apps/desktop/scripts/build-app.sh --kind lab --out "$OUT"
/usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc apps/desktop/scripts/build-app.sh --kind release --tag v2026.12.16 --out "$OUT"   # the tag of the public release it is for
```

| | `--kind lab` | `--kind release` |
|---|---|---|
| Identifier / product | `be.ekinsol.crewhub.lab` / `Crewhub Lab` (merged through `--config`) | `be.ekinsol.crewhub` / `Crewhub` (tauri.conf.json) |
| Cargo feature | `lab` | none |
| `Contents/MacOS` | `crewhub-desktop` (the main binary: the CLI takes it from `default-run`) and `crewhub-desktop-lab` (built because of the feature) | exactly `crewhub-desktop` |
| Written | `<out>/app/lab/Crewhub Lab.app`, `.dmg` | `<out>/app/release/Crewhub.app`, `.dmg` |

- **In the shell's own folder:** `tauri build` runs in `src-tauri` (no scratch copy), with `CARGO_TARGET_DIR=<out>/target-<kind>`. The checked-in `tauri.conf.json`
  is not changed (`bundle.active` stays `false`): bundling (`app` and `dmg`), the icons, the resource mapping, the ad hoc identity and the lab names come in
  through `--config` (written to `<out>/config-<kind>.json`). cargo writes `src-tauri/gen` (ignored). `CI=true` makes the dmg step skip its Finder
  AppleScript. The CLI is `@tauri-apps/cli` at the PINNED version `tauri_cli_pin` of `build-app.sh` (npm, `<out>/cli`; CL-394: another version ends in `APP BUILD: NO`, a pin change is a deliberate commit); the icons are made from `icons/icon.png` (the 1024 px app icon, CL-454; source: `scripts/make_icons.py`) into `src-tauri/gen/build-app/`.
- **The checked-in `Cargo.lock`** is the set the Mac proved; `tauri build ... -- --locked` makes a build that would change it fail.
- **No folder of the builder in the bundle:** the merged config is embedded in the binary, so the icons are named relative to `src-tauri`; and the script sets
  `CARGO_ENCODED_RUSTFLAGS=--remap-path-prefix=$CARGO_HOME=/cargo-home` itself for its one build (the crates' source paths are panic locations). Found by
  the release search (10 October): before, the release binary carried 654 paths under the lab's `CARGO_HOME` and the icon paths.
- **The sidecar** is `bundle.resources` at `sidecar/crewhub-sidecar` (`sidecar::binary()` looks in `Contents/Resources/sidecar/crewhub-sidecar/`). The bundler
  copies a resource folder without following links (a link to a file becomes a file, a link to a folder and an empty folder are dropped), so the gate is the
  sidecar's selftest INSIDE the bundle, not a byte-equal copy of the build. Never under `Contents/Frameworks`: `codesign` would then treat
  `Python.framework` as a framework bundle without its `Versions/Current` link.
- **The seal (D3):** the bundler signs ad hoc itself (`bundle.macOS.signingIdentity: "-"`, hardened runtime on). Measured on the Mac (10 October):
  `codesign --verify --deep --strict` exits 0, `Signature=adhoc`, the Mach-O files under `Contents/Resources` are sealed as resources.
- **An update build** (`--update-pubkey FILE --update-key FILE --update-endpoint URL`, lab only): `createUpdaterArtifacts` on, the THROWAWAY public key and the
  `http://127.0.0.1` endpoint merged through `--config`; the archive is signed by Tauri's signer with the key FILE, whose passphrase comes only from
  `BUILD_APP_KEY_PASSWORD` and reaches `tauri build` for that one call (D4: a key without a passphrase is refused). A release's key and endpoint are tauri.conf.json's:
  `--kind release --sign-update --update-key FILE` makes the release's archive with them, and is refused (exit 2, nothing built) while `tauri.conf.json` has no
  `plugins.updater` public key (an archive that no build can verify).
- **The release holds no lab name** (`bundle_tools.py search`, with the sidecar venv's python: every file's bytes, also as UTF-16, zip members, names, link
  targets, and every entry and frozen module of a PyInstaller archive; an archive that cannot be read is "not fully searched", which fails the build).
- **The builder's environment:** `TAURI_CONFIG`, `TAURI_APP_PATH`, `TAURI_FRONTEND_PATH`, `TAURI_CLI_CONFIG_DEPTH`, the signing key names and
  `CARGO_BUILD_TARGET_DIR` are CLEARED. Every `APPLE_*`, `RUSTFLAGS`, `CARGO_ENCODED_RUSTFLAGS`, `CARGO_BUILD_RUSTFLAGS`, `CARGO_TARGET_*_RUSTFLAGS`,
  `CARGO_BUILD_TARGET`, `CARGO_PROFILE_*`, `RUSTC_WRAPPER` and `RUSTC_WORKSPACE_WRAPPER` that is SET makes the script refuse; so does a cargo configuration file
  with build-shaping keys in `CARGO_HOME` or in a `.cargo` folder above `src-tauri`.
- **Digests are printed as 12 characters** (a longer hex string looks like a key to the chat's DM filter).
- `apps/desktop/scripts/prove-bundle-tools.py` checks how `bundle_tools.py` handles names, plists, searches, Mach-O files and digests. Verify the built bundle separately.

## An update, and what to do when one goes wrong (CL-297 S9c)

**This build does not update itself:** the updater is behind the cargo feature `updater`, which this release leaves off (see "The update" below), so the app never checks, never asks and never replaces itself. What follows is what the updater does once it ships, and what to do by hand if an update of that kind was ever interrupted.

The app asks first and never updates silently. Before it replaces itself it stops its jobs and engine, makes a verified copy of the data in
`~/Library/Application Support/be.ekinsol.crewhub/backup/` (the newest 5 are kept) and keeps a complete copy of the running version in
`backup/previous-app/Crewhub-<version>.app` (one only; if either copy cannot be made nothing is replaced). The copy of the data is made by `copy-data`, a child that
STOPS when its parent goes away: the shell gives it a pipe as stdin (`--parent-pipe`; the kernel closes the pipe's write end when the shell dies for any reason, so the
copier reads EOF), and `--parent-pid` is the second line (the same watcher the engine has). Either way it ends with exit 7, its work folder cleared, and no copy.
macOS has no `PR_SET_PDEATHSIG`; a pipe is what works.

**If Crewhub is gone from your Applications folder after an update was interrupted** (on an APFS disk the updater exchanges the two bundles in one step, so this can
only happen on a disk that cannot; READ tauri-plugin-updater 2.13.2 `swap_bundle`): copy `Crewhub-<version>.app` from
`~/Library/Application Support/be.ekinsol.crewhub/backup/previous-app/` back to your Applications folder, or install Crewhub again from the disk image. Your data is
untouched and a verified copy of it is in `backup/`. A copy that was interrupted is finished at the next start, before anything else starts.

## The update (S9c)

**TASK-4 step A (the coordinator, 10 October): the app WITHOUT updates ships first.** Everything below is compiled in ONLY with the cargo feature `updater`
(`src-tauri/src/updater.rs`, `src-tauri/src/updateflow.rs`, the optional `tauri-plugin-updater` and `rfd`), which no release turns on yet: a release bundle
holds none of it, its sidecar is started with `--updater off`, the status page says "Updates are off: this build has no update key.", and a pending
`update-pending.json` or a `backup/.work` is left alone at start (one log line). The `copy-data` mode ships in the sidecar; the app without updates never calls
it. What stays outside the feature: the stack lock (`stack.rs`) and its token on every start and stop, `check-schema` before the sidecar starts. The lab builds
the updater with `build-app.sh --kind lab --with-updater` (or an update build); `--sign-update` is refused until step B.

`src-tauri/src/updater.rs` defines the update steps and their order. `src-tauri/src/updateflow.rs` runs them in the shell.

- **Only Rust calls the updater.** `tauri-plugin-updater` is registered only when the build's config has a `plugins.updater` section (its public key): the
  checked-in config has none until the owner's real key exists, so such a build does not check. The window keeps NO capability and there is no `withGlobalTauri`
  (the plugin's global API script is then never injected). The question is a native `rfd` dialog ("Update" / "Later"), not `tauri-plugin-dialog`.
- **A build without an update key** (no `plugins.updater`) never checks AND says so: the boot line `update: this build has no update key: updates are off`, the
  sidecar's `serve --updater off` (the status page Settings > Background jobs then prints "Updates are off: this build has no update key."), and the menu item
  answers the same sentence. A build with one starts the sidecar with `--updater on`.
- **When:** 60 s after the first health, every 6 hours, and Crewhub > Check for updates... "Later" is not asked again by the timer until the next start. One
  check at a time (a guard gives the flag back, also on a panic); a second one is told "A check is already running.".
- **The order:** download and verify in memory (size cap 300 MiB on the announced length and on the bytes so far, polled every 10 ms: the download task is
  aborted, so the buffer can pass the cap by what arrives in one poll interval plus one chunk; it is not a hard bound, and the plugin keeps the whole archive
  in memory. The download has its own timeout of 600 s: the plugin's builder timeout covers only the check (its `check()` builds the `Update` with
  `timeout: None`), so the app sets `Update.timeout` itself, and a deadline in the app ends the download task too. A response with NO announced length is
  refused ("the archive has no announced size"): the buffer is bounded by the announced length (at most the cap), and a `Vec` may hold up to about twice that
  while it grows; the plugin has no streaming road at 2.13.2, READ `download` and `download_and_install`), the folder check again, note `downloaded`, take
  the stack lock and stop the jobs and the sidecar, note `copying` (with the shell's pid), `copy-data`, note `copied`, keep the running bundle as
  `<data>/backup/previous-app/<name>-<version>.app` (`ditto` into a `.partial` name, then a rename; BLOCKING: without it nothing is installed,
  `updatekeepfailed`; after the NEXT update's health only the bundle it came from is kept), install, one log line
  `update: installed <v> at <path>; restarting`, let go of the data-folder claim, restart. A failed step installs nothing after it and never restarts: the page
  shows one sentence, by phase (`updatefailed` before the copy, `updatecopyfailed`, `updatekeepfailed`, `updateinstallfailed` after it), and the old stack
  runs again after 10 s.
- **Update addresses.** When updates are enabled, the app checks the endpoints in `plugins.updater.endpoints` in order, one at a time.
  Each check has its own timeout. The app tries the next address on failure, including when a server returns an HTML login page instead of JSON.
  It stops at the first successful check, even if no update is available. The archive URL must pass the checks in `src-tauri/src/updater.rs`.
  The log identifies the endpoint that offered an update with `update: <v> offered by <origin>/<first path part>/`.
- **A folder the app cannot change** (`access(2)` with `W_OK|X_OK` on the bundle's folder and on the bundle: ACLs, flags, a read-only disk image, App
  Translocation) is refused at the offer, before the question, and again after the download: the page word `updatefolder`, nothing stopped. READ 2.13.2:
  the plugin's own answer to such a folder is an AppleScript "with administrator privileges" (a password dialog), which this check keeps away in the ordinary
  case (it cannot be turned off).
- **ONE stack lock** (`updater::Stack`, TASK-3): the only way to start, stop or update the sidecar and the jobs. Every road that starts anything (the first
  start, the wait for the port, the supervisor's spawn and publication, provisioning's helpers, Start again, Use another port) takes it or starts nothing
  (`update: <who>: a start was refused: the stack is held by <what>`); the functions that start or stop take its token. **Start again keeps waiting** (CL-322): a helper that holds
  the lock longer than one 30 s round (`Start again: waited 30 s for the stack lock (held by <what>): waiting on`) does not turn it into a refusal. It makes NOTHING old until it
  holds the lock (the generation is bumped by `stop_children` under it), so a refused or replaced request leaves the running start and its watcher as they were; a watcher's
  check of its generation and its act (the setup code, the navigation: both under the lock) are never split by a restart. It gives up only when a newer Start again replaced it
  (`State.restarts`, bumped by requests only), the app exits, or the update holds the lock. The watcher of a start (its problem pages and its navigation) takes the lock for its own generation too and, unlike the other parts, does NOT give up while the update holds it: the stack an update recovery boots again keeps its new watcher (CL-357). The update holds it from the stop to
  the restart, or through the recovery (the old stack is started under it, then it is released). An update session that ends without a restart (a panic)
  starts the old stack and unlocks the menu itself. The menu items are disabled meanwhile (UI only), and a quit request is prevented while the update holds
  the lock (`update: quit refused: ...`), except the update's own restart. Quit (Cmd-Q) is the app's own menu item calling `exit`: the predefined Quit item
  sends `terminate:`, which ends the app without an `ExitRequested` (tao 0.37). The Dock's Quit, a logout and a shutdown still go through `terminate:` and
  are NOT refused: the copy then stops with the shell (above), and the next start finishes it before anything else starts (`updatecopyresume`).
- **The pending note** `<data>/update-pending.json` (0600, through the claimed folder) is settled at the next start, before the sidecar: the new version logs
  `started after update from <old>` (a later start of a note already announced: `the update to <v> is complete; waiting for health`) and deletes the note
  after health; leftovers of a cut-off keep (`.partial`) are removed at every start by exact name; the first start that announces `updated` first rewrites the note with
  `announced: true`, so a start that never reaches health does not announce again; the old version (the update did not happen), an interrupted one, a foreign, stale or
  unreadable note: logged and deleted.
- **Lab only (feature `lab`, `src-tauri/src/labknobs.rs`):** `CHL_APP_EXIT_AFTER_S` quits after N s; `CHL_UPDATE_ANSWER=update|later` answers instead of a
  person; `CHL_UPDATE_FIRST_CHECK_S` and `CHL_UPDATE_PERIOD_S` shorten the first delay and the period; `CHL_UPDATE_DOWNLOAD_TIMEOUT_S` shortens the download
  timeout; `CHL_UPDATE_TEST_MENU_AT=copy` chooses "Start again" and Quit while the copy runs; `CHL_UPDATE_TEST_RACE=1` begins a delayed start before the
  update takes the lock; `CHL_UPDATE_TEST_PANIC_AT=copy` panics there; `CHL_UPDATE_TEST_EXIT_AT=copy` ends the shell with `_exit` while copy-data runs. A
  release holds none of these names (the bundle search).
- **Newer data:** every start runs `check-schema` before `serve`; exit 3 is the page word `newerdata` and no sidecar (U7). **UNPROVEN:** that an update the app itself downloads starts without
  a dialog for a person who approved the app once (U2; the word stands at the install call).

## The app's own copy before it migrates (CL-248 step 2, S2b)

Every start runs `copy-data --if-migrating` as a short helper under the stack lock, BEFORE `check-schema` and before `serve` (which is what migrates). It copies only when a migration is
pending (see S9b above); the shell judges the answer by exit code AND its fixed line (`sidecar.rs` `judge_copy`): exit 0 with `copy-data ok: ...`, `copy-data: not needed (schema N ...)` or
"nothing to copy" starts the engine; exit 3 is the page word `newerdata`; exit 8 with its `no room: need N bytes` line is `nospace` (the page says how much, rounded up); exit 9 with its
`files gone: N of M` line is `nofiles`; exit 10 with `no database` is `nodatabase` (as is an engine that ends with its own exit 7); every other answer, a stop
or the 15-minute deadline (`START_COPY_DEADLINE` in `main.rs`; `run_mode` ends the copier with SIGTERM, then SIGKILL) is `nocopy`. **No copy, no engine:** nothing migrates and the data stays as it was;
the person presses Start again. There is no "start without a copy".
`nofiles`: all uploaded files that the database knows are missing, or ten or more. Only the menu's Start again is a yes: it passes the number that the page showed (`--without-files N`), every other
start asks again. The copy then writes in `backup/files-gone` which files those are, so the next update with the same ones does not ask; one more does, and so does one that was there again in the
meantime (seen at a start or at a copy). While it runs the window says "Making a safe copy of your data before the update." (the page word `copying`, a progress sentence,
not a problem). It runs BEFORE `check-schema` because `check-schema` opens SQLite read-only and can leave `-wal`/`-shm` beside a closed database, which the copier reads as "the header may be stale: copy" (a copy at every start);
the copier's header read refuses newer data itself. The helper has `--parent-pid` (the sidecar's own watcher, 0.5 s) and is ended by pid at the app's exit like every helper (`HELPER` slot): no new spawn site, no
new cargo feature, nothing of the updater. The answer must be exactly ONE line of the copier's complete grammar (anchored; a forged tail, a prefix or a second line is `nocopy`); a helper's stderr is read through a capped capture like its stdout (64 KiB reach the log, the rest is dropped). The whole start sequence, "Use another port" included (`use_another_port`), runs on a worker thread, never the menu's main thread, so the window stays live while the copy runs. A killed copy's leftover `backup/.work` is cleared (exact names) BEFORE the space check. A copy holds the database and the uploads only, never the app's keys (`<data>/secrets`). **The shell is built on a Mac only**: this change is proved by the Mac lab cases L1 to L9 (the note's section 7).

## What the logs may say (CL-439, from the CL-422 logs read)

**The boundary is where the FILE is written: the shell.** Every log under `logs/` is written by the shell only. The engine, the job supervisor and every short helper are started with stdout and stderr as PIPES, never with the
log file (a test over the shell's source fails if a child is handed anything but a pipe or /dev/null): `sidecar::log_pipe` (and `drain_capped` for the helpers) read each pipe as BYTES and write it through `logscrub.rs`
`LogSink`, which scrubs every LINE before it is written: the home folder becomes `~`, any `/Users/<name>` or `/home/<name>` `<user>`, a macOS temp folder `<tmp>`, a line is cut at 1600 bytes; the matching is on BYTES, so a path
that is not UTF-8 cannot leak a suffix. A line it cannot check (an over-long one that does not fit its 8 KiB buffer, an error, a caught panic) becomes ONE fixed text, `log line removed: it could not be checked`: the log stays complete
and is never raw. The shell's own notes, its stderr copy and the panic line pass the same scrub (`scrub_line`). An outside link the person clicked is logged by scheme, host and port only (`links::described`); a page of the app's
own window by its origin and first path segment only (`links::window_described`, e.g. `http://127.0.0.1:8091/p/…`): never a path to a private repository, a project slug, a ticket key, a query or a fragment.
**Slow disk, shutdown, caps (outside review round 2):** a pipe's reader never waits for the disk (the child behind the pipe would): it hands scrubbed chunks to a bounded queue and a writer thread; when the queue is full it keeps draining,
counts what it cannot queue and writes ONE line `N log lines dropped: the disk was slow` when there is room again (lines already queued are never dropped). `join_log_pipes` waits (2 s at most) for the threads when the stack stops, so
the last lines and a partial last line are written scrubbed. Past the 64 KiB helper cap the log gets ONE line `helper output cut: over 64 KiB`, never a silent cut. The home folder is replaced only on a path boundary (`/Users/pat`
is not the start of `/Users/patrick`). **The jobs:** host-watch, postman-watch and team-probe are started by the supervisor with PIPES too; the supervisor process reads them as bytes through the Python byte scrub
(`logscrub.LineScrubber`, `pump`: the same rules, and a job's uncaught traceback keeps its frames but a foreign exception's message becomes its class name) and writes the job's log itself.
**The shell's own exception-text rule (CL-450):** `logscrub.rs` `LineScrubber` also applies the Python writer's traceback-block rule, so a foreign message that reaches a pipe is caught here too: after a `Traceback (most recent call last):` line (also behind `ERROR:    ` and `ERROR:uvicorn.error:`) the exception line keeps its class name only, and the lines of a multi-line message are dropped up to the next log record. It is a net: the engine's Python already writes class-only tracebacks at the source.
**Second net (Python):** `crewhub_loops/logscrub.py` is installed around `main` in the script entry when stderr is a file or a pipe (not a terminal): the same rules on stderr, and a logged traceback keeps its frames but a FOREIGN
exception's message is only its class name (ours too: a `PluginError` embeds the text of the error behind it), whoever logged the traceback, also one that arrives as a plain message. stdout is never touched by it (helper answers and the setup code travel on it). The root level stays WARNING: nothing configures
INFO (a test pins it), so no httpx URL line is written. **Never written at all:** what was typed at a failed sign-in, and the account id of a damaged-hash branch (the line is `auth: a failed login`, not even a hash: a
password typed into the id field reaches no log, at any level: tests); **no sentence is built from an exception's text (CL-450):** a log line, a stderr line or a `SystemExit` in the engine names the exception's class (or `exc.status` / `exc.code`), never `str(exc)` (a path, a quoted line of a file, an object name); `tests/test_log_sentences.py` scans the engine for it, with a short list of provably-ours sentences and the terminal commands; the decoder's stderr is its first line with every path-shaped word as `<path>`; team-probe says how many sessions failed, not which.

## The spawn lock (CL-321, found by the Mac lab on 20 October)

macOS has no `pipe2`: a pipe is made with `pipe()` and only then marked close-on-exec with `fcntl`, and Rust's std makes the error pipe of every spawn the same way. A child started on another thread inside that window inherits the new ends, so
the read end of the engine's SECRET pipe could reach a helper. ONE process-wide lock (`sidecar::fork_guard`) is therefore held (a) while the secret pipe is made, flagged and copied (`cloexec_pipe` takes the lock's proof, `ForkGuard`, so the
compiler checks it) and (b) around EVERY process the shell starts: they all go through `sidecar::spawn_child` (the engine, the supervisor, the helpers, the copier, the two `/usr/bin/open` calls and `ditto`); it is held for the fork and exec only, never
while waiting for a child. `guards.rs` reads the text: no `.spawn()`, `.output()`, `.status()` or `libc::pipe(` anywhere else. Every child the shell starts is also `harden`ed (it marks every inherited descriptor close-on-exec in the child before
`exec`), so the window was never a measured leak of the secret to a product child; it was measured in a test, which spawned a plain `/bin/sh` on another thread. Not covered, because they are not in the shell's source: a plugin's own spawn
(the updater's restart, `tauri::process::restart`) and the processes WebKit starts for itself.


## What the page may ask of the app (CL-453 step 2, bridge A)

The page has NO capability (`capabilities/default.json` stays `"permissions": []`), no plugin is registered for it and nothing is injected into a window (`withGlobalTauri` is off). The one way the engine's page asks the app something is a reserved
link, `crewhub-app:<verb>?<query>`: the page navigates to it, the shell's `on_navigation` recognises it BEFORE the link policy (`links::decide`), denies the navigation (the window stays on its page) and parses it against a fixed grammar
(`apprequest.rs`): four verbs, `state`, `ask`, `test` and `notify?k=<kind>&t=<tag>` (the nine server kinds; a tag of letters, digits, `_`, `-`, at most 40), each with the nonce `n=<32 hex>`; nothing else (no other query name, no repeated name,
no fragment, no percent-escape, printable ASCII, at most 160 bytes).

**Who may ask:** the shell cannot see which FRAME navigated, so a request must prove it comes from the top document. When the engine's page has finished loading, the shell's one `eval` (`tell_page_state`) gives the page the state and a per-start
random nonce made in Rust (`getrandom`, nothing from the page); every request must carry the current nonce, and a request without it is refused. A cross-origin frame cannot read the top page's state. The web app renders no frame, object or embed at
all today (`grep` of `apps/web/src`: every `dangerouslySetInnerHTML` is a constant icon table; diagrams are sanitised SVG shown as an image, with `<iframe|object|embed|script|foreignObject>` refused; uploads that look like markup are refused by
`uploads/sniff.py`; user text is structured rich text, not HTML), so no frame could ask; the nonce keeps it so if one is ever added. A request is also honoured only while the window shows the engine's own page.
**The decision** is one pure function, `apprequest::decide(source, parsed, nonce, rate)`, in that order: source, then the grammar, then the nonce, then the rate (at most 5 at once and one more every half second); a refusal costs no token. A
refused request is COUNTED, never logged one by one: at most one summary line every 10 s (`N app requests refused in S s (...)`). An accepted one is logged by verb (for `notify` also the kind); never the link, the nonce, the tag or any text.
**The answer** goes back by `eval` of a script built in `apprequest.rs` from a fixed state word (`unavailable | not_asked | authorized | provisional | denied`) and the nonce, as a call of ONE private callback the page defines once at load (`window.__crewhubApp('state', word, nonce)`: no event is dispatched, so no other script can listen for the nonce); no text of the page ever reaches
`eval`. That event, sent at each load of the engine's page (`on_page_load`, only for the engine's own address), is also how the page knows it is inside the app window, so it never sends a request from a plain browser. **The native side (step 2b, `notify.rs`):** one worker thread makes every call into macOS (they block: the permission prompt waits for the person) through the crate `mac-usernotifications`, pinned `=0.3.1` and macOS only (MIT OR
Apache-2.0; it and its one new dependency `futures-timer 3.0.4` have no build script; `Cargo.lock` was made with `cargo update --workspace` in a scratch copy and checked: two new packages, plus the dependency edges their features switch on in
`objc2-core-foundation` and `objc2-user-notifications`). `UNUserNotificationCenter` gives the real authorization (`state`: `not_asked | authorized | provisional | denied`; `unavailable` without a bundle identifier or when macOS refuses), the one
permission prompt (`ask`, the first time only) and the delivery (`notify`, `test`). NOT `tauri-plugin-notification`: on desktop that plugin answers "granted" without asking macOS and injects a script into every window. The body of a
notification is built in Rust from fixed words by kind (`apprequest::label`); nothing of the page is in it, and the log has `notification: posted|not posted kind=<kind>` only.

## The listening socket and the setup code (TASK-4 steps A2 and A3)

The shell binds `127.0.0.1:<port>` itself and hands the LISTENING socket to the sidecar as descriptor 3 (`serve --listen-fd 3`), then KEEPS its own copy of it (CL-333, `src-tauri/src/hold.rs`): there is no moment in which another local process could take the port and answer the shell's health and setup probes, and none after the engine dies either (the port keeps listening with nobody accepting until the problem page replaces the load). **A port the app has held is never released while it runs**: "Start again" hands a duplicate of the same socket to the new engine, and "Use another port" starts the engine on the new port and KEEPS the old one too (nobody accepts there; the old document's late requests land on the app's own socket, never on another program's), until the app ends. **At most 5 ports are held in one run** (the first port counts; CL-402): at five, "Use another port" is refused and its menu item is disabled with a sentence that says to quit and reopen Crewhub (also after an update unlocks the menu), and what is held stays held (each port costs a descriptor and a backlog). The limit lives in `Hold::keep`, the one place that inserts: a start that names a sixth, new port is refused too (the page word `portbudget`); the switch decides under the stack lock, before any setting changes or the engine stops. `check_engine` accepts only the engine's CURRENT port and only a port the app holds, proof or not. The sidecar adopts the descriptor only if it is an IPv4 TCP socket bound to exactly `127.0.0.1:<--port>` and then makes sure it listens with `listen()` (macOS cannot be asked `SO_ACCEPTCONN`: the answer is ENOPROTOOPT); anything else is refused (exit 2). A start from a terminal or a test has no `--listen-fd` and binds its own port. Helpers that run under the stack lock (`check-schema`, `setup-code`, `install-command`, `provision`) have a time limit and are ended by the shell at exit; a spawn and the registration of what it started happen in one section that the exit road waits for.

The setup code the window receives in the address fragment lives ten minutes and works once; EVERY start of `serve` drops an outstanding code before it listens (log line `serve: an outstanding setup code was dropped`), so a code that was ever shown is worthless after the program that showed it is gone. What this does not authenticate is the document itself: the window loads the app from `127.0.0.1:<port>`, which is why the shell checks that its child is alive and proves itself (CL-321) before it hands the window the address, and why it keeps the port itself (CL-333): WebKit's own load happens after those checks, and only the engine this app started can answer on a port nobody else can bind. **What is left, said:** a load that was queued in the port's backlog when the engine died is answered by the NEXT engine (the same app's); old ports stay bound (one descriptor each) until quit, so a person who changes the port many times holds many; and a program that already held the port BEFORE the app started makes the start fail (the port wait, then the problem page); an attacker who is root or the same user with debug rights on the app is outside this line.

## The app's own keys folder and who its command is (CL-335, closes CL-326)

The app's keys (the agents', the host's, the admin key of the assistant, the plugin-secrets key) live in `<data folder>/secrets` (0700), ALWAYS, recorded once in
`<data folder>/keys.json` (0600, one name, published whole by a link: a record that names any other path, is a link, has another mode or a second name is refused with
nothing changed). The old shared folder `~/.config/crewhub-loops/secrets`, which a checkout install also uses, is never read, written or deleted by the app, and
`CREWHUB_SECRETS_DIR` of a person's shell does not decide (CL-326). An app that had keys there provisions fresh ones in its own folder: agents get a SECOND live key
(the old registration stays live until the owner revokes it in Settings; its file is never touched); the host key is the exception - a host with a live key under the
same label refuses a new one, so `provision` says `attention` for it until the owner revokes the old host key in Settings.

The app's command (`crewhub`) in a person's shell takes its admin identity from the app's database: the crewhub lead, and the herdr session the owner chose when naming it;
`CREWHUB_ADMIN`, `CREWHUB_SECRETS_DIR` and `CREWHUB_HERDR_SESSION` of that shell are ignored. No assistant named yet: "Name your assistant first: in the app, Setup, step Your
assistant. Then run crewhub setup again." An agent's pane keeps its own identity only if the app started it: `agent start` writes `<data>/runtime/panes/<agent>.json` (0600; a name and herdr pane ids, no secret; one record per agent, a new start replaces it, `agent stop` removes it) and the app's command honours `CREWHUB_AGENT` only in a process whose `HERDR_PANE_ID` (set by herdr in every pane) is in that record; a `CREWHUB_AGENT` exported in an ordinary terminal is dropped like `CREWHUB_ADMIN`. A pane that carries another keys folder than the recorded one is refused with one sentence ("this pane was started before the app moved its keys: start it again"). Honest limit: this stops a forged `CREWHUB_AGENT` in an ordinary terminal; a deliberate reader of the same user could also read the key files.

Every road of the app's command passes the same rule before anything runs (`app_defaults` in `entry.py`): the `cli` mode, the whitelisted `crewhub.py` script and the jobs.
`CREWHUB_SECRETS_DIR` is always the recorded folder, whatever was exported. A JOB is recognised by a credential, not by its parent: at every job start the supervisor makes 32
random bytes, hands them to THAT job over an inherited pipe (`CHL_JOB_CRED_FD`) and records only their sha256 under the job's name in `<data>/runtime/jobs.json` (0600,
rewritten whole, one job's entry replaced at a time). The job's identity is decided by its MODE (postman-watch is postman, team-probe is team-probe, host-watch presents the host
key), never by `CREWHUB_AGENT`. The postman's one helper call (`crewhub deliver next`, a fixed argv) is run IN the job's own process, so no child ever receives the credential; a pane's shell or any other process a job starts gets nothing.
A job started by hand, or with a stale record, refuses ("this job is started by the app's supervisor"); a `CREWHUB_AGENT` without a pane record or a credential is dropped.
Honest limits: `HERDR_PANE_ID` is checked, not authenticated; a process of the same user can read a job's memory or descriptors.

## Sharing the app over Tailscale (CL-347)

The app's engine listens on `127.0.0.1:<port>` only, and its Host/Origin guard lists loopback names only. `tailscale serve` passes the client's Host header through, so a Host cannot tell a tailnet
client from the shell (the outside review, round 1, P1). What does tell them apart is the SOCKET a request came in on (`scope["server"]`, set by the server from the listening socket).

The owner can therefore allow ONE name, `<machine>.<tailnet>.ts.net` (setup step "Tailscale", behind "Show me how"; `PUT /api/desktop/sharing {"host": ...|null}`, the owner's signed-in session with an Origin;
`GET` is the owner's session too; the desktop app only, a server has no such route), and the app opens a second listener, the **sharing port** (the app's port + 1, `127.0.0.1` only, `sharing_port.py`):
- it is open ONLY while a name is stored and setup is closed (an account exists); it is not opened at start while setup is open; switching sharing off closes it AT ONCE (no new connection, open ones aborted);
  if the port is taken by another program, switching on answers 409 and nothing is left half on;
- on it the Host must equal the shared name and an Origin only `https://<that name>`, else 403; the proof (`/api/desktop/proof`) and setup (`/api/setup/*`) routes do not exist there (404);
- the main port refuses the shared name and stays the ONLY road of the window and of the proof; `tailscale serve` points ONLY at the sharing port (the step shows its number).
`public_url` (links in messages) becomes `https://<name>` while sharing is in force and goes back the moment it is off. The sign-in cookie is `Secure` for a request that came in on the sharing port
(`CHL_COOKIE_SECURE=auto`); a cookie set on the main port is host-only: plain there, never sent to the Tailscale name, so the other device signs in again. Tailscale Funnel is never part of it (the step says "never").
A device on the tailnet that guesses wrong passwords slows the owner's own sign-in (the pace is per account): said in the step.

## The build's private temp folder (CL-323 a, CL-361)

`build-app.sh` and `build-sidecar.sh` make a temp folder of their own (`build-tmp.sh` calls `build_tmp.py make`): `<the platform's real temp folder>/crewhub-build.<six letters or digits>`, mode 0700, with a marker file `.crewhub-build-owner` inside that holds a random 128-bit token.
They point `TMPDIR` at it for the tools they run, and remove THAT folder when they end, by an EXIT trap (`build_tmp.py clean`).
An inherited `TMPDIR` is never trusted, never used and never deleted. The path and the token are held in variables the script assigns itself from the helper's answer (an inherited variable of that name is dropped) and makes read-only at once. (History: an earlier
attempt verified an inherited `TMPDIR` by its prefix and deleted it, so a path with `..` in it deleted a real folder; the next one compared the folder's device and inode with what `mktemp` gave.)

**What proves a folder is the one this run made is the token, not its name, owner or inode number** (CL-361): a folder that is removed and replaced can get the same inode number back, and a path can be swapped between a check and an `rm`.
`clean` opens the folder ONCE (no link followed), checks owner, mode and the token ON THAT DESCRIPTOR, and removes the children relative to the descriptor, so a swap of the path after the open changes nothing about what is deleted, and a folder that never got the
token (a recycled inode included) is left alone with one line on stderr. It never enters or deletes anything on another device or a mount point (`O_NOFOLLOW` stops links, not mounts): each child folder is opened relative to its parent and its `st_dev` compared with the made folder's, and on Linux the folder is also left if `/proc/self/mountinfo` names it (a bind mount on the same device); such a child is named in one line and the folder is not removed. The token is read from stdin, never from the command line (`ps` shows that to other accounts), and a cleanup helper that fails is reported in one line (the folder stays). The only step that goes by name is the last one, `rmdir` of the by then empty folder: it can only remove an EMPTY folder, so a replacement that holds anything survives.
**The base (CL-368)** is the platform's REAL temp folder, chosen by `/usr/bin/uname -s` (an absolute program, nothing from the environment): macOS `/private/tmp` (there `/tmp` is a link, and a link is refused), Linux `/tmp`, any other kernel refused. It must be a real folder, not a link, sticky or ours, and that one string is used everywhere (the checks, the helper, the marker, `TMPDIR`); a link named by a caller stays refused. The kernel name can be faked only through a test seam (the second argument of `build_tmp_make`), which the build scripts never pass.
Needs `/usr/bin/python3` (the build needs it anyway). The Mac proof of the helper is a later lab task.

A start with exported functions or `BASH_ENV` outside the entry described in "The one entry" is outside this protection: the protected road is that entry only.

## The one entry (CL-323 b)

```sh
/usr/bin/env -i HOME="$HOME" [BUILD_APP_KEY_PASSWORD=...] /bin/bash --noprofile --norc apps/desktop/scripts/build-app.sh --kind lab|release --out DIR \
    [--tag vV (needed for release)] [--cache DIR] [--cargo-home DIR] [--tool-dir DIR]...
/usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc apps/desktop/scripts/build-sidecar.sh [--out DIR] [--cache DIR] [--tool-dir DIR]...
```

- **The environment must be exactly the fixed list**: `HOME` (absolute folder), what bash adds itself (`PWD`, `OLDPWD`, `SHLVL`, `_`), Apple's `__CF_USER_TEXT_ENCODING`, and for `build-app.sh` only `BUILD_APP_KEY_PASSWORD`.
  An environment that holds any other NAME (`PATH`, `TMPDIR`, `UV`, `PYTHON*`, `CARGO_*`, `RUSTFLAGS`, `APPLE_*`, `CC_*` ...) is refused with exit 2 and a sentence naming the extra names, before anything is built.
  There is no marker to forge and no list of bad names to get wrong: only a list of good ones.
- **What the fingerprint does and does not do** (one sentence): it catches INHERITED VARIABLES (any name outside the list above, so a stray `PATH`, `TMPDIR`, `UV`, `CARGO_*`, `RUSTFLAGS`, `APPLE_*`), but it does NOT catch exported functions, `BASH_ENV`, or an already clean environment started outside the entry, because a function or a startup file runs before the script's first line.
- **The only protected road is literally** `/usr/bin/env -i HOME=... /bin/bash --noprofile --norc build-app.sh ...` (an absolute `env`, because the `env` of an interactive shell can be a function too). A start outside that road, with exported functions or `BASH_ENV`, is outside the protection. The scripts do not try to defend against functions from the inside (a text guard keeps the check's block to the `/usr/bin` tools; nothing more is promised).
- **Tools come from fixed places, not from the environment**: `/usr/bin/python3` for the helper scripts; `uv`, `python3.13`, `node`, `npm`, `cargo` are looked for in the `--tool-dir` folders, then `~/.local/bin`, `~/.cargo/bin`,
  `/opt/homebrew/bin`, `/usr/local/bin` and the python.org 3.13 framework; the build's `PATH` is the system folders first and then those, so nothing of the person's shadows `/usr/bin`. `UV` and `PYTHON313` are no longer read;
  `UV_NO_CONFIG=1` keeps a user-level `uv.toml` from redirecting the package index; `CARGO_HOME` is `--cargo-home` or `<cache>/cargo-home`, never inherited. `build-app.sh` starts `build-sidecar.sh` through the same entry.
- **What this is, honestly**: protection against ACCIDENTAL inheritance (a shell that exports `CC`, `RUSTFLAGS`, `PYTHONPATH` or a function for some other reason). It is not a defence against a hostile account of the same user:
  what runs before the first line of a script (a replaced `/bin/bash` or `/usr/bin/env`, a user-level file such as `~/.pydistutils.cfg`) is out of its reach. **A release is built only on the clean lab Mac.**
- **Not checked off the Mac**: that Apple's `/usr/bin/env` adds nothing besides `__CF_USER_TEXT_ENCODING` to an `env -i` start, (and which names macOS's bash 3.2 adds on its own). The first Mac
  build through the entry shows it; a different name on the list is the fix, never a weaker check.
