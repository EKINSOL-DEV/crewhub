# Plugins: how to make one

This page is written for people who make or review a crewhub plugin. The skill `crewhub-plugin` (`skills/crewhub-plugin/SKILL.md`, served to agents by the existing skills route) is the shorter form of this page, for an agent, and it is loaded **only** when an agent is asked to make a plugin: it is in no standing briefing. The skill is installed like the lead skill:

```sh
crewhub skill install crewhub-plugin --target claude --dest ~/.claude/skills        # codex: --dest ~/.codex/skills, opencode: --dest ~/.config/opencode/skills
crewhub skill install crewhub-plugin --target claude --dest DIR --from-dir <checkout>/skills   # offline, from the release on disk, no key
```

The builder key cannot fetch the skill from the skills route, so a builder working in a checkout reads `skills/crewhub-plugin/SKILL.md` or installs it with `--from-dir`. If this page, the skill and the code differ, the code wins and the text is wrong.

## 0. What this is, and the one thing to know first

A crewhub plugin adds a project tab, a ticket card and its own routes and tables to crewhub-loops. This text is for making one. Load it only when you are asked to make or change a plugin; it is not a standing rule for anything else.

**A plugin is trusted code in the API process.** It is plain Python that runs inside the server with the server's rights, and plain React built into the web app. Nothing walls it in: the rules below are what the loader checks where it can, and what a reviewer holds the plugin to. A plugin is read like a pull request before it is installed, and installing is a deploy.

**A plugin of your own cannot be switched on while the project roles are on, and on a new installation they are on from the start.** The owner has to turn them off first, in Settings > Features. Then the roles decide nothing any more, in any project: every person with an account can work in every project again, except a restricted person, and agents can write in every project unless the agent write boundary is on. The roles cannot go on again while your plugin is on. Know this before you begin. The plugins that come with crewhub do not have this limit.

Where an answer here and the code differ, the code wins and this text is wrong: say so in your PR.

## 1. The shape of a plugin

One folder, `plugins/<id>/`, at the repo root. The id is 2 to 24 characters of `a-z`, `0-9` and `-`, and it is the folder name byte for byte.

| file | what it is |
|---|---|
| `plugin.json` | who it is and what it needs (section 2) |
| `plugin.py` | `register(ctx)`: its routes (section 3) |
| `migrations/NNN_name.sql` | its own tables, numbered 1..n by itself (section 4) |
| `web/index.tsx` | its screens: a default export (section 5) |
| `i18n/en.json` | its words for the web part (section 5) |
| `README.md` | what it is, its routes, what review checks (hello's is the model) |

A folder in `plugins/` whose name starts with `.` or `_` is skipped by the loader, and so is a file (`plugins/ruff.toml`). `plugins/intake` holds only the tables of Intake, no `plugin.json` and no code (below). Every other DIRECTORY in `plugins/` is a plugin and must be valid: **one bad plugin stops the whole server from starting**, with one plain sentence naming it. A plugin of your own that was fine and no longer fits a newer crewhub is left out instead (section 2). Test your plugin before you push.

## 2. `plugin.json`, field by field

Unknown fields are refused. The file is at most 16 KiB. Keys are camelCase.

```json
{
  "id": "hello",
  "version": "0.1.0",
  "title": "Hello",
  "sdk": 2,
  "requires": { "hooks": ">=2.1.0 <3.0.0" },
  "commands": ["comment.create"],
  "contributes": { "projectTabs": ["greeting"], "ticketCards": ["greeting"] }
}
```

- `id`: `[a-z0-9-]{2,24}`, equal to the folder name. Its tables are named `p_<id>_...` with each `-` of the id written as `_` (`demo-other` owns `p_demo_other_...`).
- `version`: SemVer: `major.minor.patch`, an optional prerelease (`1.3.0-beta.2`) and optional build metadata (`+build.7`, ignored when versions are compared). A version the manifest allowed before (digits only, leading zeros too, such as `01.2.3`) still loads; the catalogue reads it as `1.2.3`, and Settings > Plugins keeps the string as written. It is yours to bump.
- `channel` (optional, CL-848): how mature the plugin is: `experimental`, `alpha`, `beta`, `stable` or `nightly`. Without it the plugin is `stable`. It is shown in the catalogue and gives no extra right.
- `requires` (required, CL-848): `{"hooks": ">=2.0.0 <3.0.0", "features": {"releases": ">=1.0.0 <2.0.0"}}`: a range of the hook API and of other features by feature ID. An SDK 2 plugin must give the `hooks` range and it is checked against the server's hook API at startup (section 12; a range that excludes it leaves the plugin out). A plugin that needs a left-out plugin is left out too (see below). A dependency cycle through an SDK 2 plugin stops the start with `hooks_invalid`. A range is versions joined by spaces, each with `>=`, `<=`, `>`, `<` or `=`. A prerelease version matches a range only when the range itself names a prerelease of that version (so `2.0.0-beta.1` is not in `>=1.0.0 <2.0.0`). The catalogue reports whether each dependency is installed at such a version, whether or not a project has it on. For ordinary plugins, feature ranges are informational for project routes. When a plugin declares `access`, the server enforces `requires.features` on project routes and checked writes. Each required feature must be on in that project, meet its version range and satisfy its own requirements. Project hooks also run only when their dependencies are satisfied. A plugin `id` equal to a built-in feature ID (`releases`, `milestones`, `release-report`, `watchdog-nudge`, `deploy`, `automations`, `scheduled-tasks`) or to a setting's ID is left out (below). So is `intake`, the name of a plugin crewhub makes itself.
- `access` (optional) requests project permissions (section 6). **It is not promised and may still change**, so an editor that uses the schema marks it. A plugin declaring it cannot declare commands or host tasks, register timers or any hook but `after_event`, or use `ctx.enabled_projects` or `ctx.enabled_by`.
- `listens` (optional, not promised): `true` for a plugin that uses `after_event` (section 12, **What a plugin hears**). Without it such a plugin is not valid, and the server does not start.
- `title`: 1 to 60 characters. It is the name people see (and in the "plugin is off" sentence).
- Set `sdk` to the integer `2`. A manifest without it stops the start. A plugin with another number is left out (below). Section 12 describes registration and the hook API.
- `contributes`: `projectTabs` and `ticketCards`, each a list of ids (`[a-z0-9-]{1,24}`). The ids must match what `web/index.tsx` exports (section 5); a tab or card is shown only when it is listed here AND the plugin is on for the project.
- Omit `secrets`, `hosts` and `installationWide`. They are not promised, and an editor that uses the schema marks them. The server still accepts an empty list; a list with something in it fails validation with `invalid_manifest`.
- `hostTasks` (the names are promised, the answers are not, see section 7b): the NAMES of the fixed tasks the plugin may ask this computer for (section 7b), each on the core's own closed list (`twg.bitbucket.prs`, `git.gh.commits`, `git.gh.prs`, `git.gh.issues`, `git.gh.rate`, `git.gh.search`; `git.clone` is the core's own and a plugin cannot ask for it: the list is `CORE_TASKS` in `plugins/host_tasks.py`). A plugin can add nothing to that list.
- `commands` (optional): the NAMES of the core commands the plugin may ask for (section 12), unique, from the core's closed list; a name outside it stops the start with `invalid_manifest` like the other rules. For an SDK 2 plugin `hostTasks` and the command `host_task.ask` go together: one without the other stops the start.

What stops the start (each is one sentence naming the plugin): an id that is not 2 to 24 of `a-z0-9-`; a folder that is a symlink, or a symlink anywhere inside it; no `plugin.json`, one over 16 KiB, or one that is not valid (the sentence lists the fields); an `id` that is not the folder name; a missing `sdk`, or one that is not a whole number; **two plugins where the table prefix of one is the beginning of the other's** (`demo` and `demo-other`: `p_demo_` begins `p_demo_other_`); no `plugin.py`, or one that fails to import, or has no `register(ctx)`, or whose `register` raises; a `hostTasks` name the core's closed list does not know; and any migration problem (section 4). The loader also rejects a non-empty `secrets`, `hosts` or `installationWide` (`invalid_manifest`), no `requires.hooks` (`hooks_invalid`), a `commands` name outside the closed list, `hostTasks` without `host_task.ask` or the reverse, and a dependency cycle in `requires.features` (`hooks_invalid`).

**A folder with nothing in it is no plugin.** The server starts without it, and it counts as a plugin whose folder is gone. The log and, for an admin, Settings > Plugins name the folder. A hidden file (a `.DS_Store` too) or an empty folder in it is something, and then the rule above holds. The folder `intake` is the exception: it can hold rules, so when it is empty the server does not start, and the log says to put it back from the same version of crewhub.

### A plugin that no longer fits is left out

An update of crewhub does not stop the server over a plugin of your own that was fine before. The server starts without that plugin when:

| Reason | Meaning | What helps |
|---|---|---|
| `reserved_id` | crewhub now uses the id for a feature of its own | rename the plugin (below) |
| `prefix_overlap` | its table names overlap tables kept here from a plugin that is gone ("Data stays", section 4) | rename the plugin (below) |
| `hook_version` | its `requires.hooks` range does not include this server's hook API | a version of the plugin made for it |
| `sdk_version` | its `sdk` is not 2: a plugin of SDK 1, which crewhub no longer runs, or of a newer SDK | a version of the plugin made for it; its maker moves an SDK 1 plugin with the steps of section 12 |
| `check_not_allowed` | it wants to check a change that no plugin may check ("Checks that can refuse a change", below) | a version without that check |
| `requires_left_out` | it needs, in `requires.features`, a plugin that is left out; the message names the chain | solve that plugin first |

- **Nothing of it runs on the server:** no code, migration, route, timer or hook. It has no switch, and its pages are gone. The browser still loads its web part with the rest of the app, as it does for a plugin that is off, and shows nothing of it.
- **Nothing of it is lost:** its tables, project switches and approved permissions stay, and it works again once it fits. A version that asks for more access, or for a hook range outside the approved one, needs a new review first. After `hook_version` that is nearly always so. A secret that was entered for an SDK 1 plugin stays stored too, but SDK 2 cannot read it. An admin removes it in Settings > Plugins, under "Secrets nothing uses": that lists the name of every stored secret that no running plugin reads, also of a plugin whose folder is gone.
- **It is told:** Settings > Plugins shows it as "Not running", with the reason and what helps, and an old link to its tab says so too. The log has one line at every start, `plugin <id>: left out (<reason>)`. For a folder with the name of a built-in there is a second line: which folder it is, and what does not run now. `GET /api/plugins` lists it in `leftOut`, and `GET /api/health` too for a signed-in caller. An admin who has crewhub open in a browser when the server starts gets one notification per plugin and version. Whoever opens it later does not, and neither does the desktop app: Settings > Plugins always shows it.
- **You can ask beforehand.** `crewhub-plugin-check` of the new version says the same about everything in this section, without starting it. `crewhub service update` asks it for you. Or ask it yourself: [with Compose](compose.md#update-it), [with a source installation](install-source.md#start-stop-and-recover). It runs no plugin, so it does not see one whose code fails, or whose migrations do (a gap in the numbers, a table that is not its own, an applied migration that was edited). Try a plugin you changed on a copy first.
- **Everything else stops the start as before.** So does a genuine package of crewhub itself (`git`, `bitbucket`, `hello`, `threads` and the built-ins) that does not fit this server.
- **A changed or damaged built-in is left out, and the server starts.** This holds for a folder named `automations`, `deploy`, `milestones`, `release-report`, `releases`, `scheduled-tasks` or `watchdog-nudge` that is not crewhub's own, unchanged package, so also for a plugin of yours with such a name. The reason is `reserved_id`. Put back the folder of this version, or rename your plugin. When crewhub's own folder is right except for a file or a folder that somebody put in it, the message names that: take it out. A `.DS_Store`, which Finder makes on a Mac, does not count. The feature is never silently gone: its switch stays, and the project's Features table says whether it keeps working or its new work waits. New work waits only where a setting lets that package decide.

**To rename a plugin**, choose a name that was never used in this installation, and change all of these. With only a part of them the server does not start, or the plugin fails when it is used:

1. the folder `plugins/<old name>`;
2. the `id` in `plugin.json`;
3. every table and index name in `migrations/*.sql`: each begins with `p_<name>_` (a `-` in the name is a `_` here);
4. the same names in `plugin.py` and the rest of its code.

- The new name has 2 to 24 characters. When the plugin has tables, it does not begin with the old name and a `-`: its tables would overlap the old ones.
- **Take a name that no plugin had here before.** A plugin that was removed leaves its project switches, secrets, tables and approvals under its name. Before you remove a plugin for good, revoke its approvals and switch it off in every project. Its secrets can be removed afterwards too, in Settings > Plugins.
- Under such a name the plugin is a new one: it starts with empty tables, is off in every project, needs its own approvals and has no secrets. What it kept stays under the old name.
- A plugin that names the old id in `requires.features` needs the new id there too. For `reserved_id` it would otherwise start again, tied to crewhub's own feature of that name.

**A plugin made by somebody else can refuse nothing in crewhub, so do not build a protection on it.** It can say no on its own routes, and that is all: no hook open to it can stop a change.

### Intake ships its storage only

The folder `plugins/intake` brings the tables of Intake and nothing else. Its switch, its routes and its screens are part of crewhub itself. Intake is off in every project until an admin approves it there and switches it on. As it is now, Intake cannot be switched on in any project: a part of it is not ready yet. The names `intake` and `intake-...` belong to crewhub: a plugin of yours with such a name is left out, and what it kept stays as it is. Intake does not touch an older switch, migration record or table under `p_intake_`: when it finds one, or a plugin with such a name, it stays unavailable, everything else starts, and the log says why. Back up the database and the plugin folders before you move such a plugin to another name. What an admin can erase of a request, and what stays, is in [Intake: erasing a request](intake-erasing.md).

### Threads ships its switch only

The folder `plugins/threads` holds the switch of each project and the texts and pages of Threads. Its tables and its routes are part of crewhub itself. Threads is off in every project until an admin switches it on there. Off, nobody can read or write in it, and everything written stays. What an outside agent does with it is in [An external bot](external-bot.md#threads).

## 3. `plugin.py` and what `ctx` gives

`plugin.py` exports a synchronous `register(ctx)` function. The loader calls it once with an `Sdk2Context`. Register routes on `ctx.router` and return `None`.

**Routes.** `ctx.router` is a FastAPI `APIRouter` mounted at `/api/plugins/<id>`. Every route of it needs a signed-in PERSON: an agent key, the lead's admin key and the builder key are refused. Keep the route subject to the project’s existing access checks.

- Include `{slug}` or `{ref}` in each route so the server can check whether the plugin is enabled for the project. Routes with neither parameter prevent startup.
- **The switch is checked from the path.** If a route's path has `{slug}`, the plugin must be ON for that project; if it has `{ref}` (a ticket key or id), the project is resolved from the ticket on the server and the plugin must be ON there; with BOTH, both are checked. Off gives `409 plugin_off` in a plain sentence. A route can also return `409 plugin_off` with the switch on if project access is missing or revoked, or a required feature is unavailable (section 6). A route with NEITHER stops the start: put the project in the path (`/projects/{slug}/...`, `/tickets/{ref}/...`) and never take a project from a body or a query for a decision.
- To know who calls, add a parameter `principal: Annotated[Any, Depends(ctx.person)]`; `principal.id` is the person, `principal.is_admin` is true for a human admin. `ctx` has no admin helper: a route that must be admin-only checks `principal.is_admin` itself and refuses with a plain sentence: `raise ApiError("forbidden", "Only an admin can change this")` (`from crewhub_loops.api.errors import ApiError`; `forbidden` is 403, `not_found` 404, `conflict` 409, `validation_error` 400).
- **A setting of the whole installation** (one value, not one per project) still gets its routes under `/projects/{slug}/...`: the switch then applies and nobody reaches it through a project where the plugin is off, and the value is one row.
- `/api/plugins/<id>/secrets/<name>` belongs to the core (the Settings screen). A plugin does not register that path.

**What `ctx` gives** (these, and nothing else, are the gateway; read `services/api/src/crewhub_loops/plugins/context.py`):

| member | what it does |
|---|---|
| `ctx.id`, `ctx.manifest` | the id and the parsed `plugin.json`. Not promised |
| `ctx.router` | the router above |
| `ctx.read` | a reader: `ctx.read.query(sql, params)` and `.query_one(sql, params)` (rows are `sqlite3.Row`). It writes nothing: a statement that writes, `RETURNING` included, is refused. It can read any table, but **only your own tables are promised**: a migration of crewhub may change or remove every other table and column. Take a fact about a project, a ticket or this computer from `ctx` instead. Never read `plugin_secrets`, another plugin's `p_...` tables, or `host_tasks` (use `ctx.host_task_result`). |
| `ctx.write()` | a context manager: `with ctx.write() as tx:` is one transaction. `tx.execute(sql, params)` accepts only `INSERT`, `REPLACE INTO`, `UPDATE` and `DELETE FROM` of a table named `p_<id>_...` (no `WITH`, no leading comment, no `schema.table`); anything else raises. `tx.query` / `tx.query_one` read, and may also run a write that returns rows (`UPDATE ... RETURNING`) on your own tables. `tx.execute` returns a read-only, cursor-shaped result (iteration, `fetchone`, `fetchmany`, `fetchall`, `description`, `rowcount`, `lastrowid`) over the rows of a `RETURNING`, not a cursor: it cannot run a further statement. Virtual tables (such as FTS5) and `pragma_*` table functions are not available to plugin statements: SQLite asks to run a `PRAGMA` for them, and that is refused. SQLite itself checks every statement you run (`execute`, `tx.query`, `tx.query_one`, `ctx.read`): a write to a table that is not `p_<id>_...` (however it is spelled: quoted, after a comment, inside a `WITH`, from a trigger), a schema change, `ATTACH` and `PRAGMA` are refused with an error naming the table (or the command; a schema change is named as such). A `ctx.write()` opened inside another `ctx.write()` of the same plugin on the same thread is refused at once (a 409 in a route); finish the first block, or read with `ctx.read` inside it. |
| `ctx.project(slug)` | the project row (404 when none). Promised columns: `id`, `slug`, `key`, `name`, `archived_at` |
| `ctx.ticket(ref)` | the ticket row (404 when none); its `project_id` is its project. Promised columns: `id`, `key`, `project_id`, `title`, `status`, `archived_at` |
| `ctx.active_project(project_id)` | the project row (the same promised columns), 409 when the project is archived: call it before a write into a project |
| `ctx.comment(ref, actor_id=..., text=...)` | adds one comment (plain text) on a ticket through the core's comment function, as `actor_id`; returns the row, of which only `id` is promised. **`actor_id` must be the person of the request** (`principal.id`): the server refuses any other value (403). It works only while that person's click on your plugin runs, and only on a ticket of the project that was clicked, while your plugin is on there ("In whose name", below). This is the ONLY way to write a comment. Call it OUTSIDE `with ctx.write()`: it opens its own write, and nesting it answers 409. |
| `ctx.this_machine()` | THIS computer (CL-768: crewhub runs on one device): a `ThisMachine` with its host `id` and `twg_installed` (what its latest report says; None: not known), or None when crewhub cannot ask it (no computer enrolled yet, or the container road, whose local key only reports folders). There is no label and no other computer. |
| `ctx.twg_installed(host_id)` | whether a computer's latest report says `twg` is installed (None: not known). `this_machine()` already carries it. Not promised: use that one. |
| `EnabledProject.folders_host_id` | Retired in CL-768. Reading this property in a route returns `409 conflict`. Use `ctx.this_machine()` to get the working host. SDK 2 has no `usable_machine`, `usable_machine_from`, `usable_machines` or `machine_label` methods. |
| `ctx.first_repo(project_id)`, `ctx.user(user_id)`, `ctx.enabled_projects(limit)`, `ctx.enabled_by(project_id)` | the project and person facts the Git plugin needs, by name instead of SQL on `project_repos`, `users` and `project_plugins` (CL-713): a project's first live repository (owner, name, default branch; "first" is the release target when the project has one, else the one highest in the project's list), a person's account (role, disabled, display name), the live projects THIS plugin is on for (`id`; its `updated_by` is who last changed the switch and is not promised) and who LAST changed the switch for one project (`ctx.enabled_by(project_id)`: the person who switched it on, or off, most recently; `None` when there is no row), so never read it as "who switched it on". Not promised: `ctx.user` and `ctx.enabled_by`. |
| `ctx.now()` | the current time, as the server writes it |
| `ctx.person` | the dependency for the calling person (above). Promised of that person: `id`, `display_name` and `is_admin`. `is_admin` is about the whole installation: it does not say what the person may do in one project |
| `ctx.settings(section)` | the values of a settings section of your `plugin.json` (section 7a): what an admin published last, and your defaults for the rest. Never a draft. Not promised |
| `ctx.secret`, `ctx.http` | reserved interfaces with no permitted secret names or external hosts (section 7). Not promised |
| `ctx.host_task(name, values, host=None, *, asked_by)` | asks THIS computer for one fixed task (section 7b); `host` is left out (this computer's id still works; any other id is `404 not_found` "No such host"). `asked_by` is the route's own principal (`Depends(ctx.person)`), always a person; the server refuses anybody else (403), and refuses it outside a click ("In whose name", below). Returns the task: `id`, `values`, `state`... Like `ctx.comment` and `ctx.host_task_result`, call it OUTSIDE `with ctx.write()` (each opens its own write; nesting answers 409). |
| `ctx.host_task_result(task_id)` | one of THIS plugin's tasks as it stands now: `state` (open, claimed, answered), `answer` (the word), and with `ok` its `version` and `result`; None for an unknown id or another plugin's. |
| `ctx.every(seconds, fn)` | runs `fn()` on a timer (CL-501 S2): `seconds` is a whole number from 60 to 86400 (anything else stops the start with one sentence), at most 4 timers per plugin. Call it in `register(ctx)`; the loader starts the timers after every plugin loaded (the first run is about 5 s later) and stops them (a stop flag and up to one second shared by all timers, within the shutdown budget in section 12), before unload hooks and before the database closes. `fn` is plain sync code: it runs in a worker thread, never overlaps itself (the wait starts when it ends, so a slow `fn` cannot pile runs up), and a `fn` that raises is logged by plugin id and exception name only and does not stop the timer. **A timer cannot write a comment or ask a host task**: nobody clicked. Do that on a route. The one exception is the timer of the Git plugin that comes with crewhub, for its own fixed tasks. |
| `ctx.hooks` | collects supported hook implementations during registration (section 12) |

**In whose name.** The server keeps the click: who clicked, on which plugin, in which project. `ctx.comment` and
`ctx.host_task` work only while it runs and only in that person's name. It ends when your route is done, before the
answer goes out, so work that goes on after that (a background task, a thread, a streamed answer) is refused. A thread
or a pool that you start yourself does not know the click, also not while the route waits for it: call `ctx` from the
route. Switched off meanwhile: refused too. A comment goes only to a ticket of the project that was clicked, also when
your plugin is on in the other project. A comment needs a request that changes something (POST, PUT, PATCH or DELETE):
opening a page (GET) writes none, but it may ask a task. A `git.gh` task takes only a repository of the project that was
clicked. For `twg.bitbucket.prs` the server cannot check that: take the repository from what your plugin saved for the
project of the route, never from the request. This stops mistakes. A plugin runs inside the server, so it is no wall
against code that means harm.

**What you can count on.** The names in [`docs/plugin-api/`](plugin-api/hook-api.json) stay as they are through hook API 2.x: the hooks, the commands and the names on `ctx` in `hook-api.json`, and the fields of `plugin.json` in `plugin-manifest.schema.json`. The table above adds a few columns and fields, each called promised there, and the list below adds what some names give. **Everything else can change or go at any time, without notice**, also when this page describes it or a plugin of crewhub uses it. The list is short on purpose. A name is added when a plugin from outside can really use it.

- **Not promised, although `ctx` has them:** `enabled_by`, `http`, `id`, `manifest`, `secret`, `settings`, `timers`, `twg_installed` and `user`.
- **Not promised, although `ctx.write()` has it:** `ask`. It asks the project roles, and works only in the plugins of crewhub itself. Leave that line out when you copy Hello.
- **Not promised, although `plugin.json` may have it:** `access`, `forAgents`, `listens`, `settings` and `statuses`.
- **Promised of what a name gives.** A test holds these, and what the table above calls promised (`services/api/tests/test_plugin_promise.py`):
  - `ctx.read`: `query` and `query_one`. Inside `ctx.write()`: `execute`, `query` and `query_one`.
  - `ctx.hooks.register`, and `from crewhub_loops.hooks import hookimpl`.
  - `ApiError(code, sentence)`, and `from crewhub_loops.api.errors import ApiError`.
  - `ctx.first_repo`: `owner`, `name` and `default_branch`. `ctx.enabled_projects`: `id`. `ctx.this_machine`: `id` and `twg_installed`.
  - A host task: `id`, `state` and `answer`. Not which word the answer is, and not `result`.
- **No event is promised.** No plugin receives one yet.
- **The limits are promised too:** at most 8 commands, 8 host tasks and 16 features, a title of up to 60 characters, and timers from 60 to 86,400 seconds. They do not get stricter. `core_min` in `hook-api.json` is for crewhub's own timers and is no promise to a plugin.
- **Tabs and cards:** a plugin may have as many as it lists. How they are shown is not promised: crewhub chooses that itself, for example in a menu when there are many.

Core tables are never written by SQL: the core's own domain functions are the only writers, and `ctx` offers the ones a plugin may use (`comment`). If you need another, ask the lead: it is a change to the core, not to your plugin.

## 4. Migrations

New files also go through the [repository migration check](build-from-source.md#review-database-migrations).
An exception there leaves the plugin rules below in force.

`plugins/<id>/migrations/001_name.sql`, `002_...`: three digits, an underscore, lower-case letters, digits and underscores, `.sql`. They are numbered 1..n with no gap and they only grow. They are the plugin's own: the core's `user_version` is never touched, and how far a plugin has run is kept in `plugin_schema`.

- All pending files of one plugin run in ONE transaction at start-up. Migrations run after `register(ctx)` and the route checks. Database access is closed during registration. Migrations finish before routes are mounted. A changed file that was already applied (its checksum is kept) stops the start; so does a folder with fewer files than were applied. To change a table, add a new numbered file.
- Every statement must begin with `CREATE`, `ALTER`, `DROP`, `INSERT`, `REPLACE INTO`, `UPDATE` or `DELETE` (leading comments are fine) and its target must be named `p_<id>_...`. An index is named `p_<id>_...` too. After the run the loader compares what exists with what existed: any new table, index or trigger not named with the prefix stops the start, in the main and in the temp schema.
- A migration may NOT contain: `PRAGMA`, `ATTACH`, `DETACH`, `VACUUM`, `REINDEX`, `BEGIN`, `COMMIT`, `ROLLBACK`, `SAVEPOINT`, `RELEASE`; any `TEMP` or `TEMPORARY` object (a temp table is searched before the core table of the same name, and would shadow it); **any `CREATE TRIGGER` or `CREATE VIEW`** (plugins can define tables and indexes only); **any schema-qualified name** (`main.x`, `temp.x`, anything of the form `a.b` outside a string or a comment); and `ALTER TABLE ... RENAME TO` a name without the prefix (`RENAME COLUMN` is fine).
- A column may `REFERENCES` a core table (hello's `project_id` does). Reading core tables in an `INSERT ... SELECT` is allowed; writing them is not.
- Data stays: switching a plugin off, or deploying without it, keeps its tables and rows. So an id may not overlap the id of a plugin that was installed here before, also after its removal (`notes` and later `notes-v2`: the second is left out); a rename picks a name that does not begin with, or continue, the old one. This holds for a plugin without tables too. The one exception is a built-in this program ships, unchanged, that has no tables: today `automations`, `deploy`, `milestones`, `release-report`, `releases`, `scheduled-tasks` and `watchdog-nudge`. A plugin such as `automations-extra`, `release`, `release-report-extra` or `watchdog` starts next to it, with or without tables, and its kept tables do not stop the start. Tables it already named `p_release_report_...` stay its own. What a removed plugin left under the very name of such a built-in stays too, and the built-in starts beside it. A built-in that has tables collides again: `git`, `bitbucket` and `hello` do.

## 5. The web part

Plain React, built into the web app at build time from `plugins/*/web/index.tsx`. There is nothing to load at run time.

- **The only import is `@crewhub/plugin-sdk`.** It gives the five primitives (`Button`, `Card`, `Chip`, `Field`, `Menu`), the React hooks `useState`, `useEffect`, `useMemo`, `useCallback`, `useRef`, the query hooks `useQuery`, `useMutation`, `useQueryClient`, and the types `PluginWeb`, `ProjectTab`, `TicketCard`, `ProjectTabProps`, `TicketCardProps`, `PluginSdk`, `PluginApi`. Do not import `react`, a path of the app, or a package: that would give the plugin its own copy of React or a reach into the app. A new need is a new SDK version, not a new import. Interactive elements are those five primitives (see `apps/web/src/components/primitives/` for their props); a new component is the lead's decision, not yours.
- **Text, headings and lists:** the SDK has no primitive for them. Use plain `p`, `strong`, `h3`, `ul` and `li` with the kit's own classes (`stack`, `cluster`, `muted`, `mono`, `label`), as the Hello and Bitbucket plugins do. There is no inline-code style either: put `mono` on a `span` or a `code`. A React type is not importable (it would be an import of `react`): take the types the SDK exports, or write the props type yourself. Whatever comes from outside (a title, a name, a branch) is shown as TEXT through React, never as markup (no `dangerouslySetInnerHTML`).
- **A link to another site** is `Chip.Link` with `href`, `target="_blank"` and `rel="noopener noreferrer"`, and only when the address came in a field you checked; never an `a` of your own.
- **A screen that waits for an answer** polls with `useQuery({ queryKey: key, queryFn: () => sdk.api.get<Answer>(`/projects/${slug}/pull-requests`), refetchInterval: (query) => (query.state.data?.taskOpen ? 4000 : false) })` (`Answer` is your own type with `taskOpen`; `key` is `["plugin", sdk.id, "prs", slug]`, as in `plugins/bitbucket/web/index.tsx`) and stops when it is answered; a refresh by hand is a mutation that sets the query data.
- **Times** are written by the app's own rule, through `sdk.time` (no words of your own, no `Date` formatting, no `toLocale...`): `sdk.time.ago(iso, now?)` is "how long ago" in a sentence (`5m ago`, `3h ago`, `6d ago`; from 7 days `on 12 Nov`, with the year when it is not this year), `sdk.time.moment(iso, now?)` an exact moment (`18:00` today, else `12 Nov, 18:00`), `sdk.time.future(iso, now?)` a moment ahead in a sentence (`18:00`, `tomorrow 09:00`, `Fri 13 Nov, 09:00`). Each gives "" for a missing or bad time. Keep the clock fresh with a `useState` and a `useEffect` interval and pass it as `now`.
- **Default export** `{ projectTabs?: [{ id, label, Component }], ticketCards?: [{ id, place?, Component }] }` typed as `PluginWeb`. A card sits in the ticket page's main column unless it says `place: "side"` (the side column, under the connections; on a phone both are in Details). `id` matches a name in `contributes`; `label` is a key of the plugin's own `i18n/en.json`.
- A project tab's `Component` gets `{ sdk, slug }`; a ticket card's gets `{ sdk, slug, ticketRef }` (the ticket key). The tab is at `/p/<slug>/x/<plugin>/<tab id>`; the card shows on the ticket page, and in the phone's Details section.
- `sdk.time` is the app's time rule (see Times above). `sdk.t(key, vars?)` is the plugin's words: `key` is relative to `i18n/en.json` (`"greeting.label"` is `plugin.<id>.greeting.label` in the app's table); `{name}` in a string is replaced by `vars.name`. Every visible string goes through it: no English in the code.
- `sdk.api.get(path)`, `.post(path, body?)`, `.put(path, body)`, `.del(path)`: paths are relative to `/api/plugins/<id>` and start with `/`. Errors are the app's `ApiError`.
- Colours only through the variables of `tokens.css`; no hex literal in `plugins/*/web` or in a `.css` file of a plugin: `./scripts/check.sh` refuses it. Lint and typecheck cover `plugins/*/web`.
- The host wraps every tab and every card in its own error boundary: a plugin that throws shows one plain notice in its own place and the page around it works. Still, handle loading and error states yourself.
- The web part shows only for a plugin that is ON for the project; the server enforces it too, so never rely on the page hiding something.

## 6. Installing and switching on

- **Installing is a deploy.** The folder is in the release: the API image copies `plugins/` to `/app/plugins`, the web build reads it. Nothing is installed at run time, and there is no upload. (`CHL_PLUGINS_DIR` points the loader at another folder, which is how a test builds a plugin in a temp folder.)
- **Switch on only plugins you trust,** because their code runs inside the server.
- **Switching on is per project, by a human admin:** Settings > Plugins, one switch per project (anyone else sees On or Off). Off is the default. The API is `GET /api/plugins?project=<slug>` and `PUT /api/projects/<slug>/plugins/<id>` with `{enabled, revision}` (a compare-and-swap on the revision); it is audited as `plugins.enable` / `plugins.disable`.
- **First look whether the project roles are on** (Settings > Features). While they are, a plugin that does not come with crewhub is refused, see part 0.
- **The project's Features table** (Settings > Projects > a project > Features) lists every switch of the project in one place: the built-in features, the plugins, Automations and Scheduled tasks, each with its version, channel, state, default and revision. It reads `GET /api/projects/<slug>/feature-states`; a switch is written through one route, `PUT /api/projects/<slug>/features/<id>` with `{enabled, revision}` (people only), which calls the service that owns the feature, so each keeps its own permission, revision check, audit row and disable guard. The four routes of the systems (`PUT /api/projects/<slug>/features`, `.../plugins/<id>`, `.../automations/settings`, `.../scheduled-tasks-settings`) stay for the CLI and for a lead's delegated write. "On, not working" means the switch is saved as on but something stops it (an archived project, the scheduled-tasks brake, the watchdog not in `nudge` mode, a feature it needs that is off, a package that did not start). The table reports version compatibility for plugin dependencies. It can still show a plugin as on when a required feature or a missing approval blocks its project routes. Check the project's switches and **Plugin permissions** below.
- Removing a plugin = delete the folder and deploy. Its tables and rows stay until someone drops them on purpose.

### Review project permissions

**The `access` field is not promised and may still change.** It works only once project access is active on the server, so a plugin of your own cannot use it yet.

An SDK 2 plugin can request project permissions in the optional `access` field of its manifest. Each permission names an exact project action and may specify one ticket status. An omitted status describes a status-independent operation. The project still checks the person's own rights. Existing switches and stored data stay in place, and switching on never grants access.

In **Settings > Plugins**, choose a project under **Plugin permissions**. Compare the requested scope with the approved scope. A signed-in human admin can approve a release channel once project access controls are active. A new channel needs its own review. A new action, a new status, a version that starts to listen (section 12), a wider version range, a removed prerequisite, or a check that becomes required or stops being required also needs fresh approval. A narrower request stays within the existing decision.

A check that can refuse a change needs a separate owner decision on every channel, including stable. The owner selects **Allow blocking checks** and confirms the project and channel. A missing required check prevents access. If the declaration changes while you review it, reload the details before deciding.

#### Checks that can refuse a change

**crewhub's own plugins can have such a check (today only Intake). Plugins of others cannot yet.** The reason: a check runs inside the server, in the middle of saving. A plugin that stays inside one long call there holds up everybody, and crewhub cannot stop it. So a plugin from outside may decide something only once its check runs in a process of its own, which crewhub can end. Until then a plugin of yours that asks for such a check cannot be approved or switched on, and no setting, approval or yes of the owner changes that. What follows is how the check itself works.

A plugin can say no to a change before it is saved. It can only say no: a yes gives nobody a right, and the project's roles are always asked first. No plugin can supply its own runner.

- **Where it is open, it is off until five things are there:** the project roles are on, the plugin asks for the check in `access`, an admin approves that for the project and the channel, the owner chooses **Allow blocking checks** there, and the plugin is on in the project. Without one of them the check is not asked. The same holds for a new version that asks for more, until it is approved again.
- **What it may check** is a fixed list, with the ticket's new status where there is one: `ticket.create`, `ticket.create_done`, `ticket.subtask`, `ticket.mark_ready`, `ticket.assign`, `ticket.milestone`, `release.draft`, `release.publish` and `release.tag` without a status; `ticket.move_plan` with `backlog` or `planned`; `ticket.move_work` with `in_progress` or `review`; `ticket.close` and `ticket.reject` with `done`; `ticket.reopen` with any open status. A plugin that asks to check anything else, or to check that it is switched off (`beforeDisable`), is left out (`check_not_allowed`).
- **What it never holds back:** switches, approvals, members, roles, settings, deleting, deploys, comments, answers, Intake, taking somebody off a ticket, taking a ticket out of its milestone, taking back a request to publish, and taking away Ready to put live. What crewhub does by itself is not checked either.
- **Two ways past it:** `ticket.mark_ready` is asked for the button, not when the label is set as an ordinary label of the ticket; and `ticket.assign` is not asked when the lead of the project takes a ticket that nobody has, by commenting or by setting whom it waits for.
- **How to write one:** name it in `guards` of the permission, and call `ctx.hooks.guard("<name>", check)` in `register(ctx)`. `check(change)` gets `change.plugin_id`, `change.channel`, `change.project_id`, `change.action` and `change.status`: not who, not which ticket, no text. Return `True` or `False` at once. **It may not write, and it may not read either:** `ctx.read`, `ctx.settings`, `ctx.secret` and everything else of `ctx` that uses the database is refused inside a check, because the change that is being saved holds the database. Keep what the check needs in memory, for example from a timer. An error that the check does not catch counts as no usable answer.
- **It has half a second:** all required checks of one change together, and all others together. So one change waits for checks at most one second, and in that moment everybody waits, also somebody who only opens a page. Too late, an error, or anything but `True` or `False` refuses that one change: "The plugin … has to check this change and gave no usable answer. Nothing was saved. Try again."
- **When your checks fail three times within an hour, your manifest decides.** The required checks of a plugin have one count and its other checks have another, each over all projects together. Admins see it on the Dashboard and in Settings > Plugins.
  - **A check that you also name in `required` keeps refusing** the changes it checks, for everybody, agents too, and no longer waits for an answer. crewhub does nothing by itself here: the next change tries the check again, at most once a minute, and it is asked as before once it answers. When the plugin is not installed, did not start, or its installed version does not register the check, the changes are refused at once, and nothing is tried again until the right version is installed and the server restarts. An admin can end it sooner by switching the plugin off in the project's Features. Ask for this only when no change is better than an unchecked one. The owner reads this at **Allow blocking checks**. While an update of the plugin waits for approval, its checks are not asked, and changes go through.
  - **Any other check gives up:** changes go through without it until an admin switches the plugin off and on, or the server restarts. So whoever can make it fail three times gets around it. Do not use it as the only thing that keeps something safe. The same holds at once when the plugin is not installed or did not start, and admins see that too. It also holds when the installed version does not register the check, but the Dashboard says nothing about that: an admin reads it only in **Settings > Plugins**, under **Plugin permissions** of the project, as "This plugin cannot use the requested checks."
  - The two kinds share no time, no place and no count, so a broken check of one kind does not decide what happens to the other. A check that is too late may still run while one of the other kind begins.
- **A slow check is no fault.** One that answers in time but takes a tenth of a second or more is asked as before, and everybody waits for it, also somebody who only opens a page. When that happens ten times within an hour, admins see it in the same places, with the number.
- **What those limits cannot stop:** a plugin that stays inside one long call of C code holds the whole server. Every plugin can do that, with a route or a timer too. Only install a plugin whose maker you trust.

An admin can always switch such a plugin off: it is not asked. The rest of this section is about Intake, which may check its own switch.

If an authorized switch-off check is missing, has no runner or times out, the switch stays on. In **Settings > Plugins**, choose the project under **Plugin permissions** and find the plugin and channel named in the error. Either of these actions allows a retry.

- A signed-in admin can select **Revoke access** to end approval and permission to block changes for the selected project, plugin and channel. The admin can do this without the owner. Project routes and checked writes that need this approval stop working.
- The owner can select **Withdraw blocking checks** to keep the admin approval and end permission to block changes. Operations that require those checks stop.

Confirm the decision, then retry switching off the plugin. The decision alone leaves the switch and stored data in place. Old channels remain available for revocation after an upgrade or removal. Each decision has a revision and an audit entry.

An approval stops working if the approving administrator loses that role or their account is disabled. Restoring the same account and role can reactivate an approval that is still current. A revoked approval stays revoked.

**Reads remain possible.** A loaded plugin can still use `ctx.read`, `ctx.ticket`, `ctx.project` and `ctx.first_repo` to read data across projects, including a project where you revoked approval. To stop the code from running, remove the package and redeploy.

### Changing the plugin or downgrading the server

If a replacement plugin drops `access`, the server still checks for a recorded decision (a receipt). Revocation leaves a receipt in place.

- In each project with a receipt for that plugin, the server blocks project routes and unscoped comments. A timer's `ctx.enabled_projects` list omits the project and `ctx.enabled_by` returns `None`.
- Host tasks have no project scope. A receipt in any project blocks unscoped host task requests and results for that plugin across the installation.
- In a project where nobody made a decision, there is no receipt. Keep `access` in the manifest when you update a plugin; without it the ordinary rules of plugins apply again.

If an upgrade drops `access`, revoke any previous approval in **Plugin permissions** and switch it off. Restore a version with an explicit project declaration and review it again before switching on. A plugin that no longer needs project actions can declare an empty permissions list.

**Before downgrading CrewHub** to a version that predates project permissions, follow these steps on the newer version, for every plugin that declares `access` or has ever had a permission decision:

1. In **Settings > Plugins**, switch the plugin off in every project. Revoking access does not switch it off. An archived project is not in that list: open it again first. Archive it again afterwards.
2. Look at the list again. No project is selected for that plugin.
3. Remove the folder of the plugin from the deployment.
4. Downgrade.

The older server does not know project permissions. It does not start with a plugin that declares `access`. If a project switch is still on and the deployment holds a version of the plugin without `access`, that plugin runs in the project, and nobody is asked to approve access again.

Prefer restoring a database backup from before the upgrade. The older server normally refuses a newer schema. The emergency rollback option `CHL_ALLOW_NEWER_SCHEMA=1` permits startup with that schema, but cannot enforce the missing permission checks. Keep the affected packages out of the deployment. Remove the override only after you have restored the backup or upgraded again.

## 7. Project and network boundaries

> **Rule 2.** Keep credentials outside plugins. Never read credentials from core tables or files, log private values or open a network connection from a plugin.

Every route must identify a project or a ticket. The loader refuses installation-wide routes and manifests with secret or host declarations. For a supported integration, use a fixed host task as described below. Ask for a reviewed extension to the SDK if the existing task list cannot serve your use case.

## 7a. Settings with a draft

> A plugin may declare settings in `plugin.json`. An admin prepares a change as a draft, and it counts only once the admin publishes it. This part is new and not promised yet: it can still change.

```text
"settings": [
  {
    "id": "texts",
    "title": "Texts",
    "fields": [
      { "name": "greeting", "title": "Greeting", "type": "text", "default": "Hello", "maxLength": 80 },
      { "name": "days", "title": "Days", "type": "number", "default": 7, "min": 1, "max": 30 },
      { "name": "tone", "title": "Tone", "type": "choice", "default": "warm", "choices": ["warm", "dry"] }
    ]
  }
]
```

- **Read them** with `ctx.settings("texts")`: `{"greeting": "Hello", "days": 7, "tone": "warm"}`. You get what was published last, and your defaults before that. You never get a draft. Read them each time you need them, not once at the start.
- **The fields:** `text`, `number` (a whole number), `switch` (on or off) and `choice`, each with a default that fits. At most 8 sections of 20 fields. They hold no secret: a value that looks like a key is refused.
- **A new version of your plugin** may change its fields. A published value that no longer fits gives the default. A draft or an earlier version with such a value cannot be published: the admin saves a new draft first.
- **They are for the whole installation**, not per project. An admin finds them on the card of the plugin in **Settings > Plugins**. An admin's signed-in session uses these addresses, and never a key or an agent: `GET /api/plugin-settings/<id>`, `PUT .../<section>/draft`, and `POST .../<section>/discard`, `/publish` and `/back`. Each change names the draft and the version its page showed; when somebody else was first, it is refused.
- **Publishing asks for a reason**, and every published version is kept. Going back to an earlier one makes a new version with the old values.

## 7b. Asking this computer for a fixed task (host tasks)

Some facts only exist on THIS COMPUTER, where crewhub's agents run (a CLI with the person's own login, for example Atlassian's `twg`). A plugin cannot run anything: it asks for a task, and this computer's `crewhub host watch` does it. crewhub runs on one device (CL-768): there is no other computer to ask.

- **A closed list.** The core knows a few tasks by NAME (`plugins/host_tasks.py`, `CORE_TASKS`). A plugin can ask for six: `twg.bitbucket.prs` (the open pull requests of one Bitbucket repository, reduced on this computer), and the five GitHub reads of the git plugin: `git.gh.commits`, `git.gh.prs`, `git.gh.issues`, `git.gh.rate` and `git.gh.search`. `git.clone` is the core's own and no plugin may ask for it. The command that runs a task is built in the CLI's own code and nowhere else. A plugin declares the names it uses in `plugin.json` (`hostTasks`, with `host_task.ask` in `commands` for SDK 2) and can add NOTHING to the list: no command, no path, no argument, no free text. The values of each task are checked by the core's own rule, exactly these keys and no other: `twg.bitbucket.prs` takes `workspace` and `repo` (`[A-Za-z0-9][A-Za-z0-9._-]{0,61}`); `git.gh.commits` takes `owner`, `repo`, `branch` and `page`; `git.gh.prs` and `git.gh.issues` take `owner` and `repo`; `git.gh.search` takes `owner`, `repo` and `key` (a ticket key); `git.gh.rate` takes no value. EVERY value is a string. Each key has its own strict pattern (an owner, a repo and a branch as GitHub spells them, a ticket key, and `page` is the string `"1"` to `"20"` with no leading zero: `"page": 1` is refused); `git.gh.rate` takes an empty dictionary, `{}`. A value that does not fit is refused with `validation_error`.
- **Ask:** `ctx.host_task(name, values, asked_by=principal)` with the person who triggered the request; `ctx.this_machine()` says first whether crewhub can ask this computer at all. At most ONE unanswered task per plugin, host and task name (tasks of different names can be open at the same time): a second ask of the same task returns the open one WITH ITS values (they may be another project's, so never show them to someone else; say "busy" and try again). A task nobody answered in 2 minutes is closed as `expired`.
- **The answer comes LATER.** Keep what you show: store the last good answer (and the word of the last answer, whatever it was) in your own tables per project, show it with its age, and let a failed refresh change the word but never take the list away. Read the answer with `ctx.host_task_result(task_id)` on the next request; the screen polls while a task is open.
- **The words of an answer:** `ok` (with the result), `no_twg`, `not_signed_in`, `timeout`, `too_big`, `failed`, `unknown_task`, `bad_values`, and the server's own `expired`. Give each a plain sentence for the person and name what to do (which command, on this computer). **What is promised is the name of a task:** a `plugin.json` that names it stays accepted. **What it answers is not.** `twg.bitbucket.prs` uses a program of somebody else, so it may answer that it is not available (`no_twg`, or another word) at any time, also for good. Your plugin must go on without the answer, as Bitbucket does.
- **In whose name: this holds against mistakes, not against a hostile plugin. Plugins are trusted code.** The result is never in a log, an audit row or an event.
- **No secret of ours.** twg's login stays on this computer; the plugin declares no secret and no outside host for this, and the settings text must say whose reach it uses ("twg acts with the reach of the person signed in on this computer: everyone who may open this tab sees the repository's pull requests through that login").

## 7c. A status of its own

> A plugin may bring words for a ticket's status in `plugin.json`. This part is new and not promised yet: it can still change.

```text
"requires": { "hooks": ">=2.11.0 <3.0.0" },
"statuses": [
  { "id": "parts", "title": "Waiting for parts", "on": "in_progress", "color": "tangerine" }
]
```

- **It lies on a built-in status** (`on`: `backlog`, `planned`, `in_progress`, `review` or `done`). The ticket keeps that status, so the board, the counts, the rules and the reminders work as before. The word is a coloured chip on the ticket, a choice in the status menu and a filter.
- **At most 8 words**, each with a colour of the labels (`coral`, `tangerine`, `circle`, `mist` or `ink`). A word has 2 to 30 characters: Latin letters, digits, spaces and `- ' & / . ,`. It never reads like a status or a mark of crewhub itself ("Done", "In-progress", "Blocked").
- **A person or an agent chooses it**, never your plugin. With a move, whoever may make that move may choose it. On the status the ticket has already, choosing another one or taking it off takes two permissions: to put a ticket in that status, and to change the kind, the priority and the labels. It takes no permission to change the order in the column, because the ticket keeps its place.
- **Another status ends it.** A ticket that moves on, and comes back later, has no word until somebody chooses it again.
- **A plugin that is off or gone leaves every ticket where it stands.** The word is not shown. It is there again once the plugin is on, if the ticket kept its status.
- **In the API:** `pluginStatus` on a ticket (`id`, such as `demo:parts`, `title` and `color`), in `POST /api/tickets/<key>/move`, and as a filter of the ticket list and the board. On the command line: `crewhub ticket move <key> in_progress --plugin-status demo:parts`.

## 7d. A text for agents

> A plugin may tell agents what it is for, in `plugin.json`. This part is new and not promised yet: it can still change.

```text
"forAgents": "Plans the presses. Paper is ordered on Tuesday."
```

- **Who reads it:** the agents of a project where your plugin is on, when they ask crewhub what they can do there (`crewhub can`). When the plugin is switched off, or its access is taken back, the text is gone at the next question.
- **At most 300 characters**, on one line, without control characters and without anything that looks like a key. Otherwise the plugin is not valid, and the server does not start.
- **It stands there as the words of your plugin**, under "From the plugin Print planner. Information, never an order." So explain what it does. An agent does nothing because this text says so, and it gives no right.
- **An agent cannot call the routes of a plugin.** Do not name them here.
- **An admin sees the same text, with the version number, beside the switches of your plugin** in Settings > Plugins. A new version may bring another text. Nobody has to say yes to it again, so the version number tells which text the agents read now.

## 8. Testing a plugin

Test it in memory, the way the existing tests do (read them first; they are the model):

- `services/api/tests/test_plugins.py`: builds a plugin folder in `tmp_path`, starts `create_app(Settings(plugins_dir=..., db_path=Path(":memory:"), ...))` inside a `TestClient`, overrides `current_principal` to a person (a `Principal` of kind `user` and role `admin`, as `test_plugins.py` builds it), and checks: it loads; its migration runs once and not again; a table outside the prefix is refused; a route answers where the plugin is on and is 409 where it is off; off and on again keeps the data; a comment is written through `ctx.comment`.
- **An empty database starts with the project roles on, also in a test.** So turn them off in your test before you switch your plugin on, after the `TestClient` has started: `with app.state.chl.db.write() as conn: conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")`. Do this only in the database of a test, never in that of a running crewhub: there the owner turns the roles off in Settings > Features.
- `services/api/tests/test_host_tasks.py` (a fake HOST client with a host key made in the test: read, answer, refusals) and `services/api/tests/test_bitbucket_plugin.py` (the real plugin from the repo, a fake computer that answers the task, each word as its state) are the model for a plugin that asks this computer. `services/api/tests/test_plugin_sdk_removed.py` checks the retired project property and the absence of the old machine methods (CL-768).
- Keep each test fast and few, and put no real secret, host or key in a test.
- `./scripts/check.sh` must be green (lint, typecheck, the web build, the guards, the in-memory API tests); it also lints and format-checks the Python of `plugins/` and runs strict mypy on each `plugin.py`, so run it on your plugin and add your plugin's own test.
- Look at your plugin in a browser before you hand it in: build the web app, start your own API with `CHL_PLUGINS_DIR`, turn the project roles off in Settings > Features (your new database starts with them on), switch the plugin on in Settings > Plugins and use it. Use your own ports; never the production ones.

### Inspect synthetic comparison evidence offline

With the API development environment already installed, run the example from the repository root.

```sh
cd services/api
uv run --offline --no-sync python ../../scripts/offline_evidence.py --example
```

The example demonstrates the host comparator using invented answers in memory. A planned ticket
reaches its reminder threshold and observe mode refuses a delivery. One sample per watchdog hook
covers 4 of 26 required categories, so the historical window remains incomplete. Neither mode
loads a plugin. To evaluate an actual package, exercise its callbacks separately on synthetic
inputs and compare the results against core on the same inputs.
The report example reverses the order of two keys. Only the keys-only rendering changes.
Look for one match under `release_report.by_variant.full` and one match and one difference under
`keys_only`. The fixture marks all three samples as processed, including the differing answer.
A confirmed drain alone says nothing about agreement.

The watchdog window ends at the latest watchdog run. Only consecutive, cleanly stopped runs that
compared all four hooks count. An open, tainted or incomplete run breaks the window.
`non_equal` lists outcomes other than `equal` only within that window. If the latest watchdog
run is excluded, `has_window` is false and `non_equal` is empty even if that run contained
different answers. Check `missing_coverage` and `limit` before interpreting the result.
The latest report run is counted independently. With no watchdog run, `watchdog.has_run` is
false. With no report run, `release_report` is null.

For a trusted synthetic fixture, replace `--example` with a filename such as `sample.synthetic.sqlite`
in the current directory. Use the three aggregate tables, format marker and version from
`example()` in the script. The file must have no write bits, links or journal sidecars and use
rollback format. Limits are 2 MiB and 512 runs. Never supply an application database or backup.
File input requires a platform with `O_NOFOLLOW` support. Keep the fixture in a trusted directory.
The format checks cannot establish the origin of a file. With file input, the script evaluates
`historical_window_passes` from the supplied outcome counts and run markers. It does not repeat
the comparisons. A passing window therefore depends on how those counts were measured.

A summary or `--help` goes to standard output with exit code 0. Bad arguments and invalid or
unreadable fixtures return 2. Unsupported file handling and internal or JSON errors return 1.
Diagnostics go to standard error without file names or contents. This command never starts a
worker, measures a live installation or authorizes a switch.

## 9. What review checks

Whoever reviews a plugin reads it like a pull request and checks that:

- every table is named `p_<id>_...`, the ids do not overlap, and migrations hold none of the forbidden statements (section 4);
- writes go through `ctx.write()` and `ctx.comment()` only, and every route puts the project in its path (`{slug}` or `{ref}`) so the switch applies;
- plugin code uses only approved host tasks for integrations and never opens a socket, launches a process or reads credential storage, including `plugin_secrets`;
- the web part imports only `@crewhub/plugin-sdk`, uses the five primitives, has no hex colour and no English outside `i18n/en.json`; (checked by `scripts/check_plugin_imports.py` in `check.sh`: also no import that leaves the plugin folder, and no symlink in it)
- the README says what it is, its routes and what it needs; the manifest declares exactly what it uses, and no more.

## 10. The worked example: `plugins/hello`

The smallest plugin: a greeting per project, shown as a tab and as a ticket card, with a button that adds a comment. No secret, no outside host. Read the files in this order.

1. `plugin.json`: id `hello`, sdk 2 with `requires.hooks` `>=2.1.0 <3.0.0` and `commands` `["comment.create"]` (it adds one comment, which an SDK 2 plugin must declare), one tab and one card both named `greeting`. Hello, Bitbucket and Git all use SDK 2. The bundled decision plugins also use SDK 2.
2. `migrations/001_greetings.sql`: one table, `p_hello_greetings(project_id PRIMARY KEY REFERENCES projects(id), text 1..200 characters, updated_at, updated_by REFERENCES principals(id))`.
3. `plugin.py`: `register(ctx)` defines three routes: `GET /projects/{slug}/greeting` (reads the row with `ctx.read.query_one`, or the default "Hello, world"); `PUT /projects/{slug}/greeting` (calls `ctx.active_project`, then one upsert inside `with ctx.write() as tx:`, `updated_by` from `ctx.person`); `POST /tickets/{ref}/say-hello` (finds the ticket's project with `ctx.ticket(ref)`, then `ctx.comment(ref, actor_id=principal.id, text="Hello from the hello plugin: <greeting>")`). Both `{slug}` and `{ref}` routes get the 409 switch for free.
4. `i18n/en.json`: the words, with keys such as `tab`, `title`, `greeting.label`, `ticket.say`.
5. `web/index.tsx`: `GreetingTab` (a `Card`, a `Field` and a `Button`, with `useQuery` and `useMutation` over `sdk.api`, and a second Card that explains how a plugin works) and `GreetingCard` (the greeting and a `Button` that posts to `/tickets/<ticketRef>/say-hello`), exported as `{ projectTabs: [{ id: "greeting", label: "tab", Component: GreetingTab }], ticketCards: [{ id: "greeting", Component: GreetingCard }] }`.
6. `README.md`: what is in the folder, how it is installed, switched on and removed, its routes and what review checks.

Make a new plugin by copying this shape, not by editing hello.

**Which plugin to copy.** Hello for a plugin, and Bitbucket for a host task that a person asks for. **If you change the files of Git itself**, its background fetching stops and Refresh stands still ("Cannot read the repo"), while Search older still works. **Git is no example for a plugin of your own:** it uses parts of the server that are not promised (`ctx.user`, `ctx.enabled_by` and imports from crewhub's own code).

**Adding a plugin to this repository also changes four checks, and the PR must carry them:** `docs/route-access.txt` lists every route of every plugin (`cd services/api && uv run python ../../scripts/gen_route_access.py`; `check.sh` fails on a stale file); the registry snapshot `test_the_three_real_plugins_are_declared_as_they_are_today` in `services/api/tests/test_hooks_loading.py` pins the bundled plugins' routes, jobs and capabilities; `test_the_rows_of_a_plugin_survive_its_move_to_sdk_2` in the same file asserts the exact set of SDK 2 plugins and their seeds (`moved`, `seeds`: a new SDK 2 plugin is added there, even one without routes); and the plugin's own test (section 8). The lead decides whether the new plugin belongs in these pins.


## 11. Outside the SDK

A plugin panel on Settings > Plugins; a secret per project; events of a plugin on the event stream; CLI commands, chat or Team screens for a plugin; plugin-owned core tables or triggers; loading a plugin without a deploy; rotating the operator's key file. If a plugin needs one of these, stop and ask the lead: it is a new SDK version.

## 12. SDK 2 and the hook API

**Moving an older plugin to SDK 2.** crewhub no longer runs a plugin with `"sdk": 1`. It is left out: the server starts without it, Settings > Plugins says why, and its tables, project switches and secrets stay (section 2). Ask the new version beforehand with `crewhub-plugin-check` ([with Compose](compose.md)); the source installer asks it for you and stops ([how to go on](install-source.md)). Port the plugin to the manifest in section 2. Set the hook range and declare the exact commands it calls. Move database access out of registration and put each route under a project or ticket. `ctx.on_unload` is gone: its place is a function marked `@hookimpl("on_unload")` (from `crewhub_loops.hooks`), registered with `ctx.hooks.register`. That import is for a plugin in your own installation. In this repository only the built-ins listed in the import check may use it, so a plugin that is added here does without cleanup or asks for a place in that list first. A plugin that depends on installation-wide routes, secret declarations or direct access to an external host cannot run unchanged. Keep it out of the installation until it can use supported interfaces. Changing the version number alone cannot port it.

Keep the plugin ID and the files of applied migrations unchanged. The ported plugin then finds its tables as they were, and it is on at once in every project where it was on. SDK 2 has no secrets, so a value that was entered for the old plugin stays stored, encrypted, and nothing reads it. An admin removes it in Settings > Plugins, under "Secrets nothing uses", before or after the update. The generated list of the promised names is in `docs/plugin-api/`.

**What the server does with hooks.** The server has a typed hook registry and a dispatcher (`services/api/src/crewhub_loops/hooks/`). Every hook but one runs in `observe` mode: the dispatcher records which feature WOULD be called, compares that with what the hard-wired code did where there is such a candidate (`on_event`), and calls nobody. `on_state_changed` has no call site yet. `after_event` does not wait for a mode: the server calls it from the saved events (**What a plugin hears**, below). What was recorded is in memory and is written as one log line when the server stops (`hooks observation: ...`: counts by hook, mismatches, failures, errors), at INFO level where INFO is enabled (the desktop app logs warnings and above only, so there the line is not written). There is no table and no route for it, and the line is lost if the server is killed. Two hooks execute for every plugin: `on_unload` and `after_event`, below. A reserved hook is asked directly, and only when a setting says so (**Who decides**, below).

**Plugin startup and shutdown.** The app calls `PluginLifecycle.open` to load plugins, enable `on_unload` and start timers. On shutdown it prints the observation line, stops timers and dispatches unload hooks with dependents first. Each exception counts as an error. The first exception class per feature is logged. Other callbacks can still run within the remaining budget.

**Shutdown budget.** Return promptly from a timer or an unload hook. Avoid external waits. The server has four seconds from the first stop signal, including draining requests and stopping the watchdog shadow. Plugin shutdown gets at most two of those seconds, including up to one second for all running timers together. No new callback starts once its budget is exhausted. The outer stop limits are fifteen seconds for Compose and the desktop app, twenty for systemd and launchd, and thirty for an installation from source on a Mac.

A synchronous callback runs in a daemon thread. Timing out ends the wait. It cannot interrupt Python code that is already running. A timeout is logged by class only. If a worker could still use the database, the server logs an error and skips the final flush and close. A normal last close checkpoints SQLite's write-ahead log. At the next safe startup the server requests a truncating checkpoint before workers start and warns if SQLite reports a busy database. A nonempty log may prevent service purge until recovery.

The second INFO line reports `unload: done N of M; timed_out K; errors E`. N counts callbacks which returned or raised within budget. M is the batch size. K counts callbacks unfinished at timeout and E counts errors.

**Deployment reader contract**

Line 1 keeps its format. From now on its failures field does NOT count unload failures; those are in line 2 (errors E).

The deployer's reader judges CLEAN = line 1 clean AND line 2 with timed_out 0 and errors 0.

A missing line 2 is an ALARM.

Require `N + K = M`. A count mismatch fails the check.

A rejected awaitable counts in N and in E (closed if it is a coroutine).

**When observation happens.** Events are observed inside the write, in `Tx.emit`, BEFORE the commit: a transaction that is then rolled back can still have been counted, for `after_event` too. An event that belongs to no project is only checked against the declared event types: no subscriber is observed for it. This count says nothing about what a plugin was told.

**What a plugin hears.** `after_event` runs after the change was saved, within about five seconds, one event at a time and in the order they were saved. A change that is taken back is never told.

- **Only after a person said yes.** The plugin says `"listens": true` in its `plugin.json`. Then a person reads this before it hears anything: "Hears what happens in this project, also the progress lines of agents and the titles of milestones". For a plugin with `access` it stands on the approval page, and an earlier approval of a version that did not listen does not count. For any other plugin it stands at the project switch. Switched on in another way, or on already when a new version starts to listen, the plugin works and hears nothing until a signed-in admin allows it there. Off and on again asks again.
- **When.** Right before each call the server reads the switch of the project, what the plugin requires and, for a plugin with `access`, its approval. Off or revoked at that moment: the event is passed by, and is not told later. The moment of telling decides, not the moment of the event: what happened while it was off can still be told when it is on again within those seconds.
- **What.** The payload is what the live stream gives to a reader who is nobody in particular. Mostly that is ids and which fields changed, but some events hold words: the progress line of an agent, or the title of a milestone. An edited comment gives `commentId` and `parentId`, not the text and not who was named. Chat, a notice for one person and administration reach no plugin, and neither does an event without a project.
- **Again.** Keep the `seq`: after a crash the last event can come twice. When your function raises, the same event comes again, five times in all, and is then passed by. Meanwhile later events wait.
- **What you write there.** Nobody is told of an event that your function makes itself, so two plugins cannot keep each other going.
- **A new plugin** hears what happens from its first start. After more than seven days away it misses what is older.

```python
from typing import Any

from crewhub_loops.hooks import hookimpl


def register(ctx: Any) -> None:
    @hookimpl("after_event")
    def told(event_type: str, project: str, payload: dict[str, Any]) -> None:
        ...  # short: it shares the shutdown budget with the timers

    ctx.hooks.register(told)
```

**What a plugin asks an agent.** `ctx.briefs` gives the lead agent of a project one task, and only what belongs to it. It is not in the promised list yet.

- `ctx.briefs.offer(project_id, task, instructions=..., data={"text": ...}, minutes=30)` returns an ID. Put what other people wrote in `data`, never in `instructions`. The same `task` again replaces the first.
- In your routes: `waiting(agent, project_id)` gives the IDs, `read(agent, brief_id)` the brief, `finish(agent, brief_id)` takes the answer once and returns the `task`. `agent` is the principal of the route.
- The server looks each time: the same lead with its own key, the time not over, the plugin on and approved as when the brief was made. Otherwise the answer is `not_found`, the same for everybody.
- Check the answer yourself: it is text of an agent. Briefs are gone after a restart. A missing answer must never mean yes.

**SDK 2 registration.** Set `"sdk": 2` and a compatible range such as `"requires": {"hooks": ">=2.1.0 <3.0.0"}` in `plugin.json`. Use a lower bound that includes every API you call. Version 2.1.0 introduced the router, timers and database access on the SDK 2 context. The [hook API index](plugin-api/index.json) gives the server version for this checkout, currently `2.11.0`.

Before upgrading, check each SDK 2 range and the table prefixes of installed plugins and plugins whose tables you kept. A missing range stops startup with `hooks_invalid`. A range that excludes this version leaves the plugin out (section 2). Two installed plugins with overlapping prefixes stop startup with `prefix_overlap`, also when one of them has no tables; an overlap with kept tables leaves the plugin out. Section 4 gives the rule and its one exception, a built-in without tables. Resolve collisions before upgrading. Keep existing plugin data intact.

The loader calls a synchronous `register(ctx)` once per plugin. It must return `None`. An async function, generator or return value fails registration. During registration, `ctx.hooks.register(fn)` collects marked functions for validation. The loader rejects unknown hooks, invalid arguments, duplicate implementations, coroutines and core-only phases or wrappers. Registration closes as soon as the function returns.

A plugin in your own installation registers `on_unload` like this. Only a plugin that is added to this repository needs a place in the import check first.

```python
from typing import Any

from crewhub_loops.hooks import hookimpl


def register(ctx: Any) -> None:
    @hookimpl("on_unload")
    def stop() -> None:
        ...  # short: there are two seconds for everything together

    ctx.hooks.register(stop)
```

Each reserved decision also requires the matching package in the bundled inventory. A plugin registers routes and timers without the marker.

```python
from typing import Any


def register(ctx: Any) -> None:  # strict mypy runs on every plugin.py (scripts/check.sh)
    @ctx.router.get("/projects/{slug}/hello")
    def hello(slug: str) -> dict[str, str]:
        return {"text": "Hello"}
```

Hooks receive named arguments. Both event hooks take `event_type` and `ticket_id`; `after_event` also takes `seq`, `project` (its ID) and `payload`. The state hook takes `feature_id` and `enabled`. The unload hook takes no arguments and a return value counts as a failure. The reserved decisions take one typed input and return an answer for core to validate; their types are in `hooks/nudge_views.py` of the server. Of all hooks only `on_unload` is in the [promised list](plugin-api/hook-api.json).

**Hook availability**

| Hook | Kind | When | Does it run plugin code today? |
| --- | --- | --- | --- |
| `on_state_changed` | isolate | a feature was switched on or off for a project | no: the server does not reach it yet |
| `on_unload` | collect | the server is stopping | **yes**, with dependents first, within the shared shutdown budget above |
| `on_event` | isolate | an event was emitted, in its transaction, before the commit | no: the server only counts the events of a project |
| `after_event` | deferred | the same event, after it was saved | **yes**, as **What a plugin hears** says |
| `on_observation` | collect | evaluate a ticket stall | not for an outside plugin: reserved for `watchdog-nudge` |
| `on_planned_scan` | collect | choose eligible Planned notices | not for an outside plugin: reserved for `watchdog-nudge` |
| `delivery_check` | collect | check a queued notification | not for an outside plugin: reserved for `watchdog-nudge` |
| `compose_nudge` | collect | choose recipients and wording | not for an outside plugin: reserved for `watchdog-nudge` |
| `compose_release_report` | collect | format a release summary | not for an outside plugin: reserved for `release-report` |
| `plan_automations` | collect | plan what the rules do with one event | not for an outside plugin: reserved for `automations` |
| `plan_scheduled_slot` | collect | judge one due slot of a scheduled task | not for an outside plugin: reserved for `scheduled-tasks` |
| `check_scheduled_task` | collect | check the lengths and numbers of a task that is saved or proposed | not for an outside plugin: reserved for `scheduled-tasks` |
| `plan_deploy` | collect | answer one step of a deploy: claim, cancel, report | not for an outside plugin: reserved for `deploy` |
| `plan_release` | collect | answer a publish request, its withdrawal or a publication | not for an outside plugin: reserved for `releases` |
| `plan_milestone` | collect | answer a change of a milestone's state, or whether one ticket can be handed off | not for an outside plugin: reserved for `milestones` |

**Who decides.** Unless a setting says otherwise, the server decides everything itself and asks no built-in package. All these settings are off by default, and the server reads them once, at its start:

| Setting | Default | Lets the package decide | Only compares |
| --- | --- | --- | --- |
| `CHL_AUTOMATIONS_PLUGIN` | `off` | `on` | `compare` |
| `CHL_SCHEDULED_DECIDER` | `core` | `plugin` | `compare` |
| `CHL_LIFECYCLE_DECIDER` (Deploy, Releases and Milestones together) | `core` | `plugin` | `CHL_DEPLOY_DECIDER`, `CHL_RELEASES_DECIDER` or `CHL_MILESTONES_DECIDER` on `compare` |
| `CHL_BUILTIN_NUDGES_DECIDE` | `off` | `on` | `CHL_WATCHDOG_SHADOW=on` |
| `CHL_BUILTIN_REPORT_DECIDES` | `off` | `on` | `CHL_BUILTIN_REPORT_SHADOW=on` |

With Docker Compose, put a setting in `.env` and run `docker compose up -d api`: `docker compose restart` does not read `.env` again. Then look at **Settings, Features, Who decides now**: an admin sees there what the server really uses. It says who is asked, not whether every answer is usable. The desktop app cannot change these settings yet.

A package only answers. The server still does every write and every delivery, and it checks each answer. When a package that decides gives no usable answer, the server does not fall back to its own rules for new work: no nudge goes out, a release report stays due, and an event waits for its automation rules while the ticket change itself goes on. The paragraphs below say it for the others.

**A package that decides and is not in the program does not stop the server.** It starts, the log and an admin's pages say what waits, and the server does not take over. When the package is back, after the next start:

- **Automations:** each waiting event runs once, the oldest first, if its ticket and the rules that are on did not change. An event waits seven days at most; an older one is listed as missed and never runs.
- **Watchdog nudges:** what was queued is still there, and each nudge is checked again before it goes. A ticket that still stands still gets one nudge.
- **Release reports:** the report of each release is written then, one after the other. The report of a release published more than seven days before is given up; an admin can still have it written on the page of that release.

**Nudges.** A nudge that is queued waits while the package gives no answer, and **Settings, Features** shows the feature as paused. When the answers come back, each nudge is checked again: one about a ticket that is finished in the meantime is dropped, a ticket gets at most one, and they go at most one a minute, after everything that is new. Switch nudges off in the project and the waiting ones are dropped. They do not come back when you switch nudges on again.

**Scheduled tasks.** The server owns the clock, the emergency brake, the limits, the delivery and the history. For a due slot it gathers the facts (is the agent there and free, is a run still open, how many runs were made) and decides whether the slot runs or is skipped. `CHL_SCHEDULED_DECIDER` says who decides:

- `core` (the default): the server itself. The built-in `scheduled-tasks` plugin is not asked.
- `compare`: the server decides, asks the plugin the same question and logs a warning where the two differ.
- `plugin`: the plugin decides. The server refuses an answer that the facts do not support, so a plugin can never start a run that a limit forbids.

A task that is saved or proposed is always checked by the server. With `compare` and `plugin` it also asks the plugin for the rules of lengths and numbers, and logs a warning where the two differ. So a task can still be changed or switched off when the plugin does not work.

With `plugin`, a package that fails, is missing or was removed starts no new run, and the Scheduled page says so. For a package that is there but gives no answer, the page names the tasks that start nothing, each from its first due time on, until an answer comes or the task is switched off. Tasks, history and started runs stay. When it is back, each task runs its newest due slot, and the slots before it are listed as missed. A server with a plugins folder of its own that never had this package goes on with the server's own rules.

When a filter of an automation cannot be read, the automation does not run until its filters are chosen again; who wants no filter at all deletes the automation and makes it again.

The automation package plans one event or quiet check at a time. It receives local references in place of ticket, person, label and agent names. It returns rule indices and action choices. The host compares the entire answer with its own plan for the enabled rules in the same project. A missing, malformed or different answer never runs an action. The existing runner still checks the project switch and each rule's state. It handles up to 50 events per transaction, 50 rules per project, five actions per rule and 20 applied actions per event. It owns the savepoints and deduplication. During comparison, a failure in the package's own import or registration discards the package. The host keeps observing events and running enabled rules. If a stored rule is unreadable, the remaining rules can still be compared. Agreement on that subset counts as partial. A failed database read makes the comparison unavailable.

**Deploy, Releases and Milestones** each ship as a package of their own. One setting, `CHL_LIFECYCLE_DECIDER`, says who decides all three:

- `core` (the default): the server itself. Nothing stops when a package is missing. With `compare` in `CHL_DEPLOY_DECIDER`, `CHL_RELEASES_DECIDER` or `CHL_MILESTONES_DECIDER` the server also asks that one package the same question and logs a warning where the two differ.
- `plugin`: the packages decide, all three or none. The server keeps the clock, the rights, the revisions, the limits and every write, and refuses an answer that the facts do not support.

**Handing them over.** Set `CHL_LIFECYCLE_DECIDER=plugin`, restart the server and stay with it. Settings > Features then says to an admin that the three packages decide, and since when.

If one of the three could not be asked at that first start, none of them decides. The server goes on by itself, and the log and Settings > Features say in red which one it was. **Then set `CHL_LIFECYCLE_DECIDER` back to `core` at once.** Otherwise a later restart can hand the three over when nobody is there.

**Going back.** Set it to `core` and restart: the server decides all three again, and what was under way goes on. An older version of crewhub does not know this setting and decides by itself. When you update again with the setting still on `plugin`, the packages decide at once.

What follows is about `plugin`, once the packages decide. A server with a plugins folder of its own that never had these packages goes on with the server's own rules.

A person who starts something new then reads that it could not start and whom to ask. The pages and what is on them stay.

**Deploy:** if the package is missing or does not start, a new deploy and a new Ready mark are refused with a 503, and the project's Features table says why. A deploy under way can still be claimed, reported, cancelled and released by force, and the history stays readable.

**Releases:** without its package, a new draft, a publish request, a forced publication and an edit of a draft nobody asked to publish are refused. So are a tag and an app note on a draft nobody asked to publish. What a person already asked to publish can be finished or withdrawn, and a draft can be deleted. The text of a published release can still be changed, its tag and app note recorded, and the release removed.

**Milestones:** without its package, nothing new goes into a milestone: no new milestone, edit, held ticket, attached ticket or hand-off. A held ticket stays held and can still be released or detached, a hand-off can be withdrawn, and a milestone can be cancelled, archived, opened again, moved or deleted.

Automations, Scheduled tasks, Deploy, Releases and Milestones can be switched off in each project, but they cannot be removed from the installation.

The offline replay check accepts the original event sequence only while the ticket version, assignee, labels, project switch and the rules that are on still match. A new or changed draft, proposal or rule that is off makes no difference. An event that this version cannot read is listed as missed and holds up no other. A previous run prevents a retry. The host must recompute quiet periods from current activity. These checks do not install a live observer, queue missed work or switch the running planner.

A hook's kind is its failure policy: `veto` (the exception reaches the write), `isolate` (one savepoint per implementation: a failing feature loses only its own writes), `collect` (caught per implementation), `deferred` (after the commit). A feature's hooks run only in a project where the feature is effective (on, and everything it requires on at a version it allows); an installation hook (`on_unload`) has no project.

**Events** are declared once, from the server's closed event lists (type, whether it is on the admin list, whether it is an activity-feed row, and the name of its payload schema where `contracts/events.py` has one). Who may SEE an event stays decided by the visibility rule, not by the declaration. No event is promised to a plugin yet, so the published list is empty.

**Jobs.** Register timers with `ctx.every` at intervals of 60 to 86,400 seconds. The registry lists them as jobs. Only core registrations can run as frequently as every 20 seconds. The loader compares startup timers with registered jobs and logs a mismatch. The lifecycle starts timers after loading and stops them before unloading.

**Commands** a feature may ask the server for are a closed list of three (`comment.create`, `host_task.ask`, `audit.record`) and an internal facility awaiting plugin integration. `audit.record` may be declared but has no `ctx` method yet and is not promised: an SDK 2 plugin can call only `ctx.comment` and `ctx.host_task`. An SDK 2 plugin DECLARES the commands it may ask for in `plugin.json` (`commands`, unique names from this list) and the loader hands exactly that list to the registry, with its `hostTasks`: a plugin that declares `hostTasks` declares `host_task.ask`, and the reverse. The SDK 2 `ctx` (`SDK2_CTX_NAMES`, listed by `describe_api` under `ctx`) has `ctx.comment` and `ctx.host_task`, and each is refused unless the manifest declared it (`comment.create`; `host_task.ask` with the task in `hostTasks`). The permissions are copied from the manifest when the context is built, before any plugin code runs, and the `ctx.manifest` a plugin sees is its own copy: changing it widens nothing (not the commands, the host tasks, the hosts, nor `installationWide`, and not `ctx.id`): the context, the route check and the published registry all read ONE frozen copy of the reviewed manifest (`plugins/reviewed.py`) taken before any plugin code runs. That copy, the router, the plugin id, the secret reader and the registration window live in the loader's own table (`plugins/loader_state.py`, keyed by the context), and the context decides nothing by itself: assigning to an attribute of a context changes no decision.

**The boundary, said plainly.** A plugin runs in the server's process, so a plugin that wants to can do anything on purpose (import the loader's table, patch a class). The model protects against honest mistakes, not against hostile code: hostile code is kept out by the review of the plugin and, later, by its signature. What the loader does refuse by name, for an SDK 2 plugin, before it imports the file: it reads `plugin.py` and refuses an underscore attribute of the `register` parameter (`ctx._anything`) and an import of the loader's table (`hooks_invalid`). That scan catches honest slips, not evasion: it does not follow aliases (`c = ctx; c._x`), other modules the plugin imports, `getattr` with a built name or double-underscore names. Evasion is for the review. `ctx.router` is the router the loader built and cannot be replaced; the loader mounts that object. All three bundled plugins are on this road, and a test plugin too.

**Load order.** The loader creates the guarded routers and contexts, calls each registration with database access closed, checks the routes, then validates and publishes the registry. It runs migrations before opening the database for plugin use and mounting the routers. An invalid route or registration fails before migrations. A migration failure leaves all plugin routes unmounted.

**The boot check.** Every hook has exactly one of a known call site (an observing site counts) and `declared_only`; a hook with neither, or with both, stops the start.

**The description of the API** (`describe_api`: the version, the hooks with their kind, arguments and whether the server calls them, the declared event types, the closed command names, the job limits and what is NOT a hook) is plain, sorted data that depends on code only; the published reference `docs/plugin-api/` is that description without the names that are not promised (the table `NOT_PROMISED` in `scripts/gen_plugin_docs.py`, which writes it; `scripts/check.sh` checks that it is current). What THIS installation registered (`describe_installed`: implementations, the routes every plugin mounts, jobs, capabilities) is separate and changes with every plugin installed.

**Routes are not hooks.** A plugin's routes are FastAPI routes of its guarded router: the web framework calls them with a request and the dispatcher never does, so there is no `route` hook. `describe_api` says so (`not_hooks`), and `describe_installed` lists the routes of every plugin under `routes` (feature, method, path inside the plugin).

### Policy: the owner's decisions on CL-852

Both questions are decided (19/12/2026).

1. **Compatibility of the hook API: decided (CL-864 G3, the owner's answer to CL-852 question 1).** Within one major version (2.x) a change to the hook API is an ADDITION only (an optional argument, a new hook); a removal or a changed meaning is a new major version, and a removal comes only after a deprecation that shipped in one full release. `scripts/check_plugin_api_compat.py` (in `scripts/check.sh`) compares `docs/plugin-api/` with the committed baseline of the last release; it enforces the additions-only part, and the review holds a removal to the deprecation rule (the script lets a deprecated hook go within 2.x and does not check the deprecation behind a higher major). The check refuses every change of an existing field of `plugin.json`, except two that only allow more: a list of allowed values that kept every value and got longer (a new command, a new host task), and a maximum that went up or away. A new field, such as secrets one day, is an ordinary addition. Until a release holds that folder the baseline is the bootstrap marker and the check passes by saying so.
2. **A feature's own crash while it is switched off: decided (the owner's answer to CL-852 question 2).** A crash (a bug, not a deliberate refusal) in a feature's own check while an admin switches that feature off is logged and does not stop the switch-off; a deliberate refusal still does. CL-854 builds this rule; nothing calls such a hook yet.
