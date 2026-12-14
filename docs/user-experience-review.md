# User experience review

Reviewed on 14 December 2026 against the initial public source release
(`a0cd78e1`). The review follows a new user's journey: find the installation
instructions, install, create an account, reach a useful board, connect agents,
stop, restart and retain data. It also examines the setup form, navigation and
error recovery. This is a source and targeted behavior review, not a claim that
every desktop, browser, operating system or external agent combination has been
tested.

## Installation and first start

| Finding in the initial public release | User impact | Implemented in this change |
| --- | --- | --- |
| The README offers a developer build only. The user must install Make, uv, the matching Python and Node versions, export an owner ID, issue a token and start two servers. | A user interested in the product must understand the development environment before seeing a board. | A source installer builds the web app and runs it with the API at one loopback address. The developer workflow remains available separately. |
| The owner ID exists only in the terminal environment in the documented source workflow. | Starting from a new shell requires remembering the same ID; a different ID can leave the actual account without owner controls. | The source runner persists the owner and port in its own configuration. |
| `compose.dev.yaml` does not pass `CHL_OWNER_USER_ID` to the API. `auth/setup.py` rejects first-account creation when the configured owner is unset. | `make up` can start a stack which no first user can finish setting up, even if the owner variable was exported on the host. | The development overlay requires and passes the owner ID, with an actionable error before containers start. |
| Compose publishes a custom `CHL_HTTP_PORT` while the default origin and public URL still name port 8091. | The browser opens, but writes can fail the origin guard and generated links point to the wrong port. | Both the public URL and default allowed origins now follow the selected web port. |
| `Makefile` does not enable the image decoder's RSS watchdog on macOS. `uploads/decode_worker.py` refuses image processing when the OS memory limit is unavailable and that watchdog is off. | The documented macOS source installation cannot accept otherwise valid image attachments. | Native development and the source runner use the macOS watchdog already used by the desktop and service launchers. |
| The setup form describes service and historical container code retrieval, while the source guide tells users to ignore that wording. | The first screen directs source users to a command they have not installed. | Setup help now covers the source runner and `make setup-code`, alongside service/container instructions. |
| The source guide's Unix socket lives under the checkout. Its full path must fit the OS socket limit. | Deep checkout paths fail even though all dependencies are installed. | The installer and runner validate the socket path's byte length before starting. |

Evidence: [build instructions](build-from-source.md), [Makefile](../Makefile),
[development Compose overlay](../compose.dev.yaml),
[setup ownership check](../services/api/src/crewhub_loops/auth/setup.py),
[decoder](../services/api/src/crewhub_loops/uploads/decode_worker.py),
[setup page](../apps/web/src/pages/Setup.tsx) and
[setup wording](../apps/web/src/i18n/en/onboarding.ts).

## Boards and the first ticket

The desktop ticket list had no loading or failed-query state, so an unavailable
API could look like an empty board with zero tickets. The mobile list displayed
loading but suppressed failed requests. Both also hid refresh and pagination
failures. The shared [ticket-list state](../apps/web/src/components/board/TicketListState.tsx)
now distinguishes these cases, retains already loaded rows and retries the failed
operation.

The new-ticket screen treated a missing, failed or empty projects query as an
empty picker. A first-time user had no clear way forward. The
[desktop form](../apps/web/src/pages/NewTicket.tsx) and
[mobile form](../apps/web/src/mobile/pages/NewTicketPhone.tsx) now explain loading,
failure and the need for a first project. Admins get a Create project action;
members get an instruction to ask an admin. Existing draft text is retained,
and submission requires a valid selected project.

Login, setup validation, session recovery and existing board/ticket unavailable
states were also reviewed. They did not require additional changes in this scope.

## What the installation promises

The [source install guide](install-source.md) describes a local web application:
accounts, projects, boards, tickets and the API. It explicitly separates this
from installing or signing in to agent tools, provisioning every agent key and
starting host watchers or the postman. Those remain separate steps with separate
credentials and permissions.

The existing [owner CLI guide](cli-user-guide.md) assumes a working `crewhub`
command, Docker and already provisioned keys. Its container command for registering
an admin key cannot be followed verbatim on a native source installation. This
remains a documentation and onboarding gap for users who want the complete
agent workflow. A follow-up should provide one complete native example, from a
fresh local account through an authenticated agent and its first ticket reply.

The [service guide](service.md) describes a different installation route with
background jobs, backups and operating-system service management. Its installer
requires a verified release archive, release metadata and built web assets;
pointing it at an ordinary checkout does not work. The
[desktop app documentation](../apps/desktop/README.md) describes another route,
with a Tauri shell and a bundled sidecar. These should be distinguished clearly
from the source install in the public entry points.

## Lifecycle and data

- **Foreground operation:** a single API process serving the built web app makes
  start and stop behavior understandable. Document that closing its terminal
  stops the application and provide the exact restart command. This does not
  replace a launchd/systemd service.
- **Port conflicts:** report a busy port before telling the user the application
  is ready. `make dev` starts two independent children; one may remain running
  after the other fails. The developer workflow still has that limitation.
- **Data retention:** keep data apart from replaceable source and dependencies.
  Re-running an installer must not rotate a completed account, remove uploads,
  or silently overwrite an existing installation. Explain backup and update
  procedures before encouraging users to use it for lasting work.
- **Private local data:** the generic database helper creates directories with
  the process's default permissions. A source runner should create private data
  directories and use a restrictive umask; it should not change permissions on
  an existing user checkout indiscriminately.
- **No automatic signed updates:** a GitHub source installation does not inherit
  the signed service release's update and recovery guarantees. Do not send its
  users to `crewhub service update` as if it manages the source installation.

Evidence: [server listeners](../services/api/src/crewhub_loops/serve.py),
[static web serving](../services/api/src/crewhub_loops/api/web_static.py),
[database creation](../services/api/src/crewhub_loops/db/connection.py),
[service installer](../clients/service_cmd.py) and
[service release handling](../clients/service_release.py).

## Security defaults to preserve

The browser entry point stays on `127.0.0.1`. The server's allowed origin must
match the actual chosen port. First-account creation still requires a one-time
setup code, and owner controls remain attached to the explicitly configured
account. The installer should not create a default password or place a setup
code in a URL, log file or command-line argument.

Keep locked dependencies and the web install's `--ignore-scripts` behavior.
Download tools over HTTPS and verify the fetched tool archives. A script fetched
from a mutable Git branch is source code executed with the user's permissions;
provide a download-and-inspect alternative, and do not describe it as a signed
release or as reproducible merely because dependency versions are locked.

## Follow-up priorities

1. Provide the complete native agent setup example and make the UI distinguish
   an application that is running from an agent system that is ready to act.
2. Exercise fresh installs and restarts on Linux x86_64, Linux arm64, Intel macOS
   and Apple Silicon in automated or documented release checks. Treat platform
   simulations as simulations, not as evidence of a real machine run.
3. Add a public contribution entry point explaining the full repository gate,
   how to reproduce a UI issue and which release-only checks are intentionally
   unavailable in the public checkout.

Backup, upgrade and removal instructions are included in the source install
guide. Validation results belong in the pull request: implementation alone does
not establish that a fresh network install or every supported platform passes.
