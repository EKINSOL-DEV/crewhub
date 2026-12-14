"""CL-611: an unsafe route to the runtime folder is answered as `LockUnsafe` by `open_lanes_dir` (its callers catch only
`LockUnsafe` and `OSError`). `crewhub.py` had two module-level names `Refused`; the later one (the pane channel's own class) won,
so the `hostpath.Refused` of the route check escaped. In memory but for one private folder in pytest's tmp_path; no process.
The CLI is loaded once, when this file is imported (as the other tests of `crewhub.py` load it by path)."""

import importlib.util
import sys
from pathlib import Path

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"
sys.path.insert(
    0, str(CLIENTS)
)  # crewhub.py finds its siblings (hostpath.py) by its own path; this is for their imports
_spec = importlib.util.spec_from_file_location("crewhub_cl611", CLIENTS / "crewhub.py")
assert _spec and _spec.loader
crewhub = importlib.util.module_from_spec(_spec)
sys.modules["crewhub_cl611"] = crewhub
_spec.loader.exec_module(crewhub)


def test_an_unsafe_route_to_the_runtime_folder_is_lock_unsafe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / "rt"
    runtime.mkdir(mode=0o700)
    monkeypatch.setattr(crewhub, "lanes_path", lambda: runtime / "crewhub-lanes")

    def unsafe(_runtime: Path) -> None:
        raise crewhub.hostpath.Refused("a folder above it is writable by others")

    monkeypatch.setattr(crewhub, "_check_route", unsafe)
    for create in (True, False):
        with pytest.raises(crewhub.LockUnsafe, match="writable by others"):
            crewhub.open_lanes_dir(create=create)
