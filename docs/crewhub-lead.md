# The crewhub lead: skill, install and the end-to-end run

The crewhub lead is the one agent flagged `is_crewhub_lead`. On a person's explicit request in its chat thread it
changes crewhub-loops "acting for" that person: agent and lane settings, project data and the restart of a lane with
another model. The rules are in the plan (`PLAN-crewhub-loops-agents.md` §4); this page is the operator's view. The
agent's own instructions are the skill, `skills/crewhub-lead/SKILL.md`.

## A role, not a name (CL-66)

The crewhub lead is a **role**: `agents.is_crewhub_lead` on one enabled agent. It does not matter what that agent is
called; the deploy lead, the lead or any other agent can hold it, and moving it never renames anything. Every rule asks the
role (`is_crewhub_lead` on the server, `isCrewhubLead` in the web app): the admin scope of a key, the delegation and
confirmation rules, the protected-target rule (the holder needs an owner ticket and a click), the chat thread and
the skill's "you are the one agent flagged" text. Nothing keys on the literal name `crewhub-lead` any more (it stays as
the **skill** id in `GET /api/skills/crewhub-lead`).

The owner gives or moves the role in **Settings → Agents**: the lead's card names the agent that holds it now, and (owner
only) a choice of enabled agents with a confirmation, or the agent's own page ("Make crewhub lead"). Both call
`PUT /api/agents/crewhub-lead {name, revision}`: owner-only on the server, the agent's revision is checked
(`409 version_conflict` when it changed), and the previous holder's admin keys stop working in the same transaction. A
rename is no longer needed to give an agent the role.

Protected: the coordinator, a protected agent, the postman and the team probe, and the crewhub lead. The crewhub lead and the
coordinator are protected by their **role**; any other agent by its **flag** `protected` (migration 112), which only the owner sets
(`PUT /api/agents/{name}/protected`, audited `agents.protected`). The postman and the team probe are system principals, protected
by **name** (`PROTECTED_NAMES` in `domain/delegations.py`; until CL-491.2 PR-2c' it also holds this host's older names, which go
once the host has set the flag on its agents).

## The coordinator and the operators (roles, not names)

Two more flags on an agent row (migration 037, CL-43 O6a), set by the owner only (`PUT /api/agents/{name}/coordinator`
and `/operator`, body `{value, revision}`, `409 version_conflict` on a stale revision, audited as `agents.coordinator`
and `agents.operator`). An operator cannot grant either, not even to itself.

- **`is_coordinator`**: at most one agent (a partial unique index; setting it clears the previous holder). It is who the
  system alerts (the watchdog, the delivery, lane-health and team-input notices) and the session its notices are typed into.
  The quick-ask target `inbox` is the Inbox project, by its slug (CL-267; the old word `g-man` is accepted for one more release and then removed). `coordinator_id()` in `domain/coordinator.py`: the flagged enabled agent, else the crewhub lead, else nobody (the alert is skipped).
- **`is_operator`**: any number of agents. It replaces the fixed agent names of the coordinator and the lead in the operator checks
  (`Principal.is_operator`): deliveries, lane reads, the event stream. The flag is read from the row on every request,
  so removing it ends the rights on the next call; a disabled agent holds nothing.
- A fresh install sets them in the seed folder's `agents.yaml` (`coordinator: true`, `operator: true`; at most one coordinator).
  Migration 037 gives an existing database the old rights: coordinator and operator for the coordinator's agent, operator for the lead's.

No agent is the coordinator by its name (CL-104 removed the fallback to the coordinator's name). Operators have no name fallback either: a principal built by hand is no operator unless it says so.

A notice addressed to the coordinator is resolved to the **current** coordinator when the drain lists and claims it, so a
hand-over never strands a pending alert. With no coordinator it stays pending (never closed) and the journal says so.

## The skill

| Item | Value |
|---|---|
| Source | `skills/crewhub-lead/` in the repo: `SKILL.md` (the text) and `skill.json` (name, version, files, sha256) |
| Served by | `GET /api/skills/crewhub-lead` (any signed-in principal; the lead reads it with its agent key) |
| Answer | `{name, version, sha256, files: [{path, content}]}` and an `ETag` (`"<version>-<sha256>"`, so a version-only bump invalidates it); `If-None-Match` gives 304 |
| Same text for | Claude Code, Codex and OpenCode |
| In the image | `infra/api.Dockerfile` copies `skills/` to `/app/skills`; `CHL_SKILLS_DIR` overrides the path |

### Version pinning

- The version is an integer in `skill.json`. A person raises it with **any** change of the text and sets the new
  `sha256` (the test `test_skills.py` prints the value when it is wrong). The server refuses to serve a directory whose
  files no longer match the manifest, so a text change without the manifest never reaches an agent.
- `GET /api/skills/crewhub-lead?version=N` pins: another served version is `409 skill_version_mismatch` with
  `{served, requested}`. There is no silent fallback to the latest.
- The skill is not an input of an action: an action is defined by the request, the delegation and the plan. The
  server has no field for a skill version in an action request or in step evidence, so nothing claims one. An upgrade
  or a rollback of the skill changes no action in flight; the e2e upgrades the skill while an action runs (after the
  `record` step) and proves the plan, params, revision and the outcome are unchanged.

### Install (an operator act, never done by a builder)

```sh
crewhub skill install crewhub-lead --target claude --dest ~/.claude/skills
crewhub skill install crewhub-lead --target codex --dest ~/.codex/skills --version 1
crewhub skill install crewhub-lead --target opencode --dest ~/.config/opencode/skills
# the Linux installer's road, from the release on disk, with no key: --from-dir <release>/skills (offline)
```

**`crewhub setup` does this for the assistant** (CL-284b), BEFORE it starts it, from the `skills/` folder of the checkout or release the CLI runs from (`--from-dir`: no network, no key): for claude into the lead's work
folder (`<cwd>/.claude/skills`), for codex and opencode into the user folders above (their project folders are not verified); a codex lead whose lane has its own codex home (CL-744) gets it in `<home>/skills`, and an opencode lead whose lane has its own settings folder (CL-770) in `<folder>/skills` (opencode reads `skills/**/SKILL.md` in every settings folder), after that folder passed the start's folder rule (for opencode with its opencode rule; else `no_skill` and the sentence), written only through the folder the rule opened. Missing folders are made 0700 and yours, never through a link; a folder of someone else's or one
open to others stops setup with `no_skill` and the reason, before anything is started. The step prints `skill (crewhub-lead for <kind>): ok crewhub-lead vN installed at <path> ...`. **Every run installs a freshly verified
copy, so a hand edit of that skill is overwritten.** Only a folder that carries the marker a previous install wrote (`.crewhub-skill.json`) is replaced (CL-271); anything else of that name is refused with `<name> in --dest is not a skill that crewhub installed ...` (also by `crewhub skill install`, online or `--from-dir`), and setup stops with `no_skill` and that sentence. The skill (section 5) tells the assistant how to make a new lead from the owner's chat line: all options passed (it has no terminal), the owner's Confirm click, then `project assign-lead`.

**The skill of a PROJECT lead (`crewhub-project-lead`, CL-370)** is installed the same way, by the same verified road, but ONLY when a PERSON runs `crewhub lead new` or `crewhub lead start`, ONLY for a claude lead, and ONLY into
`<the lead's folder>/.claude/skills` when that folder is strictly under the person's own home folder (checked part by part before anything is created: never the home folder, never a folder above it, no link, nothing writable by
others; otherwise the start stops with `no_skill` and nothing was created). The **host watcher installs nothing**: it starts leads in folders the crewhub lead can change; such a lead is guided by the postman's line
("Work it ON the ticket ..."). As for `crewhub-lead`, **every start installs a freshly verified copy, so a hand edit of that skill is overwritten (a decision, not an accident: a reviewed copy is installed, a hand edit is not trusted).**

`--dest` is always explicit: no default directory, no environment variable is read (a real `CLAUDE_CONFIG_DIR` is
never consulted). The command fetches with the pin and recomputes the sha256 over the files. The destination is opened
one path component at a time with `O_NOFOLLOW`, so a symlink **anywhere** on the path is refused. Every directory on the path (`/` and each ancestor) must be
owned by you or by root and not group/world writable (a root-owned sticky directory such as `/tmp` is accepted as an
ancestor); the destination itself must be yours. On a system with a user-private-group umask (002) a fresh directory is 0775:
`chmod 755` it first. Every later write goes through that directory descriptor, so swapping an
ancestor mid-install cannot redirect it. Paths that leave `<dest>/crewhub-lead` are refused.

The update is atomic: the new copy is staged as `.crewhub-lead.new-*`, then swapped with `renameat2(RENAME_EXCHANGE)` (macOS: `renameatx_np` with `RENAME_SWAP`)
(Linux, glibc 2.28+), so `<dest>/crewhub-lead` is never absent once installed; the old copy is removed afterwards.
One install runs at a time per destination (an exclusive, non-blocking `flock` on the destination descriptor, retried
for 30 s, then a clear error; a filesystem without locks, such as some network mounts, is refused with its own message). At every start the
command first restores a leftover when the installation is missing and the leftover is *complete*: a valid marker (name, version, target, sha256) and exactly the files that hash to that sha256, no symlink,
no extra or missing file, and it is for the requested `--target` and pin (another target or version is not
restored). The marker is written under a temporary name and renamed last, so a kill inside its write
leaves an incomplete leftover. Recovery opens before it trusts: the marker is read first (a leftover without a valid marker is never read at all),
then every file is opened `O_RDONLY|O_NOFOLLOW|O_NONBLOCK` relative to the checked directory descriptor and its
descriptor is checked (regular file, one link, owned by you, within the size bounds) before a byte is read; a hard
link to something outside, a FIFO, a symlink, another owner, too big, too many or too deep discards the leftover.
An incomplete leftover is removed at once; a complete leftover that was not restored is kept until the new install
has succeeded and only then removed, so a failed install never destroys the only complete copy. The installed directory holds `.crewhub-skill.json` with the version and hash.

Rollback is `--version N-1` while the server still serves it; otherwise `git revert` the skill change and deploy.

## What the lead may do, and how

1. A person writes the request in the lead's chat thread (bubbles feature on).
2. The lead reads it (`crewhub dm read`), and submits the action with `crewhub admin request ... --message dm_...`.
   The server binds one delegation to that message: action, target, payload hash, revision, 24 h expiry.
3. EVERY bound request answers `409 confirmation_required` until the owner clicks (CL-240; reading words in the chat
   line confirms nothing): the owner sees a card under that message in the lead's chat (and a mark on the lead's dock
   icon), and confirms or declines. The lead then retries the same command. Only after the click is the delegation consumed.
4. The target lane (or its registered lead) attests quiet with its own key.
5. The lead runs `crewhub agents export --check` and reports the diff; nothing is installed by the lead.

The old executor road (`crewhub_agentctl.py`, the action routes) is gone (CL-233); a restart or a start is made with the CLI (`crewhub agent start/stop`, `crewhub lead new`).

What it never does is listed in the skill (§3) and enforced by the server: Done, its own rights and keys, users,
keys, sessions, production, reboot, protected targets without the owner's ticket.
