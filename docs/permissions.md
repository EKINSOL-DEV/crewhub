# Permission catalogue, standard roles and owner preview

The catalogue lists write actions and the upper bound on access for each kind of caller.
The comparison below is advisory. While the project roles are off or on Log, the roles refuse nothing:
route dependencies, domain checks and the agent write boundary decide access. While the roles are on,
they decide too (see "When the roles are on"). The parity tests identify which catalogue entries match
the actual guards.

A new, empty installation starts with the project roles on. An installation that already existed keeps
what it had: an update never turns them on or off.

## What it adds

- **The catalogue** (`auth/permission_catalogue.py`): every write action on tickets, comments, projects, settings and Intake, named in the CL-845
  vocabulary, with a **ceiling** per caller kind (what today's guards let that kind do). Roads with different guards are different actions.
  The actions of Intake have no older guard. Nearly all have the status `by_roles`, and they work only while the project roles are on. A role decides
  about sending a request, replying, classifying, lead delivery, asking the requester, internal notes, escalating, changing the classes,
  sensitive review, accepting and declining. Erasing, and choosing what a requester sees, are for a project admin or a human admin.
  Publishing guardrails and prompts is for a human admin only. Only `intake.read_own`, `intake.answer` and `intake.policy_edit` are still
  `planned`: no write route performs them. Reading your own requests already asks the first, and previewing a prompt the last. An answer to a
  question goes through `intake.reply`.
- **The road table**: each write route is declared by its exact method and template, with the actions it can perform. Read-only POSTs (a
  validator, a preview) and the core routes that are no ticket, comment, project or settings action (`identity_and_host`, `own_state`,
  `system_role`) are also exact method and template pairs, each with its reason. Only the routes the PLUGIN LOADER registers are an
  open-ended family: a core route under `/api/plugins/` (a plugin's secrets) is declared like any other. A core write route that is in none of these **stops the start**, so a new road names its action (or its reason) when it
  is added. A road that only people can reach may map only to actions that every agent kind is refused: the start checks that against the
  write boundary's own classification.
- **The standard roles** (`auth/permission_roles.py`, ONE file): viewer, contributor, planner, reviewer, lead agent, kept
  agent work and project admin, and four explicit-only roles that no account has by itself: intake, triager and sensitive reviewer are given by hand,
  and the lead gets lead triage while Intake is on.
  They decide only while the project roles are on. A role never widens a credential: what a role gives is cut to the caller
  kind's ceiling.
- Human admins can read the catalogue, routes and standard roles with `GET /api/permissions/catalogue`.
- The installation owner can compare project permissions with `POST /api/permissions/preview`.

## Owner preview (CL-853)

From the owner's own same-origin browser session, send `{}` to `POST /api/permissions/preview`
for the first page. The endpoint requires an enabled, unrestricted owner with admin access.
It checks ownership again in the same read as the project data. The POST requires the usual
Origin check. CrewHub stores no report and returns `Cache-Control: no-store`. Between two pages
the server keeps the newest comparison in memory. It uses that again only while every fact is
the same. This operation cannot grant roles, edit policy or activate enforcement.

Removing an agent ends its roles in every project, so a new agent with that name starts without
them. When that cannot be written the agent is still removed, and its name stays taken.
An account that nobody can use, such as a removed agent, is left out of the comparison. An
account with both a user and an agent record, or with the record of the other kind, makes the
comparison unavailable until it is repaired.

A stored role alone allows nothing. `domain/held_roles.py` is the only place that says which roles
an account may use: the account must be active, and its membership, its place as the lead or its
own standing must still carry the role. At any doubt it answers with no roles.

Another lead or a changed membership writes the project roles in the same transaction. When the
roles of a new lead or member cannot be written, the change does not go through; a lead that must
go at once is disabled. Ending a membership always goes through. A role that an admin gave by hand
stays while the agent is a member or the lead of the project, or an operator or a router.

The same goes for every other change of what an account is: a new agent or person, an operator, the
installation lead, a right to administer a project, and an admin role that is given or taken. After a
fault while access was taken away, an account can be left without roles it should still have: give it
the membership, the lead or the admin role again.

Once the project roles are on, being the lead of a project gives rights. The installation lead may
then choose a lead only with the owner's click. crewhub names it apart when the new lead is itself,
or an agent that it made, gave a key or asked crewhub to start; a renamed agent counts as one agent
under all its names. An agent that the installation lead started by hand in a terminal, crewhub does
not see. Nor one whose start somebody else had already asked for: crewhub then keeps that first
request and notes nothing new. So this stops a mistake, not intent (`domain/lead_by_key.py`).

Once the project roles are on, an agent without a role in a project can still work on one thing there
when somebody asked it to, or when that thing is its own (`domain/ties.py` is the whole list):

- a ticket that somebody else assigned to it: work on that ticket while it is open;
- a ticket that waits for it, or on which somebody else named it: comment there while it is open;
- a release that asks for it as its lead: finish and publish that release, while it is a draft;
- its own comment, report, comment on a report, and file: change or delete it;
- a milestone that somebody else made it the owner of: put tickets in it, while it is open.

This gives no role and no membership, never more than that kind of account may do, and it ends by
itself. What an agent gave itself does not count. A name in a quote, in a copied text or in the
comment of an automation names nobody.

A ticket that an automation assigned counts too, when a person switched that automation on, no agent
changed it since, and somebody else than the agent set it off (`domain/first_cause.py`). It goes on
counting when the person who switched the automation on has left the project; an admin who does not
want that switches the automation off.

Only somebody who can work in the project lets an agent in: a member, its lead, an operator, or a
person with a working role there who is not restricted. They could when they asked it, and they still
can (`domain/stood_then.py`). So an agent that is only there because somebody asked it lets no other
agent in, and neither does a requester. It can still assign its ticket to such an agent. That agent
then cannot work on the ticket, and crewhub warns nobody. What crewhub cannot tell any more counts as a no.

Something that crewhub does by itself never gives access; only what a person or agent of the project
does itself. For each field, who counts is whoever did this, at that moment:

- assigning, and waiting on: who chose the agent there, or who made the ticket with it, also for a
  subticket;
- a comment: who wrote it, when it was last changed;
- the description: who put the name in it, or who made the ticket when it was there from the start;
- a milestone: who chose the agent as its owner, or who handed the milestone over to it;
- a release: who chose the agent as its lead, or made the release with it, or a person who asks for
  the publishing;
- a card: the person who answers it, and only for the agent that asked. What stands on a card names
  nobody;
- an automation that assigns: the person who switched it on, and whoever set it off.

Removed is removed. Whatever somebody gave an agent before it was taken out of the project is over:
an assigned ticket, a name, a wait, a milestone and a release. What it is asked after that counts
again. A lead that is replaced is out of the project too, unless it is a member or an operator
besides. An operator that is one no more was taken out of no project: what it was asked by name
stays. Its own comment, report or file stays its own. Choosing the same agent again changes nothing,
so it does not count as asking again: take the agent off the ticket first, and then assign it again.

An agent that asked something on a card gets the wait back once a person answered. It may then
comment on that ticket, for as long as the ticket waits for it. Not when it was taken out of the
project after it asked and nobody asked it anything since: the answer is no new question. Then the
ticket waits on nobody, crewhub writes one line about it on the ticket, once each time an agent
leaves, and the project's lead hears of it, or the human admins of the project when that lead hears
nothing. When somebody takes the ticket away from the agent after that, it is over. A name in a
description that was changed before crewhub kept its earlier texts names nobody: it can no longer be
told who wrote it.

### Giving a role and taking it away

A human admin does this in their own browser session. A key, a terminal login and an agent are
refused.

- `GET /api/projects/{slug}/access/roles` shows every account with its roles, where each role comes
  from, which roles it may still be given, and the newest changes with who, when and for whom.
- `POST /api/projects/{slug}/access/{principal_id}/roles/preview` with `change` (`give` or `take`) and
  `role` shows what the account can do now and after, and what it loses. Nothing is written.
- The same path without `/preview`, with the `hash` of the preview, makes the change. When something
  changed since, giving answers `stale` and changes nothing. Taking goes on, as long as the role is
  still there.

The rules:

- A project without a first version of its roles gives nothing.
- Only a person can be given Project admin. Only a person or an admin can be given Triager or
  Sensitive reviewer. A restricted person can only be given Intake, and an agent never gets it.
- Project admin does not make a person an admin. It gives them milestones, reading requests, erasing the
  text or a file of a request, and choosing what a requester sees after acceptance. The other settings of
  the project, its labels, its members and its lead stay with admins, whatever the role contains.
- The lead's triage role is never given by hand. The lead has it while Intake is on, the agent is
  switched on and the project is not archived. When it could not be given, `leadTriageMissing` in
  the overview says so and what to do.
- A role that was given by hand can be taken away here, and so can a role that a person has from their
  account (Contributor, Planner, Reviewer). That counts for this project only. It stays away until
  somebody gives it again. A new project gives the person the standard roles again. One exception: when
  the owner gives a first version to a project from an older crewhub, a person who lost a role by hand
  in any project gets no role there. The preview of that shows it.
- Planner contains everything that Contributor gives, by the standard. Whoever keeps Planner loses
  nothing when only Contributor is taken away.
- Taking a role away leaves open work where it is: a ticket that is assigned to the person or waits for
  them stays so, and crewhub tells nobody.
- Taking the last of Contributor and Planner from a person also shuts out agents from outside the
  project: they can no longer do what that person asked them to do here. While the write boundary for
  agents is on, that counts at once, also with the roles off or on Log. Somebody else in the project
  must ask them again. An admin can undo that by giving one of the two back: what that person asked
  before counts again at once. What they asked in between, they must ask again.
  This goes by the name of the role, also when the project changed what it contains. The preview says it in `agentsAsked`: `shut_out`, `let_in`, or `null` when
  nothing changes for them.
- A role that an agent has from its place (a member, the lead) ends when that changes. Project admin of
  an agent ends when its project admin right is taken away.
- Making a ticket is one right. Whoever has it may give the new ticket an assignee, links and a person
  it waits on, also when their roles do not allow those three on a ticket that is already there.
- A role that somebody took away from a person stays away, also after that person was an admin for a
  while. Only somebody gives it back.
- An admin may give themselves a role. The preview and the history say so.
- Only the owner can take a role of the owner away.
- Every refusal carries a sentence and `detail.reason`.

### The first roles of every project

This part is for an installation that exists already and has no roles yet. The owner gives all
projects their first roles at once, in their own browser session, under Settings, Features. It happens
once and never by itself.

There is one exception: the very first start of an empty database. There is nobody yet who can gain or
lose anything, so crewhub itself turns the roles on there, before it makes the first person, agent and
project. Each project then gets its first roles when it is made. The audit log says that `system` did
it. When crewhub is not sure that the database is empty, the roles stay off and the log of the server
says why.

What only people can say stands in `domain/filling_open.py`, one sentence each. While a sentence is
left, the page shows it, there is no button, and crewhub refuses it.

- First read the comparison to the end. Above it stands everything that is in the way, and who gets
  which role in which project. Only when nothing is in the way, the button appears.
- Nobody may gain or lose anything. If an account would, nothing is written for any project. While the
  write boundary for agents is not on, what an agent from outside may do in a project counts as a loss,
  so turn it on first.
- Intake must be off in every project that is not archived.
- You give a reason. It goes into the history of every project. Every admin can read it there, and it
  cannot be changed later.
- crewhub first makes a copy of its database and checks it. Without a good copy nothing is written. It
  is called `before-roles-<time>.db` (UTC) and lies in the folder `backup`, beside the database.
  crewhub never removes it. It does not answer while it copies.
- The roles are not on after this step. What anybody may do stays the same until the owner turns them on.
  From the filling on, every new project, member and lead gets its roles by itself.
- The comparison looks at the rights of crewhub itself, not at the pages of a plugin. The example plugin
  Hello is such a case: anybody who can log in may change its greeting now. Once the roles are on that
  asks the right to change the project (`project.configure`), and among people only an admin has it.
- It cannot be undone as a whole. An admin can give roles by hand, and take away a role that was given by hand or that a person has from their account.

**Before you do it: afterwards there is no simple way back to an older version.** An older version may
refuse the database. When it does start, it does not know the roles: a project that is made there has
none, and changes of a lead or a member do not reach them. With the copy from before this step the
roles are gone, and so is everything that was done since. So first use the new version for a while. The
files that people uploaded are not in the copy: copy that folder yourself right before this step.

The API: `POST /api/access/first-filling` with a `reason` (at most 200 characters) and the `version` of
the comparison. It answers with the `operationId` and the `copyName`. `stale` when something changed:
read the comparison again. Nothing is written then, and no copy stays.

### A project without a first version of its roles

A version of before the project roles makes a project without any role. That happens only when an
installation that has its roles is put back to such a version for a while. Nothing adds the roles
later, so with the roles on nobody but an admin could work in that project.

The comparison names such projects apart (`withoutFirstVersion`) and still shows the rest. The roles
cannot be turned on while there is one. The owner repairs it, one project at a time, in their own
browser session:

- `POST /api/projects/{slug}/access/first-version/preview` shows who gets which role, that the project
  comes from an older version, and per left out account what it may not do and how an admin gives the
  role back. Nothing is written.
- The same path without `/preview`, with a `reason` and the `hash` of the preview, writes the first
  version. When something changed since, it answers `stale` and writes nothing.

The accounts get the same roles as in the first filling, and it refuses in the same way when anybody
would lose something. Two groups are left out, because a person decided about them: somebody who was
ever restricted, and somebody whose role was taken away by hand in any project. Only the roles that
an admin can give by hand are left out this way.

### When the roles are on

While the state is not `active`, the roles do not decide what an account itself may do. The answers
say so with `inForce: false`. One thing already counts then, while the write boundary for agents is
on: only somebody with a working role lets an agent from outside in (see "Giving a role and taking it
away"). When crewhub cannot read whether the roles are on, it says `inForce: null`: not on
and not off. Then it refuses what the roles decide, except to an admin in their own browser session;
a lead can still take somebody out of its own project.

When the lead of a project comments on a ticket that nobody works on, the ticket becomes the lead's,
and when its agent, the lead or an operator asks a person something in a comment, it waits for that
person: both also when the project took the rights for that out of the roles. An automation does what
the admin of crewhub who saved it set up, and does not ask the rights of whoever sets it off.

A plugin of crewhub itself writes in the name of the person who clicked, and that person's roles
decide; what crewhub does by itself stands in the name of crewhub, and no plugin can write a comment
in that name.

### Putting the roles on Log, and turning them on

This is for an installation where the roles are off: an older one, or one where the owner turned them
off. A new installation starts with them on, without Log: there is nothing to count yet. When you turn
them off there and want them on again, this road counts for it too: put them on Log, turn the agent
write boundary on, and wait for a whole day on Log or give a reason not to wait.

`POST /api/project-access/enforcing` takes `{"to": "log" | "on", "revision": n}`. Only the owner can
do it, in their own browser session, and nobody can ask for it with a request that waits for a click.
`revision` is the one that `GET /api/access/state?missing=true` shows; when the switch was changed since, the
answer is `version_conflict`. It answers the position and the new revision.

Log judges and writes down what the roles would refuse, and refuses nothing. It asks that crewhub can
read where the switch stands, that the roles were filled in, that every project has a first version
of its roles, and that the roles can be read. On asks all that, and that the roles stand on Log now,
that the write boundary for agents is on by its own setting, that a plugin that does not come with
crewhub is on in no project (an archived one counts too, and so does a plugin that is on but not loaded), that one
whole day was counted on Log, and that the write journal has one good day: with no uncovered write
on it, since the day counted on Log or today, no action
that crewhub does not know, and a journal that watches now and has watched today without a gap since
midnight.

The owner can choose not to wait for a whole day. Then the request also has `"withoutWholeDay":
true` and a `reason` of one line; one without the other is refused, and so is `withoutWholeDay` with
`log`. Only the whole day on Log and the good day of the write journal are then not asked. All the
rest stays, and the write journal is asked about the time since the click on Log: no uncovered write
(from the whole day of that click, also in what is still in memory), no action that crewhub does not
know, a journal that watches now, and no part of that time that nobody watched. One hole is let
through: a clean stop of another version of crewhub and the start of this one within ten minutes,
when the sum of the watched tables that the stop kept is still right just before that start
migrates. After a hard stop, a jump of the clock, a longer absence, a change while crewhub was
stopped or a command that was cut off the answer is no, because the numbers can be gone; turning the
roles off and putting them on Log again starts a new count. The audit line of the switch then says
`withoutWholeDay` and the `reason`. In `GET /api/access/state?missing=true`, `withoutDay` has the
`missing` list for this choice, and in `watchedSince` from when the write journal watched without a
gap.

While the roles are on, a plugin that does not come with crewhub cannot be switched on. That is so from
the start on a new installation. To use such a plugin, the owner turns the roles off first, and they
cannot go on again while it is on. Switching a plugin off always works.

From On the owner can also go back to Log, on the same page; that asks only what Log asks, and the
write boundary for agents then counts again as its own setting stands.

What only people can say (something was reviewed, tried or chosen) stands in
`domain/roles_open.py`, one sentence each. A line that is left refuses On, and some lines refuse Log
too. While something is missing the answer is `conflict` with the reason `roles_not_ready`; it names
everything that is missing and nothing is written. `GET /api/access/state?missing=true` shows the same
list in `missing`, with in `holds` whether a line holds back Log (and so On too) or only On, and in
`people` whether only people can say that it is done. Both
refuse while an identity migration runs. Asking for what stands there already changes nothing.

### Turning the roles off

`POST /api/project-access/enforcing/off` turns the project roles off, from `on` and from `log`. There
is nothing to fill in. Only the owner can do it, in their own browser session, and nobody can ask for
it with a request that waits for a click. It answers `{"position": "off"}`, also when they were off
already. `GET /api/access/state` says in `position` where the switch stands: `off`, `log`, `on`, or
`null` when crewhub cannot read it. `state` is `null` when only that cannot be read, so the page can
always say whether they are off.

It is the way out, so it checks nothing about the projects, the roles or the rules, and it works when
crewhub cannot read whether the roles are on. After it the write boundary for agents counts again as
its own setting stands. When that setting says `off` or `log`, agents are no longer refused by it.
On a new installation that setting says `log`. So after Off agents are refused nothing by it, unless
somebody changed the setting.

Turning them on again takes a few steps: put them on Log, turn the agent write boundary on, and then
give a reason not to wait for a whole day on Log. Waiting works too, but a day counts only when agents
asked crewhub at least 150 times.

It needs four things: the owner can log in, the table `meta` can be read, the table with the settings
can be written, and so can the audit log. When the settings cannot be written it answers `unavailable` and nothing has changed.
Then whoever runs the server has to repair the database first.

- The owner's account is off: whoever runs the server runs `crewhub-users enable <owner>`, the owner
  logs in again and turns the roles off.
- `CHL_OWNER_USER_ID` names somebody else: put the right name back and restart. `crewhub-users` does
  not help there.
- Nobody is the owner. This can happen when the first account did not come from the page that sets up
  crewhub, but from `users.yaml` or `crewhub-users create`. An admin can then work, but nobody can turn
  the roles off, make an agent or add one to a project. The log says at every start: "this install has
  no owner". Whoever runs the server names one:
  - with the service: stop it, run `crewhub service owner <id>` and start it again ([how](service.md));
  - with Docker, or another server: set `CHL_OWNER_USER_ID` to the id of an enabled admin and restart.
  - Is there no admin yet? First run `crewhub-users set-role <id> admin`.

### What a role contains, and who may change a status

A human admin decides this per project, in their own browser session. It hangs on being an admin of
the installation, never on a role in the project, so nobody can shut themselves out.

The right to press the button Ready to put live is locked: the roles that have it keep it, and no
other role can get it. The label `awaiting-deploy`, which the button sets, does not ask that right,
also not while the roles are on. Whoever may change the labels of a ticket can set it or take it off,
and whoever may make a ticket can give it the label from the start.

- `GET /api/projects/{slug}/access/contents` shows what every role contains here, what every status
  change needs, what is locked, and what is stored but unknown to this version. Its
  `contentsRevision` goes along with the two calls below.
- `POST /api/projects/{slug}/access/contents/preview` shows per account what it gains and loses, and
  what nobody can do any more. `roles` gives a role its new actions, or `null` for the standard.
  `rules` is the whole list of status rules: a change and the action it needs, or `none` for nobody.
  `{}` is the standard. Nothing is written. When somebody changed the contents or the rules after
  `contentsRevision`, it is refused, and so is a save: these lists are whole, so an older one would
  undo the change of somebody else.
- `POST /api/projects/{slug}/access/contents` saves it, with the `hash` of the preview and a `reason`.
  When something is left that nobody can do, it also asks `acceptNobody`.

The rules:

- Contributor, Planner, Reviewer, Project admin, Lead agent and the work that agents keep can be
  changed. The other roles cannot.
- What a kind of account may never do stays closed, whatever a role or a rule says. Closing a ticket
  stays with people. A status rule comes on top of that limit, never in its place.
- A status rule says which action a change of status asks for, in place of the standard one. So it
  can also open a move for somebody whose roles do not allow it now, within the limit above. `none`
  closes the move for everybody.
- An action that no holder of the role could use is refused.
- Back to the standard always works, also in an archived project. It can give people back what was
  taken away. When the accounts cannot be compared, the preview says so in `warning`.
- Contents that cannot be read give nobody a role. What this version does not know never counts.
- A role with contents of its own does not get an action that a later version adds to the standard.
- Going back to one older version of a role is not built.

### What else a right does

Some rights do more than their name says, because one step does several things at once. Only the right
of that step is asked. Whoever takes a right out of a role should look here for the other way.

- **Hand over a milestone** (`milestone.handoff`) also assigns its tickets that nobody has, moves them
  to Planned, releases them when they are held, starts the milestone, and makes whoever gets it its owner when it
  has none. Reviewer has it by the
  standard. So somebody who has only Reviewer cannot assign a ticket or release a held one directly,
  but can do both by handing over a milestone.
- **Make a ticket** (`ticket.create`) also gives the new ticket its kind, its priority, labels, an
  assignee, links and a person it waits on.
- **Choose the tickets of a milestone** (`milestone.members`) also makes a new ticket in that milestone,
  and puts a ticket in it or takes it out, without `ticket.milestone`.
- **Prepare a release** (`release.draft`) also makes the ticket of that release and archives the tickets
  in it. Changing the release (`release.edit`) archives and restores the tickets that go in and out, and
  deleting it (`release.delete`) restores them.
- **Change what a ticket waits on** (`ticket.set_wait`) also empties it, without `ticket.withdraw_wait`; a person can do that also when it waits on somebody else. The history of the ticket shows who did it.
- **Report progress** (`ticket.progress`): an agent that reports a question puts a question card on the
  ticket, and the ticket then waits on that person.
- **The lead agent takes a ticket that nobody has** when it moves it, comments on it or lets it wait on
  somebody. That asks only the right for what it did.
- **Assign a ticket** (`ticket.assign`) also ends its parking when it goes to whoever parked it.
- **Change the labels of a ticket** also sets the label `awaiting-deploy` (see above).

A person without the right to work here can still be chosen: crewhub does not warn when a ticket is
assigned to somebody with only Viewer or only Reviewer, waits on them, or carries a card for them. While
the roles are on they can then do only what their roles allow. Give them a role, or choose somebody else.

### How a change of status is asked

Somebody who moves a ticket is asked for one right: the standard one of that move, or the one that a
rule of the project names in its place. Never both. Making a ticket directly in a status asks the
same as the move there from Backlog, beside the right to make a ticket. Making one in Done and
accepting a request into Planned have a right of their own; beside it only a rule of the project is
asked. A request can always be accepted into Backlog. A rejection has no rule. When a rule refuses,
the answer says that it is a rule of this project. An agent without that right can still move a
ticket that somebody assigned to it, when working on that ticket gives it the right that is asked.

What crewhub does itself because of something else goes on: a finished deploy, a published release,
a milestone that is handed off or taken back. An answer to a question that somebody else
asked on a ticket in Review brings it back to In progress. The comparison names what still happens
despite the rule (`stillHappens`).

Whoever puts a ticket in Review on themselves and then answers moves it to In progress only when
they may make that move themselves; if not, their answer is kept and the ticket stays in Review. The
right that is asked is the one for Review to In progress: the ordinary one, or the one a rule names
in its place. The page says so when the answer was only kept. It then waits on the agent or person
that had asked them something in the meantime, and that one hears it. When that one is gone or no
longer works in the project, or nobody had asked, it waits on the lead; when the lead is off, the
human admins of the project hear it. A card that is still open keeps its question: whatever is said
beside it, the ticket goes on waiting for the answer to the card. A question from one's own agent
counts as a question of somebody else. A question that comes while the ticket already waits for them
by their own hand does not change that wait: their answer to it asks the same. When the roles or the
rules cannot be read, nothing of the comment is saved and the refusal says so (`roles_unreadable`).

An action the owner confirmed keeps its own road, and roles do not decide about it. Two things can
carry one: the installation lead's admin key (`domain/delegations.py`) and the owner's own terminal
login (`domain/owner_requests.py`), which acts as the owner. Each road checks for itself that the
action runs once, with the content that was asked, and that the right to do it is still there.

Every response has `catalogueCeilingsOnly: true` and `verified: false`. The comparison
shows upper bounds on access. While the roles are off or on Log, the existing guards decide each
actual request. While the roles are on, the roles decide too, beside those guards.
`agentWriteBoundary` gives the effective mode (`off`, `log` or `on`) and
`agentWriteBoundaryRevision` gives the setting's revision (zero before the first save).
When the mode is `on`, the write boundary also checks the agent's standing in the project
or on the specific ticket. Until the roles are active the comparison counts with that for an agent
from outside a project (no member, not its lead and no operator). What the write boundary refuses it
already is no loss of the roles. What it lets through only where somebody let the agent in, such as
an assigned ticket, shows as `conditional` before and after, because the roles ask the same. One
thing stays a loss: an agent that owns a milestone in the project can choose the milestone of a
ticket it is assigned today, and not once the roles decide. In the modes `off` and `log` nothing is
refused yet, so everything such an agent may do by the catalogue counts as a loss. The first
version of the roles of one project is compared in the same way.

In the `unseeded` state the preview compares catalogue ceilings with the standard role
mapping (`basis: mapping`). An account that is off and an archived project then count as if they
were on: what they would miss on the day they come back shows as a loss now, and the first save of
project roles refuses it, with the number of accounts per project.
After seeding it uses stored roles (`basis: stored`). In the `active` state stored roles form
both sides of the comparison. The preview never attempts an action as the subject or tests
a separate delegation.

- `items` lists project slugs and principal IDs in project ID then principal ID order. It
  includes archived projects, disabled accounts and pairs with no changes. The `archived`
  and `enabled` flags distinguish these cases. A project with no subjects has one row with
  a null `principalId` and `enabled`. An installation without projects returns an empty list.
- `changes` lists affected action and status transition IDs. For example,
  `move:done>review:plain:omitted:same` distinguishes a regular reopen from a rejection.
  `plannedChanges` lists changes to planned actions separately. No write route performs those.
  `newChanges` lists changes to new actions separately. Only the project roles decide those,
  from their first day, so there is no earlier rule to compare them with. `newActions` names them
  all, also when nothing else changes.
- `fillingObstacles` names everything that stands in the way of the first filling of the roles. An
  empty list means that nothing does. The `kind` of an entry is one of:
  - `frozen`: the owner's identity is being migrated.
  - `filled`: the roles are filled in already. It then stands alone, or beside `frozen`.
  - `switch`: the switch of the roles is not off.
  - `intake`: Intake is on in `projects`. An archived project does not count.
  - `record`: a list in which the filling writes, or that it needs while it writes, cannot be read.
    It is always `unreadable`.
  - `mapping`: the standard mapping gives an unexpected role in `projects`.
  - `rights`: somebody would gain or lose something in `projects`. `changed` counts accounts per
    project; `disabled` and `archived` say how many of those are off or in an archived project.

  With `unreadable: true` it cannot be read whether it stands in the way, and that stops the
  filling too. The filling looks at the same list again in its own transaction. Nothing is written
  to work the list out. When the comparison itself cannot be made, the answer is the 409 `conflict`
  below and there is no list.
- Each entry gives `kind`, `id`, `current`, `proposed` and `delta`. A gain moves up the
  scale from `deny` through `conditional` to `allow`. A loss moves down. If `conditional`
  is true, at least one result still depends on a check such as ticket authorship.
- Before seeding, request `{"retainAgentWork": true}` for a second proposal from the
  same snapshot. It also models retaining specific agent work such as reopening ordinary
  Done tickets. `retained` gives the alternative outcome and `remainingDelta` its difference
  from current access. A value of `same` means the alternative preserves that access.
  Both fields are null by default.

Set `limit` to 1–5 pairs per request (default 5). `total` counts all rows. To continue, send
the previous `nextOffset` as `offset` together with the returned `version` and the same
`retainAgentWork` setting. Stop when `nextOffset` is null. A missing version on a continuation
returns 400. Each page recomputes the comparison. The version covers every project,
the effective write boundary mode and its revision. Saving the setting again invalidates
earlier pages even if the mode returns to its former value. On 409 `stale`, discard previous pages
and start again at offset zero without a version. A 409 `conflict` means the policy data
is inconsistent or the requested comparison is unavailable in this state.

### Offline comparison after initialization

The internal `domain.permission_preview.initial_work_page` takes the owner's session and a
preview request with `retain_agent_work=True`. The HTTP preview still offers this option
only before initialization. The offline report requires enforcement off and at least one
project. Every project must still be at revision 1 with a nonempty set of ordinary grants
that exactly matches the current mapping, including every principal and source. An
ineligible project anywhere in the snapshot stops the entire comparison.

The report keeps stored losses visible alongside the simulation. Each page rechecks
eligibility and the comparison version. It reads current standings and cannot reconstruct
past membership or prove access to a specific ticket. It writes no roles and cannot
confirm a seed or activate enforcement.

## Caller kinds

`member` and `admin` are people (an admin is a human admin). `agent` is an ordinary writing agent; `router` a delivery agent; `designated_lead` the agent a project designates as its lead and `operator` an agent with the operator flag (two kinds since CL-850: some guards let one pass and not the other; an agent can be both). `builder` is the shared read-only builder key, `reader` an external reader or viewer key,
`admin_key` the admin-scope agent key, `service` the host, probe and other system credentials. A ceiling letter is **Y** allowed, **C**
conditional (a state, a standing, ownership or a right decides), **O** the author only, **-** refused. A `C` in a column means the note says
what decides it.

## The catalogue

This is a copy at CL-850 (the `lead` kind is split in two); the live list is the read above.

| Action | member | admin | agent | router | designated lead | operator | builder | reader | admin_key | service | intake_person | Scope | Status | Name | What |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ticket.create` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Make a ticket | Create a ticket (any status but Done) (the new ticket may already have an assignee and links, stand in a milestone, wait on a person or carry the Ready label) |
| `ticket.create_done` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Make a ticket that is already done | Create a ticket already in Done (people only) |
| `ticket.create_override_rules` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Set other rules on a new ticket | Override the project rules while creating a ticket (any person at creation; rides POST /api/tickets) |
| `ticket.quick_ask` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Ask the project lead a quick question | Quick Ask: a Backlog question for the project lead (human-only route) |
| `ticket.subtask` | Y | Y | C | C | Y | Y | - | - | - | - | - | project | existing | Make a subtask, or give it to somebody else | Create or reassign a subtask (rides POST /api/tickets (parent) and PATCH; an agent: the parent's assignee, the lead or an operator) |
| `ticket.move_plan` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Plan a ticket, or put it back in Backlog | Move between Backlog and Planned |
| `ticket.move_work` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Start work on a ticket and hand it in for review | Move into and out of In Progress and Review |
| `ticket.reorder` | Y | Y | C | C | C | C | - | - | - | - | - | project | existing | Change the order in a column | Reorder inside a column (inside Done only a person reorders (human_only_done, domain/board.py); in any other column an agent may (CL-850 parity)) |
| `ticket.close` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Close a ticket | Move to Done (people only) |
| `ticket.reject` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Reject a ticket | Reject (Done, resolution rejected, with a reason) |
| `ticket.reopen` | Y | Y | C | C | C | C | - | - | - | - | - | project | existing | Open a closed ticket again | Reopen Done work (an agent reopens ordinary Done, never a rejection) |
| `ticket.mark_ready` | Y | Y | - | - | Y | - | - | - | - | - | - | project | existing | Mark a ticket as ready to put live | Mark ready to put live (the designated lead; the operator flag alone is not enough. The label field at creation and in a generic PATCH follows ticket.create and ticket.set_fields instead) |
| `ticket.edit_text` | Y | Y | C | C | Y | Y | - | - | - | - | - | project | existing | Change the title and the description | Edit title and description (an agent: creator, assignee, designated lead or operator) |
| `ticket.set_fields` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Change the kind, the priority and the labels | Change kind, priority and labels |
| `ticket.assign` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Choose who works on a ticket | Assign, reassign or clear the assignee |
| `ticket.set_wait` | Y | Y | C | C | Y | Y | - | - | - | - | - | project | existing | Say who a ticket waits for | Set or change waiting-on (an agent asking a person: assignee, lead or operator) |
| `ticket.withdraw_wait` | C | Y | C | C | Y | Y | - | - | - | - | - | project | existing | Say that a ticket no longer waits for somebody | Withdraw a wait (a person only for a wait addressed to them, an admin any; an agent: the assignee, the lead, an operator, or the original asker while still a member of the project (domain/waits.py:303-327)) |
| `ticket.park` | Y | Y | C | - | C | C | - | - | - | - | - | project | existing | Put a ticket on hold | Park Planned or In Progress work (a person, or a lead-role agent that is NOT the ticket's assignee; a router never (domain/park.py:62-82)) |
| `ticket.unpark` | Y | Y | Y | - | Y | Y | - | - | - | - | - | project | existing | Take a ticket off hold | Unpark a parked ticket (a person or any lead-role agent, the assignee included; a router never (domain/park.py:180-191)) |
| `ticket.archive` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Archive closed tickets | Archive Done tickets, one or in bulk |
| `ticket.unarchive` | Y | Y | - | - | Y | - | - | - | - | - | - | project | existing | Bring a ticket back from the archive | Unarchive (a person or the project's lead, subject to release locks) |
| `ticket.link` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Add or remove links and blocking tickets | Add or remove links and blockers (a blocker: with the write boundary `on` an agent needs standing on both tickets (so a designated lead can lack it on the other project); in `off` and `log` it passes. While the project roles are on, the roles in the project of each ticket are asked too. Ordinary links and blockers are different roads) |
| `ticket.milestone` | Y | Y | C | - | Y | C | - | - | - | - | - | project | existing | Choose the milestone of a ticket | Set, clear or transfer a ticket's milestone through the ticket (a person, the project's lead agent or the milestone's owner agent; a transfer needs standing on the source AND the target (domain/milestone_members.py:54-79)) |
| `ticket.release_held` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Let work start on a prepared ticket | Release a prepared (held) ticket (a person only (domain/tickets.py:541-545)) |
| `ticket.checklist` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Tick items on a checklist | Tick a checklist item (a person, on an unarchived ticket) |
| `ticket.override_rules` | - | Y | - | - | - | - | - | - | - | - | - | project | existing | Set other rules on an existing ticket | Change the rule overrides of an existing ticket (a human admin (PUT /api/tickets/{ref}/rules)) |
| `attachment.delete` | O | Y | O | O | O | O | - | - | - | - | - | project | existing | Delete your own files from a ticket (an admin of crewhub: everybody's) | Delete a bound attachment (the uploader or an admin, of a file the caller can see) |
| `comment.create` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Write comments | Comment or reply |
| `plugin.hello.say_hello` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Say hello with the Hello plugin | Post a comment through Hello (people only when Hello is enabled in the project and declares comment.create) |
| `comment.edit_own` | O | O | O | O | O | O | - | - | - | - | - | project | existing | Change your own comments | Edit a live normal comment (the author) |
| `comment.delete` | O | Y | O | O | O | O | - | - | - | - | - | project | existing | Delete your own comments (an admin of crewhub: everybody's) | Soft-delete a comment (the author or an admin) |
| `comment.erase_text` | - | Y | - | - | - | - | - | - | - | - | - | project | existing | Erase the text of a deleted comment for good | Erase the kept text of a comment or of a card's question for good (an admin of crewhub, signed in on the page (domain/comment_erase.py `may`)) |
| `card.ask` | - | - | C | C | Y | Y | - | - | - | - | - | project | existing | Ask somebody a round of questions | Ask a Grill round (an agent that is the ticket's assignee, the project's lead or an operator (an assigned router too); asking a person adds the ask checks (domain/waits.py:68-80)) |
| `ticket.progress` | - | - | C | - | Y | Y | - | - | - | - | - | project | existing | Post an update or a question card as lead agent | Post a progress update or a question card as a lead agent (an agent with the role lead only; a router never (api/routers/tickets.py:559). A plain update passes in `off` and `log`; a QUESTION card is refused to an ordinary agent that is not the assignee (domain/waits.py ask_with_card), the lead and an operator pass) |
| `card.withdraw` | - | Y | C | C | Y | Y | - | - | - | - | - | project | existing | Take back a round of questions | Withdraw one Grill round (the agent that asked the round while still a member of the project or the ticket's assignee, the project's lead, an operator or an admin person; not the assignee for a round it did not ask, not the person asked (domain/waits.py may_withdraw_round, CL-813)) |
| `card.answer` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Answer a round of questions | Answer or send a Grill card (any enabled person, whoever the question addressed) |
| `project.configure` | - | Y | C | C | C | C | - | - | C | - | - | project | existing | Change the name, the description, the colour and the icon | Edit name, description, colour and icon (a human admin or an agent with a project_admin right; the admin key: a delegation (domain/projects.py:451-458)) |
| `project.admin_fields` | - | Y | - | - | - | - | - | - | C | - | - | project | existing | Change the key, the folders and the type of the project | Change a project's key, folders, session, type or app-note setting on edit (a human admin, or a delegation; a project_admin right does not reach these (domain/projects.py:459-465). The release target is its own route (project.repo_admin), not a field of this PATCH) |
| `project.repos` | - | Y | C | C | C | C | - | - | C | - | - | project | existing | Add and change repositories | Add and edit a project's repositories (a human admin or an agent with a project_admin right; the admin key or another delegated admin credential needs a delegation. The branch of the release repository: a human admin, or a delegation) |
| `project.repo_admin` | - | Y | - | - | - | - | - | - | C | - | - | project | existing | Retire a repository, and choose which one releases | Retire or restore a repository, set the release target (a human admin, or the admin key with a delegation (`require_human(admin=True)`, domain/repo_admin.py:341,389,437); an agent's project_admin right does not reach these) |
| `project.image` | - | C | - | - | - | - | - | - | - | - | - | project | existing | Change the picture of the project | Set or remove the project image (the owner only) |
| `project.lead` | - | Y | - | - | - | - | - | - | C | - | - | project | existing | Choose the lead of the project | Designate or replace a project's lead (a human admin; the crewhub lead's admin key for the lead only (rides POST /api/projects and PATCH /api/projects/{slug})) |
| `project.members_add` | - | C | - | - | - | - | - | - | C | - | - | project | existing | Add an agent | Add an agent to a project (the owner only (it grants access); the admin key needs a delegation) |
| `project.members_remove` | - | Y | - | - | - | - | - | - | C | - | - | project | existing | Remove an agent | Remove an agent from a project (any human admin (it only takes access away); the admin key needs a delegation) |
| `project.labels` | - | Y | C | C | C | C | - | - | C | - | - | project | existing | Make and delete labels | Define and delete labels (project or global) (an agent: a matching project_admin right; the admin key: a delegation) |
| `project.features` | - | Y | - | - | - | - | - | - | C | - | - | project | existing | Switch features on or off | Switch project features (the admin key needs an owner-confirmed, single-use delegation; releases and watchdog nudges stay human-only) |
| `project.feature_switch` | - | Y | - | - | - | - | - | - | - | - | - | project | existing | Switch one feature on or off | Switch one feature of a project through the one write route (a human admin; the four writers keep their own checks; a lead keeps `PUT /features` (project.features)) |
| `project.rules` | - | Y | - | - | - | - | - | - | - | - | - | project | existing | Change the rules of the project | Change the project rules (a human admin) |
| `project.automations` | - | Y | - | - | - | - | - | - | - | - | - | project | existing | Manage automations and scheduled tasks | Administer automations and scheduled tasks (create, change, delete, decide a proposal) (a human admin) |
| `automation.propose` | - | - | C | - | Y | C | - | - | - | - | - | project | existing | Propose an automation or a scheduled task | Propose an automation or a scheduled task (an enabled internal lead-role agent with its own key that is the project's lead or a member of it (the operator flag alone passes nowhere: an operator that is a member does); a router never) |
| `project.links` | - | C | - | - | Y | - | - | - | - | - | - | project | existing | Change the links on the project page | Add, edit and remove project overview links (the owner's session or the project's own lead key) |
| `project.reports` | Y | Y | Y | Y | Y | Y | - | - | - | - | - | project | existing | Write reports and comment on them | Write a report and comment on it |
| `project.reports_export` | Y | Y | C | C | Y | Y | - | - | - | - | - | project | existing | Export reports | Export reports (an agent: a member, the lead or an operator, whatever the boundary mode) |
| `project.reports_change` | O | Y | O | O | O | O | - | - | - | - | - | project | existing | Change, archive or delete your own reports (an admin of crewhub: everybody's) | Edit, delete, archive or restore a report, or delete a report comment (the author or an admin) |
| `project.report_comment_edit` | O | O | O | O | O | O | - | - | - | - | - | project | existing | Change your own comments on a report | Edit a report comment (the author, even an admin does not edit another's comment) |
| `project.reports_bulk` | - | Y | - | - | - | - | - | - | - | - | - | project | existing | Archive many reports at once | Archive reports in bulk and undo a batch (a human admin confirms the preview) |
| `milestone.admin` | Y | Y | C | C | C | C | - | - | C | - | - | project | existing | Make, change and archive milestones | Create, change, move, archive and restore a milestone (any person; an agent: a project_admin right; the admin key: a delegation) |
| `milestone.delete` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Delete a milestone | Delete a milestone (human-only route) |
| `milestone.handoff` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Hand over a milestone, or take that back | Hand off and withdraw a milestone handoff (human-only routes) |
| `milestone.members` | Y | Y | C | - | Y | C | - | - | - | - | - | project | existing | Put tickets in a milestone or take them out | Attach, detach or prepare tickets in a milestone (including creating a held ticket) (a person, the project's lead agent or the milestone's owner agent; a transfer needs standing on the source AND the target (domain/milestone_members.py:54-79; domain/tickets.py:206-214)) |
| `release.draft` | Y | Y | - | - | - | - | - | - | - | - | - | project | existing | Prepare a release and ask to publish it | Draft a release and request or withdraw its publication (human-only routes (require_human)) |
| `release.delete` | C | Y | - | - | - | - | - | - | - | - | - | project | existing | Delete a release | Delete a release (any person for a draft that is not tagged; a published or tagged release only an admin (domain/releases.py:519,541)) |
| `release.edit` | C | Y | C | - | C | C | - | - | - | - | - | project | existing | Change a release | Edit a release; an agent only a release it was asked to lead (a person (reassigning the lead: an admin); an agent: only the release's requested lead, on a draft, without changing members or the lead) |
| `release.publish` | - | Y | C | - | C | C | - | - | - | - | - | project | existing | Publish a release | Publish a release; an agent only a release it was asked to lead (an admin forces it; an agent: only the requested lead, while a publish request is open. The requested lead can differ from the designated lead) |
| `release.tag` | - | Y | - | - | C | - | - | - | - | - | - | project | existing | Note the version tag of a release | Record a release tag (an admin at any time; the DESIGNATED lead agent only while a publish request is open (lead column: conditional)) |
| `release.app_note` | - | Y | - | - | Y | - | - | - | - | - | - | project | existing | Note that the news of a release is in the app | Record that the release note was posted in the project's own app (an admin or the designated lead agent) |
| `deploy.manage` | - | C | - | - | - | - | - | - | - | - | - | project | existing | Start and stop a deploy | Start, cancel and force-release a deploy (the owner only (domain/deploys.py:172,434,489)) |
| `plugin.switch` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Switch a plugin on or off for a project | Switch a plugin on or off for a project (a human admin, with a revision check and an audit row) |
| `project.create_archive` | - | Y | - | - | - | - | - | - | C | - | - | installation | existing | Create, archive and restore a project | Create, archive and restore a project (a human admin or a verified delegation) |
| `project.create_setup` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Install the type's draft rules or start a project from a repo while creating it | Install the type's draft rules or start a project from a repo while creating it (a human admin (api/routers/projects.py:205-217)) |
| `release.report` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Have the report of a release written that was given up after seven days | Have the report of a release written that was given up after seven days (a human admin's own session, audited (domain/release_actions.py)) |
| `plugin.secrets` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Set or remove a plugin's declared secret | Set or remove a plugin's declared secret (a human admin, audited without the value (api/routers/plugins.py:121,135)) |
| `plugin.settings` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Prepare, publish and take back the settings of a plugin | Prepare, publish and take back the settings of a plugin (a human admin's own session, audited (domain/plugin_settings.py)) |
| `plugin.remove` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Remove a built-in plugin from this installation, or restore it | Remove a built-in plugin from this installation, or restore it (a human admin's own session, audited (domain/builtin_plugins.py)) |
| `plugin.retry` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Ask a built-in plugin again that was closed for answering too late | Ask a built-in plugin again that was closed for answering too late (a human admin's own session, audited (domain/builtin_plugins.py)) |
| `settings.global_feature` | - | C | - | - | - | - | - | - | - | - | - | installation | existing | Switch a global feature | Switch a global feature (the owner only) |
| `settings.templates` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Ticket templates and project types | Ticket templates and project types (a human admin) |
| `settings.users` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Create and change ordinary people (not admins) | Create and change ordinary people (not admins) (a human admin (domain/user_access.py:38,65-78)) |
| `settings.users_admin` | - | C | - | - | - | - | - | - | - | - | - | installation | existing | Create an admin, promote to admin, change or disable another admin or the owner | Create an admin, promote to admin, change or disable another admin or the owner (the owner only; an admin changes only their own display name here: an own password change is refused and goes through its own route (domain/user_access.py:58-64)) |
| `settings.assistant` | - | C | - | - | - | - | - | - | - | - | - | installation | existing | Choose the assistant | Choose the assistant (the owner only) |
| `settings.project_order` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Order the projects of the installation | Order the projects of the installation (a human admin) |
| `settings.instance_brand` | - | C | - | - | - | - | - | - | - | - | - | installation | existing | Name the installation (subtitle and colour) | Name the installation (subtitle and colour) (the owner's own session) |
| `project.manage_access` | - | Y | - | - | - | - | - | - | - | - | - | installation | existing | Manage project access: role assignments, role contents and status rules | Manage project access: role assignments, role contents and status rules (CL-853 §2.2: a human admin's own authority, from a session; an admin key is refused) |
| `project.first_roles` | - | C | - | - | - | - | - | - | - | - | - | installation | existing | Give projects their first roles | Give projects the first version of their roles: all of them once, or one that an older version made (the owner's own session) |
| `intake.submit` | Y | Y | - | - | - | - | - | - | - | - | Y | project | by_roles | Send a request | Submit an Intake request (decision 5: agents cannot submit at first; held by the Intake role only (CL-853)) |
| `intake.read_own` | O | O | - | - | - | - | - | - | - | - | O | project | planned | Read your own requests | Read one's own Intake requests and their public conversation (their OWN requests only; a member and an admin only with the `intake` role in that project, and only in a web session) |
| `intake.reply` | O | O | - | - | - | - | - | - | - | - | O | project | by_roles | Reply on your own request | Reply in one's own Intake request's public conversation (their OWN requests only; a member and an admin only with the `intake` role in that project, and only in a web session) |
| `intake.answer` | - | - | - | - | - | - | - | - | - | - | O | project | planned | Answer a question about your own request | Answer a clarification question on one's own Intake request (CL-853 §2.6: a question addressed to the requester) |
| `intake.classify` | - | - | - | - | C | - | - | - | - | - | - | project | by_roles | Name the classes of a request | Record or change a request's classification (CL-853 §2.6: the current designated lead, a named request, a restricted triage run) |
| `intake.lead_delivery` | - | - | - | - | C | - | - | - | - | - | - | project | by_roles | Get new requests to look at | Deliver a request to the designated lead for triage (CL-853 §2.6: to the current designated lead, bound to the request and a restricted run) |
| `intake.ask` | C | C | - | - | C | - | - | - | - | - | - | project | by_roles | Ask the requester a question, as the lead | Ask the requester a bounded clarification question (decision 2; CL-853 §2.6: the lead within its request and run; a person, addressed to the requester and bounded) |
| `intake.note` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Ask the requester a question and keep notes | Ask the requester, keep an internal note or show a follow-up, as a triager (CL-856: people only; a lead asks with intake.ask, within its run) |
| `intake.requester_view` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Choose what a requester sees after acceptance | Choose what a requester sees of an accepted request (CL-856: the admins of the project, never an agent) |
| `intake.erase` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Erase the text or a file of a request for good | Remove a file or erase the text of a request, for good (a project admin or a human admin, in their own web session; never an agent) |
| `intake.escalate` | - | - | - | - | C | - | - | - | - | - | - | project | by_roles | Ask a person to look at a request | Escalate a request to a human (decision 2; CL-853 §2.6: the current designated lead, within its request and run) |
| `intake.reclassify` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Change the classes of a request | Change a request's class between non-sensitive classes (CL-853 §2.6 (was intake.correct): removing a refused or needs_human class also needs intake.sensitive_review by a different human) |
| `intake.sensitive_review` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Decide on a request of a sensitive kind | Review a needs_human class, or confirm removing a sensitive class (CL-853 §2.6: named people only) |
| `intake.admit` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Accept a request | Admit a request to Backlog or Planned (decisions 2 and 3; CL-853 §2.6: a current assessment, a passing class policy, sensitive review where required, destination Backlog or Planned) |
| `intake.decline` | C | C | - | - | - | - | - | - | - | - | - | project | by_roles | Decline a request | Decline a request with a requester-safe reason (decision 2; CL-853 §2.6: records the policy, the assessment and a requester-safe reason) |
| `intake.policy_edit` | - | Y | - | - | - | - | - | - | - | - | - | installation | planned | Edit draft guardrails and triage prompts | Edit draft guardrails and triage prompts (CL-853 §2.6: human admins) |
| `intake.policy_publish` | - | Y | - | - | - | - | - | - | - | - | - | installation | by_roles | Publish guardrails and triage prompts | Publish guardrails and triage prompts (decision 8: human admins, with version history and owner notifications) |

Writing in a thread of a project (CL-969) is the action `comment.create` too: who may comment in the project may write in its threads.
So is closing a thread and opening it again. Of the agents, only the lead of the project can close a thread or open it again. Erasing a message or a title there is `comment.erase_text`.

## The standard roles

**Roles do not limit who can read a project.** They decide who may write. An ordinary person and an
ordinary agent can read the tickets of every project, also of a project in which they have no role.
Two things are different: the requests of Intake, which only somebody with a role for them can read,
and a restricted person, who is kept out of the projects (see below).

- `viewer`: Reads ordinary project tickets; writes nothing.
- `contributor`: Creates Backlog work, edits permitted fields, comments, works through In Progress and Review. Holds: `attachment.delete`, `card.answer`, `comment.create`, `comment.delete`, `comment.edit_own`, `milestone.members`, `plugin.hello.say_hello`, `project.report_comment_edit`, `project.reports`, `project.reports_change`, `project.reports_export`, `ticket.assign`, `ticket.checklist`, `ticket.create`, `ticket.create_override_rules`, `ticket.edit_text`, `ticket.link`, `ticket.milestone`, `ticket.move_work`, `ticket.park`, `ticket.progress`, `ticket.quick_ask`, `ticket.set_fields`, `ticket.set_wait`, `ticket.subtask`, `ticket.unpark`, `ticket.withdraw_wait`.
- `planner`: Contributor's work, and schedules, returns work to Backlog, reorders, organises milestones. Holds: `attachment.delete`, `card.answer`, `comment.create`, `comment.delete`, `comment.edit_own`, `milestone.admin`, `milestone.members`, `plugin.hello.say_hello`, `project.report_comment_edit`, `project.reports`, `project.reports_change`, `project.reports_export`, `ticket.assign`, `ticket.checklist`, `ticket.create`, `ticket.create_override_rules`, `ticket.edit_text`, `ticket.link`, `ticket.milestone`, `ticket.move_plan`, `ticket.move_work`, `ticket.park`, `ticket.progress`, `ticket.quick_ask`, `ticket.release_held`, `ticket.reorder`, `ticket.set_fields`, `ticket.set_wait`, `ticket.subtask`, `ticket.unpark`, `ticket.withdraw_wait`.
- `reviewer`: Closes, rejects, reopens and archives; marks ready to put live; prepares a release and asks the lead to publish it. A person who is no admin does not publish it, tag it or note it in the app, and only the owner deploys. Holds: `deploy.manage`, `milestone.delete`, `milestone.handoff`, `release.app_note`, `release.delete`, `release.draft`, `release.edit`, `release.publish`, `release.tag`, `ticket.archive`, `ticket.close`, `ticket.create_done`, `ticket.mark_ready`, `ticket.reject`, `ticket.reopen`, `ticket.unarchive`.
- `lead_agent`: A designated lead agent: asks cards, proposes automations, keeps the lead-only actions. Holds: `automation.propose`, `card.ask`, `card.withdraw`, `project.links`, `release.app_note`, `release.edit`, `release.publish`, `release.tag`, `ticket.mark_ready`, `ticket.reopen`, `ticket.unarchive`.
- `kept_agent_work`: What a member agent or a router may do today next to Contributor, kept as it is. An agent publishes a release only when it is the lead that was asked for that release, and only while a person's request to publish it is open. Holds: `automation.propose`, `card.ask`, `card.withdraw`, `release.edit`, `release.publish`, `ticket.move_plan`, `ticket.reopen`, `ticket.reorder`.
- `project_admin`: Project configuration, repositories, labels, features, rules, automations, milestones, membership and lead, and erasing the text or a file of a request. Nobody gets all of it, because what a kind of account may never do stays closed. An agent gets the configuration, the repositories, the labels and the milestones. A person gets the milestones, reading requests, erasing the text or a file of a request, and choosing what a requester sees after acceptance; for them the labels, the members, the lead and the other settings stay with admins. Holds: `intake.erase`, `milestone.admin`, `project.admin_fields`, `project.automations`, `project.configure`, `project.feature_switch`, `project.features`, `project.image`, `project.labels`, `project.lead`, `project.members_add`, `project.members_remove`, `project.repo_admin`, `project.reports_bulk`, `project.repos`, `project.rules`, `ticket.override_rules`.

**Explicit-only roles** (CL-853): no mapping gives them, a human admin included; only a grant in a project does. The first three are given by hand. The lead gets the last one while Intake is on.

- `intake`: A restricted requester: submits Intake requests and follows their own. Holds: `intake.answer`, `intake.read_own`, `intake.reply`, `intake.submit`.
- `triager`: The Intake decisions: ask the requester, reclassify, admit, decline. Holds: `intake.admit`, `intake.ask`, `intake.decline`, `intake.reclassify`.
- `sensitive_reviewer`: Reviews a needs_human class, or confirms removing a sensitive class. Holds: `intake.sensitive_review`.
- `lead_triage`: The designated lead's triage: classify, ask, escalate, receive the request. Holds: `intake.ask`, `intake.classify`, `intake.escalate`, `intake.lead_delivery`.

Mapping (proposed; CL-853, the owner's decision Q1: A): a person holds contributor, planner and reviewer in every project, and a person
added later gets the same; Quick Ask comes with contributor. A designated lead agent or an operator agent holds contributor, planner and
lead agent; an agent that is a member of the project holds contributor and kept agent work, so it loses nothing it may do today; a router
holds the same two in every project; an agent that is not a
member of the project, and not its lead, holds viewer. An agent that holds a project-admin right for a project also holds project admin
there. Planner is stored flattened (contributor's actions plus its own), and the start checks that it includes contributor.

A **human admin holds no project role**: it keeps its ceiling (its installation authority) for every ordinary action, and needs an
explicit grant for an explicit-only action, like every other kind. The keys and services (`admin_key`, `builder`, `reader`, `service`) hold
no role either and keep their ceiling. An `intake_person` (a restricted person) gets the intake role only by an explicit grant.

**A restricted person (CL-853 S3).** An admin marks a member restricted (Settings, Users: Restrict), previewed first and confirmed
with the preview's hash: a change in between, or a whole restrict and convert cycle, answers `stale`. An admin can also create a member
restricted (`POST /api/users` with `restricted: true`, from an admin's own session): that is the ordinary account creation, not previewed,
and its `set` event is written in the account's own transaction. From the next request on, the restricted
person reaches only the routes of ACCESS kind `restricted`: `GET /api/health` (cut to the signed-in state), `GET /api/auth/me` and
`POST /api/auth/logout`. Every other route answers 404 when it names an object in its path, 403 otherwise; the boundary is in `AuthGuard`,
before any route runs, and `current_principal` checks it a second time. Their open live streams end at the commit, and a notification
not yet sent to them is withdrawn. Changing their own password is NOT on the list (a choice the owner may widen). A restricted person is
never promoted (`convert_first`, and the database refuses it); Convert back is the only way out. Each marking and conversion writes an
audit row, a `restriction.updated` event and, while project access is seeded, a `project-access.revised` revision.

## The parity test and the central check (CL-850, part A)

- **`auth/permission_check.py`** answers what the catalogue says (`decide`) and turns a principal into catalogue kinds (`caller_kinds`; the parity
  test goes through it). The owner preview uses these answers for comparison only.
  `ENFORCING` is false and the test asserts it stays false while any cell is unprobed.
  `tests/test_permission_enforcing.py` also pins it to false, and pins that no code in `services/api/src` reads it. So it does not say
  whether the roles decide. That is the owner's switch (`domain/project_access.py`): while it is on, `domain/role_asks.py` refuses a
  write that the roles do not allow, whatever `ENFORCING` says.
  Conditional (`C`, `O`) checks may still depend on the individual request.
- **`scripts/write-table-words.txt` gives every table that is not proven yet one word:** `proven` (the write journal still has to govern it; until then `scripts/who-decides.txt` says in one sentence who decides about it with the roles on), `not-by-an-agent`, or `old-check` (the guard of today keeps deciding). `scripts/write_tables.py` follows the code and refuses `not-by-an-agent` when it finds a road for an agent, a plugin or a terminal's request for the owner, or a call it cannot follow. A line with `server (no action of its own)` is a statement, not a proof.
- **A writer in `scripts/write-scoped-writers.txt` opens its own authorization. That does not mean that every call of it is covered.**
  `change_ticket` (`domain/ticket_write.py`) writes under `_UNCOVERED` when its caller hands it no evidence, or evidence that does not
  match the write. Such a write goes through, also while the roles are on. The write journal
  counts it as uncovered, and that can keep the owner from turning the roles on (see "When the roles are on").
- **A cell is verified only when a probe shows the real guard giving the letter's answer, with a refusal that comes from that guard.**
  `tests/test_permission_parity.py` sends the real request of each probed row, as each caller kind, in the favourable AND the unfavourable
  state, and derives the letter from the outcomes (allowed in all: `Y`; allowed in every favourable state and refused in the unfavourable
  one: `C`, or `O` when the probe says the condition is authorship; refused in all: `-`), then compares it with the catalogue. A probe names
  its favourable states (a closed vocabulary of standings and conditions), and a `C` or `O` cell is sent in each one its standing names.
  The one exception: a probe that builds one state for both (it names none) sends it once and uses its outcome twice, so it can only show
  `Y` or `-`; as the admin, its unfavourable request (the second admin) is always sent. The clauses of each probed conditional row are
  written by hand from its catalogue note (`CLAUSES`, with the note it was read from pinned, so a changed note fails until it is read
  again); each is shown by the standing of a cell the rows send, or listed with a reason. A refusal counts only when it is the cell's pinned refusal (below), never any 403 or 404. A response that is neither is inconclusive and fails. The designated lead is never swapped for another principal: the state
  varies (for example no open publish request on `release.tag`).
- Each cell pins the ONE refusal it must give (status, code and the guard's own sentence, `tests/permission_parity_refusals.txt`); any other
  refusal is inconclusive and fails.
  Several guards share a sentence ("Admin only" is said by `require_admin`, `require_admin_or_lead`, `require_human_admin` and the
  feature door), so a pin shows that the refusal is a real guard's, not which of those guards gave it.
- **Alternate requests.** Each variant in `ROAD_COVERAGE` or `IN_ROAD_VARIANTS` has either a probe or a reason it remains open.
  A probe must reach every listed road for every caller kind outside the door checks, with the same states as the primary request.
  The tests check the effect of successful writes and pin each refusal to the right road. A missing caller, an omitted road or a variant
  marked both open and verified fails the coverage check. When two branches share a route, the variant name selects the exact
  refusal for that branch. For example, project creation checks starting from a repository and installing draft rules separately.
  The lead's admin key also needs a confirmed delegation when naming the lead during project creation. A later change of just
  the lead has its own check. For transfers, the tests remove authority over the source and the destination separately, then
  read the ticket back. They also check a prior asker's rights after reassignment and whether a refused wait cancels a move.
  Ready checks cover the label at creation and both adding and removing it on the edit form. The label follows the ceiling of
  the form: any agent that may create or edit the ticket may set it there. Only the explicit Ready action needs a person or the
  designated lead. A refusal must leave the ticket and its version unchanged, or leave no ticket after a refused creation.
  Deployment checks use a synthetic operator and advance the clock only after proving the live lease still blocks release.
  Release tests distinguish draft removal from a published release's tombstone and check that its tickets stay archived.
  Image tests upload a real multipart file and verify replacement and removal with an in-memory store and a fake decoder.
  Hello has its own action because its route requires a person. The plugin still needs the `comment.create` command.
  The same standard roles hold both actions. The project preview compares permission ceilings, assuming Hello
  is available. The tests compare the same caller on the same ticket through both routes, check the person-only
  dependency and confirm that turning Hello off leaves ordinary comments available.
  The account form test covers the owner, a second administrator and every other caller kind outside the door checks.
  Both administrators can change their own display name. A request to change their own password here must direct them to
  the dedicated form and leave the account and credential version unchanged. The service requests a digest before the
  transaction checks this rule. The test substitutes an inert value at that point and never hashes the example form input.
  The validation message is checked separately from permission refusals.
  A wait at creation follows the create ceiling: any agent that may create the ticket may let it wait on a person, whoever
  the assignee is. The assignee, lead or operator rule applies to a wait on an existing ticket. Initial waits preserve the
  empty asker field. The tests send creation as each caller and check the saved ticket. An open variant still blocks enforcement.
- **Refusal sweeps.** For actions in `SWEPT_BY`, the test derives the other roads from `ROADS`. It includes every road of it that is neither sent nor named, so a new
  road of a swept action is swept and checked at once. A swept road is sent by every
  refused caller kind of the action, with dummy path values and an empty body, and must give the guard's real pinned refusal there (a
  pin line may name the road; otherwise the cell's own pin applies). That works only where the guard is a FastAPI dependency, which
  refuses before any lookup or body: the test reads that dependency from each swept route, a swept road must serve its action alone,
  and every caller kind of a swept action is probed, at least one refused. The allowed cells of such an action are shown on one road
  only and are marked in `auth/permission_verification.py` (`ALLOW_ONE_ROAD`). A mounted plugin write road of an action is one of its
  roads too. A pin is only for a refusal a row checks, and a validation error (`400 validation_error`, any `422`) is never one.
- Service and admin keys run the same action probes and refusal sweeps. The in-memory principal override leaves the key scope check
  in place. For an authorship test, the admin key's agent creates the target under its ordinary key. The service cannot create such a
  target, so the two requests concern objects created by two different authors. The scoped credential always sends the request under
  test. For project creation with draft rules, the lead's admin key reaches the specific install check. A separate smoke request on
  each refused cell's first road adds no verification by itself.
- The agent-open rows are also probed per agent kind (an ordinary member, an ordinary NON-member, a router, the designated lead, an operator) under
  the boundary modes `off`, `log` and `on`, against the catalogue and the write boundary's own standing rule. The letters describe `off` and `log`.
- Every cell that no probe verified is listed in `auth/permission_verification.py` with ONE status and a reason, and the parity test asserts the
  list both ways (a generated block, rewritten with `--write`):
  - `planned_no_route`: the action is planned and no route performs it. Asserted on the BUILT app (`test_a_planned_action_has_no_route_in_the_built_app`): no route of the app, plugin routes included, performs it; it leaves the status the day it gets a road.
  - `credential_door`: `reader` and `builder`. The authentication door refuses them before any route runs. Asserted: every catalogue letter of the kind
    is `-`, and every write route of the BUILT app, plugin routes included, is sent through the real `deps.current_principal` with the real credential dispatch and refused (`test_the_door_refuses_every_route_of_every_action_through_current_principal`); every plugin write route is declared as a road or exempt with a reason (`test_every_plugin_write_route_is_declared_or_exempt`), and the door's tables are reads only; the one write exception (two scheduled-run routes of the
    builder key) has no catalogue action.
  - `smoke_only`: one refused request, not a verification. `unprobed`: no probe yet, with the reason.
  **Enforcement never starts while a cell of an existing action is `unprobed` or `smoke_only`.** An independent must-cover set (every action the CL-847 reviews doubted, plus the project-administration rows) is
  asserted: each is probed or listed with a reason, and for the doubted caller kinds per kind. The same rule applies
  to open variants, including individual fields in a request that shares a route with another action.
- `reader` and `builder` are judged in the authentication layer, which the in-memory test replaces by a principal: the three tests named above send fresh requests through `deps.current_principal` over the routes of the built app.
