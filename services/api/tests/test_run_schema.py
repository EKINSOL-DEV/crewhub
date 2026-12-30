"""CL-923: one worker builds the schema of a route set and the others read it (conftest.py `_run_schema`): the same content, and never the same object."""

from pathlib import Path
from typing import Any

import pytest

import conftest

KEY = frozenset({("/api/health", ("GET",))})


def test_the_second_worker_reads_its_own_copy_and_another_route_set_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conftest, "_run_folder", [tmp_path])
    built: list[Any] = []

    def build(app: Any) -> dict[str, Any]:
        built.append(app)
        return {"paths": {"/api/health": [app]}}

    first = conftest._run_schema("one", KEY, build)  # type: ignore[arg-type]
    first["paths"]["/api/health"].append("changed by a test")
    second = conftest._run_schema("two", KEY, build)  # type: ignore[arg-type]
    assert second == {"paths": {"/api/health": ["one"]}} and built == ["one"]
    conftest._run_schema("two", KEY | {("/api/x", ("GET",))}, build)  # type: ignore[arg-type]
    assert built == ["one", "two"]


def test_what_a_file_cannot_hold_is_not_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conftest, "_run_folder", [tmp_path])
    for _ in range(2):
        assert conftest._run_schema("app", KEY, lambda app: {"a": (1,)}) == {"a": (1,)}  # type: ignore[arg-type]
    assert not list(tmp_path.glob("*.json"))
