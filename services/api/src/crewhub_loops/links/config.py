"""`config/links.yaml` and the project keys: the lists that link patterns and the fetcher depend on.

`links.yaml` (T1 reads `linear.team_keys` from the same file, so its shape is fixed):

    linear: {team_keys: [ABC], workspace: <a workspace slug>}
    secrets_dir: /run/secrets
    fetch_timeout_seconds: 5
    fetch_retries: 1
    stale_after_hours: 6

Ticket-key prefixes are the project keys of the `projects` table (set at `setup()`, refreshed on
every change); the
YAML is not read for them.

CL-491.2 (PR-0b): the Linear team keys and the workspace are a HOST's own, never a value that
ships: the repository's links.yaml names neither and the code has no default. A host sets them in
its environment (`CHL_LINEAR_TEAMS`, comma-separated, and `CHL_LINEAR_WORKSPACE`; each wins over
the file when not empty) or in its own links.yaml. A bare key (`ABC-1`) becomes a Linear link only
when BOTH are set: without a workspace there is no correct address for it, so it is not linked at
all (never a guessed one). A full linear.app issue URL is always a Linear link.

CHL_OUTLINE_HOST is environment-only. An absent or invalid hostname disables Outline.
Punycode labels (xn--) are unsupported.
"""

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

_KEY = re.compile(r"^[A-Z][A-Z0-9]{1,7}$")
_WORKSPACE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _outline_host(raw: str | None) -> str | None:
    if not raw or len(raw) > 253 or not raw.isascii():
        return None
    host = raw.lower()
    labels = host.split(".")
    if len(labels) < 2 or not re.fullmatch(r"[a-z]{2,63}", labels[-1]):
        return None
    if any(label.startswith("xn--") or not _HOST_LABEL.fullmatch(label) for label in labels):
        return None
    return host


@dataclass(frozen=True)
class LinksConfig:
    linear_teams: tuple[str, ...] = ()  # the host's own (CL-491.2): none by default
    # Linear workspace slug: bare keys (`ABC-1`) link to https://linear.app/<workspace>/issue/ABC-1;
    # None: bare keys are not linked (see the module text)
    linear_workspace: str | None = None
    ticket_prefixes: tuple[
        str, ...
    ] = ()  # the project keys, set at start and after every change (LinksService)
    secrets_dir: Path = Path("/run/secrets")
    fetch_timeout_seconds: float = 5.0
    fetch_retries: int = 1
    stale_after_hours: float = 6.0
    outline_host: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "outline_host", _outline_host(self.outline_host))

    def with_ticket_prefixes(self, keys: list[str]) -> "LinksConfig":
        """The prefixes are exactly the (valid) project keys, archived projects included."""
        return replace(self, ticket_prefixes=tuple(sorted({k for k in keys if _KEY.match(k)})))


def _read(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"{path.name}: expected a mapping")
    return loaded


def _keys(raw: object, name: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw or not all(isinstance(k, str) for k in raw):
        raise ValueError(f"links.yaml: {name} must be a non-empty list of keys")
    for key in raw:
        if not _KEY.match(key):
            raise ValueError(f"links.yaml: bad key {key!r} in {name}")
    return tuple(raw)


def env_team_keys() -> tuple[str, ...] | None:
    """`CHL_LINEAR_TEAMS` (comma-separated keys), or None when it is unset or empty; a bad key is a
    ValueError naming the variable."""
    raw = os.environ.get("CHL_LINEAR_TEAMS", "").strip()
    if not raw:
        return None
    keys = [k.strip() for k in raw.split(",")]
    if not all(_KEY.match(k) for k in keys):
        raise ValueError("CHL_LINEAR_TEAMS: a comma-separated list of team keys (ABC, XY2)")
    return tuple(keys)


def load_config(config_dir: Path) -> LinksConfig:
    """Read `<config_dir>/links.yaml` (never `projects.yaml`); a missing file = defaults.
    CL-491.2 (PR-0b): `CHL_LINEAR_TEAMS` and `CHL_LINEAR_WORKSPACE` (not empty) win over the file;
    the repository's file names neither (see the module text)."""
    data = _read(config_dir / "links.yaml")
    base = LinksConfig()
    linear = data.get("linear") or {}
    if not isinstance(linear, dict):
        raise ValueError("links.yaml: linear must be a mapping")
    workspace = os.environ.get("CHL_LINEAR_WORKSPACE") or linear.get("workspace")
    if workspace is not None and not _WORKSPACE.match(str(workspace)):
        raise ValueError("links.yaml: bad linear.workspace (or CHL_LINEAR_WORKSPACE)")
    secrets_dir = os.environ.get("CHL_LINKS_SECRETS_DIR") or data.get("secrets_dir")
    teams = env_team_keys()
    if teams is None and "team_keys" in linear:
        teams = _keys(linear["team_keys"], "linear.team_keys")
    cfg = LinksConfig(
        linear_teams=base.linear_teams if teams is None else teams,
        linear_workspace=None if workspace is None else str(workspace),
        outline_host=os.environ.get("CHL_OUTLINE_HOST"),
        secrets_dir=Path(str(secrets_dir)) if secrets_dir else base.secrets_dir,
        fetch_timeout_seconds=float(str(data.get("fetch_timeout_seconds", 5))),
        fetch_retries=int(str(data.get("fetch_retries", 1))),
        stale_after_hours=float(str(data.get("stale_after_hours", 6))),
    )
    return cfg
