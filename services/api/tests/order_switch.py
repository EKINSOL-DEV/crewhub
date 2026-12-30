"""CL-631: the test-order switch. `--test-order=reversed` or `--test-order=seed:<integer>` keeps the MODULES in collection order and reorders the tests WITHIN each
module (reversed, or shuffled with `random.Random(seed)`), so a test that only passes after the tests written above it shows up. It is OFF by default: without the
option nothing is touched and nothing is printed. A bad value is a usage error, never a silent default. conftest.py wires the two hooks."""

import argparse
import random
from collections.abc import Callable, Sequence
from typing import Any

USAGE = "expected 'reversed' or 'seed:<integer>' (for example seed:20261111)"


def parse(spec: str) -> tuple[str, int]:
    """('reversed', 0) or ('seed', n). Anything else raises ValueError with one line."""
    if spec == "reversed":
        return ("reversed", 0)
    head, sep, tail = spec.partition(":")
    if head == "seed" and sep and tail.isascii() and tail.isdigit():
        return ("seed", int(tail))
    raise ValueError(f"invalid test order {spec!r}: {USAGE}")


def option_type(spec: str) -> str:
    """argparse `type=`: a bad value becomes pytest's one-line usage error."""
    try:
        parse(spec)
    except ValueError as err:
        raise argparse.ArgumentTypeError(str(err)) from None
    return spec


def _module_of(item: Any) -> str:
    return str(item.nodeid).split("::", 1)[0]


def reorder(items: Sequence[Any], spec: str) -> list[Any]:
    """A new list: modules in the order they first appear, the items of each module reversed or shuffled."""
    kind, seed = parse(spec)
    groups: dict[str, list[Any]] = {}
    for item in items:
        groups.setdefault(_module_of(item), []).append(item)
    rng = random.Random(seed)
    out: list[Any] = []
    for group in groups.values():
        if kind == "reversed":
            group.reverse()
        else:
            rng.shuffle(group)
        out.extend(group)
    return out


def apply(items: list[Any], spec: str | None, say: Callable[[str], None]) -> None:
    """The collection hook's body: no spec = no change and no output; otherwise reorder in place and say which order was used, once."""
    if spec is None:
        return
    items[:] = reorder(items, spec)
    say(f"test order: {spec}")


# -- the two pytest hooks: registered ONLY by conftest.py importing them (never also with -p order_switch: they would be registered twice) -----------------


def pytest_addoption(parser: Any) -> None:
    parser.addini(
        "write_sites_seen",
        "CL-853 B2a: a file path; in full strict mode the controller writes the product functions the run saw issue a governed write there (check.sh passes it)",
        default="",
    )
    parser.addini(
        "write_journal_strict",
        "CL-853 B1: '1' or 'full' judges every uncovered governed write against the baseline (check.sh passes -o write_journal_strict=full), 'report' only writes a survey file",
        default="",
    )
    parser.addoption(
        "--test-order",
        default=None,
        type=option_type,
        help="run the tests of each module in another order: 'reversed' or 'seed:<integer>' (modules keep their order)",
    )


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    spec = config.getoption("--test-order")
    # off: nothing is asked of pytest, nothing is touched, nothing is printed (also with -p no:terminal)
    if spec is None:
        return
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    apply(items, spec, reporter.write_line if reporter is not None else (lambda _line: None))
