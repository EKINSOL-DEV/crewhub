"""CL-491 (the owner's acceptance card, step 6b): a purge left the share folder XD because the two programs the install starts from XD/bin (crewhub-launch and crewhub-backup)
imported their siblings there without the no-bytecode switch, and Python wrote XD/bin/__pycache__, which the inventory does not know. Two rows, the bug the owner saw:

1. A run of each launcher's import step leaves nothing in its folder but the files the install copies there. Proven WITHOUT starting the service: the files of
   `service_cmd.BIN_FILES` are copied from clients/ into this test's own temp folder under their installed names, and ONE child Python (started like the units start the
   launchers: no -B, no PYTHONDONTWRITEBYTECODE) runs each copy's module level with `runpy.run_path` under a name that is not `__main__`, so the imports run and `main()`
   does not. Between the two, the child forgets the siblings and the switch, so each launcher proves its own line.
2. The uninstall with purge (in memory, FakeFs) then removes XD when XD/bin holds exactly what row 1 found."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_service_commands import (  # noqa: F401  (fake_tools is an autouse fixture)
    fake_tools,
    service_cmd,
)
from test_service_remove import XD, World

CLIENTS = Path(service_cmd.__file__).resolve().parent
LAUNCHERS = ("crewhub-launch", "crewhub-backup")
SIBLINGS = tuple(
    sorted(
        {
            target[: -len(".py")]
            for _source, target, _mode in service_cmd.BIN_FILES
            if target.endswith(".py")
        }
    )
)
CHILD = (
    "import runpy, sys\n"
    "assert not sys.flags.dont_write_bytecode, 'the child must start like a unit: without -B'\n"
    "for path in sys.argv[1:]:\n"
    "    sys.dont_write_bytecode = False\n"
    f"    for name in {SIBLINGS!r}:\n"
    "        sys.modules.pop(name, None)\n"
    "    runpy.run_path(path, run_name='launcher_import_only')\n"
)


@pytest.fixture(scope="module")
def bin_after_a_run(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
    """The names in the copied bin folder after the child ran both launchers' import step."""
    folder = tmp_path_factory.mktemp("xd") / "bin"
    folder.mkdir()
    for source, target, mode in service_cmd.BIN_FILES:
        shutil.copyfile(CLIENTS / source, folder / target)
        (folder / target).chmod(mode)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    done = subprocess.run(
        [sys.executable, "-c", CHILD, *(str(folder / name) for name in LAUNCHERS)],
        cwd=folder.parent, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-2000:]
    return sorted(os.listdir(folder))


def test_a_run_of_each_launcher_leaves_no_bytecode_in_its_folder(
    bin_after_a_run: list[str],
) -> None:
    assert set(LAUNCHERS) <= {target for _s, target, _m in service_cmd.BIN_FILES}
    assert bin_after_a_run == sorted(target for _s, target, _m in service_cmd.BIN_FILES), (
        bin_after_a_run
    )


def test_the_purge_then_removes_the_share_folder(bin_after_a_run: list[str]) -> None:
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
    assert w.uninstall("--purge-data") == 0
    assert not w.left(XD / "bin") and not w.left(XD), w.text()
