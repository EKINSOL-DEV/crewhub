#!/usr/bin/env python3
"""CL-864 G3: the compatibility promise of the plugin API (the owner's answer to CL-852 Q1): within one major version of the hook API
(2.x), changes are ADDITIONS only, and a removal comes only after a deprecation that shipped in one full release.

    python3 -I scripts/check_plugin_api_compat.py              # compare docs/plugin-api/ with docs/plugin-api/released/ (check.sh)
    python3 -I scripts/check_plugin_api_compat.py --self-test  # every rule must refuse its planted break, on a fixture of its own
    python3 -I scripts/check_plugin_api_compat.py --release    # for a release: the baseline is made, of exactly these files, and it bites

THE BASELINE is committed in `docs/plugin-api/released/`, because CI checks out one commit without tags. It holds EXACTLY one of:
- `bootstrap.json` alone, `{"bootstrap": true, "format": 1}`: no release has held docs/plugin-api/ yet; the check says so and passes;
- the three files of the last release: `hook-api.json`, `plugin-manifest.schema.json`, `deprecations.json`.
Anything else (no folder, an empty or partial one, an extra file, a file that is not strict JSON) is refused: deleting the baseline
never reads as a first release. THE TRUSTED PREVIOUS RELEASE is the BASE's released/, read from git (PLUGIN_API_BASE, else the merge
base with origin/develop); a base that cannot be read refuses. One exception: in CI (GITHUB_ACTIONS=true), whose checkout holds only
the head, an unreadable base is said loudly and the head's own released/ is used; the local merge check before every merge reads
the base and fails closed.
NOT COMPARED (exit 3, never 0): without PLUGIN_API_BASE this check cannot know the trusted release when the base cannot be read, or when
an earlier commit of this branch promoted a release that develop does not hold yet. The current files are still held against that
earlier release, and a break is refused. Any other released/ that is not the base's stays refused, and so does everything once
PLUGIN_API_BASE is set (the check before a merge always sets it), with ONE exception. A RELEASE BRANCH COMES BACK (`brought_back`): the
commit that is checked merges a branch into exactly PLUGIN_API_BASE, and at the tip of that branch released/ was exactly its own
current files. That list may then be older than the current files: it must keep the promise to the base's release, and the current files
the promise to that list. In every other place it stays refused.
Once the base holds a release, the head may not go back to the marker, and the head's released/ may only be that release unchanged
or exactly the head's current files (a promotion in this branch); the current files are compared with the BASE's release.
A release replaces the baseline with `gen_plugin_docs.py --promote`, which checks the exact candidate bytes
(fresh, under the patterns and the ledger) and compares them with this baseline BEFORE it replaces anything, in one swap.
A RELEASE WITHOUT ITS BASELINE is refused (CL-905): with `--release`, and by itself in CI on a pull request into main, released/
must be exactly the current files, never the marker or an older release. That step also takes every published name out of the real
baseline, one at a time, and each removal must be refused (`unguarded`); `--promote` does the same before it writes anything.

THE NUMBER GOES UP WITH EVERY ADDITION (`raised`): the current files are also compared with the BASE's own current files. Something
added (a name, an argument, a field, or anything that accepts more than before) asks the big step in the same pull request, 2.11.0 to 2.12.0. Any other change of
the API asks at least the small step, 2.11.0 to 2.11.1: the text of a hook, or a name that was never released and goes away. The prose
of plugin.json and another spelling of the same type ask nothing, as in the comparison with the release.

What the check refuses, comparing the current files (kept current by gen_plugin_docs.py) with the baseline:
- the hook API version went down (a lower major too), or the API changed without a higher version;
- a hook, an event, a command or a `ctx` name was removed, or a manifest field (top level or in a `$defs` object) was removed,
  UNLESS the BASELINE's `deprecations.json` listed it with a `since` no later than the baseline's version (it shipped in a release);
- an existing hook changed its kind, scope, result, firstresult or order, lost an argument, or went from called to declared only;
- an existing event changed where it shows or its payload;
- a job limit narrowed (a higher minimum, a lower maximum);
- the manifest got a new required field, an existing field's schema changed, or an object's own rules changed (only the
  `description` and `title` KEYWORDS are prose; a field that is named "title" is compared like any other);
  TWO changes of an existing field are additions and pass (CL-942, `_only_wider`): a list of allowed values that kept every value and
  got longer, and a maximum that went up or away. Every other change of a field stays refused, also one that accepts more;
- a deprecation list that is not a list of {"what", "name", "since"} entries with a known `what` and a valid `since`.
A higher major version (3.0.0) ends the 2.x promise: the check says so and passes; that change is a review decision.

`deprecations.json` (hand-written, reviewed like code) lies in the published folder, so gen_plugin_docs.py puts it and released/
under its patterns and its reviewed-text ledger. check.sh runs this check only after that generator passed, and this script's own
output never holds a text of the files either: a name is shown as its hash, a version only after it was validated, and a file that
cannot be read gives a fixed sentence. Every file is read strictly (no duplicate key, no symlink: plugin_api_files.py).
"""

import argparse
import ast
import contextlib
import copy
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping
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
MAXIMA = frozenset({"maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties"})
TURNED = frozenset({"not", "if", "then", "else", "oneOf", "contains", "dependentSchemas"})  # under these, accepting more can refuse more
NAME_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions"})  # their keys are names, not keywords
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
PROMOTE = "run `cd services/api && uv run python ../../scripts/gen_plugin_docs.py --promote` and commit released/"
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


_SPELLED = {"List": "list", "Dict": "dict", "Tuple": "tuple", "Set": "set", "FrozenSet": "frozenset", "Type": "type"}
_PREFIXES = ("typing.", "typing_extensions.", "collections.abc.")
_MAX_TYPE_CHARS = 1000
_MAX_TYPE_DEPTH = 24


def _tparse(text: str) -> ast.expr:
    if len(text) > _MAX_TYPE_CHARS:
        raise Refused("a type text that is too long")
    try:
        return ast.parse(text.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise Refused("a type text that cannot be read") from None


def _tname(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_tname(node.value)}.{node.attr}"
    raise Refused("a type text that cannot be read")


def _tbase(node: ast.expr) -> str:
    name = _tname(node)
    # typing.Set is the concrete set. The abstract interface is a different contract.
    if name == "collections.abc.Set":
        return name
    for prefix in _PREFIXES:
        if name.startswith(prefix):
            name = name[len(prefix) :]
    return _SPELLED.get(name, name)


def _targs(node: ast.Subscript) -> list[ast.expr]:
    return list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]


def _tliterals(node: ast.Subscript, depth: int) -> set[str]:
    """The values of a `Literal[...]`, exactly as written (`repr` of the value): never trimmed, never split at a comma."""
    if depth > _MAX_TYPE_DEPTH:
        raise Refused("a type text nested too deep")
    out: set[str] = set()
    for arg in _targs(node):
        if isinstance(arg, ast.Subscript) and _tbase(arg.value) == "Literal":
            out |= _tliterals(arg, depth + 1)
            continue
        try:
            value = ast.literal_eval(arg)
        except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError, ArithmeticError):
            if isinstance(arg, ast.Name | ast.Attribute):
                out.add(_tname(arg))  # an enum member
                continue
            raise Refused("a type text that cannot be read") from None
        if value is not None and not isinstance(value, str | bytes | int):  # bool is an int: a Literal holds nothing else
            raise Refused("a type text that cannot be read")
        out.add(repr(value))
    return out


def _tmembers(node: ast.expr, depth: int) -> set[str]:
    """The members of a union (`X | Y`, `Optional[X]`, `Union[X, Y]`, nested, or a string holding one); any other type is one member."""
    if depth > _MAX_TYPE_DEPTH:
        raise Refused("a type text nested too deep")
    if isinstance(node, ast.Constant) and isinstance(node.value, str):  # a forward reference
        return _tmembers(_tparse(node.value), depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _tmembers(node.left, depth + 1) | _tmembers(node.right, depth + 1)
    if isinstance(node, ast.Subscript) and _tbase(node.value) in ("Optional", "Union"):
        args = _targs(node)
        if _tbase(node.value) == "Optional" and len(args) != 1:
            raise Refused("a type text that cannot be read")
        if not args or (len(args) == 1 and isinstance(node.slice, ast.Tuple)):  # `Union[()]`: no member is no type
            raise Refused("a type text that cannot be read")
        found = set().union(*(_tmembers(a, depth + 1) for a in args))
        return found | {"None"} if _tbase(node.value) == "Optional" else found
    return {_tnode(node, depth + 1)}


def _tnode(node: ast.expr, depth: int, *, params: bool = False) -> str:
    if depth > _MAX_TYPE_DEPTH:
        raise Refused("a type text nested too deep")
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "None"
        if node.value is Ellipsis:
            return "..."
        if isinstance(node.value, str):
            members = _tmembers(node, depth + 1)
            return _tunion(members)
        raise Refused("a type text that cannot be read")
    if isinstance(node, ast.Name | ast.Attribute):
        return _tbase(node)
    if isinstance(node, ast.BinOp):
        return _tunion(_tmembers(node, depth + 1))
    if isinstance(node, ast.List) and params:  # a list is only the parameter list of a Callable
        return "[" + ", ".join(_tnode(e, depth + 1) for e in node.elts) + "]"
    if isinstance(node, ast.Subscript):
        base = _tbase(node.value)
        if base in ("Optional", "Union"):
            return _tunion(_tmembers(node, depth + 1))
        if base == "Literal":
            return "Literal[" + ", ".join(sorted(_tliterals(node, depth + 1))) + "]"
        args = _targs(node)
        if base == "tuple" and not args:
            return "tuple[()]"
        return f"{base}[" + ", ".join(_tnode(e, depth + 1, params=base == "Callable" and i == 0) for i, e in enumerate(args)) + "]"
    raise Refused("a type text that cannot be read")


def _tunion(members: set[str]) -> str:
    return " | ".join(sorted(m for m in members if m != "None") + (["None"] if "None" in members else []))


def _ntype(text: Any) -> str:
    """A published type text in ONE spelling, parsed (never cut by hand): `Optional[X]`, `Union[A, B]` and `A | B` are one type,
    `typing.` and `List` are `list`, a quoted name is the name, the members of a union and of a `Literal` are sorted and de-duplicated
    (`None` last), every other argument keeps its place, and a `Literal`'s values are kept exactly. Raises Refused for a text that
    is not a type, is too long or is nested too deep."""
    if not isinstance(text, str):
        raise Refused("a type text that is not text")
    return _tunion(_tmembers(_tparse(text), 0))


def _strip(node: Any, *, names: bool = False) -> Any:
    """A schema without its prose KEYWORDS. The keys of `properties`, `$defs` and the like are names and are all kept."""
    if isinstance(node, dict):
        if names:
            return {key: _strip(value) for key, value in node.items()}
        return {key: _strip(value, names=key in NAME_MAPS) for key, value in node.items() if key not in ANNOTATIONS}
    if isinstance(node, list):
        return [_strip(value) for value in node]
    return node


def _same(old: Any, new: Any) -> bool:
    return json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)  # for `==` True is 1


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _only_wider(old: Any, new: Any, *, names: bool = False) -> bool:
    """CL-942: is every difference between these two (stripped) schemas one of exactly two: a list of allowed values that kept all it
    had and got longer, or a maximum that went up or away? Anything this function does not know is a no.
    ONLY for what a plugin DELIVERS (plugin.json): what was good stays good. In what a plugin RECEIVES (a view that core builds, the
    payload of an event) a new value is one that an older plugin does not know, so there a longer list stays refused."""
    if _same(old, new):
        return True
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    if names:
        return set(old) == set(new) and all(_only_wider(old[key], new[key]) for key in old)
    if TURNED & (set(old) | set(new)):
        return False
    for key in set(old) | set(new):
        o, n = old.get(key), new.get(key)
        if key in old and key in new and _same(o, n):
            continue
        if key == "enum" and isinstance(o, list) and isinstance(n, list):
            before, after = {json.dumps(v, sort_keys=True) for v in o}, {json.dumps(v, sort_keys=True) for v in n}
            wider = before < after and len(after) == len(n)
        elif key in MAXIMA:
            wider = _number(o) and (key not in new or (_number(n) and n > o))
        elif key in ("properties", "patternProperties"):
            wider = _only_wider(o, n, names=True)
        elif key in ("items", "additionalProperties"):
            wider = _only_wider(o, n)
        elif key in ("anyOf", "allOf") and isinstance(o, list) and isinstance(n, list):
            wider = len(o) == len(n) and all(_only_wider(a, b) for a, b in zip(o, n, strict=True))
        else:
            wider = False
        if not wider:
            return False
    return True


def _turned_refs(node: Any, *, turned: bool = False) -> bool:
    """Is a `$defs` object used in a place where accepting more can refuse more? Then none of its fields may get wider."""
    if isinstance(node, dict):
        return (turned and "$ref" in node) or any(_turned_refs(v, turned=turned or k in TURNED) for k, v in node.items())
    return isinstance(node, list) and any(_turned_refs(v, turned=turned) for v in node)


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


_VIEW_KEYS = {"built_by", "kw_only", "order", "base", "fields"}


def _view_shape_issues(views: Any, label: str) -> list[str]:
    """What is wrong with the shape of a `views` value, whole (a baseline's and a render's alike, additions too): a map of views,
    each exactly {built_by core|plugin, kw_only bool, order [names], base name|null, fields {name: {type, required}}}. An absent
    key is not null, and a null is not a value."""
    if not isinstance(views, dict):
        return [f"{label}: `views` is not a map"]
    out = []
    for cls in sorted(views):
        view, where = views[cls], f"{label}: view {_n(cls)}"
        if not isinstance(view, dict) or set(view) != _VIEW_KEYS:
            out.append(f"{where}: not exactly built_by, kw_only, order, base and fields")
            continue
        if view["built_by"] not in ("core", "plugin"):
            out.append(f"{where}: built_by is neither core nor plugin")
        if not isinstance(view["kw_only"], bool):
            out.append(f"{where}: kw_only is not true or false")
        if view["base"] is not None and not (isinstance(view["base"], str) and view["base"]):
            out.append(f"{where}: base is neither a name nor null")
        fields, order = view["fields"], view["order"]
        if not isinstance(fields, dict):
            out.append(f"{where}: fields is not a map")
            continue
        if not (isinstance(order, list) and all(isinstance(f, str) for f in order) and len(set(order)) == len(order) and set(order) == set(fields)):
            out.append(f"{where}: order is not exactly the names of its fields, each once")
        for name in sorted(fields):
            spec = fields[name]
            if not isinstance(spec, dict) or set(spec) != {"type", "required"} or not isinstance(spec["required"], bool):
                out.append(f"{where}: a field is not exactly a type and a true-or-false required")
                continue
            try:
                if not spec["type"].strip():
                    raise Refused("empty")
                _ntype(spec["type"])
            except (Refused, AttributeError):
                out.append(f"{where}: a field has a type text that cannot be read")
    return out


def views_issues(api: dict[str, Any], label: str) -> list[str]:
    """The shape issues of an api file's `views`, when it has the key: run on EVERY supplied map, whatever else exempts it from a comparison."""
    return _view_shape_issues(api["views"], label) if "views" in api else []


def _canon(api: dict[str, Any]) -> dict[str, Any]:
    """The api with every view type in its one spelling, for the version rule: a spelling-only change needs no new version."""
    views = api.get("views")
    if not isinstance(views, dict) or _view_shape_issues(views, ""):
        return api
    out = dict(api)
    out["views"] = {c: {**v, "fields": {n: {**f, "type": _ntype(f["type"])} for n, f in v["fields"].items()}} for c, v in views.items()}
    return out


def _view_breaks(old_api: dict[str, Any], new_api: dict[str, Any], removed: Callable[[str, set[str]], None]) -> list[str]:
    """The field shapes of the decision hooks' views (`views` of hook-api.json): additions only. A baseline WITHOUT the key holds
    none; once it has it, a render without it is a refusal (fail closed). Both sides are validated whole first; types are compared
    in one spelling; a plugin-built view's constructor is held too: `kw_only`, the base class, and (positional views) the order."""
    old_has, new_has = "views" in old_api, "views" in new_api
    if not old_has and not new_has:
        return []
    if old_has and not new_has:
        return ["the view shapes are no longer published (`views` is missing)"]
    issues = (_view_shape_issues(old_api["views"], "released") if old_has else []) + _view_shape_issues(new_api["views"], "current")
    if issues or not old_has:
        return issues
    old_views, new_views = old_api["views"], new_api["views"]
    out: list[str] = []
    removed("view", set(old_views) - set(new_views))
    for cls in sorted(set(old_views) & set(new_views)):
        o, n = old_views[cls], new_views[cls]
        where = f"view {_n(cls)}"
        for key, what in (("built_by", "who builds it"), ("kw_only", "whether it is keyword-only"), ("base", "its base class")):
            if o[key] != n[key]:
                out.append(f"{where}: {what} changed")
        removed("view_field", {f"{cls}.{f}" for f in set(o["fields"]) - set(n["fields"])})
        for name in sorted(set(o["fields"]) & set(n["fields"])):
            of, nf = o["fields"][name], n["fields"][name]
            if _ntype(of["type"]) != _ntype(nf["type"]):
                out.append(f"{where}: the type of a field changed")
            if not of["required"] and nf["required"]:
                out.append(f"{where}: a field became required")
        if not o["kw_only"] and not n["kw_only"]:  # a positional view: the order of the fields is its constructor
            old_names = set(o["order"])
            if [f for f in n["order"] if f in old_names] != [f for f in o["order"] if f in n["fields"]]:
                out.append(f"{where}: the order of its fields changed")
            last_old = max((i for i, f in enumerate(n["order"]) if f in old_names), default=-1)
            if any(f not in old_names and i < last_old for i, f in enumerate(n["order"])):
                out.append(f"{where}: a new field is not after the old ones")
        if n["built_by"] == "plugin":
            out.extend(f"{where}: a new required field on a view a plugin builds" for f, s in n["fields"].items() if f not in o["fields"] and s["required"])
    return out


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], str]:
    """(breaks, note). `old` is the baseline, `new` the current files, each the three files' data under their names."""
    old_api, new_api = old["hook-api.json"], new["hook-api.json"]
    old_v, new_v = version(old_api["version"], "released/hook-api.json"), version(new_api["version"], "hook-api.json")
    old_issues = deprecation_issues(old["deprecations.json"], old_v, "released/deprecations.json")
    breaks = old_issues + deprecation_issues(new["deprecations.json"], new_v, "deprecations.json")
    shape = views_issues(old_api, "released") + views_issues(new_api, "current")
    breaks += shape  # before any early return: a major version or a bootstrap does not excuse a malformed map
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
    if not shape:
        breaks.extend(_view_breaks(old_api, new_api, removed))
    removed("command", set(old_api["commands"]) - set(new_api["commands"]))
    removed("ctx", set(old_api["ctx"]) - set(new_api["ctx"]))
    old_jobs, new_jobs = old_api["job_limits"], new_api["job_limits"]
    breaks.extend(f"job limit {k!r} was raised" for k in ("min", "core_min") if new_jobs[k] > old_jobs[k])
    if new_jobs["max"] < old_jobs["max"]:
        breaks.append("job limit 'max' was lowered")

    old_schema, new_schema = old["plugin-manifest.schema.json"], new["plugin-manifest.schema.json"]
    turned = _turned_refs(old_schema) or _turned_refs(new_schema)
    # a field's name in deprecations.json: `title` at the top level, `Requires.hooks` inside a `$defs` object
    for prefix, where, o_obj, n_obj in [("", "plugin.json", old_schema, new_schema)] + [
        (f"{d}.", f"plugin.json $defs {_n(d)}", old_schema["$defs"][d], new_schema.get("$defs", {}).get(d, {}))
        for d in sorted(old_schema.get("$defs", {}))
    ]:
        o_props, n_props = o_obj.get("properties", {}), n_obj.get("properties", {})
        removed("manifest_field", {prefix + p for p in set(o_props) - set(n_props)})
        for prop in sorted(set(o_props) & set(n_props)):
            o_field, n_field = _strip(o_props[prop]), _strip(n_props[prop])
            if o_field != n_field and ((prefix and turned) or not _only_wider(o_field, n_field)):
                breaks.append(f"{where}: the field {_n(prop)} changed what it accepts")
        for prop in sorted(set(n_obj.get("required", [])) - set(o_obj.get("required", []))):
            breaks.append(f"{where}: the field {_n(prop)} became required")
        own = ("properties", "required", "$defs")
        if _strip({k: v for k, v in o_obj.items() if k not in own}) != _strip({k: v for k, v in n_obj.items() if k not in own}):
            breaks.append(f"{where}: its own rules changed (for example unknown fields)")

    if not breaks and _strip(_canon(old_api)) != _strip(_canon(new_api)) and new_v == old_v:
        breaks.append(f"the hook API changed but its version did not ({_v(new_v)}): an addition is a new minor version")
    return breaks, ""


def _without_each(files: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """(what, name as in deprecations.json, the files without it) for every name the promise covers, as a later release would drop it."""

    def later() -> dict[str, Any]:
        new = copy.deepcopy(files)
        major, minor, _patch = version(new["hook-api.json"]["version"], "hook-api.json")
        new["hook-api.json"]["version"] = f"{major}.{minor + 1}.0"
        return new

    api, schema = files["hook-api.json"], files["plugin-manifest.schema.json"]
    for what, key, by in (("hook", "specs", "name"), ("event", "events", "type"), ("command", "commands", None), ("ctx", "ctx", None)):
        for i, entry in enumerate(api[key]):
            new = later()
            del new["hook-api.json"][key][i]
            yield what, entry[by] if by else entry, new
    for cls, view in api.get("views", {}).items():
        new = later()
        del new["hook-api.json"]["views"][cls]
        yield "view", cls, new
        for field in view["fields"]:
            new = later()
            shape = new["hook-api.json"]["views"][cls]
            del shape["fields"][field]
            shape["order"].remove(field)
            yield "view_field", f"{cls}.{field}", new
    for d in (None, *schema.get("$defs", {})):
        for field in (schema if d is None else schema["$defs"][d]).get("properties", {}):
            new = later()
            obj = new["plugin-manifest.schema.json"]
            obj = obj if d is None else obj["$defs"][d]
            del obj["properties"][field]
            obj["required"] = [f for f in obj.get("required", []) if f != field]
            yield "manifest_field", field if d is None else f"{d}.{field}", new


def unguarded(baseline: dict[str, Any]) -> tuple[int, list[str]]:
    """Does this very baseline bite? (names tried, the names whose removal it would let pass). A deprecated name may go: it is not tried."""
    may_go = {(d["what"], d["name"]) for d in baseline["deprecations.json"]}
    tried, passed = 0, []
    for what, name, new in _without_each(baseline):
        if (what, name) in may_go:
            continue
        tried += 1
        if not compare(baseline, new)[0]:
            passed.append(f"{what} {_n(name)}: its removal would pass against this baseline")
    return tried, passed or ([] if tried else ["the baseline holds no name to protect"])


def added(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """What `new` promises and `old` does not, as counts per kind (no name is printed). What belongs to a new hook or view counts with it."""
    o, n = old["hook-api.json"], new["hook-api.json"]
    o_specs, n_specs = {s["name"]: s for s in o["specs"]}, {s["name"]: s for s in n["specs"]}
    o_views, n_views = o.get("views", {}), n.get("views", {})
    both, o_jobs, n_jobs = set(o_specs) & set(n_specs), o["job_limits"], n["job_limits"]
    fields = wider = 0
    o_man, n_man = old["plugin-manifest.schema.json"], new["plugin-manifest.schema.json"]
    for o_obj, n_obj in [(o_man, n_man), *((o_man.get("$defs", {}).get(d, {}), obj) for d, obj in n_man.get("$defs", {}).items())]:
        o_props, n_props = o_obj.get("properties", {}), n_obj.get("properties", {})
        fields += len(set(n_props) - set(o_props))
        pairs = [(_strip(o_props[f]), _strip(n_props[f])) for f in set(o_props) & set(n_props)]
        wider += sum(not _same(a, b) and _only_wider(a, b) for a, b in pairs)
        wider += len((set(o_obj.get("required", [])) - set(n_obj.get("required", []))) & set(n_props))
    # what a plugin builds and may leave out now; in a view that crewhub builds it gives a plugin nothing new
    answers = [(o_views[v]["fields"], n_views[v]["fields"]) for v in set(o_views) & set(n_views) if n_views[v]["built_by"] == "plugin"]
    optional = sum(a[f]["required"] and not b[f]["required"] for a, b in answers for f in set(a) & set(b))
    counts = (
        (len(set(n_specs) - set(o_specs)), "hook", "hooks"),
        (sum(len(set(n_specs[h]["args"]) - set(o_specs[h]["args"])) for h in both), "argument of a hook", "arguments of a hook"),
        (sum(n_specs[h]["status"] == "called" and o_specs[h]["status"] != "called" for h in both), "hook that is called now", "hooks that are called now"),
        (len({e["type"] for e in n["events"]} - {e["type"] for e in o["events"]}), "event", "events"),
        (len(set(n["commands"]) - set(o["commands"])), "command", "commands"),
        (len(set(n["ctx"]) - set(o["ctx"])), "name of `ctx`", "names of `ctx`"),
        (len(set(n_views) - set(o_views)), "view", "views"),
        (sum(len(set(n_views[v]["fields"]) - set(o_views[v]["fields"])) for v in set(o_views) & set(n_views)), "field of a view", "fields of a view"),
        (optional, "field of a view that a plugin may leave out now", "fields of a view that a plugin may leave out now"),
        (sum(n_jobs[k] < o_jobs[k] for k in ("min", "core_min")) + (n_jobs["max"] > o_jobs["max"]), "wider limit of a job", "wider limits of a job"),
        (fields, "field of plugin.json", "fields of plugin.json"),
        (wider, "field of plugin.json that accepts more", "fields of plugin.json that accept more"),
    )
    return [f"{count} {one if count == 1 else more}" for count, one, more in counts if count]


def release_issues(head: dict[str, Any] | None, now: dict[str, Any]) -> tuple[int, list[str]]:
    """What stops a release: no baseline, a baseline that is not exactly the current files, or one that does not bite."""
    if head is None:
        return 0, [f"this release has no plugin API baseline yet: {PROMOTE}"]
    if json.dumps(head, sort_keys=True) != json.dumps(now, sort_keys=True):
        return 0, [f"released/ is not the plugin API of this release: {PROMOTE}"]
    return unguarded(head)


def release_wanted(env: Mapping[str, str]) -> bool:
    """CI on a pull request into main: that is a release (develop goes to main for nothing else)."""
    return env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_BASE_REF") == "main"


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


NOT_COMPARED = 3  # neither good nor refused: check.sh says the step did not run, and the whole check is not green


class BaseUnreadable(Refused):  # noqa: N818
    """The base commit or its released/ cannot be read from git."""


def base_entries(ref: str | None = None) -> dict[str, bytes] | None:
    """The BASE's released/ entries, read from git: the trusted previous release (None = the base has no released/ folder).
    The base is PLUGIN_API_BASE (a commit), or else the merge base with origin/develop. Anything that cannot be read raises
    BaseUnreadable: a hard failure, except in CI (`check`), where only the comparison with the base is skipped and said."""
    commit = _base_commit(ref)
    listing = _git("ls-tree", "-z", commit, "docs/plugin-api/released/").split(b"\0")
    entries = {}
    for line in filter(None, listing):
        meta, _tab, path = line.partition(b"\t")
        mode, kind, blob = meta.split(b" ")
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise Refused("the base's released/: holds a symlink or a folder")
        entries[path.decode().rsplit("/", 1)[1]] = _git("cat-file", "blob", blob.decode())
    return entries or None


def promoted_before(head: Mapping[str, Any]) -> str | None:
    """The commit of this branch (after the merge base with origin/develop) that made released/ as the head has it, when it was a real
    promotion there: exactly the current files of that commit. None: this branch never promoted what the head holds."""
    here = "docs/plugin-api"
    log = _git("log", "--first-parent", "-1", "--format=%H", "origin/develop..HEAD", "--", f"{here}/released").decode().strip()
    if not log:
        return None
    for name in FILES:
        current = _git("cat-file", "blob", f"{log}:{here}/{name}")
        if _git("cat-file", "blob", f"{log}:{here}/released/{name}") != current or strict_loads(current, "a promoted file") != head[name]:
            return None
    return log


def _base_commit(ref: str | None = None) -> str:
    """PLUGIN_API_BASE (a commit), or else the merge base with origin/develop."""
    if ref is None and "PLUGIN_API_BASE" in os.environ:
        ref = os.environ["PLUGIN_API_BASE"]
        if not ref:
            raise Refused("PLUGIN_API_BASE is set but empty (no fallback: name the base commit)")
    ref = ref or _git("merge-base", "HEAD", "origin/develop").decode().strip()
    return _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()


def base_files() -> dict[str, Any] | None:
    """The BASE's own current files, so what develop has now, released or not. None: it publishes no plugin API at all."""
    commit = _base_commit()
    paths = [f"docs/plugin-api/{name}" for name in FILES]
    if not _git("ls-tree", "-z", "--name-only", commit, *paths):
        return None
    return {name: strict_loads(_git("cat-file", "blob", f"{commit}:{path}"), f"the base's {name}") for name, path in zip(FILES, paths, strict=True)}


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
    *,
    release: bool = False,
    promoted: Callable[[Mapping[str, Any]], str | None] = promoted_before,
    back: Callable[[Mapping[str, Any]], bool] | None = None,
) -> tuple[int, list[str]]:
    """(exit code, lines). Every line is a fixed sentence, a hash, a count or a validated version.

    The trusted previous release is the BASE's released/ (`base`), never only the head's: once the base holds a release, the head
    may not go back to the bootstrap marker, and the head's released/ may only be that release unchanged or exactly the head's
    current files (a promotion in this branch), which are then compared with the base's release like any change.
    `release`: the baseline of THIS release must be there too, and bite (`release_issues`)."""
    found = links(current, top)
    if found:
        return 1, [f"plugin API compatibility: refused: {len(found)} symlinks in docs/plugin-api/ (none is followed)"]
    ci = os.environ.get("GITHUB_ACTIONS") == "true" if ci is None else ci
    named = "PLUGIN_API_BASE" in os.environ
    said: list[str] = []
    try:
        try:
            entries = base()
        except BaseUnreadable:
            if not ci and named:
                raise
            if not ci:
                return NOT_COMPARED, ["plugin API compatibility: not compared: the base cannot be read (fetch origin/develop, or set PLUGIN_API_BASE)"]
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
        if named and not ci and not release and head is not None and head != trusted and head != now and (back or brought_back)(head):
            # the list must keep every promise of the last release, and the current files every promise of the list
            breaks = [] if trusted is None else compare(trusted, head)[0]
            breaks += compare(head, now)[0]
            if breaks:
                return 1, [*said, *breaks, END]
            said.append("plugin API compatibility: the merged branch brings the release list it made")
        elif head is not None and head != trusted and head != now:
            made = None if named or ci or release else _made_before(promoted, head)
            if made is not None:
                breaks, _note = compare(head, now)
                if breaks:
                    return 1, [*said, *breaks, END]
                return NOT_COMPARED, [*said, f"plugin API compatibility: not compared: commit {made[:12]} of this branch promoted a release that"
                                      f" develop does not hold yet; set PLUGIN_API_BASE={made[:12]} when that is the release to compare with"]
            refusal = "plugin API compatibility: refused: released/ is neither the base's release nor the current files promoted"
            return 1, [*said, refusal, END]
        if release:
            tried, stops = release_issues(head, now)
            if stops:
                return 1, [*said, *(f"plugin API compatibility: refused: {s}" for s in stops)]
            said.append(f"plugin API compatibility: the baseline of this release is made; each of its {tried} names is held")
        if trusted is None:
            issues = deprecation_issues(now["deprecations.json"], now_v, "deprecations.json") + views_issues(now["hook-api.json"], "current")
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


def raised(
    before: Callable[[], dict[str, Any] | None] = base_files,
    current: Callable[[], dict[str, Any]] = lambda: load_current(CURRENT),
    ci: bool | None = None,
    named: bool | None = None,
) -> tuple[int, list[str]]:
    """Whoever changes the API raises the number in the same pull request. `check` compares with the last RELEASE, and its number is
    often lower already. This compares with what the BASE has now: else a change gets the number of a release that went out without
    it, and only bringing that release back into develop is refused."""
    ci = os.environ.get("GITHUB_ACTIONS") == "true" if ci is None else ci
    named = "PLUGIN_API_BASE" in os.environ if named is None else named
    try:
        old, new = before(), current()
        if old is None:
            return 0, []
        old_v, new_v = (version(files["hook-api.json"]["version"], "hook-api.json") for files in (old, new))
        more = added(old, new)
        old_api, new_api = ({**_canon(files["hook-api.json"]), "version": ""} for files in (old, new))
        manifests = (_strip(files["plugin-manifest.schema.json"]) for files in (old, new))
        changed = not _same(_strip(old_api), _strip(new_api)) or not _same(*manifests)
    except BaseUnreadable as exc:
        if ci:
            return 0, ["plugin API number: NOTE: not compared in CI, where the base is not readable. The local check before the merge compares it."]
        return 1 if named else NOT_COMPARED, [f"plugin API number: not compared: {exc}"]
    except Refused as exc:
        return 1, [f"plugin API number: refused: {exc}"]
    except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        return 1, [f"plugin API number: refused: a file does not have the expected shape ({type(exc).__name__})"]
    how = "raise HOOK_API_VERSION in contracts/plugins.py to"
    if not more and changed and new_v <= old_v:
        return 1, ["This branch changes the plugin API without adding anything (for example a text, or a name that was never released and goes"
                   f" away), but its number {_v(new_v)} is not higher than {_v(old_v)}, the number of the branch it goes into:"
                   f" {how} {old_v[0]}.{old_v[1]}.{old_v[2] + 1} and run scripts/gen_plugin_docs.py."]  # fmt: skip
    if not more or new_v[:2] > old_v[:2]:
        return 0, []
    if new_v > old_v:
        return 1, [f"This branch adds to the plugin API ({', '.join(more)}), and that asks the big step:"
                   f" {how} {old_v[0]}.{old_v[1] + 1}.0, not {_v(new_v)}, and run scripts/gen_plugin_docs.py."]  # fmt: skip
    return 1, [f"This branch adds to the plugin API ({', '.join(more)}), but its number {_v(new_v)} is not higher than"
               f" {_v(old_v)}, the number of the branch it goes into: {how} {old_v[0]}.{old_v[1] + 1}.0 and run scripts/gen_plugin_docs.py."]  # fmt: skip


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
                "ZzFact": {"built_by": "core", "kw_only": False, "order": ["zza", "zzb"], "base": None,
                           "fields": {"zza": {"type": "str | None", "required": True}, "zzb": {"type": "int", "required": False}}},
                "ZzAnswer": {"built_by": "plugin", "kw_only": True, "order": ["zzc"], "base": "ZzBase",
                             "fields": {"zzc": {"type": "Literal['x', 'y']", "required": True}}},
                "ZzPos": {"built_by": "plugin", "kw_only": False, "order": ["zzp", "zzq"], "base": None,
                          "fields": {"zzp": {"type": "str", "required": True}, "zzq": {"type": "str", "required": False}}},
            },
        },  # fmt: skip
        "plugin-manifest.schema.json": {
            "type": "object", "additionalProperties": False, "required": ["zzid"], "title": "zz", "description": "zz",
            "properties": {
                "zzid": {"type": "string", "maxLength": 40, "description": "zz"},
                "zzopt": {"type": "string"},
                "zzpick": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "string", "enum": ["zzone", "zztwo"]}},
                "zznumber": {"enum": [1, 2]},
                "zzcode": {"type": "string", "maxLength": 8, "pattern": "^zz", "not": {"enum": ["zzbad"]}},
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

    def vw(d: dict[str, Any]) -> dict[str, Any]:
        return d["hook-api.json"]["views"]

    def vfield(d: dict[str, Any], cls: str, name: str, spec: tuple[str, bool] | None, at: int | None = None) -> None:
        """Add (`spec` = (type, required)) or remove a field of a view, keeping its `order` whole."""
        view = vw(d)[cls]
        if spec is None:
            view["fields"].pop(name)
            view["order"].remove(name)
            return
        view["fields"][name] = {"type": spec[0], "required": spec[1]}
        view["order"].insert(len(view["order"]) if at is None else at, name)

    removed = "was removed without a deprecation"
    accepts = "changed what it accepts"

    def field(d: dict[str, Any], name: str) -> dict[str, Any]:
        return man(d)["properties"][name]

    def fact(d: dict[str, Any], kind: str) -> None:
        """A field of a view that core builds and a plugin reads."""
        vw(d)["ZzFact"]["fields"]["zzb"].update(type=kind)

    def payload(d: dict[str, Any]) -> dict[str, Any]:
        """A field in the payload of an event, with a list of allowed values and a maximum."""
        one = {"type": "string", "enum": ["zzone", "zztwo"], "maxLength": 40}
        api(d)["events"][0]["payload"] = {"type": "object", "properties": {"zzstate": one}}
        return one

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
        # CL-942: exactly two changes of a field pass, wherever in the field they stand
        ("one allowed value more", lambda o, n: field(n, "zzpick")["items"]["enum"].insert(0, "zznew"), None),
        ("a maximum went up", lambda o, n: field(n, "zzid").update(maxLength=41), None),
        ("a maximum went away", lambda o, n: field(n, "zzpick").pop("maxItems"), None),
        ("a maximum of a nested field went up", lambda o, n: field(n, "zznest")["properties"]["title"].update(maxLength=11), None),
        ("a maximum of a $defs field went up", lambda o, n: man(n)["$defs"]["ZzReq"]["properties"]["zzhooks"].update(maxLength=21), None),
        ("both at once", lambda o, n: (field(n, "zzpick").update(maxItems=9), field(n, "zzpick")["items"]["enum"].append("zznew")), None),
        # but only in what a plugin delivers: the same longer list in what it receives stays refused
        ("one allowed value more in a view that core builds", lambda o, n: (fact(o, "Literal['x', 'y']"), fact(n, "Literal['x', 'y', 'z']")),
         "the type of a field changed"),
        ("one allowed value more in an event", lambda o, n: (payload(o), payload(n)["enum"].append("zznew")), "its payload changed"),
        ("a maximum in an event went up", lambda o, n: (payload(o), payload(n).update(maxLength=41)), "its payload changed"),
        ("a maximum in an event went away", lambda o, n: (payload(o), payload(n).pop("maxLength")), "its payload changed"),
        ("one allowed value more on both sides at once", lambda o, n: (
            fact(o, "Literal['x', 'y']"), fact(n, "Literal['x', 'y', 'z']"), field(n, "zzpick")["items"]["enum"].append("zznew")),
         "the type of a field changed"),
        # and everything beside them stays refused
        ("an allowed value went", lambda o, n: field(n, "zzpick")["items"]["enum"].pop(), accepts),
        ("one allowed value for another, and one more", lambda o, n: field(n, "zzpick")["items"].update(enum=["zzone", "zznew", "zzmore"]), accepts),
        ("the list of allowed values went", lambda o, n: field(n, "zzpick")["items"].pop("enum"), accepts),
        ("a list of allowed values came", lambda o, n: field(n, "zzopt").update(enum=["zzone"]), accepts),
        ("the same allowed value twice", lambda o, n: field(n, "zzpick")["items"]["enum"].append("zzone"), accepts),
        ("an allowed number became a yes", lambda o, n: field(n, "zznumber").update(enum=[True, 2, 3]), accepts),
        ("a maximum came", lambda o, n: field(n, "zzopt").update(maxLength=99), accepts),
        ("a maximum became no number", lambda o, n: field(n, "zzid").update(maxLength=None), accepts),
        ("a minimum went down", lambda o, n: field(n, "zzpick").update(minItems=0), accepts),
        ("a minimum went away", lambda o, n: field(n, "zzpick").pop("minItems"), accepts),
        ("a pattern went away", lambda o, n: field(n, "zzcode").pop("pattern"), accepts),
        ("one more type", lambda o, n: field(n, "zzopt").update(type=["string", "null"]), accepts),
        ("a wider maximum beside a narrower list", lambda o, n: (field(n, "zzpick").update(maxItems=9), field(n, "zzpick")["items"]["enum"].pop()), accepts),
        ("a longer list inside a `not`", lambda o, n: field(n, "zzcode")["not"]["enum"].append("zznew"), accepts),
        ("a higher maximum beside a `not`", lambda o, n: field(n, "zzcode").update(maxLength=9), accepts),
        ("a new field inside a field", lambda o, n: field(n, "zznest")["properties"].update(zznew={"type": "string"}), accepts),
        ("a higher maximum in a $defs object that an `if` uses", lambda o, n: (
            [d.update(allOf=[{"if": {"$ref": "#/$defs/ZzReq"}, "then": {"required": ["zzopt"]}}]) for d in (man(o), man(n))],
            man(n)["$defs"]["ZzReq"]["properties"]["zzhooks"].update(maxLength=21)), accepts),
        ("an object's own maximum went up", lambda o, n: (man(o).update(maxProperties=9), man(n).update(maxProperties=10)), "its own rules changed"),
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
        ("a view removed", lambda o, n: vw(n).pop("ZzFact"), "view <sha256:"),
        ("a deprecated view removed", lambda o, n: (deps(o, "view", "ZzFact"), vw(n).pop("ZzFact")), None),
        ("a view field removed", lambda o, n: vfield(n, "ZzFact", "zzb", None), "view_field <sha256:"),
        ("a deprecated view field removed", lambda o, n: (deps(o, "view_field", "ZzFact.zzb"), vfield(n, "ZzFact", "zzb", None)), None),
        ("a view field retyped", lambda o, n: vw(n)["ZzFact"]["fields"]["zzb"].update(type="str"), "the type of a field changed"),
        ("an optional view field became required", lambda o, n: vw(n)["ZzFact"]["fields"]["zzb"].update(required=True), "a field became required"),
        ("a new required field on a view a plugin builds", lambda o, n: vfield(n, "ZzAnswer", "zzd", ("str", True)),
         "a new required field on a view a plugin builds"),
        ("who builds a view changed", lambda o, n: vw(n)["ZzFact"].update(built_by="plugin"), "who builds it changed"),
        ("views dropped after a baseline had them", lambda o, n: api(n).pop("views"), "no longer published"),
        ("a baseline without views, a render with them", lambda o, n: api(o).pop("views"), None),
        ("a baseline views null, a render without", lambda o, n: (api(o).update(views=None), api(n).pop("views")), "not a map"),
        ("a baseline views null, a render with views", lambda o, n: api(o).update(views=None), "not a map"),
        ("a baseline without views, a render with a list", lambda o, n: (api(o).pop("views"), api(n).update(views=["x"])), "not a map"),
        ("a new view that is empty", lambda o, n: vw(n).update(ZzNew={}), "not exactly built_by"),
        ("a new view with a bad built_by", lambda o, n: vw(n).update(ZzNew=dict(vw(n)["ZzFact"], built_by="both")), "neither core nor plugin"),
        ("a field with a required of null", lambda o, n: vw(n)["ZzAnswer"]["fields"].update(zzd={"type": "str", "required": None}),
         "true-or-false required"),
        ("a field without its required key", lambda o, n: vw(n)["ZzFact"]["fields"]["zza"].pop("required"), "true-or-false required"),
        ("a field with an empty type", lambda o, n: vw(n)["ZzFact"]["fields"]["zza"].update(type=" "), "cannot be read"),
        ("a type nested thousands deep", lambda o, n: vw(n)["ZzFact"]["fields"]["zza"].update(type="Optional[" * 1500 + "str" + "]" * 1500),
         "cannot be read"),
        ("an order that is not its fields", lambda o, n: vw(n)["ZzFact"]["order"].pop(), "order is not exactly"),
        ("a base of the wrong kind", lambda o, n: vw(n)["ZzAnswer"].update(base=3), "base is neither"),
        ("a kw_only that is not true or false", lambda o, n: vw(n)["ZzAnswer"].update(kw_only=None), "kw_only is not"),
        ("a view made keyword-only", lambda o, n: vw(n)["ZzPos"].update(kw_only=True), "whether it is keyword-only changed"),
        ("a view no longer keyword-only", lambda o, n: vw(n)["ZzAnswer"].update(kw_only=False), "whether it is keyword-only changed"),
        ("an answer base changed", lambda o, n: vw(n)["ZzAnswer"].update(base="ZzOther"), "its base class changed"),
        ("an answer base lost", lambda o, n: vw(n)["ZzAnswer"].update(base=None), "its base class changed"),
        ("the order of a positional view changed", lambda o, n: vw(n)["ZzPos"]["order"].reverse(), "the order of its fields changed"),
        ("a new field before an old one of a positional view", lambda o, n: vfield(n, "ZzPos", "zzn", ("str", False), at=0),
         "a new field is not after the old ones"),
        ("a new optional field at the end of a positional view", lambda o, n: vfield(n, "ZzPos", "zzn", ("str", False)), None),
        ("a field order changed on a keyword-only view", lambda o, n: (vfield(n, "ZzAnswer", "zzo", ("str", False)), vw(n)["ZzAnswer"]["order"].reverse()), None),
        ("a value of a Literal changed by a space", lambda o, n: vw(n)["ZzAnswer"]["fields"]["zzc"].update(type="Literal['x', 'y ']"),
         "the type of a field changed"),
        ("a Literal's comma-values regrouped",
         lambda o, n: (vw(o)["ZzAnswer"]["fields"]["zzc"].update(type="Literal['a,b', 'c,d']"),
                       vw(n)["ZzAnswer"]["fields"]["zzc"].update(type="Literal['a,c', 'b,d']")), "the type of a field changed"),
        ("a Literal's values in another order", lambda o, n: vw(n)["ZzAnswer"]["fields"]["zzc"].update(type="Literal['y','x']"), None),
        ("a list argument changed", lambda o, n: (vw(o)["ZzFact"]["fields"]["zzb"].update(type="list[str]"),
                                                  vw(n)["ZzFact"]["fields"]["zzb"].update(type="list[int]")), "the type of a field changed"),
        ("an abstract set became concrete", lambda o, n: (vw(o)["ZzFact"]["fields"]["zzb"].update(type="collections.abc.Set[str]"),
                                                         vw(n)["ZzFact"]["fields"]["zzb"].update(type="set[str]")), "the type of a field changed"),
        ("typing.Set is a concrete set", lambda o, n: (vw(o)["ZzFact"]["fields"]["zzb"].update(type="typing.Set[str]"),
                                                      vw(n)["ZzFact"]["fields"]["zzb"].update(type="set[str]")), None),
        ("an empty tuple became unrestricted", lambda o, n: (vw(o)["ZzFact"]["fields"]["zzb"].update(type="tuple[()]"),
                                                             vw(n)["ZzFact"]["fields"]["zzb"].update(type="tuple")), "the type of a field changed"),
        ("a literal changed enum module", lambda o, n: (vw(o)["ZzAnswer"]["fields"]["zzc"].update(type="Literal[first.Mode.A]"),
                                                       vw(n)["ZzAnswer"]["fields"]["zzc"].update(type="Literal[other.Mode.A]")), "the type of a field changed"),
        ("a nested argument changed", lambda o, n: (vw(o)["ZzFact"]["fields"]["zzb"].update(type="tuple[list[int], ...]"),
                                                    vw(n)["ZzFact"]["fields"]["zzb"].update(type="tuple[list[str], ...]")), "the type of a field changed"),
        ("a nested Optional rewritten", lambda o, n: (vw(o)["ZzFact"]["fields"]["zzb"].update(type="tuple[Optional[Zz], ...]"),
                                                      vw(n)["ZzFact"]["fields"]["zzb"].update(type="tuple[Zz | None, ...]")), None),
        ("a typing prefix and a quoted name rewritten", lambda o, n: (vw(o)["ZzFact"]["fields"]["zza"].update(type="typing.Optional[str]"),
                                                                      vw(n)["ZzFact"]["fields"]["zza"].update(type="'str' | None")), None),
        ("two Optionals joined", lambda o, n: (vw(o)["ZzFact"]["fields"]["zza"].update(type="Optional[str] | Optional[int]"),
                                               vw(n)["ZzFact"]["fields"]["zza"].update(type="int | str | None")), None),
        ("a major bump with views null in the baseline", lambda o, n: (api(n).update(version="3.0.0"), api(o).update(views=None)), "not a map"),
        ("a major bump with a malformed new map", lambda o, n: (api(n).update(version="3.0.0"), api(n).update(views={"ZzBroken": {}})),
         "not exactly built_by"),
        ("an empty union in a type", lambda o, n: vw(n)["ZzFact"]["fields"]["zza"].update(type="int | Union[()]"), "cannot be read"),
        ("a list as a type", lambda o, n: vfield(n, "ZzFact", "zzn", ("[]", False)), "cannot be read"),
        ("a Literal of a dict", lambda o, n: vfield(n, "ZzFact", "zzn", ("Literal[{}]", False)), "cannot be read"),
        ("a Literal of a float", lambda o, n: vfield(n, "ZzFact", "zzn", ("Literal[1.5]", False)), "cannot be read"),
        ("a Literal nested past the depth budget", lambda o, n: vfield(n, "ZzFact", "zzn", ("Literal[" * 30 + "1" + "]" * 30, False)),
         "cannot be read"),
        ("a Literal whose value overflows", lambda o, n: vfield(n, "ZzFact", "zzn", ("Literal[" + "9" * 320 + "+1j]", False)), "cannot be read"),
        ("a Callable's parameter list is still a type", lambda o, n: vfield(n, "ZzFact", "zzn", ("Callable[[int], str]", False)), None),
        ("a type rewritten, the same type", lambda o, n: vw(n)["ZzFact"]["fields"]["zza"].update(type="Optional[str]"), None),
        ("a type rewritten without a new version",
         lambda o, n: (api(n).update(version="2.1.0"), vw(n)["ZzFact"]["fields"]["zza"].update(type="Optional[str]")), None),
        ("a view change without a new version",
         lambda o, n: (api(n).update(version="2.1.0"), vfield(n, "ZzFact", "zzn", ("str", False))), "its version did not"),
        ("a new optional fact field, a new view, a new optional answer field",
         lambda o, n: (vfield(n, "ZzFact", "zzn", ("str", False)), vfield(n, "ZzAnswer", "zzo", ("str", False)),
                       vw(n).update(ZzNew={"built_by": "core", "kw_only": False, "order": [], "base": None, "fields": {}})), None),
        ("a new required fact field (core builds it)", lambda o, n: vfield(n, "ZzFact", "zzn", ("str", True)), None),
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
    if not views_issues({"views": {"ZzBroken": {}}}, "x") or not views_issues({"views": None}, "x") or views_issues({}, "x"):
        failures.append("self-test: views_issues did not judge a malformed map, a null and an absent key correctly")
    whole = fixture()
    names = [(what, name) for what, name, _new in _without_each(whole)]
    if unguarded(whole) != (len(names), []) or {what for what, _name in names} != set(WHAT):
        failures.append("self-test: the removal of a name of a whole baseline was not refused, or a kind of name was not tried")
    if unguarded({**whole, "deprecations.json": [{"what": "hook", "name": "zzhook1", "since": "2.1.0"}]}) != (len(names) - 1, []):
        failures.append("self-test: a deprecated name was not left out of the tried removals")
    wanted = {("true", "main"): True, ("true", "develop"): False, ("true", ""): False, ("", "main"): False}
    if any(release_wanted({"GITHUB_ACTIONS": a, "GITHUB_BASE_REF": b}) != want for (a, b), want in wanted.items()):
        failures.append("self-test: a pull request into main, and only that, is a release")
    try:
        strict_loads(b'{"a": {"b": 1, "b": 2}}', "x")
        failures.append("self-test: a duplicate nested key was read")
    except Refused:
        pass
    setting = os.environ.pop("PLUGIN_API_BASE", None)  # the check before a merge sets it: the self-test says itself when it is there
    try:
        return failures + _self_test_files() + _self_test_env() + _self_test_promoted() + _self_test_brought_back() + _self_test_raised() + _self_test_main()
    finally:
        if setting is not None:
            os.environ["PLUGIN_API_BASE"] = setting


def brought_back(head: Mapping[str, Any], git: Callable[..., bytes] | None = None) -> bool:
    """This commit merges a branch that made the release list, into exactly the commit that PLUGIN_API_BASE names. At the tip of that branch
    released/ was exactly its own current files, and it is what this commit holds. So a release branch comes back into a develop that went on."""
    here, git = "docs/plugin-api", git or _git
    try:
        _commit, *parents = git("rev-list", "--parents", "--max-count=1", "HEAD").decode().split()
        base = git("rev-parse", "--verify", "--quiet", f"{os.environ['PLUGIN_API_BASE']}^{{commit}}").decode().strip()
        if len(parents) != 2 or parents[0] != base:
            return False
        for name in FILES:
            listed = git("cat-file", "blob", f"{parents[1]}:{here}/released/{name}")
            if listed != git("cat-file", "blob", f"{parents[1]}:{here}/{name}") or strict_loads(listed, "a promoted file") != head[name]:
                return False
    except BaseUnreadable:  # a file the branch does not hold, or history that is not here: no proof, so it stays refused
        return False
    return True


def _made_before(promoted: Callable[[Mapping[str, Any]], str | None], head: Mapping[str, Any]) -> str | None:
    try:
        return promoted(head)
    except BaseUnreadable:  # a file the commit does not hold, or history that is not here: no proof, so it stays refused
        return None


def _self_test_brought_back() -> list[str]:
    """A base that went on, and a branch from before that which made the release list; git answers from memory. Their merge passes. The same
    list is refused in a commit that is not that merge, when the branch's own files were not that list, and when a promise breaks."""
    failures = []
    first, listed, later, less, without = fixture(), fixture(), fixture(), fixture(), fixture()
    for files, minor, more in ((listed, 98, ["two"]), (later, 99, ["two", "three"]), (less, 97, []), (without, 99, [])):
        files["hook-api.json"]["version"] = f"2.{minor}.0"
        files["hook-api.json"]["commands"] += [f"zzcommand.{name}" for name in more]
    less["hook-api.json"]["commands"].clear()
    base, branch, other = "a" * 40, "b" * 40, "c" * 40
    setting = os.environ.get("PLUGIN_API_BASE")
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp)
        try:
            for name, parents, own, released, now, ci, want in (
                ("the release list comes back", [base, branch], listed, listed, later, False, 0),
                ("the same, not a merge", [base], listed, listed, later, False, 1),
                ("the same, merged into another commit", [other, branch], listed, listed, later, False, 1),
                ("the same, the branch as the first parent", [branch, base], listed, listed, later, False, 1),
                ("the same, with a third parent", [base, branch, other], listed, listed, later, False, 1),
                ("the same, in CI", [base, branch], listed, listed, later, True, 1),
                ("a list that was not the branch's own files", [base, branch], later, listed, later, False, 1),
                ("a list that breaks the last release", [base, branch], less, less, later, False, 1),
                ("a base that breaks the list", [base, branch], listed, listed, without, False, 1),
                ("another list than the branch made", [base, branch], less, listed, later, False, 1),
            ):

                def git(*args: str, parents: list[str] = parents, own: dict[str, Any] = own, released: dict[str, Any] = released) -> bytes:
                    if args[0] == "rev-list":
                        return " ".join(["d" * 40, *parents]).encode()
                    if args[0] == "rev-parse":
                        return base.encode()
                    commit, _, path = args[-1].partition(":")
                    if commit != branch:
                        raise BaseUnreadable("no such file")
                    held = own if own is less or "/released/" not in path else released
                    return json.dumps(held[path.rsplit("/", 1)[1]]).encode()

                cur = top / sha(name)
                _write(cur, now)
                _write(cur / "released", released)
                os.environ["PLUGIN_API_BASE"] = base
                entries = {key: json.dumps(value).encode() for key, value in first.items()}
                got = check(cur, top, lambda entries=entries: entries, ci, back=lambda head, git=git: brought_back(head, git))[0]
                if got != want:
                    failures.append(f"self-test: {name}: exit {got}, expected {want}")
        finally:
            os.environ.pop("PLUGIN_API_BASE", None)
            if setting is not None:
                os.environ["PLUGIN_API_BASE"] = setting
    return failures


def _self_test_promoted() -> list[str]:
    """Without PLUGIN_API_BASE: a release this branch promoted earlier is not compared (never good), a break against it is refused, and a
    released/ nobody promoted is refused. With PLUGIN_API_BASE all of them are refused."""
    failures = []
    marker = {BOOTSTRAP: json.dumps(BOOTSTRAP_DATA).encode()}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)
            older, newer, broken = fixture(), fixture(), fixture()
            newer["hook-api.json"]["version"] = broken["hook-api.json"]["version"] = "2.99.0"
            newer["hook-api.json"]["commands"].append("zzcommand.two")
            broken["hook-api.json"]["commands"].clear()
            for name, now, made, setting, want in (
                ("promoted earlier in this branch", newer, "a" * 40, None, NOT_COMPARED),
                ("a break against that release", broken, "a" * 40, None, 1),
                ("a released/ nobody promoted", newer, None, None, 1),
                ("promoted earlier, with the setting", newer, "a" * 40, "a" * 40, 1),
            ):
                cur = top / sha(name)
                _write(cur, now)
                _write(cur / "released", older)
                os.environ.pop("PLUGIN_API_BASE", None)
                if setting:
                    os.environ["PLUGIN_API_BASE"] = setting
                got = check(cur, top, lambda: marker, False, promoted=lambda _head, made=made: made)[0]
                if got != want:
                    failures.append(f"self-test: {name}: exit {got}, expected {want}")
    finally:
        os.environ.pop("PLUGIN_API_BASE", None)
    return failures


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

            for value, rc in (("true", 0), ("1", 3), ("TRUE", 3), ("", 3), (None, 3)):  # 3: not compared, never good
                os.environ.pop("GITHUB_ACTIONS", None)
                os.environ.pop("PLUGIN_API_BASE", None)
                if value is not None:
                    os.environ["GITHUB_ACTIONS"] = value
                if check(cur, top, gone)[0] != rc:
                    failures.append(f"self-test: GITHUB_ACTIONS={value!r}: expected exit {rc} for an unreadable base")
            os.environ.pop("GITHUB_ACTIONS", None)
            os.environ["PLUGIN_API_BASE"] = "a" * 40
            if check(cur, top, gone)[0] != 1:
                failures.append("self-test: a PLUGIN_API_BASE that cannot be read was not refused")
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


def _self_test_raised() -> list[str]:
    """What is added asks a higher number than the base has, also when the last release has a lower one. In memory."""

    def api(d: dict[str, Any]) -> dict[str, Any]:
        return d["hook-api.json"]

    def man(d: dict[str, Any]) -> dict[str, Any]:
        return d["plugin-manifest.schema.json"]

    def view(d: dict[str, Any]) -> None:
        api(d)["views"]["ZzFact"]["fields"]["zznew"] = {"type": "int", "required": False}
        api(d)["views"]["ZzFact"]["order"].append("zznew")

    adds: list[tuple[str, Callable[[dict[str, Any]], Any], str]] = [
        ("a hook", lambda d: api(d)["specs"].append(dict(api(d)["specs"][0], name="zznew")), "1 hook)"),
        ("two arguments", lambda d: api(d)["specs"][0].update(args=["zzarg1", "zzarg2", "zznew", "zzmore"]), "2 arguments of a hook)"),
        ("a hook that is called now", lambda d: api(d)["specs"][0].update(status="called"), "1 hook that is called now)"),
        ("an event", lambda d: api(d)["events"].append(dict(api(d)["events"][0], type="zznew")), "1 event)"),
        ("a command", lambda d: api(d)["commands"].append("zznew"), "1 command)"),
        ("a ctx name", lambda d: api(d)["ctx"].append("zznew"), "1 name of `ctx`)"),
        ("a view", lambda d: api(d)["views"].update(ZzNew=api(d)["views"]["ZzFact"]), "1 view)"),
        ("a field of a view", view, "1 field of a view)"),
        ("a wider job limit", lambda d: api(d)["job_limits"].update(max=90000), "1 wider limit of a job)"),
        ("a field of plugin.json", lambda d: man(d)["properties"].update(zznew={"type": "string"}), "1 field of plugin.json)"),
        ("a $defs field", lambda d: man(d)["$defs"]["ZzReq"]["properties"].update(zznew={"type": "string"}), "1 field of plugin.json)"),
        ("a field that accepts more", lambda d: man(d)["properties"]["zzid"].update(maxLength=41), "1 field of plugin.json that accepts more)"),
        ("a field that is no longer required", lambda d: man(d).update(required=[]), "1 field of plugin.json that accepts more)"),
        ("an answer that may be left out", lambda d: api(d)["views"]["ZzAnswer"]["fields"]["zzc"].update(required=False),
         "1 field of a view that a plugin may leave out now)"),
        ("a command and an event", lambda d: (api(d)["commands"].append("zznew"), api(d)["events"].append(dict(api(d)["events"][0], type="zznew"))),
         "1 event, 1 command)"),
    ]  # fmt: skip
    failures = []

    def expect(label: str, rc: int, words: str, before: Callable[[], dict[str, Any] | None], now: dict[str, Any], *, ci: bool = False, named: bool = True) -> None:
        got, lines = raised(before, lambda: now, ci, named)
        if got != rc or words not in " ".join(lines) or "zz" in " ".join(lines).lower():
            failures.append(f"self-test: the number of the plugin API: {label}: expected exit {rc} and its words, got {got}")

    def base() -> dict[str, Any]:
        old = fixture()
        api(old)["specs"][0]["status"] = "declared_only"
        return old

    for label, add, words in adds:
        now = base()
        add(now)
        expect(f"{label} added, the same number", 1, words, base, now)
        api(now)["version"] = "2.0.9"
        expect(f"{label} added, a lower number", 1, words, base, now)
        api(now)["version"] = "2.2.0"
        expect(f"{label} added, a higher number", 0, "", base, now)
        api(now)["version"] = "2.1.1"
        expect(f"{label} added, only the small step", 1, "asks the big step: raise", base, now)
        api(now)["specs"][1]["doc"] = "zz other words"
        api(now)["version"] = "2.1.0"
        expect(f"{label} added and a text changed", 1, words, base, now)
    changes: list[tuple[str, Callable[[dict[str, Any]], Any]]] = [
        ("the text of a hook", lambda d: api(d)["specs"][0].update(doc="zz other words")),
        ("a command gone", lambda d: api(d)["commands"].clear()),
        ("a field of plugin.json gone", lambda d: man(d)["properties"].pop("zzopt")),
        ("a required field of plugin.json gone", lambda d: (man(d)["properties"].pop("zzid"), man(d).update(required=[]))),
        ("a field that crewhub itself always filled in", lambda d: api(d)["views"]["ZzFact"]["fields"]["zza"].update(required=False)),
    ]
    for label, change in changes:
        now = base()
        change(now)
        expect(f"{label}, the same number", 1, "without adding anything", base, now)
        expect(f"{label}, the same number: the small step", 1, " to 2.1.1 ", base, now)
        api(now)["version"] = "2.1.1"
        expect(f"{label}, the small step", 0, "", base, now)
    now = base()
    man(now)["title"] = "zz other words"
    api(now)["views"]["ZzFact"]["fields"]["zza"]["type"] = "Optional[str]"
    expect("only prose of plugin.json and another spelling of a type", 0, "", base, now)
    expect("a base without a published plugin API", 0, "", lambda: None, now)

    def gone() -> dict[str, Any] | None:
        raise BaseUnreadable("the base commit cannot be read")

    expect("an unreadable base", 1, "cannot be read", gone, now)
    expect("an unreadable base that nobody named", NOT_COMPARED, "cannot be read", gone, now, named=False)
    expect("an unreadable base in CI", 0, "NOTE", gone, now, ci=True)
    expect("a base of another shape", 1, "expected shape", lambda: {"hook-api.json": {"version": "2.1.0"}}, now)
    return failures


def _self_test_main() -> list[str]:
    """`main` uses both answers, and `raised` by itself reads the base's own current files, not its release. In memory: git is a stand-in."""
    failures = []
    names = globals()
    kept = {name: names[name] for name in ("self_test", "check", "raised", "_git")}
    argv, more = sys.argv, fixture()
    more["hook-api.json"]["ctx"].append("zznew")

    def git(*args: str) -> bytes:
        if args[0] != "cat-file":
            return b"docs/plugin-api"
        folder, name = args[2].rsplit(":", 1)[1].rsplit("/", 1)
        return json.dumps((more if folder.endswith("released") else fixture())[name]).encode()

    try:
        sys.argv = argv[:1]
        for looked, number, rc in ((0, 0, 0), (0, 1, 1), (0, 3, 3), (3, 0, 3), (3, 1, 1), (1, 0, 1)):
            names.update(self_test=list, check=lambda looked=looked, **_: (looked, ["first"]), raised=lambda number=number: (number, ["second"]))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                got = main()
            if got != rc or out.getvalue().split() != (["first"] if looked == 1 else ["first", "second"]):
                failures.append(f"self-test: main with {looked} and {number}: expected exit {rc} and every line, got {got}")
        names.update(kept, _git=git)
        if raised(current=lambda: more, ci=False, named=True)[0] != 1:
            failures.append("self-test: the number of the plugin API is not compared with the base's own current files")
    finally:
        names.update(kept)
        sys.argv = argv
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

        def expect_release(label: str, words: str | None) -> None:
            got, lines = check(cur, top, lambda: None, False, release=True)
            if (got == 0) != (words is None) or (words is not None and not any(words in line for line in lines)):
                failures.append(f"self-test: a release with {label}: expected {words or 'a pass'}")

        expect("no released folder", 1)
        _write(rel, {BOOTSTRAP: BOOTSTRAP_DATA})
        expect("the bootstrap marker", 0)
        expect_release("only the bootstrap marker", "no plugin API baseline yet")
        _write(rel, {BOOTSTRAP: {"bootstrap": True, "format": 2}})
        expect("a changed bootstrap marker", 1)
        (rel / BOOTSTRAP).unlink()
        expect("an empty released folder", 1)
        _write(rel, fixture())
        expect("a complete baseline equal to the current files", 0)
        expect_release("its baseline made", None)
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
        got, lines = check(cur, top, lambda: {name: json.dumps(value).encode() for name, value in fixture().items()}, False, release=True)
        if got == 0 or not any("is not the plugin API of this release" in line for line in lines):
            failures.append("self-test: a release with the baseline of an older one was not refused")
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
        # an unreadable base: locally not compared, never good (refused with PLUGIN_API_BASE: `_self_test_env`); in CI only the comparison with the base is skipped, every other rule holds
        expect("an unreadable base, locally", NOT_COMPARED, gone=True)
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
    mode = parser.add_mutually_exclusive_group()  # together, the self-test would answer for the release
    mode.add_argument("--self-test", action="store_true", help="prove every rule on planted breaks (a fixture of its own)")
    mode.add_argument("--release", action="store_true", help="refuse a release whose own baseline is not made, or does not bite")
    args = parser.parse_args()
    failures = self_test()
    if failures or args.self_test:
        print("\n".join(failures) if failures else "plugin API compatibility: self-test passed")
        return 1 if failures else 0
    rc, lines = check(release=args.release or release_wanted(os.environ))
    if rc != 1:
        number, more = raised()
        rc, lines = 1 if number == 1 else max(rc, number), [*lines, *more]
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
