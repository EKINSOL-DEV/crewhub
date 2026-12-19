#!/usr/bin/env python3
"""CL-864 G3: the compatibility promise of the plugin API (the owner's answer to CL-852 Q1): within one major version of the hook API
(2.x), changes are ADDITIONS only, and a removal comes only after a deprecation that shipped in one full release.

    python3 -I scripts/check_plugin_api_compat.py              # compare docs/plugin-api/ with docs/plugin-api/released/ (check.sh)
    python3 -I scripts/check_plugin_api_compat.py --self-test  # every rule must refuse its planted break, on a fixture of its own

THE BASELINE is committed in `docs/plugin-api/released/`, because CI checks out one commit without tags. It holds EXACTLY one of:
- `bootstrap.json` alone, `{"bootstrap": true, "format": 1}`: no release has held docs/plugin-api/ yet; the check says so and passes;
- the three files of the last release: `hook-api.json`, `plugin-manifest.schema.json`, `deprecations.json`.
Anything else (no folder, an empty or partial one, an extra file, a file that is not strict JSON) is refused: deleting the baseline
never reads as a first release. THE TRUSTED PREVIOUS RELEASE is the BASE's released/, read from git (PLUGIN_API_BASE, else the merge
base with origin/develop); a base that cannot be read refuses. One exception: in CI (GITHUB_ACTIONS=true), whose checkout holds only
the head, an unreadable base is said loudly and the head's own released/ is used; the local merge check before every merge reads
the base and fails closed.
Once the base holds a release, the head may not go back to the marker, and the head's released/ may only be that release unchanged
or exactly the head's current files (a promotion in this branch); the current files are compared with the BASE's release.
A release replaces the baseline with `gen_plugin_docs.py --promote`, which checks the exact candidate bytes
(fresh, under the patterns and the ledger) and compares them with this baseline BEFORE it replaces anything, in one swap.

What the check refuses, comparing the current files (kept current by gen_plugin_docs.py) with the baseline:
- the hook API version went down (a lower major too), or the API changed without a higher version;
- a hook, an event, a command or a `ctx` name was removed, or a manifest field (top level or in a `$defs` object) was removed,
  UNLESS the BASELINE's `deprecations.json` listed it with a `since` no later than the baseline's version (it shipped in a release);
- an existing hook changed its kind, scope, result, firstresult or order, lost an argument, or went from called to declared only;
- an existing event changed where it shows or its payload;
- a job limit narrowed (a higher minimum, a lower maximum);
- the manifest got a new required field, an existing field's schema changed, or an object's own rules changed (only the
  `description` and `title` KEYWORDS are prose; a field that is named "title" is compared like any other);
- a deprecation list that is not a list of {"what", "name", "since"} entries with a known `what` and a valid `since`.
A higher major version (3.0.0) ends the 2.x promise: the check says so and passes; that change is a review decision.

`deprecations.json` (hand-written, reviewed like code) lies in the published folder, so gen_plugin_docs.py puts it and released/
under its patterns and its reviewed-text ledger. check.sh runs this check only after that generator passed, and this script's own
output never holds a text of the files either: a name is shown as its hash, a version only after it was validated, and a file that
cannot be read gives a fixed sentence. Every file is read strictly (no duplicate key, no symlink: plugin_api_files.py).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))  # -I leaves the script's folder out of the path

from plugin_api_files import Refused, links, read_json, sha, strict_loads  # noqa: E402

CURRENT = ROOT / "docs" / "plugin-api"
FILES = ("hook-api.json", "plugin-manifest.schema.json", "deprecations.json")
BOOTSTRAP = "bootstrap.json"
BOOTSTRAP_DATA = {"bootstrap": True, "format": 1}
SPEC_FIXED = ("kind", "scope", "result", "firstresult", "reverse")
EVENT_FIXED = ("in_admin_list", "in_feed", "payload")
WHAT = ("hook", "event", "command", "ctx", "manifest_field", "view", "view_field")
ANNOTATIONS = frozenset({"description", "title"})  # schema KEYWORDS that are prose
NAME_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions"})  # their keys are names, not keywords
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
END = "the plugin API breaks its 2.x promise (additions only; a removal only after a deprecation that shipped in a full release)"


def _n(name: Any) -> str:
    """A name as it may be printed: its hash (no text of a file is printed)."""
    return f"<sha256:{sha(str(name))[:16]}>"


def version(text: Any, label: str) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise Refused(f"{label}: a version that is not MAJOR.MINOR.PATCH")
    return int(match[1]), int(match[2]), int(match[3])


def _v(v: tuple[int, int, int]) -> str:
    return ".".join(map(str, v))  # a validated version: digits and dots only


def _split(text: str, sep: str) -> list[str]:
    """`text` split at the top-level `sep` only (not inside brackets)."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        depth += ch == "["
        depth -= ch == "]"
        if depth == 0 and text.startswith(sep, i):
            parts.append(text[start:i])
            start = i + len(sep)
    return parts + [text[start:]]


def _ntype(text: Any) -> str:
    """A published type text in ONE spelling, so a rewritten annotation is no change: spaces dropped,
    `Optional[X]` and `Union[A, B]` as `A|B`, the members of a union and of a `Literal` sorted, `None` last."""
    t = re.sub(r"\s+", "", str(text))
    if t.startswith("Optional[") and t.endswith("]"):
        t = t[len("Optional[") : -1] + "|None"
    if t.startswith("Union[") and t.endswith("]"):
        t = "|".join(_split(t[len("Union[") : -1], ","))
    members = _split(t, "|")
    if len(members) > 1:
        parts = [_ntype(p) for p in members]
        return "|".join(sorted(p for p in parts if p != "None") + (["None"] if "None" in parts else []))
    if t.startswith("Literal[") and t.endswith("]"):
        return "Literal[" + ",".join(sorted(_split(t[len("Literal[") : -1], ","))) + "]"
    return t


def _strip(node: Any, *, names: bool = False) -> Any:
    """A schema without its prose KEYWORDS. The keys of `properties`, `$defs` and the like are names and are all kept."""
    if isinstance(node, dict):
        if names:
            return {key: _strip(value) for key, value in node.items()}
        return {key: _strip(value, names=key in NAME_MAPS) for key, value in node.items() if key not in ANNOTATIONS}
    if isinstance(node, list):
        return [_strip(value) for value in node]
    return node


def deprecation_issues(entries: Any, own: tuple[int, int, int], label: str) -> list[str]:
    """What is wrong with a deprecation list read against its own hook API version (by entry number, never by text)."""
    if not isinstance(entries, list):
        return [f"{label}: not a list"]
    issues = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or set(entry) != {"what", "name", "since"}:
            issues.append(f"{label} entry {i}: not exactly what, name and since")
            continue
        if entry["what"] not in WHAT:
            issues.append(f"{label} entry {i}: an unknown what")
        if not isinstance(entry["name"], str) or not entry["name"]:
            issues.append(f"{label} entry {i}: no name")
        try:
            if version(entry["since"], label) > own:
                issues.append(f"{label} entry {i}: its since is later than the version of its own release")
        except Refused:
            issues.append(f"{label} entry {i}: its since is not MAJOR.MINOR.PATCH")
    return issues


def _view_breaks(old_api: dict[str, Any], new_api: dict[str, Any], removed: Callable[[str, set[str]], None]) -> list[str]:
    """The field shapes of the decision hooks' views (`views` of hook-api.json): additions only. A baseline without `views` holds
    none; once it has them, a render without them is a refusal (fail closed). Types are compared normalised."""
    old_views = old_api.get("views")
    if old_views is None:
        return []
    new_views = new_api.get("views")
    if not isinstance(old_views, dict) or not isinstance(new_views, dict):
        return ["the view shapes are no longer published (`views` is missing or not a map)"]
    out: list[str] = []
    removed("view", set(old_views) - set(new_views))
    for cls in sorted(set(old_views) & set(new_views)):
        o, n = old_views[cls], new_views[cls]
        if o["built_by"] != n["built_by"]:
            out.append(f"view {_n(cls)}: who builds it changed")
        removed("view_field", {f"{cls}.{f}" for f in set(o["fields"]) - set(n["fields"])})
        for name in sorted(set(o["fields"]) & set(n["fields"])):
            of, nf = o["fields"][name], n["fields"][name]
            if _ntype(of["type"]) != _ntype(nf["type"]):
                out.append(f"view {_n(cls)}: the type of a field changed")
            if not of["required"] and nf["required"]:
                out.append(f"view {_n(cls)}: a field became required")
        if n["built_by"] == "plugin":
            new_required = [f for f, spec in n["fields"].items() if f not in o["fields"] and spec["required"]]
            out.extend(f"view {_n(cls)}: a new required field on a view a plugin builds" for _ in new_required)
    return out


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], str]:
    """(breaks, note). `old` is the baseline, `new` the current files, each the three files' data under their names."""
    old_api, new_api = old["hook-api.json"], new["hook-api.json"]
    old_v, new_v = version(old_api["version"], "released/hook-api.json"), version(new_api["version"], "hook-api.json")
    old_issues = deprecation_issues(old["deprecations.json"], old_v, "released/deprecations.json")
    breaks = old_issues + deprecation_issues(new["deprecations.json"], new_v, "deprecations.json")
    if new_v[0] > old_v[0]:
        return breaks, f"the hook API major version went up ({_v(old_v)} -> {_v(new_v)}): the {old_v[0]}.x promise ends here"
    if new_v < old_v:
        breaks.append(f"the hook API version went down ({_v(old_v)} -> {_v(new_v)})")
    shipped = set() if old_issues else {(d["what"], d["name"]) for d in old["deprecations.json"]}

    def removed(what: str, names: set[str]) -> None:
        unlisted = sorted(name for name in names if (what, name) not in shipped)
        breaks.extend(f"{what} {_n(name)} was removed without a deprecation in a full release" for name in unlisted)

    old_specs = {s["name"]: s for s in old_api["specs"]}
    new_specs = {s["name"]: s for s in new_api["specs"]}
    removed("hook", set(old_specs) - set(new_specs))
    for name in sorted(set(old_specs) & set(new_specs)):
        o, n = old_specs[name], new_specs[name]
        breaks.extend(f"hook {_n(name)}: its {field} changed" for field in SPEC_FIXED if o[field] != n[field])
        lost = [a for a in o["args"] if a not in n["args"]]
        if lost:
            breaks.append(f"hook {_n(name)}: it no longer passes {len(lost)} of its arguments")
        if o["status"] == "called" and n["status"] != "called":
            breaks.append(f"hook {_n(name)}: it is no longer called")
    old_events = {e["type"]: e for e in old_api["events"]}
    new_events = {e["type"]: e for e in new_api["events"]}
    removed("event", set(old_events) - set(new_events))
    for name in sorted(set(old_events) & set(new_events)):
        o, n = old_events[name], new_events[name]
        breaks.extend(f"event {_n(name)}: its {field} changed" for field in EVENT_FIXED if o[field] != n[field])
    breaks.extend(_view_breaks(old_api, new_api, removed))
    removed("command", set(old_api["commands"]) - set(new_api["commands"]))
    removed("ctx", set(old_api["ctx"]) - set(new_api["ctx"]))
    old_jobs, new_jobs = old_api["job_limits"], new_api["job_limits"]
    breaks.extend(f"job limit {k!r} was raised" for k in ("min", "core_min") if new_jobs[k] > old_jobs[k])
    if new_jobs["max"] < old_jobs["max"]:
        breaks.append("job limit 'max' was lowered")

    old_schema, new_schema = old["plugin-manifest.schema.json"], new["plugin-manifest.schema.json"]
    # a field's name in deprecations.json: `title` at the top level, `Requires.hooks` inside a `$defs` object
    for prefix, where, o_obj, n_obj in [("", "plugin.json", old_schema, new_schema)] + [
        (f"{d}.", f"plugin.json $defs {_n(d)}", old_schema["$defs"][d], new_schema.get("$defs", {}).get(d, {}))
        for d in sorted(old_schema.get("$defs", {}))
    ]:
        o_props, n_props = o_obj.get("properties", {}), n_obj.get("properties", {})
        removed("manifest_field", {prefix + p for p in set(o_props) - set(n_props)})
        for prop in sorted(set(o_props) & set(n_props)):
            if _strip(o_props[prop]) != _strip(n_props[prop]):
                breaks.append(f"{where}: the field {_n(prop)} changed what it accepts")
        for prop in sorted(set(n_obj.get("required", [])) - set(o_obj.get("required", []))):
            breaks.append(f"{where}: the field {_n(prop)} became required")
        own = ("properties", "required", "$defs")
        if _strip({k: v for k, v in o_obj.items() if k not in own}) != _strip({k: v for k, v in n_obj.items() if k not in own}):
            breaks.append(f"{where}: its own rules changed (for example unknown fields)")

    if not breaks and _strip(old_api) != _strip(new_api) and new_v == old_v:
        breaks.append(f"the hook API changed but its version did not ({_v(new_v)}): an addition is a new minor version")
    return breaks, ""


def load_current(folder: Path) -> dict[str, Any]:
    return {name: read_json(folder / name, name) for name in FILES}


def _released(names: list[str], read: Callable[[str], Any], where: str) -> dict[str, Any] | None:
    """A released/ folder's state from its entry names: the three files (complete, strict), or None for exactly the marker."""
    if names == [BOOTSTRAP]:
        marker = read(BOOTSTRAP)
        if json.dumps(marker, sort_keys=True) != json.dumps(BOOTSTRAP_DATA, sort_keys=True):  # by type too: 1 is not true
            raise Refused(f"{where}{BOOTSTRAP}: not exactly the bootstrap marker")
        return None
    if names != sorted(FILES):
        raise Refused(f"{where}: holds neither the bootstrap marker alone nor exactly the three released files")
    return {name: read(name) for name in FILES}


def load_baseline(folder: Path) -> dict[str, Any] | None:
    """The head's released/ folder: the released files, or None for the explicit bootstrap marker. Anything else is refused."""
    if folder.is_symlink() or not folder.is_dir():
        raise Refused("released/: missing (before the first release it holds the bootstrap marker; deleting it is no first release)")
    return _released(sorted(p.name for p in folder.iterdir()), lambda n: read_json(folder / n, f"released/{n}"), "released/")


class BaseUnreadable(Refused):  # noqa: N818
    """The base commit or its released/ cannot be read from git."""


def base_entries(ref: str | None = None) -> dict[str, bytes] | None:
    """The BASE's released/ entries, read from git: the trusted previous release (None = the base has no released/ folder).
    The base is PLUGIN_API_BASE (a commit), or else the merge base with origin/develop. Anything that cannot be read raises
    BaseUnreadable: a hard failure, except in CI (`check`), where only the comparison with the base is skipped and said."""
    if ref is None and "PLUGIN_API_BASE" in os.environ:
        ref = os.environ["PLUGIN_API_BASE"]
        if not ref:
            raise Refused("PLUGIN_API_BASE is set but empty (no fallback: name the base commit)")
    ref = ref or _git("merge-base", "HEAD", "origin/develop").decode().strip()
    commit = _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()
    listing = _git("ls-tree", "-z", commit, "docs/plugin-api/released/").split(b"\0")
    entries = {}
    for line in filter(None, listing):
        meta, _tab, path = line.partition(b"\t")
        mode, kind, blob = meta.split(b" ")
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise Refused("the base's released/: holds a symlink or a folder")
        entries[path.decode().rsplit("/", 1)[1]] = _git("cat-file", "blob", blob.decode())
    return entries or None


def _git(*args: str) -> bytes:
    try:
        done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=False, timeout=30)  # noqa: S603, S607 (fixed git reads)
    except (OSError, subprocess.TimeoutExpired):
        done = None
    if done is None or done.returncode != 0:
        raise BaseUnreadable("the base commit cannot be read (fetch origin/develop, or set PLUGIN_API_BASE to a fetched commit)")
    return done.stdout


def check(
    current: Path = CURRENT,
    top: Path = ROOT,
    base: Callable[[], dict[str, bytes] | None] = base_entries,
    ci: bool | None = None,
) -> tuple[int, list[str]]:
    """(exit code, lines). Every line is a fixed sentence, a hash, a count or a validated version.

    The trusted previous release is the BASE's released/ (`base`), never only the head's: once the base holds a release, the head
    may not go back to the bootstrap marker, and the head's released/ may only be that release unchanged or exactly the head's
    current files (a promotion in this branch), which are then compared with the base's release like any change."""
    found = links(current, top)
    if found:
        return 1, [f"plugin API compatibility: refused: {len(found)} symlinks in docs/plugin-api/ (none is followed)"]
    ci = os.environ.get("GITHUB_ACTIONS") == "true" if ci is None else ci
    said: list[str] = []
    try:
        try:
            entries = base()
        except BaseUnreadable:
            if not ci:
                raise
            said = ["plugin API compatibility: NOTE: the base is not readable in CI (a one-commit checkout); compared with the head's"
                    " own released/ only. The local merge check before the merge compares with the base and fails closed."]
            entries = None
        head = load_baseline(current / "released")
        trusted = None if entries is None else _released(
            sorted(entries), lambda n: strict_loads(entries[n], f"the base's released/{n}"), "the base's released/"
        )
        if said:
            trusted = head
        now = load_current(current)
        now_v = version(now["hook-api.json"]["version"], "hook-api.json")
        if trusted is not None and head is None:
            return 1, [*said, "plugin API compatibility: refused: released/ went back to the bootstrap marker after a release", END]
        if head is not None and head != trusted and head != now:
            refusal = "plugin API compatibility: refused: released/ is neither the base's release nor the current files promoted"
            return 1, [*said, refusal, END]
        if trusted is None:
            issues = deprecation_issues(now["deprecations.json"], now_v, "deprecations.json")
            if issues:
                return 1, [*said, *issues, END]
            state = "no release yet (the bootstrap marker)" if head is None else "the first release is promoted in this branch"
            return 0, [*said, f"plugin API compatibility: {state}; the base has no release to compare with"]
        breaks, note = compare(trusted, now)
    except Refused as exc:
        return 1, [*said, f"plugin API compatibility: refused: {exc}"]
    except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        return 1, [*said, f"plugin API compatibility: refused: a file does not have the expected shape ({type(exc).__name__})"]
    if breaks:
        return 1, [*said, *breaks, END]
    if note:
        return 0, [*said, f"plugin API compatibility: {note}"]
    return 0, [*said, f"plugin API compatibility: {_v(now_v)} keeps every promise of the base's release"]


# -- the self-test: a fixture of its own (never the live files, whose deprecations could change what a case means) ----------------
def fixture() -> dict[str, Any]:
    spec = {
        "name": "zzhook1", "kind": "observe", "scope": "project", "result": None, "firstresult": False, "reverse": False,
        "args": ["zzarg1", "zzarg2"], "status": "called", "doc": "zz doc",
    }  # fmt: skip
    return {
        "hook-api.json": {
            "version": "2.1.0",
            "specs": [spec, dict(spec, name="zzhook2")],
            "events": [{"type": "zzevent.one", "in_admin_list": False, "in_feed": True, "payload": None}],
            "commands": ["zzcommand.one"],
            "ctx": ["zzctx1", "zzctx2"],
            "job_limits": {"min": 60, "core_min": 20, "max": 86400},
            "not_hooks": [],
            "views": {
                "ZzFact": {"built_by": "core", "fields": {"zza": {"type": "str | None", "required": True}, "zzb": {"type": "int", "required": False}}},
                "ZzAnswer": {"built_by": "plugin", "fields": {"zzc": {"type": "Literal['x', 'y']", "required": True}}},
            },
        },  # fmt: skip
        "plugin-manifest.schema.json": {
            "type": "object", "additionalProperties": False, "required": ["zzid"], "title": "zz", "description": "zz",
            "properties": {
                "zzid": {"type": "string", "maxLength": 40, "description": "zz"},
                "zzopt": {"type": "string"},
                "zznest": {"type": "object", "properties": {"title": {"type": "string", "maxLength": 10}}},
            },
            "$defs": {"ZzReq": {"type": "object", "properties": {"zzhooks": {"type": "string", "maxLength": 20}}}},
        },  # fmt: skip
        "deprecations.json": [],
    }


Change = Callable[[dict[str, Any], dict[str, Any]], Any]


def _cases() -> list[tuple[str, Change, str | None]]:
    """(label, change to (old, new) after new got a minor bump, the fixed words the refusal must hold; None = it must pass)."""

    def api(d: dict[str, Any]) -> dict[str, Any]:
        return d["hook-api.json"]

    def man(d: dict[str, Any]) -> dict[str, Any]:
        return d["plugin-manifest.schema.json"]

    def deps(d: dict[str, Any], what: str, name: str, since: str = "2.1.0", **extra: str) -> None:
        d["deprecations.json"] = [{"what": what, "name": name, "since": since, **extra}]

    def spec_field(f: str) -> Change:
        return lambda o, n: api(n)["specs"][0].update({f: "zzother"})

    def event_field(f: str) -> Change:
        return lambda o, n: api(n)["events"][0].update({f: "zzother"})

    removed = "was removed without a deprecation"
    accepts = "changed what it accepts"
    return [
        ("a hook removed", lambda o, n: api(n)["specs"].pop(0), removed),
        ("a deprecated hook removed", lambda o, n: (deps(o, "hook", "zzhook1"), api(n)["specs"].pop(0)), None),
        ("a deprecation only in the current list", lambda o, n: (deps(n, "hook", "zzhook1"), api(n)["specs"].pop(0)), removed),
        ("a baseline deprecation later than its release", lambda o, n: (deps(o, "hook", "zzhook1", "2.2.0"), api(n)["specs"].pop(0)),
         "later than the version of its own release"),
        ("a deprecation with a bad since", lambda o, n: deps(n, "hook", "zzhook2", "soon"), "since is not"),
        ("a deprecation with an unknown what", lambda o, n: deps(n, "widget", "zzhook2"), "unknown what"),
        ("a deprecation with an extra key", lambda o, n: deps(n, "hook", "zzhook2", why="zz"), "not exactly what, name and since"),
        ("a deprecated ctx name removed", lambda o, n: (deps(o, "ctx", "zzctx2"), api(n)["ctx"].pop()), None),
        ("a deprecated $defs field removed",
         lambda o, n: (deps(o, "manifest_field", "ZzReq.zzhooks"), man(n)["$defs"]["ZzReq"]["properties"].pop("zzhooks")), None),
        *[(f"a hook's {f} changed", spec_field(f), f"its {f} changed") for f in SPEC_FIXED],
        ("a hook argument lost", lambda o, n: api(n)["specs"][0].update(args=["zzarg1"]), "no longer passes 1 of its arguments"),
        ("a hook no longer called", lambda o, n: api(n)["specs"][0].update(status="declared_only"), "no longer called"),
        *[(f"an event's {f} changed", event_field(f), f"its {f} changed") for f in EVENT_FIXED],
        ("an event removed", lambda o, n: api(n)["events"].pop(0), "event <sha256:"),
        ("a command removed", lambda o, n: api(n)["commands"].pop(0), "command <sha256:"),
        ("a ctx name removed", lambda o, n: api(n)["ctx"].pop(0), "ctx <sha256:"),
        ("a job minimum raised", lambda o, n: api(n)["job_limits"].update(min=61), "'min' was raised"),
        ("a core minimum raised", lambda o, n: api(n)["job_limits"].update(core_min=21), "'core_min' was raised"),
        ("a job maximum lowered", lambda o, n: api(n)["job_limits"].update(max=86399), "'max' was lowered"),
        ("a manifest field removed", lambda o, n: man(n)["properties"].pop("zzopt"), "manifest_field <sha256:"),
        ("a $defs field removed", lambda o, n: man(n)["$defs"]["ZzReq"]["properties"].pop("zzhooks"), "manifest_field <sha256:"),
        ("a $defs field narrowed", lambda o, n: man(n)["$defs"]["ZzReq"]["properties"]["zzhooks"].update(maxLength=5), accepts),
        ("a field's type changed", lambda o, n: man(n)["properties"]["zzopt"].update(type="integer"), accepts),
        ("a nested field named title narrowed",
         lambda o, n: man(n)["properties"]["zznest"]["properties"]["title"].update(maxLength=5), accepts),
        ("a field became required", lambda o, n: man(n)["required"].append("zzopt"), "became required"),
        ("an object's own rule changed", lambda o, n: man(n).update(maxProperties=3), "its own rules changed"),
        ("the version went down", lambda o, n: api(n).update(version="2.0.9"), "version went down"),
        ("the major version went down", lambda o, n: api(n).update(version="1.9.0"), "version went down"),
        ("an addition without a new version",
         lambda o, n: (api(n).update(version="2.1.0"), api(n)["specs"].append(dict(api(n)["specs"][0], name="zznew"))),
         "its version did not"),
        ("a view removed", lambda o, n: api(n)["views"].pop("ZzFact"), "view <sha256:"),
        ("a deprecated view removed", lambda o, n: (deps(o, "view", "ZzFact"), api(n)["views"].pop("ZzFact")), None),
        ("a view field removed", lambda o, n: api(n)["views"]["ZzFact"]["fields"].pop("zzb"), "view_field <sha256:"),
        ("a deprecated view field removed",
         lambda o, n: (deps(o, "view_field", "ZzFact.zzb"), api(n)["views"]["ZzFact"]["fields"].pop("zzb")), None),
        ("a view field retyped", lambda o, n: api(n)["views"]["ZzFact"]["fields"]["zzb"].update(type="str"), "the type of a field changed"),
        ("an optional view field became required", lambda o, n: api(n)["views"]["ZzFact"]["fields"]["zzb"].update(required=True),
         "a field became required"),
        ("a new required field on a view a plugin builds",
         lambda o, n: api(n)["views"]["ZzAnswer"]["fields"].update(zzd={"type": "str", "required": True}),
         "a new required field on a view a plugin builds"),
        ("who builds a view changed", lambda o, n: api(n)["views"]["ZzFact"].update(built_by="plugin"), "who builds it changed"),
        ("views dropped after a baseline had them", lambda o, n: api(n).pop("views"), "no longer published"),
        ("a baseline without views, a render with them", lambda o, n: api(o).pop("views"), None),
        ("a type rewritten, the same type",
         lambda o, n: (api(n)["views"]["ZzFact"]["fields"]["zza"].update(type="Optional[str]"),
                       api(n)["views"]["ZzAnswer"]["fields"]["zzc"].update(type="Literal['y','x']")), None),
        ("a new optional field on a fact, a new view, a new optional answer field",
         lambda o, n: (api(n)["views"]["ZzFact"]["fields"].update(zzn={"type": "str", "required": True}),
                       api(n)["views"]["ZzAnswer"]["fields"].update(zzo={"type": "str", "required": False}),
                       api(n)["views"].update(ZzNew={"built_by": "core", "fields": {}})), None),
        ("a new hook (an addition)", lambda o, n: api(n)["specs"].append(dict(api(n)["specs"][0], name="zznew")), None),
        ("a new optional manifest field", lambda o, n: man(n)["properties"].update(zzNew={"type": "string"}), None),
        ("a field's description changed", lambda o, n: man(n)["properties"]["zzid"].update(description="zz other"), None),
        ("a higher major version with a removal", lambda o, n: (api(n).update(version="3.0.0"), api(n)["specs"].pop(0)), None),
    ]


def self_test() -> list[str]:
    """Every rule refuses its planted break with its own words, the allowed changes pass, no name of the fixture is ever printed,
    and the reader refuses a duplicate key, a symlink, a missing, partial or extra baseline and a changed bootstrap marker."""
    failures = []
    for label, change, expect in _cases():
        old, new = json.loads(json.dumps(fixture())), json.loads(json.dumps(fixture()))
        new["hook-api.json"]["version"] = "2.2.0"
        change(old, new)
        breaks, _note = compare(old, new)
        if expect is None and breaks:
            failures.append(f"self-test: {label}: expected a pass, got {len(breaks)} refusals")
        if expect is not None and not any(expect in b for b in breaks):
            failures.append(f"self-test: {label}: expected a refusal with {expect!r}")
        if any("zz" in b.lower() for b in breaks):
            failures.append(f"self-test: {label}: a refusal printed a name of the file")
    try:
        strict_loads(b'{"a": {"b": 1, "b": 2}}', "x")
        failures.append("self-test: a duplicate nested key was read")
    except Refused:
        pass
    return failures + _self_test_files() + _self_test_env()


def _self_test_env() -> list[str]:
    """CI is GITHUB_ACTIONS=true and nothing else, and an empty PLUGIN_API_BASE refuses in CI too (it is not an unreadable base)."""
    failures = []
    saved = {key: os.environ.get(key) for key in ("GITHUB_ACTIONS", "PLUGIN_API_BASE")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)
            cur = top / "plugin-api"
            _write(cur, fixture())
            _write(cur / "released", {BOOTSTRAP: BOOTSTRAP_DATA})

            def gone() -> dict[str, bytes] | None:
                raise BaseUnreadable("the base commit cannot be read")

            for value, rc in (("true", 0), ("1", 1), ("TRUE", 1), ("", 1), (None, 1)):
                os.environ.pop("GITHUB_ACTIONS", None)
                if value is not None:
                    os.environ["GITHUB_ACTIONS"] = value
                if check(cur, top, gone)[0] != rc:
                    failures.append(f"self-test: GITHUB_ACTIONS={value!r}: expected exit {rc} for an unreadable base")
            os.environ["GITHUB_ACTIONS"] = "true"
            os.environ["PLUGIN_API_BASE"] = ""
            if check(cur, top)[0] != 1:
                failures.append("self-test: an empty PLUGIN_API_BASE was accepted in CI")
    finally:
        for key, value in saved.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
    return failures


def _write(folder: Path, data: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, value in data.items():
        (folder / name).write_text(json.dumps(value), encoding="utf-8")


def _self_test_files() -> list[str]:
    """The baseline rules on a throwaway tree (under the run's TMPDIR): each state gives the expected exit and no text of a file."""
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp)
        cur = top / "plugin-api"
        rel = cur / "released"
        _write(cur, fixture())

        def unreadable() -> dict[str, bytes] | None:
            raise BaseUnreadable("the base commit cannot be read")

        def expect(label: str, rc: int, base: dict[str, Any] | None = None, *, ci: bool = False, gone: bool = False) -> None:
            raw = None if base is None else {name: json.dumps(value).encode() for name, value in base.items()}
            got, lines = check(cur, top, unreadable if gone else (lambda: raw), ci)
            if got != rc:
                failures.append(f"self-test: {label}: expected exit {rc}, got {got}")
            if gone and ci and sum("NOTE: the base is not readable in CI" in line for line in lines) != 1:
                failures.append(f"self-test: {label}: CI did not say the skipped comparison exactly once")
            if any("zz" in line.lower() for line in lines):
                failures.append(f"self-test: {label}: a line printed a text of the files")

        expect("no released folder", 1)
        _write(rel, {BOOTSTRAP: BOOTSTRAP_DATA})
        expect("the bootstrap marker", 0)
        _write(rel, {BOOTSTRAP: {"bootstrap": True, "format": 2}})
        expect("a changed bootstrap marker", 1)
        (rel / BOOTSTRAP).unlink()
        expect("an empty released folder", 1)
        _write(rel, fixture())
        expect("a complete baseline equal to the current files", 0)
        _write(rel, {BOOTSTRAP: BOOTSTRAP_DATA})
        expect("a baseline and the bootstrap marker together", 1)
        (rel / BOOTSTRAP).unlink()
        (rel / "deprecations.json").unlink()
        expect("a partial baseline", 1)
        (rel / "deprecations.json").write_bytes(b"[], []")
        expect("a baseline file that is not JSON", 1)
        (rel / "deprecations.json").write_bytes(b'[{"what": "hook", "what": "ctx", "name": "zzctx1", "since": "2.1.0"}]')
        expect("a duplicate key in the baseline", 1)
        (rel / "deprecations.json").write_text("[]", encoding="utf-8")
        (rel / "hook-api.json").unlink()
        (rel / "hook-api.json").symlink_to(cur / "hook-api.json")
        expect("a symlinked baseline file", 1)
        (rel / "hook-api.json").unlink()
        _write(rel, {"hook-api.json": fixture()["hook-api.json"]})
        expect("the baseline restored", 0)
        api = fixture()["hook-api.json"]
        (cur / "hook-api.json").write_text(json.dumps({**api, "specs": api["specs"][1:], "version": "2.2.0"}), encoding="utf-8")
        expect("a hook removed against the base's release", 1, fixture())
        (cur / "hook-api.json").write_text(json.dumps(api), encoding="utf-8")
        expect("the base's release, unchanged in the head", 0, fixture())
        expect("the base holds only the bootstrap marker", 0, {BOOTSTRAP: BOOTSTRAP_DATA})
        for name in FILES:
            (rel / name).unlink()
        _write(rel, {BOOTSTRAP: BOOTSTRAP_DATA})
        expect("back to the bootstrap marker after the base's release", 1, fixture())
        expect("the bootstrap marker while the base has no release", 0)
        _write(rel, {BOOTSTRAP: {"bootstrap": 1, "format": 1}})
        expect("a marker whose true is the number 1", 1)
        (rel / BOOTSTRAP).unlink()
        breaking = {**fixture(), "hook-api.json": {**api, "specs": api["specs"][1:], "version": "2.2.0"}}
        _write(cur, breaking)
        _write(rel, breaking)
        expect("the base's release replaced by a breaking candidate", 1, fixture())
        expect("a first release promoted in the branch (the base has none)", 0)
        _write(rel, fixture())
        expect("a released/ that is neither the base's release nor the current files", 1)
        _write(cur, fixture())
        # an unreadable base: locally a hard failure; in CI only the comparison with the base is skipped, every other rule holds
        expect("an unreadable base, locally", 1, gone=True)
        expect("an unreadable base in CI, the head's own release kept", 0, gone=True, ci=True)
        _write(cur, breaking)
        expect("an unreadable base in CI, a break against the head's own release", 1, gone=True, ci=True)
        _write(cur, fixture())
        (rel / "deprecations.json").write_bytes(b'[{"what": "hook", "what": "ctx", "name": "zzctx1", "since": "2.1.0"}]')
        expect("an unreadable base in CI, a duplicate key in released/", 1, gone=True, ci=True)
        (rel / "deprecations.json").write_text("[]", encoding="utf-8")
        for name in FILES:
            (rel / name).unlink()
        expect("an unreadable base in CI, an empty released/", 1, gone=True, ci=True)
        _write(rel, {BOOTSTRAP: BOOTSTRAP_DATA})
        expect("an unreadable base in CI, the bootstrap marker", 0, gone=True, ci=True)
        (cur / "deprecations.json").write_text(json.dumps([{"what": "hook", "name": "zzhook1", "since": "soon"}]), encoding="utf-8")
        expect("an unreadable base in CI, a bad deprecation", 1, gone=True, ci=True)
        (cur / "deprecations.json").write_text("[]", encoding="utf-8")
        (rel / BOOTSTRAP).unlink()
        _write(rel, fixture())
        (cur / "extra").symlink_to(top)
        expect("a symlink anywhere in the folder", 1)
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", action="store_true", help="prove every rule on planted breaks (a fixture of its own)")
    args = parser.parse_args()
    failures = self_test()
    if failures or args.self_test:
        print("\n".join(failures) if failures else "plugin API compatibility: self-test passed")
        return 1 if failures else 0
    rc, lines = check()
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
