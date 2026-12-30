"""CL-639: every test starts with SAFE DEFAULTS for every setting that picks a live path, so a child process it starts (a Python interpreter, a shell, the `crewhub`
client) inherits them. The live-paths guard (`live_paths_guard.py`, CL-637) is an audit hook of ONE process: a child does not inherit it, and a child that falls back to a
default (the client's `/run/crewhub-loops/api.sock`, the server's `/state`, `/data/uploads`, a secrets folder, the cache and run folders of the user's home) is neither
blocked nor recorded. The cure here is the environment: `conftest.py` (`_no_caller_pane_environment`, after it clears the caller's HERDR_* and CREWHUB_*) sets each of the
variables below to a path under a folder that is never made, inside an UNWRITABLE folder of the worker (`unwritable_root`, CL-836: no temp folder and no home per test), with
`monkeypatch` (undone per test; per process under `-n 2`, each worker sets its own). A read there finds nothing; a write there fails at once, in the test that tried it. A test
that needs a real, empty home and real temp paths asks for conftest's `private_home` fixture: the same variables under its OWN temp folder, as every test had before CL-836.
THREAT MODEL: honest mistakes (a test that forgets to name a path), not an adversary: a child that clears its environment, or an interpreter a test starts with `env={...}` of
its own, is not covered.

The paths are not created: a child that reads one finds nothing (a connect to the socket is refused, a folder is absent), which is the clean "not set up here". A test that
needs a real folder sets the variable itself, after the fixture. `test_child_env.py` shows a child Python's paths under the temp folder, and that every absolute default path of
`Settings` has its variable here (a new one fails that test until it is covered)."""

import errno
import functools
from pathlib import Path

import pytest

# variable -> the path under the test's temp folder it is pointed at. Found by reading `settings.py` (every `Path` field that defaults to an absolute path) and
# `clients/crewhub.py` (its `os.environ.get(...)` calls that name a socket, a secrets folder, a cache or a run folder). ONLY a variable that has a default PATH when unset belongs
# here: one whose mere presence switches a mode (`CHL_APP_DATA` puts the client in app mode and then needs the folder to exist) stays unset.
SAFE_PATHS = {
    # the server (`Settings`, env prefix CHL_)
    "CHL_STATE_DIR": "state",  # default /state (the database derives from it: CHL_DB_PATH stays unset, a test of the derivation must see it)
    "CHL_UPLOADS_DIR": "uploads",  # default /data/uploads
    "CHL_SOCKET_PATH": "run/api.sock",  # default /run/crewhub-loops/api.sock
    "CHL_PLUGIN_SECRETS_KEY_FILE": "secrets/plugin-secrets-key",  # default /run/secrets/plugin-secrets-key
    "CHL_LINKS_SECRETS_DIR": "links-secrets",  # default /run/secrets (`links/config.py`)
    "CHL_INVENTORY_DIRS": "inventory",  # default ["/inv"], a list of strings (CSV or JSON): the folders `crewhub-agents import-lanes` may read from (found by the resolved-default check)
    # the `crewhub` client and the host scripts
    "CREWHUB_SOCKET": "run/api.sock",  # default /run/crewhub-loops/api.sock
    "CREWHUB_SECRETS_DIR": "secrets",  # default: the client's secrets folder under /etc (`clients/crewhub.py`)
    "CREWHUB_CACHE_DIR": "cache",  # default ~/.cache/crewhub
    "POSTMAN_RECEIPTS_DIR": "postman/receipts",  # default under the cache, or the live ~/Work/crewhub-loops-data/postman/receipts while that folder exists
    # the host client's and the host scripts' own variables for the folders under HOME (they read HOME first, so the private HOME moves them anyway; named here as well so a
    # test that sets HOME itself, or a future default that stops reading it, still cannot reach the real ones: the outside review on #1317)
    "CHL_HOST_DATA_DIR": "host-data",  # default ~/.local/share/crewhub-loops (`crewhub_host.py:254`, the wrappers)
    "CHL_HOST_STATE_DIR": "host-state",  # default ~/.local/state/crewhub-loops (`crewhub_host.py:255`, the wrappers)
    "CHL_GATE_STATE_ROOT": "gate-state",  # default ~/.local/state/ekinsol: the gate slots and the postman's locks (`crewhub_host.py:2416`)
    "CHL_LANE_SPOOL": "lane-spool.jsonl",  # default ~/.local/state/crewhub/lane-spool.jsonl; `scripts/lane-watch` ignores XDG_STATE_HOME
    # the user's run and state folders
    "XDG_RUNTIME_DIR": "xdg-run",  # default /run/user/<uid>: the owner's login files live there
    "XDG_STATE_HOME": "xdg-state",  # default ~/.local/state
}

# `Settings` fields whose default is an absolute path that is NOT a live path of a host: the container image's own read-only folder.
NOT_A_LIVE_PATH = {
    "config_dir": "the image's /app/config/generic: a read-only folder of the container, absent on a host"
}


# CL-727: `Settings` fields that hold a path and are NOT in SAFE_PATHS, each with its reason. For these an EMPTY path (or None) is the default and means OFF (`web_dir`: the API serves no web;
# the jobs and command files and the tool: not the desktop app; the backup proof and the service folders: not the service profile), and the code asks `== Path()`. A path under the temp
# folder would switch the mode ON and change what a test sees, so the safe value is UNSET: the variable is removed for the whole run (`conftest.pytest_sessionstart`, module fixtures
# included) and for each test, so a shell that exports one (a service install's folders, say) reaches no test and no child. A test that wants the mode sets the variable itself.
UNSET = {
    "CHL_WEB_DIR": "empty = the API serves no web; a path turns the static web on",
    "CHL_JOBS_STATUS_FILE": "empty = not the desktop app; a path turns the desktop routes on",
    "CHL_COMMAND_STATUS_FILE": "empty = not the desktop app",
    "CHL_COMMAND_TOOL": "empty = not the desktop app; a path makes its parent folders the app's data folder",
    "CHL_HAS_RUN_FILE": "empty = no note that crewhub ran here; a path makes a start write one",
    "CHL_BACKUP_PROOF_FILE": "empty = no proof given; the service profile refuses a migration without one",
    "CHL_SERVICE_DIR": "empty = not the service profile",
    "CHL_SERVICE_CONFIG_DIR": "empty = not the service profile (its keys live under it)",
    "CHL_SERVICE_RELEASE_DIR": "empty = the release folder is not named",
    "CHL_INITIAL_ADMIN_PASSWORD_FILE": "None = no initial password; any path makes the setup read that file",
    "CHL_DB_PATH": "empty = the database is derived from the safe state folder (`state_dir`); an inherited path would bypass that (a test of the derivation must see it empty)",
    "CHL_CONFIG_DIR": "the default is the image's read-only /app/config/generic (absent on a host, see NOT_A_LIVE_PATH); an inherited folder is read by setup, seed and the routes; a test that needs the repository's config names it itself",
}

# CL-727: `CHL_PLUGINS_DIR` is also unset for the whole run, but NOT per test: `no_plugins.py` sets it for the tests of a module that needs no plugin and takes it away again, and a
# per-test removal would eat that value. Unset, the plugins are the repository's own `plugins/` folder (read only); a shell value would have pointed every test at another folder
# and, being "already in the environment", switched the guard off.
UNSET_FOR_THE_RUN_ONLY = {
    "CHL_PLUGINS_DIR": "empty = the repository's plugins/ folder; the no-plugins guard sets it per test (tests/no_plugins.py)"
}

# CL-727 (review round 1): EVERY field of `Settings` that CAN HOLD A STRING (a `str`, a `Path`, an optional of those, a list or tuple of those; an annotation the test cannot classify counts as one that can)
# is in exactly ONE of the two lists below, and `test_child_env.py` fails for such a field that is in neither (or in both), so a string-valued path setting cannot be added unclassified. A bool, an int,
# a float or a fixed choice (`Literal`) cannot hold a path and is not listed. No guess by name. A PATH setting is covered by its variable: in `SAFE_PATHS` (a safe path), `UNSET` or `UNSET_FOR_THE_RUN_ONLY`
# (removed, with the reason). Nothing is left to a caller's shell: an inherited `CHL_DB_PATH` or `CHL_CONFIG_DIR` is removed like the others.
PATH_SETTINGS = (
    "state_dir",
    "db_path",
    "uploads_dir",
    "has_run_file",
    "config_dir",
    "plugin_secrets_key_file",
    "plugins_dir",
    "web_dir",
    "jobs_status_file",
    "command_status_file",
    "command_tool",
    "backup_proof_file",
    "service_dir",
    "service_config_dir",
    "service_release_dir",
    "socket_path",
    "initial_admin_password_file",
    "inventory_dirs",
)
NOT_PATH_SETTINGS = (
    "release_id",
    "install_id",
    "host",
    "public_url",
    "allowed_hosts",
    "allowed_origins",
    "world_origin",
    "allow_newer_schema",
    "consistency_reset_times",
    "owner_user_id",
    "lead_name",
    "lead_session",
)


# Variables whose mere PRESENCE switches a mode: removed for every test (a test that wants the mode sets it itself). `CHL_APP_DATA` puts the client in app mode.
MODE_SWITCHES = ("CHL_APP_DATA",)


def private_home(root: Path) -> Path:
    """The private HOME of the test whose temp folder is `root`: a SIBLING of it (`<name>-home`, in the same pytest temp tree), not a folder inside it, so a test that lists
    or compares its own temp folder never sees it."""
    return root.parent / f"{root.name}-home"


def unwritable_root(base: Path) -> Path:
    """CL-836: the folder every test's safe paths and HOME point under unless it asks for a private home: `<base>/no-home/never-made`, where `<base>/no-home` is made once,
    EMPTY and read-only, so `never-made` can never be made. A read under it finds nothing (the clean "not set up here"); a write under it fails at once, in the test that
    tried it, so no two tests can share a home by accident. A read-only folder does not stop root (a CI container, a self-hoster running as root): the write is TRIED, and
    when it succeeds this raises, and the session stops before any test runs. Nothing is silently writable. The folder must be made HERE (a folder that is already there
    raises: its contents and mode are not this function's), and only a refusal for the folder's permissions (EACCES, EPERM, EROFS) counts as "not writable": any other error
    (a full disk, a quota, an I/O error) is raised as it is, never read as a pass."""
    folder = base / "no-home"
    folder.mkdir()
    folder.chmod(0o555)
    probe = folder / "write-probe"
    try:
        probe.mkdir()
    except OSError as refused:
        if refused.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return folder / "never-made"
        raise
    probe.rmdir()
    raise RuntimeError(
        f"CL-836: {folder} is read-only and was written all the same (this process may be root): the tests' safe paths would be writable and shared by every test. "
        "Run the tests as an ordinary user; nothing was run."
    )


@functools.lru_cache(maxsize=1)
def _safe_values(root: Path, paths: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    """CL-923: the value of every name under this root, as text. Only the last root is kept: nearly every test asks for its worker's never-made folder."""
    return (
        *((name, str(root / relative)) for name, relative in paths),
        ("HOME", str(private_home(root))),
    )


def set_safe_defaults(
    monkeypatch: pytest.MonkeyPatch, root: Path, *, make_home: bool = True
) -> dict[str, str]:
    """Point every variable of `SAFE_PATHS` at a path under `root` (nothing is created), HOME at a private, EMPTY home that is created (code looks at its home: `lstat`, a
    folder strictly under it, so a missing one is a different answer), and remove the mode switches; returns what was set. Everything that is relative to HOME (the backup
    client's config and state, the Claude and Codex configuration and skill installs, the host client's `~/.local` folders, `lane-watch`'s `~` spool) follows it.
    `make_home=False` (CL-836: the autouse defaults under `unwritable_root`) points HOME at the same place and makes nothing."""
    set_to = dict(_safe_values(root, tuple(SAFE_PATHS.items())))
    if make_home:
        private_home(root).mkdir(exist_ok=True)
    for name, value in set_to.items():
        monkeypatch.setenv(name, value)
    for name in (*MODE_SWITCHES, *UNSET):
        monkeypatch.delenv(name, raising=False)
    return set_to
