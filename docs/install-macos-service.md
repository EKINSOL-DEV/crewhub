# macOS source service

Install the local CrewHub app/API and run it in the background as your logged-in
macOS user. The installer requires Git and curl. It provisions missing runtimes
and builds the web app on Intel and Apple Silicon.

Sign in to the Mac desktop. For a new installation with port `8091` free,
run this command in Terminal. It builds a fixed source revision and starts
the app now and at login. If you already have a
[foreground source installation](install-source.md), read
[Updates and removal](#updates-and-removal) first. Both use the same directory.

```sh
curl -q -fsS --proto '=https' https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/ce9fee6ece219f00faed37debd238139aa4e6bb3/scripts/install-service.sh | sh
```

The service entry point verifies the Bash installer's SHA-256 digest before
running it. The installer then fetches and verifies the exact application commit. See
[network access and verification](install-source.md#network-access-and-verification)
for download hosts, runtime and package checks, and disabled npm submissions.

No sudo is used and no shell profile is modified. Installation lives in
`~/.local/share/crewhub-source`. The default owner is `admin`, port `8091`.
Use the printed setup code at `http://127.0.0.1:8091/setup` to choose your display
name and password. If output is redirected, the installer prints a command to
retrieve the code instead. The background process never prints setup codes.

```sh
~/.local/share/crewhub-source/crewhub setup-code
```

For a separate installation, run this from your home directory with a fresh
folder and a free port. It uses `http://127.0.0.1:8092/setup` and owner `admin2`.

```sh
curl -q -fsS --proto '=https' https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/ce9fee6ece219f00faed37debd238139aa4e6bb3/scripts/install-service.sh | sh -s -- --dir ./crewhub-alt --owner admin2 --port 8092
```

Use the launcher in that directory for all commands below.

To test a reviewed revision, set both `CREWHUB_COMMIT` and
`CREWHUB_INSTALLER_SHA256` for the service entry point. Use the full commit SHA
and installer digest from a trusted checkout. The entry point refuses either
variable without the other, branch names, tags and `CREWHUB_REF`.

Stop the service before rebuilding. Re-running the installer keeps configuration
and data and requires the same clean source commit. The installer refuses a
`..` path component, symlinks, paths owned by other users and concurrent installs.
On macOS, `scripts/install-source.sh` also accepts `--service` directly.
It cannot be combined with `--no-start` or `--ref`, and a new checkout needs
`--commit` with a full SHA: a service never builds a moving branch. A rerun
of an existing checkout builds that checkout. The installer downloads and
verifies the commit, including a clean status, in a private folder before it
publishes `source/`. If a download stops early, rerun the same command.

The safeguards below describe the current source tree. A pinned installer
uses the implementation at its own commit. For a fresh checkout the current
installer uses the Command Line Tools Python at `/usr/bin/python3` to call
`renamex_np` with `RENAME_EXCL`. An occupied destination, missing helper,
unavailable function or unsupported file system stops publication. The
installer never retries that operation with a replacing move.
If Python cannot run, use `xcode-select --install`, finish installing Command
Line Tools and retry. A missing helper requires a newer reviewed revision.
For a filesystem without exclusive rename, choose `--dir` on one that supports it.

Before a service rebuild, `service check-stopped --check-ownership` checks
the smoke lock and claim, hard links to the log and the loaded job. It runs
before dependency installation, asset builds or launcher replacement, even
if the virtual environment is missing. The installer checks the installed
parser's help and requires positive confirmation from the socket probe and
the ownership check. This check leaves stale claims for the next lifecycle
command and never starts or stops a job.

If the installed parser predates `--check-ownership`, the installer probes
the socket and runs the original `service check-stopped`. It validates the
plist and refuses a loaded job. After `crewhub service stop`, you can retry
with `--service` even if the log, command lock or orphan record remains.
An older parser cannot verify `.service-claim` or `.service-claim.lock`.
If either is present, let the smoke check finish and verify that both
markers are gone before retrying.

### Stop without a virtual environment

If the virtual environment is missing and a service is loaded, open the
installation directory in Terminal and run
`/usr/bin/python3 -E -s -B source/clients/source_runtime.py --root . service stop`.
Then rerun the installer. System Python checks the socket during repair.
A missing socket or a refused connection allows repair. A responding socket
or an indeterminate error stops the rebuild. Do not remove the socket by hand.

## Lifecycle

```sh
~/.local/share/crewhub-source/crewhub service status
~/.local/share/crewhub-source/crewhub service stop
~/.local/share/crewhub-source/crewhub service start
~/.local/share/crewhub-source/crewhub service restart
~/.local/share/crewhub-source/crewhub service logs
~/.local/share/crewhub-source/crewhub service logs --follow
```

Closing the terminal leaves the service running. A LaunchAgent starts it when
you log in and restarts a crashed process with a ten-second throttle. A server that
keeps stopping within a minute after its start is tried every 15 minutes from the
fourth start on, so that it does not fill the log. The log says when the next try
is; `service start` tries at once. A Mac user
must have a GUI login session; this is not a pre-login system daemon. `stop`
unloads it until your next login; use `uninstall` to remove login autostart.
No logout or machine reboot is needed to install or start it.
One service command runs at a time per installation. Its lock on
`<install>/.service-command.lock` is released when the command ends, even when
it is killed, so an interrupted command never blocks the next one.
The stopped check creates this lock file if needed and takes the lock before
checking smoke ownership. A lock file by itself does not indicate a service.

Each installation has its own `dev.crewhub.source.<id>` label derived from its
absolute directory, and a plist in `~/Library/LaunchAgents`. Commands verify both
the plist and the loaded job's plist path before modifying a job. Existing signed
service labels are separate. Do not move an installed directory: uninstall its
LaunchAgent first, then move and reinstall it.

Logs are in `<install>/logs/service.log`, with directory mode `0700` and file mode
`0600`. Existing owned log paths are tightened to these modes. A log file with
more than one hard link is refused before any launchctl call or mode change.
They are not automatically rotated yet. `status` succeeds only when launchd has
a running process and the local health endpoint answers successfully. An error
from launchd is not interpreted as a stopped service. Failed startup reports an
error and attempts to unload the job. A failed first install or a handled
INT/TERM/HUP interruption also removes its new, verified autostart plist, even
if unloading fails. When unloading fails, the installer keeps a copy of that
plist as `<install>/.service-orphan.plist`, so `status`, `stop` and `uninstall`
can still verify and unload the running job; `install` and `start` refuse until
`uninstall` has removed it. If that copy cannot be written, the plist itself is
kept, autostart included, so the job stays manageable. SIGKILL or power loss cannot run cleanup: inspect
service status and uninstall before retrying after an abrupt termination.

## Updates and removal

Stop the service, make a backup, and update with the full number of the reviewed commit:

```sh
~/.local/share/crewhub-source/crewhub service stop
bash ~/.local/share/crewhub-source/source/scripts/install-source.sh --update --service --commit COMMIT
```

The new version is made beside the present one, and CrewHub switches to it when it is whole. The
service file keeps its paths. If the update stops, start the version you have with `crewhub service
start`. Going back, own plugins and older versions: see [Update](install-source.md#update).

For an older foreground installation, stop it with Ctrl+C, back up its data, and give the installer
of the reviewed commit the same options.

```sh
~/.local/share/crewhub-source/crewhub service uninstall
```

Uninstall stops the service and removes its LaunchAgent. Configuration, database,
uploads, logs and installed code are retained. For backups or deleting that data,
see [the source installation guide](install-source.md).

This service exposes the app only on loopback. External agent jobs, signed
service backups/updates, Tailscale sharing and Linux service installation are
outside this first macOS source-service implementation.

## Disposable smoke checks

The smoke script is destructive test tooling. Never point it at an installation
you use. Allocate a private `mktemp -d /tmp/chl-ci.XXXXXX` parent, install into
its `install` child with `--no-start`, then run
`scripts/smoke_source_install.py --root <parent>/install --service` using the
installed Python. Use a disposable HOME and an unused port. The script refuses
existing state, uploads, runtime files, logs, a LaunchAgent plist or a loaded
service before issuing a setup code or mutating the installation. Its service
commands carry a random claim (`CREWHUB_SERVICE_CLAIM`). Its install only
creates: an existing or newly appearing plist or job is refused, never adopted,
replaced or stopped. The install records the claim in `<install>/.service-claim`.
The smoke check passes `--require-claim` on install. Older launchers reject
that option before changing a service. Setup and cleanup also verify the
recorded claim. Cleanup removes only the service with this run's claim.

The smoke check takes the command lock first, acquires the claim lock and
rechecks freshness while holding both. It releases the command lock before
its own install command and retains the claim lock through verification.
While the smoke check holds its `flock(2)` on `<install>/.service-claim.lock`,
ordinary lifecycle commands are refused even before the claim file appears
or if it disappears. Read-only status and log inspection remain available.
When the process exits, the lock is released. The next ordinary lifecycle
command removes any leftover claim, including an empty or malformed one.
These checks coordinate cooperating commands. They cannot protect an
installation against hostile code. Remove only the allocated temporary
parent after the check.
