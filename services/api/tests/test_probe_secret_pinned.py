"""CL-610.12: the probes keep their own list of the product's token prefixes (they run without the package),
pinned here to the ONE table (`auth/token_shapes.py`): a prefix added to the table fails this until the
probes hide it too. Reads the two scripts as text; nothing is started."""

import re
from pathlib import Path

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES

ROOT = Path(__file__).resolve().parents[3]


def test_both_probes_hide_every_token_prefix_of_the_table() -> None:
    assert TOKEN_PREFIXES  # an empty table would make the loop below pass without checking anything
    for name in ("team-probe.sh", "team-probe.py"):
        text = (ROOT / "scripts" / name).read_text()
        found = re.search(
            r'SECRET = re\.compile\(\s*r"\((ch\[[a-z]+\]_\[A-Za-z0-9_-\]\{8,\})\|', text
        )
        assert found, f"{name}: the probe's own-token pattern is not where this test looks"
        pattern = re.compile(found.group(1), re.IGNORECASE)
        for prefix in TOKEN_PREFIXES.values():
            assert pattern.search(prefix + "a1B2c3D4"), f"{name} does not hide {prefix}"
