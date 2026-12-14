"""CL-597: every package of the web's lockfile that declares an install script is on the named list, with its reason.

    python3 -I scripts/check_install_scripts.py

Reads apps/web/package-lock.json and scripts/npm-install-scripts.txt (both relative to the repository root, the parent of this file's folder).
Every npm install for what ships or is checked runs `npm ci --ignore-scripts`, so no install script runs there; this guard keeps the list of the
packages that HAVE one exact, so a new one is seen and given its reason in review. Threat model: honest mistakes, not hostile code.

It fails (exit 1, one line per problem) when:
- an entry of the lockfile has `hasInstallScript` and its package name is not on the list;
- a name on the list has no entry with `hasInstallScript` in the lockfile (the list stays exact);
- a line of the list is not `<name> | <reason>` with a non-empty reason, or a name is there twice;
- the lockfile cannot be read, is not JSON, is not lockfileVersion 2 or 3, or has no `packages` table (it fails closed).
Its built-in cases run first, on every call; a case that goes wrong is exit 1 too.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCKFILE = ROOT / "apps/web/package-lock.json"
LIST = ROOT / "scripts/npm-install-scripts.txt"
NAME = re.compile(r"(@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*")


def package_name(key: str) -> str:
    """The package name of a `packages` key: what follows the LAST node_modules/ (`node_modules/a/node_modules/@s/b` is `@s/b`); a key with no
    node_modules/ (a workspace folder) is its own name."""
    return key.rsplit("node_modules/", 1)[-1]


def with_scripts(lock_text: str) -> tuple[set[str], list[str]]:
    """The package names of the lockfile's entries with an install script, or the problems that keep it from being read."""
    try:
        lock = json.loads(lock_text)
    except ValueError:
        return set(), ["the lockfile is not JSON"]
    if not isinstance(lock, dict) or lock.get("lockfileVersion") not in (2, 3):
        return set(), ["the lockfile is not lockfileVersion 2 or 3 (only those carry hasInstallScript)"]
    packages = lock.get("packages")
    if not isinstance(packages, dict) or not packages:
        return set(), ["the lockfile has no packages table"]
    names = set()
    for key, entry in packages.items():
        if not isinstance(entry, dict):
            return set(), [f"the lockfile entry {key!r} is not a table"]
        if entry.get("hasInstallScript", False) is not False:
            names.add(package_name(key) if key else "(the root package)")
    return names, []


def listed(list_text: str) -> tuple[dict[str, str], list[str]]:
    """The names of the list with their reasons, or the problems of its lines."""
    names: dict[str, str] = {}
    problems = []
    for number, line in enumerate(list_text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        name, bar, reason = (part.strip() for part in line.partition("|"))
        if not bar or not NAME.fullmatch(name) or not reason:
            problems.append(f"line {number} of the list is not `<package name> | <reason>` with a reason")
        elif name in names:
            problems.append(f"{name} is on the list twice")
        else:
            names[name] = reason
    return names, problems


def judge(lock_text: str, list_text: str) -> list[str]:
    """Every problem, sorted; empty when every entry with an install script is on the list with a reason and the list names nothing else."""
    found, problems = with_scripts(lock_text)
    names, list_problems = listed(list_text)
    problems += list_problems
    if not problems:
        problems += [f"{n} has an install script in the lockfile and is not on scripts/npm-install-scripts.txt: add it with its reason" for n in found - names.keys()]
        problems += [f"{n} is on scripts/npm-install-scripts.txt but no lockfile entry of that name has an install script: take it off" for n in names.keys() - found]
    return sorted(problems)


def _lock(entries: dict) -> str:
    return json.dumps({"lockfileVersion": 3, "packages": {"": {"name": "web"}, **entries}})


CASES = [  # (what, lockfile, list, the number of problems)
    ("a listed entry passes", _lock({"node_modules/fsevents": {"hasInstallScript": True}}), "fsevents | a reason\n", 0),
    ("an unlisted entry fails", _lock({"node_modules/esbuild": {"hasInstallScript": True}}), "", 1),
    ("a nested scoped entry is judged by its own name", _lock({"node_modules/a/node_modules/@s/b": {"hasInstallScript": True}}), "b | no\n", 2),
    ("a listed name with no script entry fails", _lock({"node_modules/fsevents": {}}), "fsevents | a reason\n", 1),
    ("a line without a reason fails", _lock({"node_modules/fsevents": {"hasInstallScript": True}}), "fsevents |\n", 1),
    ("a name twice fails", _lock({"node_modules/fsevents": {"hasInstallScript": True}}), "fsevents | a\nfsevents | b\n", 1),
    ("an odd hasInstallScript value counts as a script", _lock({"node_modules/x": {"hasInstallScript": "yes"}}), "", 1),
    ("the root package's own script counts", json.dumps({"lockfileVersion": 3, "packages": {"": {"hasInstallScript": True}}}), "", 1),
    ("lockfileVersion 1 fails closed", json.dumps({"lockfileVersion": 1, "dependencies": {}}), "", 1),
    ("no packages table fails closed", json.dumps({"lockfileVersion": 3}), "", 1),
    ("not JSON fails closed", "{", "", 1),
    ("comments and empty lines are no names", _lock({}), "# fsevents | a\n\n", 0),
]


def main() -> int:
    bad = [what for what, lock, names, count in CASES if len(judge(lock, names)) != count]
    for what in bad:
        print(f"the install-script guard's own case went wrong: {what}")
    try:
        lock_text, list_text = LOCKFILE.read_text(encoding="utf-8"), LIST.read_text(encoding="utf-8")
    except OSError:
        print("apps/web/package-lock.json or scripts/npm-install-scripts.txt cannot be read")
        return 1
    problems = judge(lock_text, list_text)
    for problem in problems:
        print(problem)
    if bad or problems:
        return 1
    found, _ = with_scripts(lock_text)
    print(f"every lockfile entry with an install script is on the list with its reason: {', '.join(sorted(found)) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
