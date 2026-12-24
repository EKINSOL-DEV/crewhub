"""CL-416: is the postman running? ONE fixed word for every page.

The postman (agent `postman`, a router) is what carries new tickets and messages to the agents:
when it is not running they wait. The state is read from the facts the server already has about
its lane (the lane watch, CL-329's login episodes), nothing new is stored:

  no_lane         the agent has no lane row: nothing can start it
  needs_login     its tool says the login expired (an open `agent_login_state` row)
  watcher_silent  the lane watch has reported before but not for `STALE_S`: nothing below is current
  limited         an unresolved `capacity` alert of its lane: the tool is at its usage limit
  gone            the watch sees no pane of that name (or says it is gone)
  running         the watch sees the pane
  unknown         NOTHING is claimed: no watcher has ever reported (a fresh install), or setup is
                  not done yet (below)

SETUP NOT DONE YET (CL-506) answers `unknown` before anything above is judged: the onboarding's
`lead` step is still `pending` AND the postman has never run on this install (the lane watch has
never observed a lane named `postman`). A fresh install has the seeded `postman` agent but no lane
for it until setup starts it, so it would read `no_lane` and every page would shout "message
delivery is not running" about something nobody has started yet. The rule lives here, once, so every
page and every person (also a member, who cannot read the onboarding) gets the same word. Once the
lead step is done or skipped, or the postman has been seen, every state is as above: a postman that
stops later still shows the notice.

Priority is the order above. Read-only; every signed-in person may ask; the answer carries no
name, pane, host or path."""

from datetime import datetime
from typing import Any

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.lane_health import STALE_S
from crewhub_loops.timeutil import parse_iso, utcnow

POSTMAN = "postman"


def _setup_not_done(reader: Reader) -> bool:
    """CL-506: the onboarding's lead step is pending AND the postman was never observed."""
    lead = reader.query_one("SELECT state FROM onboarding_steps WHERE step = 'lead'")
    if lead is None or lead["state"] != "pending":
        return False
    seen = reader.query_one("SELECT 1 FROM lane_observations WHERE name = ? LIMIT 1", (POSTMAN,))
    return seen is None


def has_lane(reader: Reader) -> bool:
    """Without a lane there is no postman: on such a computer the watcher delivers by itself."""
    lane = reader.query_one("SELECT 1 FROM agent_lanes WHERE agent_id = ?", (POSTMAN,))
    return lane is not None


def state(reader: Reader, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    if (
        reader.query_one("SELECT 1 FROM agents WHERE principal_id = ? AND disabled = 0", (POSTMAN,))
        is None
    ):
        return {"state": "unknown", "since": None}
    if _setup_not_done(reader):
        return {"state": "unknown", "since": None}
    if not has_lane(reader):
        return {"state": "no_lane", "since": None}
    login = reader.query_one(
        "SELECT since FROM agent_login_state WHERE agent_id = ? AND cleared_at IS NULL", (POSTMAN,)
    )
    if login is not None:
        return {"state": "needs_login", "since": str(login["since"])}
    newest = reader.query_one("SELECT max(received_at) AS at FROM lane_watch_health")
    if newest is None or newest["at"] is None:
        return {"state": "unknown", "since": None}  # no watcher has ever reported
    try:
        silent = (now - parse_iso(str(newest["at"]))).total_seconds() > STALE_S
    except ValueError:
        silent = True
    if silent:
        return {"state": "watcher_silent", "since": str(newest["at"])}
    alert = reader.query_one(
        "SELECT opened_at FROM lane_alerts WHERE name = ? AND kind = 'capacity'"
        " AND state IN ('open', 'delivered') ORDER BY opened_at DESC LIMIT 1",
        (POSTMAN,),
    )
    if alert is not None:
        return {"state": "limited", "since": str(alert["opened_at"])}
    seen = reader.query_one(
        "SELECT status, status_since FROM lane_observations WHERE name = ?"
        " ORDER BY received_at DESC LIMIT 1",
        (POSTMAN,),
    )
    if seen is None or seen["status"] == "gone":
        return {"state": "gone", "since": None if seen is None else str(seen["status_since"])}
    return {"state": "running", "since": None}
