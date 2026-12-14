#!/usr/bin/env python3
"""CL-610.8: prints the ONE pattern (an extended regular expression) of the secret guard in scripts/check.sh.

The product's own token prefixes are not written here: they are read from the server's table,
services/api/src/crewhub_loops/auth/token_shapes.py (`TOKEN_PREFIXES`), which the four auth modules read too. A new
kind of token is added there and the guard knows it. The file is read as text (two literal assignments), so this
needs no installed package. Anything unexpected in that file is an error and exit 1: the guard never runs with a
pattern that silently lost a prefix."""

import ast
import re
import sys
from pathlib import Path

TABLE = Path(__file__).resolve().parents[1] / "services" / "api" / "src" / "crewhub_loops" / "auth" / "token_shapes.py"
PREFIX_SHAPE = re.compile(r"^[a-z]{2,8}_$")
OWN_TOKEN_TAIL = "[A-Za-z0-9_-]{40,}"  # a little shorter than a whole token: a cut one is caught too
# other people's tokens; `gh[p]_` and `github[_]pat_` are written so that this file does not match its own pattern
FOREIGN = ("lin_api_[A-Za-z0-9]{20,}", "gh[p]_", "github[_]pat_", "Bearer [A-Za-z0-9._-]{20,}")


def token_prefixes(table: Path = TABLE) -> list[str]:
    """The prefixes of `TOKEN_PREFIXES`, in the table's order. ValueError when the table is not what this expects."""
    for node in ast.parse(table.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["TOKEN_PREFIXES"]:
            prefixes = list(ast.literal_eval(node.value).values())
            if not prefixes or not all(isinstance(p, str) and PREFIX_SHAPE.fullmatch(p) for p in prefixes):
                raise ValueError(f"{table}: TOKEN_PREFIXES holds something that is not a token prefix")
            if len(set(prefixes)) != len(prefixes):
                raise ValueError(f"{table}: TOKEN_PREFIXES holds a prefix twice")
            return prefixes
    raise ValueError(f"{table}: no TOKEN_PREFIXES table")


def secret_pattern(prefixes: list[str]) -> str:
    return "(" + "|".join([*(p + OWN_TOKEN_TAIL for p in prefixes), *FOREIGN]) + ")"


def main() -> int:
    try:
        print(secret_pattern(token_prefixes()))
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"secret_pattern: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
