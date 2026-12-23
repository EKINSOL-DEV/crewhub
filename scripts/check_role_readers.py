#!/usr/bin/env python3
"""CL-917: a stored project role alone allows nothing. `domain/held_roles.py` is the one place that
says which roles an account may use, because it also looks at the account, the membership and the
lead. This check finds every function that names the table `project_roles`, uses
`project_access.live_roles`, `live_roles_of` or `restriction._live_rows`, or asks `decide_by_roles` or
`role_contents.decide_change`, and compares it with `scripts/role-readers.txt` (place | what | why), both ways: a new place and a line without
a place are both refused. It reads the text of the code and
does not replace a review. A few planted cases run first.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from files_in import files_in

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"
LISTED = Path(__file__).resolve().parent / "role-readers.txt"
USES = ("live_roles", "live_roles_of", "_live_rows", "decide_by_roles", "decide_change")


def _uses(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "project_roles" if "project_roles" in node.value.lower() else None
    if isinstance(node, ast.ImportFrom):
        return next((a.name for a in node.names if a.name in USES), None)
    if isinstance(node, ast.Name) and node.id in USES:
        return node.id
    if isinstance(node, ast.Attribute) and node.attr in USES:
        return node.attr
    return None


def _is_docstring(parent: ast.AST, child: ast.AST) -> bool:
    return (
        isinstance(parent, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        and child is parent.body[0]
        and isinstance(child, ast.Expr)
        and isinstance(child.value, ast.Constant)
        and isinstance(child.value.value, str)
    )


def _snapshot_fields(tree: ast.AST) -> set[ast.AST]:
    """The uses of `project.live_roles` that are a FIELD of the preview's own snapshot and not a
    read. Never a call, and nothing in a module that imports something under the name `project`."""
    names = [
        a.asname or a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for a in node.names
    ]
    if "project" in names:
        return set()
    called = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
    return {
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr == "live_roles"
        and isinstance(node.value, ast.Name)
        and node.value.id == "project"
        and node not in called
    }


def places(name: str, text: str) -> set[tuple[str, str]]:
    """(file::function, what) of every use in one module; its own definitions do not count."""
    found: set[tuple[str, str]] = set()
    tree = ast.parse(text)
    fields = _snapshot_fields(tree)

    def walk(node: ast.AST, inside: str) -> None:
        for child in ast.iter_child_nodes(node):
            if _is_docstring(node, child):
                continue
            if isinstance(node, ast.AnnAssign) and child is node.target:
                continue  # the declaration of a field, not a use
            what = None if child in fields else _uses(child)
            if what:
                found.add((f"{name}::{inside}", what))
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            walk(child, f"{inside}.{child.name}".removeprefix("-.") if named else inside)

    walk(tree, "-")
    return found


def listed(text: str) -> set[tuple[str, str]]:
    out = set()
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 3 or not all(parts):
            raise SystemExit(f"role-readers.txt: not `place | what | why`: {line}")
        out.add((parts[0], parts[1]))
    return out


def bites() -> list[str]:
    cases = {
        "def f(tx):\n    tx.query('SELECT 1 FROM project_roles')\n": {("m::f", "project_roles")},
        "class C:\n    def f(self):\n        return access.live_roles(1, 2)\n": {
            ("m::C.f", "live_roles")
        },
        "def f(tx):\n    return access.live_roles_of(tx, 1, 2)\n": {("m::f", "live_roles_of")},
        "def f(tx):\n    return restriction._live_rows(tx, 1)\n": {("m::f", "_live_rows")},
        "from x import live_roles as r\n": {("m::-", "live_roles")},
        "def f():\n    return check.decide_by_roles()\n": {("m::f", "decide_by_roles")},
        "def f():\n    return contents.decide_change()\n": {("m::f", "decide_change")},
        "def f(t):\n    return t.query(f'SELECT {1} FROM PROJECT_ROLES')\n": {
            ("m::f", "project_roles")
        },
        "def f(project):\n    'About project_roles.'\n    return project.live_roles\n": set(),
        "def f(project):\n    return project.live_roles(1, 2)\n": {("m::f", "live_roles")},
        "from x import access as project\ndef f():\n    r = project.live_roles\n": {
            ("m::f", "live_roles")
        },
        "class P:\n    live_roles: tuple[int, ...]\n": set(),
    }
    return [text for text, wanted in cases.items() if places("m", text) != wanted]


def main() -> int:
    if missed := bites():
        print("role readers: a planted case was judged wrong:", *missed, sep="\n")
        return 1
    found: set[tuple[str, str]] = set()
    for base, root in ((SRC, SRC), (ROOT / "plugins", ROOT)):
        for path in files_in(base):
            parts = path.relative_to(root).parts
            if "tests" not in parts and "node_modules" not in parts:
                found |= places("/".join(parts), path.read_text(encoding="utf-8"))
    known = listed(LISTED.read_text(encoding="utf-8"))
    for place, what in sorted(found - known):
        print(f"role readers: {place} reads the roles ({what}). To allow something, use")
        print("  domain/held_roles.py; anything else needs an agreed line in role-readers.txt")
    for place, what in sorted(known - found):
        print(f"role readers: {place} ({what}) is listed but not there any more: remove the line")
    if found != known:
        return 1
    print(f"role readers: ok ({len(found)} listed places)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
