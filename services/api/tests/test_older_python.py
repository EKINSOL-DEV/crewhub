"""What another Python reads than the release's own: the first python3 on the PATH, on a Mac 3.9.

The older launcher that is there already loads these files of a new release too, in an update."""

import ast
import sys
from pathlib import Path
from types import ModuleType

import crewhub_launch
import pytest
import service_cmd

import crewhub_loops
from crewhub_loops import checked_copy, logscrub

ROOT = Path(service_cmd.__file__).parents[1]
# The service from a release: its launcher, what stands beside it, and the scrubber it loads
RELEASE = [ROOT / "clients" / source for source, _name, _mode in service_cmd.BIN_FILES]
SCRUBBER = [Path(module.__file__ or "") for module in (crewhub_loops, logscrub)]
# The installation from source: its installer calls these with the system's python3 too, and
# source_runtime.py loads the copier of the database by its path
SOURCE = [*(ROOT / "clients").glob("source_*.py"), ROOT / "scripts/publish_source_macos.py"]
COPIER = Path(checked_copy.__file__)


def _types(tree: ast.AST) -> list[ast.expr]:
    """What is written as a type: of an argument, of an answer, of a name."""
    found = [getattr(n, name, None) for n in ast.walk(tree) for name in ("annotation", "returns")]
    return [one for one in found if isinstance(one, ast.expr)]


def test_what_another_python_loads_can_be_read_by_3_9() -> None:
    assert len(SOURCE) > 1
    for path in [*RELEASE, *SCRUBBER, *SOURCE, COPIER]:
        tree = ast.parse(path.read_text(), str(path), feature_version=(3, 9))
        later = any(isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in tree.body)
        joined = [n for one in _types(tree) for n in ast.walk(one) if isinstance(n, ast.BitOr)]
        # Without `annotations` of __future__, 3.9 works out `str | None` there, and stops
        assert later or not joined, path.name


def test_a_scrubber_that_cannot_be_loaded_says_why_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Broken(ModuleType):
        def __getattr__(self, name: str) -> object:
            raise TypeError("not in /home/someone/secret")

    monkeypatch.setitem(sys.modules, "crewhub_loops", Broken("crewhub_loops"))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    with pytest.raises(crewhub_launch.Refused) as refused:
        crewhub_launch.load_scrubber(Path("/home/someone/release"), -1)
    said = str(refused.value)
    assert "(TypeError)" in said
    assert "nothing was started" in said
    assert "/" not in said
    old = crewhub_launch.not_loaded(TypeError("/home/someone"), (3, 9, 6))
    assert old.startswith("Python 3.9 cannot load")
    assert "(TypeError)" in old
    assert "3.11 or newer" in old
    assert "/" not in old
