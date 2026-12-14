"""CL-347: the desktop app shared over Tailscale. ONE name, the owner's choice, stored in `meta`.

The app's API listens on 127.0.0.1 only and its Host/Origin guard lists loopback names only.
`tailscale serve` forwards a tailnet name as the Host, so without this
the API answers 403 to it. The owner may allow exactly ONE name of one fixed shape,
`<machine>.<tailnet>.ts.net` (lower case, no port, no path, no wildcard).
What the name changes, and nothing more: that Host (and `https://<name>` as an Origin) passes
the guard, `public_url` becomes `https://<name>` (links in messages open on
the other device), and the sign-in cookie is `Secure` for that Host.

RULES (the coordinator, 13/10): (1) only the owner's signed-in session may set it; (2) while setup
is OPEN, or before any account exists, the stored name is IGNORED (`effective`):
nothing is reachable by it before the owner exists; (3) it exists only in the desktop app
(`Settings.owner_from_setup`): a server has no such route and ignores the row;
(4) Tailscale Funnel is not a thing this module knows. The guard reads `effective` per request
(no restart), so "off" is "off" at the next request.
"""

import re
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import setup_token
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

META_KEY = "desktop_share_host"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST_RE = re.compile(rf"{_LABEL}\.{_LABEL}\.ts\.net")  # <machine>.<tailnet>.ts.net, exactly


def available(settings: Settings) -> bool:
    """Whether this API is the desktop app's (the one flag the sidecar sets). A server has no
    sharing route and ignores the `meta` row. The ONE place of this feature that names the flag."""
    return (
        settings.owner_from_setup or settings.service_profile
    )  # CL-536: the service profile has its own setting; it does not copy the app's flag


def port_for(main_port: int) -> int | None:
    """The sharing port: the app's own port + 1, on 127.0.0.1 only, open ONLY while sharing is in
    force. `tailscale serve` points at it and at nothing else. None when it would be out of
    range."""
    return main_port + 1 if 1024 <= main_port < 65535 else None


def valid(host: object) -> bool:
    return isinstance(host, str) and HOST_RE.fullmatch(host) is not None


def stored(reader: Reader) -> str | None:
    """The name in `meta`, if it still has the fixed shape (a row edited by hand to anything
    else reads as no name)."""
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (META_KEY,))
    return str(row["value"]) if row is not None and valid(row["value"]) else None


def setup_closed(reader: Reader) -> bool:
    """An account exists and the first-run setup is closed."""
    state = reader.query_one("SELECT value FROM meta WHERE key = ?", (setup_token.STATE,))
    if state is not None and str(state["value"]) == "open":
        return False
    return reader.query_one("SELECT 1 FROM users LIMIT 1") is not None


def effective(reader: Reader) -> str | None:
    """The name the guard, `public_url` and the cookie may use RIGHT NOW: stored, and setup
    closed. None otherwise."""
    name = stored(reader)
    return name if name is not None and setup_closed(reader) else None


def wanted(reader: Reader) -> bool:
    """Whether the sharing port should be open now (asked by `reconcile`, under its lock)."""
    return effective(reader) is not None


def set_host(
    db: Database, bus: Bus | None, *, actor_id: str, owner_user_id: str, host: str | None
) -> None:
    """The owner allows one name (or stops allowing it). `host` None = off. The caller opens or
    closes the sharing port afterwards."""
    if host is not None and not valid(host):
        raise ApiError(
            "validation_error",
            "The address is <machine>.<tailnet>.ts.net: lower case, no https://, no port, no path",
            {"field": "host"},
        )
    with write_tx(db, bus) as tx:
        require_owner(tx, actor_id, owner_user_id)
        if host is not None and not setup_closed(tx):
            raise ApiError(
                "conflict", "Sharing can be set once the first account exists", status=409
            )
        if host is None:
            tx.execute("DELETE FROM meta WHERE key = ?", (META_KEY,))
        else:
            tx.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                " updated_at = excluded.updated_at",
                (META_KEY, host, now_iso()),
            )
        audit.record(
            tx,
            actor_id=actor_id,
            action="desktop.sharing",
            target_id="desktop",
            evidence={"host": host} if host is not None else {},
            outcome="shared" if host is not None else "stopped",
        )


def view(reader: Reader, main_port: int, listening: bool) -> dict[str, Any]:
    """What the owner's page may read: the stored name, whether it is in force, the sharing port
    `tailscale serve` must point at, and whether that port is open now."""
    name = stored(reader)
    return {
        "host": name,
        "active": name is not None and setup_closed(reader),
        "port": port_for(main_port),
        "listening": listening,
    }
