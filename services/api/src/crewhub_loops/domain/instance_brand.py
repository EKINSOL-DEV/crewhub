"""CL-582: what this crewhub instance calls itself: a short subtitle under "crewhub" and the colour
of the brand circle. Two values in the `meta` table (no migration): `instance.subtitle` and
`instance.mark_colour`.

- subtitle: at most 24 printable characters, trimmed; empty = none. No control or invisible
  character and nothing key-shaped (it is shown to everybody, the login page included).
- colour: exactly `#rrggbb`, lower case, or empty = the default (the design token `--accent`,
  set by the page). It is runtime data a person picks freely; no colour is written in the
  source.
- Read: by anybody, the login page before sign-in included (`GET /api/instance/brand`, public,
  the two values and nothing else). Write: the owner's own human session only (`owner_only`, as
  the permission mode of CL-574), ONE audit row `instance.brand` per change, the same values
  write nothing."""

import re
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.agents import refuse_pairing
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.textsafe import BAD_CHARS, has_key
from crewhub_loops.timeutil import now_iso

SUBTITLE_KEY = "instance.subtitle"
COLOUR_KEY = "instance.mark_colour"
SUBTITLE_MAX = 24
COLOUR = re.compile(r"^#[0-9a-f]{6}$")


def read(reader: Reader) -> dict[str, str]:
    def value(key: str) -> str:
        row = reader.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return "" if row is None else str(row["value"])

    return {"subtitle": value(SUBTITLE_KEY), "markColour": value(COLOUR_KEY)}


def _invalid(field: str, reason: str) -> ApiError:
    return ApiError(
        "validation_error", f"The {field} is not acceptable", {"field": field, "reason": reason}
    )


def clean_subtitle(text: str) -> str:
    text = text.strip()
    if not text:  # empty (or only spaces) clears the subtitle
        return ""
    if len(text) > SUBTITLE_MAX:
        raise _invalid("subtitle", "too_long")
    if BAD_CHARS.search(text) or not text.isprintable():
        raise _invalid("subtitle", "not_printable")
    if has_key(text):
        raise _invalid("subtitle", "key_like")
    return text


def clean_colour(text: str) -> str:
    if text != "" and not COLOUR.fullmatch(text):
        raise _invalid("markColour", "format")
    return text


def set_brand(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    owner_user_id: str,
    subtitle: str,
    mark_colour: str,
) -> dict[str, str]:
    refuse_pairing(actor)
    with write_tx(db, bus) as tx:
        if not (actor.is_human and is_owner(tx, actor.id, owner_user_id)):
            raise ApiError("owner_only", "only the owner may name this crewhub", status=403)
        subtitle = clean_subtitle(subtitle)  # after the gate: a refused caller learns nothing else
        mark_colour = clean_colour(mark_colour)
        before = read(tx)
        evidence: dict[str, str] = {}
        if before["subtitle"] != subtitle:
            evidence.update({"fromSubtitle": before["subtitle"], "toSubtitle": subtitle})
        if before["markColour"] != mark_colour:
            evidence.update({"fromColour": before["markColour"], "toColour": mark_colour})
        if not evidence:
            return before
        now = now_iso()
        for key, value in ((SUBTITLE_KEY, subtitle), (COLOUR_KEY, mark_colour)):
            tx.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                " updated_at = excluded.updated_at",
                (key, value, now),
            )
        audit.record(
            tx,
            actor_id=actor.id,
            action="instance.brand",
            target_id="instance",
            evidence=evidence,
            outcome="changed",
        )
        return {"subtitle": subtitle, "markColour": mark_colour}
