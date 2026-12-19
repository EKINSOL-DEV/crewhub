"""Make or check `plugins/bundled.json` (CL-859 W3d): the reviewed inventory of the built-ins.

Each entry is `{id, version, sdk, package_sha256}`; the hash is `bundled.package_sha256` over the package folder as
it is COMMITTED. The folder must be clean: the script refuses (exit 2) when `git status --porcelain --ignored` names
anything under `plugins/<id>` (an edit, an untracked file, an ignored file such as a `.DS_Store` or a cache), so the
digest it writes is the one a clean checkout, the image and the desktop bundle give. Commit the package first, then
run `--write`, then commit `bundled.json`.

    cd services/api
    uv run python ../../scripts/bundled_inventory.py          # check: exit 1 when stale, 2 when a folder is not clean
    uv run python ../../scripts/bundled_inventory.py --write  # rewrite the file

Only the ids in `bundled.SHIPPED_BUNDLED` are written; a built-in whose package is not shipped yet has no entry."""

import json
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

from crewhub_loops.plugins import bundled  # noqa: E402


def dirty(plugin_id: str) -> str:
    """What git says about the package folder besides "clean": empty when it is clean."""
    done = subprocess.run(  # noqa: S603 - fixed argv, a literal git
        ["git", "-C", str(ROOT), "status", "--porcelain", "--ignored", "--", f"plugins/{plugin_id}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        return f"git status failed: {done.stderr.strip()}"
    return done.stdout.strip()


def entries() -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for plugin_id in sorted(bundled.SHIPPED_BUNDLED):
        folder = ROOT / "plugins" / plugin_id
        left = dirty(plugin_id)
        if left:
            print(f"{plugin_id}: the folder is not clean (commit or remove):\n{left}")
            raise SystemExit(2)
        manifest = json.loads((folder / "plugin.json").read_text())
        digest = bundled.package_sha256(folder)  # None for a symlink, too many files, too big
        if digest is None:
            raise SystemExit(f"{plugin_id}: the package cannot be hashed (a link, or too big)")
        out.append(
            {
                "id": plugin_id,
                "version": manifest["version"],
                "sdk": manifest["sdk"],
                "package_sha256": digest,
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
