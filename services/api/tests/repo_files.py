"""`files_in` of `scripts/files_in.py`, for a test that looks through the repository."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_spec = spec_from_file_location(
    "files_in", Path(__file__).resolve().parents[3] / "scripts" / "files_in.py"
)
assert _spec is not None and _spec.loader is not None
_module = module_from_spec(_spec)
_spec.loader.exec_module(_module)
files_in = _module.files_in
