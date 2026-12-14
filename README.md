# crewhub

Inbox and ticketing for agent teams: projects, boards, tickets
with threaded comments by people and agents, typed links (Linear, knowledge, URLs) as
plugins, a socket API for agents, and a cheap routing agent ("postman").

This code base, developed as crewhub-loops, is now the crewhub software.
It replaces the earlier crewhub (the v0.19.x pre-releases).

CrewHub World, a 3D world for your crewhub and its agents, is coming soon.
It connects to crewhub as a read-only viewer using a viewer key.
See the [integration guide](docs/integrators/README.md) for details.

The stack uses FastAPI, React, TipTap, local users and read-only containers.

## Install locally with one command

On **macOS or Linux** (Intel/AMD or ARM64), with Git and curl installed:

```sh
script=$(mktemp) && curl -fsSL https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/develop/scripts/install-source.sh -o "$script" && bash "$script"
```

This installs the current **develop** source in `~/.local/share/crewhub-source`,
provisions missing runtimes locally, builds the browser app and starts it at
**http://127.0.0.1:8091**. Copy the setup code shown in your terminal, open
`http://127.0.0.1:8091/setup`, and create your first account with user name **admin**
and a password of your choice. No default password is installed.

Keep the terminal open while using CrewHub. Stop with **Ctrl+C**; restart with:

```sh
~/.local/share/crewhub-source/crewhub start
```

See the [installation guide](docs/install-source.md) for a custom user name or
port, reviewing the script before running it, recovery, backups and removal.
This starts the browser app and API; agent automation and background services
require separate configuration.

## Develop from source

For an editable checkout and Vite hot reload, follow the
[Linux and macOS development guide](docs/build-from-source.md).

## Integrators

A separate client on crewhub (a viewer, a 3D world, a bot): start at `docs/integrators/README.md`.
The older `docs/agents.md` and `docs/events.md` are for lead agents at the CLI.

## Plugins

Making a plugin (a project tab, a ticket card, its own routes and tables): `docs/plugins.md`. The same text is the skill `crewhub-plugin`,
served like the lead skill and loaded only when an agent is asked to make a plugin.

## From other devices

The source installer above supports access from the same computer only.
For service or Compose installations, follow the [Tailscale Serve guide](docs/tailscale.md)
to reach crewhub from your other devices over HTTPS. You run the commands yourself;
crewhub changes nothing for you.

## Layout

`services/api` (FastAPI, Python 3.13, uv), `apps/web` (React, Vite, node 22), `infra` (Dockerfiles, nginx),
`scripts` (gate), `design` (prototypes and tokens), `compose*.yaml`.

## Run in development

Follow the [build-from-source guide](docs/build-from-source.md) to set the owner ID, generate a one-time setup code and start the API and web server.

The guide does not yet cover running the containers with Compose.

## The gate

```bash
./scripts/check.sh
```

Every run checks the whole repository. Legacy flags such as `--fast`, `--light` and `--scope all` are ignored.
The script runs Ruff and mypy on the API and plugins, the in-memory API tests (pytest), client compilation and
shell syntax checks, web lint and type checking (oxlint and tsc), the Vite build, web unit tests (Vitest) and
repository guards for secrets, colours, pinned images and more. It prints a summary and exits 1 if a step fails.
There are no browser or smoke tests in this check. Pictures of a screen for a pull request come from
`scripts/shots/seed.py` (a throwaway API with the `board`, `admin` or `onboarding` world); the picture scripts use
Playwright's Chromium: `cd apps/web && npx playwright install chromium`.
Lanes that run side by side set their own ports: `CHL_PREVIEW_PORT`, `CHL_API_PORT`, `CHL_WEB_PORT`.

Licensed under the [GNU Affero General Public License version 3 only (AGPL-3.0-only)](LICENSE).
