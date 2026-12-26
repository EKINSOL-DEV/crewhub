# crewhub CLI: guide for the owner

A server's web page never operates the machine. The desktop app's own engine runs a fixed program only on the owner's click: setup (the assistant), Open in Terminal (the folder trust) and, once, the replacement of a dead `crewhub` wrapper; the first-project-lead click only writes rows and queues a request, and the app's own background job starts the lead (CL-350, CL-421). Agents are started in herdr with `crewhub`, one Python file (3.11 or newer, standard library only). Every command
ends in ONE fixed word (`ok`, `no_herdr`, ...). `crewhub <command> --help` lists the options, who runs it, and what to do for each word. The agents'
side is `docs/cli-agent-guide.md`.

## Before you start

- herdr runs with a session (a name you choose, here `main`); `claude`, `codex` or `opencode` is installed and signed in.
- The crewhub stack answers (`docker compose ps`).
- `crewhub doctor --session main` ends in `ok`. It changes nothing; on any other word, run what its line says and run it again.

## 1. First setup (once per machine)

0. **On a fresh stack, make the first admin account first.** Open the web (the stack's address) and make the first admin: you. Until a person has done this
   (`GET /api/setup/status` says `needsSetup`), nothing with an admin key works: registering the crewhub lead's admin key answers `admin keys require an enabled human admin owner`.
   So the order is: the first admin (you), then mark the crewhub lead (step 1), then its admin key (step 2).
1. In the web, **Settings > Agents**: mark the agent that is the crewhub lead (only you can), and make sure the agent `postman` exists.
2. The crewhub lead needs its **admin key**, made and then registered, both by the operator:
   - make it, with `CHL_SECRETS_DIR` set to the key directory (both commands below read it): `scripts/gen-agent-key.sh --scope admin <lead-name>`. It prints the path, never the key; the file is `admin-<lead-name>.key`, mode 0400, in that directory.
   - register it. Only one way exists: the operator tool in a one-off container that sees that ONE file read-only (the running API never mounts the key directory;
     a digest is refused for an admin key on purpose). Run the command from the checkout you deployed. Replace the example project name and
     environment file with your own, and include the same Compose files you used to start the stack, in the same order.

```sh
docker compose --project-name my-project --env-file .env -f compose.yaml \
  run --rm --no-deps -v "${CHL_SECRETS_DIR:?set CHL_SECRETS_DIR to the key directory}/admin-<lead-name>.key":/keys/admin-<lead-name>.key:ro \
  api crewhub-agents register <lead-name> --scope admin --key-file /keys/admin-<lead-name>.key
```

   The key then shows under **Settings > Agents** > the lead as *Admin scope*, where you can revoke it (section 5). Nobody copies the key file, reads it or pastes it into a chat.
3. In the crewhub lead's pane (so `CREWHUB_AGENT=<lead-name>`), run:

```sh
crewhub setup --session main --kind claude --model opus --cwd ~/Work/project
```

**From your own terminal (a person, CL-268 piece 3).** With `CREWHUB_ADMIN=<lead-name>` set and no `CREWHUB_AGENT`, `crewhub setup` needs no pane of yours:

```sh
crewhub setup --session main --kind claude --model opus --cwd ~/Work/project
```

- **The session.** `--session` (or `CREWHUB_HERDR_SESSION`) wins; otherwise the session your terminal is in, otherwise the running session marked default, otherwise it asks (a name that is not in `herdr session list` is a NEW session).
- **A new session.** Only when the name is not in the list, setup starts `herdr --session <name> server` in the background, **as you (never elevated)**, fully detached, and waits up to 20 s until `herdr session list` says it runs. It says so in its output. **Stop it with `herdr session stop <name>`.** A session that exists but is stopped is never started silently: setup stops with one sentence. If the wait runs out, start it yourself in another terminal and run setup again.
- **The space.** ONE new workspace labelled `crewhub` is made in that session without taking focus; the crewhub lead runs in its first pane and the postman in a split of it. Each pane gets its plain variables (who it is, the socket, the key *directory*) with `--env` when it is created: nothing is typed into a shell and no secret is in them. The postman's key is the installer's, setup never makes it. A second run starts only what is missing (an agent already listed in the session is left alone; if neither is, a new space is made and an empty old one is yours to close).
- **A Mac and the postman.** Until the background watcher of the next step is installed, nothing wakes the postman lane on a Mac; setup says so in its last line.

From an agent's pane (`CREWHUB_AGENT` set) it works as before: it splits next to that pane.

`setup` runs the doctor's checks, starts the crewhub lead if it is not running, then the postman on a cheap model. It stops at the first step that is not ok and
prints `run this again:` and the command alone on the next line. Running it again is safe: an agent that already runs is left alone. `no_lead` / `no_postman`: do step 1, run it again.

## 1a. The desktop app's guided road (CL-413, CL-419)

In the desktop app you do not need the terminal for the first setup. After the account, the page `/start` (outside the shell, desktop only) shows five steps and one
button per step; a server never has this page, and stays on the commands above.

1. **Your account**: the first admin, as in step 0.
2. **Your assistant**: **Start my assistant** runs `crewhub setup` for you (the CLI of the app itself, on your click, one run at a time). The steps arrive as sentences, one per
   fixed word (`ok`, `no_herdr`, `not_logged_in`, `already_running`, `restarted`, `name_taken`, ...). Where the answer needs you (a program to sign in, herdr to install), the card says so.
3. **Trust its folder**: **Open Terminal** opens Terminal in the folder with `claude`, where you choose Yes (the first choice) and leave with `/exit`; the card turns green when the doctor reads the trust. The app writes no trust itself.
   Until it can read the trust cheaply, you say "I trusted the folder" with a button.
4. **First project lead**: name, type, folder and key are shown as one card; **Make the project and its lead** is the decision itself (no second Confirm). In one transaction it makes the project, the lead's
   agent row, its lane row and one start request; it makes no key. The app's host-watch job then runs `crewhub lead start` on the machine, which makes the key file in the lead's own secrets folder.
   The card follows the start in sentences: clicked, made, starting, folder trust (the same card as step 3, then it asks again), running. The Confirm card of the chat stays for a lead that web-lead asks for from the chat.
5. **First task**: a ticket for that lead, or **Skip, go to my board**.

When a start does not end in `ok`, ONE button runs the matching step: `no_session` (**Open it again**) runs the same setup as step 2 on your click and asks again; `start_unproven` is **Check now**; the rest is **Try again**. Nothing is retried by itself.
**Later** keeps the list in the sidebar under **Getting started** until the first task is done.

**Updating the app (a new file, by hand):** quit Crewhub, drag the new Crewhub over the old one, run `xattr -dr com.apple.quarantine /Applications/Crewhub.app` again (macOS holds back each new download of an unsigned build), open it. When the new build has to change how your data is stored, the app first makes a checked copy of your data itself, the database and the uploaded files (the window says so), into `backup/` in its data folder (`~/Library/Application Support/be.ekinsol.crewhub`): the newest five and the last copy made under each older version. Copies in which all uploaded files, or ten or more, are missing are counted apart, so they never take the place of a whole one. The newest copy that misses the fewest files always stays, and so does the newest one with the most files, also when that makes a few more than five. It needs free space of about twice the size of your data plus 200 MB; without it, or if the copy fails, the window says `nocopy` or `nospace` (with the space it needs), nothing is changed and the update of your data does not happen: free some space and choose Crewhub > Start again. Are uploaded files missing, all of them or ten or more, then the window says `nofiles` and nothing is changed: put them back, or choose Crewhub > Start again to go on without them. An app older than your data shows the `newerdata` page and starts nothing. A copy of your own, at any moment, in Terminal: `/Applications/Crewhub.app/Contents/Resources/sidecar/crewhub-sidecar/crewhub-sidecar copy-data --data-dir "$HOME/Library/Application Support/be.ekinsol.crewhub"`.

**Is your work gone, or does Crewhub not start because its database is not there?** Do not set it up again. First choose **Quit** in the menu of
Crewhub: closing the window only hides it, and it goes on working. These commands show, in Terminal, the copies that Crewhub made before
its updates. Their time (UTC) is in the name:

```sh
cd "$HOME/Library/Application Support/be.ekinsol.crewhub" && ls backup
```

Look first in the folder `state` there, and in your home folder, for a folder `crewhub-rescued-...`: crewhub saved that itself, so it is usually
the newest. It holds only the database. Put it back with step 3 of
[when the database file is gone](install-source.md#when-the-database-file-is-gone), with this first line in the place of the one there:

```sh
cd "$HOME/Library/Application Support/be.ekinsol.crewhub/state" && ls -d crewhub-rescued-*
```

Is the folder in your home folder, then write `"$HOME"/` before `crewhub-rescued-TIME` in the line with `cp`.

Is there no such folder, then run the first command again and take the newest copy in `backup` from before your work was gone. Put its name in
the first line below, in the place of `crewhub-backup-VERSION-TIME.tar`, and run all of it in the same window:

```sh
COPY=crewhub-backup-VERSION-TIME.tar
aside="set-aside-$(date +%Y%m%d-%H%M%S)"
( umask 077; if pgrep -f crewhub-sidecar; then echo "Crewhub still runs: quit it first. Nothing was changed."; exit 1; fi; [ -f "backup/$COPY" ] || { echo "There is no such copy. Nothing was changed."; exit 1; }; mkdir "$aside" "$aside/new" "$aside/new/uploads" && tar -xf "backup/$COPY" -C "$aside/new" && tar -xf "$aside/new/uploads.tar" -C "$aside/new/uploads" && for f in state/crewhub.db-journal state/crewhub.db-shm state/crewhub.db-wal state/crewhub.db uploads; do if [ -e "$f" ]; then mv "$f" "$aside/" || exit 1; fi; done && mv "$aside/new/crewhub.db" state/crewhub.db && mv "$aside/new/uploads" uploads && n=$(($(find uploads -type f | wc -l))) && if [ "$n" -gt 0 ]; then echo "Done: open Crewhub. Uploaded files in this copy: $n."; else echo "Done: open Crewhub. This copy had NO uploaded files.$([ ! -d "$aside/uploads" ] || echo " Those that stood here are in $aside/uploads.")"; fi )
```

It changes nothing while Crewhub still runs, or when there is no copy with that name. Does it say that Crewhub runs, and did you quit it? Wait
half a minute and try again. What stands there now moves to `set-aside-<time>` and is not removed: the database, with its `crewhub.db-wal`,
`crewhub.db-shm` and `crewhub.db-journal`, and the uploaded files. Keep that folder: newer work and newer files are only in there. Does it not
end with `Done`, then do not open Crewhub yet: first move those files from that folder back to their place.

A copy knows nothing of what happened after it was made: keys, accounts and roles that you ended since then work again. **Do you use Intake?**
Then there are steps to do before you open Crewhub. Both stand in [putting a backup back](install-source.md#putting-a-backup-back); the file
`state/intake-closed` is in the folder of the first command here.

**Going back to an older app.** Quit Crewhub (**Quit** in its menu) and put the older app over the new one, as with an update. Do not open it
yet: an older app cannot read data that a newer one has changed. First put back the copy that was made at the update. It is the one in
`backup` with the time (UTC) at which you updated. Both apps can give their copies the same version number, so go by the time. This shows a second
number for each copy, `user_version`:

```sh
cd "$HOME/Library/Application Support/be.ekinsol.crewhub"
for f in backup/*.tar; do echo "$f $(tar -xOf "$f" BACKUP.json | grep user_version)"; done
```

A copy from before the update has a lower number than one from after it. Is there no copy from that time, then the update did not change how your data is
stored, and you can open the older app without one. If that is not so, it will not start and changes nothing. Put the copy back with the last command under "Is your work gone" above, and open the older app
when it says `Done`.

What you did after the update is then no longer in Crewhub. It is kept in the folder `set-aside-<time>`: do not remove that folder.

Did you open the older app first? It says "This Crewhub is older than your data and did not start, so nothing was changed: install the newest
Crewhub from its disk image." Nothing is lost. Quit it and put the copy back as above, or put the newer app back to go on with all your work.

## 2. A new lead for a project

1. Write this line to the crewhub lead in its chat, exactly (plain words; the name and the word `create`):

       Create the lead shop-lead

2. The crewhub lead runs `crewhub lead new shop-lead --kind codex --model gpt-6.1-sol --session main --cwd ~/Work/shop --message <id of your line>`.
   Models: `crewhub models list` (a help for choosing, not a whitelist; any plain model id is accepted).
3. Confirm with the button once CL-240 exists. Until then the server asks for the confirm click it has today and the command ends in the error
   `confirmation_required`, also when your line was not a clear request: write it again as above.
4. The lead ends in `ok` when its own `crewhub me` reached the API. Then make it the project's lead: `crewhub project assign-lead <project-slug> shop-lead`.
   One lead may lead several projects.

## 3. A lead that is gone

- With the service running: a start request for the lead (`POST /api/agents/<name>/start-request`, a human admin; the web's setup step has the button **Start the lead again** for it) is answered by `crewhub host watch`, which runs the start.
- By hand, on the machine: `crewhub lead start shop-lead --kind codex --model gpt-6.1-sol --session main --cwd ~/Work/shop`.
  The lead's key file `agent-shop-lead.key` must be in the key directory (`lead start` never makes a key): else `no_key`. `no_lane`: start it once with `agent start`.
- `start_unproven` after a restart within a minute of its last call can be a false alarm: look at its pane.
- A lead that leads a project and never had a key (for example when the first start of the New project wizard came too late): with the project roles on, its first key needs your click. In a terminal of your own run
  `eval "$(crewhub login)"` with a code from Settings > Terminals, then `crewhub agent start shop-lead --where space` with `--kind`, `--model`, `--effort`, `--session`, `--cwd` and, for claude, `--claude-config-dir`, each with the value the lead has now, and approve the card for its key (section 3c).
  When you decline that first card, no key and no key file stay behind, and the same command asks again. When nobody answers the card, or the command stopped before it knew the end of it, it keeps the key file and says so.
  When the card is no longer open, look in the web: Settings > Agents, the agent, Access keys (not listed = none). No access key there: move that file away and run the same command again. An access key there: just run the same command again.
  A second card then shows what would change in how the lead runs, the value now and the new one: the pane, and where it starts when that was not a space. When it names anything else, decline it: nothing starts and the lead stays as it was
  (close the empty pane the command names). Run the command again with the value the card showed. A value you leave out is not taken from the lead: `--effort` becomes medium, `--cwd` the folder the terminal is in (with the `crewhub` command of the desktop app: `~/crewhub-assistant`),
  `--claude-config-dir` the claude account of the terminal (its `CLAUDE_CONFIG_DIR`, else the standard account). The standard account is no value you can give: for a lead on it, run `unset CLAUDE_CONFIG_DIR` in that terminal and leave `--claude-config-dir` out. Without `--kind`, `--model` or `--session` (or `CREWHUB_HERDR_SESSION`) the command stops.

## 3a. Where a new agent's pane is made: `--where` (CL-286)

`crewhub agent start`, `lead new` and `lead start` take `--where split|tab|space` (default `split`; a word outside the list is refused before anything is typed or started). `--pane` still wins when given.

| `--where` | what `crewhub` asks herdr | needs |
|---|---|---|
| `split` | `pane split --pane <your pane, or any pane of the session> --direction right --cwd <folder>` | a pane to split next to |
| `tab` | `tab create --workspace <that pane's workspace> --cwd <folder> --label <agent id> --no-focus` | the same anchor |
| `space` | `workspace create --cwd <folder> --label <agent id> --no-focus` | nothing: a person with no pane of their own can use it |

The label is always the agent's id; nothing else reaches herdr. The variables of the agent are typed into the new pane's shell as before. The server's start request for a lead (host watch) carries the same word as `where` in its lane (absent = `split`; a new project's lead is sent as `tab`); a lane with another word is `no_lane` and nothing is started. The word is also written into the agent's lane when it is not `split`, so a later restart by host watch uses the same place. A NEWER CLI against an OLDER server answers `no_session` as `no_herdr` (the old word) with one line in the host-watch log; an OLDER CLI against a newer server does not know the field and starts a `tab` lane as a split.
**Host watch never starts a herdr session.** When the session of a request is not running it answers `no_session`; a person then runs `crewhub setup --session NAME` in their terminal (setup is the only command that starts a session). What `tab create` and `workspace create` do on your herdr version with an attached session (focus, which tab shows) has not been tried off a Mac.

## 3c. The owner's terminal login (CL-246)

- **Why:** an owner's command that changes things (today `project assign-lead`; `lead new`, `agent remove` and the lane and key steps follow in slice 3) can run as an OWNER REQUEST: you approve an exact card in the web, then the CLI carries it out once. No owner key file exists.
- **Log in** (in YOUR terminal, never in an agent's pane): make a code in the web (Settings > Terminals, password asked), then run `eval "$(crewhub login)"`. The code is asked on the terminal and is not shown: it is never an argument, so it is in no process list or shell history. The token is kept in a 0600 file in a 0700 folder of yours (the whole route to it must be root's or yours and closed to group and others, the installer's rule; the file is opened relative to that folder, never through a link) (`$TMPDIR/crewhub-<uid>/` on a Mac, `$XDG_RUNTIME_DIR/crewhub-<uid>/` or `/tmp/crewhub-<uid>/` elsewhere) and is never printed; `CREWHUB_LOGIN=<that file's path>` marks THIS shell (its subshells inherit it; another terminal does not have it).
- **`crewhub login status`:** who and how many minutes are left (a login lasts at most an hour and ends with the web session that made the code). **`crewhub logout`** asks the server to end only this login (`POST /api/cli-logins/me/revoke`), deletes the file and prints `unset CREWHUB_LOGIN` for `eval`; if the server cannot be asked (an older server, or no answer) it still deletes the file and says the token stays valid on the server until it expires or you revoke it in Settings > Terminals.
- **What runs as an owner request** (each prints `approve it in the web (Settings / the card): <title>` and waits for your click):
  - `crewhub project assign-lead` (project.lead);
  - `crewhub lead new`, and `crewhub agent start` / `crewhub setup` for a lead: a NEW lead is `lead.new` (the CLI makes the key file as always, 0400, and sends ONLY its sha256 digest; the card warns about the key; the pane is then made on this machine and recorded ONCE through the request, within 15 minutes); a lead without a key is `lead.key`; the lane of an existing lead is `lane.set`. Nothing is typed or started before the request that allows it is carried out; a `lead.new` or `lead.key` that is declined, or marked as expired by the server (a stale card is), or that the server refused to make, removes the key file this run made; every other end (nobody answers, Ctrl-C, a lost connection, an execute refused for another reason) keeps it, and the sentence says what to do; a declined `lane.set` leaves an empty pane (named in the sentence) and starts nothing. If the pane can no longer be recorded (`request_stale`, `request_ended`) the agent exists without a pane and the sentence says what to do;
  - `crewhub agent remove` (agent.remove), after the same look at herdr as before; the owner's ONE confirmation also revokes the agent's live keys (the card says how many, never which; one audit line per key), in the same transaction as the removal: all of it or nothing. When the agent still leads LIVE projects the card says so in one line (`<agent> leads 1 live project: <slug>`, the server's own plan) and the same ONE confirmation ARCHIVES them first (read-only, history kept; the archive's own refusals apply: an open ticket, a running lead that leads no other live project, work in flight: nothing is archived or removed, and the sentence is shown before the card), then removes the agent, in one transaction; a project added or changed since the card voids the confirmation. A running agent, a project it belongs to, an archived-only history that is more than archived projects and a protected agent are still refused, before the card;
  **What `setup` does before and after the approval (with a login):** it first reads the login and asks the server once that it is alive; if that fails nothing local is touched. It never starts a herdr session (a session that is not running stops it with the command to run yourself). The lead's skill is installed AFTER the request that allows the start was carried out and before anything is started. One narrow exception remains and is said here: where a request needs the pane's id (`lane.set`) an EMPTY pane is made before you approve, with NO agent configuration at all (the agent's variables are exported into it only after the request was carried out); if you decline, that pane stays empty and the sentence names it. A lead that already runs gets no new skill with a login (a file is written only after an approved request). The account of a Claude lead is sent as the ABSOLUTE folder the agent will be given, so the account you approve is the one that starts. If the answer to an execute is lost (no answer, Ctrl-C) the key file of `lead.new` / `lead.key` is KEPT until the request is looked at: EVERY submitted request is looked at before any cleanup: carried out (consumed, or `request_used`, or found consumed while waiting) = the key stays and the start goes on from the request's result; declined, or marked as expired by the server (a stale card is), or a card that the server refused to make = the file this run made is removed; anything else, also an execute refused for another reason = the file stays and the sentence tells you to check the web.
  `setup` reads through the typed contexts (the crewhub lead's name, whether an agent exists, its lane, the key's last use for a plain lead); the key of the crewhub lead and the postman cannot be read with a login, so their start is proven by their reply on the screen alone. Workers, `agent stop`, accounts and the general `crewhub admin` command are not supported with a login.
- **Using it:** `crewhub project assign-lead PROJECT LEAD` prints `approve it in the web (Settings / the card): <title>`, waits (it checks every 2 s, for at most the request's 10 minutes; Ctrl-C stops waiting, the request stays pending until it expires) and, once you approved, carries it out. Declined or expired: one sentence, exit 1.
- **Fail closed:** a login that is missing, ended, malformed, a link, not 0600, or for another crewhub is ONE sentence and exit 3. It NEVER falls back to `CREWHUB_ADMIN` or the lead's admin key (also when `CREWHUB_AGENT` is set too: every admin command that has no owner request refuses while the login is active); to use that road again you `unset CREWHUB_LOGIN` on purpose (or `crewhub logout`). Commands that have no owner request say `not supported with a login yet`.
- **Agents:** with `CREWHUB_AGENT` set the CLI refuses the login. That is a convention of the CLI (every process of one user can read the file); the real guard is the server: a login can only submit requests, and only YOU can approve them in the browser.

## 3d. Retired: the stack that started by itself (macOS, CL-304; CL-672)

The CLI no longer starts a Docker stack on macOS. When a person runs a regular CLI command at a terminal, the CLI checks for a legacy install record and prints a migration notice if it finds one. Keep the Docker volumes until you have a verified backup. See [the service guide](service.md) for installation and restore instructions.

Existing scripts can still pass `--no-autostart` or set `CREWHUB_NO_AUTOSTART=1`. Both have no effect.

## 3e. Where crewhub looks for herdr, claude and codex (CL-297)

crewhub runs `herdr`, `claude`, `codex` and `opencode` itself only to look (the doctor, `models refresh`, the machine report) and to start an agent. It finds them in this order, **by listing folders only, never by running a shell**:
1. your `PATH`;
2. the folders you add in **`CREWHUB_PROGRAM_DIRS`** (colon separated, absolute). A bad entry is skipped and the doctor says so in one line (`program_dirs: skipped ...`), it is never an error;
3. the usual places: `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, `~/.cargo/bin`, mise's shims and `~/.bun/bin` (checked as they always were), then `~/.local/share/pnpm` and `~/.npm-global/bin`;
4. nvm: `~/.nvm/versions/node/v*/bin`. With several node versions, the **newest by version number that holds the program** is used (never by date, and nvm's own default alias is not read).

Your own folders, pnpm, npm's prefix and nvm are held to a **stricter rule** than `PATH` is. The folder itself must be a real folder (not a link) with every ancestor up to `/` owned by you or root and not writable by others, and its name must have no `:`. The program's path is then made real **once** (every link followed), and that one path is checked as a whole: a regular file of yours or root's that others cannot write, executable, with every folder up to `/` owned by you or root and not writable by others. It must be the program itself, not a **shell shim** (a script starting with `sh`, `bash`, `zsh` ... or `env` with options or assignments is refused). What is run is exactly that checked path; nothing is resolved after the check.

**asdf and volta users add nothing here.** Their `~/.asdf/shims` and `~/.volta/bin` hold dispatchers, not programs, so crewhub does not look there. Their tool is found when its real folder is on the `PATH` or in `CREWHUB_PROGRAM_DIRS` and passes the check above.

When a program was found somewhere the plain `PATH` does not reach, `agent start` puts that folder, and (when the pane has no `node`) the folder of the `node` that was found, in front of the agent pane's `PATH` (one extra `export PATH='<folders>':"$PATH"` line, the folders quoted as one word, so a space in a name is fine; a folder whose name has a `:` is refused with one sentence, because it would split the PATH). If the tool came from one of the stricter sources and a `node` sits **beside** it that does not pass the check, the start is refused with one sentence before anything is made, because the pane would pick that `node` first (a tool from one of the usual places, such as Homebrew's folder, keeps today's trust: no such check). `crewhub` also runs `herdr` from the folder it found it in.

If the doctor says a tool "was not found", install it or add its folder to `CREWHUB_PROGRAM_DIRS`. If it says "claude is not logged in", run `claude auth login` in a terminal (`codex login` for codex).

## 3b. What proves a start, and what claude may do without asking (CL-238)

- **The proof is crewhub in the pane reaching the server (F3).** After the start `crewhub` types one line (it says that crewhub started the agent and checks that it can reach crewhub, and asks it to run exactly
  one command, `crewhub me --proof <code>`, and reply with the line it prints). **What `ok` proves, exactly: the token `proof-<code>-0-<code>` stands in the pane after the typed line (and no non-zero token
  of that code does).** crewhub prints it only after the server answered with the pane's own agent, but the start cannot tell that print from the same text written by the model: the typed line does not show
  the token's form, yet the form is no secret (the code is in the typed line), so a model could write it without running the command. **For a lead whose own key's last use can be read,
  `ok` also proves that the lead's own key reached the server. For a lead started by the host watch** the lead's last-seen time must move too, but that time also moves by that lead's admin key, so it is
  not proof of the pane's own key alone. **For a lead started by hand, a lead whose key cannot be read (a login), a worker and the postman** there is no second proof: `ok` proves only that the token stands after the typed line, printed by crewhub, or repeated or written by the model, as before this change. `crewhub me --proof <code>` prints `proof-<code>-0-<code>` only on an HTTP 200 of `GET /api/auth/me` whose principal is the pane's own agent (`CREWHUB_AGENT`;
  a worker's is the shared builder key). For every failure of crewhub itself once `<code>` is well formed it prints `proof-<code>-<a non-zero code>-<code>`: no or a malformed `CREWHUB_AGENT`, no key file,
  a refusal, no server, an answer that is not 200 or cannot be read, another identity, an exception. Only `-0` is proof, and any non-zero token of that code wins over it. The token ends in the code
  again, so nothing written after it can be read as part of it. Nothing at all is printed when there is no `crewhub` on the pane's PATH (127), when Python cannot start, when the program file cannot be
  loaded, when the process is killed, or when its stdout is closed: those end as `did not answer`. The
  command is one plain `crewhub` command, so the settings file's one rule (`Bash(crewhub *)`) covers it and claude asks nothing. The start is `ok` only when `proof-<code>-0-<code>` shows in the pane AFTER the typed line, and no non-zero token does
  (the typed line is found by its whole request, `Run exactly this one command … it prints.` with the code in it, so an older screen, or a screen that scrolled that request away and shows only the
  command, never counts; an agent that quotes the whole request back would still make one: not closed, the threat model is honest mistakes). A lead's own key must ALSO have its last-use stamp moved on the server (the server writes the
  stamp at most once a minute, so a call within a minute of an earlier one can leave it: that case says so and a new start after a minute passes); the postman and a worker are proven by the reply alone (the postman's key is used by its
  background watcher all day, so its use proves nothing). What the proof IS on the two roads that cannot read a key: **by hand (`lead start`) it is the proof line in the pane** (a key's use cannot be read there without an admin key);
  **by host watch it is the proof line in the pane AND the lead's last-seen time moving**, both required (an admin key of that lead moves the time too, so it is never proof of the pane's own key alone). It is text read from the
  screen, not a receipt: anything that writes to that pane could print the word (the threat model is honest mistakes, not hostile code). Not told apart any more: a pane with no `crewhub` on its PATH (127) prints nothing,
  so it ends as `did not answer` (the start puts the client's own folder first on the pane's PATH, and `crewhub doctor`'s `crewhub command` check runs before any pane).
- **`setup` on a second run** never reports a bare `ok` for an agent herdr already lists: its step answer is **`already_running`** (a word of `setup` only; `ok` is a start that was proved) with the line `already running (not started again, not proved again; herdr says it is <status>)`, or, when herdr says `blocked`, `start_unproven` and that the agent asks a question in its pane. The LAST word of `setup` is `already_running` when nothing was started and proved in that run (exit code 0), `ok` when at least one agent was; a script that wants a proved start reads for `ok`.
- **If the program asks a question of its own** (herdr says the agent is `blocked`: an approval dialog) crewhub says so once, `<name> asks a question in its pane: answer it there (herdr session <s>)`, and types NOTHING into a pane that is
  already blocked: it waits (up to 10 minutes in all, a few seconds more for the calls it makes) until the question is answered, then types its one line. It never presses a key into that dialog. A run that ends blocked says so in its result line.
- **claude starts with ONE extra permission:** `--settings <config>/claude/permissions.json` (default `~/.config/crewhub-loops/claude/permissions.json`, 0600, in a folder of its own, 0700, written once), which adds the allow rule **Honestly: a check, and then a path.** Before it is written, every folder above it is checked by the rule the CLI holds its own tools to (root's or yours, not writable by group or others, links checked); a folder others can write stops the start with one sentence. Claude opens the path later, so what keeps the file yours is that every folder on the way is closed to others (the same user is out of scope).
  `Bash(crewhub *)`: the crewhub command with any arguments. It adds nothing else, and your own claude settings still apply (a stricter rule of yours still wins; other commands ask or not as YOUR settings say). The file must be
  byte for byte what crewhub writes: if it was changed, the start stops and names the file (remove it; crewhub writes it again). The result line says `claude may run the crewhub command without asking`.
  **To let claude do more yourself**, answer "always allow" on a question in the pane, or use claude's own settings (`~/.claude/settings.json`); not this file. codex keeps `-a never -s workspace-write`; opencode is started with the model only.

`crewhub host watch` is one of the service's jobs: `crewhub service install` installs and runs it (Linux `infra/service/crewhub-host-watch.service`, a systemd user unit; macOS `infra/service/launchd/dev.crewhub.host-watch.plist`;
Windows: inside WSL, as on Linux). It uses the host key the service made.

`crewhub service purge-my-data` (CL-568) lists your data (uploads, backups, `adopt.log`, the database) with each file's size. At a terminal, after you type the full install id
and then `DELETE MY DATA`, it stops the service (it disables nothing), deletes exactly that list file by file (each hashed, with progress, and checked again right before it goes; a file changed after the list stays)
together with the keys the service made for this install (only as its own record names them), and leaves the service stopped: `crewhub service start` runs it again with an
empty database. Without a terminal it only lists. The host watch's own files and your own keys are never touched. See `docs/service.md`, "Purge my data".

## 3g. `crewhub project archive` (CL-542)

```sh
crewhub project archive <project-slug> --message <the id of the owner's chat message>
```

Makes a project read-only and hides it from the lists (Settings > Projects can restore it). For a person the action is in the web: Settings > Projects > the project > **Danger zone > Archive project**, with its confirm step; with your login the command points you there.
For the **crewhub lead** (its admin key) it is a **delegated write**: you send a chat line to the lead (any plain words naming what is wanted: the server reads nothing out of it) and then **click Confirm** on the card under that message
(every bound request waits for the click; the English line confirms nothing by itself); the lead runs the same command again after the click. The same refusals in the web and the CLI, each one sentence: the Inbox; **open tickets** ("Close or move its N open
tickets first": any ticket not Done and not archived); **a running lead** ("Stop its lead first: it is running now and this is the only live project it leads": the project's lead agent has its lane seen running by the probe within the last minute, and it leads no other live project); **work in flight** (messages not delivered, a draft release). When the project's lead is running and leads other live projects, the confirm step in the web and the lead's confirm card both say so before the click ("loop-lead is running and leads 2 other projects"); a stale revision (read again once by the CLI).

## 4. The admin key of the crewhub lead

It identifies the enabled crewhub lead and is not enough for a privileged change: a new agent still needs your chat line (step 2), a protected agent
(the coordinator, the crewhub lead, a protected agent, the postman and the team probe) also an owner ticket (`--ticket`). When you give the role to another agent in Settings > Agents, the previous
holder's admin keys stop working at once. A missing or unusable key file is `no_key`.

## 5. Revoking a key

Settings > Agents > the agent > its key > **Revoke**, then confirm (you, or the crewhub lead for an agent of its own project). The next start of that agent ends in `no_key`: a revoked
key is never replaced by a command; only you give the agent a new one. `crewhub agent stop <name>` leaves the key as it is.

## 5a. Signing out while the disk is full

If crewhub starts again while the disk is still full, a session that was signed out in that time can work again. Change your password when there is room: that ends all your other sessions.

## What is not there yet

- You cannot run `crewhub setup` or `crewhub lead new` with a key of your own: they need the crewhub lead's admin key, so they are run in the crewhub lead's pane.
- The button **Start the lead again** is in the web's setup step (Continue setup > Crewhub lead), not yet in Settings > Agents. It asks through `POST /api/agents/<name>/start-request` and `crewhub host watch` answers it; for a lead that is already running the answer is `name_taken` and nothing is started.

## What differs per system

| | Linux | macOS | Windows |
|---|---|---|---|
| key directory | `~/.config/crewhub-loops/secrets` | `~/.config/crewhub-loops/secrets` | the Linux column inside WSL |
| reaching the API | Unix socket | `CREWHUB_LOOPBACK_PORT` (Docker Desktop) | inside WSL as Linux |
| Python | 3.11+ | system 3.9 is too old: `old_python` says how to install 3.13 | inside WSL |
| herdr and programs | `PATH` | `PATH`, Homebrew, mise | WSL until herdr is proven natively |
| `host watch` | systemd user unit | launchd agent | the Linux column inside WSL |
