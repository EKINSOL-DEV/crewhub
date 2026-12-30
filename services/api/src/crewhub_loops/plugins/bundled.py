"""CL-859 R1a: the bundled built-ins, and the one exemption the loader makes for them.

The built-in features are catalogued already (`domain/feature_inventory.py`), so the loader refuses
any plugin carrying the id of one (`reserved_id`). The packages shipped under those ids are the ONE
exception, and it is a closed list, not a pattern:

- the id is one of the names of `BUNDLED_BUILT_INS` (exact strings: no prefix, no other
  catalogue id);
- the folder is a real folder named like the id, directly inside the program's own `plugins/`
  directory, resolved from the installed package and NEVER from `CHL_PLUGINS_DIR` (an operator or
  a test can point that anywhere);
- the manifest is SDK 2 and the package equals the reviewed inventory entry of `bundled.json`: the
  version and a SHA-256 over EVERY file of the package (its executable content, not only
  `plugin.json`), which ships next to the folders. An old package with an unchanged manifest is
  refused.

A genuine built-in is imported as its OWN package, `crewhub_builtin_<id with underscores>`: its
folder is its search path and is NEVER put on `sys.path`, so a sibling module is reached only by a
relative import (`from . import helper`). An absolute `import helper` in a built-in fails loudly
(its own failure), and can never be served another plugin's top-level `helper`. Nothing of it
stays in `sys.modules` after a discard.

Anything short of that is judged as before: a refusal. An unreadable or malformed `bundled.json`
exempts nothing (fail closed). The threat model is honest mistakes, not hostile code."""

import ast
import functools
import hashlib
import importlib.metadata
import json
import logging
import sys
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.common import strip_control
from crewhub_loops.plugins.errors import PluginError

log = logging.getLogger(__name__)

BUNDLED_BUILT_INS: frozenset[str] = frozenset(
    {
        "automations",
        "deploy",
        "milestones",
        "release-report",
        "releases",
        "scheduled-tasks",
        "watchdog-nudge",
    }
)
# The built-ins whose package the loader REQUIRES (§1.3, L5: absent without a removal record is a
# broken release and stops the start). No bundled decision is enforced during observation.
ENFORCED_BUNDLED: frozenset[str] = frozenset()
# The built-ins this program SHIPS (CL-859 W3d): each one says at every start, in one line, whether
# it is there and genuine (`report_shipped`). The operator's smoke reads these lines, so their texts
# are pinned by a test. A closed list: it grows with the package that ships.
SHIPPED_BUNDLED: frozenset[str] = frozenset(
    {
        "automations",
        "deploy",
        "milestones",
        "release-report",
        "releases",
        "scheduled-tasks",
        "watchdog-nudge",
    }
)
# CL-862: the lifecycles whose NEW work pauses while their own package is missing or did not start.
# What is under way, the history and the ways back do not ask (`domain/lifecycle.py`).
LIFECYCLES: frozenset[str] = frozenset(
    {
        "deploy",
        "releases",
        "milestones",
    }
)
# CL-854: a plugin asks this computer for a task only while a person's click runs. The one exception
# is the timer of our own Git, for these tasks (`timer_tasks`). It is in the inventory too, so that
# the package decides and not its name; it is no built-in and gets nothing else from it.
TIMER_TASKS: Mapping[str, frozenset[str]] = MappingProxyType(
    {"git": frozenset({"git.gh.commits", "git.gh.prs", "git.gh.issues", "git.gh.rate"})}
)
INVENTORY_FILE = "bundled.json"
# What Finder leaves in a folder that somebody opens on a Mac. This exact name, no pattern.
FINDER_FILE = ".DS_Store"
MAX_INVENTORY_BYTES = 64 * 1024
MAX_PACKAGE_FILES = 200
MAX_PACKAGE_BYTES = 4 * 1024 * 1024


def plugins_dir_for(module_file: Path) -> Path:
    """The program's `plugins/` folder, from where THIS module's file sits (a pure function of the
    path; no folder is looked for). Four layouts, none chosen by what exists on the machine:
    - the image and a source checkout run `<root>/services/api/src/crewhub_loops/...`:
      `<root>/plugins` (`/app/plugins` in the image);
    - a service release (`clients/service_release.py`) installs the wheel into `<release>/.venv`:
      `<release>/plugins`;
    - a source install (`scripts/install-source.sh`) installs it into `<source>/services/api/.venv`:
      `<source>/plugins`.
    A `.venv` ancestor counts only when the file sits under its `lib/*/site-packages`."""
    parts = module_file.parts
    if "site-packages" in parts:
        for venv in module_file.parents:
            if venv.name == ".venv" and parts[len(venv.parts) : len(venv.parts) + 1] == ("lib",):
                base = venv.parent
                if base.name == "api" and base.parent.name == "services":
                    base = base.parent.parent  # <source>/services/api/.venv
                return base / "plugins"
    return module_file.parents[5] / "plugins"


def program_plugins_dir() -> Path:
    """The program's own `plugins/` folder, from where the program itself runs: the desktop bundle's
    `resources/plugins` when frozen, else the folder `plugins_dir_for` derives from this file (that
    is `/app/plugins` in the image). Never a folder chosen by what else happens to exist on the
    machine."""
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        return Path(frozen).resolve() / "resources" / "plugins"
    return plugins_dir_for(Path(__file__).resolve())


def same_folder(a: Path, b: Path) -> bool:
    """The two paths are one folder (symlinks, `..` and relative spellings resolved); an unreadable
    path is not."""
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def trusted_root() -> Path | None:
    """The one folder a bundled built-in may live in, or None when there is none to trust: the
    program's plugins folder and its inventory must be real (a symlink is followed nowhere, so
    another installation's packages and inventory are never accepted)."""
    folder = program_plugins_dir()
    try:
        if folder.is_symlink() or not folder.is_dir() or folder.resolve() != folder.absolute():
            return None
        if (folder / INVENTORY_FILE).is_symlink():
            return None
    except OSError:
        return None
    return folder


def inventory(root: Path) -> dict[str, dict[str, Any]]:
    """The reviewed entries of `bundled.json`, by id, for the closed names only; `{}` when the
    file is missing, too big, not JSON, or not of the expected shape."""
    path = root / INVENTORY_FILE
    try:
        if path.is_symlink() or path.stat().st_size > MAX_INVENTORY_BYTES:
            return {}
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    entries = data.get("plugins") if isinstance(data, dict) and data.get("format") == 1 else None
    if not isinstance(entries, list):
        return {}
    found: dict[str, dict[str, Any]] = {}
    for entry in entries:
        plugin_id = entry.get("id") if isinstance(entry, dict) else None
        if (
            not isinstance(plugin_id, str)
            or plugin_id not in BUNDLED_BUILT_INS | TIMER_TASKS.keys()
            or plugin_id in found
            or not isinstance(entry.get("version"), str)
            or entry.get("sdk") != 2
            or not isinstance(entry.get("package_sha256"), str)
            or not _names(entry.get("files", []))
        ):
            return {}  # one bad, unknown, duplicate or incomplete entry: the file is not trusted
        found[plugin_id] = entry
    return found


def _names(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(name, str) for name in value)


def strange_files(folder: Path, manifest: PluginManifest) -> tuple[str, ...]:
    """What does not belong in a package of ours, when nothing else is wrong with it: without it
    the package is exactly the reviewed one. A whole strange folder is one name, with a `/` at the
    end. Empty for every other folder. `files` in the inventory is only for NAMING what is too much,
    never for trusting: `package_sha256` alone says whether a package is ours."""
    root = trusted_root()
    if root is None or not same_folder(folder, root / manifest.id):
        return ()
    entry = inventory(root).get(manifest.id)
    if entry is None or not entry.get("files"):
        return ()
    try:
        here = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if not p.is_dir()}
    except OSError:
        return ()
    strange = {name for name in here - set(entry["files"]) if Path(name).name != FINDER_FILE}
    whole = strange and package_sha256(folder, but=strange) == entry["package_sha256"]
    if not whole:
        return ()
    ours = {parent for name in entry["files"] for parent in PurePosixPath(name).parents}

    def shown(name: str) -> str:
        above = [p for p in PurePosixPath(name).parents if p not in ours]
        return f"{above[-1]}/" if above else name

    return tuple(sorted({strip_control(shown(name)) for name in strange}))


def package_sha256(folder: Path, *, but: Collection[str] = ()) -> str | None:
    """The SHA-256 of a package's whole content: for every regular file under the folder, in path
    order, its relative path and the hash of its bytes. `__pycache__` and `.pyc` files COUNT: the
    reviewed inventory is made from a clean tree, so a package with a cached file in it (which could
    be stale) is simply not genuine and gets no exemption. One file does not count: `FINDER_FILE`,
    which nothing loads or serves. None when the package holds a symlink or
    anything that is not a plain file or folder, is over the size limits, or cannot be read: such a
    package is never genuine. `but`: names to leave out, for `strange_files` alone."""
    digest = hashlib.sha256()
    total = 0
    try:
        paths = sorted(folder.rglob("*"))
        count = 0
        for path in paths:
            rel = path.relative_to(folder)
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                return None
            if path.is_dir() or path.name == FINDER_FILE or rel.as_posix() in but:
                continue
            data = path.read_bytes()
            count += 1
            total += len(data)
            if count > MAX_PACKAGE_FILES or total > MAX_PACKAGE_BYTES:
                return None
            digest.update(rel.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
    except OSError:
        return None
    return digest.hexdigest()


@functools.cache
def _allowed_top_level() -> frozenset[str]:
    """The top-level names an absolute import in a bundled package may name: the standard library,
    the program's own package, and what an installed distribution provides."""
    try:
        installed = set(importlib.metadata.packages_distributions())
    except Exception as exc:  # noqa: BLE001 - whatever the metadata says, it is a named refusal
        raise PluginError(
            f"the installed distributions could not be read ({type(exc).__name__}): a bundled"
            " built-in cannot be judged",
            reason="bundled_unreadable",
        ) from None
    return frozenset(sys.stdlib_module_names) | installed | {"crewhub_loops"}


def _dynamic_import_names(call: ast.Call) -> list[str] | None:
    """For a call of `__import__(...)` or `import_module(...)` (by any spelling: bare, or an
    attribute such as `importlib.import_module`): the absolute module name it imports, `[]` for a
    relative one (a literal `.name` WITH a package argument, or `__import__` with a literal
    `level` above 0) and for every other call; None when it imports by a name that is not a literal
    string (not decidable: fail closed)."""
    func = call.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
    if name not in ("__import__", "import_module"):
        return []
    first = (
        call.args[0]
        if call.args
        else next((k.value for k in call.keywords if k.arg == "name"), None)
    )
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return None
    if name == "import_module":
        has_package = len(call.args) > 1 or any(k.arg == "package" for k in call.keywords)
        return [] if first.value.startswith(".") and has_package else [first.value]
    level = (
        call.args[4]
        if len(call.args) > 4
        else next((k.value for k in call.keywords if k.arg == "level"), None)
    )
    if isinstance(level, ast.Constant) and isinstance(level.value, int) and level.value > 0:
        return []
    return [first.value]


def absolute_imports_known(folder: Path) -> bool:
    """A STATIC provenance rule, fail closed (CL-859 R1a): every level-0 import of every `.py` file
    of the package (`import x`, `from x import y`) names a top-level module that is standard
    library, `crewhub_loops`, or provided by an installed distribution. Anything else (a sibling
    imported as `import helper`, which only another plugin's `helper` could answer) means the
    package is not genuine: a built-in reaches its own modules with `from . import helper`. A file
    that does not parse is not genuine either."""
    allowed = _allowed_top_level()
    try:
        for path in sorted(folder.rglob("*.py")):
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                if isinstance(node, ast.Call):
                    dynamic = _dynamic_import_names(node)
                    if dynamic is None:
                        return False  # a call that imports by a name we cannot read
                    names = dynamic
                if any(n.partition(".")[0] not in allowed for n in names):
                    return False
    except (OSError, SyntaxError, ValueError):
        return False
    return True


def is_bundled(folder: Path, manifest: PluginManifest) -> bool:
    """True only for a genuine bundled built-in (see the module text). Reads the whole package once
    more to hash it."""
    if manifest.id not in BUNDLED_BUILT_INS:
        return False
    return _is_reviewed(folder, manifest) and absolute_imports_known(folder)


def python_cache(folder: Path) -> frozenset[str]:
    """What Python left in a package of `TIMER_TASKS`. It does not count there: an older version or
    a test can have left it, an update leaves it in place, and the loader never runs it."""
    try:
        return frozenset(
            p.relative_to(folder).as_posix()
            for p in folder.rglob("*")
            if "__pycache__" in p.relative_to(folder).parts
        )
    except OSError:
        return frozenset()


def timer_tasks(folder: Path, manifest: PluginManifest) -> frozenset[str]:
    """What the timer of this plugin may ask without a click: `TIMER_TASKS`, for the package that
    came with this program only, else nothing."""
    tasks = TIMER_TASKS.get(manifest.id)
    if tasks is None:
        return frozenset()
    if _is_reviewed(folder, manifest, but=python_cache(folder)):
        return tasks
    log.warning(
        "plugin %s: not the package that came with this version: its timer asks nothing",
        manifest.id,
    )
    return frozenset()


def _is_reviewed(folder: Path, manifest: PluginManifest, *, but: Collection[str] = ()) -> bool:
    """The folder is the program's own and holds exactly the package of the inventory."""
    if manifest.sdk != 2:
        return False
    if folder.name != manifest.id or folder.is_symlink():
        return False
    root = trusted_root()
    if root is None or folder.resolve() != root / manifest.id:
        return False
    entry = inventory(root).get(manifest.id)
    if entry is None or entry.get("version") != manifest.version or entry.get("sdk") != 2:
        return False
    digest = package_sha256(folder, but=but)
    return digest is not None and entry.get("package_sha256") == digest


@dataclass(frozen=True)
class Removal:
    """A LIVE removal record (§1.5): an admin removed this built-in on purpose."""

    plugin_id: str
    removed_by: str
    removed_at: str
    reason: str
    revision: int


def read_removals(db: Database) -> dict[str, Removal] | None:
    """None when the table could not be read; a dict (possibly empty) when it was.
    The live records of `bundled_removals`, by plugin id. FAILS CLOSED: a table that cannot be read
    removes nothing (a present package then loads, an absent one is fatal); a read failure never
    removes a built-in. Read BEFORE the package checks (the migrations ran before the plugins
    load)."""
    try:
        rows = db.query(
            "SELECT plugin_id, removed_by, removed_at, reason, revision FROM bundled_removals"
            " WHERE restored_at IS NULL"
        )
    except Exception:  # noqa: BLE001 - whatever the database says, nothing is removed
        log.warning("plugins: the bundled removal records could not be read; none is removed")
        return None
    return {
        str(r["plugin_id"]): Removal(
            str(r["plugin_id"]),
            str(r["removed_by"]),
            str(r["removed_at"]),
            str(r["reason"]),
            int(r["revision"]),
        )
        for r in rows
        if r["plugin_id"] in BUNDLED_BUILT_INS
    }


def require_present(
    found_ids: Collection[str],
    removed: Collection[str],
    enforced: Collection[str] | None = None,
) -> None:
    """L5 (§1.3) with the owner's exception (§1.5): an ENFORCED bundled built-in that was not found,
    with NO live removal record, is a broken release: stop the start naming it. A record makes
    absence a clean start. (A package that is present but broken already stopped the start in
    `discover_plugins`.)"""
    for plugin_id in sorted(ENFORCED_BUNDLED if enforced is None else enforced):
        if plugin_id not in found_ids and plugin_id not in removed:
            raise PluginError(
                f"plugin {plugin_id}: this program ships it, and it is not there: a broken release",
                reason="bundled_missing",
                plugin=plugin_id,
            )


@dataclass(frozen=True)
class BuiltinState:
    """One line of the health `builtins` list: `ok`, `removed` (an admin did it: who, when, why) or
    `unavailable` (it failed in its own import or `register(ctx)`; `reason` is the loader's fixed
    word)."""

    id: str
    state: str
    reason: str = ""
    removed_by: str = ""
    removed_at: str = ""

    def as_body(self) -> dict[str, str]:
        body = {"id": self.id, "state": self.state}
        for key, value in (
            ("reason", self.reason),
            ("removedBy", self.removed_by),
            ("removedAt", self.removed_at),
        ):
            if value:
                body[key] = value
        return body


def builtin_states(
    genuine: Collection[str], removed: dict[str, Removal], unavailable: dict[str, str]
) -> list[BuiltinState]:
    """The state of each bundled built-in this program carries or an admin removed, in id order. A
    built-in that is not shipped and not removed has no line (nothing to say)."""
    states: list[BuiltinState] = []
    for plugin_id in sorted(BUNDLED_BUILT_INS):
        if plugin_id in removed:
            r = removed[plugin_id]
            states.append(BuiltinState(plugin_id, "removed", r.reason, r.removed_by, r.removed_at))
        elif plugin_id in unavailable:
            states.append(BuiltinState(plugin_id, "unavailable", unavailable[plugin_id]))
        elif plugin_id in genuine:
            states.append(BuiltinState(plugin_id, "ok"))
    return states


def missing_lifecycles(directory: Path, genuine: Collection[str]) -> frozenset[str]:
    """The lifecycle packages this program ships that are not there. An operator's own plugins
    folder without them is no fault: the server keeps deciding by itself."""
    if same_folder(directory, program_plugins_dir()):
        return LIFECYCLES.difference(genuine)
    return frozenset()


def report_shipped(
    directory: Path,
    genuine: Collection[str],
    removed: Collection[str],
    unavailable: Collection[str],
) -> None:
    """ONE line per shipped built-in at the end of a start (logger `crewhub_loops.plugins.bundled`):
    INFO `built-in plugin <id>: ok (genuine)`, ERROR `built-in plugin <id>: missing
    (kind=bundled_missing)` or `built-in plugin <id>: unavailable (kind=discarded)`, INFO
    `built-in plugin <id>: removed (kind=removed)` when an admin removed it. The id and a fixed kind
    word only, no plugin text. Said only when the plugins folder IS the program's own: a test app or
    an operator's override folder is not the shipped release and stays quiet. (A package that is
    present but not genuine stopped the start, or was left out with its own loader line: then it is
    `missing` here.)"""
    if not same_folder(directory, program_plugins_dir()):
        return
    for plugin_id in sorted(SHIPPED_BUNDLED):
        if plugin_id in removed:
            log.info("built-in plugin %s: removed (kind=removed)", plugin_id)
        elif plugin_id in unavailable:
            log.error("built-in plugin %s: unavailable (kind=discarded)", plugin_id)
        elif plugin_id in genuine:
            log.info("built-in plugin %s: ok (genuine)", plugin_id)
        else:
            log.error("built-in plugin %s: missing (kind=bundled_missing)", plugin_id)
