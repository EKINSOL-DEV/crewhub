"""CL-949: every place in the server that writes a right, a membership, a switch, or whether an
agent, a project or an account is on, also ends the open requests about it (`request_ends`).
Read from the source, so a new place shows up by itself."""

import ast
import re
import textwrap
from collections.abc import Iterator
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
# a function that is the write itself: whoever CALLS it has to end the requests
WRITERS = {
    "set_disabled_in_tx": {"agent_switched"},
    "_change_account": {"account_switched"},
    "_make_lead": {"lead_changed"},
}
# where there is nothing to end, and why; a line that is not needed any more is refused
NOT_NEEDED = {
    "domain/agents.py:_delete_agent_rows": "remove_agent_in_tx calls it, and ends them",
    "domain/projects.py:create_project_tx": "the project is new: no request can be about it",
    "domain/projects.py:apply_project_update": "it never writes whether the project is on",
    "domain/rules.py:set_rules": "a rule is no switch that can be asked for",
    "seed/config_loader.py:insert_agent": "only a name that is not there; `state` refuses the rest",
    "seed/config_loader.py:_seed_release": "the first filling of an empty database",
}


SQL = re.compile(r"INSERT|REPLACE|UPDATE|DELETE")
MAYBE = (
    "agent_rights",
    "agent_projects",
    "project_features",
    *(
        f"{v} {t}"
        for v in ("INTO", "UPDATE", "DELETE FROM")
        for t in ("agents", "projects", "users")
    ),
    *WRITERS,
)


def _maybe(source: str) -> bool:
    return any(part in source for part in MAYBE)


def _text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return ""


def _functions(source: str) -> Iterator[ast.AST]:
    """The functions and methods that may hold such a write. Only these are parsed: it is fast."""
    if not _maybe(source):
        return
    for block in re.split(r"^(?=(?:async )?def |class |@)", source, flags=re.M):
        parts = re.split(r"^(?=    (?:async )?def )", block, flags=re.M)
        for part in parts if block.startswith("class ") else [block]:
            if _maybe(part) and re.match(r" *(?:async )?def ", part):
                yield ast.parse(textwrap.dedent(part)).body[0]


def _roads(source: str) -> dict[str, set[str]]:
    """Per function that writes such a row, or calls a writer: the endings of which it must call
    one, and does not."""
    found: dict[str, set[str]] = {}
    for function in _functions(source):
        assert isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        nodes = list(ast.walk(function))
        texts = {text for n in nodes if (text := _text(n))}
        said = [" ".join(t.split()) for t in texts if t == "project_features" or SQL.search(t)]
        called = {
            n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            for n in nodes
            if isinstance(n, ast.Call)
        }
        if "cas_write" in called and "project_features" in said:
            said.append("UPDATE project_features")
        needed = [e for pattern, e in WRITES if any(re.search(pattern, text) for text in said)]
        needed += [endings for name, endings in WRITERS.items() if name in called]
        for endings in needed:
            if not endings & called:
                found.setdefault(function.name, set()).update(endings)
    return found


def test_every_place_that_changes_access_ends_the_open_requests_about_it() -> None:
    missing: dict[str, list[str]] = {}
    writers = {}
    for path in SRC.rglob("*.py"):
        for name, endings in _roads(path.read_text()).items():
            if endings == WRITERS.get(name):
                writers[name] = endings
            else:
                missing[f"{path.relative_to(SRC).as_posix()}:{name}"] = sorted(endings)
    assert missing.keys() == NOT_NEEDED.keys(), missing
    assert writers == WRITERS  # each still is the write itself


def test_a_new_place_is_found() -> None:
    for statement in (
        '"DELETE FROM agent_rights WHERE id = ?"',
        '"UPDATE agents SET revision = 2, disabled = 1 WHERE principal_id = ?"',
        '"UPDATE projects SET revision = ?," " archived_at = ? WHERE id = ?"',
        'f"UPDATE users SET {parts} WHERE principal_id = ?"',
    ):
        assert _roads(f"def road(tx):\n    tx.execute({statement})"), statement
    for writer in WRITERS:
        assert _roads(f"class Store:\n    def road(self):\n        {writer}(tx, 'x', True)"), writer
    assert not _roads('def look(tx):\n    tx.execute("SELECT 1 FROM agent_rights")')
