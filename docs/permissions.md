# Permissions: the action catalogue and the logging-mode evaluation (CL-847)

Step 2 of the permissions work (CL-845 step 1). **Nothing here changes what anyone may do.** Today's checks alone decide: the route
dependencies, the domain functions and the agent write boundary. This step writes down every write action, runs the proposed
standard roles next to today's checks in logging mode, and shows the owner what each person and agent would gain or lose before
the standard roles go to every project at once (CL-845 decision 6).

## What it adds

- **The catalogue** (`auth/permission_catalogue.py`): every write action on tickets, comments, projects and settings, named in the
  CL-845 vocabulary, with a **ceiling** per caller kind (what today's checks let that kind do). The actions of round 2
  (classification, lead delivery, policy publication, correction and the decisions) are listed as `planned`: no route performs
  them yet. Each write route maps to the actions it can perform, or to a reason it is out of scope (agent and host administration,
  the caller's own settings, system roads, plugin routes). **A write route with neither stops the start**, like the write
  boundary's own check, so a new road names its action when it is added.
- **The proposed standard roles** (`auth/permission_roles.py`, ONE file): viewer, contributor, planner, reviewer, triager, lead
  agent and project admin. **They are proposed**: the report and this page say so, and nothing enforces them. A role never widens
  a credential: what a role gives is cut to the caller kind's ceiling.
- **The logging-mode evaluation** (`auth/permission_shadow.py`): after a write has finished, one observation (caller kind, project,
  road, the proposed decision, what today's checks did) is counted in the table `permission_shadow` of the write boundary's own small
  file, `write-boundary.db` (never the main database, no migration, safe to delete, rows older than 30 days are removed, at most
  20 000 rows). It adds no thread and no file: the write boundary's one worker takes it. The observation is a pure
  observation: it is queued with `put_nowait`, every error is swallowed, and it never touches a response. If the file cannot be
  written the observation is dropped and counted.
- **The report**: what each person and agent would gain or lose in each project, per project, per person and per agent.

## Reading it

```
crewhub permissions catalogue     # every write action and each caller kind's ceiling
crewhub permissions shadow        # the counters: proposed decision next to today's outcome   [--days N, 1 to 30]
crewhub permissions preview       # gain and loss per project, person and agent                [--days N]
```

The same reads are `GET /api/permissions/catalogue`, `/shadow` and `/preview`, for a human admin or an agent with the operator flag.

In the shadow counters, **`proposed deny` with today `ok`** is a write the standard roles would have stopped; **`proposed allow` with
today `refused`** one they would have let through. A **`partial`** decision means the road can do several actions and the request
body decides which; the observation does not read the body, so it is reported as undetermined, never guessed. A **`ceiling`**
decision is a caller kind whose route ceiling stays (builder, reader and viewer keys, the admin-scope key, the service credentials)
or an installation-level action (the owner, an admin or a delegation holds it, whatever role anyone has in a project).

In the preview, an entry names a person or agent and a project, and lists what it would **lose** (today a plain yes, the role
does not hold it), **maybe lose** (today conditional) and **gain**. `observedWrites` is how many writes the counters saw it make
there: a loss that is only theoretical can be told from one that would bite. Today's ceiling for an agent is the one of the
write boundary's mode `log`: an agent that is not a member of a project can write there today, and the standard role would stop it.
A write that creates a ticket names its project only in the request body, which is not read: it is counted with the project `-`.

## Caller kinds

`member` and `admin` are people (an admin is a human admin). `agent` is an ordinary writing agent; `lead` a designated project lead
agent or an operator agent. `builder` is the shared read-only builder key, `reader` an external reader or viewer key, `admin_key` the
admin-scope agent key, `service` the host, probe, router and other system credentials. A ceiling letter is **Y** allowed, **C**
conditional (a state, a standing or a flag decides), **O** the author only, **-** refused.

## The catalogue

This is a copy at CL-847; the live list is `crewhub permissions catalogue`.

| Action | member | admin | agent | lead | builder | reader | admin_key | service | Scope | Status | What |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `ticket.create` | Y | Y | Y | Y | - | - | - | - | project | existing | Create a ticket (any status but Done) |
| `ticket.create_done` | Y | Y | - | - | - | - | - | - | project | existing | Create a ticket already in Done (people only) |
| `ticket.quick_ask` | Y | Y | - | - | - | - | - | - | project | existing | Quick Ask: a Backlog question for the project lead (human-only route) |
| `ticket.subtask` | Y | Y | C | Y | - | - | - | - | project | existing | Create or reassign a subtask (rides POST /api/tickets (parent) and PATCH; an agent: the parent's assignee, the lead or an operator) |
| `ticket.move_plan` | Y | Y | Y | Y | - | - | - | - | project | existing | Move between Backlog and Planned, and back |
| `ticket.move_work` | Y | Y | Y | Y | - | - | - | - | project | existing | Move into and out of In Progress and Review |
| `ticket.reorder` | Y | Y | Y | Y | - | - | - | - | project | existing | Reorder inside a column (a Done reorder needs a person) |
| `ticket.close` | Y | Y | - | - | - | - | - | - | project | existing | Move to Done (people only) |
| `ticket.reject` | Y | Y | - | - | - | - | - | - | project | existing | Reject (Done, resolution rejected, with a reason) |
| `ticket.reopen` | Y | Y | C | C | - | - | - | - | project | existing | Reopen Done work (an agent reopens ordinary Done, never a rejection) |
| `ticket.mark_ready` | Y | Y | - | C | - | - | - | - | project | existing | Mark Ready for Deploy (the designated lead; the operator flag alone is not enough. Generic PATCH can also set the Ready label) |
| `ticket.edit_text` | Y | Y | C | Y | - | - | - | - | project | existing | Edit title and description (an agent: creator, assignee, designated lead or operator) |
| `ticket.set_fields` | Y | Y | Y | Y | - | - | - | - | project | existing | Change kind, priority and labels |
| `ticket.assign` | Y | Y | Y | Y | - | - | - | - | project | existing | Assign, reassign or clear the assignee |
| `ticket.set_wait` | Y | Y | C | Y | - | - | - | - | project | existing | Set or change waiting-on (an agent asking a person: assignee, lead or operator) |
| `ticket.withdraw_wait` | Y | Y | C | Y | - | - | - | - | project | existing | Withdraw a wait (the person asked, an admin, the assignee, the lead, an operator or the original asker) |
| `ticket.park` | Y | Y | C | Y | - | - | - | - | project | existing | Park and unpark Planned or In Progress work (a person or a lead-role agent that is not the assignee) |
| `ticket.archive` | Y | Y | - | - | - | - | - | - | project | existing | Archive Done tickets |
| `ticket.unarchive` | Y | Y | - | C | - | - | - | - | project | existing | Unarchive (the project's lead, subject to release locks) |
| `ticket.link` | Y | Y | C | Y | - | - | - | - | project | existing | Add or remove links, attachments and blockers (a blocker write checks agent standing on both tickets) |
| `ticket.milestone` | Y | Y | C | Y | - | - | - | - | project | existing | Attach to or detach from a milestone |
| `ticket.checklist` | Y | Y | - | - | - | - | - | - | project | existing | Tick a checklist item (a person, on an unarchived ticket) |
| `ticket.override_rules` | C | Y | - | - | - | - | - | - | project | existing | Override the project rules on one ticket (any person at creation, an admin afterwards) |
| `comment.create` | Y | Y | Y | Y | - | - | - | - | project | existing | Comment or reply |
| `comment.edit_own` | O | O | O | O | - | - | - | - | project | existing | Edit a live normal comment (the author only) |
| `comment.delete` | O | Y | O | O | - | - | - | - | project | existing | Soft-delete a comment (the author, or a human admin) |
| `card.ask` | - | - | C | Y | - | - | - | - | project | existing | Ask a Grill round or a progress question (a lead-role agent; asking a person adds the ask checks) |
| `card.answer` | Y | Y | - | - | - | - | - | - | project | existing | Answer or send a Grill card (any enabled person, whoever the question addressed) |
| `project.configure` | - | Y | C | C | - | - | C | - | project | existing | Edit name, description, colour, icon, repositories and release target (a project-scoped project_admin right for an agent; delegation for the admin key) |
| `project.labels` | - | Y | C | C | - | - | C | - | project | existing | Define and delete labels (project or global) (a matching agent administration right or a verified delegation) |
| `project.features` | - | Y | - | - | - | - | C | - | project | existing | Switch project features (the admin key needs an owner-confirmed, single-use delegation; releases and watchdog nudges stay human-only) |
| `project.rules` | - | Y | - | - | - | - | - | - | project | existing | Change the project rules (a human admin) |
| `project.automations` | - | Y | - | - | - | - | - | - | project | existing | Administer automations and scheduled tasks (a human admin; a lead may only propose) |
| `project.links` | - | Y | C | C | - | - | - | - | project | existing | Add, edit and remove project overview links (the owner or the project's own lead key) |
| `project.reports` | Y | Y | Y | Y | - | - | - | - | project | existing | Write, archive and comment on reports |
| `milestone.manage` | Y | Y | C | C | - | - | - | - | project | existing | Create, move, archive and hand off milestones (people, project leads and milestone-owner leads) |
| `release.manage` | Y | Y | C | C | - | - | - | - | project | existing | Create, publish and tag a release (a person drafts; the requested lead or a forcing admin publishes) |
| `deploy.manage` | Y | Y | - | - | - | - | - | - | project | existing | Start, cancel and force-release a deploy (human-only routes) |
| `plugin.switch` | - | Y | - | - | - | - | - | - | installation | existing | Switch a plugin on or off for a project (a human admin, with a revision check and an audit row) |
| `project.create_archive` | - | Y | - | - | - | - | C | - | installation | existing | Create, archive and restore a project (a human admin or a verified delegation) |
| `settings.global_feature` | - | C | - | - | - | - | - | - | installation | existing | Switch a global feature (the owner only) |
| `settings.templates` | Y | Y | - | - | - | - | - | - | installation | existing | Ticket templates and project types (person-only routes; see docs/route-access.txt for the narrower ones) |
| `settings.users` | C | Y | - | - | - | - | - | - | installation | existing | Create and change people (person-only routes) |
| `intake.submit` | Y | Y | - | - | - | - | - | - | project | planned | Submit an Intake request (decision 5: agents cannot submit at first) |
| `intake.classify` | - | Y | C | C | - | - | - | - | project | planned | Record or change a request's classification (the designated lead agent assesses; a human reviewer corrects) |
| `intake.lead_delivery` | - | - | - | - | - | - | - | Y | project | planned | Deliver a request to the designated lead for triage (a dedicated private triage delivery by a system job) |
| `intake.ask` | Y | Y | C | C | - | - | - | - | project | planned | Ask the requester a bounded clarification question (decision 2: the lead may ask on its own) |
| `intake.escalate` | - | - | C | C | - | - | - | - | project | planned | Escalate a request to a human (decision 2: the lead escalates on its own) |
| `intake.correct` | Y | Y | - | - | - | - | - | - | project | planned | Correct an assessment or a classification (a human with the sensitive-review grant where the class needs it) |
| `intake.admit` | Y | Y | - | - | - | - | - | - | project | planned | Admit a request to Backlog or Planned (decisions 2 and 3: humans confirm acceptance) |
| `intake.decline` | Y | Y | - | - | - | - | - | - | project | planned | Decline a request with a requester-safe reason (decision 2: humans confirm decline) |
| `intake.policy_publish` | - | Y | - | - | - | - | - | - | installation | planned | Publish guardrails and triage prompts (decision 8: human admins, with version history and owner notifications) |


## The proposed roles

- `viewer`: Reads ordinary project tickets; writes nothing.
- `contributor`: Creates Backlog work, edits permitted fields, comments, works through In Progress and Review. Holds: `card.answer`, `comment.create`, `comment.delete`, `comment.edit_own`, `project.reports`, `ticket.assign`, `ticket.checklist`, `ticket.create`, `ticket.edit_text`, `ticket.link`, `ticket.milestone`, `ticket.move_work`, `ticket.park`, `ticket.set_fields`, `ticket.set_wait`, `ticket.subtask`, `ticket.withdraw_wait`
- `planner`: Schedules, returns work to Backlog, reorders, organises milestones. Holds: `milestone.manage`, `ticket.move_plan`, `ticket.reorder`
- `reviewer`: Closes, rejects, reopens and archives; marks Ready for Deploy. Holds: `deploy.manage`, `release.manage`, `ticket.archive`, `ticket.close`, `ticket.create_done`, `ticket.mark_ready`, `ticket.reject`, `ticket.reopen`, `ticket.unarchive`
- `triager`: Quick Ask and the planned Intake decisions (ask, correct, admit, decline). Holds: `intake.admit`, `intake.ask`, `intake.correct`, `intake.decline`, `intake.submit`, `ticket.override_rules`, `ticket.quick_ask`
- `lead_agent`: A designated lead agent: asks cards, unarchives, takes the lead-only actions. Holds: `card.ask`, `intake.ask`, `intake.classify`, `intake.escalate`, `project.links`, `ticket.mark_ready`, `ticket.unarchive`
- `project_admin`: Project configuration, labels, features, rules and automations. Holds: `project.automations`, `project.configure`, `project.features`, `project.labels`, `project.rules`

Mapping (proposed): a human admin holds every role; a person who is a member holds contributor, planner, reviewer and triager (no
project administration); a designated lead agent or an operator agent holds contributor, planner and lead agent; an agent that is a
member of the project holds contributor; an agent that is not a member of the project, and not its lead, holds viewer.

## Out of scope here

Enforcement, project grants, restricted identities and the Intake plugin itself are later steps. The shadow counters are a diagnostic,
not an audit trail: they carry no content and no ticket reference.
