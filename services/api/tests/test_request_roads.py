"""CL-949: every place in the server that writes a right, a membership, a switch, or whether an
agent, a project or an account is on, also ends the open requests about it (`request_ends`).
Read from the source, so a new place shows up by itself."""

import ast
import re
from pathlib import Path

import crewhub_loops

SRC = Path(crewhub_loops.__file__).parent
_ROW = r"(?:INSERT(?: OR \w+)? INTO|REPLACE INTO|DELETE FROM|UPDATE)"
_GONE = r"(?:INSERT(?: OR \w+)? INTO|REPLACE INTO|DELETE FROM)"
# `{}`: a part of the statement that is filled in: it can be any column
WRITES: list[tuple[str, set[str]]] = [
    (rf"{_ROW} agent_rights\b", {"right_changed"}),
    (rf"{_ROW} agent_projects\b", {"membership_changed"}),
    (rf"{_ROW} project_features\b", {"setting_changed"}),
    (rf"{_GONE} agents\b", {"agent_made_or_removed"}),
    (r"UPDATE agents SET [^?]*?(?:\bdisabled\b|\{\})", {"agent_switched"}),
    (r"UPDATE agents SET is_crewhub_lead", {"lead_changed"}),
    (r"DELETE FROM projects\b", {"project_switched"}),
    (r"UPDATE projects SET (?:(?! WHERE ).)*?(?:\barchived_at\b|\{\})", {"project_switched"}),
    (r"UPDATE users SET (?:(?! WHERE ).)*?(?:\bdisabled\b|\brole\b|\{\})", {"account_switched"}),
]
# where there is nothing to end, and why; a line that is not needed any more is refused
NOT_NEEDED = {
    "domain/agents.py:_delete_agent_rows": "remove_agent_in_tx calls it, and ends them",
    "domain/projects.py:create_project_tx": "the project is new: no request can be about it",
    "domain/projects.py:apply_project_update": "it never writes whether the project is on",
    "domain/rules.py:set_rules": "a rule is no switch that can be asked for",
    "seed/config_loader.py:insert_agent": "only a name that is not there; `state` refuses the rest",
    "seed/config_loader.py:_seed_release": "the first filling of an empty database",
}


def _text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return ""


def _roads(source: str) -> dict[str, set[str]]:
    """Per function that writes such a row: the endings of which it must call one, and does not."""
    found: dict[str, set[str]] = {}
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        nodes = list(ast.walk(function))
        said = [" ".join(_text(n).split()) for n in nodes]
        called = {
            n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            for n in nodes
            if isinstance(n, ast.Call)
        }
        if "cas_write" in called and "project_features" in said:
            said.append("UPDATE project_features")
        for pattern, endings in WRITES:
            if any(re.search(pattern, text) for text in said) and not endings & called:
                found.setdefault(function.name, set()).update(endings)
    return found


def test_every_place_that_changes_access_ends_the_open_requests_about_it() -> None:
    tables = re.compile(
        r"agent_rights|agent_projects|project_features|(?:INTO|UPDATE|FROM) (?:agents|projects|users)\b"
    )
    missing = {}
    for path in SRC.rglob("*.py"):
        source = path.read_text()
        if re.search(r"INSERT|UPDATE|DELETE|cas_write\(", source) and tables.search(source):
            for name, endings in _roads(source).items():
                missing[f"{path.relative_to(SRC).as_posix()}:{name}"] = sorted(endings)
    assert missing.keys() == NOT_NEEDED.keys(), missing


def test_a_new_place_is_found() -> None:
    for statement in (
        '"DELETE FROM agent_rights WHERE id = ?"',
        '"UPDATE agents SET revision = 2, disabled = 1 WHERE principal_id = ?"',
        '"UPDATE projects SET revision = ?," " archived_at = ? WHERE id = ?"',
        'f"UPDATE users SET {parts} WHERE principal_id = ?"',
    ):
        assert _roads(f"def road(tx):\n    tx.execute({statement})"), statement
    assert not _roads('def look(tx):\n    tx.execute("SELECT 1 FROM agent_rights")')
