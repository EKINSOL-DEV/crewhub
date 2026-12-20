"""CL-491 (the owner's acceptance card, step 6b): a purge left the share folder XD because the two programs the install starts from XD/bin (crewhub-launch and crewhub-backup)
imported their siblings there without the no-bytecode switch, and Python wrote XD/bin/__pycache__, which the inventory does not know. Two rows, the bug the owner saw:

1. Run each launcher's imports under the test's safe environment. Python's source loader makes the real bytecode decision for each sibling.
   The loader sees a fresh install and records cache writes in memory. Neither the service nor a child interpreter starts.
2. The uninstall with purge (in memory, FakeFs) then removes XD when XD/bin holds exactly what row 1 found."""

import builtins
import runpy
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

import pytest

from test_service_commands import (  # noqa: F401  (fake_tools is an autouse fixture)
    fake_tools,
    service_cmd,
)
from test_service_remove import HOME, XD, World

CLIENTS = Path(service_cmd.__file__).resolve().parent
LAUNCHERS = ("crewhub-launch", "crewhub-backup")


@pytest.fixture
def bin_after_a_run(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sources = {target: CLIENTS / source for source, target, _mode in service_cmd.BIN_FILES}
    files = set(sources)

    class FreshSibling(SourceFileLoader):
        def get_data(self, path: str) -> bytes:
            if path != self.path:
                raise FileNotFoundError(path)  # no cached bytecode on a fresh install
            return super().get_data(path)

        def set_data(self, path: str, data: bytes, **kwargs: object) -> None:
            files.add("__pycache__")

    def load(name: str, *args, **kwargs) -> ModuleType:
        if (source := sources.get(f"{name}.py")) is None:
            return builtins.__import__(name, *args, **kwargs)
        # A sibling may already be in the test runner's module cache. Always load it afresh.
        imported.add(name)
        module = ModuleType(name)
        FreshSibling(name, str(source)).exec_module(module)
        return module

    for launcher in LAUNCHERS:
        imported: set[str] = set()
        with monkeypatch.context() as patch:
            patch.setattr(sys, "dont_write_bytecode", False)  # the units start without -B
            patch.setattr(sys, "path", sys.path.copy())  # each launcher prepends its folder
            patch.setattr(sys, "path_importer_cache", sys.path_importer_cache.copy())
            runpy.run_path(
                str(sources[launcher]),
                init_globals={"__builtins__": {**vars(builtins), "__import__": load}},
                run_name="launcher_import_only",
            )
            assert imported, f"{launcher} did not import an installed sibling"
    return sorted(files)


def test_a_run_of_each_launcher_leaves_no_bytecode_in_its_folder(
    bin_after_a_run: list[str],
) -> None:
    assert set(LAUNCHERS) <= {target for _s, target, _m in service_cmd.BIN_FILES}
    assert bin_after_a_run == sorted(target for _s, target, _m in service_cmd.BIN_FILES), (
        bin_after_a_run
    )


def test_the_purge_then_removes_the_share_folder(
    bin_after_a_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    w = World()
    installed = {target for _s, target, _m in service_cmd.BIN_FILES}
    for name in installed:  # what the install copies is in the inventory
        if not w.left(XD / "bin" / name):
            w.put(XD / "bin" / name, f"#!{name}\n", mode=0o755, track=True)
    w.seal()
    for name in (
        set(bin_after_a_run) - installed
    ):  # what a run left there is not (a bytecode folder: the owner's case)
        w.fs.mkdirs(XD / "bin" / name)
    # The layout check also needs the fake filesystem, including for ancestors of the bin folder.
    real_is_symlink = Path.is_symlink

    def is_symlink(path: Path) -> bool:
        if not path.is_relative_to(HOME):
            return real_is_symlink(path)
        entry = w.fs.lstat(path)
        return entry is not None and entry.kind == "link"

    with monkeypatch.context() as patch:
        patch.setattr(Path, "is_symlink", is_symlink)
        assert w.uninstall("--purge-data") == 0
    assert not w.left(XD / "bin") and not w.left(XD), w.text()
