"""CL-631: the test-order switch reorders WITHIN modules only, the same seed gives the same order, and no option leaves the order untouched (in memory, fake items)."""

import argparse
from types import SimpleNamespace

import pytest

import order_switch


def _items() -> list[SimpleNamespace]:
    return [SimpleNamespace(nodeid=f"tests/test_{m}.py::test_{i}") for m in "abc" for i in range(8)]


def _modules(items: list[SimpleNamespace]) -> list[str]:
    seen: list[str] = []
    for item in items:
        mod = item.nodeid.split("::")[0]
        if mod not in seen:
            seen.append(mod)
    return seen


def _same_set_and_module_blocks(
    before: list[SimpleNamespace], after: list[SimpleNamespace]
) -> None:
    assert sorted(i.nodeid for i in after) == sorted(
        i.nodeid for i in before
    )  # nothing lost, nothing added
    mods = [i.nodeid.split("::")[0] for i in after]
    assert [m for k, m in enumerate(mods) if k == 0 or mods[k - 1] != m] == _modules(
        before
    )  # modules stay in order, each one in one block


def test_reversed_reorders_within_each_module_only() -> None:
    before = _items()
    after = order_switch.reorder(before, "reversed")
    _same_set_and_module_blocks(before, after)
    assert [i.nodeid for i in after[:8]] == [f"tests/test_a.py::test_{i}" for i in range(7, -1, -1)]
    assert [i.nodeid for i in after[8:16]] == [
        f"tests/test_b.py::test_{i}" for i in range(7, -1, -1)
    ]


def test_seed_reorders_within_modules_and_is_repeatable() -> None:
    before = _items()
    one = order_switch.reorder(before, "seed:20261111")
    _same_set_and_module_blocks(before, one)
    assert [i.nodeid for i in one] != [i.nodeid for i in before]
    assert [i.nodeid for i in order_switch.reorder(before, "seed:20261111")] == [
        i.nodeid for i in one
    ]
    assert [i.nodeid for i in order_switch.reorder(before, "seed:7")] != [i.nodeid for i in one]


def test_no_option_leaves_the_order_and_the_output_untouched() -> None:
    before = _items()
    items = list(before)
    said: list[str] = []
    order_switch.apply(items, None, said.append)
    assert items == before and said == []


def test_apply_reorders_in_place_and_says_the_order_once() -> None:
    items = _items()
    said: list[str] = []
    order_switch.apply(items, "seed:5", said.append)
    assert said == ["test order: seed:5"]
    assert [i.nodeid for i in items] == [i.nodeid for i in order_switch.reorder(_items(), "seed:5")]


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "reverse",
        "seed",
        "seed:",
        "seed:x",
        "seed:-1",
        "seed:1.5",
        "seed:1:2",
        "REVERSED",
        " reversed",
    ],
)
def test_a_bad_value_is_a_one_line_usage_error(bad: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError) as err:
        order_switch.option_type(bad)
    assert "\n" not in str(err.value) and "reversed" in str(err.value)
    with pytest.raises(ValueError):
        order_switch.parse(bad)


class _FakeConfig:
    """The two things the hook asks pytest: the option's value and (only when the option is set) the terminal reporter plugin."""

    def __init__(
        self, spec: str | None, reporter: object | None, *, plugin_forbidden: bool
    ) -> None:
        self.spec = spec
        self.reporter = reporter
        self.asked_plugins: list[str] = []
        self.pluginmanager = self
        self._forbidden = plugin_forbidden

    def getoption(self, name: str) -> str | None:
        assert name == "--test-order"
        return self.spec

    def get_plugin(self, name: str) -> object | None:
        self.asked_plugins.append(name)
        if self._forbidden:
            raise AssertionError("the hook asked pytest for a plugin although the option is off")
        return self.reporter


class _FakeReporter:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write_line(self, line: str) -> None:
        self.lines.append(line)


def test_the_real_collection_hook_is_off_by_default_and_never_fails() -> None:
    """order_switch.pytest_collection_modifyitems itself, with fakes (conftest.py registers it by import): off asks pytest for NOTHING (get_plugin would raise) and leaves the list as it was;
    on reorders and says one `test order:` line through the reporter; on with no reporter (`-p no:terminal`) reorders and neither fails nor says anything."""
    before = _items()

    items = list(before)
    off = _FakeConfig(None, None, plugin_forbidden=True)
    order_switch.pytest_collection_modifyitems(off, items)
    assert all(a is b for a, b in zip(items, before, strict=True)) and len(items) == len(before)
    assert off.asked_plugins == []

    for spec in ("reversed", "seed:3"):
        items = list(before)
        reporter = _FakeReporter()
        order_switch.pytest_collection_modifyitems(
            _FakeConfig(spec, reporter, plugin_forbidden=False), items
        )
        assert [i.nodeid for i in items] == [i.nodeid for i in order_switch.reorder(before, spec)]
        assert [i.nodeid for i in items] != [i.nodeid for i in before]
        assert reporter.lines == [f"test order: {spec}"]

        items = list(before)
        order_switch.pytest_collection_modifyitems(
            _FakeConfig(spec, None, plugin_forbidden=False), items
        )  # no reporter: no failure
        assert [i.nodeid for i in items] == [i.nodeid for i in order_switch.reorder(before, spec)]
