"""What another Python reads than the release's own: the first python3 on the PATH, on a Mac 3.9.

The older launcher that is there already loads these files of a new release too, in an update."""

import ast
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import crewhub_launch
import pytest
import service_cmd
import service_jobs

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
# scripts/team-probe.sh, on a server set up by hand, runs these with the system's python3
PROBE = ROOT / "clients/crewhub_input.py"
# This one too, but not its roots_from_host_toml, which needs 3.11: so only here, not in FILES
HOSTPATH = ROOT / "clients/hostpath.py"
# scripts/check_older_python.py looks at the same list
FILES = [*RELEASE, *SCRUBBER, *SOURCE, COPIER, PROBE]


def _types(tree: ast.AST) -> list[ast.expr]:
    """What is written as a type: of an argument, of an answer, of a name."""
    found = [getattr(n, name, None) for n in ast.walk(tree) for name in ("annotation", "returns")]
    return [one for one in found if isinstance(one, ast.expr)]


def test_what_another_python_loads_can_be_read_by_3_9() -> None:
    assert len(SOURCE) > 1
    for path in [*FILES, HOSTPATH]:
        tree = ast.parse(path.read_text(), str(path), feature_version=(3, 9))
        later = any(isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in tree.body)
        joined = [n for one in _types(tree) for n in ast.walk(one) if isinstance(n, ast.BitOr)]
        # Without `annotations` of __future__, 3.9 works out `str | None` there, and stops
        assert later or not joined, path.name


def test_a_scrubber_that_cannot_be_loaded_says_why_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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
    assert service_jobs.scrub_run(["/no/such/job"]) == 6
    job = capsys.readouterr().err
    assert "(TypeError), so the job was not started" in job
    assert "/" not in job
    old = crewhub_launch.not_loaded(TypeError("/home/someone"), (3, 9, 6))
    assert old.startswith("Python 3.9 cannot load")
    assert "(TypeError)" in old
    assert "3.11 or newer" in old
    assert "/" not in old


def test_the_copier_works_without_the_names_that_sqlite3_has_since_3_11(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("BUSY", "LOCKED", "CORRUPT", "NOTADB"):
        assert getattr(checked_copy, name) == getattr(sqlite3, f"SQLITE_{name}")
        monkeypatch.delattr(sqlite3, f"SQLITE_{name}")
    made = tmp_path / "made.db"
    assert checked_copy.copy(made, made, read=lambda _path: sqlite3.connect(":memory:")) == made

    def busy(_target: object, *, progress: Callable[[int, int, int], None]) -> None:
        progress(checked_copy.BUSY, 1, 1)
        progress(checked_copy.BUSY, 1, 1)

    monkeypatch.setattr(checked_copy, "LOCKED_S", -1)
    with pytest.raises(TimeoutError, match="keeps the database locked"):
        checked_copy.copy(made, made, read=lambda _path: Mock(backup=busy))

    error = sqlite3.DatabaseError("malformed")  # 3.9 gives no code along: never taken for good
    broken = Mock(execute=Mock(side_effect=error))
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        checked_copy.is_whole(broken)
    error.sqlite_errorcode = checked_copy.CORRUPT | 1 << 8
    assert not checked_copy.is_whole(broken)
