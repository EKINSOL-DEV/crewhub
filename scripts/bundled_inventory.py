"""Make or check `plugins/bundled.json` (CL-859 W3d): the reviewed inventory of the built-ins.

Each entry is `{id, version, sdk, package_sha256, files}`. The hash is `bundled.package_sha256` over the package as it
is TRACKED: the blobs of `git ls-files -s`, written into a temporary folder, never the working tree. The script
refuses (exit 2) unless the working tree IS those blobs: `git status --porcelain --ignored --untracked-files=all`
names nothing under `plugins/<id>`, every tracked file is a plain file (no symlink, no submodule) whose bytes equal
its blob (a CRLF copy that git calls clean is refused), and no other file is there. So the digest it writes is the
one a clean checkout, the image and the desktop bundle give. Commit the package first, then `--write`, then commit
`bundled.json`.

    cd services/api
    uv run python ../../scripts/bundled_inventory.py          # check: exit 1 when stale, 2 when a folder is not clean
    uv run python ../../scripts/bundled_inventory.py --write  # rewrite the file

Only the ids in `bundled.SHIPPED_BUNDLED` and `bundled.TIMER_TASKS` are written; a built-in whose package is not shipped yet has no entry."""

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

from crewhub_loops.plugins import bundled  # noqa: E402

PLAIN_FILE_MODES = {"100644", "100755"}


@dataclass(frozen=True)
class Tracked:
    """One file of the index: its path under the package, its git mode and its blob's bytes."""

    path: PurePosixPath
    mode: str
    data: bytes


def git(*args: str) -> bytes:
    done = subprocess.run(  # noqa: S603 - a literal git with fixed arguments
        ["git", "-C", str(ROOT), *args],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def read_tracked(plugin_id: str) -> list[Tracked]:
    """The package's files from the index, each with its blob's bytes."""
    prefix = f"plugins/{plugin_id}/"
    out: list[Tracked] = []
    for record in git("ls-files", "-s", "-z", "--", f"plugins/{plugin_id}").split(b"\0"):
        if not record:
            continue
        meta, _, path = record.decode().partition("\t")
        mode, blob, stage = meta.split()
        if stage != "0":
            raise SystemExit(f"{plugin_id}: {path} is in a merge state")
        out.append(Tracked(PurePosixPath(path.removeprefix(prefix)), mode, git("cat-file", "blob", blob)))
    return out


def problems(tracked: list[Tracked], folder: Path, status: str, *, but: Collection[str] = ()) -> list[str]:
    """Why the working tree is not exactly the tracked package (empty: it is). `but`: files that do not count."""
    found: list[str] = []
    if status.strip():
        found.append(f"git status names: {status.strip()}")
    for item in tracked:
        path = folder / item.path
        if item.mode not in PLAIN_FILE_MODES:
            found.append(f"{item.path}: git mode {item.mode} (only plain files)")
        elif path.is_symlink() or not path.is_file():
            found.append(f"{item.path}: not a plain file in the working tree")
        elif path.read_bytes() != item.data:
            found.append(f"{item.path}: the working tree differs from the committed bytes")
    on_disk = {
        PurePosixPath(os.path.relpath(p, folder).replace(os.sep, "/")) for p in folder.rglob("*") if not p.is_dir()
    }
    if {p for p in on_disk if str(p) not in but} != {t.path for t in tracked}:
        found.append("the files on disk are not the tracked files")
    return found


def digest_of(tracked: list[Tracked], hasher: Callable[[Path], str | None] = bundled.package_sha256) -> str | None:
    """The loader's own digest over the tracked blobs, written to a temporary folder."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "package"
        for item in tracked:
            target = folder / item.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(item.data)
        return hasher(folder)


def dirty(plugin_id: str, but: Collection[str] = ()) -> str:
    said = git("status", "--porcelain", "--ignored", "--untracked-files=all", "--", f"plugins/{plugin_id}").decode()
    left_out = {f"!! plugins/{plugin_id}/{name}" for name in but}  # `!!`: ignored by git, never a tracked file
    return "\n".join(line for line in said.splitlines() if line not in left_out)


def entries() -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for plugin_id in sorted(bundled.SHIPPED_BUNDLED | bundled.TIMER_TASKS.keys()):
        folder = ROOT / "plugins" / plugin_id
        tracked = read_tracked(plugin_id)
        # the loader does not count Python's own cache for these (`bundled.timer_tasks`), so neither does this
        but = bundled.python_cache(folder) if plugin_id in bundled.TIMER_TASKS else frozenset()
        left = problems(tracked, folder, dirty(plugin_id, but), but=but) if tracked else ["nothing is tracked"]
        if left:
            print(f"{plugin_id}: the package is not exactly what is committed:")
            print("\n".join(left))
            raise SystemExit(2)
        manifest = json.loads(next(t.data for t in tracked if t.path.name == "plugin.json"))
        digest = digest_of(tracked)  # None for too many files or too big
        if digest is None:
            raise SystemExit(f"{plugin_id}: the package cannot be hashed (too many files, or too big)")
        out.append(
            {
                "id": plugin_id,
                "version": manifest["version"],
                "sdk": manifest["sdk"],
                "package_sha256": digest,
                "files": sorted(str(t.path) for t in tracked),  # so a refusal can name what is too much
            }
        )
    return out


def main(argv: list[str]) -> int:
    path = ROOT / "plugins" / bundled.INVENTORY_FILE
    wanted = json.dumps({"format": 1, "plugins": entries()}, indent=2) + "\n"
    if "--write" in argv:
        path.write_text(wanted)
        print(f"bundled inventory: written ({len(wanted)} bytes)")
        return 0
    if path.read_text() != wanted:
        print("bundled inventory: STALE: run with --write after reviewing the package")
        return 1
    print("bundled inventory: current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
