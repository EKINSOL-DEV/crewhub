# Permissions: the action catalogue and the roles preview (CL-847)

Step 2 of the permissions work (CL-845 step 1). **Nothing here changes what anyone may do.** Today's checks alone decide: the route
dependencies, the domain functions and the agent write boundary. This step writes down every write action, and shows the owner what each
person and agent would gain or lose before the standard roles go to every project at once (CL-845 decision 6). Nothing in the report
touches a request path: it is computed from the database when a human admin asks for it.

## What it adds

- **The catalogue** (`auth/permission_catalogue.py`): every write action on tickets, comments, projects and settings, named in the CL-845
  vocabulary, with a **ceiling** per caller kind (what today's guards let that kind do). One action never covers two ceilings: roads with
  different guards are different actions. The actions of round 2 (classification, lead delivery, policy publication, correction and the
  decisions) are listed as `planned` **placeholders**; they move to the Intake plugin's own declaration when plugins declare actions.
- **The road table**: each write route is declared by its exact method and template, with the actions it can perform. A write route that is
  not declared and not out of scope **stops the start**, so a new road names its action when it is added. The out-of-scope families
  (agent and host administration, the caller's own state, system roads, plugin routes) each carry a reason, and each pattern is checked at
  boot. A road that only people can reach may map only to actions that every agent kind is refused: the start checks that against the write
  boundary's own classification.
- **The proposed standard roles** (`auth/permission_roles.py`, ONE file): viewer, contributor, planner, reviewer, triager, lead agent and
  project admin. **They are proposed**: the report and this page say so, and nothing enforces them. A role never widens a credential: what a
  role gives is cut to the caller kind's ceiling, and a conditional right stays conditional.
- **The preview**: per project, per person and per agent, what they would gain or lose.

## Reading it

```
crewhub permissions catalogue     # every write action and each caller kind's ceiling
crewhub permissions preview       # gain and loss per project, person and agent
```

The same reads are `GET /api/permissions/catalogue` and `GET /api/permissions/preview`, for a **human admin** only: the report names people,
their roles and the standing of agents.

Today's side and the proposed side are worked out independently, one letter per project action. **Today** is the credential's ceiling,
narrowed by the live agent write boundary: in mode `on` an agent that is not a member of a project keeps only the conditional standings of a
ticket (assignee, wait, mention); in `log` and `off` it writes as a member. A person's, a lead's and a read-only credential's today is its
ceiling. **Proposed** is the role of that standing, cut to the same ceiling. An entry lists:

- `lost`: a plain yes today, no under the role. `maybeLost`: conditional today, no under the role.
- `gained`: no today, a plain yes under the role. `maybeGained`: no today, conditional under the role.
- `undetermined`: the boundary mode could not be read, so the difference cannot be told. It is never reported as a loss.

A conditional right (author only, own project, lead only) stays conditional on both sides. Every pair of project and person or agent stays in
the report, with its assigned roles and empty differences when nothing changes. The builder key, external readers and viewers, the
admin-scope key, probes and service credentials keep their ceiling (`credential ceiling`); routers are their own class.

## Caller kinds

`member` and `admin` are people (an admin is a human admin). `agent` is an ordinary writing agent; `router` a delivery agent; `lead` a
designated project lead agent or an operator agent. `builder` is the shared read-only builder key, `reader` an external reader or viewer key,
`admin_key` the admin-scope agent key, `service` the host, probe and other system credentials. A ceiling letter is **Y** allowed, **C**
conditional (a state, a standing or a flag decides), **O** the author only, **-** refused.

## The catalogue

This is a copy at CL-847; the live list is `crewhub permissions catalogue`.

| Action | member | admin | agent | router | lead | builder | reader | admin_key | service | Scope | Status | What |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ticket.create` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Create a ticket (any status but Done) |
| `ticket.create_done` | Y | Y | - | - | - | - | - | - | - | project | existing | Create a ticket already in Done (people only) |
| `ticket.create_override_rules` | Y | Y | - | - | - | - | - | - | - | project | existing | Override the project rules while creating a ticket (any person at creation; rides POST /api/tickets) |
| `ticket.quick_ask` | Y | Y | - | - | - | - | - | - | - | project | existing | Quick Ask: a Backlog question for the project lead (human-only route) |
| `ticket.subtask` | Y | Y | C | C | Y | - | - | - | - | project | existing | Create or reassign a subtask (rides POST /api/tickets (parent) and PATCH; an agent: the parent's assignee, the lead or an operator) |
| `ticket.move_plan` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Move between Backlog and Planned |
| `ticket.move_work` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Move into and out of In Progress and Review |
| `ticket.reorder` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Reorder inside a column (Done: a person) |
| `ticket.close` | Y | Y | - | - | - | - | - | - | - | project | existing | Move to Done (people only) |
| `ticket.reject` | Y | Y | - | - | - | - | - | - | - | project | existing | Reject (Done, resolution rejected, with a reason) |
| `ticket.reopen` | Y | Y | C | C | C | - | - | - | - | project | existing | Reopen Done work (an agent reopens ordinary Done, never a rejection) |
| `ticket.mark_ready` | Y | Y | - | - | C | - | - | - | - | project | existing | Mark Ready for Deploy (the designated lead; the operator flag alone is not enough. Generic PATCH can also set the Ready label) |
| `ticket.edit_text` | Y | Y | C | C | Y | - | - | - | - | project | existing | Edit title and description (an agent: creator, assignee, designated lead or operator) |
| `ticket.set_fields` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Change kind, priority and labels |
| `ticket.assign` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Assign, reassign or clear the assignee |
| `ticket.set_wait` | Y | Y | C | C | Y | - | - | - | - | project | existing | Set or change waiting-on (an agent asking a person: assignee, lead or operator) |
| `ticket.withdraw_wait` | Y | Y | C | C | Y | - | - | - | - | project | existing | Withdraw a wait (the person asked, an admin, the assignee, the lead, an operator or the original asker) |
| `ticket.park` | Y | Y | C | C | Y | - | - | - | - | project | existing | Park and unpark Planned or In Progress work (a person or a lead-role agent that is not the assignee) |
| `ticket.archive` | Y | Y | - | - | - | - | - | - | - | project | existing | Archive Done tickets, one or in bulk |
| `ticket.unarchive` | Y | Y | - | - | C | - | - | - | - | project | existing | Unarchive (a person or the project's lead, subject to release locks) |
| `ticket.link` | Y | Y | C | C | Y | - | - | - | - | project | existing | Add or remove links and blockers (a blocker write checks agent standing on both tickets) |
| `ticket.milestone` | Y | Y | C | C | Y | - | - | - | - | project | existing | Set or clear a ticket's milestone through the ticket |
| `ticket.checklist` | Y | Y | - | - | - | - | - | - | - | project | existing | Tick a checklist item (a person, on an unarchived ticket) |
| `ticket.override_rules` | - | Y | - | - | - | - | - | - | - | project | existing | Change the rule overrides of an existing ticket (a human admin (PUT /api/tickets/{ref}/rules)) |
| `attachment.delete` | O | Y | O | O | O | - | - | - | - | project | existing | Delete a bound attachment (the uploader or an admin, of a file the caller can see) |
| `comment.create` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Comment or reply |
| `comment.edit_own` | O | O | O | O | O | - | - | - | - | project | existing | Edit a live normal comment (the author) |
| `comment.delete` | O | Y | O | O | O | - | - | - | - | project | existing | Soft-delete a comment (the author or an admin) |
| `card.ask` | - | - | C | C | C | - | - | - | - | project | existing | Ask a Grill round or a progress question (a lead-role agent (progress needs the agent role lead); asking a person adds the ask checks) |
| `card.answer` | Y | Y | - | - | - | - | - | - | - | project | existing | Answer or send a Grill card (any enabled person, whoever the question addressed) |
| `project.configure` | - | Y | C | C | C | - | - | C | - | project | existing | Edit name, description, colour, icon, repositories and release target (an agent: a project_admin right; the admin key: a delegation) |
| `project.lead` | - | Y | - | - | - | - | - | C | - | project | existing | Designate or replace a project's lead (a human admin; the crewhub lead's admin key for the lead only (rides POST /api/projects and PATCH /api/projects/{slug})) |
| `project.members` | - | Y | - | - | - | - | - | C | - | project | existing | Add or remove an agent's project membership (a human admin; the admin key with a delegation) |
| `project.labels` | - | Y | C | C | C | - | - | C | - | project | existing | Define and delete labels (project or global) (an agent: a matching project_admin right; the admin key: a delegation) |
| `project.features` | - | Y | - | - | - | - | - | C | - | project | existing | Switch project features (the admin key needs an owner-confirmed, single-use delegation; releases and watchdog nudges stay human-only) |
| `project.rules` | - | Y | - | - | - | - | - | - | - | project | existing | Change the project rules (a human admin) |
| `project.automations` | - | Y | - | - | - | - | - | - | - | project | existing | Administer automations and scheduled tasks (create, change, delete, decide a proposal) (a human admin) |
| `automation.propose` | - | - | - | - | C | - | - | - | - | project | existing | Propose an automation or a scheduled task (only a lead of THIS project, with its own key (the domain says so)) |
| `project.links` | - | C | - | - | C | - | - | - | - | project | existing | Add, edit and remove project overview links (the owner's session or the project's own lead key) |
| `project.reports` | Y | Y | Y | Y | Y | - | - | - | - | project | existing | Write a report and comment on it |
| `project.reports_change` | O | Y | O | O | O | - | - | - | - | project | existing | Edit, delete, archive or restore a report or a report comment (the author or an admin) |
| `project.reports_bulk` | - | Y | - | - | - | - | - | - | - | project | existing | Archive reports in bulk and undo a batch (a human admin confirms the preview) |
| `milestone.admin` | Y | Y | C | C | C | - | - | C | - | project | existing | Create, change, move, archive and restore a milestone (any person; an agent: a project_admin right; the admin key: a delegation) |
| `milestone.delete` | Y | Y | - | - | - | - | - | - | - | project | existing | Delete a milestone (human-only route) |
| `milestone.handoff` | Y | Y | - | - | - | - | - | - | - | project | existing | Preview, hand off and withdraw a milestone handoff (human-only routes) |
| `milestone.members` | Y | Y | - | - | C | - | - | - | - | project | existing | Attach or detach tickets and create one inside a milestone (a person or the lead (require_human_or_lead)) |
| `release.draft` | Y | Y | - | - | - | - | - | - | - | project | existing | Draft, delete and request the publication of a release |
| `release.publish` | Y | Y | - | - | C | - | - | - | - | project | existing | Edit, publish and tag a release (a person, or the requested lead (require_human_or_lead)) |
| `deploy.manage` | Y | Y | - | - | - | - | - | - | - | project | existing | Start, cancel and force-release a deploy |
| `plugin.switch` | - | Y | - | - | - | - | - | - | - | installation | existing | Switch a plugin on or off for a project (a human admin, with a revision check and an audit row) |
| `project.create_archive` | - | Y | - | - | - | - | - | C | - | installation | existing | Create, archive and restore a project (a human admin or a verified delegation) |
| `settings.global_feature` | - | C | - | - | - | - | - | - | - | installation | existing | Switch a global feature (the owner only) |
| `settings.templates` | - | Y | - | - | - | - | - | - | - | installation | existing | Ticket templates and project types (a human admin) |
| `settings.users` | - | Y | - | - | - | - | - | - | - | installation | existing | Create and change people (a human admin) |
| `settings.assistant` | - | Y | - | - | - | - | - | - | - | installation | existing | Choose the assistant (a human admin) |
| `settings.project_order` | - | Y | - | - | - | - | - | - | - | installation | existing | Order the projects of the installation (a human admin) |
| `settings.instance_brand` | - | C | - | - | - | - | - | - | - | installation | existing | Name the installation (subtitle and colour) (the owner's own session) |
| `intake.submit` | Y | Y | - | - | - | - | - | - | - | project | planned | Submit an Intake request (decision 5: agents cannot submit at first) |
| `intake.classify` | - | Y | C | C | C | - | - | - | - | project | planned | Record or change a request's classification (the designated lead agent assesses; a human reviewer corrects) |
| `intake.lead_delivery` | - | - | - | - | - | - | - | - | Y | project | planned | Deliver a request to the designated lead for triage (a dedicated private triage delivery by a system job) |
| `intake.ask` | Y | Y | C | C | C | - | - | - | - | project | planned | Ask the requester a bounded clarification question (decision 2: the lead may ask on its own) |
| `intake.escalate` | - | - | C | C | C | - | - | - | - | project | planned | Escalate a request to a human (decision 2: the lead escalates on its own) |
| `intake.correct` | Y | Y | - | - | - | - | - | - | - | project | planned | Correct an assessment or a classification (a human with the sensitive-review grant where the class needs it) |
| `intake.admit` | Y | Y | - | - | - | - | - | - | - | project | planned | Admit a request to Backlog or Planned (decisions 2 and 3: humans confirm acceptance) |
| `intake.decline` | Y | Y | - | - | - | - | - | - | - | project | planned | Decline a request with a requester-safe reason (decision 2: humans confirm decline) |
| `intake.policy_publish` | - | Y | - | - | - | - | - | - | - | installation | planned | Publish guardrails and triage prompts (decision 8: human admins, with version history and owner notifications) |


## The proposed roles

- `viewer`: Reads ordinary project tickets; writes nothing.
- `contributor`: Creates Backlog work, edits permitted fields, comments, works through In Progress and Review. Holds: `attachment.delete`, `card.answer`, `comment.create`, `comment.delete`, `comment.edit_own`, `milestone.members`, `project.reports`, `project.reports_change`, `ticket.assign`, `ticket.checklist`, `ticket.create`, `ticket.create_override_rules`, `ticket.edit_text`, `ticket.link`, `ticket.milestone`, `ticket.move_work`, `ticket.park`, `ticket.set_fields`, `ticket.set_wait`, `ticket.subtask`, `ticket.withdraw_wait`.
- `planner`: Schedules, returns work to Backlog, reorders, organises milestones. Holds: `milestone.admin`, `ticket.move_plan`, `ticket.reorder`.
- `reviewer`: Closes, rejects, reopens and archives; marks Ready for Deploy; drafts and publishes releases. Holds: `deploy.manage`, `milestone.delete`, `milestone.handoff`, `release.draft`, `release.publish`, `ticket.archive`, `ticket.close`, `ticket.create_done`, `ticket.mark_ready`, `ticket.reject`, `ticket.reopen`, `ticket.unarchive`.
- `triager`: Quick Ask and the planned Intake decisions (ask, correct, admit, decline). Holds: `intake.admit`, `intake.ask`, `intake.correct`, `intake.decline`, `intake.submit`, `ticket.quick_ask`.
- `lead_agent`: A designated lead agent: asks cards, proposes automations, keeps the lead-only actions. Holds: `automation.propose`, `card.ask`, `intake.ask`, `intake.classify`, `intake.escalate`, `project.links`, `ticket.mark_ready`, `ticket.unarchive`.
- `project_admin`: Project configuration, labels, features, rules, automations, membership and lead. Holds: `project.automations`, `project.configure`, `project.features`, `project.labels`, `project.lead`, `project.members`, `project.reports_bulk`, `project.rules`, `ticket.override_rules`.

Mapping (proposed): a human admin holds every role; a person who is a member holds contributor, planner, reviewer and triager (no project
administration); a designated lead agent or an operator agent holds contributor, planner and lead agent; an agent that is a member of the
project holds contributor; a router holds contributor in every project; an agent that is not a member of the project, and not its lead, holds
viewer. An agent that holds a project-admin right for a project also holds project admin there.

## Out of scope here

Observing real writes next to the proposal (a shadow), enforcement, project grants, restricted identities and the Intake plugin itself are
later steps.
