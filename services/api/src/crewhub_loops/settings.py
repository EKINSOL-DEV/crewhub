"""Runtime settings, all from `CHL_*` environment variables."""

import json
import re
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from crewhub_loops.ids import OWNER_UNSET, PRINCIPAL_ID_RE

# CL-491 (the public URL, step 3): the DEFAULT of `public_url` and of `allowed_origins` is an
# origin that NAMES NOTHING: no browser can send an Origin with port 0, so a run that sets neither
# trusts no page at all, and its links name no reachable place. Every install road sets its own
# three values (production's overlay REQUIRES them from its env file; the service launcher and the
# desktop sidecar write their own loopback port); only a run that sets nothing (the tests, a dev
# run) gets this. The origin validator below allows port 0 on purpose
# (`_origins_are_plain_origins`: "0 too").
NAMES_NOTHING_ORIGIN = "http://127.0.0.1:0"


# CL-268: what a lead name and a lead session look like (the Settings fields and the
# arguments of `seed_all` are held to the same patterns).
LEAD_NAME_PATTERN = PRINCIPAL_ID_RE.pattern  # CL-646: an agent's name is written once, in `ids`
LEAD_SESSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


# CL-862: who decides for a built-in plugin, one setting each. compose.yaml passes them on and
# docs/plugins.md explains them; a test keeps the three the same.
PLUGIN_SWITCHES = (
    "automations_plugin",
    "scheduled_decider",
    "lifecycle_decider",
    "deploy_decider",
    "releases_decider",
    "milestones_decider",
    "builtin_nudges_decide",
    "watchdog_shadow",
    "builtin_report_decides",
    "builtin_report_shadow",
)


THE_THREE = ("deploy_decider", "releases_decider", "milestones_decider")

WORLD_ORIGIN_RE = re.compile(r"http://(127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}")


def normalise_origin(origin: str) -> str:
    """CL-677: THE normalising of a trusted Origin, shared by the settings (at load), the global
    guard (`HostOriginGuard`) and the owner's click (`cli_logins`): spaces around it and every
    trailing slash go, as the guard has always done."""
    return origin.strip().rstrip("/")


# CL-677: one trusted Origin. What is refused is what is DANGEROUS, not what is unusual: a scheme
# that is not lower-case http or https, `null`, `*` anywhere, a user (`@`), a path, a query, a
# fragment, whitespace or a control character, a port that is not digits up to 65535. A host is any
# non-empty run of letters, digits, `.`, `-` and `_` (a trailing dot is kept AS WRITTEN: it stays
# another origin than the one without it), or a bracketed IPv6 address.
PLAIN_ORIGIN_RE = re.compile(
    r"https?://(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::(?P<port>[0-9]{1,5}))?"
)
# What a refusal may SHOW of an entry (CL-677): its scheme and its host, `***@` for a login and
# `...` for anything after the host, and ONLY when the cut host is host-shaped and the entry holds
# no `@` after it; in every other case only the entry's position (the person can read their own
# env file). A pasted login may hold `/`, `?` or `#`: then the cut never looks like a host.
_SHOWN_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,15}://")
_SHOWN_HOST_RE = re.compile(r"(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")


def shown_origin(entry: str) -> str | None:
    """CL-677: an entry as a refusal may print it, or None (then only its position is named)."""
    scheme = _SHOWN_SCHEME_RE.match(entry)
    if scheme is None:
        return None
    after = entry[scheme.end() :]
    cut = min((i for i in (after.find(c) for c in "/?#") if i >= 0), default=len(after))
    authority, rest = after[:cut], after[cut:]
    _, login, host = authority.rpartition("@")
    if "@" in rest or _SHOWN_HOST_RE.fullmatch(host) is None:
        return None
    shown = f"{scheme[0]}{'***@' if login else ''}{host}{'...' if rest else ''}"
    return shown if len(shown) <= 120 else None


class Settings(BaseSettings):
    """`CHL_ALLOWED_HOSTS`/`CHL_ALLOWED_ORIGINS` take CSV or, when starting with `[`, a JSON array.

    `CHL_DB_PATH` defaults to `CHL_STATE_DIR/crewhub.db`.
    """

    # CL-677: `hide_input_in_errors`: a refused setting is named with its message, never with the
    # value it was given (a trusted Origin pasted with a password would otherwise reach the log;
    # pydantic offers this for the whole model only, so it holds for every setting)
    model_config = SettingsConfigDict(env_prefix="CHL_", extra="ignore", hide_input_in_errors=True)

    state_dir: Path = Path("/state")
    db_path: Path = Path()  # empty = derive from state_dir
    uploads_dir: Path = Path("/data/uploads")
    # CL-962: the note that crewhub ran here, outside the data folder: with it and without a
    # database nothing starts (`has_run.py`). Empty = no note; what a database left still counts.
    has_run_file: Path = Path()
    # CL-297 S2b: where the OS refuses the decode worker's memory limit (macOS), images are
    # REFUSED unless this is on. On: the parent reads the worker's resident size while a job
    # runs and kills it above its idle size + 1 GiB. Off by default: it is turned on for the
    # Mac app only after the Mac proof (mac-lab m2b-watchdog) exists. Linux has the OS limit.
    decode_watchdog: bool = False
    # CL-491: the seed folder. The default is the GENERIC seed in the image (`config/generic`:
    # nobody is seeded, the first admin is made at setup), a folder of no person and no
    # installation. An install that wants another seed names it in CHL_CONFIG_DIR (production's
    # overlay requires it; the service, the desktop app and the local overlay each set it). The
    # files the generic folder lacks (models, project types, ticket templates) are read from its
    # parent, as before (`domain/models.py`).
    config_dir: Path = Path("/app/config/generic")
    # CL-259 step 3: the 32-byte key of the plugin secrets, a file the operator places (compose
    # mounts it as a single-file secret, never the whole secrets directory). Only the path is a
    # setting.
    plugin_secrets_key_file: Path = Path("/run/secrets/plugin-secrets-key")
    plugins_dir: Path = (
        Path()
    )  # CL-259: empty = the image's /app/plugins, else the repo's plugins/ (CHL_PLUGINS_DIR)
    # CL-297 S1: a folder with the built web (index.html inside): the API then serves it itself
    # (read only, no nginx; `api/web_static.py`). Empty = off, as today.
    web_dir: Path = Path()
    # CL-297 S8: the file the desktop app's supervisor writes (`<data>/jobs-status.json`). Empty =
    # not the desktop app:
    # `GET /api/desktop/jobs` then says "not available". Only the shell's own sidecar sets it.
    jobs_status_file: Path = Path()
    # CL-332: what the app's `install-command` found at ~/.local/bin/crewhub
    # (`<data>/bin/command-status.json`), and the app's own link to its program
    # (`<data>/bin/crewhub-sidecar`) that the owner's yes runs. Empty = not the desktop app.
    command_status_file: Path = Path()
    command_tool: Path = Path()
    # CL-297 S9c: the shell's fact "this build has an update key" (`serve --updater on|off`):
    # the status page says so when it is off. "unknown" = not told (an API that is not the
    # desktop app's, or an older shell).
    desktop_updater: Literal["on", "off", "unknown"] = "unknown"
    # CL-536 slice 1: the SERVICE profile (crewhub as a user service, no Docker). Off on every
    # container install, which behaves as before: its own pre-deploy snapshot, no backup proof.
    # On: the migrator needs a fresh backup proof (`backup_gate.py`) and the server must be handed
    # the DB-owner lock by its launcher (`owner_lock.py`). Only the service's launcher sets these.
    service_profile: bool = False
    backup_proof_file: Path = Path()
    # CL-926: off = no copy of the database before a migration, for an install whose deploy or app
    # makes its own. The service profile never makes this one: it has the proof above.
    migration_copy: Literal["on", "off"] = "on"
    owner_lock_fd: int = -1
    # CL-536 slice 6: where this install keeps its program (`XD`, the releases and the `crewhub`
    # command's folder), its configuration and keys (`XC`, with `service.json` and `secrets/`),
    # and the status file of its three jobs. Only the launcher sets them, and only with the
    # service profile; they are what the service-only routes read (`service_profile.py`).
    service_dir: Path = Path()
    service_config_dir: Path = Path()
    # the release folder the launcher proved and started this server from
    # (its `clients/` holds the port guard the sharing routes use)
    service_release_dir: Path = Path()
    # who this process is, for the lock's sentence and `/api/health` (empty on the container road)
    release_id: str = ""
    install_id: str = ""
    socket_path: Path = Path("/run/crewhub-loops/api.sock")
    host: str = "127.0.0.1"
    port: int = 8000

    public_url: str = NAMES_NOTHING_ORIGIN
    allowed_hosts: Annotated[list[str], NoDecode] = [
        "localhost",
        "127.0.0.1",
        "api",
    ]
    allowed_origins: Annotated[list[str], NoDecode] = [NAMES_NOTHING_ORIGIN]
    # CL-494 step 4: the ONE origin CrewHub World's page may read the chat from, as the signed-in
    # person (`docs/proposals/crewhub-world-viewer-4-origin.md`). Empty = off. Exactly
    # `http://127.0.0.1:<port>`, `http://localhost:<port>` or `http://[::1]:<port>`; anything else
    # (a wildcard, a list, https, a remote host, no port, a path) stops the start.
    world_origin: str = ""

    cookie_secure: Literal["true", "false", "auto"] = "auto"
    default_theme: Literal["system", "light", "dark"] = "system"
    initial_admin_password_file: Path | None = None

    busy_timeout_ms: int = 5000

    # CL-313: requests per minute one READER key may make (every request counts, a refused one too)
    reader_requests_per_min: Annotated[int, Field(ge=1, le=600)] = 60
    # L1: the same for one VIEWER key. A page's snapshot is about five reads plus two to four per
    # project, and the stream's revalidation counts one a minute per open stream: 600 leaves room
    # for a snapshot every few seconds and still stops a runaway loop.
    viewer_requests_per_min: Annotated[int, Field(ge=1, le=600)] = 600

    # CL-292: the ONE allowance for a database newer than this program (a rollback). Exactly "1";
    # anything else is not set. Only compose.omarchy.yaml passes it into the container.
    allow_newer_schema: str = ""

    # Onboarding O2a: true opens first-start setup on a database that has agents, projects or
    # tickets but no user (the one case the migration cannot decide). Never needed on a fresh one.
    setup_allow_legacy: bool = False

    # Onboarding O1a: `gated` makes a FRESH bootstrap write `meta.dispatch_enabled = 0` (no delivery
    # rows until the owner opens it). Never read again: an existing database keeps its flag.
    dispatch_initial: Literal["open", "gated"] = "open"

    # CL-393: the usage reset moments (UTC `HH:MM`, comma separated) at which the ticket check also
    # runs, once at the moment and once `consistency_reset_lead_min` minutes before it. Empty (the
    # default) = hourly only.
    consistency_reset_times: str = ""
    consistency_reset_lead_min: Annotated[int, Field(ge=1, le=60)] = 5

    # Stall watchdog (CL-27, PLAN-crewhub-loops-watchdog §1.5). Minutes and seconds are ints >= 1.
    watchdog_mode: Literal["off", "observe", "nudge"] = "observe"
    watchdog_interval_s: Annotated[int, Field(ge=1)] = 120
    # CL-859 W3e: the shadow of the `watchdog-nudge` built-in compares its answers with core's and
    # records the comparison; it never acts. Read ONCE at start. Off until the coordinator's deploy
    # word; nothing reads it yet.
    watchdog_shadow: Literal["off", "on"] = "off"
    # CL-861: who judges a due slot of a scheduled task (`watchdog/scheduled_setup.py`), read ONCE
    # at start. `core` until the coordinator says so; `compare` logs where the plugin differs.
    scheduled_decider: Literal["core", "compare", "plugin"] = "core"
    # CL-860: who decides what the automation rules do. `off`: core. `compare`: core, and the
    # bundled plugin is asked after the commit. `on`: the bundled plugin, checked by core. Read ONCE
    # at start.
    automations_plugin: Literal["off", "compare", "on"] = "off"
    # CL-862: `plugin` hands the steps of Deploy, Releases and Milestones to their built-in
    # packages, all three or none (`plugins/lifecycle_setup.py`). Read ONCE at start.
    lifecycle_decider: Literal["core", "plugin"] = "core"
    # While core decides: `compare` logs where the built-in package of this one differs from core.
    deploy_decider: Literal["core", "compare"] = "core"
    releases_decider: Literal["core", "compare"] = "core"
    milestones_decider: Literal["core", "compare"] = "core"
    # CL-859: the same for the `release-report` built-in: each saved report is compared with what
    # the plugin would have written. It never writes a report. Read once at start.
    builtin_report_shadow: Literal["off", "on"] = "off"
    # CL-859: `on` hands the decisions of one feature to its built-in plugin; core's own rules for
    # it are then not used, and a plugin without a usable answer sends no nudge and leaves the
    # report due. One feature at a time, on the owner's word after its comparison. Read once at
    # start; a feature that is handed over is not compared any more.
    builtin_nudges_decide: Literal["off", "on"] = "off"
    builtin_report_decides: Literal["off", "on"] = "off"
    # W9: a restart whose last committed run is at most this old keeps the continuity (a deploy);
    # 0 = every restart clears it.
    watchdog_restart_grace_s: Annotated[int, Field(ge=0)] = 300
    stall_unattended_min: Annotated[int, Field(ge=1)] = 10
    stall_quiet_min: Annotated[int, Field(ge=1)] = 20
    stall_renudge_min: Annotated[int, Field(ge=1)] = 30
    stall_max_nudges: Annotated[int, Field(ge=1)] = 2
    stall_escalate_after_nudge_min: Annotated[int, Field(ge=1)] = 15
    stall_agent_cap_per_hour: Annotated[int, Field(ge=1)] = 3
    stall_tick_cap: Annotated[int, Field(ge=1)] = 5
    # CL-159: a blocker silences the stalled check only while it is not stalled itself and moved
    # within this many days
    stall_blocker_days: Annotated[int, Field(ge=1)] = 3
    snapshot_max_age_s: Annotated[int, Field(ge=1)] = 300  # also read by progress.py (W2a)
    postman_auto_enter: Literal["0", "1"] = "0"  # read by the client (§5.5); validated here

    # Agents Management (CL-41, PLAN-crewhub-loops-agents §2.1): the one person who may restart,
    # rename and confirm. The agents features stay off while this is not an enabled admin
    # (`domain/agent_validation.owner_problem`). CL-752: the built-in value names NO ONE
    # (`ids.OWNER_UNSET`, refused on every road that makes a principal): an install names its owner
    # at setup, on the host (`crewhub service owner`) or in `CHL_OWNER_USER_ID`.
    owner_user_id: Annotated[str, Field(pattern=PRINCIPAL_ID_RE.pattern)] = OWNER_UNSET
    # CL-327: the DESKTOP app only. Its sidecar sets this (`apps/desktop/sidecar/entry.py`
    # `serve_environment`) and nothing else does: no compose file, installer or document offers it
    # (a guard test reads them). When on, the owner id is the id of whoever completed first-run
    # setup (`meta.setup_completed_by`); `owner_user_id` above is only the placeholder before that.
    # Off (every server install): `owner_user_id` decides, exactly as before.
    owner_from_setup: bool = False
    # CL-268: what a database seeded FRESH from the GENERIC config calls its one lead (the
    # Inbox's lead, the crewhub lead) and which herdr session it lives in. Read once, by the seed
    # of a fresh database (`seed/config_loader.py`); a database that exists keeps what it has. A
    # name the system or the people keep for themselves is refused at start.
    lead_name: Annotated[str, Field(pattern=LEAD_NAME_PATTERN)] = "crewhub-lead"
    lead_session: Annotated[str, Field(pattern=LEAD_SESSION_PATTERN)] = "default"
    # The directories `crewhub-agents import-lanes` may read its three files from (CL-41 AG1b):
    # the mount of the container. It runs only inside docker (CL-446: no host path in the default);
    # another place is named in `CHL_INVENTORY_DIRS`, CSV or JSON.
    inventory_dirs: Annotated[list[str], NoDecode] = ["/inv"]

    @property
    def owner_chosen_at_setup(self) -> bool:
        """CL-327 / CL-536: the first account's id BECOMES the owner id. True for the desktop
        app (its own flag) and for the service profile, which does NOT copy the app's flag:
        the flag also switches on routes the service must not have, and the routes of both
        are decided by `service_profile.py`, never by this."""
        return self.owner_from_setup or self.service_profile

    @field_validator("allowed_hosts", "allowed_origins", "inventory_dirs", mode="before")
    @classmethod
    def _split_list(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                return json.loads(text)
            return [part.strip() for part in text.split(",") if part.strip()]
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _origins_are_plain_origins(cls, value: list[str]) -> list[str]:
        """CL-677: every trusted Origin, normalised as the guard normalises it (`normalise_origin`:
        spaces and trailing slashes go, so every value that loads today still loads), is then
        `http(s)://host[:port]` and nothing else. In the comma-separated form an empty field is
        dropped by the split, as always (it trusts nothing); an entry that EXISTS and is not a plain
        origin stops the start, naming the setting and the entry: one of only slashes (`/`: it
        normalised to "" in the guard's list), `null` (any case: it would trust every opaque origin
        a browser sends), `*`, a path, a query, a user, a fragment, a bad port, and in the JSON form
        an explicit empty or blank string. The list keeps the normalised values."""
        kept = []
        for number, raw in enumerate(value, 1):
            entry = normalise_origin(raw)
            found = PLAIN_ORIGIN_RE.fullmatch(entry)
            # the port: digits, at most 65535; 0 too (the desktop sidecar's tool modes load with
            # `http://127.0.0.1:0`, and no page can send an Origin with port 0)
            if found is None or int(found.group("port") or 0) > 65535:
                shown = shown_origin(entry)
                what = f"entry {number}" + ("" if shown is None else f" ({shown})")
                # the words avoid echoing anything an entry could hold: no value, only the rule
                raise ValueError(
                    f"CHL_ALLOWED_ORIGINS {what} is not an origin: write each entry as http://host "
                    "or https://host with an optional :port and nothing before or after it (no "
                    "empty entry, no null, no * or @, no / after the host, no ? or #)"
                )
            kept.append(entry)
        return kept

    @field_validator(*PLUGIN_SWITCHES, mode="before")
    @classmethod
    def _a_refused_switch_says_what_to_do(cls, value: object, info: ValidationInfo) -> object:
        field = cls.model_fields[str(info.field_name)]
        choices = get_args(field.annotation)
        if value == "plugin" and info.field_name in THE_THREE:
            raise ValueError(
                f"CHL_{str(info.field_name).upper()}: one of Deploy, Releases and Milestones alone"
                " cannot be handed to its package. CHL_LIFECYCLE_DECIDER=plugin hands over all"
                " three; take this one out where it was set"
            )
        if value not in choices:  # the value itself is not repeated
            raise ValueError(
                f"CHL_{str(info.field_name).upper()} can only be {' or '.join(choices)}."
                f" Correct it where it was set, or take it out there for {field.default}"
            )
        return value

    @field_validator("world_origin")
    @classmethod
    def _world_origin_is_one_loopback_origin(cls, value: str) -> str:
        value = value.strip()
        if value and WORLD_ORIGIN_RE.fullmatch(value) is None:
            raise ValueError(
                "CHL_WORLD_ORIGIN must be one origin: http://127.0.0.1:<port>, "
                "http://localhost:<port> or http://[::1]:<port> (no wildcard, list, path or https)"
            )
        if value and not 1 <= int(value.rsplit(":", 1)[1]) <= 65535:
            raise ValueError("CHL_WORLD_ORIGIN has a port outside 1..65535")
        return value

    @model_validator(mode="after")
    def _world_origin_is_not_an_allowed_origin(self) -> "Settings":
        # The allowed origins may write as the person; the world's origin may only read. One origin
        # in both lists would widen the world's page to everything, so the start is refused.
        if self.world_origin and self.world_origin in {
            normalise_origin(o) for o in self.allowed_origins
        }:
            raise ValueError(
                "CHL_WORLD_ORIGIN must not also be in CHL_ALLOWED_ORIGINS: the world's origin "
                "only reads"
            )
        return self

    @model_validator(mode="after")
    def _derive_db_path(self) -> "Settings":
        if self.db_path == Path():
            self.db_path = self.state_dir / "crewhub.db"
        return self

    @model_validator(mode="after")
    def _quiet_covers_unattended(self) -> "Settings":
        if self.stall_quiet_min < self.stall_unattended_min:
            raise ValueError("CHL_STALL_QUIET_MIN must be >= CHL_STALL_UNATTENDED_MIN")
        return self
