#!/usr/bin/env python3
"""Guard: no two paths that a case-insensitive disk (macOS, Windows) cannot tell apart.

Three places use it:
* `scripts/check.sh`: the tracked paths (`git ls-files`) plus the names a release ADDS to its tarball (`ADDED_BY_RELEASE`: `make-release-assets.sh`
  puts a file `RELEASE` at the root, which a tracked folder `release/` would clash with: CL-248);
* `make-release-assets.sh`: `check_case_clash.py --tar <tarball>` lists the MADE tarball's members and stops before it signs (exit 1 and the clashing
  names) when two of them, a file and a folder included, are one name where case is ignored;
* a self-test in `scripts/check.sh` that plants such a clash and expects it caught.

A clash is: two different spellings of one path, or of one of its folders (`RELEASE` beside `release/x`, `a/Park.ts` beside `a/park.ts`). Also, in the web
sources, two modules whose names differ only in case and extension (`Park.tsx` beside `park.ts`: `import "./Park"` then resolves to `park.ts`).
Exit 1 and the clashing paths when found."""

import subprocess
import sys
import tarfile
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "clients"))  # `release_members.shown`, as scripts/check_release_members.py imports it
import release_members  # noqa: E402

ADDED_BY_RELEASE = ("RELEASE", "WEB-BUILT")  # files `scripts/make-release-assets.sh` adds at the root of the tarball


def clashes(paths: Iterable[str]) -> list[tuple[str, ...]]:
    """Groups of spellings that one case-insensitive disk would merge: for every path, itself and each folder above it."""
    spellings: dict[str, set[str]] = defaultdict(set)
    for path in paths:
        parts = PurePosixPath(path.rstrip("/")).parts
        for end in range(1, len(parts) + 1):
            name = "/".join(parts[:end])
            spellings[name.lower()].add(name)
    return sorted({tuple(sorted(group)) for group in spellings.values() if len(group) > 1})


def module_clashes(paths: Iterable[str]) -> list[tuple[str, ...]]:
    modules: dict[str, list[str]] = defaultdict(list)
    for path in paths:
        if path.startswith("apps/web/") and path.endswith((".ts", ".tsx")):
            modules[str(PurePosixPath(path).with_suffix("")).lower()].append(path)
    return sorted({tuple(sorted(group)) for group in modules.values() if len(set(group)) > 1})


def report(groups: list[tuple[str, ...]]) -> int:
    for group in groups:
        print("case clash: " + "  vs  ".join(release_members.shown(name) for name in group))  # CL-672: no character of a name that is not printable
    return 1 if groups else 0


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--tar":
        with tarfile.open(argv[2]) as tar:
            return report(clashes(member.name for member in tar.getmembers()))
    listed = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout.decode("utf-8", "replace").split("\0")
    paths = [p for p in listed if p]
    return report(sorted({*clashes([*paths, *ADDED_BY_RELEASE]), *module_clashes(paths)}))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
