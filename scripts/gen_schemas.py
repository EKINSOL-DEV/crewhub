#!/usr/bin/env python3
"""CL-610.7: write the three JSON Schema files of docs/ from the server's own models.

    cd services/api && uv run python ../../scripts/gen_schemas.py           # write the files
    cd services/api && uv run python ../../scripts/gen_schemas.py --check   # exit 1 with a diff when one is stale

`docs/host-report.schema.json` is `contracts.hosts.json_schema()` (what a doctor may send, v1 or v2); `docs/team.schema.json` and
`docs/team-inputs.schema.json` are `domain.team.json_schema()` and `inputs_json_schema()`. Nothing is written by hand here: the functions
are the server's, and each file keeps the JSON layout it always had. `check.sh` runs this with `--check`, so a model that changes without
its schema file is red.

Standard library plus the API itself. Deterministic: the same models give the same bytes.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from gen_lib import emit  # noqa: E402

from crewhub_loops.contracts import hosts  # noqa: E402
from crewhub_loops.domain import team  # noqa: E402

FIX = "run `cd services/api && uv run python ../../scripts/gen_schemas.py` and commit the result (an integrator reads this file as the contract)"


def render() -> dict[Path, str]:
    docs = ROOT / "docs"
    return {
        docs / "host-report.schema.json": json.dumps(hosts.json_schema(), indent=2, sort_keys=True) + "\n",
        docs / "team.schema.json": json.dumps(team.json_schema(), indent=2, ensure_ascii=False) + "\n",
        docs / "team-inputs.schema.json": json.dumps(team.inputs_json_schema(), indent=2, ensure_ascii=False) + "\n",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 with a diff when a schema file is not what the models give")
    args = parser.parse_args()
    stale = sum(emit(target, text, check=args.check, fix=FIX, source="from the models") for target, text in render().items())
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
