"""CL-926: the steps of an update that install-source.sh asks, one command each.

    plan    which version comes, and the present one whole again after a `git pull`. It prints one
            line: `here`, `same`, or `build <commit>`
    fill    a new folder in `versions/` with the files of that commit and the own plugins; it
            prints its name. Nothing uses it before `switch`
    switch  that version is whole: `source` becomes it
    settle  after a switch that was cut off
    tell    which older versions stay, how big they are and how to remove one

The installer holds the lock and runs this from the version that comes. What a person reads goes to
stderr, except in `tell`. Nothing is ever removed here. The Python can be the system's (3.9).
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import sys
import tarfile
import time
from pathlib import Path

import source_own
import source_remove
import source_restore
import source_versions
from source_errors import COMMIT, Refused
from source_files import write_whole

WORD = "--replace-my-changes"
NO_GIT = (
    "This folder is no Git checkout: `git pull` does not update CrewHub. This does, with CrewHub"
    " stopped: bash source/scripts/install-source.sh --update\n"
)


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def plan(root: Path, commit: str | None, aside: bool) -> str:
    source = root / "source"
    if source_versions.current(root) is not None:
        now, here = source_versions.complete(source.resolve()), source.resolve()
        whole = [here / "services/api/.venv/bin/python", here / "apps/web/dist/index.html"]
        works = now is not None and all(path.exists() for path in whole)
        if commit is None and not works:
            raise Refused("the installed version is not whole any more; add --update to install one again")
        if works and commit in (None, now):
            return "same"
        mine = source_own.changed(here)
        if mine:
            more = f"\n    and {len(mine) - source_restore.SHOWN} more" if len(mine) > source_restore.SHOWN else ""
            lines = "\n".join(f"    {p}" for p in mine[: source_restore.SHOWN]) + more
            say(f"These files of yours do not come along; they stay in {here}:\n{lines}")
        return f"build {commit}"
    if not source_versions.one_disk(root):
        if commit:
            raise Refused(f"{source} is a disk of its own, so a new version cannot take its place")
        say(f"{source} is a disk of its own: the update changes the installed version itself")
        return "here"
    now, why = source_restore.installed(root)
    head = source_restore.git(source, "rev-parse", "--verify", "HEAD").decode().strip()
    # A run that stopped after it put the installed version back goes on with what was pulled.
    come = commit or (source_restore.waiting(root) if now == head else None) or head
    if come == now:
        return "here"
    if now:
        for folder in source_restore.put_back(root, now, aside=aside):
            say(f"Your changed files are in {folder}")
    else:
        say(f"There will be no way back to the present version with one command: {why}")
    mine = source_own.changed(source)
    if commit and now:  # downloaded: what they committed is not in it, but own plugins come along
        _, theirs = source_restore.own_commits(source, None, now)
        along = {p.name for p in source_own.own_plugins(source)}
        mine += sorted(p for p in theirs if p.split("/")[1:2] and p.split("/")[1] not in along)
        mine += sorted(p for p in theirs if "/" not in p)
    if mine and not aside:
        lines = "\n".join(f"    {p}" for p in mine[: source_restore.SHOWN])
        raise Refused(
            "you changed files of CrewHub itself, or put files beside them. Nothing was changed. The"
            f" new version will not have them:\n{lines}\nTo go on: add {WORD}. They stay in the folder"
            " of the present version"
        )
    return f"build {come}"


def fill(root: Path, commit: str, archive: Path, theirs: set[str]) -> str:
    source = root / "source"
    mine = source_own.own_plugins(source.resolve())
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        # (What they committed themselves can be in it already.)
        come = {m.name.split("/")[1] for m in members if m.name.startswith("plugins/") and m.name[8:]}
        come -= {name for name in come if _only(name, members, theirs)}
        clash = [p.name for p in mine if p.name in come]
        if clash:
            raise Refused(
                "the new version has a plugin with the same name as one of yours:"
                f" {', '.join(clash)}. Nothing was changed. Give yours another name first"
            )
        folder = _new_folder(root, commit)
        for member in members:
            member.mode &= 0o700
        tar.extractall(folder, members)
    source_own.list_files(folder, theirs)
    (folder / "plugins").mkdir(exist_ok=True)
    for plugin in mine:
        _copy(plugin, folder / "plugins" / plugin.name, source.resolve())
    write_whole(folder / ".git", NO_GIT)
    return folder.name


def _only(name: str, members: list[tarfile.TarInfo], theirs: set[str]) -> bool:
    files = [m.name for m in members if m.name.startswith(f"plugins/{name}/") and not m.isdir()]
    return bool(files) and set(files) <= theirs


def _copy(plugin: Path, target: Path, source: Path) -> None:
    if plugin.is_symlink() and source in Path(os.path.realpath(plugin)).parents:
        plugin = Path(os.path.realpath(plugin))  # into the version that moves: the files themselves
    if plugin.is_symlink():
        # A relative one would point somewhere else from the new place.
        target.symlink_to(os.path.realpath(plugin))
    elif plugin.is_dir():
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(plugin, target, symlinks=True, ignore=ignore, dirs_exist_ok=True)
    else:
        shutil.copy2(plugin, target)


def _new_folder(root: Path, commit: str, when: float | None = None) -> Path:
    folder = source_versions.versions(root)
    path = _free(folder, commit, when)
    path.mkdir(mode=0o700)
    return path


def _free(folder: Path, commit: str | None, when: float | None = None) -> Path:
    name = time.strftime("%Y%m%d", time.localtime(when)) + f"-{commit[:8] if commit else 'unknown'}"
    path, n = folder / name, 1
    while os.path.lexists(path):
        n += 1
        path = folder / f"{name}-{n}"
    return path


def switch(root: Path, name: str, commit: str) -> None:
    folder = source_versions.versions(root)
    source_own.add_built(folder / name)
    source_versions.finish(folder / name, commit)
    old = now = None
    if source_versions.current(root) is None:
        now, _ = source_restore.installed(root)
        made = root / "source/services/api/.venv"
        when = made.stat().st_mtime if made.exists() else None
        old = _free(folder, now, when).name
    source_versions.switch(root, name, old, now)


def tell(root: Path) -> None:
    now = source_versions.current(root)
    if now is None:
        return
    folder = root / "versions"
    found = [p for p in folder.iterdir() if p.is_dir() and not p.is_symlink() and p.name != now]
    others = [p for p in found if source_own.ours(p)]
    others.sort(key=lambda p: (p.name[:8], (p / "services").stat().st_mtime if (p / "services").exists() else 0))
    print(f"This is version {now}.")
    for path in sorted(set(found) - set(others)):
        name = path.name[len(source_remove.GOING) :]
        if path.name.startswith(source_remove.GOING):
            print(f"{name} is half removed. To finish that: {_remove(root, name)}")
        else:
            print(f"{path} has no mark of this installer. CrewHub does nothing with it.")
    if not others:
        return
    sizes = {p: source_own.size(p) for p in others}
    many = "1 other version stays" if len(others) == 1 else f"{len(others)} other versions stay"
    print(f"{many} in {folder}: {sum(sizes.values()) / 1e6:.0f} MB. CrewHub removes none by itself.")
    free = None
    for path in others:
        whole = source_versions.complete(path)
        try:
            mine = source_own.work_not_in(path, folder / now)
        except (Refused, OSError) as exc:
            mine = [f"(nobody can tell: {exc})"]
        about = "" if whole else ", cannot be used to go back"
        print(f"    {path.name}: {sizes[path] / 1e6:.0f} MB{about}")
        for line in mine[:5]:
            print(f"        only there, of yours: {line}")
        if len(mine) > 5:
            print(f"        and {len(mine) - 5} more")
        if not mine and free is None:
            free = path
    if free is None:
        print("Each of them holds work of yours. To remove one, copy that first and take it away there; then:")
    else:
        print("To remove one, for example the oldest without work of yours, with CrewHub stopped:")
    print(f"    {_remove(root, (free or others[0]).name)}")


def _remove(root: Path, name: str) -> str:
    """It looks again when somebody gives it; that can be months later."""
    return f"{shlex.quote(str(root / 'crewhub'))} remove-version {name}"


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("plan", "fill", "switch", "settle", "tell"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--name")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--pulled", action="store_true", help="the commit is in the Git of `source`")
    parser.add_argument(WORD, action="store_true", dest="aside")
    args = parser.parse_args(argv)
    if args.commit is not None and not COMMIT.fullmatch(args.commit):
        parser.error("--commit needs a full commit")
    if args.step == "plan":
        print(plan(args.root, args.commit, args.aside))
    elif args.step == "fill":
        theirs: set[str] = set()
        if args.pulled:
            _, theirs = source_restore.own_commits(args.root / "source", None, args.commit)
        print(fill(args.root, args.commit, args.archive, theirs))
    elif args.step == "switch":
        switch(args.root, args.name, args.commit)
    elif args.step == "settle":
        source_versions.settle(args.root)
    else:
        tell(args.root)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Refused, OSError) as exc:
        print(f"crewhub: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
