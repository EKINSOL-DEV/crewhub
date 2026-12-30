"""CL-905: what we show a plugin maker fits the schema we publish. Our own six `plugin.json` files and
the examples in the guide and in the skill, against `docs/plugin-api/plugin-manifest.schema.json`."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.plugins import fit

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((ROOT / "docs/plugin-api/plugin-manifest.schema.json").read_text())
PROSE = {"$id", "$schema", "$defs", "title", "description", "default", "then"}  # `then`: with `if`
TYPES: dict[str, type] = {"object": dict, "array": list, "string": str, "integer": int}


def wrong(value: Any, schema: dict[str, Any], at: str = "plugin.json") -> list[str]:
    """What the schema refuses. It knows the keywords the file uses and fails on any other."""
    out: list[str] = []
    for word, rule in schema.items():
        ok = True
        if word == "$ref":
            out += wrong(value, SCHEMA["$defs"][rule.removeprefix("#/$defs/")], at)
        elif word == "type":
            ok = type(value) is TYPES[rule]
        elif word == "enum":
            ok = value in rule
        elif word == "const":
            ok = value == rule
        elif word == "not":
            ok = bool(wrong(value, rule, at))
        elif word == "allOf":
            out += [w for part in rule for w in wrong(value, part, at)]
        elif word == "if":
            out += [] if wrong(value, rule, at) else wrong(value, schema["then"], at)
        elif word == "required":
            ok = set(rule) <= set(value)
        elif word == "properties":
            out += [w for k in rule.keys() & value for w in wrong(value[k], rule[k], f"{at}.{k}")]
        elif word == "patternProperties":
            for k, v in value.items():
                out += [w for p, r in rule.items() if re.search(p, k) for w in wrong(v, r, at)]
        elif word == "additionalProperties":
            assert rule is False
            patterns = schema.get("patternProperties", {})
            unknown = {k for k in value if not any(re.search(p, k) for p in patterns)}
            unknown -= schema.get("properties", {}).keys()
            out += [f"{at}: {k} is not a field" for k in sorted(unknown)]
        elif word == "items":
            out += [w for v in value for w in wrong(v, rule, at)]
        elif word == "contains":
            ok = any(not wrong(v, rule, at) for v in value)
        elif word == "uniqueItems":
            ok = len(value) == len(set(value))
        elif word in ("minItems", "minLength"):
            ok = len(value) >= rule
        elif word in ("maxItems", "maxLength", "maxProperties"):
            ok = len(value) <= rule
        elif word == "pattern":
            ok = re.search(rule, value) is not None
        else:
            assert word in PROSE, f"this test does not know the keyword {word}"
        if not ok:
            out.append(f"{at}: {word}")
    return out


def examples(page: str) -> list[dict[str, Any]]:
    """Every JSON block of the page that is a whole `plugin.json`."""
    blocks = re.findall(r"```json\n(.*?)```", (ROOT / page).read_text(), re.S)
    return [b for b in map(json.loads, blocks) if "sdk" in b]


SHIPPED = {p.parent.name: json.loads(p.read_text()) for p in ROOT.glob("plugins/*/plugin.json")}


def test_our_own_plugins_and_the_examples_fit_the_published_schema() -> None:
    assert len(SHIPPED) == len(fit.SHIPPED_PLUGINS)
    shown = [(name, manifest) for name, manifest in SHIPPED.items()]
    for page in ("docs/plugins.md", "skills/crewhub-plugin/SKILL.md"):
        found = examples(page)
        assert found, f"{page} has no example"
        shown += [(page, manifest) for manifest in found]
    assert {name: found for name, manifest in shown if (found := wrong(manifest, SCHEMA))} == {}


@pytest.mark.parametrize(
    "change",
    [{"secrets": []}, {"hosts": []}, {"commands": ["host_task.ask"]}, {"title": " "}, {"sdk": 1}],
)
def test_the_schema_refuses_what_it_does_not_promise(change: dict[str, Any]) -> None:
    assert wrong(SHIPPED["hello"] | change, SCHEMA)
