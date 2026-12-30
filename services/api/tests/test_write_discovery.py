"""CL-895: a large parameterised run cannot prove that every test was discovered."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import conftest
from test_write_sites import cws, doc


def test_parameter_cases_cannot_hide_an_omitted_test_in_another_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path("tests")
    sources = {
        root / "test_a.py": "def test_save(): pass\n",
        root / "more" / "test_b.py": "class TestRows:\n    async def test_save(self): pass\n",
    }
    with monkeypatch.context() as mp:
        mp.setattr(Path, "rglob", lambda path, pattern: sources.keys())
        mp.setattr(Path, "read_text", lambda path, encoding: sources[path])
        count, expected = cws.test_functions_on_disk(root)
    first = "tests/test_a.py::test_save"
    other = "tests/more/test_b.py::TestRows::test_save"
    assert count == 2 and expected == {first, other}

    publisher = conftest._WjPublisher()
    config = SimpleNamespace(getini=doc([]).__getitem__)
    publisher.pytest_runtest_logstart(f"{first}[one]")
    publisher.pytest_runtest_logstart(f"{first}[two::rows]")
    large = doc([], **publisher.discovery(config))
    assert large["test_functions"] == [first]
    assert any(other in failure for failure in cws.seen_problems(large, count, expected))
    publisher.pytest_runtest_logstart(other)
    assert not cws.seen_problems(doc([], **publisher.discovery(config)), count, expected)


def test_overridden_or_missing_discovery_patterns_fail_even_if_every_name_is_present() -> None:
    publisher = conftest._WjPublisher()
    name = "tests/test_x.py::test_it"
    publisher.pytest_runtest_logstart(name)
    for setting, pattern in (("python_functions", "test_i*"), ("python_classes", "TestOnly")):
        config = SimpleNamespace(getini=doc([], **{setting: [pattern]}).__getitem__)
        narrowed = doc([], **publisher.discovery(config))
        assert any(setting in failure for failure in cws.seen_problems(narrowed, 1, {name}))
        del narrowed[setting]
        assert any(setting in failure for failure in cws.seen_problems(narrowed, 1, {name}))
    for invalid in (None, [], [name, 7], name):
        assert cws.seen_problems(doc([], test_functions=invalid), 1, {name})
