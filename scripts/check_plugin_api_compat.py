#!/usr/bin/env python3
"""CL-864 G3: the compatibility promise of the plugin API (the owner's answer to CL-852 Q1): within one major version of the hook API
(2.x), changes are ADDITIONS only, and a removal comes only after a deprecation that shipped in one full release.

    python3 -I scripts/check_plugin_api_compat.py             # compare docs/plugin-api/ with docs/plugin-api/released/ (check.sh)
    python3 -I scripts/check_plugin_api_compat.py --promote   # a release step: the current files become the released baseline
    python3 -I scripts/check_plugin_api_compat.py --self-test # every rule must refuse a planted break (the bite)

The baseline is COMMITTED (`docs/plugin-api/released/`: the hook API, the manifest schema and the deprecation list of the last
release), because CI checks out one commit without tags. `--promote` is run in the release's own PR, so the tag and its baseline are
the same commit. Until the first release that holds docs/plugin-api/, there is no baseline and the check says so and passes.

What the check refuses, comparing the current files (kept current by gen_plugin_docs.py) with the baseline, while the major version
is the same:
- the hook API version went down, or the API changed without a higher version;
- a hook, an event, a command or a `ctx` name was removed, or a manifest field (top level or in a `$defs` object) was removed,
  UNLESS the baseline's `deprecations.json` already listed it (it was deprecated in a full release);
- an existing hook changed its kind, scope, result, firstresult or order, lost an argument, or went from called to declared only;
- an existing event changed where it shows or its payload;
- a job limit narrowed (a higher minimum, a lower maximum);
- the manifest got a new required field, or an existing field's schema changed (its description and title may change).
A new major version (3.0.0) ends the 2.x promise: the check says so and passes; that change is a review decision.

`deprecations.json` (hand-written, reviewed like code) is a list of {"what": "hook|event|command|ctx|manifest_field", "name": ...,
"since": "<hook API version>"}. Both it and released/ lie in the published folder, so gen_plugin_docs.py puts them under its
patterns and its reviewed-text ledger: a new entry is read and recorded (`--record-reviewed`) like generated text. Standard
library only. The output names what broke (hook and field names are public API text).
"""

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CURRENT = ROOT / "docs" / "plugin-api"
RELEASED = CURRENT / "released"
FILES = ("hook-api.json", "plugin-manifest.schema.json", "deprecations.json")
SPEC_FIXED = ("kind", "scope", "result", "firstresult", "reverse")
EVENT_FIXED = ("in_admin_list", "in_feed", "payload")
NOT_SCHEMA = frozenset({"description", "title"})


def _version(text: str) -> tuple[int, int, int]:
    major, minor, patch = (int(part) for part in text.split("-")[0].split("."))
    return major, minor, patch


def _strip(node: Any) -> Any:
    """A schema without its prose: what a manifest may hold is all that is compared."""
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in NOT_SCHEMA}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], str]:
    """(breaks, note). `old` and `new` hold the three files' data under their names."""
    old_api, new_api = old["hook-api.json"], new["hook-api.json"]
    old_v, new_v = _version(old_api["version"]), _version(new_api["version"])
    if new_v[0] != old_v[0]:
        return [], f"the hook API major version changed ({old_api['version']} -> {new_api['version']}): the {old_v[0]}.x promise ends here"
    deprecated = {(d["what"], d["name"]) for d in old["deprecations.json"]}
    breaks: list[str] = []

    def removed(what: str, names: set[str]) -> None:
        for name in sorted(names):
            if (what, name) not in deprecated:
                breaks.append(f"{what} {name!r} was removed without a deprecation in a full release")

    if new_v < old_v:
        breaks.append(f"the hook API version went down ({old_api['version']} -> {new_api['version']})")
    old_specs = {s["name"]: s for s in old_api["specs"]}
    new_specs = {s["name"]: s for s in new_api["specs"]}
    removed("hook", set(old_specs) - set(new_specs))
    for name in sorted(set(old_specs) & set(new_specs)):
        o, n = old_specs[name], new_specs[name]
        breaks.extend(f"hook {name!r}: its {field} changed" for field in SPEC_FIXED if o[field] != n[field])
        lost = [a for a in o["args"] if a not in n["args"]]
        if lost:
            breaks.append(f"hook {name!r}: it no longer passes {lost}")
        if o["status"] == "called" and n["status"] != "called":
            breaks.append(f"hook {name!r}: it is no longer called")
    old_events = {e["type"]: e for e in old_api["events"]}
    new_events = {e["type"]: e for e in new_api["events"]}
    removed("event", set(old_events) - set(new_events))
    for name in sorted(set(old_events) & set(new_events)):
        breaks.extend(f"event {name!r}: its {field} changed" for field in EVENT_FIXED if old_events[name][field] != new_events[name][field])
    removed("command", set(old_api["commands"]) - set(new_api["commands"]))
    removed("ctx", set(old_api["ctx"]) - set(new_api["ctx"]))
    old_jobs, new_jobs = old_api["job_limits"], new_api["job_limits"]
    breaks.extend(f"job limit {k!r} was raised" for k in ("min", "core_min") if new_jobs[k] > old_jobs[k])
    if new_jobs["max"] < old_jobs["max"]:
        breaks.append("job limit 'max' was lowered")

    old_schema, new_schema = old["plugin-manifest.schema.json"], new["plugin-manifest.schema.json"]
    # a field's name in deprecations.json: `title` at the top level, `Requires.hooks` inside a `$defs` object
    for prefix, where, o_obj, n_obj in [("", "plugin.json", old_schema, new_schema)] + [
        (f"{d}.", f"plugin.json $defs {d}", old_schema["$defs"][d], new_schema.get("$defs", {}).get(d, {}))
        for d in sorted(old_schema.get("$defs", {}))
    ]:
        o_props, n_props = o_obj.get("properties", {}), n_obj.get("properties", {})
        removed("manifest_field", {prefix + p for p in set(o_props) - set(n_props)})
        for prop in sorted(set(o_props) & set(n_props)):
            if _strip(o_props[prop]) != _strip(n_props[prop]):
                breaks.append(f"{where}: the field {prop!r} changed what it accepts")
        for prop in sorted(set(n_obj.get("required", [])) - set(o_obj.get("required", []))):
            breaks.append(f"{where}: the field {prop!r} became required")
        if _strip({k: v for k, v in o_obj.items() if k not in ("properties", "required", "$defs")}) != _strip(
            {k: v for k, v in n_obj.items() if k not in ("properties", "required", "$defs")}
        ):
            breaks.append(f"{where}: its own rules changed (for example unknown fields)")

    if not breaks and _strip(old_api) != _strip(new_api) and new_v == old_v:
        breaks.append(f"the hook API changed but its version did not ({new_api['version']}): an addition is a new minor version")
    return breaks, ""


def _read(folder: Path) -> dict[str, Any]:
    return {name: json.loads((folder / name).read_text(encoding="utf-8")) for name in FILES}


def self_test() -> list[str]:
    """The bite: each rule refuses a planted break, a plain addition with a minor bump passes, and a deprecated removal passes."""
    base = _read(CURRENT) if (CURRENT / "deprecations.json").exists() else None
    if base is None:
        return ["self-test: docs/plugin-api/deprecations.json is missing"]
    failures = []

    def bumped(data: dict[str, Any]) -> dict[str, Any]:
        major, minor, _ = _version(data["hook-api.json"]["version"])
        data["hook-api.json"]["version"] = f"{major}.{minor + 1}.0"
        return data

    def case(label: str, change: Any, *, expect_break: bool, deprecate: tuple[str, str] | None = None) -> None:
        old, new = json.loads(json.dumps(base)), json.loads(json.dumps(base))
        if deprecate:
            old["deprecations.json"] = [{"what": deprecate[0], "name": deprecate[1], "since": old["hook-api.json"]["version"]}]
        change(bumped(new))
        breaks, _note = compare(old, new)
        if bool(breaks) != expect_break:
            failures.append(f"self-test: {label}: expected {'a refusal' if expect_break else 'a pass'}, got {breaks}")

    def api(d: dict[str, Any]) -> dict[str, Any]:
        return d["hook-api.json"]

    def man(d: dict[str, Any]) -> dict[str, Any]:
        return d["plugin-manifest.schema.json"]

    first_hook = api(base)["specs"][0]["name"]
    case("a hook removed", lambda d: d["hook-api.json"]["specs"].pop(0), expect_break=True)
    case("a deprecated hook removed", lambda d: d["hook-api.json"]["specs"].pop(0), expect_break=False, deprecate=("hook", first_hook))
    case("a hook's kind changed", lambda d: d["hook-api.json"]["specs"][0].update(kind="other"), expect_break=True)
    case("a hook argument lost", lambda d: api(d)["specs"][0].update(args=[]), expect_break=bool(api(base)["specs"][0]["args"]))
    case("an event removed", lambda d: d["hook-api.json"]["events"].pop(0), expect_break=True)
    case("a command removed", lambda d: d["hook-api.json"]["commands"].pop(0), expect_break=True)
    case("a ctx name removed", lambda d: d["hook-api.json"]["ctx"].pop(0), expect_break=True)
    case("a job minimum raised", lambda d: api(d)["job_limits"].update(min=api(d)["job_limits"]["min"] + 1), expect_break=True)
    case("a manifest field removed", lambda d: d["plugin-manifest.schema.json"]["properties"].pop("title"), expect_break=True)
    case("a manifest field required", lambda d: d["plugin-manifest.schema.json"]["required"].append("channel"), expect_break=True)
    case("a manifest field narrowed", lambda d: man(d)["properties"]["title"].update(maxLength=1), expect_break=True)
    case("a new hook (an addition)", lambda d: api(d)["specs"].append(dict(api(d)["specs"][0], name="zz_new")), expect_break=False)
    case("a new optional manifest field", lambda d: man(d)["properties"].update(zzNew={"type": "string"}), expect_break=False)
    case("a doc text changed", lambda d: d["hook-api.json"]["specs"][0].update(doc="reworded"), expect_break=False)

    old, new = json.loads(json.dumps(base)), json.loads(json.dumps(base))
    new["hook-api.json"]["specs"].append(dict(new["hook-api.json"]["specs"][0], name="zz_new"))
    if not compare(old, new)[0]:
        failures.append("self-test: an addition without a new version passed")
    old, new = json.loads(json.dumps(base)), json.loads(json.dumps(base))
    new["hook-api.json"]["version"] = "9.0.0"
    new["hook-api.json"]["specs"].pop(0)
    if compare(old, new)[0]:
        failures.append("self-test: a new major version was refused")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--promote", action="store_true", help="copy the current files to docs/plugin-api/released/ (a release step)")
    mode.add_argument("--self-test", action="store_true", help="prove every rule on planted breaks")
    args = parser.parse_args()
    failures = self_test()
    if failures or args.self_test:
        print("\n".join(failures) if failures else "plugin API compatibility: self-test passed")
        return 1 if failures else 0
    if args.promote:
        RELEASED.mkdir(exist_ok=True)
        for name in FILES:
            shutil.copyfile(CURRENT / name, RELEASED / name)
        print(f"plugin API compatibility: the released baseline is now hook API {_read(RELEASED)['hook-api.json']['version']}")
        return 0
    if not RELEASED.exists():
        print("plugin API compatibility: no released baseline yet (docs/plugin-api/released/): nothing to compare")
        return 0
    breaks, note = compare(_read(RELEASED), _read(CURRENT))
    if note:
        print(f"plugin API compatibility: {note}")
        return 0
    if breaks:
        print("\n".join(breaks))
        print("the plugin API breaks its 2.x promise (additions only; a removal only after a deprecation that shipped in a full release)")
        return 1
    print(f"plugin API compatibility: {_read(CURRENT)['hook-api.json']['version']} keeps every promise of the released baseline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
