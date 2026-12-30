#!/usr/bin/env python3
"""CL-864: write docs/plugin-api/, the generated plugin and hook docs that docs.crewhub.dev renders, from the server's own code.

    cd services/api && uv run python ../../scripts/gen_plugin_docs.py                    # write the files
    cd services/api && uv run python ../../scripts/gen_plugin_docs.py --check            # exit 1: a file stale, a text not reviewed
    cd services/api && uv run python ../../scripts/gen_plugin_docs.py --record-reviewed  # after reading every new text: the ledger
    cd services/api && uv run python ../../scripts/gen_plugin_docs.py --promote          # a release step: the baseline of G3

- `hook-api.json` is `Dispatcher.describe_api(HOOK_API_VERSION)` on a dispatcher built from CODE only: the declared hook specs, the
  event declarations and the SDK 2 `ctx` names. No plugin is loaded and no installation is read, so the file is the same everywhere.
- `plugin-manifest.schema.json` is the JSON Schema of `contracts.plugins.PluginManifest` (`plugin.json`).
- A name in either file is a PROMISE for the whole 2.x series (check_plugin_api_compat.py). `NOT_PROMISED` names what the code has and
  these files leave out, each with its reason: it can be added later as an ordinary addition (a command needs a change of that check first), and a
  promised name cannot be taken back.
- `index.json` names the versions inside (the hook API, the supported SDKs, this folder's format) and what a hook's status means.

PUBLIC TEXT ONLY. Every key and every string of these files is published, and many come from docstrings and descriptions in the code.
Two locks, both run before anything is written or compared:
1. REVIEW (the lock that holds): `reviewed-text.json` is a committed ledger of the sha256 of every string a reviewer has read and
   accepted for publication. A reviewer is an agent or a person; the ledger does not say which, the PR that changes it does.
   `--check` fails on any string whose hash is not in it, naming only its JSON path and the hash, never the text. The reviewer
   reads the new text in the generated file (`git diff docs/plugin-api/`), and only then runs `--record-reviewed`; the ledger
   change is part of the same reviewed PR.
2. PATTERNS (an early catch, not a proof): `RULES` refuse URLs other than the allowed sites and the public repository, other host
   names, IP addresses, home folders, lane-shaped agent names, ticket keys and internal build steps, in every mode.
A finding never prints the text: a key that is not reviewed is shown as its hash, and a stale file is reported without a diff. Files
in the folder other than these, the deprecation list and the released baseline (check_plugin_api_compat.py) are refused; those two
are published too, so they are under the same patterns and ledger. Every file is read strictly (no duplicate key, no symlink:
plugin_api_files.py), and a symlink anywhere in the folder stops every mode before anything is read or written. `--promote` runs
the whole `--check`, reads the candidate bytes once more under the patterns and the ledger, compares them with the current baseline
(check_plugin_api_compat.py) and only then replaces released/ in one swap of two renames; a refusal leaves released/ unchanged.
The maintainers' private word list is not here (it is not public).

The crewhub version is not written here: the git tag is the version (a release tag is "stable", develop is "next"). Nothing is
written by hand except the ledger, through `--record-reviewed`. `check.sh` runs `--check`. Standard library plus the API itself.
Deterministic: the same code gives the same bytes.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import typing
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import check_plugin_api_compat as compat  # noqa: E402
from gen_lib import emit  # noqa: E402
from plugin_api_files import Refused, links, read_bytes, read_json, strict_loads  # noqa: E402

from crewhub_loops.contracts.plugins import HOOK_API_VERSION, SUPPORTED_SDKS, PluginManifest  # noqa: E402
from crewhub_loops.domain.hook_events import event_declarations  # noqa: E402
from crewhub_loops.hooks.commands import COMMAND_NAMES  # noqa: E402
from crewhub_loops.hooks.dispatch import Dispatcher  # noqa: E402
from crewhub_loops.hooks.events import EventDecl  # noqa: E402
from crewhub_loops.hooks.nudge_views import DECISION_HOOKS, describe_views, type_text  # noqa: E402
from crewhub_loops.hooks.registry import Registry  # noqa: E402
from crewhub_loops.hooks.specs import SPECS  # noqa: E402
from crewhub_loops.plugins.hook_context import SDK2_CTX_NAMES  # noqa: E402
from crewhub_loops.plugins.host_tasks import CORE_ONLY_TASKS, CORE_PLUGIN, CORE_TASKS  # noqa: E402
from crewhub_loops.semver import RANGE_PATTERN  # noqa: E402

FORMAT = 1  # the layout of docs/plugin-api/; the website's reader checks it, a change is a new number
OUT = ROOT / "docs" / "plugin-api"
LEDGER = OUT / "reviewed-text.json"
GENERATED = ("hook-api.json", "plugin-manifest.schema.json", "index.json")
# Published files this generator does not write (check_plugin_api_compat.py): the hand-written deprecation list, and the released
# baseline that `--promote` copies. Both are under the same two locks; anything else in the folder, or in released/, is refused.
HAND_FILES = ("deprecations.json",)
RELEASED = OUT / "released"
RELEASED_FILES = (*compat.FILES, compat.BOOTSTRAP)  # check_plugin_api_compat.py requires exactly the marker or the three files
KNOWN_FILES = frozenset({*GENERATED, LEDGER.name, *HAND_FILES})
GEN = "cd services/api && uv run python ../../scripts/gen_plugin_docs.py"
FIX = f"run `{GEN}` and commit the result (docs.crewhub.dev renders this folder)"
REVIEW = f"read the new text in `git diff docs/plugin-api/`; only if all of it may be public, run `{GEN} --record-reviewed` and commit"

# What the code has and the published files do NOT promise, with the reason. Leave a name out as long as no plugin from outside can
# really use it. To promise one: take its row away, and say which example or test covers it. `EVERY` leaves out a whole list.
EVERY = "*"
NOT_PROMISED: dict[str, dict[str, str]] = {
    "specs": {
        **dict.fromkeys(DECISION_HOOKS, "only one of the built-in plugins may register it; the loader refuses every other plugin"),
        "on_event": "observed only: the server runs no plugin code for it",
        "after_event": "new, and no example or plugin uses it yet",
        "on_state_changed": "the server does not call it yet",
    },
    "views": {EVERY: "the inputs and answers of the decision hooks, which only the built-in plugins may use"},
    "events": {EVERY: "no hook that receives an event is promised yet; the list is the server's own"},
    "commands": {"audit.record": "a manifest may declare it, but ctx has no method for it"},
    "ctx": {
        "briefs": "new, and no example or plugin uses it yet",
        "enabled_by": "says who LAST changed the switch, not who switched the plugin on",
        "http": "no outside host may be declared, so it reaches nothing",
        "id": "no example and no test uses it; a plugin knows its own id",
        "manifest": "the loader's own object; a plugin knows its own plugin.json",
        "secret": "no secret may be declared, so it gives nothing",
        "settings": "new, and no example or plugin uses it yet",
        "timers": "the loader's list behind `every`",
        "twg_installed": "the same as `this_machine().twg_installed`",
        "user": "gives one role for the whole installation; roles per project come",
    },
    "manifest": {
        **dict.fromkeys(("secrets", "hosts", "installationWide"), "must be empty in SDK 2: promised as empty, it could not be opened later"),
        "settings": "new, and no example or plugin uses it yet",
        "listens": "new, and no example or plugin uses it yet",
        "statuses": "new, and no example or plugin uses it yet",
        "forAgents": "new, and no example or plugin uses it yet",
        "access": "it works only once project access is active, so no plugin from outside can really use it yet; once promised, even widening it is refused",
    },
}

# The only sites a URL may point to; the code repository only under its own public path.
ALLOWED_HOSTS = frozenset({"json-schema.org", "crewhub.dev", "docs.crewhub.dev"})
REPO_URL = "https://github.com/EKINSOL-DEV/crewhub"
_TLDS = r"com|org|net|io|dev|app|cloud|local|lan|internal|home|be|nl|de|fr|eu|ai|sh|ts\.net"
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a URL", re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'`<>()]+", re.IGNORECASE)),
    ("a host name", re.compile(rf"\b(?:[a-z0-9-]+\.)+(?:{_TLDS})\b", re.IGNORECASE)),
    ("an IP address", re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){2,7}\b", re.IGNORECASE)),
    ("a home folder", re.compile(r"(?:/home/|/Users/|/root/|~/|[A-Za-z]:\\Users\\)")),
    ("an agent lane name", re.compile(r"\b(?:acc\d+-[a-z0-9-]+|[a-z][a-z0-9]*-(?:lead|dev|design|review|postman|sol)(?:-\d+)?)\b")),
    ("a ticket key", re.compile(r"\b[A-Z]{2,}-\d+\b")),
    ("an internal build step", re.compile(r"\bstep \d+\b", re.IGNORECASE)),
)
_PUNCT = ".,;:!?"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _url_allowed(url: str) -> bool:
    url = url.rstrip(_PUNCT)
    host = url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0].lower()
    if host in ALLOWED_HOSTS:
        return True
    return url == REPO_URL or url.startswith((REPO_URL + "/", REPO_URL + "#"))


def _inside_allowed_url(text: str, at: int) -> bool:
    return any(m.start() <= at < m.end() and _url_allowed(m.group(0)) for m in RULES[0][1].finditer(text))


def rule_hits(text: str) -> list[str]:
    """The names of the rules a text breaks (never the text)."""
    hits = []
    for rule, pattern in RULES:
        for match in pattern.finditer(text):
            found = match.group(0)
            if rule == "a URL" and _url_allowed(found):
                continue
            if rule == "a host name" and (found.rstrip(_PUNCT).lower() in ALLOWED_HOSTS or _inside_allowed_url(text, match.start())):
                continue
            hits.append(rule)
            break
    return hits


Path = tuple[str | int, ...]  # a list index is an int; every str part is a published key


def _walk(node: Any, path: Path = ()) -> Iterator[tuple[Path, str, bool]]:
    """Over PARSED JSON only (see `render`): (the path to the PARENT for a key, or to the value; the string; is it a key)."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield path, key, True
            yield from _walk(value, (*path, key))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _walk(value, (*path, i))
    elif isinstance(node, str):
        yield path, node, False


def _shown(path: Path, reviewed: frozenset[str]) -> str:
    """A JSON path in which every key that is not reviewed and rule-clean is replaced by its hash (a key "0" too); indices stay."""
    parts = [str(p) if isinstance(p, int) or (_sha(p) in reviewed and not rule_hits(p)) else f"<sha256:{_sha(p)[:16]}>" for p in path]
    return "/" + "/".join(parts)


def text_finds(files: dict[str, Any], reviewed: frozenset[str] | None) -> list[str]:
    """Rule hits always; with a ledger, also every string not in it. Each find: file, path (redacted), what; never the text."""
    finds = []
    known = reviewed or frozenset()
    for name, data in files.items():
        for path, text, is_key in _walk(data):
            where = f"{name} {_shown(path, known)}" + (" (a key in it)" if is_key else "")
            finds += [f"{where}: {rule}" for rule in rule_hits(text)]
            if reviewed is not None and _sha(text) not in reviewed:
                finds.append(f"{where}: not reviewed (sha256 {_sha(text)})")
    return finds


def declared_api() -> dict[str, Any]:
    """The WHOLE hook API as the server declares it, also what is not promised: the construction of `plugins.hook_load.activate`, with only the specs registered."""
    dispatcher = Dispatcher(
        Registry(SPECS),
        events=[EventDecl(*declared) for declared in event_declarations()],
        ctx_names=SDK2_CTX_NAMES,
    )
    api = dispatcher.describe_api(HOOK_API_VERSION)
    api["views"] = describe_views()  # CL-859 W3a: the field shapes of the decision hooks' views, held to additions only
    return api


def _names(entries: Any) -> list[str]:
    """The names of one list of the hook API: of hooks (`name`), of events (`type`), or of a list or a map of names."""
    return [e if isinstance(e, str) else e.get("name") or e["type"] for e in entries]


def promised_api(api: dict[str, Any]) -> dict[str, Any]:
    """The hook API without the names of `NOT_PROMISED`."""
    out = dict(api)
    for key in api.keys() & NOT_PROMISED.keys():
        left_out, entries = NOT_PROMISED[key], api[key]
        kept = [] if EVERY in left_out else [n for n in _names(entries) if n not in left_out]
        out[key] = {n: entries[n] for n in kept} if isinstance(entries, dict) else [e for e, n in zip(entries, _names(entries), strict=True) if n in kept]
    return out


def unknown_rows(api: dict[str, Any], fields: Collection[str]) -> list[str]:
    """Rows of `NOT_PROMISED` for a name the code does not have (renamed or gone): each would leave out nothing, without a word."""
    known = {key: set(_names(api[key])) for key in NOT_PROMISED.keys() & api.keys()} | {"manifest": set(fields)}
    return [f"NOT_PROMISED: {key} has no {name!r}" for key, rows in NOT_PROMISED.items() for name in rows if name != EVERY and name not in known.get(key, ())]


def _as_the_loader_reads(schema: dict[str, Any]) -> None:
    """What the loader refuses in a manifest of this SDK and the model does not: the model also reads the manifest of another SDK,
    to leave that plugin out with a reason. Published before the first baseline, for a stricter schema is a break afterwards.
    A schema cannot say: the folder has the plugin's id, the file is at most 16 KiB, no features need each other in a circle."""
    fields, requires = schema["properties"], schema["$defs"]["Requires"]
    version_range = {"pattern": RANGE_PATTERN, "type": "string"}
    schema["required"] = [*schema["required"], "requires"]
    requires["required"] = ["hooks"]
    requires["properties"]["hooks"] = {**version_range, "title": requires["properties"]["hooks"]["title"]}
    features = requires["properties"]["features"]
    features["patternProperties"] = dict.fromkeys(features["patternProperties"], version_range)
    features["additionalProperties"] = False
    fields["id"]["not"] = {"const": CORE_PLUGIN}
    fields["title"]["pattern"] = r"\S"  # not only spaces
    for name in NOT_PROMISED["manifest"]:
        del fields[name]
    for name, known in (("commands", COMMAND_NAMES - NOT_PROMISED["commands"].keys()), ("hostTasks", CORE_TASKS.keys() - CORE_ONLY_TASKS)):
        fields[name]["uniqueItems"] = True
        fields[name]["items"] = {"enum": sorted(known), "type": "string"}
    # host tasks and the command that asks for them: both or neither
    asks = {"properties": {"commands": {"contains": {"const": "host_task.ask"}}}, "required": ["commands"]}
    tasks = {"properties": {"hostTasks": {"minItems": 1}}, "required": ["hostTasks"]}
    schema["allOf"] = [{"if": asks, "then": tasks}, {"if": tasks, "then": asks}]


def _refs(schema: dict[str, Any]) -> set[str]:
    """The names of the `$defs` that a `$ref` in the schema points to."""
    return {text.rsplit("/", 1)[1] for path, text, is_key in _walk(schema) if not is_key and path and path[-1] == "$ref"}


def manifest_schema() -> dict[str, Any]:
    schema = PluginManifest.model_json_schema(by_alias=True)
    _as_the_loader_reads(schema)
    # A field that is left out leaves its definitions behind, and a published definition is a promise too. One can hold another: repeat.
    while unused := schema["$defs"].keys() - _refs(schema):
        for name in unused:
            del schema["$defs"][name]
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"crewhub-plugin-manifest-sdk-{max(SUPPORTED_SDKS)}"
    return schema


def index() -> dict[str, Any]:
    return {
        "format": FORMAT,
        "hook_api": HOOK_API_VERSION,
        "sdks": list(SUPPORTED_SDKS),
        "status": {
            "called": "the server runs the function a plugin registered for this hook",
            "declared_only": "the hook is declared and the server runs no plugin code for it yet",
        },
    }


def render() -> tuple[dict[str, bytes], dict[str, Any]]:
    """Each file serialized ONCE, and those exact bytes parsed back: the patterns and the ledger read the parsed bytes (a tuple, a
    non-string key, anything the serializer turns into text is checked as the text it becomes), and the same bytes are written."""
    data = {"hook-api.json": promised_api(declared_api()), "plugin-manifest.schema.json": manifest_schema(), "index.json": index()}
    blobs = {name: _json(value).encode("utf-8") for name, value in data.items()}
    return blobs, {name: strict_loads(blob, name) for name, blob in blobs.items()}


# The lists the hook API must hold. The generator repeats `activate`'s assembly of the dispatcher, whose inputs default to empty: a
# forgotten input would give an empty list and a green check. (A shared assembly function for both is a later refactor.)
REQUIRED_LISTS = ("specs", "events", "ctx", "commands", "views")


def empty_lists(api: dict[str, Any]) -> list[str]:
    """Asked of the WHOLE API (`declared_api`): a list that is left out on purpose is empty in the published file."""
    return [
        f"hook-api.json: the list {name!r} is empty (an input of the dispatcher was not passed)"
        for name in REQUIRED_LISTS
        if not api.get(name)
    ]


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _all_hashes(files: dict[str, Any]) -> frozenset[str]:
    return frozenset(_sha(text) for data in files.values() for _path, text, _key in _walk(data))


def read_ledger() -> frozenset[str]:
    """The reviewed hashes; no ledger is an empty one (every text is then not reviewed)."""
    if not os.path.lexists(LEDGER):
        return frozenset()
    data = read_json(LEDGER, LEDGER.name)
    hashes = data.get("sha256") if isinstance(data, dict) and data.get("format") == 1 else None
    if not isinstance(hashes, list) or not all(isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes):
        raise SystemExit(f"{LEDGER.relative_to(ROOT)} is not a ledger (format 1, a list of sha256 hex)")
    return frozenset(hashes)


def committed() -> dict[str, Any]:
    """The published files this generator does not write, parsed from their committed bytes (absent ones are left out)."""
    paths = {name: OUT / name for name in HAND_FILES} | {f"released/{name}": RELEASED / name for name in RELEASED_FILES}
    return {name: read_json(path, name) for name, path in paths.items() if os.path.lexists(path)}  # strict, never through a symlink


def orphans() -> list[str]:
    """Entries of the folder (and of released/) that are not a known file, named by the hash of their name."""
    if not OUT.exists():
        return []
    unknown = [p for p in OUT.iterdir() if not (p.is_file() and p.name in KNOWN_FILES) and p != RELEASED]
    if RELEASED.exists():
        if RELEASED.is_dir():
            unknown += [p for p in RELEASED.iterdir() if not (p.is_file() and p.name in RELEASED_FILES)]
        else:
            unknown.append(RELEASED)
    return [
        f"docs/plugin-api/ holds an entry that is not a known file (path sha256 {_sha(str(p.relative_to(OUT)))})"
        for p in sorted(unknown)
    ]


def self_test(files: dict[str, Any]) -> list[str]:
    """The bites. Every rule has a planted example and catches it alone, naming the rule; allowed texts pass; a key is never printed;
    and against a ledger of the real output, a new description, a new enum value and a renamed key are each not reviewed."""
    planted = {
        "a URL": "see https://example-host.example/x",
        "a host name": "runs on build-box.de",
        "an IP address": "at fd00::1234",
        "a home folder": "in /home/someone/x",
        "an agent lane name": "asked by " + "-".join(("xy", "review")),  # built here: the push guard refuses the shape in a diff
        "a ticket key": "as " + "-".join(("AB", "123")) + " says",
        "an internal build step": "until " + " ".join(("step", "7")),
    }
    failures = []
    if set(planted) != {rule for rule, _ in RULES}:
        failures.append("self-test: every rule needs exactly one planted example")
    for rule, text in planted.items():
        if rule_hits(text) != [rule]:
            failures.append(f"self-test: {rule!r} did not catch its example alone ({rule_hits(text)})")
    allowed = (
        "https://json-schema.org/draft/2020-12/schema",
        f"{REPO_URL}/tree/develop/docs",
        "see https://crewhub.dev.",
        "ticket.created",
        "host_task.ask",
        "2.1.0",
    )
    failures += [f"self-test: an allowed text was refused ({rule_hits(t)})" for t in allowed if rule_hits(t)]
    if not rule_hits("https://github.com/someone/else") or not rule_hits("github.com"):
        failures.append("self-test: a GitHub address outside the public repository passed")
    planted_key = "build-box.de"
    printed = "\n".join(text_finds({"f": {"doc": {planted_key: "x"}}}, frozenset({_sha("doc")})))
    if planted_key in printed or "/doc (a key in it)" not in printed:
        failures.append("self-test: a key find printed the key, or not its parent path")
    ledger = _all_hashes(files)
    cases = (
        ("a new description", lambda d: d["hook-api.json"]["specs"][0].update(doc="a new sentence nobody read"), "nobody read"),
        ("a new enum value", lambda d: d["plugin-manifest.schema.json"]["properties"]["channel"]["enum"].append("zz-new"), "zz-new"),
        ("a renamed key", lambda d: d["index.json"].update(zzRenamed=d["index.json"].pop("sdks")), "zzRenamed"),
    )
    for label, change, planted_text in cases:
        data = json.loads(json.dumps(files))
        change(data)
        finds = text_finds(data, ledger)
        if not any("not reviewed" in f for f in finds) or planted_text in "\n".join(finds):
            failures.append(f"self-test: {label} was not refused as unreviewed, or its text was printed")
    if text_finds(files, ledger):
        failures.append("self-test: the real output is not clean against a ledger of itself")
    raw = {"doc": ("zz-tuple-text",), "flags": {True: "v"}, "map": {"0": "x"}}  # a tuple, a bool key, a numeric key
    reviewed = frozenset({_sha(s) for s in ("doc", "flags", "v", "map")})  # "x" not: its path must hide the key "0"
    finds = "\n".join(text_finds({"f": json.loads(_json(raw))}, reviewed))  # as `render` does: serialized, then parsed
    for label, text in (("a tuple's string", "zz-tuple-text"), ("a non-string key", "true"), ("a numeric key", "0")):
        if f"not reviewed (sha256 {_sha(text)})" not in finds:
            failures.append(f"self-test: {label} was not checked as published text")
    if "/map/<sha256:" not in finds:
        failures.append("self-test: an unreviewed numeric key was shown in a path")
    whole = declared_api()
    for name in REQUIRED_LISTS:
        if not empty_lists({**whole, name: []}):
            failures.append(f"self-test: an empty {name!r} list was not refused")
    published = {key: _names(files["hook-api.json"][key]) for key in REQUIRED_LISTS} | {"manifest": list(files["plugin-manifest.schema.json"]["properties"])}
    for key, rows in NOT_PROMISED.items():
        if any(name in published[key] or (name == EVERY and published[key]) for name in rows):
            failures.append(f"self-test: a name of {key!r} that is not promised is published")
    if files["plugin-manifest.schema.json"]["$defs"].keys() - _refs(files["plugin-manifest.schema.json"]):
        failures.append("self-test: a definition that nothing refers to is published")
    if not unknown_rows({**whole, "ctx": [n for n in whole["ctx"] if n != "timers"]}, PluginManifest.model_json_schema(by_alias=True)["properties"]):
        failures.append("self-test: a row of NOT_PROMISED for a name that is gone was not refused")
    spellings = ((str | None, typing.Optional[str], typing.Union[None, str]), (typing.Literal["b", "a"], typing.Literal["a", "b"]))  # noqa: UP007
    for same in spellings:
        if len({type_text(t) for t in same}) != 1:
            failures.append("self-test: one type written in different ways gave different texts")
    if type_text(typing.List[str]) != type_text(list[str]):  # noqa: UP006
        failures.append("self-test: typing.List[str] and list[str] gave different texts")
    different = ((str, int), (str | None, str), (list[str], list[int]), (dict[str, int], dict[str, str]), (tuple[list[int], ...], tuple[list[str], ...]))
    if any(type_text(a) == type_text(b) for a, b in different):
        failures.append("self-test: two different types gave one text")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="exit 1 when a file is stale, a text is not reviewed or a file is unknown")
    mode.add_argument("--record-reviewed", action="store_true", help="add every current text to the ledger, after reading it")
    mode.add_argument("--promote", action="store_true", help="a release step: the checked files become docs/plugin-api/released/")
    args = parser.parse_args()
    blobs, files = render()  # once: the self-test, the patterns and the ledger read `files`, the parsed `blobs` that are written
    failures = self_test(files)
    if failures:
        print("\n".join(failures))
        return 1
    found = links(OUT, ROOT)  # before anything is read or written: no file of the folder is followed or written through a symlink
    if found:
        print(f"docs/plugin-api/ holds {len(found)} symlinks (none is followed); replace them by files")
        return 1
    try:
        return run(args, blobs, files)
    except Refused as exc:
        print(f"refused: {exc}")
        return 1
    except (KeyError, TypeError, AttributeError, IndexError) as exc:  # a file of an unexpected shape: no text of it is printed
        print(f"refused: a file of docs/plugin-api/ does not have the expected shape ({type(exc).__name__})")
        return 1


def run(args: argparse.Namespace, blobs: dict[str, bytes], files: dict[str, Any]) -> int:
    whole = declared_api()
    wrong = empty_lists(whole) + unknown_rows(whole, PluginManifest.model_json_schema(by_alias=True)["properties"])
    if wrong:
        print("\n".join(wrong))
        return 1
    published = files | committed()  # every published file of the folder: the generated ones and the deprecation list and baseline
    hits = text_finds(published, None)  # the patterns, in every mode: nothing that breaks one is ever written
    if hits:
        print("\n".join(hits))
        print("the generated plugin docs hold text that may not be public (above: file, path and rule only); fix the text in the code")
        return 1
    if args.record_reviewed:
        unseen = [name for name, blob in blobs.items() if not (OUT / name).exists() or (OUT / name).read_bytes() != blob]
        if unseen:
            print(f"not recorded: {', '.join(unseen)} differ from the code; run `{GEN}`, read `git diff docs/plugin-api/`, then record")
            return 1
        hashes = sorted(_all_hashes(published))
        LEDGER.write_text(_json({"format": 1, "sha256": hashes}), encoding="utf-8")
        print(f"{LEDGER.relative_to(ROOT)}: {len(hashes)} reviewed texts")
        return 0
    if not (args.check or args.promote):
        OUT.mkdir(parents=True, exist_ok=True)
    stale = sum(
        emit(OUT / name, blob, check=args.check or args.promote, fix=FIX, source="from the code", show_diff=False)
        for name, blob in blobs.items()
    )
    unreviewed = [f for f in text_finds(published, read_ledger()) if "not reviewed" in f]
    if unreviewed:
        print("\n".join(unreviewed))
        print(f"{len(unreviewed)} published texts are not reviewed: {REVIEW}")
    unknown = orphans() if args.check or args.promote else []
    if unknown:
        print("\n".join(unknown))
    if stale or unreviewed or unknown:
        if args.promote:
            print("not promoted: released/ is unchanged")
        return 1
    return promote(blobs) if args.promote else 0


def promote(blobs: dict[str, bytes]) -> int:
    """A release step, after the whole --check above passed: the exact candidate bytes (the fresh generated files and the committed
    deprecation list) are compared with the current baseline BEFORE anything is replaced, then become released/ in one swap."""
    candidate = {name: blobs[name] for name in compat.FILES if name in blobs}
    candidate["deprecations.json"] = read_bytes(OUT / "deprecations.json", "deprecations.json")
    parsed = {name: strict_loads(data, name) for name, data in candidate.items()}
    finds = text_finds(parsed, read_ledger())  # the bytes read here, not only those --check read: patterns and ledger once more
    if finds:
        print("\n".join([*finds, "not promoted: released/ is unchanged"]))
        return 1
    previous = compat.load_baseline(RELEASED)
    own = compat.version(parsed["hook-api.json"]["version"], "hook-api.json")
    if previous is None:
        issues = compat.deprecation_issues(parsed["deprecations.json"], own, "deprecations.json")
        issues += compat.views_issues(parsed["hook-api.json"], "candidate")
        note = "the first release"
    else:
        issues, note = compat.compare(previous, parsed)
    if issues:
        print("\n".join([*issues, compat.END, "not promoted: released/ is unchanged"]))
        return 1
    tried, passed = compat.unguarded(parsed)  # this baseline must bite: no name of it may go unseen in a later release
    if passed:
        print("\n".join([*passed, "not promoted: released/ is unchanged"]))
        return 1
    new, old = OUT / "released.new", OUT / "released.old"
    if os.path.lexists(new) or os.path.lexists(old):
        print("not promoted: released.new or released.old of an earlier run is there; read it and remove it by hand")
        return 1
    new.mkdir()
    for name, data in candidate.items():
        with open(new / name, "xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
    # the swap: two renames in one folder. A stop between them leaves released.old and no released/: both checks refuse that
    # state, and renaming released.old back to released restores the previous baseline.
    os.rename(RELEASED, old)
    os.rename(new, RELEASED)
    for name in RELEASED_FILES:
        if os.path.lexists(old / name):
            (old / name).unlink()
    old.rmdir()
    print(f"docs/plugin-api/released/ is now hook API {'.'.join(map(str, own))}" + (f" ({note})" if note else ""))
    print(f"each of its {tried} names is held: a later release that drops one is refused")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
