"""What is left of the AG8a identity migration (CL-233 3.1): the freeze, the pause and the alias.

The migration itself (the successor principal, the cutover transaction, the migration token, the
host rename driven by an agent action) went with the old road. Three reads stay because kept code
asks them: whether a rename's write freeze is on (`frozen`), whether dispatch is paused
(`dispatch_paused`, read by the postman's paths) and what a renamed agent's old name stands for
(`resolve_alias`, read by deliveries, mentions and the watchdog). Rows written by an earlier
migration (a disabled agent with a successor) are still honoured.
"""

import json
from typing import Any

from crewhub_loops.auth.agents import FREEZE_KEY
from crewhub_loops.domain.common import Reader

PAUSED_KEY = "dispatch_paused"
MAX_ALIAS_CHAIN = 4


def frozen(reader: Reader) -> dict[str, Any] | None:
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (FREEZE_KEY,))
    return None if row is None else dict(json.loads(row["value"]))


def dispatch_paused(reader: Reader) -> bool:
    return reader.query_one("SELECT 1 FROM meta WHERE key = ?", (PAUSED_KEY,)) is not None


def resolve_alias(reader: Reader, handle: str) -> str | None:
    """The enabled agent a renamed agent's old name stands for, or None.

    An alias is a disabled agent with a successor. It resolves for mentions and late deliveries
    only: it authenticates nothing (a disabled agent's key is refused), holds no right and is never
    an actor. The chain is bounded and cycle-safe, and must end in an enabled agent."""
    seen = {handle}
    current = handle
    for _ in range(MAX_ALIAS_CHAIN):
        row = reader.query_one(
            "SELECT disabled, successor_id FROM agents WHERE principal_id = ?", (current,)
        )
        if row is None:
            return None
        if not row["disabled"]:
            return None if current == handle else current
        following = row["successor_id"]
        if following is None or following in seen:
            return None
        seen.add(following)
        current = following
    return None
