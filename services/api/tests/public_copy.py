"""Resolve test inputs that the public export omits."""

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
# The lead's merge tool exists only in the private repository.
IS_PRIVATE_COPY = (REPO / "scripts/lead/merge.sh").is_file()


def private_path(rel: str) -> Path:
    path = REPO / rel
    if path.exists():
        return path
    if IS_PRIVATE_COPY:
        raise AssertionError(f"Missing private repository path: {rel}")
    pytest.skip(f"{rel} is not part of the public copy", allow_module_level=True)
