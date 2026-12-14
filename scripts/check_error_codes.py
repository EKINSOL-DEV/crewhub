#!/usr/bin/env python3
"""CL-592.8 guard: every error code the API source raises as a literal (`ApiError("<code>", ...)`) is a key of `STATUS_BY_CODE`
(services/api/src/crewhub_loops/api/errors.py), so that table holds every code on the wire. 75 codes were raised with an explicit
`status=` and were not listed. A code held in a variable is not seen here. Standard library only (the table is read with `ast`, nothing
is imported); exit 1 and the missing codes on failure.

    python3 scripts/check_error_codes.py
"""

import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "services" / "api" / "src" / "crewhub_loops"


def table_codes() -> set[str]:
    tree = ast.parse((SRC / "api" / "errors.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "STATUS_BY_CODE" and isinstance(node.value, ast.Dict):
            return {k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    raise SystemExit("check_error_codes: STATUS_BY_CODE not found in api/errors.py")


def main() -> int:
    listed = table_codes()
    missing: list[str] = []
    seen = 0
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text()
        if "ApiError(" not in text:
            continue
        for call in ast.walk(ast.parse(text)):
            if not (isinstance(call, ast.Call) and getattr(call.func, "id", getattr(call.func, "attr", "")) == "ApiError"):
                continue
            if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
                seen += 1
                if call.args[0].value not in listed:
                    missing.append(f"{path.relative_to(SRC)}:{call.lineno} {call.args[0].value!r}")
    if seen <= 100:
        print(f"check_error_codes: only {seen} ApiError literals found: the scan is broken", file=sys.stderr)
        return 1
    if missing:
        print("check_error_codes: error codes raised in the source but not keys of STATUS_BY_CODE (api/errors.py):", file=sys.stderr)
        print("\n".join("  " + m for m in missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
