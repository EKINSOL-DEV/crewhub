# Install locally on Linux or macOS

This installs the browser app and API from the current **develop** branch. It is
a source build, not a signed desktop release or a background service. Git and
curl must already be installed. The installer uses a suitable Node.js/npm and uv
from your PATH when available; otherwise it downloads uv 0.12.16 and Node.js
24.21.0 into its own directory. uv supplies Python 3.13 if needed. No sudo,
Docker, shell-profile changes or global npm/Python packages are required.

Supported: macOS and glibc-based Linux on x86_64 or ARM64. Internet access to
GitHub, Astral/Python downloads, nodejs.org, PyPI and npm is needed. The first
build can take several minutes. Windows and Alpine/musl are not covered by this
installer.

## Install and create your account

```sh
curl -fsSL https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/develop/scripts/install-source.sh | bash
```

The command downloads and executes a script. To inspect it first:

```sh
curl -fsSL https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/develop/scripts/install-source.sh -o install-source.sh
less install-source.sh
bash install-source.sh
```

Wait for `Application startup complete`, then open
[http://127.0.0.1:8091/setup](http://127.0.0.1:8091/setup). Copy the **Setup code**
from your terminal, enter **admin** as the user name, and choose a display name
and password. The code is valid for 24 hours and works once. It is never put in
a URL or saved as plaintext. After account setup, complete the on-screen lead-naming step. Then create a
project from **Projects** and add your first ticket. Naming the lead does not
start an external agent process.

To choose a different account ID, port or installation directory on first install:

```sh
curl -fsSL https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/develop/scripts/install-source.sh | bash -s -- --owner alice --port 8092 --dir "$HOME/crewhub"
```

Use a short path: the full socket path (`<directory>/run/api`) must be less than
104 bytes. The installer refuses an unrelated existing directory. `--no-start`
installs and builds without starting the app. `--ref <branch-or-tag>` chooses a
source version for a new installation; use the installer from the same ref.

## Start, stop and recover

Keep the terminal open while the app runs. Stop it with **Ctrl+C** and restart:

```sh
~/.local/share/crewhub-source/crewhub start
```

Use your custom directory instead if you passed `--dir`. A second server on the
same port is refused before changing the setup code. If setup is unfinished,
starting again prints a new code and invalidates the previous one. To issue one
explicitly:

```sh
~/.local/share/crewhub-source/crewhub setup-code
```

If you forgot your password, stop the server and run:

```sh
~/.local/share/crewhub-source/crewhub users set-password admin
```

Use your chosen account ID in place of `admin`. The command prompts for a new
password. Restart and sign in again.

If the port is occupied by another application, stop CrewHub, change `port` in
`~/.local/share/crewhub-source/config.json`, and restart. Open the corresponding
`http://127.0.0.1:<port>` URL. Keep the saved `owner` unchanged after setup.

A failed download or build exits with an error. Re-run the installer with the
same `--dir` to retry; it reuses the checkout and keeps configuration and data.
An incomplete Git clone must be moved aside at `<directory>/source` first.
An installation interrupted by a power failure may leave `.install-lock`:
remove that **empty directory only after checking no installer is running**.

Re-running does **not** update Git or switch versions, even with `--ref`. For an
intentional update, stop the app, back up as below, update the checkout yourself
(for example `git -C ~/.local/share/crewhub-source/source pull --ff-only`), then
rerun the installer. Schema migrations may prevent downgrades; restore a matching
backup and source version rather than starting older code on newer data.

## Data, backup and removal

Everything lives under the chosen installation directory:

| Path | Contents |
| --- | --- |
| `config.json` | Owner ID and browser port; no password |
| `data/state/` | SQLite database, including accounts and tickets |
| `data/uploads/` | Uploaded files |
| `run/` | Local agent socket and lock |
| `source/` | Git checkout, Python environment and built web app |
| `tools/` | Downloaded runtimes and dependency caches |
| `crewhub` | Start and account-recovery command |

New data is private to your OS account. Settings inherited from another CrewHub
(`CHL_*`) are cleared by this runner so they cannot point it at another database.
Only `127.0.0.1` is bound. The configured origin must match the browser URL; use
`127.0.0.1`, not `localhost`.

For a complete local backup, **stop the server first**, then copy the entire
installation directory to a private backup location. At minimum retain
`config.json`, all of `data/` and the source commit ID (`git -C <directory>/source
rev-parse HEAD`). Keep a full copy for easiest restoration at the original path.
Copying only `crewhub.db` while the server is running is not a safe backup.

To uninstall, stop the server and remove the installation directory. **This also
deletes all accounts, tickets and uploads**: keep a backup first if you need them.
No system service or shell profile entry needs removing.

## Agents and other installation methods

You can use projects, boards, tickets and comments immediately. Agent execution
also needs agent credentials and host/watch processes; this installer does not
start those jobs or install Claude, Codex or OpenClaw. The existing
[agent guide](agents.md) and [CLI guide](cli-user-guide.md) describe those
integration concepts, but some host/service commands there assume a separately
provisioned installation. The local `crewhub` launcher above only supports
`start`, `setup-code` and `users`; it is not the signed service CLI.

For live development, use [Build from source](build-from-source.md). Docker
Compose remains an advanced alternative: current files require a Compose version
that supports `build.provenance` (2.39+), an owner ID in `.env`, and appropriate
socket-directory ownership. The one-command route avoids those Docker host
permission requirements.
