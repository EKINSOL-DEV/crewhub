# bitbucket: the open pull requests of a project's repository, read by twg on this computer

A project tab "Pull requests". It is read-only: no ticket card, no ticket write, nothing sent to Bitbucket. The plugin is only a **proxy**: it asks this computer (crewhub runs on
one device, CL-768), where Atlassian's `twg` is installed (a core host task, `twg.bitbucket.prs`), keeps the reduced answer that comes back later, and shows it. crewhub never sees twg's login;
the plugin declares **no secret and no outside host**.

## What is in the folder

| file | what it is |
|---|---|
| `plugin.json` | id `bitbucket`, `sdk` 2 with `requires.hooks` and its one command `host_task.ask`, one project tab `pull-requests`, `hostTasks: ["twg.bitbucket.prs"]` (a name of the core's closed list), no secrets, no hosts |
| `plugin.py` | the routes below; `ctx.host_task` / `ctx.host_task_result`, `ctx.write()` for its own tables, `ctx.this_machine()` for this computer and its twg state |
| `migrations/001_bitbucket.sql` | `p_bitbucket_repos` (project to workspace/repo), `p_bitbucket_last` (per project: the task it waits for, the last `ok` answer kept, the word of the last answer); `p_bitbucket_machine` (the machine an admin once picked) is no longer read or written since CL-768: an applied migration is never edited |
| `web/index.tsx`, `i18n/en.json` | the tab, with a plain sentence for every state, and the settings of this plugin |

## Install, switch on, remove

Installing is a deploy (the folder is in the release). A human admin switches it on per project (Settings > Plugins). Then, in the tab's **Settings of this plugin**, an admin
couples the project (workspace and repository); from then on this computer is asked. It must have twg installed (`crewhub doctor --report` says so) and run `crewhub host watch`.
Removing = delete the folder and deploy; the tables stay.

## The routes (signed-in people; every path has the project, so the switch applies)

- `GET /projects/{slug}/repo`; `PUT /projects/{slug}/repo` `{workspace, repo}` (admin; the core's name rule)
- `GET /projects/{slug}/machine`: this computer's twg state (`thisComputer`, null when crewhub cannot ask it) and `canChange` (an admin); never a list, a host id or a label
- `GET /projects/{slug}/pull-requests`: the kept list with its age, the last word, whether a task is open; it asks a new task when the kept answer is older than 30 s and none is open. `POST /projects/{slug}/refresh` does the same by hand (not twice within 5 s)

## Safety

twg acts with the reach of the person signed in on this computer: everyone who may open the tab sees the repository's open pull requests through that login. Titles, names and
branches come from Bitbucket and are shown as text, never as markup; the link of a pull request comes from its `url` field only (https on bitbucket.org, checked by the server),
in a new tab with `rel="noopener noreferrer"`. The kept answer and the last word are per project: a project never sees another's list, not even through "busy".

## KNOWN LIMIT

The core allows **one open task per plugin per host**. With one computer for the whole installation, while one project's task is open another project's ask gets "this computer
is reading another repository, try again in a moment" and nothing is stored for it. Fine for a first version; a task per project would need the core to allow more open tasks.

## What review checks

Tables named `p_bitbucket_...`; writes through `ctx.write()` only; no network; no secret; the task name is on the core's list; the web part imports only the SDK and uses the five primitives.
