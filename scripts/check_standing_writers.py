#!/usr/bin/env python3
"""CL-917: who leads or belongs to a project, and what an account is, decides its project roles. So
every statement that writes one of those facts must write the roles in the same transaction, or
say why it changes none. This check finds each function with such a statement and compares it with
`scripts/standing-writers.txt` (place | table: what | roles), both ways: a new place and a line
without a place are both refused. The test `test_standing_roles.py` shows that the roads that
write roles write the right ones.

It reads the text of the code and does not replace a review. A statement whose columns cannot be read always
needs a line. The line names what is written, so one more column needs a new line too. A few
planted cases run first.

Two places have a `?` (`OPEN`): they choose their columns at run time. Their fields are written out
in `services/api/tests/test_standing_fields.py`, so one more field is red there. A `?` at any other
place is refused, listed or not: name the columns in the statement, or ask the coordinator.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from files_in import files_in

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"
LISTED = Path(__file__).resolve().parent / "standing-writers.txt"
# Per table the columns that a role depends on. None: every write counts.
FACTS: dict[str, frozenset[str] | None] = {
    "agent_projects": None,
    "agent_rights": None,
    "projects": frozenset({"lead_id"}),
    "users": frozenset({"role", "disabled"}),
    "agents": frozenset(
        [
            "role",
            "disabled",
            "successor_id",
            "is_operator",
            "is_crewhub_lead",
            "is_builder_reader",
            "reader",
            "viewer",
            "external",
        ]
    ),
}
OPEN = {"auth/store.py::AuthStore.update_user", "domain/projects.py::apply_project_update"}
END = re.compile(r"\b(WHERE|RETURNING)\b", re.IGNORECASE)
UNKNOWN = "{}"  # a part of the statement that is put together at run time
WRITE = re.compile(
    r"\b(INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|DELETE\s+FROM|UPDATE(?:\s+OR\s+\w+)?)\s+"
    r"(?:\w+\.)?(" + "|".join(FACTS) + r")\b(.*)",
    re.IGNORECASE | re.DOTALL,
)


def _text(node: ast.AST) -> str | None:
    """The text of a string, also one that is put together: `+`, `%`, `.format` and an f-string.
    A part that is only known at run time is `UNKNOWN`. None: no text in it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(part.value) if isinstance(part, ast.Constant) else UNKNOWN for part in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        if left is None and right is None:
            return None
        return (UNKNOWN if left is None else left) + (UNKNOWN if right is None else right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        text = _text(node.left)
        return None if text is None else re.sub(r"%(\(\w+\))?[sdr]", UNKNOWN, text)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        text = _text(node.func.value)
        return None if text is None else re.sub(r"\{[^{}]*\}", UNKNOWN, text)
    return None


def _assignments(rest: str) -> list[str]:
    """What stands between SET and WHERE, one text per column. Brackets count: a comma or a WHERE
    inside a subselect ends nothing."""
    parts, depth, at = [""], 0, 0
    while at < len(rest):
        here = rest[at]
        if depth == 0 and END.match(rest, at):
            break
        depth += (here == "(") - (here == ")")
        if here == "," and depth == 0:
            parts.append("")
        else:
            parts[-1] += here
        at += 1
    return parts


def _writes(statement: str) -> tuple[str, set[str]] | None:
    """The table of a statement that writes a fact, and what it writes: `new`, `gone`, the columns
    that are facts, or `?` for a column that cannot be read (`UNKNOWN`, a list of columns in
    brackets, or nothing at all). None: it writes no fact."""
    found = WRITE.search(re.sub(r"[\"`\[\]]", "", statement))
    if found is None:
        return None
    verb, table, rest = found[1].upper(), found[2].lower(), found[3]
    facts = FACTS[table]
    if not verb.startswith("UPDATE"):
        return table, {"gone" if verb.startswith("DELETE") else "new"}
    rest = re.sub(r"^\s*SET\b", "", rest, flags=re.IGNORECASE)
    columns = set()
    for part in _assignments(rest):
        column = re.match(r"\s*(\w+)\s*=", part)
        if column is None or UNKNOWN in part:
            columns.add("?")
        elif facts is None or column[1].lower() in facts:
            columns.add(column[1].lower())
    return (table, columns) if columns else None


def places(name: str, text: str) -> set[tuple[str, str]]:
    """(file::function, `table: what it writes`) of every function that writes a fact."""
    found: dict[tuple[str, str], set[str]] = {}

    def walk(node: ast.AST, inside: str, joined: bool = False) -> None:
        for child in ast.iter_child_nodes(node):
            text = _text(child)
            if text is not None:
                # The parts of a text that is put together are read once, as a whole. A call
                # inside it can still hold a statement of its own.
                for statement in () if joined else text.split(";"):
                    if written := _writes(statement):
                        place = (f"{name}::{inside}", written[0])
                        found.setdefault(place, set()).update(written[1])
                walk(child, inside, joined=True)
                continue
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            walk(child, f"{inside}.{child.name}".removeprefix("-.") if named else inside)

    walk(ast.parse(text), "-")
    return {(at, f"{table}: {', '.join(sorted(what))}") for (at, table), what in found.items()}


def listed(text: str) -> set[tuple[str, str]]:
    out = set()
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 3 or not all(parts):
            raise SystemExit(
                f"standing-writers.txt: not `place | table: what | roles`: {line}"
            )
        out.add((parts[0], parts[1]))
    return out


def bites() -> list[str]:
    cases: dict[str, str | None] = {
        "'INSERT INTO agent_projects (agent_id) VALUES (?)'": "agent_projects: new",
        "'DELETE FROM agents WHERE principal_id = ?'": "agents: gone",
        "'UPDATE projects SET sort = ?, lead_id = ? WHERE id = ?'": "projects: lead_id",
        "'update users set role=? where principal_id=?'": "users: role",
        "f'UPDATE projects SET {sets} WHERE id = ?'": "projects: ?",
        "'UPDATE projects SET sort = ? WHERE lead_id = ?'": None,
        "f'UPDATE projects SET sort = ? WHERE id IN ({marks})'": None,
        "'UPDATE agents SET host_label = ? WHERE disabled = 0'": None,
        "'UPDATE agents SET sort = (SELECT 1 FROM t WHERE a = b), reader = 1'": "agents: reader",
        "'UPDATE agents SET sort = (SELECT role FROM t WHERE role = 1), host = 1'": None,
        "'UPDATE users SET ' + columns + ' WHERE id = ?'": "users: ?",
        "'UPDATE users SET sort = ?, ' + more": "users: ?",
        "'UPDATE users SET %s WHERE id = ?' % columns": "users: ?",
        "'UPDATE users SET {} WHERE id = ?'.format(columns)": "users: ?",
        "'UPDATE users SET (sort, role) = (?, ?)'": "users: ?",
        "'UPDATE \"users\" SET \"role\" = ?, sort = ?'": "users: role",
        "'UPDATE users SET sort = ? WHERE id IN (%s)' % marks": None,
        "'UPDATE agents SET ' 'disabled = ?, is_operator = ?'": "agents: disabled, is_operator",
        "'SELECT role FROM agents'": None,
        "'UPDATE projects SET sort = 1; UPDATE users SET role = ?'": "users: role",
        "'n: ' + str(tx.execute('UPDATE users SET role = ?').rowcount)": "users: role",
        "'n: %s' % tx.execute('UPDATE users SET role = ?').rowcount": "users: role",
        "'n: {}'.format(tx.execute('UPDATE users SET role = ?').rowcount)": "users: role",
        "f'n: {tx.execute(\"UPDATE users SET role = ?\").rowcount}'": "users: role",
        "'UPDATE main.users SET role = ?'": "users: role",
        "'UPDATE agents SET disabled = 1,' + ' reader = 0 WHERE id = ?'": "agents: disabled, reader",
    }
    return [
        text
        for text, table in cases.items()
        if places("m", f"def f(tx):\n    tx.execute({text})\n")
        != ({("m::f", table)} if table else set())
    ]


def main() -> int:
    if missed := bites():
        print("standing writers: a planted case was judged wrong:", *missed, sep="\n")
        return 1
    found: set[tuple[str, str]] = set()
    for base, root in ((SRC, SRC), (ROOT / "plugins", ROOT)):
        for path in files_in(base):
            parts = path.relative_to(root).parts
            if "tests" not in parts and "node_modules" not in parts:
                found |= places("/".join(parts), path.read_text(encoding="utf-8"))
    known = listed(LISTED.read_text(encoding="utf-8"))
    for place, table in sorted(found - known):
        print(
            f"standing writers: {place} writes {table}. Write the project roles in the same"
        )
        print("  transaction (domain/restriction.py), and add the agreed line")
    for place, table in sorted(known - found):
        print(
            f"standing writers: {place} ({table}) is listed but not there any more: remove it"
        )
    closed = sorted((at, what) for at, what in found | known if "?" in what and at not in OPEN)
    for place, table in closed:
        print(f"standing writers: {place} ({table}): its columns cannot be read. Name them in the")
        print("  statement, or ask the coordinator: a line with a `?` is not enough")
    if found != known or closed:
        return 1
    print(f"standing writers: ok ({len(found)} listed places)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
