"""CL-926: `crewhub remove-version NAME`: one older version away, looked at again at this moment.

Only what the installer made (its mark and its name), never the version that runs, never one with
work of a person that is only in there, and never one that a version that stays points into. At any
doubt it says why and removes nothing. It shows what goes and asks on the terminal; without one it
removes nothing. Nothing in CrewHub calls it.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import source_versions
from source_errors import Refused
from source_files import alone
from source_own import NAME, ours, size, work_not_in
from source_restore import git_folder

GOING = ".removing-"  # no version has such a name, so nothing ever uses what is half gone


def walk(top: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """Everything under it. What cannot be looked at stops it: then nobody can tell."""

    def stop(exc: OSError) -> None:
        raise Refused(f"cannot look into {exc.filename}. Nothing was removed") from exc

    for folder, folders, files in os.walk(top, onerror=stop):
        for name in folders + files:
            one = Path(folder, name)
            yield one, one.lstat()


def leads_into(link: Path, path: Path) -> bool:
    """Every step counts: a link to a link in there breaks too."""
    for _ in range(40):
        there = os.path.join(os.path.realpath(link.parent), os.readlink(link))
        real = os.path.join(os.path.realpath(os.path.dirname(there)), os.path.basename(there))
        for target in (os.path.normpath(there), os.path.normpath(real), os.path.realpath(link)):
            if Path(target) == path or path in Path(target).parents:
                return True
        if not os.path.islink(real):
            return False
        link = Path(real)
    raise Refused(f"{link} is a link that never ends. Nothing was removed")


def refuse(root: Path, path: Path, now: str) -> None:
    if path.name == now:
        raise Refused(f"{now} is the version that runs. Nothing was removed")
    if not os.path.lexists(path):
        raise Refused(f"there is no {path}. Nothing was removed")
    if not ours(path):
        raise Refused(f"{path} was not made by the installer of CrewHub. Nothing was removed")
    disk = path.stat().st_dev
    for one, about in [(path, path.lstat()), *walk(path)]:
        if about.st_dev != disk:
            raise Refused(f"{one} is on another disk. Nothing was removed")
        if stat.S_ISDIR(about.st_mode) and not os.access(one, os.R_OK | os.W_OK | os.X_OK):
            raise Refused(f"{one} cannot be removed: you may not change it. Nothing was removed")
    # What the version that runs, one that stays, or the installation itself points to, stays.
    stays = [one for one in path.parent.iterdir() if one != path]
    top = [one for one in root.iterdir() if one.name not in ("source", "versions")]
    folders = [one for one in (*stays, *top) if one.is_dir() and not one.is_symlink()]
    inside = (one for folder in folders for one, _ in walk(folder))
    for link in (*stays, *top, *inside):
        if link.is_symlink() and leads_into(link, path):
            raise Refused(f"{link} points into it. Nothing was removed")
    mine = work_not_in(path, path.parent / now)
    if mine:
        lines = "\n".join(f"    {line}" for line in mine[:20])
        more = f"\n    and {len(mine) - 20} more" if len(mine) > 20 else ""
        raise Refused(
            f"{path.name} holds work of yours that the present version does not have. Nothing was"
            f" removed. Copy it out of {path} first, and then take it away there:\n{lines}{more}"
        )


def agreed(path: Path, name: str, now: str, half: bool) -> bool:
    """A person says so, on a terminal, after they saw what goes."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Refused("this asks a question first, so it needs a terminal. Nothing was removed")
    if half:
        print(f"Removing version {name} was cut off once. This removes what is left of it:\n    {path}")
        return yes(path)
    commit = source_versions.complete(path)
    about = f"commit {commit[:12]}" if commit else "never finished; it cannot be used to go back"
    print(f"This removes version {name} ({about}), {size(path) / 1e6:.0f} MB, for good:\n    {path}")
    print(f"The version that runs, {now}, and your data stay. You cannot go back to {name} after it.")
    return yes(path)


def yes(path: Path) -> bool:
    if git_folder(path).is_dir():
        print("Not looked for: a file that you only staged once (git add) and changed after it,")
        print("the text of a tag that you deleted, and your own hooks and settings inside .git.")
    print("It also does not look at files you put yourself into the built web app, its packages or the")
    print("Python environment. They are removed with the version.")
    try:
        print("Type yes to remove it: ", end="", flush=True)  # `input` writes a question elsewhere
        return input().strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        return False


def main(root: Path, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="crewhub remove-version", description="Remove an older version.")
    parser.add_argument("version", help="its name, as the installer lists it")
    name = parser.parse_args(argv).version
    if not NAME.fullmatch(name):
        raise Refused(f"{name} is not a name that the installer of CrewHub gives. Nothing was removed")
    with alone(root):
        folder = root / "versions"
        source_versions.settle(root)
        now = source_versions.current(root)
        if now is None:
            raise Refused("there are no older versions here. Nothing was removed")
        going = folder / f"{GOING}{name}"
        half = going.is_dir() and not going.is_symlink()  # a run of this command was cut off
        if not half:
            refuse(root, folder / name, now)
        if not agreed(going if half else folder / name, name, now, half):
            raise Refused("Nothing was removed")
        if not half:
            refuse(root, folder / name, now)  # the question can have waited long
            (folder / name).rename(going)
        shutil.rmtree(going)
    print(f"{f'What was left of {name}' if half else name} is removed. The version that runs is {now}.")
    return 0
