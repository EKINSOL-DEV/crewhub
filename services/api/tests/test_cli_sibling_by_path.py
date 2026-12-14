"""CL-610.3: `crewhub mcp` and `crewhub service` died with a ModuleNotFoundError traceback wherever the script's folder is not on `sys.path`: under
`python3 -I` and in the desktop app, whose sidecar runs `clients/crewhub.py` with `runpy.run_path`. Both sibling files were loaded with a plain `import`; they
are now loaded by their path next to the script (`sibling_module`), as the lane and input modules always were.

The loader's own lines are cut from the text and run (executing the whole 14,000-line script costs 150 ms), with `sys.path` as `-I` leaves it."""

import errno
import fcntl
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
SIBLINGS = {"crewhub_mcp": "TOOLS", "service_cmd": "main"}  # the file -> a name its command uses


def test_mcp_and_service_load_their_file_without_the_script_folder_on_the_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = SCRIPT.read_text()
    assert not re.search(r"^\s*import (crewhub_\w+|service_\w+)", text, re.M), (
        "a plain import of a sibling file: it fails under -I and in the app"
    )
    for name in SIBLINGS:
        assert f'sibling_module("{name}")' in text
    found = re.search(r"^def sibling_module\(.*?(?=^\S)", text, re.M | re.S)
    assert found is not None
    scope: dict[str, Any] = {
        "__file__": str(SCRIPT),
        "sys": sys,
        "Path": Path,
        "Any": Any,
        "os": os,
        "stat": stat,
        "errno": errno,
        "fcntl": fcntl,
        "EXIT_ERROR": 1,
        "EXIT_AUTH": 3,
    }
    for helper in (
        "ancestor_writable_ok",
        "_FolderRefused",
        "_FolderGone",
        "_judge_folder",
        "_read_checked",
        "CliError",
        "HelperRefused",
        "load_helper",
    ):  # CL-709: the loader it calls
        cut = re.search(rf"^(?:def|class) {helper}\b.*?(?=^\S)", text, re.M | re.S)
        assert cut is not None, helper
        exec(cut.group(0), scope)
    scope["_REAL"] = str(SCRIPT)  # the real path fixed at start
    exec(found.group(0), scope)
    monkeypatch.setattr(
        sys, "path", [entry for entry in sys.path if Path(entry or ".").resolve() != SCRIPT.parent]
    )
    before = dict(
        sys.modules
    )  # the loads below must not stay behind for a later test (one that points sys.path at another clients folder would get this one's code)
    try:
        for name, used in SIBLINGS.items():
            sys.modules.pop(name, None)
            module = scope["sibling_module"](name)
            assert Path(module.__file__) == SCRIPT.with_name(f"{name}.py") and hasattr(module, used)
            assert scope["sibling_module"](name) is module  # loaded once
    finally:
        for name in set(sys.modules) - set(before):
            del sys.modules[name]
        sys.modules.update({name: before[name] for name in SIBLINGS if name in before})
    assert {
        name: sys.modules.get(name) for name in ("crewhub_mcp", "service_cmd", "service_jobs")
    } == {name: before.get(name) for name in ("crewhub_mcp", "service_cmd", "service_jobs")}
