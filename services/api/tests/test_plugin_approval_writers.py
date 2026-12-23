"""CL-854 on top of CL-917: who may use an approved plugin, and who may write an approval."""

import ast
from dataclasses import replace
from pathlib import Path

import pytest

import crewhub_loops
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain.plugin_permissions import (
    Approval,
    Permission,
    PluginPolicy,
    checked_write,
)
from repo_files import files_in
from test_plugin_permissions import ADMIN, MEMBER, _install
from test_plugin_permissions import app as app

SRC = Path(crewhub_loops.__file__).parent
PLUGINS = Path(__file__).resolve().parents[3] / "plugins"


@pytest.mark.parametrize(("source", "allowed"), [("legacy", False), ("admin", True)])
def test_an_approved_plugin_gives_nothing_on_a_leftover_role(
    app: AppState, source: str, allowed: bool
) -> None:
    request = replace(_install(app), permissions=(Permission("milestone.admin"),))
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1','sam','project_admin',?,1,NULL)", (source,)
        )
    app.services["plugins"].get("demo").permission_policy = PluginPolicy(
        request.plugin, request.permissions, {}, {"pr_1": (Approval(app, ADMIN, request), None)}
    )
    write = checked_write(app, MEMBER, "pr_1", "demo", action="milestone.admin", status=None)
    if allowed:
        with write as tx:
            tx.execute("INSERT INTO p_demo_log VALUES ('ok')")
    else:
        with pytest.raises(ApiError, match="needs permission in this project"), write:
            pytest.fail("No write should be reached")


def _names_append(node: ast.AST) -> bool:
    return "_append" in (
        getattr(node, "id", None),  # _append(...)
        getattr(node, "attr", None),  # plugin_receipts._append
        getattr(node, "value", None),  # getattr(plugin_receipts, "_append")
        node.name if isinstance(node, ast.alias) else None,  # import _append as other
    )


def test_only_save_writes_a_plugin_approval() -> None:
    """`_append` opens its own authorization. Only `save` first checks the person in that write."""
    found = set()
    for path in (*files_in(SRC), *files_in(PLUGINS)):
        text = path.read_bytes()
        if b"_append" in text and b"plugin_receipts" in text + path.name.encode():
            for part in ast.parse(text).body:
                if any(_names_append(node) for node in ast.walk(part)):
                    found.add((path.name, getattr(part, "name", "the module itself")))
    assert found == {("plugin_receipts.py", "save")}
