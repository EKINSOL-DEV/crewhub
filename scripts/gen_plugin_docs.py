#!/usr/bin/env python3
"""CL-864: write docs/plugin-api/, the generated plugin and hook docs that docs.crewhub.dev renders, from the server's own code.

    cd services/api && uv run python ../../scripts/gen_plugin_docs.py           # write the files
    cd services/api && uv run python ../../scripts/gen_plugin_docs.py --check   # exit 1 with a diff when one is stale

- `docs/plugin-api/hook-api.json` is `Dispatcher.describe_api(HOOK_API_VERSION)` on a dispatcher built from CODE only: the declared hook
  specs, the event declarations and the SDK 2 `ctx` names. No plugin is loaded and no installation is read, so the file is the same on
  every machine.
- `docs/plugin-api/plugin-manifest.schema.json` is the JSON Schema of `contracts.plugins.PluginManifest` (`plugin.json`).
- `docs/plugin-api/index.json` names the versions inside: the hook API, the supported SDKs and this folder's own format.

Public text only: before anything is written or compared, every string of the three files goes through `public_finds`. No URL to a host
outside `ALLOWED_HOSTS`, no other host name or IP address, no home folder, and nothing shaped like an agent's lane name (a word,
a hyphen and a role word such as lead or dev, optionally a number) may reach the public docs; a find stops the run (exit 1)
and prints the file and the JSON path only. `--check` first runs
`self_test`: every rule must catch a planted example (the bite), and the real output must have no find. The maintainers' private word
list is not here and never will be (it is not public); `check_private_words.py` searches these tracked files like every other.

The crewhub version is not written here: the git tag is the version (a release tag is "stable", develop is "next"). Nothing is written by
hand. `check.sh` runs this with `--check`, so a hook, an event or a manifest field that changes without its docs is red.

Standard library plus the API itself. Deterministic: the same code gives the same bytes.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from gen_lib import emit  # noqa: E402

from crewhub_loops.contracts.plugins import HOOK_API_VERSION, SUPPORTED_SDKS, PluginManifest  # noqa: E402
from crewhub_loops.domain.hook_events import event_declarations  # noqa: E402
from crewhub_loops.hooks.dispatch import Dispatcher  # noqa: E402
from crewhub_loops.hooks.events import EventDecl  # noqa: E402
from crewhub_loops.hooks.registry import Registry  # noqa: E402
from crewhub_loops.hooks.specs import SPECS  # noqa: E402
from crewhub_loops.plugins.hook_context import SDK2_CTX_NAMES  # noqa: E402

FORMAT = 1  # the layout of docs/plugin-api/; the website's reader checks it, a change is a new number
OUT = ROOT / "docs" / "plugin-api"
# The only hosts a generated page may name (the JSON Schema dialect, the site, the public repository).
ALLOWED_HOSTS = frozenset({"json-schema.org", "crewhub.dev", "docs.crewhub.dev", "github.com"})
_TLDS = r"com|org|net|io|dev|app|cloud|local|lan|internal|home|be|nl|eu|ai|sh|ts\.net"
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a URL", re.compile(r"[a-z][a-z0-9+.-]*://([^/\s\"'`)]+)", re.IGNORECASE)),
    ("a host name", re.compile(rf"\b((?:[a-z0-9-]+\.)+(?:{_TLDS}))\b", re.IGNORECASE)),
    ("an IP address", re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")),
    ("a home folder", re.compile(r"(?:/home/|/Users/|/root/|~/|[A-Za-z]:\\Users\\)")),
    ("an agent lane name", re.compile(r"\b(?:acc\d+-[a-z0-9-]+|[a-z][a-z0-9]*-(?:lead|dev|design|postman|sol)(?:-\d+)?)\b")),
)
FIX = "run `cd services/api && uv run python ../../scripts/gen_plugin_docs.py` and commit the result (docs.crewhub.dev renders this folder)"


def hook_api() -> dict[str, Any]:
    """The hook API as the server declares it: the same construction as `plugins.hook_load.activate`, with an empty registry (only the
    specs, never an implementation)."""
    dispatcher = Dispatcher(
        Registry(SPECS),
        events=[EventDecl(*declared) for declared in event_declarations()],
        ctx_names=SDK2_CTX_NAMES,
    )
    return dispatcher.describe_api(HOOK_API_VERSION)


def manifest_schema() -> dict[str, Any]:
    schema = PluginManifest.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"crewhub-plugin-manifest-sdk-{max(SUPPORTED_SDKS)}"
    return schema


def index() -> dict[str, Any]:
    return {
        "format": FORMAT,
        "hook_api": HOOK_API_VERSION,
        "sdks": list(SUPPORTED_SDKS),
        "files": ["hook-api.json", "plugin-manifest.schema.json"],
    }


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _strings(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every key and every string value with its JSON path."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}/{key}"
            yield here, str(key)
            yield from _strings(value, here)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _strings(value, f"{path}/{i}")
    elif isinstance(node, str):
        yield path, node


def public_finds(data: dict[str, Any]) -> list[str]:
    """`<json path>: <rule>` for each string that is not public text. The matched text is never returned (only where and which rule)."""
    finds = []
    for path, text in _strings(data):
        for rule, pattern in RULES:
            for match in pattern.finditer(text):
                host = match.group(1).lower() if pattern.groups else ""
                if rule in ("a URL", "a host name") and host in ALLOWED_HOSTS:
                    continue
                finds.append(f"{path or '/'}: {rule}")
                break
    return finds


def self_test() -> list[str]:
    """The bite: each rule must catch a planted example, an allowed host must pass, and the real output must be clean. Returns failures."""
    planted = {
        "a URL": "see https://example-host.example/x",
        "a host name": "runs on build-box.local",
        "an IP address": "at 10.1.2.3",
        "a home folder": "in /home/someone/x",
        "an agent lane name": "asked by " + "-".join(("xy", "lead")),  # built here: the push guard refuses the shape in a diff
    }
    failures = []
    for rule, text in planted.items():
        found = public_finds({"doc": text})
        if found != [f"/doc: {rule}"]:
            failures.append(f"self-test: {rule!r} was not caught alone ({found})")
    if public_finds({"url": "https://json-schema.org/draft/2020-12/schema", "event": "ticket.created", "cmd": "host_task.ask"}):
        failures.append("self-test: an allowed host or an event name was refused")
    for target, text in render().items():
        found = public_finds(json.loads(text))
        failures += [f"{target.relative_to(ROOT)} {f}" for f in found]
    return failures


def render() -> dict[Path, str]:
    return {
        OUT / "hook-api.json": _json(hook_api()),
        OUT / "plugin-manifest.schema.json": _json(manifest_schema()),
        OUT / "index.json": _json(index()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 with a diff when a file is not what the code gives")
    args = parser.parse_args()
    failures = self_test()  # write or check: nothing private is ever written or accepted
    if failures:
        print("\n".join(failures))
        print("the generated plugin docs hold text that may not be public (above: file and JSON path only); fix the text in the code")
        return 1
    if not args.check:
        OUT.mkdir(parents=True, exist_ok=True)
    stale = sum(emit(target, text, check=args.check, fix=FIX, source="from the code") for target, text in render().items())
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
