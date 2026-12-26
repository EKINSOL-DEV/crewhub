"""What another Python reads than the release's own: the first python3 on the PATH, on a Mac 3.9.

The older launcher that is there already loads these files of a new release too, in an update."""

import ast
from pathlib import Path

import service_cmd

import crewhub_loops
from crewhub_loops import logscrub

ROOT = Path(service_cmd.__file__).parents[1]
# The service from a release: its launcher, what stands beside it, and the scrubber it loads
RELEASE = [ROOT / "clients" / source for source, _name, _mode in service_cmd.BIN_FILES]
SCRUBBER = [Path(module.__file__ or "") for module in (crewhub_loops, logscrub)]
# The installation from source: its installer calls these with the system's python3 too
SOURCE = [*(ROOT / "clients").glob("source_*.py"), ROOT / "scripts/publish_source_macos.py"]


def _types(tree: ast.AST) -> list[ast.expr]:
    """What is written as a type: of an argument, of an answer, of a name."""
    found = [getattr(n, name, None) for n in ast.walk(tree) for name in ("annotation", "returns")]
    return [one for one in found if isinstance(one, ast.expr)]


def test_what_another_python_loads_can_be_read_by_3_9() -> None:
    assert len(SOURCE) > 1
    for path in [*RELEASE, *SCRUBBER, *SOURCE]:
        tree = ast.parse(path.read_text(), str(path), feature_version=(3, 9))
        later = any(isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in tree.body)
        joined = [n for one in _types(tree) for n in ast.walk(one) if isinstance(n, ast.BitOr)]
        # Without `annotations` of __future__, 3.9 works out `str | None` there, and stops
        assert later or not joined, path.name
