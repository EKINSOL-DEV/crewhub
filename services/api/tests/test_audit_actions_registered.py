"""CL-514: every audit action the code writes is in `EVIDENCE_KEYS`. `audit.record` raises on an
unknown action, so an unregistered one is a 500 on the user's save (it reached main once).

CL-636 (the 50 ms rule): parsing every module of the service in one test took 0.39 s. A call this test looks at spells `action`, `target_id` and `outcome` as
keyword arguments, so a module that does not hold all three words cannot hold one: only those modules are checked, ONE test each (a read of the text of every
module costs a few milliseconds at collection). Nothing is skipped that the old test looked at."""

import ast
from pathlib import Path

import pytest

from crewhub_loops.domain import audit

SRC = Path(audit.__file__).parents[1]
WORDS = ("action", "target_id", "outcome")
CANDIDATES = sorted(
    path for path in SRC.rglob("*.py") if all(word in path.read_text() for word in WORDS)
)


def _strings(tree: ast.Module) -> dict[str, str]:
    return {
        t.id: n.value.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and isinstance(n.value, ast.Constant)
        and isinstance(n.value.value, str)
        for t in n.targets
        if isinstance(t, ast.Name)
    }


def _recorded(path: Path) -> list[tuple[int, str]]:
    """(line, action) of every `audit.record(...)`-shaped call of the module whose action is known without running it."""
    tree = ast.parse(path.read_text())
    names = _strings(tree)
    found: list[tuple[int, str]] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        kw = {k.arg: k.value for k in call.keywords if k.arg}
        if not {"action", "target_id", "outcome"} <= kw.keys():
            continue  # not an `audit.record(...)` call
        value = kw["action"]
        if isinstance(value, ast.Name):
            action = names.get(value.id)
        else:
            action = value.value if isinstance(value, ast.Constant) else None
        if action is None:
            continue  # chosen at run time: `record` itself refuses an unknown one
        found.append((call.lineno, action))
    return found


@pytest.mark.parametrize("path", CANDIDATES, ids=lambda path: str(path.relative_to(SRC)))
def test_every_action_this_module_records_is_registered(path: Path) -> None:
    missing = [
        f"{path.relative_to(SRC)}:{line} {action!r}"
        for line, action in _recorded(path)
        if action not in audit.EVIDENCE_KEYS
    ]
    assert not missing, missing


def test_the_scan_still_finds_the_calls_it_guards() -> None:
    """The old test's `seen > 10`: a scan that silently matched nothing (a renamed keyword, a moved module) would pass every module above. Here the modules that
    call `audit.record(` by name are scanned, and the calls it finds must be many."""
    callers = [path for path in CANDIDATES if "audit.record(" in path.read_text()]
    assert len(callers) > 5
    assert sum(len(_recorded(path)) for path in callers[:8]) > 10
