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
stop the server and rerun the installer to rebuild it. This rebuild works until
the first update. After an update, changes you make to CrewHub's own code here
are not built. To change CrewHub itself, use [Build from source](build-from-source.md).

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
If an older installer was cut off while it wrote `config.json`, a part of it, or an empty file, can
stay behind. Before there is a database the installer writes it again and says with which owner and
port. Beside a database it refuses: put your own owner ID and port back in that file.
On macOS the current checkout checks for a loaded service, an active smoke
lock and a multiply linked service log before replacing dependencies, web
assets or the launcher. Older checkouts run their original stopped check.
After `crewhub service stop`, you can retry with `--service` even if the
service log, command lock or orphan record remains. If a smoke claim or
its lock is present, let the smoke check finish and verify the claim is
cleared before retrying. If the virtual environment is missing, see
[stopping the service with system Python](install-macos-service.md#stop-without-a-virtual-environment)
before retrying. Keep the installer and source revision together.
The installer refuses while CrewHub runs or starts, while `users` or `setup-code` is still open and
while another installer runs; in the same way these refuse while it runs. After a kill or a power
cut you have to remove nothing: run the installer again. It can say for a moment that another
install is running, until the last program it had started has ended too. A **folder** named
`.install-lock` is of an older installer: remove it **only after checking no installer is running**.
(On a disk that cannot lock, and on a Linux without Python and `flock`, that holds for a file too.)

## Update

**A new version is made beside the one you have. Only when it is whole does CrewHub switch to it.**
Until that moment the version you have stays as it was, whatever goes wrong: no network, a full
disk, a closed terminal, a plugin that does not fit.

1. Stop CrewHub: Ctrl+C in its terminal. On a Mac with the background service:
   `~/.local/share/crewhub-source/crewhub service stop`. The installer refuses while it runs.
2. Make a [backup](#data-backup-and-removal).
3. Update:

   ```sh
   bash ~/.local/share/crewhub-source/source/scripts/install-source.sh --update
   ```

   With the macOS service, add `--service --commit` and the full number of the reviewed commit. For
   another branch or tag, add `--ref` and its name.

**Does it say `unknown option: --update`?** Then your version is from before this way of updating.
[Download the installer again](#install-and-create-your-account) and run that file, with your folder if
you chose one: `bash install-source.sh --update`. The old way also works, this one time. Does Git say
`You are not currently on a branch`, for example after going back to a copy? Then first run
`git -C ~/.local/share/crewhub-source/source checkout develop`.

```sh
git -C ~/.local/share/crewhub-source/source pull --ff-only
bash ~/.local/share/crewhub-source/source/scripts/install-source.sh
```

**Without `--update` the installer does not update.** It then only puts a missing start command or
missing settings right.

### What changes on your disk

At the first update `source/` moves to `versions/<date>-<commit>/`. From then on `source` is a link to
the version that runs, so every path in this guide stays right. `git pull` does not work there any
more: use `--update`.

**Old versions stay, and CrewHub removes none by itself.** The first one is about 600 MB, each next
one about 200 MB. After every update the installer lists them with their size, names what of yours is
only in there, and gives the command that removes one:

```sh
~/.local/share/crewhub-source/crewhub remove-version VERSION
```

It looks again at that moment, with CrewHub stopped, shows what goes and asks for your yes. It refuses the version that runs, a folder that
the installer did not make, and one with work of yours that the present version does not have
(also a commit that stands on no branch, or on one that is gone),
and one that something in a version that stays points into.
Three things it does not look for, and says so before it asks: a file that you only staged once (`git add`) and changed after it,
the text of a tag that you deleted, and your own hooks and settings inside `.git`. Copy those yourself first.
It also does not look at files you put yourself into the built web app, its packages or the Python environment. They are removed with
the version.

The versions share `tools/`: do not empty that folder.

An update that was stopped leaves an unfinished folder in `versions/`. It is never used. The list
says of it "cannot be used to go back", and you may remove it.

### Your own plugins and changes

- **Own plugins** in `source/plugins` come along by themselves. If the new version brings a plugin with
  the same name, the update stops and says so: give yours another name first.
- **Files of CrewHub that you changed, removed or committed:** the first update stops and names them.
  To go on, add `--replace-my-changes`: the new version does not have them, and yours are kept. Later
  updates only say where they are.
- **Changes that you put aside with `git stash push`** stay with the version you had. After an update, `git stash pop` in
  `source` does not find them. Go to the folder of that version in `versions/` and give this command there:
  `git --git-dir=.git-before --work-tree=. stash pop`. Your changes are then in that folder.
- **A plugin that does not fit the new version:** the update stops and names it. Fix it, or add
  `--leave-out <plugin>`: CrewHub then starts without it and
  [keeps its data](plugins.md#a-plugin-that-no-longer-fits-is-left-out). Give the option at every
  update, as long as it does not fit.
- A package that you put into CrewHub's own Python environment by hand does not come along.

### Go back to the version you had

Stop CrewHub first.

```sh
~/.local/share/crewhub-source/crewhub go-back
```

This lists the versions you can go back to, each with its command. That command first says what it
costs, and does it only with `--yes`. If the older version cannot read your database any more, nothing
is changed: it then names the copies of the database that do fit, with the commands. **Save
`data/uploads` first**: an older version can remove files that its database does not know.

**Do you use Intake? After going back, choose again under After acceptance what requesters see.** When the newer
version had closed Intake because it needs a wider approval, or a check of its storage had failed, crewhub keeps
no record of that. Once Intake is open again, requesters see what was chosen before.

You cannot go back in this way when the update says "no way back". That happens when nobody can tell
for certain which version was installed, for example after an older update that was cut off.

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
  installed version and your data are as they were.
- **Then it tries the update on a copy.** It migrates that copy with the program and every plugin,
  and throws it away. If a migration does not work on your data, it stops there and says whose it
  is, while the installed version is still whole. What this cannot see: a plugin whose own code
  fails. With `--migrate-damaged` it does not try.
- **That copy stands in `.downloads.<letters>`** in the installation folder, readable only by you, and
  needs room there for as long as the trial runs: the size of the database, and up to as much again
  for what a migration writes. Without that room the installer stops before it copies. If the
  installer is killed or the power fails, the folder stays, **with your data in it**. The next run
  removes it and says so. One that it cannot be sure of it leaves alone and names: look inside, and
  remove it yourself.

**If the database was damaged already,** going back is the safe way. To go on all the same, rerun the
installer with `--migrate-damaged`, or give that word to `crewhub start` or `crewhub service restart`.
The risk: what is damaged can get lost for good, or the migration can fail. It counts for that one
time. The copy is then called `damaged-before-...`. CrewHub never removes such a copy: remove it
yourself when you no longer need it.

**If the first start still refuses,** because the disk filled up after the check or because a
migration failed, the new version is already in place. With the macOS service, first run `crewhub
service stop`: otherwise it tries again and again, and writes to its log each time. Then make room
and start again, or [go back](#go-back-to-the-version-you-had).

**When the version you had refuses the database** ("made by a newer version"), the program had
migrated already and something after it failed, for example a plugin. `crewhub go-back` then shows
which copy fits, and these commands with the names filled in:

```sh
cd ~/.local/share/crewhub-source/data/state && ls backup
aside=set-aside-$(date +%Y%m%d-%H%M%S)
( cp backup/COPY.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-journal crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
```

Your database of today is not removed: it moves to `data/state/set-aside-<time>/`. The newer version
needs it when you come back to it. If that folder cannot be made, nothing is moved. **If this stops
halfway, do not start CrewHub and do not give these commands again: move the files in
`set-aside-<time>` back first.** Keys, accounts and roles that you ended after the copy was made work
again too: see [putting a backup back](#putting-a-backup-back).

The message also lists the copies with their times, and gives this command. Take the **oldest copy
that was made after you last used the version you go back to**. After a good start the copies are
called `kept-...`, and going back works in the same way.

## When an update stops halfway

**Is `source` a link** (`ls -l ~/.local/share/crewhub-source`)? Then the version you have still works:
start it, or run the installer again. If CrewHub says that `source/` does not exist, the update was cut
off in the middle of the switch: run the installer from the newest folder in `versions/`, and it
finishes it. The rest of this chapter is for an installation where `source` is still a folder.

You closed the terminal, the network went away or the disk was full. CrewHub then does
not start, also not at the next login on macOS, and it does not open your data. **Run the
installer again**; the message shows the command. Do the same when `crewhub` does nothing
at all: its file can then be empty. Only `start`, `serve`, `users` and `setup-code`
refuse; stopping or removing the macOS service still works.

Update with the installer in `source/scripts/`, not with a file you saved earlier. If an
update with an older saved installer is cut off, CrewHub may start with a mix of the old
and the new version and change your database without a copy. Do not start it and do not
check out another version: first run the installer in `source/scripts/` to its end.
When you come from a version before this one, stop every `crewhub` command before the update, `users`
and `setup-code` too: the old ones that were already starting are not held back. On a Mac a power cut in the first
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
   ( cp ../COPY.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-journal crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
   ```

   The database of today moves to `data/state/set-aside-<time>/` and is not removed. If that folder
   cannot be made, nothing is moved. **If this stops halfway, do not start CrewHub and do not
   give these commands again: move the files in `set-aside-<time>` back first.** Keys, accounts and
   roles that you ended after the copy was made work again too: see
   [putting a backup back](#putting-a-backup-back).

6. Start CrewHub: `~/.local/share/crewhub-source/crewhub start`, in a terminal that stays
   open, or with the service `~/.local/share/crewhub-source/crewhub service start`.

**Do you use Intake? After going back, choose again under After acceptance what requesters see.** When the newer
version had closed Intake because it needs a wider approval, or a check of its storage had failed, crewhub keeps
no record of that. Once Intake is open again, requesters see what was chosen before.

To update again later, use `--update`, as in [Update](#update).

## Data, backup and removal

Everything lives under the chosen installation directory:

| Path | Contents |
| --- | --- |
| `config.json` | Owner ID and browser port; no password |
| `data/state/` | SQLite database, including accounts and tickets |
| `data/uploads/` | Uploaded files |
| `run/` | Local agent socket and lock |
| `source` | The version that runs; after the first update a link to one in `versions/` |
| `versions/` | Every version you had, whole: its files, Python environment and built web app |
| `tools/` | Downloaded runtimes and dependency caches |
| `crewhub` | Start and account-recovery command |

New data is private to your OS account. Settings inherited from another CrewHub
(`CHL_*`) are cleared by this runner so they cannot point it at another database.
Only `127.0.0.1` is bound. The configured origin must match the browser URL; use
`127.0.0.1`, not `localhost`.

For a complete local backup, **stop the server first**, then copy the entire
installation directory to a private backup location. At minimum retain
`config.json`, all of `data/` and the source commit ID (`cat <directory>/source/.crewhub-complete`,
or before the first update `git -C <directory>/source rev-parse HEAD`). Keep a full copy for easiest restoration at the original path.
Copying only `crewhub.db` while the server is running is not a safe backup.
The copy also holds the counts of the project roles, with the names of accounts for the last 90 days: keep it as carefully as the folder itself (`permissions-observer.md`).

### When the disk is full

An admin sees a notice on every page when less than 1 GB is left, or less than twice the size of the database. When
the disk is full, who is signed in can still look, but nobody can sign in and no change is saved. What was saved before
stays. **Free some space on the computer itself.** crewhub goes on by itself; a restart is not needed. Did it stop, then
start it when there is room: a start on a full disk ends with a sentence that names the folder.

- **Never remove** `crewhub.db`, `crewhub.db-wal`, `crewhub.db-shm` or `crewhub.db-journal` in `data/state/`: your work is in there. Also
  leave the other files in that folder alone, and the uploaded files in `data/uploads/`.
- `data/state/backup/` holds the copies from before an update (`before-...` and `kept-...-before-...`), your way back.
  crewhub removes its own older copies by itself. Remove one by hand only when you see in crewhub that all your work
  is there and no update is halfway, and keep the newest two. Leave any copy called `damaged-...`, a
  `crewhub-before-....db` in `data/`, and a folder `set-aside-...` or `crewhub-rescued-...`, in `data/state/` or your
  home folder: the only good copy of your work can be in it.
- Begin with what has nothing to do with crewhub: downloads, old logs, programs you no longer use.

An update needs room for a copy of the whole database, more than twice its size. Without that room it stops before it
changes anything.

### When the database file is gone

This is about the moment that `crewhub.db` was removed, moved or replaced **while crewhub runs**. crewhub sees it
within two minutes. It still has the real database open, but only until it stops. An admin sees a notice on every
page, and the log says `THE FILE OF THE DATABASE IS`.

**Do not restart crewhub yet.** crewhub saves a copy of the database, which it still has open, in a new folder
`crewhub-rescued-<time>` (UTC) in `data/state`. It writes over nothing. As long as the notice is there, a newer copy
follows every 15 minutes, and the newest two stay. When the disk is full, crewhub tries your home folder, and otherwise the notice says
that nothing could be saved: make room, and wait for the next try.

1. Let nobody work in crewhub any more, and wait for the next copy. The notice says how old the newest one is.
2. Stop crewhub: Ctrl+C in its terminal, or `~/.local/share/crewhub-source/crewhub service stop`.
3. Put the newest copy in place. What stands there now moves to `set-aside-<time>` and is not removed. The old
   `crewhub.db-wal` and `crewhub.db-journal` must go too: they belong to the file that is gone.

   ```sh
   cd ~/.local/share/crewhub-source/data/state && ls -d crewhub-rescued-*
   aside=set-aside-$(date +%Y%m%d-%H%M%S)
   ( cp crewhub-rescued-TIME/crewhub.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-journal crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
   ```

4. Start crewhub again.

The copy holds everything up to its own time. Uploaded files are not in it: they stay in their own folder. If the
uploads are gone too, take them from a backup. Look around in crewhub before you remove the other `crewhub-rescued-...`
folders: crewhub does not remove them after this.

**Was it moved by mistake?** Then you can also move `crewhub.db`, with `crewhub.db-wal`, `crewhub.db-shm` and `crewhub.db-journal` when they were
moved too, back to its place while crewhub still runs. The notice then goes away by itself.

crewhub does not see it when somebody writes over the inside of the file (`cp other.db crewhub.db`): that damages the
database. Stop crewhub first, always, before you put a database in its place.

### Putting a backup back

Stop the server first. Move the current `data/` folder aside instead of deleting it, and put the whole
`data/` folder of the backup in its place. Use the source version that belongs to it.

A backup knows nothing of what happened after it was made. Keys, accounts and roles that you ended since then work again after a restore: end them again before you let anybody back in. What you switched off since then is on again too, also a plugin that listens. Only the database you have now knows which ones, so keep it, even when it looks broken. If crewhub still starts, first write down which ones you ended: Settings shows ended keys and switched-off accounts. For roles and agents, write down who and what there is now. After the restore, whatever is there but not on your list was ended or removed later: end it again. A key or an account made after the backup is gone, so make it again.

After you put a backup back, the database you had is `state/crewhub.db` in the `data` folder you moved aside: keep that whole folder.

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

### Is your work gone?

crewhub runs, but asks for a first account while your work was here before? Do not create one yet. Stop it: Ctrl+C in its terminal, or
`~/.local/share/crewhub-source/crewhub service stop`.
Then do step 3 of [when crewhub does not start because its database is not there](#when-crewhub-does-not-start-because-its-database-is-not-there): it says which copy to put back, and how.

The setup page names the day (UTC) of the newest copy of your earlier database. Take that one: a newer copy can be of the empty database.

### When crewhub does not start because its database is not there

The log then says `crewhub ran here before, but its database is not there`, and where it looked. crewhub does not begin
with an empty database by itself, because new work would then go into the wrong one. Nothing was changed. The command
that starts it says the same. The log is what crewhub prints in its terminal; the macOS service shows it with
`crewhub service logs`.

1. **Is a disk not connected?** Connect it. Then start crewhub again; the macOS service tries again by itself.
2. **Was the file moved?** Put `crewhub.db` back, with `crewhub.db-wal`, `crewhub.db-shm` and `crewhub.db-journal` when they were moved too.
3. **Is it lost?** Then the newest copy has to go in its place. Look first in `data/state` and in your home folder for a folder
   `crewhub-rescued-...`: crewhub saved that itself, so it is usually the newest. Is there none, then
   [put a backup back](#putting-a-backup-back), or take a copy from before an update out of `data/state/backup`.

   Put a single `.db` file in its place only with the commands of step 3 in
   [when the database file is gone](#when-the-database-file-is-gone), with the name of your copy in them. They first move
   aside what is left of the old database: a copy beside an old `crewhub.db-wal` or `crewhub.db-journal` gets damaged. Is the file called
   `damaged.db`, then that copy is damaged: take another one first.

Never remove a `crewhub.db-wal` or `crewhub.db-journal` that is left: you can need it for your last changes. Those commands move it aside. Does the log say that crewhub **cannot see
whether** its database is there? Then the database does not have to be gone: a disk is away, or crewhub may not read the
folder. Solve that first.

**Does crewhub still run while the file is gone? Do not restart it first.** It still has the database open until it stops:
see [when the database file is gone](#when-the-database-file-is-gone).

The log says all this once, and then at most one short line an hour.

**How it knows.** As soon as there is an account, crewhub writes a small note in the installation folder, beside
`config.json`: where the database is, and since when. There is no secret in it. When it cannot be written, crewhub works
all the same and says so in the log.

### Beginning anew

Only when you really want to begin with nothing: no projects, tickets or accounts. Stop crewhub, and give this command in
a terminal. It says what it will do and asks you to type `BEGIN ANEW`:

```sh
~/.local/share/crewhub-source/crewhub begin-anew
```

Nothing is thrown away. What is left of the old database moves to `data/state/before-anew-<time>`, the uploaded files to
`data/uploads/before-anew-<time>`, and the copies in `data/state/backup` stay. crewhub does not remove these folders: you
do, when you no longer need them. Is the folder `data/state` itself gone, then make it first. Then start crewhub and
create your account again.

### Uninstall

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
