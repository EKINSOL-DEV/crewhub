# Install locally on Linux or macOS

Choose the macOS login service at a fixed revision or run the current
**develop** branch in your terminal on macOS or Linux. Both install the
browser app and API. Install Git and `curl` first.

On macOS, the current source installer also uses `/usr/bin/python3` from
Apple's Command Line Tools before it provisions the application runtime.
It publishes a new checkout with an exclusive rename. If another directory
appears at `source/`, or the system or file system lacks this operation,
the installer stops and leaves the destination alone. Linux keeps the
existing move and post-move checks.

The installer reuses suitable versions of Node.js/npm and uv on your PATH.
If needed, it downloads uv 0.12.16 and Node.js 24.21.0
into its own directory. uv supplies Python 3.13 if needed. No sudo,
Docker, shell-profile changes or global npm/Python packages are required.

The installer supports macOS and glibc-based Linux on x86_64 or ARM64. The first
build can take several minutes. Windows and Alpine/musl are not covered.

## Network access and verification

The source installation commands download scripts over HTTPS from
`raw.githubusercontent.com`. They disable curl's default configuration
file with `-q` and do not follow redirects.
Git fetches the source from `github.com/EKINSOL-DEV/crewhub`. With `--commit`,
the installer disables Git redirects and checks the exact commit ID.

For missing uv and Node.js runtimes, the installer handles up to five redirects
itself. It checks each HTTPS destination before requesting it and verifies the
archive against an embedded SHA-256 digest before unpacking it.

| Runtime | Allowed hosts at each step |
| --- | --- |
| uv | `github.com`, `release-assets.githubusercontent.com`, `objects.githubusercontent.com` |
| Node.js | `nodejs.org` |

uv uses an available Python 3.13 or selects and verifies a Python download
from GitHub release assets. Python packages come from `pypi.org` and
`files.pythonhosted.org`. The first `uv sync --locked` installs dependency wheels
from `services/api/uv.lock`, including the `build` group with Hatchling. The
second builds the project with `--no-build-isolation` so it uses that locked
backend. The API installation is non-editable. After changing API code,
stop the server and rerun the installer to rebuild it. For live editing,
follow [Build from source](build-from-source.md).

npm downloads packages from `registry.npmjs.org` using
`apps/web/package-lock.json`. These checks rely on the tools already on PATH.

The installer disables npm audit submissions, funding prompts and update
notifications, and ignores npm user/global configuration. It does not send
CrewHub telemetry. Service readiness requests go directly to loopback with
proxies and redirects disabled. Agent integrations configured later have their
own network behavior.

## macOS background service

For a new installation, sign in to the Mac desktop and run the command below.
It builds the app and starts it now and at login. Both source installers
use `~/.local/share/crewhub-source` and port `8091` by default.
If you already have a source installation, read the
[migration instructions](install-macos-service.md#updates-and-removal) first.

```sh
curl -q -fsS --proto '=https' https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/ce9fee6ece219f00faed37debd238139aa4e6bb3/scripts/install-service.sh | sh
```

Open [http://127.0.0.1:8091/setup](http://127.0.0.1:8091/setup) and use the
code from Terminal to set up **admin**. Follow the
[service guide](install-macos-service.md) to stop, restart or remove the service.

## Install and create your account

For a foreground installation on macOS or Linux, download and inspect the
installer before running it.

```sh
curl -q -fsS --proto '=https' https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/develop/scripts/install-source.sh -o install-source.sh
less install-source.sh
bash install-source.sh
```

Wait for `Application startup complete`, then open
[http://127.0.0.1:8091/setup](http://127.0.0.1:8091/setup). Copy the **Setup code**
from your terminal, enter **admin** as the user name, and choose a display name
and password. The code is valid for 24 hours and works once. It is never put in
a URL or saved as plaintext. After account setup, complete the on-screen lead-naming step. Then create a
project from **Projects** and add your first ticket. Naming the lead does not
start an external agent process.

To choose a different account ID, port or installation directory on first install:

```sh
bash install-source.sh --owner admin2 --port 8092 --dir ./crewhub
```

Use a short path: the full socket path (`<directory>/run/api`) must be less than
104 bytes. The installer refuses an unrelated existing directory.
It also refuses paths with a `..` component. `--no-start`
installs and builds without starting the app. `--commit <40-character SHA>`
fetches and verifies an exact source commit. An existing pinned checkout must
match that commit and have no source edits. To choose another branch or tag for
a new foreground installation, use `--ref <branch-or-tag>` with the installer
from the same ref. The macOS service entry point accepts only immutable commits.

## Start, stop and recover

For a foreground installation, keep the terminal open while the app runs.
Stop it with **Ctrl+C** and restart with the following command.

```sh
~/.local/share/crewhub-source/crewhub start
```

Use your custom directory instead if you passed `--dir`. A second server on the
same port is refused before changing the setup code. If setup is unfinished,
starting again prints a new code and invalidates the previous one. To issue one
explicitly:

```sh
~/.local/share/crewhub-source/crewhub setup-code
```

If you forgot your password, stop the server and run:

```sh
~/.local/share/crewhub-source/crewhub users set-password admin
```

Use your chosen account ID in place of `admin`. The command prompts for a new
password. Restart and sign in again.

If the port is occupied by another application, stop CrewHub, change `port` in
`~/.local/share/crewhub-source/config.json`, and restart. Open the corresponding
`http://127.0.0.1:<port>` URL. Keep the saved `owner` unchanged after setup.

A failed download or build exits with an error. Re-run the installer with the
same `--dir` to retry; it reuses the checkout and keeps configuration and data.
An incomplete Git clone must be moved aside at `<directory>/source` first.
If the disk was full during the first installation, `config.json` can stay behind empty, and the
installer then refuses. Remove that empty file and run the installer again.
On macOS the current checkout checks for a loaded service, an active smoke
lock and a multiply linked service log before replacing dependencies, web
assets or the launcher. Older checkouts run their original stopped check.
After `crewhub service stop`, you can retry with `--service` even if the
service log, command lock or orphan record remains. If a smoke claim or
its lock is present, let the smoke check finish and verify the claim is
cleared before retrying. If the virtual environment is missing, see
[stopping the service with system Python](install-macos-service.md#stop-without-a-virtual-environment)
before retrying. Keep the installer and source revision together.
An installation interrupted by a power failure may leave `.install-lock`:
remove that **empty directory only after checking no installer is running**.

**Each run of the installer makes the program again.** A package that you put into CrewHub's own
Python environment by hand, a changed file in the built web app and a change in the start file
`crewhub` are then gone. Your data, `config.json` and `source/plugins` stay.

Re-running does **not** update Git or switch versions. For an intentional update, stop the app and
back up as below. On a Mac with the background service, the installer refuses while the service is
loaded, also after a half update and a new login: run `~/.local/share/crewhub-source/crewhub service
stop` first, and give the installer `--service`.

On the default `develop` branch, get the new version and run its installer:

```sh
git -C ~/.local/share/crewhub-source/source pull --ff-only
bash ~/.local/share/crewhub-source/source/scripts/install-source.sh
```

An installation pinned with `--commit` uses a detached checkout. Fetch and check out the new
reviewed commit explicitly, then rerun the installer with its full SHA. Schema migrations may
prevent downgrades. To roll back, restore a matching backup and source version together, and first
[copy the uploaded files](#when-an-update-stops-halfway): an older version removes attachments that
the older database does not know.

**Before it changes anything, the installer checks the plugins in `source/plugins`.**
If one does not fit the new version, it stops and names it. The installed program and
your data are as they were, but `source/` is already the new version, so CrewHub
refuses to start until you did one of these:

- **Go back.** The message shows two commands: one checks out the installed commit, the
  other runs the installer of that version. Run both, and do not start CrewHub between
  them. At the first update with this installer the commit is not recorded yet; the
  message then shows how to find it.
- **Go on.** Fix the plugin and rerun the installer. Or rerun it with
  `--leave-out <plugin>`: CrewHub then starts without the plugin and
  [keeps its data](plugins.md#a-plugin-that-no-longer-fits-is-left-out). Give the
  option every time you run the installer, as long as the plugin does not fit.

A pinned installation (`--commit`) must have no changes in `source/`, a plugin of your
own included. With one, rerun the installer without `--commit` after the checkout.

If you went back on the `develop` branch, run
`git -C ~/.local/share/crewhub-source/source checkout develop` before the next update.

### The copy before a migration

When the new version, or a plugin with tables, has to change the database, CrewHub copies the
database first and checks the copy. That happens at the first start, before the server listens. For
1 GB it takes about ten seconds, for 5 GB more than a minute, on a fast disk.

- **Where:** `data/state/backup/before-<n>-migration-<from>-to-<to>-<time>.db`, or
  `before-<n>-plugins-at-<version>-<time>.db`. It holds the database, not the uploaded
  files. The copies of an update that has not ended are one set. When the new version has started,
  they get the name `kept-...`; the last two sets stay, and two copies of each other
  database (the first and the last of its newest set), for when CrewHub started with a new, empty one. Until then the first copy never goes,
  however often a start fails.
- **The installer asks before it changes anything** whether there is room (twice the database, plus
  700 MB for itself and the migration) and whether the database is whole. If not, it stops. The
  installed program and your data are as they were; go back or go on as described above.

**If the database was damaged already,** going back is the safe way. To go on all the same, rerun the
installer with `--migrate-damaged`, or give that word to `crewhub start` or `crewhub service restart`.
The risk: what is damaged can get lost for good, or the migration can fail. It counts for that one
time. The copy is then called `damaged-before-...`. CrewHub never removes such a copy: remove it
yourself when you no longer need it.

**If the first start still refuses,** because the disk filled up after the check or because a
migration failed, the new program is already installed. With the macOS service, first run `crewhub
service stop`: otherwise it tries again and again, and writes to its log each time. Then make room
and start again, or go back:

```sh
git -C ~/.local/share/crewhub-source/source checkout COMMIT
bash ~/.local/share/crewhub-source/source/scripts/install-source.sh
```

`git -C ~/.local/share/crewhub-source/source reflog` lists the commits you had; put the number of the
one before the update in the place of `COMMIT`.

**When the version you had refuses the database** ("made by a newer version"), the program had
migrated already and something after it failed, for example a plugin. Then put a copy back too:
follow the steps under "To go back to a copy" below, and take one of these copies in step 5:

```sh
cd ~/.local/share/crewhub-source/data/state && ls backup
aside=set-aside-$(date +%Y%m%d-%H%M%S)
( cp backup/COPY.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
```

Your database of today is not removed: it moves to `data/state/set-aside-<time>/`. The newer version
needs it when you come back to it. If that folder cannot be made, nothing is moved. **If this stops
halfway, do not start CrewHub and do not give these commands again: move the files in
`set-aside-<time>` back first.**

The message also lists the copies with their times, and gives this command. Take the **oldest copy
that was made after you last used the version you go back to**. After a good start the copies are
called `kept-...`, and going back works in the same way.

## When an update stops halfway

You closed the terminal, the network went away or the disk was full. CrewHub then does
not start, also not at the next login on macOS, and it does not open your data. **Run the
installer again**; the message shows the command. Do the same when `crewhub` does nothing
at all: its file can then be empty. Only `start`, `serve`, `users` and `setup-code`
refuse; stopping or removing the macOS service still works.

Update with the installer in `source/scripts/`, not with a file you saved earlier. If an
update with an older saved installer is cut off, CrewHub may start with a mix of the old
and the new version and change your database without a copy. Do not start it and do not
check out another version: first run the installer in `source/scripts/` to its end.
Stop every `crewhub` command before an update, `users` and `setup-code` too: one that was
already starting when the installer began is not held back. On a Mac a power cut in the first
seconds of an update can lose the note that it began: macOS starts the writing and does not wait.

When the file `crewhub` is gone, the macOS service still starts. Its log then says so, with
the command that makes the file again.

If the installer cannot run now, this copies the database first and then tries to start
what is there:

```sh
~/.local/share/crewhub-source/crewhub start --after-backup
```

If that prints nothing, `crewhub` itself is the broken part. This does the same without it:

```sh
~/.local/share/crewhub-source/source/services/api/.venv/bin/python \
  ~/.local/share/crewhub-source/source/clients/source_runtime.py \
  --root ~/.local/share/crewhub-source start --after-backup
```

If the program is still the old version and a plugin in `source/` brings a new migration, this
start refuses and changes nothing: the old program never changes your database for a newer plugin.
The message names the plugin, and says how to go on or how to go back. Going back works without
a network.

The start can still fail, because the program itself may be incomplete. If it starts, the
database can become the new version, and you may see the old web app until the installer
has run. The message names the copy: `data/crewhub-before-<date>.db`. It holds the
database, not the uploaded files. Every try makes one more copy, and nothing
removes them. Put back the oldest copy that was made after you last used the version you go
back to. A copy that was cut off stays as `data/.copy-in-progress.tmp`; the next try removes
it, and you may remove it when no copy is being made.

**To go back to a copy.** What you did after the copy was made is then gone. Nothing may run
until the last step, `crewhub users` and `crewhub setup-code` neither. In these commands,
replace `COMMIT` and `COPY.db` by your own. Do the steps in this order:

1. Stop CrewHub: Ctrl+C in its terminal. On a Mac with the service, use this, which also
   works when the file `crewhub` is broken, and do not log out before the last step:

   ```sh
   /usr/bin/python3 -E -s -B ~/.local/share/crewhub-source/source/clients/source_runtime.py \
     --root ~/.local/share/crewhub-source service stop
   ```

2. Copy the uploaded files to a safe place. The older version removes attachments that the
   older database does not know.

   ```sh
   cp -Rp ~/.local/share/crewhub-source/data/uploads ~/crewhub-uploads
   ```

3. Find the version you had. It is usually the line below the newest `pull`. Then check it
   out:

   ```sh
   git -C ~/.local/share/crewhub-source/source reflog
   git -C ~/.local/share/crewhub-source/source checkout COMMIT
   ```

4. Run the installer of that version. `--no-start` is important: without it CrewHub starts
   on the database that you are about to replace.

   ```sh
   bash ~/.local/share/crewhub-source/source/scripts/install-source.sh \
     --dir ~/.local/share/crewhub-source --no-start
   ```

   **Go on only when it says `Installed.`** If it stops, solve what it says and run it
   again. Do not start CrewHub: the older version does not refuse a half installation.
5. List the copies, then put yours in place. The database is replaced only when the whole
   copy is there:

   ```sh
   cd ~/.local/share/crewhub-source/data/state && ls ../crewhub-before-*.db
   aside=set-aside-$(date +%Y%m%d-%H%M%S)
   ( cp ../COPY.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
   ```

   The database of today moves to `data/state/set-aside-<time>/` and is not removed. If that folder
   cannot be made, nothing is moved. **If this stops halfway, do not start CrewHub and do not
   give these commands again: move the files in `set-aside-<time>` back first.**

6. Start CrewHub: `~/.local/share/crewhub-source/crewhub start`, in a terminal that stays
   open, or with the service `~/.local/share/crewhub-source/crewhub service start`.

**Do you use Intake? After going back, choose again under After acceptance what requesters see.** When the newer
version had closed Intake because it needs a wider approval, or a check of its storage had failed, crewhub keeps
no record of that. Once Intake is open again, requesters see what was chosen before.

To update again later, first run `git checkout develop` in `source/`: a checked-out commit is
on no branch, and `git pull` then refuses.

## Data, backup and removal

Everything lives under the chosen installation directory:

| Path | Contents |
| --- | --- |
| `config.json` | Owner ID and browser port; no password |
| `data/state/` | SQLite database, including accounts and tickets |
| `data/uploads/` | Uploaded files |
| `run/` | Local agent socket and lock |
| `source/` | Git checkout, Python environment and built web app |
| `tools/` | Downloaded runtimes and dependency caches |
| `crewhub` | Start and account-recovery command |

New data is private to your OS account. Settings inherited from another CrewHub
(`CHL_*`) are cleared by this runner so they cannot point it at another database.
Only `127.0.0.1` is bound. The configured origin must match the browser URL; use
`127.0.0.1`, not `localhost`.

For a complete local backup, **stop the server first**, then copy the entire
installation directory to a private backup location. At minimum retain
`config.json`, all of `data/` and the source commit ID (`git -C <directory>/source
rev-parse HEAD`). Keep a full copy for easiest restoration at the original path.
Copying only `crewhub.db` while the server is running is not a safe backup.

### Putting a backup back

Stop the server first. Move the current `data/` folder aside instead of deleting it, and put the whole
`data/` folder of the backup in its place. Use the source version that belongs to it.

**Do you use Intake? After putting a backup back, do these steps in this order:**

1. Before you start crewhub, remove the file `state/intake-closed`:

   ```bash
   rm -f ~/.local/share/crewhub-source/data/state/intake-closed
   ```

2. List the folder with `ls`: `crewhub.db` is there and `intake-closed` is gone.
3. Start crewhub. In every project with Intake, people from outside now see only the outcome of their requests.
4. Erase again what was erased after the backup was made: those texts are back, and so are the removed files when
   you put the uploads back too. crewhub cannot tell you which ones: only the database that you moved aside knows.
   See [erasing a request](intake-erasing.md).
5. Choose again under After acceptance what requesters see, in every project with Intake. An admin does this.

crewhub notices most copies by itself, but not a whole disk, a snapshot, or a folder that you moved aside and later
move back. So do these steps then too. crewhub also does not notice it when the owner is changed in the settings on
the computer itself and then changed back: choose again yourself under After acceptance.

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
  `STOPPED` at the start and once a week. Put the right database back, or make the empty file `data/uploads/.aside/LET-GO`
  to go on without them: at the next hourly round or start they move to `.aside`, where the 30 days begin.
- **A CrewHub version from before this protection removes such files at its first start.** When you
  go back to an older version, your own copy of the uploads folder is the only protection.

After you put a backup back, look in the log for STOPPED before anybody adds new files. As long as it says that,
crewhub removes no uploaded files: they may belong to the database you had before. Only what a person erases or
removes themselves still goes. Do not add files until you know which database is the right one. The log is what
CrewHub prints in the terminal where you started it; the macOS service shows it with `crewhub service logs`.

What you find afterwards depends on what you put back:

- **The database and the uploads:** newer attachments are only in the folder you moved aside, so keep it.
  An attachment that was deleted after the backup is back: delete it again.
- **Only the database:** newer attachments are protected as above. An attachment that was deleted after the
  backup is in the list again, but its file is gone.

The log is what CrewHub prints in the terminal where you started it. The macOS service shows it with
`crewhub service logs`.

To uninstall, stop the server and remove the installation directory. **This also
deletes all accounts, tickets and uploads**: keep a backup first if you need them.
For a foreground install, no system service or shell profile entry needs removing.
If you enabled the macOS service, run `crewhub service uninstall` using this
installation's launcher before removing its directory.

## Agents and other installation methods

You can use projects, boards, tickets and comments immediately. Agent execution
also needs agent credentials and host/watch processes; this installer does not
start those jobs or install Claude, Codex or OpenClaw. The existing
[agent guide](agents.md) and [CLI guide](cli-user-guide.md) describe those
integration concepts, but some host/service commands there assume a separately
provisioned installation. The local `crewhub` launcher above only supports
`start`, `setup-code`, `users` and the macOS `service` commands.

For live development, use [Build from source](build-from-source.md). Docker
Compose remains an advanced alternative: current files require a Compose version
that supports `build.provenance` (2.39+), an owner ID in `.env`, and appropriate
socket-directory ownership. The one-command route avoids those Docker host
permission requirements.
