"""What every delivery kind answers by default (CL-592.4).

A leaf: it imports nothing of the delivery engine at module level, so a kind that lives in another
module (`lane_lines`, `scheduled_tasks`) can subclass `BaseKind` without an import cycle. The
defaults are the rules of a delivery about a ticket; a kind overrides only where it differs.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx

if TYPE_CHECKING:
    from crewhub_loops.domain.watchdog import WatchdogConfig


@dataclass(frozen=True)
class ClaimVerdict:
    """What the claim does with a delivery that is no longer worth sending: `settle` it unsent with
    `code` (so it cannot starve the queue behind it) or `defer` it (nothing is sent now)."""

    action: Literal["settle", "defer"]
    code: str = ""


@dataclass(frozen=True)
class StartChecks:
    """The kind-specific facts `started()` reads before it decides, all with the neutral default."""

    stall: str = "ok"  # a stalled nudge: ok | obsolete | defer
    lane: str = "ok"  # a lane wake: the verdict of `lane_send_check`
    busy: bool = False  # the lead started working since the sweep (scheduled runs)
    unblock_gone: bool = False  # an unblocked line whose ticket is blocked, done, archived or held


class BaseKind:
    reasons: tuple[str, ...] = ()
    # What happens to the unstarted lines of an agent that is removed from a project
    # (`membership_handoff`): "work" ends them `obsolete` with the ticket work, "report" ends them
    # with the report lines, "keeps" leaves them (they belong to no project, or to someone else).
    # No default: a new kind has to say, and the boot check refuses one that does not (CL-502).
    leaves_with_agent: Literal["work", "report", "keeps"]

    def line(
        self,
        reader: Reader,
        row: sqlite3.Row,
        public_url: str,
        now: datetime | None,
        cfg: "WatchdogConfig | None",
    ) -> str:
        raise NotImplementedError

    def pre_claim(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> ClaimVerdict | None:
        """The kind's own reason to settle or defer at the claim (None: go on)."""
        return None

    def send_check(self, reader: Reader, row: sqlite3.Row) -> str | None:
        """The `last_error` code that ends the delivery `obsolete` unsent, or None."""
        from crewhub_loops.domain import deliveries  # noqa: PLC0415 - the engine imports the kinds

        return deliveries.generic_send_check(reader, row)

    def start_checks(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> StartChecks:
        return StartChecks()

    def recipient_rule(self, reader: Reader, row: sqlite3.Row) -> str | None:
        """The `last_error` code that ends the delivery `unroutable`, or None."""
        from crewhub_loops.domain import deliveries  # noqa: PLC0415

        return deliveries.lead_ineligible(reader, row, project=True)

    def session(self, tx: Tx, row: sqlite3.Row) -> str:
        """The herdr session the line goes to ('' = none)."""
        from crewhub_loops.domain import deliveries  # noqa: PLC0415

        return deliveries.recipient_session(tx, row, project=True)

    def route_agent(self, tx: Tx, row: sqlite3.Row) -> str:
        """The agent name postman types to."""
        return str(row["recipient_id"])

    # what a busy lead means for this kind (`/started` holds the line, `retry_later` defers it)
    lead_busy_allowed: bool = False  # `lead_busy` is a code only a wake or a scheduled run reports
    retry_at_once: bool = False  # held lines look again at once (a wake), not after 10 s

    def event_extra(self, tx: Tx, row: sqlite3.Row) -> dict[str, str]:
        """What the kind adds to the `delivery.updated` event payload."""
        return {}

    def on_withdrawn(self, tx: Tx, row: sqlite3.Row, code: str) -> None:
        """After the delivery was ended `obsolete` unsent, in the same transaction."""

    def on_forwarded(self, tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
        """After the line was typed and the delivery ended `forwarded`, in the same transaction."""
