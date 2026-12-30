---
name: crewhub-plugin
description: "How to make a crewhub plugin (plugins/<id>/: plugin.json, plugin.py with register(ctx), own migrations, a web part on the plugin SDK), table ownership and credential boundaries, and how it is tested and reviewed. Load it only when you are asked to make or change a plugin."
---

# Making a crewhub plugin

## 0. What this is, and the one thing to know first

A crewhub plugin adds a project tab, a ticket card and its own routes and tables to crewhub-loops. This text is for making one. Load it only when you are asked to make or change a plugin; it is not a standing rule for anything else.

**A plugin is trusted code in the API process.** It is plain Python that runs inside the server with the server's rights, and plain React built into the web app. Nothing walls it in: the rules below are what the loader checks where it can, and what a reviewer holds the plugin to. A plugin is read like a pull request before it is installed, and installing is a deploy.

**A plugin of your own cannot be switched on while the project roles are on, and on a new installation they are on from the start.** Only the owner can turn them off, in Settings > Features, and then they decide nothing any more in any project, and they cannot go on again while your plugin is on. Tell the person who asks you for a plugin this before you begin.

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

A folder in `plugins/` whose name starts with `.` or `_` is skipped by the loader, and so is a file (`plugins/ruff.toml`). Every other DIRECTORY in `plugins/` is a plugin and must be valid: **one bad plugin stops the whole server from starting**, with one plain sentence naming it. Test your plugin before you push.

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
- `version`: SemVer: `major.minor.patch`, an optional prerelease (`1.3.0-beta.2`) and optional build metadata (`+build.7`). It is shown on Settings > Plugins, read by the catalogue and by the dependency ranges of other plugins, and is yours to bump.
- `channel` (optional): how mature the plugin is: `experimental`, `alpha`, `beta`, `stable` or `nightly`. Without it: `stable`.
- `title`: 1 to 60 characters. It is the name people see (and in the "plugin is off" sentence).
- Set `sdk` to the integer `2`. A missing one stops the start; a plugin for another SDK is left out (`sdk_version`) before any of its code runs. Section 12 describes registration and the hook API.
- `requires`: `{"hooks": ">=2.1.0 <3.0.0"}`, a compatible range of the server's hook API; an SDK 2 manifest without it stops the start with `hooks_invalid`. A plugin whose range does not include this server's hook API is left out (`hook_version`): the server starts without it.
- `commands`: the NAMES of the core commands the plugin may ask for, from the core's closed list of three (`comment.create`, `host_task.ask`, `audit.record`; section 12). `audit.record` may be declared but has no `ctx` method yet and is not promised: only `ctx.comment` and `ctx.host_task` can be called. `ctx.comment` needs `comment.create`; `ctx.host_task` needs `host_task.ask` and the task in `hostTasks`, and `hostTasks` and `host_task.ask` go together.
- `contributes`: `projectTabs` and `ticketCards`, each a list of ids (`[a-z0-9-]{1,24}`). The ids must match what `web/index.tsx` exports (section 5); a tab or card is shown only when it is listed here AND the plugin is on for the project.
- Omit `secrets`, `hosts` and `installationWide`. They are not promised, and an editor that uses the schema marks them. The server still accepts an empty list; a list with something in it fails validation with `invalid_manifest`.
- `hostTasks` (the names are promised, the answers are not, see section 7b): the NAMES of the fixed tasks the plugin may ask this computer for (section 7b), each on the core's own closed list (`twg.bitbucket.prs`, `git.gh.commits`, `git.gh.prs`, `git.gh.issues`, `git.gh.rate`, `git.gh.search`; `git.clone` is the core's own and cannot be asked for). A plugin can add nothing to that list.

What stops the start (each is one sentence naming the plugin): an id that is not 2 to 24 of `a-z0-9-`; a folder that is a symlink, or a symlink anywhere inside it; no `plugin.json`, one over 16 KiB, or one that is not valid (the sentence lists the fields); an `id` that is not the folder name; a missing `sdk`, or one that is not a whole number; **two plugins where the table prefix of one is the beginning of the other's** (`demo` and `demo-other`: `p_demo_` begins `p_demo_other_`); no `plugin.py`, or one that fails to import, or has no `register(ctx)`, or whose `register` raises; a `hostTasks` name the core's closed list does not know; and any migration problem (section 4). The loader also rejects a non-empty `secrets`, `hosts` or `installationWide` (`invalid_manifest`), no `requires.hooks` (`hooks_invalid`), a `commands` name outside the closed list, `hostTasks` without `host_task.ask` or the reverse, and a dependency cycle in `requires.features` (`hooks_invalid`).

A plugin of an installation that no longer fits after an update does not stop the start: it is left out, with the reason in Settings > Plugins. A plugin that crewhub ships stops it.

## 3. `plugin.py` and what `ctx` gives

`plugin.py` exports a synchronous `register(ctx)` function. The loader calls it once with an `Sdk2Context`. Register routes on `ctx.router` and return `None`.

**Routes.** `ctx.router` is a FastAPI `APIRouter` mounted at `/api/plugins/<id>`. Every route of it needs a signed-in PERSON: an agent key, the lead's admin key and the builder key are refused. Keep the route subject to the project’s existing access checks.

- Include `{slug}` or `{ref}` in each route so the server can check whether the plugin is enabled for the project. Routes with neither parameter prevent startup.
- **The switch is checked from the path.** If a route's path has `{slug}`, the plugin must be ON for that project; if it has `{ref}` (a ticket key or id), the project is resolved from the ticket on the server and the plugin must be ON there; with BOTH, both are checked. Off gives `409 plugin_off` in a plain sentence. A route with NEITHER stops the start: put the project in the path (`/projects/{slug}/...`, `/tickets/{ref}/...`) and never take a project from a body or a query for a decision.
- To know who calls, add a parameter `principal: Annotated[Any, Depends(ctx.person)]`; `principal.id` is the person, `principal.is_admin` is true for a human admin. `ctx` has no admin helper: a route that must be admin-only checks `principal.is_admin` itself and refuses with a plain sentence: `raise ApiError("forbidden", "Only an admin can change this")` (`from crewhub_loops.api.errors import ApiError`; `forbidden` is 403, `not_found` 404, `conflict` 409, `validation_error` 400).
- **A setting of the whole installation** (one value, not one per project) still gets its routes under `/projects/{slug}/...`: the switch then applies and nobody reaches it through a project where the plugin is off, and the value is one row.
- `/api/plugins/<id>/secrets/<name>` belongs to the core (the Settings screen). A plugin does not register that path.

**What `ctx` gives** (these are the gateway, and nothing else; every name an SDK 2 `ctx` has is in `docs/plugins.md` section 3, and the ones that are promised are in `docs/plugin-api/hook-api.json`; read `services/api/src/crewhub_loops/plugins/context.py`):

| member | what it does |
|---|---|
| `ctx.id`, `ctx.manifest` | the id and the parsed `plugin.json`. Not promised |
| `ctx.router` | the router above |
| `ctx.read` | a reader: `ctx.read.query(sql, params)` and `.query_one(sql, params)` (rows are `sqlite3.Row`). It can read any table, but **only your own tables are promised**: a migration of crewhub may change or remove every other table and column. Take a fact about a project, a ticket or this computer from `ctx` instead. Never read `plugin_secrets`, another plugin's `p_...` tables, or `host_tasks` (use `ctx.host_task_result`). |
| `ctx.write()` | a context manager: `with ctx.write() as tx:` is one transaction. `tx.execute(sql, params)` accepts only `INSERT`, `REPLACE INTO`, `UPDATE` and `DELETE FROM` of a table named `p_<id>_...` (no `WITH`, no leading comment, no `schema.table`); anything else raises. `tx.query` / `tx.query_one` read. |
| `ctx.project(slug)` | the project row (404 when none). Promised columns: `id`, `slug`, `key`, `name`, `archived_at` |
| `ctx.ticket(ref)` | the ticket row (404 when none); its `project_id` is its project. Promised columns: `id`, `key`, `project_id`, `title`, `status`, `archived_at` |
| `ctx.active_project(project_id)` | the project row (the same promised columns), 409 when the project is archived: call it before a write into a project |
| `ctx.comment(ref, actor_id=..., text=...)` | adds one comment (plain text) on a ticket through the core's comment function, as `actor_id`; returns the row, of which only `id` is promised. **`actor_id` must be the person of the request** (`principal.id`): the server will check this, and will then refuse any other value. This is the ONLY way to write a comment. Call it OUTSIDE `with ctx.write()`: it opens its own write, and nesting it answers 409. |
| `ctx.this_machine()` | THIS computer (CL-768: crewhub runs on one device): a `ThisMachine` with its host `id` and `twg_installed` (what its latest report says; None: not known), or None when crewhub cannot ask it (no computer enrolled yet, or the container road, whose local key only reports folders). There is no label and no other computer. |
| `EnabledProject.folders_host_id` | Retired in CL-768. Reading this property in a route returns `409 conflict`. Use `ctx.this_machine()` to get the working host. SDK 2 has no `usable_machine`, `usable_machine_from`, `usable_machines` or `machine_label` methods. |
| `ctx.every(seconds, fn)` | runs `fn()` every `seconds` (a whole number, 60 to 86400), called from `register(ctx)`. `fn` is a plain synchronous function with no argument: it runs in a worker thread, one run at a time, started after every plugin loaded and stopped with the app. At most 4 timers per plugin. **A timer cannot ask a host task**: `fn` has no caller, and `asked_by` must be the person of a request. Ask on a route. The Git plugin does it in a timer with `ctx.user` and `ctx.enabled_by`, which are not promised, so do not copy that. |
| `ctx.first_repo(project_id)` | a project's first live repository (`owner`, `name`, `default_branch`), or None. "First" is the release target when there is one, else the one highest in the project's list. |
| `ctx.enabled_projects(limit)` | the live projects this plugin is on for. Use only `id`: `updated_by` is not promised. |
| `ctx.now()` | the current time, as the server writes it |
| `ctx.person` | the dependency for the calling person (above). Promised of that person: `id`, `display_name` and `is_admin`. `is_admin` is about the whole installation: it does not say what the person may do in one project |
| `ctx.hooks` | collects supported hook implementations during registration (section 12) |
| `ctx.host_task(name, values, host=None, *, asked_by)` | asks THIS computer for one fixed task (section 7b); leave `host` out (this computer's id still works; any other id is `404 not_found` "No such host"). `asked_by` is the route's own principal (`Depends(ctx.person)`), always a person. Returns the task: `id`, `values`, `state`... Like `ctx.comment` and `ctx.host_task_result`, call it OUTSIDE `with ctx.write()` (each opens its own write; nesting answers 409). |
| `ctx.host_task_result(task_id)` | one of THIS plugin's tasks as it stands now: `state` (open, claimed, answered), `answer` (the word), and with `ok` its `version` and `result`; None for an unknown id or another plugin's. |

**What you can count on.** The names in `docs/plugin-api/` stay as they are through hook API 2.x. The table above adds a few columns and fields, each called promised there, and `docs/plugins.md` section 3 lists what some names give (such as `query` of `ctx.read`). **Everything else can change or go at any time, without notice**, also when this text describes it or a plugin of crewhub uses it. Not promised: every event, every hook but `on_unload`, and `ctx.enabled_by`, `http`, `id`, `manifest`, `secret`, `timers`, `twg_installed` and `user`.

Core tables are never written by SQL: the core's own domain functions are the only writers, and `ctx` offers the ones a plugin may use (`comment`). If you need another, ask the lead: it is a change to the core, not to your plugin.

## 4. Migrations

`plugins/<id>/migrations/001_name.sql`, `002_...`: three digits, an underscore, lower-case letters, digits and underscores, `.sql`. They are numbered 1..n with no gap and they only grow. They are the plugin's own: the core's `user_version` is never touched, and how far a plugin has run is kept in `plugin_schema`.

- All pending files of one plugin run in ONE transaction at start-up. Migrations run after `register(ctx)` and the route checks. Database access is closed during registration. Migrations finish before routes are mounted. A changed file that was already applied (its checksum is kept) stops the start; so does a folder with fewer files than were applied. To change a table, add a new numbered file.
- Every statement must begin with `CREATE`, `ALTER`, `DROP`, `INSERT`, `REPLACE INTO`, `UPDATE` or `DELETE` (leading comments are fine) and its target must be named `p_<id>_...`. An index is named `p_<id>_...` too. After the run the loader compares what exists with what existed: any new table, index or trigger not named with the prefix stops the start, in the main and in the temp schema.
- A migration may NOT contain: `PRAGMA`, `ATTACH`, `DETACH`, `VACUUM`, `REINDEX`, `BEGIN`, `COMMIT`, `ROLLBACK`, `SAVEPOINT`, `RELEASE`; any `TEMP` or `TEMPORARY` object (a temp table is searched before the core table of the same name, and would shadow it); **any `CREATE TRIGGER` or `CREATE VIEW`** (plugins can define tables and indexes only); **any schema-qualified name** (`main.x`, `temp.x`, anything of the form `a.b` outside a string or a comment); and `ALTER TABLE ... RENAME TO` a name without the prefix (`RENAME COLUMN` is fine).
- A column may `REFERENCES` a core table (hello's `project_id` does). Reading core tables in an `INSERT ... SELECT` is allowed; writing them is not.
- Data stays: switching a plugin off, or deploying without it, keeps its tables and rows.

## 5. The web part

Plain React, built into the web app at build time from `plugins/*/web/index.tsx`. There is nothing to load at run time.

- **The only import is `@crewhub/plugin-sdk`.** It gives the five primitives (`Button`, `Card`, `Chip`, `Field`, `Menu`), the React hooks `useState`, `useEffect`, `useMemo`, `useCallback`, `useRef`, the query hooks `useQuery`, `useMutation`, `useQueryClient`, and the types `PluginWeb`, `ProjectTab`, `TicketCard`, `ProjectTabProps`, `TicketCardProps`, `PluginSdk`, `PluginApi`. Do not import `react`, a path of the app, or a package: that would give the plugin its own copy of React or a reach into the app. A new need is a new SDK version, not a new import. Interactive elements are those five primitives (see `apps/web/src/components/primitives/` for their props); a new component is the lead's decision, not yours.
- **Text, headings and lists:** the SDK has no primitive for them. Use plain `p`, `strong`, `h3`, `ul` and `li` with the kit's own classes (`stack`, `cluster`, `muted`, `mono`, `label`), as the Hello and Bitbucket plugins do. There is no inline-code style either: put `mono` on a `span` or a `code`. A React type is not importable (it would be an import of `react`): take the types the SDK exports, or write the props type yourself. Whatever comes from outside (a title, a name, a branch) is shown as TEXT through React, never as markup (no `dangerouslySetInnerHTML`).
- **A link to another site** is `Chip.Link` with `href`, `target="_blank"` and `rel="noopener noreferrer"`, and only when the address came in a field you checked; never an `a` of your own.
- **A screen that waits for an answer** polls with `useQuery({ queryKey: key, queryFn: () => sdk.api.get<Answer>(`/projects/${slug}/pull-requests`), refetchInterval: (query) => (query.state.data?.taskOpen ? 4000 : false) })` (`Answer` is your own type with `taskOpen`; `key` is `["plugin", sdk.id, "prs", slug]`, as in `plugins/bitbucket/web/index.tsx`) and stops when it is answered; a refresh by hand is a mutation that sets the query data.
- **Times** are written by the app's own rule, through `sdk.time` (no words of your own, no `Date` formatting, no `toLocale...`): `sdk.time.ago(iso, now?)` is "how long ago" in a sentence (`5m ago`, `3h ago`, `6d ago`; from 7 days `on 12 Nov`, with the year when it is not this year), `sdk.time.moment(iso, now?)` an exact moment (`18:00` today, else `12 Nov, 18:00`), `sdk.time.future(iso, now?)` a moment ahead in a sentence (`18:00`, `tomorrow 09:00`, `Fri 13 Nov, 09:00`). Each gives "" for a missing or bad time. Keep the clock fresh with a `useState` and a `useEffect` interval and pass it as `now`.
- **Default export** `{ projectTabs?: [{ id, label, Component }], ticketCards?: [{ id, Component }] }` typed as `PluginWeb`. `id` matches a name in `contributes`; `label` is a key of the plugin's own `i18n/en.json`.
- A project tab's `Component` gets `{ sdk, slug }`; a ticket card's gets `{ sdk, slug, ticketRef }` (the ticket key). The tab is at `/p/<slug>/x/<plugin>/<tab id>`; the card shows on the ticket page, and in the phone's Details section.
- `sdk.time` is the app's time rule (see Times above). `sdk.t(key, vars?)` is the plugin's words: `key` is relative to `i18n/en.json` (`"greeting.label"` is `plugin.<id>.greeting.label` in the app's table); `{name}` in a string is replaced by `vars.name`. Every visible string goes through it: no English in the code.
- `sdk.api.get(path)`, `.post(path, body?)`, `.put(path, body)`, `.del(path)`: paths are relative to `/api/plugins/<id>` and start with `/`. Errors are the app's `ApiError`.
- Colours only through the variables of `tokens.css`; no hex literal in `plugins/*/web` or in a `.css` file of a plugin: `./scripts/check.sh` refuses it. Lint and typecheck cover `plugins/*/web`.
- The host wraps every tab and every card in its own error boundary: a plugin that throws shows one plain notice in its own place and the page around it works. Still, handle loading and error states yourself.
- The web part shows only for a plugin that is ON for the project; the server enforces it too, so never rely on the page hiding something.

## 6. Installing and switching on

- **Installing is a deploy.** The folder is in the release: the API image copies `plugins/` to `/app/plugins`, the web build reads it. Nothing is installed at run time, and there is no upload. (`CHL_PLUGINS_DIR` points the loader at another folder, which is how a test builds a plugin in a temp folder.)
- **Switching on is per project, by a human admin:** Settings > Plugins, one switch per project (anyone else sees On or Off). Off is the default. The API is `GET /api/plugins?project=<slug>` and `PUT /api/projects/<slug>/plugins/<id>` with `{enabled, revision}` (a compare-and-swap on the revision); it is audited as `plugins.enable` / `plugins.disable`.
- A plugin that does not come with crewhub is refused while the project roles are on, see part 0.
- Removing a plugin = delete the folder and deploy. Its tables and rows stay until someone drops them on purpose.

## 7. Project and network boundaries

> **Rule 2.** Keep credentials outside plugins. Never read credentials from core tables or files, log private values or open a network connection from a plugin.

Every route must identify a project or a ticket. The loader refuses installation-wide routes and manifests with secret or host declarations. For a supported integration, use a fixed host task as described below. Ask for a reviewed extension to the SDK if the existing task list cannot serve your use case.

## 7b. Asking this computer for a fixed task (host tasks)

Some facts only exist on THIS COMPUTER, where crewhub's agents run (a CLI with the person's own login, for example Atlassian's `twg`). A plugin cannot run anything: it asks for a task, and this computer's `crewhub host watch` does it. crewhub runs on one device (CL-768): there is no other computer to ask.

- **A closed list.** The core knows a few tasks by NAME (`plugins/host_tasks.py`, `CORE_TASKS`). A plugin can ask for six: `twg.bitbucket.prs` (the open pull requests of one Bitbucket repository, reduced on this computer), and the five GitHub reads of the git plugin: `git.gh.commits`, `git.gh.prs`, `git.gh.issues`, `git.gh.rate` and `git.gh.search`. `git.clone` is the core's own and no plugin may ask for it. The command that runs a task is built in the CLI's own code and nowhere else. A plugin declares the names it uses in `plugin.json` (`hostTasks`, with `host_task.ask` in `commands` for SDK 2) and can add NOTHING to the list: no command, no path, no argument, no free text. The values of each task are checked by the core's own rule, exactly these keys and no other: `twg.bitbucket.prs` takes `workspace` and `repo` (`[A-Za-z0-9][A-Za-z0-9._-]{0,61}`); `git.gh.commits` takes `owner`, `repo`, `branch` and `page`; `git.gh.prs` and `git.gh.issues` take `owner` and `repo`; `git.gh.search` takes `owner`, `repo` and `key` (a ticket key); `git.gh.rate` takes no value. EVERY value is a string. Each key has its own strict pattern (an owner, a repo and a branch as GitHub spells them, a ticket key, and `page` is the string `"1"` to `"20"` with no leading zero: `"page": 1` is refused); `git.gh.rate` takes an empty dictionary, `{}`. A value that does not fit is refused with `validation_error`.
- **Ask:** `ctx.host_task(name, values, asked_by=principal)` with the person who triggered the request; `ctx.this_machine()` says first whether crewhub can ask this computer at all. At most ONE unanswered task per plugin, host and task name (tasks of different names can be open at the same time): a second ask of the same task returns the open one WITH ITS values (they may be another project's, so never show them to someone else; say "busy" and try again). A task nobody answered in 2 minutes is closed as `expired`.
- **The answer comes LATER.** Keep what you show: store the last good answer (and the word of the last answer, whatever it was) in your own tables per project, show it with its age, and let a failed refresh change the word but never take the list away. Read the answer with `ctx.host_task_result(task_id)` on the next request; the screen polls while a task is open.
- **The words of an answer:** `ok` (with the result), `no_twg`, `not_signed_in`, `timeout`, `too_big`, `failed`, `unknown_task`, `bad_values`, and the server's own `expired`. Give each a plain sentence for the person and name what to do (which command, on this computer). **What is promised is the name of a task:** a `plugin.json` that names it stays accepted. **What it answers is not.** `twg.bitbucket.prs` uses a program of somebody else, so it may answer that it is not available (`no_twg`, or another word) at any time, also for good. Your plugin must go on without the answer, as Bitbucket does.
- **`asked_by` is not proof against a hostile plugin: plugins are trusted code.** The result is never in a log, an audit row or an event.
- **No secret of ours.** twg's login stays on this computer; the plugin declares no secret and no outside host for this, and the settings text must say whose reach it uses ("twg acts with the reach of the person signed in on this computer: everyone who may open this tab sees the repository's pull requests through that login").

## 8. Testing a plugin

Test it in memory, the way the existing tests do (read them first; they are the model):

- `services/api/tests/test_plugins.py`: builds a plugin folder in `tmp_path`, starts `create_app(Settings(plugins_dir=..., db_path=Path(":memory:"), ...))` inside a `TestClient`, overrides `current_principal` to a person (a `Principal` of kind `user` and role `admin`, as `test_plugins.py` builds it), and checks: it loads; its migration runs once and not again; a table outside the prefix is refused; a route answers where the plugin is on and is 409 where it is off; off and on again keeps the data; a comment is written through `ctx.comment`.
- **An empty database starts with the project roles on, also in a test.** So turn them off in your test before you switch your plugin on, after the `TestClient` has started: `with app.state.chl.db.write() as conn: conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")`. Do this only in the database of a test, never in that of a running crewhub: there the owner turns the roles off in Settings > Features.
- `services/api/tests/test_host_tasks.py` (a fake HOST client with a host key made in the test: read, answer, refusals) and `services/api/tests/test_bitbucket_plugin.py` (the real plugin from the repo, a fake computer that answers the task, each word as its state) are the model for a plugin that asks this computer.
- Keep each test fast and few, and put no real secret, host or key in a test.
- `./scripts/check.sh` must be green (lint, typecheck, the web build, the guards, the in-memory API tests); it also lints and format-checks the Python of `plugins/` and runs strict mypy on each `plugin.py`, so run it on your plugin and add your plugin's own test.
- Look at your plugin in a browser before you hand it in: build the web app, start your own API with `CHL_PLUGINS_DIR`, turn the project roles off in Settings > Features (your new database starts with them on), switch the plugin on in Settings > Plugins and use it. Use your own ports; never the production ones.

## 9. What review checks

Whoever reviews a plugin reads it like a pull request and checks that:

- every table is named `p_<id>_...`, the ids do not overlap, and migrations hold none of the forbidden statements (section 4);
- writes go through `ctx.write()` and `ctx.comment()` only, and every route puts the project in its path (`{slug}` or `{ref}`) so the switch applies;
- plugin code uses only approved host tasks for integrations and never opens a socket, launches a process or reads credential storage, including `plugin_secrets`;
- the web part imports only `@crewhub/plugin-sdk`, uses the five primitives, has no hex colour and no English outside `i18n/en.json`;
- the README says what it is, its routes and what it needs; the manifest declares exactly what it uses, and no more.

## 10. The worked example: `plugins/hello`

The smallest plugin: a greeting per project, shown as a tab and as a ticket card, with a button that adds a comment. No secret, no outside host. Read the files in this order.

1. `plugin.json`: id `hello`, sdk 2 with `requires.hooks` `>=2.1.0 <3.0.0` and `commands` `["comment.create"]` (it adds one comment, which an SDK 2 plugin must declare), one tab and one card both named `greeting`.
2. `migrations/001_greetings.sql`: one table, `p_hello_greetings(project_id PRIMARY KEY REFERENCES projects(id), text 1..200 characters, updated_at, updated_by REFERENCES principals(id))`.
3. `plugin.py`: `register(ctx)` defines three routes: `GET /projects/{slug}/greeting` (reads the row with `ctx.read.query_one`, or the default "Hello, world"); `PUT /projects/{slug}/greeting` (calls `ctx.active_project`, then one upsert inside `with ctx.write() as tx:`, `updated_by` from `ctx.person`); `POST /tickets/{ref}/say-hello` (finds the ticket's project with `ctx.ticket(ref)`, then `ctx.comment(ref, actor_id=principal.id, text="Hello from the hello plugin: <greeting>")`). Both `{slug}` and `{ref}` routes get the 409 switch for free.
4. `i18n/en.json`: the words, with keys such as `tab`, `title`, `greeting.label`, `ticket.say`.
5. `web/index.tsx`: `GreetingTab` (a `Card`, a `Field` and a `Button`, with `useQuery` and `useMutation` over `sdk.api`, and a second Card that explains how a plugin works) and `GreetingCard` (the greeting and a `Button` that posts to `/tickets/<ticketRef>/say-hello`), exported as `{ projectTabs: [{ id: "greeting", label: "tab", Component: GreetingTab }], ticketCards: [{ id: "greeting", Component: GreetingCard }] }`.
6. `README.md`: what is in the folder, how it is installed, switched on and removed, its routes and what review checks.

Make a new plugin by copying this shape, not by editing hello.

**Which plugin to copy.** Hello for a plugin, and Bitbucket for a host task that a person asks for. **Git is no example for a plugin of your own:** it uses parts of the server that are not promised (`ctx.user`, `ctx.enabled_by` and imports from crewhub's own code).

**Adding a plugin to this repository also changes four checks, and the PR must carry them:** `docs/route-access.txt` lists every route of every plugin (`cd services/api && uv run python ../../scripts/gen_route_access.py`; `check.sh` fails on a stale file); the registry snapshot `test_the_three_real_plugins_are_declared_as_they_are_today` in `services/api/tests/test_hooks_loading.py` pins the bundled plugins' routes, jobs and capabilities; `test_the_rows_of_a_plugin_survive_its_move_to_sdk_2` in the same file asserts the exact set of SDK 2 plugins and their seeds (`moved`, `seeds`: a new SDK 2 plugin is added there, even one without routes); and the plugin's own test (section 8). The lead decides whether the new plugin belongs in these pins.


## 11. Outside the SDK

A plugin panel on Settings > Plugins (a plugin's settings live in its own tab for now); a secret per project; events of a plugin on the event stream; CLI commands, chat or Team screens for a plugin; plugin-owned core tables or triggers; loading a plugin without a deploy; rotating the operator's key file. If a plugin needs one of these, stop and ask the lead: it is a new SDK version.

## 12. SDK 2 registration and hooks

Use the SDK 2 manifest in section 2. Choose a `requires.hooks` range covering the functions the plugin uses. Write a synchronous registration function that returns `None`. Register project routes during startup. Keep database access inside the handlers. For details see `docs/plugins.md`, section 12.

```python
from typing import Any


def register(ctx: Any) -> None:
    @ctx.router.get("/projects/{slug}/hello")
    def hello(slug: str) -> dict[str, str]:
        return {"text": "Hello"}
```

- **Load order.** The loader builds routers and contexts, calls each registration with database access closed, checks routes and validates the registry. It then applies migrations before mounting the routers.
- **Hooks.** Only `on_unload` runs plugin code today, and it is the only promised hook (`docs/plugin-api/hook-api.json`). A plugin in your own installation registers `on_unload` like this. Only a plugin that is added to this repository needs a place in the import check first.

  ```python
  from typing import Any

  from crewhub_loops.hooks import hookimpl


  def register(ctx: Any) -> None:
      @hookimpl("on_unload")
      def stop() -> None:
          ...  # short: there are two seconds for everything together

      ctx.hooks.register(stop)
  ```
- **Commands.** `ctx.comment` and `ctx.host_task` are refused unless `plugin.json` declared them (`commands`, and the task in `hostTasks`). The permissions are copied from the manifest before any plugin code runs; changing `ctx.manifest` widens nothing.
- **Timers.** Use `ctx.every` at intervals of 60 to 86,400 seconds. The registry lists these timers as jobs.
- **Shutdown.** Keep unload callbacks short. Timers and unload hooks share a two-second shutdown budget. The server stops waiting when it expires. It cannot interrupt synchronous Python code already running.
- **The boundary.** A plugin is trusted code in the server's process: the loader's checks catch honest mistakes, not hostile code; the review does the rest.
- **Compatibility.** The promised names only grow within 2.x. One goes only in a new major version, after a deprecation in a full release. See `docs/plugins.md` section 12 for the compatibility check and the switch-off rules.
