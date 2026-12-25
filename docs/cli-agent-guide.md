# crewhub CLI: guide for leads

A lead starts and stops its own team in herdr. The web does not do it. Every command ends in ONE fixed word; `crewhub <command> --help` has the table.
The owner's side is `docs/cli-user-guide.md`.

To make a crewhub plugin there is a separate skill, `crewhub-plugin` (the text is `docs/plugins.md`). It is not part of any standing briefing: load it only
when you are asked to make a plugin, with `crewhub skill install crewhub-plugin --target claude --dest ~/.claude/skills` (codex and opencode: the same with their `--dest`).

## The key line (word for word)

**The lead makes the key file of an agent, writes it (0400, owned by the user) and never reads it again; an agent reads only its own file, found through
CREWHUB_AGENT; nobody ever uses another agent's key.** Never put a key in an argument, a prompt, a log or a chat; refer to a key by path only.

## Start and stop workers

A worker has no key of its own: the pane gets `CREWHUB_AGENT=builder` and `CREWHUB_BUILDER=<name>` (the shared read-only builder key). Any lead may do this for its team;
your own `crewhub me` must say lead (else `not_your_team`).

```sh
crewhub agent start dev-7 --worker --kind claude --model opus --effort medium --session main --cwd ~/Work/project
crewhub agent stop dev-7 --session main
```

- `--session` (or `CREWHUB_HERDR_SESSION`), `--kind` and `--model` are required. `--cwd` is the worker's folder (default: yours), absolute; its trust is checked first.
  `--pane P` uses an empty pane; by default herdr splits a pane next to yours.
- **Proof of a worker:** its own `crewhub me --proof <code>` as `builder` (the shared builder key), whose `proof-<code>-0-<code>` is read from the pane after the typed line. The server cannot prove it (a shared key has no last use per worker).
- `agent stop` types `/exit` and waits 30 s. Its key stays. A lead agent is stopped only by the crewhub lead or the owner (admin key). For claude and codex it first reads the input box once: when the box holds text that was never sent, it types nothing and answers `pane_busy` (the sentence names the pane and its session). `agent stop <name> --session <s> --close-pane` is the way out: it closes the pane and types nothing (the box's text is lost, never sent).

## The claude account

`--claude-config-dir DIR` (an absolute folder, no `..`, no control character; a space is fine, it is quoted when typed into the pane; also on `lead new`, `lead start`, `setup`) is the account the new claude pane runs on: it is exported as
`CLAUDE_CONFIG_DIR` in the pane and recorded in the lane row. Default: your own `CLAUDE_CONFIG_DIR`. None known: claude runs on its default account and the answer says so.
codex and opencode ignore it.

### Which account a lane uses, and which organisation each folder is signed in to (CL-330)

- `crewhub lane account AGENT N` changes ONLY the claude account of a lead's or an operator's lane (`PUT /api/agents/AGENT/lane/account`). Who: the owner (also in the web, Settings > the agent's lane > Change account) and an agent
  that carries the operator flag, with its own key. Another team's key, the crewhub lead included, is refused (`not_your_team`). Every change is audited `lanes.account` (who, when, from which account number to which);
  asking for the account the lane already has changes and writes nothing. Nothing else about who may write a lane row changes.
- The lane's **permission mode** (`default` or `bypassPermissions`) is set by the owner's own signed-in session only, for any claude lane, in the web (Settings > the agent's lane > Change permission mode, with a confirm) or `PUT /api/agents/AGENT/lane/permission-mode` (`{"permissionMode": ..., "revision": <the lane's revision, optional>}`): an agent key, an operator agent and another admin get `owner_only`. Audited `lanes.permission_mode` (from, to); the same value writes nothing. It is used from the lane's NEXT start or restart; a running pane is never touched.
- A **role's** model and effort (a row of MODELS.md's roles table, a role profile) are set by a human admin's signed-in session only: `PUT /api/agent-profiles/ID/model` (`{"model": ..., "effort": ... or null for an opencode role, "revision": <the profile's revision from GET /api/agent-profiles>}`, CL-605). Every key is refused: an admin-scope key (the crewhub lead's) and a probe key get `forbidden` before the route is reached (the route is outside the admin key scope), every other agent key, an operator agent included, gets `not_your_team`; a changed profile gives `request_stale`. In the web: Settings > Agents > Roles, Change model. It changes ONLY the model and the effort of that profile: a role is what a NEW lead of that role is started with, and no running lane changes (a lane keeps its own model: `PUT /api/agents/AGENT/lane/model`). Audited `profiles.model` (from, to, the role and its program); the same values write nothing. MODELS.md shows it after the next `crewhub agents export --install`; until then `crewhub agents export --check` lists the difference.
- `crewhub accounts check` looks at each registered account folder on THIS machine with `claude auth status --json` (the tool's own status; `CLAUDE_CONFIG_DIR` set to the folder) and records, per account: the folder is
  there or not, signed in or not, and a 12-hex fingerprint of the organisation's id (the only identity kept: never the id, the organisation's name, a token or an e-mail; it reads no credential file). Who: whoever may READ
  the account inventory, a human admin or the crewhub lead with its admin-scope key (an ordinary operator agent may not: one sentence says so). Two accounts with the same fingerprint are printed and shown as the SAME
  organisation; a lane whose account is gone, whose folder is missing or that is signed out is FLAGGED (also in the web, on the lane's card). Nothing is repaired by editing a file. With the crewhub lead's key the other accounts' folders are not shown (a path of the host: a human admin sees them), so each such account is printed `NOT CHECKED`, counted, the answer is `partial` and the exit code is 1: a person runs the command as a human admin for them.

## Asking a person (CL-343)

`crewhub ticket ask REF --question "..." [--option ...] [--on PERSON]` posts a round of questions and the ticket waits on the person asked. Default: the ticket's creator when that is a person. On a ticket an **agent**
created there is no such default: pass **`--on <person>`** (the server says exactly that when it is missing). `--on` must be an enabled person.

`crewhub ticket grill-withdraw REF --round N` (CL-813) takes ONE round back: its questions not sent yet lose their buttons, an answer to them is
refused and they are never sent; one comment names the withdrawn questions and tells the asker. The other rounds stay open; when only answered
questions are left, their answers are sent at once. The ticket's wait stays unless no open question is left: then a wait on a person that a round
of this ticket put is cleared; a wait on an agent, or one somebody else put, stays. The one who asked (while still a member of the project or the ticket's assignee), the project lead, an operator or an
admin may do it. Replace a round by asking again and withdrawing the old one.

The answers of the rounds go out in ONE summary comment (the last answer sends it, or a withdraw that leaves only answered questions). Every agent that asked a round in it is told once by a delivery of its own (by its id, never a parsed mention; no comment standing is granted by it, and an asker that lost its standing, or a held ticket, gets none). After the summary the ticket waits on the asker of the OLDEST round in it WHEN the existing wait may move (a wait somebody else put, or a withdraw by a member who may not take it back, stays as it is); every asker is told, only that one can hold the wait. The summary copies the person's words and wakes nobody by an `@handle` in them.

## The crewhub lead: leads and projects

```sh
crewhub lead new shop-lead --kind codex --model gpt-6.1-sol --session main --cwd ~/Work/shop --message <id of the owner's line>
crewhub project assign-lead <project-slug> shop-lead
```

The owner's line to you is exactly `Create the lead shop-lead`; its message id goes in `--message`. Without a clear line the server answers `confirmation_required`; the owner then
confirms with the button once CL-240 exists. A lead is proven by its own key's last use: its own `crewhub me` reaches the API with its own key. These two need your
admin key (`admin-<you>.key`, made by the operator): missing means `no_key`. On a FRESH machine and stack `no_key` can also mean that nobody has made the first admin account in the web yet
(`GET /api/setup/status` says `needsSetup`; registering an admin key then answers `admin keys require an enabled human admin owner`): tell the owner, who makes it first.

**A role instead of a model (CL-605):** `crewhub lead new shop-lead --role domain-leads --session main --cwd ~/Work/shop --message <id>` takes the program, the model and the effort from the role `domain-leads` (MODELS.md's roles table, Settings > Agents > Roles). Every flag given on the line wins (`--kind`, `--model`, `--effort`), and the role fills every flag that was not given: `--role domain-leads --model X` starts X with the role's effort. The roles are read once with the crewhub lead's admin key (`GET /api/agent-profiles`): any other key, or an owner login, is refused in one sentence that says to pass `--model` instead. Refused too, before anything is asked or made, each sentence ending with that way out: an empty or badly shaped `--role`, an empty or blank `--kind`, `--model` or `--effort` (a given flag wins, so it must say something: the sentence names the flag), an unknown role (the sentence lists the roles), a role without the program `--kind` names, a role that starts no program, and a role with two programs and no `--kind`.

## Archiving a project (CL-542): the crewhub lead

```sh
crewhub project archive <project-slug> --message <id of the owner's line>
```

`archive` is a **delegated write**: the owner sends a chat line to you (any plain words naming what is wanted: the server reads nothing out of it) and then **CLICKS Confirm** on the card under that message
(every bound request waits for the click; the English line confirms nothing by itself). Without the click the server answers `confirmation_required`: tell the owner, wait, then run the same command again. It reads the
project's revision first and sends it (a lost race is read again once). The server refuses in one plain sentence each: the Inbox cannot be archived; the project has open tickets (not Done, not archived) ("Close or move its N open tickets
first"); its lead agent is running and leads no other live project ("Stop its lead first: it is running now and this is the only live project it leads": the probe saw the lead's lane running in the last minute); work is in flight (messages not delivered, a draft release). Restore is in Settings > Projects.
When your project's lead is running and leads other live projects, the owner's card says so before the click ("loop-lead is running and leads 2 other projects"). With the owner's own login the command sends you to the web (Settings > Projects > the project > Danger zone): the owner clicks there.

## The fixed answers

| word | what it means for you |
|---|---|
| `ok` | done and proven |
| `old_python` | Python older than 3.11: install a newer one |
| `no_herdr` | herdr or the session does not answer: check `--session`, `crewhub doctor --session S` |
| `no_program` | claude, codex or opencode is missing from PATH |
| `not_logged_in` | the program is not signed in: `claude auth login` / `codex login` / `opencode auth login` |
| `no_api` | the API does not answer: stack down, or `CREWHUB_SOCKET` / `CREWHUB_LOOPBACK_PORT` wrong |
| `no_key` | a key file is missing or not 0400 and yours; an admin command without its admin key; a revoked key (only the owner replaces it) |
| `folder_untrusted` | open the program once in the folder and accept the trust question; nothing was started |
| `name_taken` | that name already runs in the session: another name, or stop it |
| `in_use` | `agent remove` was refused; the detail says why (live key, running lane, leads or belongs to a live project, has history: switch it off instead) |
| `pane_busy` | the pane holds an agent, or the agent did not leave in 30 s, or (`agent stop`) its input box holds text that was never sent: nothing was typed; the sentence says which |
| `not_your_team` | not allowed: workers need a lead; lead agents need the crewhub lead's admin key; a new agent needs the owner's line; with the project roles on, the first key of an agent that leads a project needs the owner's click: give the owner the steps in the sentence |
| `start_unproven` | no `crewhub me` as itself in 60 s: it stays where it is; look at its pane and decide |
| `start_unconfirmed` | it answered, then asks a person for a confirmation (or herdr says it is blocked) instead of acting: answer it in its pane (CL-443) |

## What differs per system

| | Linux | macOS | Windows |
|---|---|---|---|
| key directory | `~/.config/crewhub-loops/secrets` | `~/.config/crewhub-loops/secrets` | as Linux inside WSL |
| API | Unix socket | `CREWHUB_LOOPBACK_PORT` | inside WSL |
| Python 3.11+ | usual | install it (system 3.9): `old_python` | inside WSL |
| herdr | native | native, programs from Homebrew or mise | WSL until herdr is proven natively |
