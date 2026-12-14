#!/usr/bin/env python3
"""The design system's files (`design/tokens.css`, `design/kit.css`, synced to the design artifact) are the same bytes as the app's
(`apps/web/src/styles/`). They must not drift: change both, in one commit.

    python3 scripts/gen_design_mirror.py           # copy the app's two files over design/
    python3 scripts/gen_design_mirror.py --check   # exit 1 with a diff when a pair differs

Either file of a pair may be the one that was changed: when the check is red, copy the changed one over the other. Standard library only.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gen_lib import emit  # noqa: E402

NAMES = ("tokens", "kit")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 with a diff when a design file is not the app's file")
    args = parser.parse_args()
    stale = 0
    for name in NAMES:
        app = ROOT / "apps" / "web" / "src" / "styles" / f"{name}.css"
        stale += emit(
            ROOT / "design" / f"{name}.css",
            app.read_bytes(),
            check=args.check,
            fix=f"it must be the same bytes as apps/web/src/styles/{name}.css: copy the changed one over the other",
            source=f"apps/web/src/styles/{name}.css",
        )
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
