# Build from source on Linux and macOS

For a local installation with one command, see [Install locally](install-source.md).
This page is for contributors who want Vite hot reload.

Run the Python API and Vite web server directly from a fresh checkout. To run the
containers instead, see [Run crewhub with Compose](compose.md). This guide does not
cover the signed service install.

## Install dependencies

You need GNU Make (`make`), Bash, `uv`, Python 3.13, Node.js 22+ and npm.
The [API](../services/api/pyproject.toml) requires Python 3.13. The
[web app](../apps/web/package.json) requires Node.js 22 or newer. Use a recent
patch release such as Node.js 22.22.2 or 24.15.0 to meet the
[locked dependencies' requirements](../apps/web/package-lock.json).

Use a short checkout path. The full path to `.dev/s/api`, including the checkout
directory, must fit in a Unix socket address (keep it under 104 bytes on macOS).
Run all commands from the repository root in the same terminal. Start with a
shell free of `CHL_*` settings from other installations, since overrides take
precedence over the local defaults.

```sh
make install
```

This installs the API dependencies with uv and the web dependencies with npm.

## Create the first admin account

Choose an owner ID for signing in. Use 2–32 lowercase English letters, digits
or hyphens, starting with a letter or digit. Avoid reserved IDs (`system`,
`legacy-import`, `owner-unset`) and agent names (`crewhub-lead`, `postman`,
`team-probe`, `builder`). Replace `alice` with your choice below.

```sh
export CHL_OWNER_USER_ID=alice
make setup-code
```

This initializes the local database and prints a one-time code and its expiry.
Keep the code private. Copy just the code before starting the servers. It lasts
24 hours. While setup is open, running `make setup-code` again replaces it.

```sh
make dev
```

Once both servers are ready, open [http://127.0.0.1:5173/setup](http://127.0.0.1:5173/setup).
Paste the code from `make setup-code` into **Setup code**, even if the form
mentions other installation methods. Enter the exact owner ID as **User name**,
choose a display name and password, and click **Create admin account**.

## Stop and restart

Press Ctrl+C in the terminal to stop both servers. In a new terminal, export
the same owner ID again and run `make dev`. Open [http://127.0.0.1:5173/](http://127.0.0.1:5173/)
and sign in. Setup runs only once per database.

Vite forwards `/api` to `127.0.0.1:8000`. To run the servers separately, use
`make dev-api` and `make dev-web` in two terminals with the same environment.
If either port is busy, set `CHL_API_PORT` and `CHL_WEB_PORT` to free ports
before starting. Open the URL with the chosen web port and keep `127.0.0.1`
as the host so the browser origin matches the API settings.

## Local data and reset

The defaults keep the database in `.dev/state/crewhub.db`, uploads in
`.dev/uploads/` and the API socket in `.dev/s/`. The API reads its initial
configuration from `config/generic/`. Agent work folders still use
`CHL_AGENT_HOME`, which defaults to your home directory.

To start over, stop both servers first. The following commands **permanently
delete all data in this checkout's `.dev/` directory**, including accounts,
tickets and uploads, then start fresh with the owner ID still exported.

```sh
rm -rf ./.dev
make setup-code
make dev
```

Open the setup page again and use the new code.

## Review database migrations

`./scripts/check.sh` checks new SQL files in `services/api/src/crewhub_loops/db/migrations/`
and `plugins/*/migrations/` against the merge base with `origin/develop`.
A renamed or moved file counts as new even when its contents are identical.
The check accepts creating tables, indexes and triggers, adding columns and
inserting seed rows. The [plugin migration rules](plugins.md#4-migrations)
also apply and forbid triggers in plugins.

For any other statement, request review of the exact repository-relative
path and the reason. Each exception in `scripts/migrations-not-additive.txt`
uses one line in the form `path/to/migration.sql # reason`. The file must
exist and may be empty. The baseline check requires the coordinator's
authorization for each added line. Include the reported statements in
review and deployment notes even when the file has an exception.
