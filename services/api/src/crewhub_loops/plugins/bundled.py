"""CL-859 R1a: the two BUNDLED BUILT-INS, and the one exemption the loader makes for them.

`release-report` and `watchdog-nudge` are ids the feature catalogue already uses for two built-in
features (`domain/feature_inventory.py`), so the loader refuses any plugin carrying one
(`reserved_id`). The two packages CL-859 ships under those ids are the ONE exception, and it is a
closed list, not a pattern:

- the id is one of the two names of `BUNDLED_BUILT_INS` (exact strings: no prefix, no other
  catalogue id);
- the folder is a real folder named like the id, directly inside the program's own `plugins/`
  directory, resolved from the installed package and NEVER from `CHL_PLUGINS_DIR` (an operator or
  a test can point that anywhere);
- the manifest is SDK 2 and equals the reviewed inventory entry of `bundled.json` (the version and
  the SHA-256 of the exact bytes of `plugin.json`), which ships next to the folders.

Anything short of that is judged as before: a refusal. An unreadable or malformed `bundled.json`
exempts nothing (fail closed). The threat model is honest mistakes, not hostile code."""

import hashlib
import json
from pathlib import Path
from typing import Any

from crewhub_loops.contracts.plugins import PluginManifest

BUNDLED_BUILT_INS: frozenset[str] = frozenset({"release-report", "watchdog-nudge"})
INVENTORY_FILE = "bundled.json"
MAX_INVENTORY_BYTES = 64 * 1024


def program_plugins_dir() -> Path:
    """The program's own `plugins/` folder: the image's, else the source tree's."""
    image = Path("/app/plugins")
    return image if image.is_dir() else Path(__file__).resolve().parents[5] / "plugins"


def trusted_root() -> Path:
    """The one folder a bundled built-in may live in, resolved (no symlink in the way)."""
    return program_plugins_dir().resolve()


def inventory(root: Path) -> dict[str, dict[str, Any]]:
    """The reviewed entries of `bundled.json`, by id, for the two closed names only; `{}` when the
    file is missing, too big, not JSON, or not of the expected shape."""
    path = root / INVENTORY_FILE
    try:
        if path.stat().st_size > MAX_INVENTORY_BYTES:
            return {}
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    entries = data.get("plugins") if isinstance(data, dict) and data.get("format") == 1 else None
    if not isinstance(entries, list):
        return {}
    found: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return {}  # one bad entry and the whole file is not trusted
        plugin_id = entry.get("id")
        if isinstance(plugin_id, str) and plugin_id in BUNDLED_BUILT_INS:
            found[plugin_id] = entry
    return found


def is_bundled(folder: Path, manifest: PluginManifest) -> bool:
    """True only for a genuine bundled built-in (see the module text). Reads `plugin.json` once
    more to hash it."""
    if manifest.id not in BUNDLED_BUILT_INS or manifest.sdk != 2:
        return False
    if folder.name != manifest.id or folder.is_symlink():
        return False
    root = trusted_root()
    if folder.resolve() != root / manifest.id:
        return False
    entry = inventory(root).get(manifest.id)
    if entry is None or entry.get("version") != manifest.version or entry.get("sdk") != 2:
        return False
    try:
        digest = hashlib.sha256((folder / "plugin.json").read_bytes()).hexdigest()
    except OSError:
        return False
    return entry.get("manifest_sha256") == digest
