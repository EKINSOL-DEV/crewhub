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

## Install the signed release (recommended)

The [latest release](https://github.com/EKINSOL-DEV/crewhub/releases/latest)
includes the built web app. CrewHub runs in the background as a user service.
You can close the terminal after setup.

You need `curl`, `python3` (3.11 or newer), `minisign` and `uv`.

- **macOS** — Sign in to the desktop so launchd can start the service. Install
  Minisign with `brew install minisign`. If `python3` is Apple's placeholder,
  run `xcode-select --install` and make sure Python 3.11 or newer is available.
- **Linux or WSL** — Use a session with systemd user services enabled.

Run the installer in a terminal without `sudo`.

```sh
curl -q -fsS --proto '=https' https://dl.crewhub.dev/install | sh
```

Open [http://127.0.0.1:8420/setup](http://127.0.0.1:8420/setup) and enter the
one-time code from the terminal to create your account. The code expires after
10 minutes. To get a new one, run `~/.local/bin/crewhub service setup-code`.

Choose **Continue setup** on the dashboard. Run
`~/.local/bin/crewhub doctor --report` in the terminal to show the wizard
which tools are available. To run an assistant, install [herdr](https://herdr.dev)
and sign in to Claude Code, Codex or OpenCode. Until herdr is available,
`service status` can report failed background jobs even when the web app works.

You can skip the agent steps, try the tutorial and return via **Settings →
Setup**. For your first project, choose an existing folder under your home
directory or create the suggested folder and run the report again.

On macOS, a restart after browser activity can take about a minute. If a
background job fails just after setup or restart, give launchd 30 seconds to
retry, then run `~/.local/bin/crewhub service status` again.

**Upgrading from `v2026.12.15.1` on macOS?** If the service has never created
its database, run `~/.local/bin/crewhub service stop` first. Then update with
`~/.local/bin/crewhub service update --latest` and check the version with
`~/.local/bin/crewhub service status`. See the [service guide](docs/service.md#updating-and-what-happens-if-it-is-interrupted)
if a watcher is missing after the update.

### Verify without installing

Pass `--verify-only` first to check the signature, checksum and archive contents.
The installer extracts the release into a temporary directory and removes it.

```sh
curl -q -fsS --proto '=https' https://dl.crewhub.dev/install | sh -s -- --verify-only
```

Compare the fingerprint printed by the [installer](https://dl.crewhub.dev/install)
with the SHA-256 of the [release public key](signing/minisign.pub), computed
without the trailing newline.

- Minisign key ID `E9AE8A860AF7A793`
- SHA-256 `950bcb08c384189e7430dda2dbb17da2a90e4e67f9756af9ccf0d97d9b17a9ba`

<details>
<summary>Verify a specific version independently and install it</summary>

From the root of a trusted checkout of this repository, verify the release with
the public key in your checkout. This example installs `v2026.12.16.1` directly
from the verified archive. The downloads and extracted files stay in the
temporary directory printed below. You can remove it after installation.

```sh
(
  set -eu
  umask 077
  tag=v2026.12.16.1
  key=$(cat signing/minisign.pub)
  work=$(mktemp -d "${TMPDIR:-/tmp}/crewhub-check.XXXXXXXX")
  printf 'Saving downloads in %s\n' "$work"
  cd "$work"
  archive="crewhub-loops-$tag.tar.gz"
  for file in "$archive" SHA256SUMS SHA256SUMS.minisig
  do
    curl -q -fsS --proto '=https' "https://dl.crewhub.dev/releases/$tag/$file" -o "$file"
  done
  minisign -Vm SHA256SUMS -P "$key"
  awk -v file="$archive" '$2 == file { print }' SHA256SUMS > archive.sha256
  if [ "$(uname -s)" = Darwin ]; then
    shasum -a 256 -c archive.sha256
  else
    sha256sum -c archive.sha256
  fi
  mkdir release
  tar -xzf "$archive" -C release
  python3 "$work/release/clients/crewhub.py" service install --release-dir "$work/release"
)
```

Only the archive is needed here. If its entry is missing from the signed
checksum list or the digest differs, the check stops before extraction.

</details>

### Manage the service

| Action | Command |
| --- | --- |
| Check status | `~/.local/bin/crewhub service status` |
| Stop | `~/.local/bin/crewhub service stop` |
| Start | `~/.local/bin/crewhub service start` |
| Restart | `~/.local/bin/crewhub service restart` |

See the [service guide](docs/service.md) for logs, backups, updates and removal.

## Install from source

With Git and `curl` installed, choose **one** of the following options.
Both use `~/.local/share/crewhub-source` and port `8091` by default.

### macOS background service

For a new installation, sign in to the Mac desktop and open Terminal.
The script checks the source installer against a pinned SHA-256 digest,
builds the app and starts it now and at login. For an existing source installation,
read the [migration instructions](docs/install-macos-service.md#updates-and-removal) first.

```sh
curl -q -fsS --proto '=https' https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/ce9fee6ece219f00faed37debd238139aa4e6bb3/scripts/install-service.sh | sh
```

Open [http://127.0.0.1:8091/setup](http://127.0.0.1:8091/setup) and use the
code from Terminal to set up **admin**. You can close Terminal afterwards.
See the [macOS service guide](docs/install-macos-service.md) for service
commands and removal.

### Foreground on macOS or Linux

To build and run the app in your terminal on Intel/AMD or ARM64, use this command.

```sh
script=$(mktemp) && curl -q -fsS --proto '=https' https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/develop/scripts/install-source.sh -o "$script" && bash "$script"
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
For signed-release service or Compose installations, follow the [Tailscale Serve guide](docs/tailscale.md)
to reach crewhub from your other devices over HTTPS. You run the commands yourself;
crewhub changes nothing for you.

## Layout

`services/api` (FastAPI, Python 3.13, uv), `apps/web` (React, Vite, node 22), `infra` (Dockerfiles, nginx),
`scripts` (gate), `design` (prototypes and tokens), `compose*.yaml`.

## Run in development

Follow the [build-from-source guide](docs/build-from-source.md) to set the owner ID, generate a one-time setup code and start the API and web server.

To run the containers with Compose from a clone, follow [Run crewhub with Compose](docs/compose.md).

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
