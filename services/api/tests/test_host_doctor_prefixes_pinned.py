"""CL-610.12: the host doctor keeps its own list of the product's token prefixes (it runs without the package),
pinned here to the ONE table (`auth/token_shapes.py`). The real report filter, key check and log redaction (after CL-672
step 2 the deploy folder report uses the filter and the redaction, and `backup` the key check, through the manifest's
validation) are called with a token of each prefix: a prefix added to the table fails this until they drop it too.
In memory, nothing started."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import crewhub_host as host  # noqa: E402

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES  # noqa: E402


def test_the_host_doctor_drops_and_redacts_every_token_prefix_of_the_table() -> None:
    assert TOKEN_PREFIXES  # an empty table would make the loop below pass without checking anything
    for prefix in TOKEN_PREFIXES.values():
        token = prefix + "a1B2c3D4"
        path = f"/home/user/work/{token}"  # a session name or a project folder that holds a token
        assert not host.server_safe(path), f"the report filter lets {prefix} through"
        assert host.key_like(token), f"key_like misses {prefix}"
        assert host.redact_line(path.encode()) == host.REDACTED_LINE, (
            f"the log lets {prefix} through"
        )
        assert host.redact(f"opened {token} ok") == host.REDACTED_LINE
