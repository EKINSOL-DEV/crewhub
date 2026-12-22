"""CL-853: the roles enforce nothing yet. `permission_check.ENFORCING` is False and no product code
reads it, so switching it on and connecting it are both deliberate steps, each of which changes this test.

THREAT MODEL: an honest step taken too early. A name composed at run time is not looked for."""

import ast
from pathlib import Path

import crewhub_loops
from crewhub_loops.auth import permission_check

NAME = "ENFORCING"
SRC = Path(crewhub_loops.__file__).parent
WHY = (
    "The roles are switched on and connected in CL-853, after its conditions are met."
    " Change this test only as part of that step."
)


def uses(source: str) -> list[str]:
    """Every place outside comments and docstrings that names the switch, as `line: node type`."""
    tree = ast.parse(source)
    docs = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    found = []
    for node in ast.walk(tree):
        named = (
            (isinstance(node, ast.Name) and node.id == NAME)
            or (isinstance(node, ast.Attribute) and node.attr == NAME)
            or (isinstance(node, ast.alias) and NAME in (node.name, node.asname))
            or (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and NAME in node.value
                and id(node) not in docs
            )
        )
        if named:
            found.append(f"{getattr(node, 'lineno', 0)}: {type(node).__name__}")
    return found


def test_the_roles_are_not_enforced_and_no_product_code_reads_the_switch() -> None:
    assert permission_check.ENFORCING is False, WHY
    home = Path(permission_check.__file__)
    found = {}
    for path in SRC.rglob("*.py"):
        source = path.read_bytes()
        if NAME.encode() in source and (hits := uses(source.decode("utf-8"))):
            found[path] = hits
    assert set(found) == {home}, f"{WHY} Named in: {found}"
    (only,) = found[home]  # its one assignment, a plain False
    line = home.read_text(encoding="utf-8").splitlines()[int(only.split(":")[0]) - 1]
    assert line == f"{NAME} = False", WHY


def test_each_way_to_read_the_switch_is_seen_and_a_mention_in_prose_is_not() -> None:
    for source in (
        "from crewhub_loops.auth.permission_check import ENFORCING",
        "from crewhub_loops.auth.permission_check import ENFORCING as on",
        "if permission_check.ENFORCING: pass",
        "permission_check.ENFORCING = True",
        "on = getattr(permission_check, 'ENFORCING')",
        "on = vars(permission_check)['ENFORCING']",
        "__all__ = ['ENFORCING']",
        "from crewhub_loops.auth.permission_check import *\nif ENFORCING: pass",
    ):
        assert uses(source), source
    assert not uses('"""ENFORCING is off."""\n# ENFORCING\ndef f():\n    """Not ENFORCING."""\n')
