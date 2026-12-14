"""CL-610.8: the secret guard of scripts/check.sh knows every token prefix of the product.

One case per prefix of the server's table (`auth/token_shapes.py`), so a new kind of token gets its case by being
added there. Each value is made up here (the prefix and 43 times one letter): never a real token. In memory: the
guard's pattern is matched with `re` (the pattern uses nothing that `git grep -E` and `re` read differently)."""

import importlib.util
import re
from pathlib import Path

import pytest

from crewhub_loops.auth.token_shapes import TOKEN_BODY, TOKEN_PREFIXES

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "secret_pattern.py"
spec = importlib.util.spec_from_file_location("secret_pattern", SCRIPT)
assert spec is not None
assert spec.loader is not None
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


@pytest.mark.parametrize("kind", sorted(TOKEN_PREFIXES))
def test_the_guard_catches_a_token_of_every_kind(kind: str) -> None:
    made_up = TOKEN_PREFIXES[kind] + "x" * 43
    assert re.fullmatch(
        TOKEN_PREFIXES[kind] + TOKEN_BODY, made_up
    )  # it has the shape of a real one
    prefixes = guard.token_prefixes()  # what the guard reads from the file, without the package
    assert TOKEN_PREFIXES[kind] in prefixes
    assert len(prefixes) == len(TOKEN_PREFIXES)
    assert re.search(guard.secret_pattern(prefixes), f"KEY={made_up}")
    assert not re.search(guard.secret_pattern(prefixes), f"KEY={TOKEN_PREFIXES[kind]}short")
