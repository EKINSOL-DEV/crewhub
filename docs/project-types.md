# Project types, and exporting and importing them

A **project type** gives a new project its ticket templates (one per kind of ticket, plus a default), an explainer
shown when you pick it, and the reviewed skills its lead gets. Settings > Projects > Project Types lists them in two
groups: **Yours** (types a person made) and **Built in** (the reviewed list that comes with crewhub,
`config/project-types.json`).

## Who may do what

- Everyone signed in reads the list and the templates.
- Owners and admins make, edit, archive and restore a type, choose its templates, export and import. An agent key
  never does (the routes are for a person's session, with an Origin).

## Making a type

A name (its id is a plain lower-case word, at most 32 characters), an explainer, the templates per kind, and skills
ticked **only from the reviewed skills this crewhub has** (the folders of `skills/`; nothing here can add a skill).

- A made type cannot take the id of a built-in type, whether or not that built-in is shown. To change a built-in type,
  **duplicate** it: the copy is yours.
- An edit applies to **new** tickets only, and needs the version you loaded (another edit in between is refused).
- **Archive** hides a type for new projects. The projects that have it keep it, keep its templates and can still be
  edited; **Restore** brings it back. Archive and restore raise the version and keep the earlier state as a revision.
- If a skill a type names disappears later, the type stays listed with a warning; the skill is simply not used.

## The file

Export (a button on each type, admins) gives one `.json` file: the type with the templates its assignments use, so it
stands alone on another crewhub. Chosen templates can also be exported alone
(`GET /api/ticket-templates/export?names=a,b`). The dialog lists what is in the file before you save it.

```
{ "format": "crewhub-project-types", "version": 1, "exportedAt": "...",
  "types":     [ { "id", "label", "explainer", "skills": ["name"], "templates": { "*": "name", "bug": "name" } } ],
  "templates": [ { "name", "label", "kinds": [...], "body": { "v": 1, "profile": "ticket", "doc": ... }, "hints": { "heading": "line" } } ] }
```

The format is **closed**: a key that is not listed is never written and never accepted. A file holds only what the
editor holds. It never holds a ticket, project, member, agent, key, secret, host or address, and no time but
`exportedAt`. Skills go in by **name** only.

## Importing a file

Import is sharing by **file** only (there is no link). A file is untrusted input: it is data and is never executed.

1. **Choose the file** (up to 1 MB). The server checks it first: the size before it is read, no key twice, the closed
   format, `format` and `version` (a newer version asks you to update), at most 20 types and 60 templates, and then
   every field with the same rules as the editor (a template body goes through the ticket sanitizer). A file that is
   not ours, newer, damaged or too big gets its own sentence. **Nothing is written yet.**
2. **Preview.** Each template and type is **new**, **already the same**, a **clash** (the same name with other
   content) or **left out** (a template that fails the limits; a skill this crewhub does not have, which is shown and
   never installed). A type whose template clashes is itself a clash, because what it points at depends on your choice.
3. **Choose for every clash:** *Keep mine*, *Replace mine* or *Import as copy*. Nothing is preselected;
   "Keep mine for every clash" is a shortcut. A built-in type can only be imported **as a copy**: an import never
   changes a built-in type. Import stays disabled until every clash has a choice.
4. **Import** does everything in one step and says what was added, replaced, copied, kept and left out. If anything
   changed since the preview (a local edit, another import), it is refused with "check it again" and nothing is
   written. *Replace* keeps the old state as a revision (undo); a copy takes the next free name (`name-2`), never a
   built-in's and never a name the file itself brings.

The history gets **one** entry per import: who, when, the file's base name, and the ids added, replaced, copied, kept
and left out (never a body). Importing is paced at ten a minute per person.

## For integrators

`GET /api/project-types[?archived=1]`, `GET /api/project-types/skills`, `POST /api/project-types`,
`PUT|DELETE /api/project-types/{id}`, `POST /api/project-types/{id}/restore`, `PUT /api/project-types/{id}/templates`,
`GET /api/project-types/{id}/export`, `POST /api/project-types/import/preview` (the file in, the plan out) and
`POST /api/project-types/import` (the file, `choices` for every clash, the preview's `planDigest`).
