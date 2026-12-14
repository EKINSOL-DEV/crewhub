"""The installation name shared by the host tools and watchers."""

import re
from collections.abc import Mapping
from pathlib import Path

DEFAULT_INSTANCE = "crewhub"


def instance_name(env: Mapping[str, str]) -> str:
    name = env.get("CHL_INSTANCE", DEFAULT_INSTANCE)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name):
        raise ValueError("CHL_INSTANCE must match ^[a-z0-9][a-z0-9-]{0,31}$")
    return name


def state_root(env: Mapping[str, str]) -> Path:
    """Only gate and export state follow the installation name."""
    return Path(env.get("HOME") or Path.home()) / ".local" / "state" / instance_name(env)
