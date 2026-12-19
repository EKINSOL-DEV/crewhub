"""Make or check `plugins/bundled.json` (CL-859 W3d): the reviewed inventory of the built-ins.

Each entry is `{id, version, sdk, package_sha256}`; the hash is `bundled.package_sha256` over the
package's files as they are in git (a `__pycache__` on a developer's disk is left out: the hash is
made from a clean copy, exactly what the image gets from a clean checkout).

    cd services/api
    uv run python ../../scripts/bundled_inventory.py          # check: exit 1 when stale
    uv run python ../../scripts/bundled_inventory.py --write  # rewrite the file

Only the ids in `bundled.SHIPPED_BUNDLED` are written; a built-in whose package is not shipped yet
has no entry."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

from crewhub_loops.plugins import bundled  # noqa: E402


def entries() -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for plugin_id in sorted(bundled.SHIPPED_BUNDLED):
        folder = ROOT / "plugins" / plugin_id
        manifest = json.loads((folder / "plugin.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            clean = Path(tmp) / plugin_id
            shutil.copytree(
                folder, clean, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".*_cache")
            )
            digest = bundled.package_sha256(clean)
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
