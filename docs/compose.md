# Run crewhub with Compose

Run the API and web containers from a clone of this repository, with `compose.yaml` and the
local overlay `compose.local.yaml`. You need Docker with Compose 2.39 or newer.

For a local installation without containers, see [Install locally](install-source.md). For
development with hot reload, see [Build from source](build-from-source.md).

**If crewhub already runs on this machine with Compose**, read this first. Use your own project
name, your own env file, your own `CHL_STATE_HOME` and your own port in every step below, never
the existing ones. Otherwise the steps overwrite its env file, change the owner of its data, or
rebuild and restart it. The commands below use the project name `crewhub-loops` and the paths of
a first install: replace them.

Run every command in a shell where no `CHL_` variable is set: an exported value wins over the
env file. This prints nothing in such a shell:

```sh
env | grep '^CHL_'
```

## 1. Clone the repository

```sh
git clone https://github.com/EKINSOL-DEV/crewhub.git
cd crewhub
```

## 2. Make the env file

Copy `.env.local.example` to a file outside the clone and fill it in. It holds no secrets.

```sh
mkdir -p ~/.config/crewhub
cp .env.local.example ~/.config/crewhub/compose.env
```

- `CHL_STATE_HOME`: the folder for the database, the uploads and the API socket.
- `CHL_AGENT_HOME`: your own home folder, such as `/home/you` or `/Users/you`. Compose refuses
  to start without it.
- `CHL_HTTP_PORT`: the loopback port of the web app. Use the same port in `CHL_ALLOWED_ORIGINS`.
- `CHL_OWNER_USER_ID`: the user name of the first admin, which you create in step 5. Use 2–32
  lowercase English letters, digits or hyphens, starting with a letter or digit. Avoid reserved
  IDs (`system`, `legacy-import`, `owner-unset`) and agent names (`crewhub-lead`, `postman`,
  `team-probe`, `builder`).

## 3. Make the state folders

Compose never creates these folders, and the containers run as uid 1000. Make `state`, `uploads`
and `run` inside your `CHL_STATE_HOME`. Replace the path below with yours.

```sh
mkdir -p ~/.local/state/crewhub-loops/state ~/.local/state/crewhub-loops/uploads ~/.local/state/crewhub-loops/run
chmod 700 ~/.local/state/crewhub-loops/run
```

If `id -u` does not print 1000, give the folders to uid 1000:

```sh
sudo chown -R 1000:1000 ~/.local/state/crewhub-loops
```

## 4. Start it

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml up -d --build
```

The first build takes a few minutes. The web app then answers on `127.0.0.1` at your
`CHL_HTTP_PORT` (8765 in the example file):

```sh
curl -fsS http://127.0.0.1:8765/api/health
```

## 5. Create the first admin

Get a one-time setup code from the API container. It lasts 24 hours.

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml exec api crewhub-setup-token
```

Open `http://127.0.0.1:8765` (your port), paste the code into **Setup code**, enter the
`CHL_OWNER_USER_ID` of your env file as **User name**, choose a display name and password, and
click **Create admin account**.

## Update it

Get the new version and build it. The running version is not touched yet.

```sh
git pull --ff-only
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml build
```

**If you added a plugin of your own to `plugins/`**, ask the new version whether it still fits. This
runs no plugin and changes nothing:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml run --rm --no-deps api crewhub-plugin-check
```

- `fit this version`: go on.
- `to go on without it`: the new version starts, but without the plugin that is named. Fix the plugin
  and build again, or go on without it. Its data stays
  ([what that means](plugins.md#a-plugin-that-no-longer-fits-is-left-out)).
- `would not start`, `cannot check` or `made by a newer`: do not go on. Fix what the line says, build
  again if you changed a plugin, and ask again.

The new version can change the database in a way that an older version refuses. To be able to go back,
stop crewhub (below) and copy your `CHL_STATE_HOME` folder first. Then start the new version with the
command of step 4.

### The copy before a migration

When the new version, or a plugin with tables, has to change the database, the API copies the
database first and checks the copy. Nothing changes before the copy is good.

- **Where:** `/state/backup` in the container, which is `state/backup` in your `CHL_STATE_HOME`. So it
  stays when the container goes. With `compose.yaml` alone that is the volume `chl-state`: `down`
  keeps it, **`down -v` deletes the database and its copies**.
- **What:** `before-<n>-migration-<from>-to-<to>-<time>.db`, or `before-<n>-plugins-at-<version>-<time>.db`.
  It holds the database, not the uploaded files. The copies of an update that has not ended are one
  set. When the new version has started, they get the name `kept-...`; the last two sets stay, and
  two copies of each other database (the first and the last of its newest set), for when CrewHub
  started with a new, empty one. Until
  then the first copy never goes, however often a start fails.
- **Room:** twice the database plus 200 MB. With less, the API stops and says how much is needed. Most
  updates leave one copy, one that failed first usually two.
- **Time:** for 1 GB about ten seconds, for 5 GB more than a minute, on a fast disk. The container
  may use 1 GB of memory, so a larger database takes longer: 3 GB took one to two minutes.

**A large database:** the API answers only when the copy and the migration are done. Its log says how
large the database is when the copy begins, and how many seconds it took. `up` waits for
it, up to 15 minutes, and then starts the web app. Takes it longer, then `up` ends with an error, but
the API goes on: when it is healthy, give the command of step 4 again. You can also migrate first,
with crewhub stopped, and then start it:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml down
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml run --rm --no-deps api python -m crewhub_loops.serve --migrate-only
```

Do not use the account commands in the container while it migrates: what they change between the
copy and a plugin's migration is not in the copy.

**If the API keeps restarting,** read its log (`logs api`). It refuses, or a migration failed, and
Compose starts it again and again: each time it copies and checks the database again, and writes to its
log. **Stop it** with `down`, solve what the log says and start it again, or go back (below).

**If the log says that the database was damaged already,** stop it with `down`. Going back is the safe
way. To migrate it all the same, once:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml run --rm --no-deps api python -m crewhub_loops.serve --migrate-only --migrate-damaged
```

The risk: what is damaged can get lost for good, or the migration can fail. The copy is then called
`damaged-before-...`. crewhub never removes such a copy: remove it yourself when you no longer need it.
Always give the whole command with all its files: without them Compose looks at another, empty
database.

**You make your own backup before every update?** Put `CHL_MIGRATION_COPY=off` in your env file. The
API then makes no copy, and its log says so at every start.

### Go back to the version you had

1. Stop crewhub:

   ```sh
   docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml down
   ```

2. In the folder of the source, find the commit you had (`git reflog` lists them) and check it out,
   with its number in the place of `COMMIT`:

   ```sh
   git checkout COMMIT
   ```

3. **Only when the version you had refuses the database** ("made by a newer version"), or when the new
   version has already run: put a copy back. They are in `state/backup`, with their time (UTC) in the
   name; after a good start they are called `kept-...`. Take the **oldest copy that was made after you last used the
   version you go back to**. Is there none, then the update changed nothing and there is nothing to
   put back. What you did after the time of the copy is then gone.

   First copy the folder `uploads` in your `CHL_STATE_HOME` to a safe place: with the older database
   the older version removes the uploaded files that this database does not know.

   ```sh
   cd YOUR_CHL_STATE_HOME/state
   ls backup
   aside=set-aside-$(date +%Y%m%d-%H%M%S)
   ( cp backup/COPY.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-journal crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
   ```

   Your database of today is not removed: it moves to `state/set-aside-<time>/`. The newer version
   needs it when you come back to it. If that folder cannot be made, nothing is moved. **If this
   stops halfway, do not start crewhub and do not give these commands again: move the files in
   `set-aside-<time>` back first.** Keys, accounts and roles that you ended after the copy was made
   work again too: see [putting a backup back](#putting-a-backup-back).

   Is your user id (`id -u`) not 1000, then first type `sudo sh`, give the commands in there, then
   `chown 1000:1000 crewhub.db` and `exit`. The folder `set-aside-<time>` is then of `root`: moving
   something back needs `sudo sh` too.

4. In the folder of the source again, build that version and start it:

   ```sh
   docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml up -d --build
   ```

**Do you use Intake? After going back, choose again under After acceptance what requesters see.** When the newer
version had closed Intake because it needs a wider approval, or a check of its storage had failed, crewhub keeps
no record of that. Once Intake is open again, requesters see what was chosen before.

To update later, first go back to your branch: `git switch develop`.

## Stop it

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml down
```

Use the same project name and files as for `up`. You do not need `-v`: your data lives in the
folders under `CHL_STATE_HOME`, not in Docker volumes. Start it again with the command of
step 4.

## When the disk is full

An admin sees a notice on every page when less than 1 GB is left, or less than twice the size of the database. When
the disk is full, who is signed in can still look, but nobody can sign in and no change is saved. What was saved before
stays. Taking access away can fail then too, and nothing is changed. Stopping crewhub is the sure brake until there is
room again. **Free some space on the computer itself.** crewhub goes on by itself; a restart is not needed. Did it stop, then
start it when there is room: a start on a full disk ends with a sentence that names the folder.

- **Never remove** `crewhub.db`, `crewhub.db-wal`, `crewhub.db-shm` or `crewhub.db-journal` in the folder `state` of your `CHL_STATE_HOME`:
  your work is in there. Also leave the other files in that folder alone, and the uploaded files in `uploads` beside
  it.
- `state/backup` holds the copies from before an update (`before-...` and `kept-...-before-...`), your way back.
  crewhub removes its own older copies by itself. Remove one by hand only when you see in crewhub that all your work
  is there and no update is halfway, and keep the newest two. Leave any copy called `damaged-...`, and a folder
  `set-aside-...` or `crewhub-rescued-...` in `state`: the only good copy of your work can be in it.
- Begin with what has nothing to do with crewhub: downloads, old logs, programs you no longer use.

An update needs room for a copy of the whole database, more than twice its size. Without that room it stops before it
changes anything.

## When the database file is gone

This is about the moment that `crewhub.db` was removed, moved or replaced **while crewhub runs**. crewhub sees it
within two minutes. It still has the real database open, but only until it stops. An admin sees a notice on every
page, and the log says `THE FILE OF THE DATABASE IS`.

**Do not restart crewhub yet.** crewhub saves a copy of the database, which it still has open, in a new folder
`crewhub-rescued-<time>` (UTC) in the folder `state` of your `CHL_STATE_HOME`; the notice names it as the container sees it, `/state/...`. It writes over nothing. As long as the notice is there, a newer copy
follows every 15 minutes, and the newest two stay. When the disk is full, the notice says
that nothing could be saved: make room, and wait for the next try. While a copy is made crewhub does not answer. With
a big database on a slow disk that can take a minute, and Docker can call the container unhealthy: do not restart it for that.

1. Let nobody work in crewhub any more, and wait for the next copy. The notice says how old the newest one is.
2. [Stop crewhub](#stop-it).
3. Put the newest copy in place. What stands there now moves to `set-aside-<time>` and is not removed. The old
   `crewhub.db-wal` and `crewhub.db-journal` must go too: they belong to the file that is gone. Is your user id (`id -u`) not 1000, then first type
   `sudo sh`, give the commands in there, then `chown 1000:1000 crewhub.db` and `exit`.

   ```sh
   cd YOUR_CHL_STATE_HOME/state && ls -d crewhub-rescued-*
   aside=set-aside-$(date +%Y%m%d-%H%M%S)
   ( cp crewhub-rescued-TIME/crewhub.db crewhub.db.new && mkdir -m 700 "$aside" && for f in crewhub.db-journal crewhub.db-shm crewhub.db-wal crewhub.db; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv crewhub.db.new crewhub.db )
   ```

4. Start crewhub again, with the command of step 4 at the top.

The copy holds everything up to its own time. Uploaded files are not in it: they stay in their own folder. If the
uploads are gone too, take them from a backup. Look around in crewhub before you remove the other `crewhub-rescued-...`
folders: crewhub does not remove them after this.

**Was it moved by mistake?** Then you can also move `crewhub.db`, with `crewhub.db-wal`, `crewhub.db-shm` and `crewhub.db-journal` when they were
moved too, back to its place while crewhub still runs. The notice then goes away by itself.

crewhub does not see it when somebody writes over the inside of the file (`cp other.db crewhub.db`): that damages the
database. Stop crewhub first, always, before you put a database in its place.

## Back up

Stop it first, with the command above. Then copy the whole `CHL_STATE_HOME` folder to a private place.
The copy also holds the counts of the project roles, with the names of accounts for the last 90 days: keep it as carefully as the folder itself (`permissions-observer.md`).

## Putting a backup back

Stop crewhub, move the current `CHL_STATE_HOME` folder aside instead of deleting it, and put the
copy in its place. Keep the owner of the folders (uid 1000, see step 3).

A backup knows nothing of what happened after it was made. Keys, accounts and roles that you ended since then work again after a restore: end them again before you let anybody back in. Only the database you have now knows which ones, so keep it, even when it looks broken. If crewhub still starts, first write down which ones you ended: Settings shows ended keys and switched-off accounts. For roles and agents, write down who and what there is now. After the restore, whatever is there but not on your list was ended or removed later: end it again. A key or an account made after the backup is gone, so make it again.

After you put a backup back, the database you had is `state/crewhub.db` in the folder you moved aside: keep that whole folder.

**Do you use Intake? After putting a backup back, do these steps in this order:**

1. Before you start crewhub, remove the file `state/intake-closed`:

   ```bash
   rm -f YOUR_CHL_STATE_HOME/state/intake-closed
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
  `STOPPED` at the start and once a week. Put the right database back, or make the empty file `<CHL_STATE_HOME>/uploads/.aside/LET-GO`
  to go on without them: at the next hourly round or start they move to `.aside`, where the 30 days begin.
- **A CrewHub version from before this protection removes such files at its first start.** When you
  go back to an older version, your own copy of the uploads folder is the only protection.

After you put a backup back, look in the log for STOPPED before anybody adds new files. As long as it says that,
crewhub removes no uploaded files: they may belong to the database you had before. Only what a person erases or
removes themselves still goes. Do not add files until you know which database is the right one. The command that shows
the log is at the end of this part (`logs api`).

What you find afterwards depends on what you put back:

- **The database and the uploads:** newer attachments are only in the folder you moved aside, so keep it.
  An attachment that was deleted after the backup is back: delete it again.
- **Only the database:** newer attachments are protected as above. An attachment that was deleted after the
  backup is in the list again, but its file is gone.

See the log, or make `LET-GO`, with these commands. The second one works while CrewHub runs and the log has
said `STOPPED`:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml logs api
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml exec api touch /data/uploads/.aside/LET-GO
```

The log names the folder as the container sees it: `/data/uploads`. On your own computer that is the
`uploads` folder inside your `CHL_STATE_HOME`.

## Is your work gone?

crewhub runs, but asks for a first account while your work was here before? Do not create one yet. [Stop crewhub](#stop-it).
Then do step 3 of [when crewhub does not start because its database is not there](#when-crewhub-does-not-start-because-its-database-is-not-there): it says which copy to put back, and how.

The setup page names the day (UTC) of the newest copy of your earlier database. Take that one: a newer copy can be of the empty database.

## When crewhub does not start because its database is not there

The log then says `crewhub ran here before, but its database is not there`, and where it looked. crewhub does not begin
with an empty database by itself, because new work would then go into the wrong one. Nothing was changed. The path is the
one in the container: `/state` is the folder `state` in your `CHL_STATE_HOME`.

The command of step 4 does not say this itself. `up` goes on waiting (stop it with Ctrl+C), or ends with code 1 and says only:

```text
dependency failed to start: container ... is unhealthy
```

The real sentence stands in the log of the API, once, in full. This shows the log:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml logs api
```

Is the database back in its place, then always give the command of step 4 again: the web app starts only when the API runs.

**Is a folder gone, not only the file?** Then Docker says `bind source path does not exist` and names the folder. It does
not make the folder, and crewhub does not start, so its log says nothing about this.

**First: is a disk not connected, or was the folder moved?** Connect the disk or put the folder back, and give the command of
step 4 again. Nothing else is needed.

Only when it is really lost: Docker names one folder at a time, so look first with `ls YOUR_CHL_STATE_HOME` whether `state`,
`uploads` and `run` are all there. Are all three gone, then [put the whole backup back](#putting-a-backup-back). Else:

- **`run`:** make it again as in [step 3 at the top](#3-make-the-state-folders), and give the command of step 4. Nothing was
  in it that you need. Do not touch the database: it is still there.
- **`uploads`:** make it again as in step 3, put the files of your backup in it, and give the command of step 4. Do not touch
  the database: it is still there.
- **`state`:** the database was in it. Do not make an empty one: [put a backup back](#putting-a-backup-back), and only then
  give the command of step 4.

**Is only the file gone?** Then go on here:

1. **Is a disk not connected?** Connect it. Does crewhub not come up by itself, then give the command of step 4 again.
2. **Was the file moved?** Put `crewhub.db` back, with `crewhub.db-wal`, `crewhub.db-shm` and `crewhub.db-journal` when they were moved too.
3. **Is it lost?** Then the newest copy has to go in its place. Look first in `state` for a folder
   `crewhub-rescued-...`: crewhub saved that itself, so it is usually the newest. Is there none, then
   [put a backup back](#putting-a-backup-back), or take a copy from before an update out of `state/backup`.

   Put a single `.db` file in its place only with the commands of step 3 in
   [when the database file is gone](#when-the-database-file-is-gone), with the name of your copy in them. They first move
   aside what is left of the old database: a copy beside an old `crewhub.db-wal` or `crewhub.db-journal` gets damaged. Is the file called
   `damaged.db`, then that copy is damaged: take another one first.

Never remove a `crewhub.db-wal` or `crewhub.db-journal` that is left: you can need it for your last changes. Those commands move it aside. Does the log say that crewhub **cannot see
whether** its database is there? Then the database does not have to be gone: a disk is away, or crewhub may not read the
folder. Solve that first.

**Does crewhub still run while the file is gone? Do not restart it first.** It still has the database open until it stops:
see [when the database file is gone](#when-the-database-file-is-gone).

The log says all this once, and then at most one short line an hour. After `down` and `up` the log is new, and says it
all again.

**How it knows.** As soon as there is an account, crewhub writes a small note: where the database is, and since when.
There is no secret in it. It stands apart from your data, in the Docker volume `chl-known`. When it cannot be written,
crewhub works all the same and says so in the log. `down` keeps the volume. Without the note crewhub still sees it when
there are copies or uploaded files of an earlier database.

## Beginning anew

Only when you really want to begin with nothing: no projects, tickets or accounts. Stop crewhub, and give this command in
a terminal. It says what it will do and asks you to type `BEGIN ANEW`:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml down
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml run --rm --no-deps api python -m crewhub_loops.begin_anew
```

Nothing is thrown away. What is left of the old database moves to `state/before-anew-<time>`, the uploaded files to
`uploads/before-anew-<time>`, and the copies in `state/backup` stay. crewhub does not remove these folders: you do, when
you no longer need them. Is the folder `state` itself gone, then make it first (step 3).

Then start crewhub with the command of step 4 and create the first admin again (step 5).

## Remove it with all your data

This deletes all accounts, tickets and uploads: keep a backup first if you need them.

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml down -v
```

`-v` also removes the note. Then remove your `CHL_STATE_HOME` folder yourself. After that you can install crewhub again
as if it was never there. Did you leave out `-v`? Then crewhub says that it ran here before: use
[Beginning anew](#beginning-anew).
