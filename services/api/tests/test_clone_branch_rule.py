"""CL-500 S2: the CLI's branch rule is the server's `branch_ok`, so a branch the server accepted is cloned (not refused, not cloned and then thrown away). In memory, no process."""

import importlib.util
from pathlib import Path

from crewhub_loops.domain.repos import branch_ok

CASES = [
    "main", "feature/foo+bar", "release-1.2", "a/b/c", "x@y", "feat/ünï", "v1.0.0", "a" * 100, "a" * 101, "",
    "-x", ".x", "x.", "x/", "a//b", "a..b", "a@{b", "@", "a b", "a~b", "a^b", "a:b", "a?b", "a*b", "a[b", "a\\b",
    "x.lock", "a.lock/b", "a/.b", "a\x00b", "a\x7fb", "a\tb", "+x", "x+", "a/b+c/d", "%x", "#1",
]  # fmt: skip


def cli():
    path = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    spec = importlib.util.spec_from_file_location("crewhub_cli_clone_branch", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_cli_takes_exactly_the_branches_the_server_takes() -> None:
    module = cli()
    assert [m for m in CASES if module.clone_branch_ok(m) != branch_ok(m)] == []
    assert module.clone_branch_ok("feature/foo+bar") is True
