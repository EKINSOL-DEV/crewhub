"""CL-266: a folder check judges the directories of ITS OWN walk (the fstat of each descriptor it opened), never the path by name afterwards.

The ancestors above the temp root are the machine's (a home directory may be group-writable on a dev machine), so the judge ignores them here;
everything below is the test's own and judged for real."""

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import hostpath  # noqa: E402


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(os.path.realpath(tmp_path)) / "r"
    root.mkdir(mode=0o700)
    real = hostpath.WalkedRoute.above

    def above_below_root(self: Any, here: str, info: os.stat_result) -> None:
        if str(root).startswith(here.rstrip("/") + "/") or here == "/":
            return  # the machine's own directories above the test root
        real(self, here, info)

    monkeypatch.setattr(hostpath.WalkedRoute, "above", above_below_root)
    return root


def make(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(parents=True, mode=mode)
    path.chmod(mode)
    return path


def test_healthy_folder_and_its_problems(base: Path) -> None:
    folder = make(base / "a" / "b")
    assert hostpath.judge_folder(str(folder), [str(base)]) is None
    (base / "link").symlink_to(base / "a")
    assert (
        hostpath.judge_folder(str(base / "link" / "b"), [str(base)]) == "symlink"
    )  # a link at a component is never followed
    assert hostpath.judge_folder(str(base / "missing"), [str(base)]) == "missing"
    assert hostpath.judge_folder("/etc", [str(base)]) == "outside_roots"


def test_a_group_writable_ancestor_is_not_owned(base: Path) -> None:
    folder = make(base / "a" / "b")
    (base / "a").chmod(0o770)
    assert hostpath.judge_folder(str(folder), [str(base)]) == "not_owned"
    (base / "a").chmod(0o1770)  # a sticky one is fine
    assert hostpath.judge_folder(str(folder), [str(base)]) is None


def test_an_ancestor_swapped_for_a_link_after_it_was_opened_is_judged_as_opened(
    base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE RACE. `a` (group-writable: the weak ancestor) is opened by the walk, then, before the walk goes on, it is moved away and a link to a HEALTHY
    place takes its name. A route walk by name afterwards would follow the link and vouch for the folder; the descriptors say what was opened."""
    make(base / "good" / "b" / "folder")
    folder = make(base / "a" / "b" / "folder")
    (base / "a").chmod(0o770)
    real_open = os.open
    swapped: list[str] = []

    def open_and_swap(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == "b" and not swapped:  # the walk holds `a` and is about to go into `b`
            os.rename(base / "a", base / "a_moved")
            os.symlink(base / "good", base / "a")
            swapped.append("a")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_and_swap)
    assert hostpath.judge_folder(str(folder), [str(base)]) == "not_owned"
    assert swapped == ["a"]


def test_an_owned_group_writable_folder_is_not_owned(base: Path) -> None:
    """The folder itself keeps the mode rule of the old walk (P1-1 of the narrow check)."""
    folder = make(base / "a", 0o770)
    assert hostpath.judge_folder(str(folder), [str(base)]) == "not_owned"
    folder.chmod(0o700)
    assert hostpath.judge_folder(str(folder), [str(base)]) is None


def test_the_namespace_rule_per_directory_strict_first() -> None:
    """P1-2: where this user IS the overflow uid, its own home above the folder passes (the strict rule first); the overflow uid is root only in system_dirs."""
    me = os.getuid()

    def info(uid: int, mode: int = 0o755) -> os.stat_result:
        return os.stat_result((stat.S_IFDIR | mode, 1, 1, 1, uid, 0, 0, 0, 0, 0))

    route = hostpath.WalkedRoute(("/", "/home"), namespace=True, overflow=me)
    route.above("/", info(0))
    route.above("/home", info(me))
    route.above("/home/nobody", info(me))  # not in system_dirs, but the user's own: accepted
    route.folder("/home/nobody/project", info(me, 0o700))
    assert route.accepted()
    other = hostpath.WalkedRoute(("/",), namespace=True, overflow=me + 1)
    other.above("/", info(0))
    other.above(
        "/srv", info(me + 1)
    )  # the overflow uid outside system_dirs could be another user's
    other.folder("/srv/p", info(me, 0o700))
    assert not other.accepted()
