# git: a project's GitHub commits, pull requests and issues, read by gh on this computer (backend, CL-501 S3)

The project tab "Git": the data side (S3) and the tab with its sub-menu and the Overview (S4; the Commit history, Pull requests and Issues pages are S5). It is **read-only**, and **the server never calls GitHub and holds no token**. The plugin asks
this computer (crewhub runs on one device, CL-768: `ctx.this_machine()`) for the core's fixed host tasks (`git.gh.commits`, `git.gh.prs`, `git.gh.issues`,
`git.gh.rate`, S1, and CL-521's `git.gh.search`), keeps the reduced, bounded result that comes back (the core already parsed it strictly; it is parsed again here) and the time of each try, and shows it.
Never a token, never gh's raw output. It declares **no secret and no outside host**.

## What is in the folder

| file | what it is |
|---|---|
| `plugin.json` | id `git`, `sdk` 2 with `requires.hooks` and its one command `host_task.ask`, the project tab `git`, the five `hostTasks`, no secrets, no hosts |
| `plugin.py` | the routes and the cycle below |
| `web/index.tsx`, `i18n/en.json` | the tab (S4): a sub-menu (the kit's `segmented-scroll` row of `btn-segmented` Buttons, so desktop and phone are the same row) and the Overview: three Cards (latest commits, pull requests, issues), each with the time it was fetched and where, a one-word Chip and a plain sentence when the last try failed (the last good rows stay), a repository line and, for an admin only, Refresh (the server says `canRefresh`). Rows are text only; the one link per row is a `Chip.Link` from the row's checked `url`, in a new tab |
| `migrations/002_git_search.sql` | **add-only**, one new table `p_git_search` (CL-521: per project and ticket key, the "Search older" result kept and the time of each try, at most 100 rows a project, dropped a day after it was kept or asked) |
| `migrations/001_git.sql` | **add-only**, two new tables: `p_git_last` (per project, kind and page: the task asked, the last `ok` result kept, the last word, the back-off counter, the repo it was asked for) and `p_git_rate` (per host id: the last allowance reading and the rate task's own state; since CL-768 one row is in use, this computer's) |

## Switch on

A human admin switches the plugin on per project (Settings > Plugins), as for every plugin. The project needs a live repo (the release target, else the first live repo by
position), this computer running `crewhub host watch` with `gh` signed in (`no_machine` when crewhub cannot ask it: no computer enrolled yet, or the container road), and the person who switched it on (the cycle asks as them, a task needs a person).
Otherwise the routes say why in one word: `problem` is `no_repo`, `no_machine` or `no_person`.

## The cycle (`ctx.every`, a tick a minute)

- Only for projects with the plugin on (not archived). A kind is due when `now - newest(kept, last word, asked) >= 10 min` plus a stable jitter of up to a minute per project.
- A `failed`, `timeout`, `expired`, `too_big` or refused kind waits 10, 20, 40, then 60 minutes (reset by the next `ok`). `not_signed_in` and `no_gh` wait 60 minutes, or a Refresh.
- First `git.gh.rate` on this computer; the project tasks are asked only while `remaining >= 200` for the resource they use (commits: core; pull requests and issues: graphql). Under that
  nothing is asked until `reset` plus 30 s, and the routes say `rateLimitedUntil`. The first tick waits for the first reading.
- A tick is bounded: a slice of at most 200 projects (round-robin, it goes on where the last one stopped), work for at most 10 of them, and a time budget of 8 s (the loader waits 20 s for
  a run at shutdown); the sweep of old pages deletes at most 200 rows. Each dispatched task is reserved against the last allowance reading (decremented) until a new one arrives.
- What is stored is the result as UTF-8 text, at most 64 KB of bytes; one that does not fit, a word the tables do not hold (`no_twg`) or a write that is rejected settles as `failed`
  with the back-off and the task pointer cleared, so nothing wedges. A branch is kept exactly as it is (a Git ref is case-sensitive); owner and repo are compared lowercase.
- The core allows ONE open task per plugin and task name on this computer: another project's open task of the same kind is `busy` and is tried again at the next tick.
- A failed try never takes the kept list away; every route answers the last good list with its time and the last word.
- History pages 2 to 20 exist only because a person asked and are dropped 24 hours after they were kept (kept or asked, not last read: a read writes nothing). A changed repo or
  default branch drops the project's rows.

## The routes (signed-in people; every path has the project, so the core's switch applies, 409 `plugin_off`)

- `GET /projects/{slug}/overview`: the repo, `problem`, `rateLimitedUntil`, and the first 10 of each of `commits`, `pullRequests`, `issues`, each
  `{items, keptAt, lastWord, lastWordAt, taskOpen}`.
- `GET /projects/{slug}/commits?page=1..20`, `/pull-requests`, `/issues`: the same for one kind (30 rows). A commit page above 1 is asked on demand, as the caller (same allowance rule).
- Every route asks the core's own member check (`report_export.require_member`: every signed-in person is a member, an agent must be one) in the route AND again in the plugin's
  ask function; a non-member gets the same 404 as a missing project. The core refuses agent keys for plugin routes anyway.
- `GET /projects/{slug}/tickets/{ref}/git` (CL-521, the ticket's Git card, in the ticket page's side column): the open pull requests (title or branch) and the commits (first line) that name the ticket's key as a whole word, case-insensitive (`CL-497` matches `cl-497` and `feature/CL-497-card`, never `CL-4970`), taken ONLY from what the cycle and the history pages already kept (it asks nothing and never reads gh); up to 20 pull requests and 30 commits, `more` says when there were others; a ticket of another project is a 404, like a non-member's request.
- `POST /projects/{slug}/tickets/{ref}/git/search` (CL-521, "Search older"): asks this computer for `git.gh.search` (the commits and pull requests of the repo that name the ticket's key, `gh search`, up to 30 of each), **only on this person's click**, as that person (a member; no admin needed): once per ticket per minute (429), at most 5 a minute per project (429), one open search on this computer (another ticket's open search is a 409 `busy`), nothing when the project has no repo or person or crewhub cannot ask this computer (409, `problem`). What it finds is kept per ticket (the Git card's `foundCommits` and `foundPullRequests`, the ones the kept pages did not have, the key matched again here because GitHub's search is fuzzy). The card's own read settles an answer that has landed; the cycle settles the rest. Opening a ticket never asks.
- `POST /projects/{slug}/refresh` (**admin only**): asks the three kinds now, as the caller, at most once a minute per kind; the back-off of a failed kind is respected and the allowance
  must be KNOWN to be open (an unknown allowance asks only the cheap rate task, on the cycle). Opening a tab never asks.
- An agent key is refused by the core for every plugin route; the plugin writes nothing to GitHub, a ticket or a core table.

## Safety

Every title, author, label and commit message came from a stranger on GitHub: they are data (cut at their caps on this computer and again by the core; shown as text only, S4).
A link is built on this computer and must be `https://github.com/<owner>/<repo>/(pull|issues|commit)/<id>` of the task's own repo, or the core refuses the whole answer.
gh acts with the reach of the person signed in on this computer.
