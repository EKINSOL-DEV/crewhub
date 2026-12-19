# hello: the smallest plugin

A greeting per project (its own table `p_hello_greetings`), shown as a project tab and as a card on that project's
tickets, with one button that adds a comment through our own comment function. It has no secret and calls no outside
host. It is the example the plugin skill is written from.

## What is in the folder

| file | what it is |
|---|---|
| `plugin.json` | who it is: `id` (= the folder name), `version`, `title`, `sdk` 2 with `requires.hooks` and its one command `comment.create`, what it contributes, its secrets and hosts (none) |
| `plugin.py` | `register(ctx)`: its routes under `/api/plugins/hello/...` |
| `migrations/001_greetings.sql` | its own tables, numbered 1..n by itself; every name starts with `p_hello_` |
| `web/index.tsx`, `i18n/en.json` | its screens and words (the web part: added with the web PR) |

## Install, switch on, remove

- **Install** = the folder is in the release (a deploy; the API image copies `plugins/`). Nothing is installed at runtime.
- **Switch on**: a human admin, Settings > Plugins, per project. Off, its routes answer 409 `plugin_off` and its tab and card are not shown.
- **Remove**: delete the folder and deploy. Its table and rows stay until someone drops them on purpose.

## The routes (signed-in people only)

- `GET`, `PUT /api/plugins/hello/projects/<slug>/greeting` (`{text}`, 1 to 200 characters)
- `POST /api/plugins/hello/tickets/<ref>/say-hello`: adds the comment `Hello from the hello plugin: <greeting>` as the caller

## What review checks

Every table is named `p_hello_...`; writes go through `ctx.write()` and `ctx.comment()` only; no network; no secret.
