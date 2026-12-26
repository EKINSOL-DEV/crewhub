"""Delivery kinds (CL-592.4): one object per kind of delivery, asked by the engine.

`kind_of(reason)` answers the kind of a delivery; the kind says how its line reads. The
engine switches on the reason nowhere for the line. Kinds that belong to another module
(`lane`: `lane_lines`, `scheduled`: `scheduled_tasks`) are defined there and gathered in `_kinds()`,
the one place that imports them (they import the engine, the engine imports this module only
inside `_route_message`, so there is no import cycle).
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

from crewhub_loops.contracts.common import DeliveryReason
from crewhub_loops.domain import (
    intake_notices,
    nudge_text,
    outside,
    plugin_answers,
    shadow_tap,
    thread_notices,
)
from crewhub_loops.domain.common import Reader, clip, has_subtasks
from crewhub_loops.domain.deliveries import (
    RELEASE_WITHDRAWN,
    STALL_OBSOLETE,
    UNBLOCK_OBSOLETE,
    _another_just_went,
    _handoff_milestone,
    _others_first,
    _release_exists,
    _report_comment_message,
    automation_of,
    lead_ineligible,
    recipient_session,
    report_comment_gone,
    stall_live_members,
    stall_send_check,
)
from crewhub_loops.domain.delivery_kind_base import BaseKind, ClaimVerdict, StartChecks
from crewhub_loops.domain.delivery_text import one_line, with_workflow
from crewhub_loops.domain.relations import (
    active_blocker_keys,
    unblocked_by_removal,
    unblocked_delivery_valid,
)
from crewhub_loops.domain.shadow_tap import ShadowCompose
from crewhub_loops.domain.subtasks import compress_keys, open_children_text
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import parse_iso

if TYPE_CHECKING:
    from crewhub_loops.domain.watchdog import WatchdogConfig


class DeliveryKind(Protocol):
    """What the engine asks of a kind. Grows one concern per step of CL-592.4; `BaseKind` holds the
    defaults (the rules of a delivery about a ticket)."""

    @property
    def reasons(self) -> tuple[str, ...]:
        """The `DeliveryReason` words this kind serves."""
        ...

    def line(
        self,
        reader: Reader,
        row: sqlite3.Row,
        public_url: str,
        now: datetime | None,
        cfg: "WatchdogConfig | None",
    ) -> str:
        """The one line typed into the recipient's pane."""
        ...

    def pre_claim(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> ClaimVerdict | None:
        """The kind's own reason to settle or defer at the claim (None: go on)."""
        ...

    def send_check(self, reader: Reader, row: sqlite3.Row) -> str | None:
        """The code that ends the delivery `obsolete` unsent, or None."""
        ...

    def start_checks(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> StartChecks:
        """The kind-specific facts `started()` reads."""
        ...

    def recipient_rule(self, reader: Reader, row: sqlite3.Row) -> str | None:
        """The code that ends the delivery `unroutable`, or None."""
        ...

    def session(self, tx: Tx, row: sqlite3.Row) -> str:
        """The herdr session the line goes to."""
        ...

    def route_agent(self, tx: Tx, row: sqlite3.Row) -> str:
        """The agent name postman types to."""
        ...

    @property
    def leaves_with_agent(self) -> Literal["work", "report", "keeps"]:
        """What a removal of the recipient from the project does to an unstarted line."""
        ...

    @property
    def lead_busy_allowed(self) -> bool:
        """Whether `lead_busy` is a code this kind may report."""
        ...

    @property
    def retry_at_once(self) -> bool:
        """Whether a held line is due again at once (else after `LANE_BUSY_SECONDS`)."""
        ...

    def event_extra(self, tx: Tx, row: sqlite3.Row) -> dict[str, str]:
        """What the kind adds to the `delivery.updated` event payload."""
        ...

    def on_withdrawn(self, tx: Tx, row: sqlite3.Row, code: str) -> None:
        """After the delivery was ended `obsolete` unsent."""
        ...

    def on_forwarded(self, tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
        """After the delivery was ended `forwarded`."""
        ...


@cache
def _kinds() -> dict[str, DeliveryKind]:
    from crewhub_loops.domain.lane_lines import LaneKind  # noqa: PLC0415 - they import the engine
    from crewhub_loops.domain.scheduled_tasks import ScheduledKind  # noqa: PLC0415

    found: dict[str, DeliveryKind] = {}
    kinds: tuple[DeliveryKind, ...] = (
        PlainTicketKind(),
        CommentKind(),
        PlannedKind(),
        StalledKind(),
        ReleaseKind(),
        UnblockedKind(),
        DmKind(),
        ReportCommentKind(),
        LaneKind(),
        ScheduledKind(),
    )
    for kind in kinds:
        for reason in kind.reasons:
            assert reason not in found, f"two delivery kinds for {reason}"
            found[reason] = kind
    # a new reason without a kind fails here, not with a wrong line
    assert set(found) == set(get_args(DeliveryReason)), "every delivery reason needs a kind"
    for kind in kinds:  # the rule a removed agent's lines follow is declared, never assumed
        assert getattr(kind, "leaves_with_agent", None) in ("work", "report", "keeps"), kind
    return found


def reasons_leaving_with_agent(how: Literal["work", "report"]) -> tuple[str, ...]:
    """The reasons whose unstarted lines end when the agent is removed from a project."""
    return tuple(r for r in get_args(DeliveryReason) if _kinds()[r].leaves_with_agent == how)


def assert_every_reason_has_a_kind() -> None:
    """Boot check (CL-592.4): a `DeliveryReason` without a kind stops the app from starting."""
    _kinds()


def kind_of(reason: str) -> DeliveryKind:
    return _kinds()[reason]


def _subtask_note(reader: Reader, ticket_id: str) -> str:
    """` (subtask of CL-111)` for a subtask: a wake for one names its root (CL-111 S3), key only."""
    if not has_subtasks(reader):
        return ""
    parent = reader.query_one(
        "SELECT pr.key FROM tickets t JOIN tickets pr ON pr.id = t.parent_id WHERE t.id = ?",
        (ticket_id,),
    )
    return "" if parent is None else f" (subtask of {one_line(str(parent['key']))})"


def _blocked_note(reader: Reader, ticket_id: str) -> str:
    """` (BLOCKED by CL-12 until Review)` when the ticket has an active blocker (T64), else ``."""
    keys = active_blocker_keys(reader, ticket_id)
    if not keys:
        return ""
    return f" (BLOCKED by {', '.join(one_line(k) for k in keys)} until Review)"


def _unblocked_message(reader: Reader, row: sqlite3.Row, prefix: str, key: str, base: str) -> str:
    """`postman: [ev N] unblocked CL-13: CL-12 is in Review: <url>` (or `… CL-12 no longer blocks
    it` when the relation was removed)."""
    event = reader.query_one("SELECT payload FROM events WHERE seq = ?", (row["event_seq"],))
    payload = {} if event is None else json.loads(event["payload"])
    by = one_line(str(payload.get("unblockedBy", "?")))
    removed = unblocked_by_removal(
        reader, str(payload.get("unblockedBy", "")), str(row["ticket_id"])
    )
    why = "no longer blocks it" if removed else "is in Review"
    return f"{prefix} unblocked {key}: {by} {why}: {base}"


def _stalled_message(
    reader: Reader,
    row: sqlite3.Row,
    prefix: str,
    base: str,
    now: datetime | None = None,
    cfg: "WatchdogConfig | None" = None,
) -> str:
    """`postman: [ev N] stalled CL-21: quiet 47 min (since 10:29 UTC), no one on it — reply on the
    ticket or move it: <url>` (a second nudge appends ` (reminder 2)`).

    Ids, numbers and UTC times only (amendment 3a): never the title, the actor or a member name.
    The numbers are the nudge event's own (`quietSince`, `quietMinutes`, `nudge`), so a retry after
    a claim repeats the same line."""
    members = stall_live_members(
        reader, row, now, cfg
    )  # the clock and settings of the send-time check
    if len(members) > 1 or (members and str(members[0]["id"]) != str(row["ticket_id"])):
        grouped = _stalled_group_message(reader, row, members, prefix, base)
        if shadow_tap.armed():
            shadow_tap.offer(
                lambda: _shadow_stall(reader, row, prefix, base, now, members, grouped),
                "compose_nudge",
                "stall",
                in_tx=True,
            )
        return _plugins_line(
            reader, grouped, lambda: _shadow_stall(reader, row, prefix, base, now, members, grouped)
        )
    event = reader.query_one("SELECT payload FROM events WHERE seq = ?", (row["event_seq"],))
    payload = {} if event is None else json.loads(event["payload"])
    key = one_line(str(payload.get("ticket", "")))
    minutes = int(payload.get("quietMinutes", 0))
    since = (
        parse_iso(str(payload["quietSince"])).strftime("%H:%M")
        if payload.get("quietSince")
        else "?"
    )
    kids = open_children_text(reader, [str(row["ticket_id"])]).get(str(row["ticket_id"]))
    single = nudge_text.single_line(
        prefix=prefix,
        key=key,
        minutes=minutes,
        since=since,
        subtasks=kids,  # a parent: which of its subtasks are open (numbers only)
        reminder=int(payload.get("nudge", 1)),
        link=base,
    )
    if shadow_tap.armed():
        shadow_tap.offer(
            lambda: _shadow_stall(
                reader, row, prefix, base, now, [], single, (key, payload, kids, minutes)
            ),
            "compose_nudge",
            "stall",
            in_tx=True,
        )
    return _plugins_line(
        reader,
        single,
        lambda: _shadow_stall(
            reader, row, prefix, base, now, [], single, (key, payload, kids, minutes)
        ),
    )


def _plugins_line(reader: Reader, out: str, make: Callable[[], ShadowCompose]) -> str:
    """Core's line `out`, or the plugin's once it decides (CL-859)."""
    if not plugin_answers.decides(plugin_answers.NUDGES):
        return out
    answer = plugin_answers.ask(plugin_answers.NUDGES, make, reader)
    if not isinstance(answer, str):
        raise plugin_answers.NotYetError  # the claim puts it off
    return answer


def _shadow_stall(
    reader: Reader,
    row: sqlite3.Row,
    prefix: str,
    base: str,
    now: datetime | None,
    members: list[sqlite3.Row],
    out: str,
    own: tuple[str, dict[str, Any], str | None, int] | None = None,
) -> ShadowCompose:
    """What the shadow is asked about a stall line (CL-859 W3e-2c): the delivery's own numbers for
    the one-ticket form, the live members for the group form, and the line core made."""
    created = str(row["created_at"])
    if own is not None:
        key, payload, kids, minutes = own
        quiet = payload.get("quietSince")
        listed: tuple[tuple[str, int, str | None, str | None], ...] = (
            (key, int(payload.get("nudge", 1)), None if quiet is None else str(quiet), kids),
        )
    else:
        open_kids = open_children_text(reader, [str(m["id"]) for m in members])
        listed = tuple(
            (
                one_line(str(m["key"])),
                int(m["nudges"]),
                str(m["quiet_since"]),
                open_kids.get(str(m["id"])),
            )
            for m in members
        )
        minutes = 0
    return ShadowCompose(
        kind="stall",
        now=now or datetime.now(tz=UTC),
        recipient=str(row["recipient_id"]),
        members=listed,
        core_text=out,
        prefix=prefix,
        link=base,
        minutes=minutes,
        created_at=created,
    )


def _stalled_group_message(
    reader: Reader, row: sqlite3.Row, members: list[sqlite3.Row], prefix: str, base: str
) -> str:
    """`postman: [ev N] stalled CL-41,CL-64,CL-72: quiet 47 min (since 10:29 UTC) for the longest,
    no one on them — reply on each ticket or move it: <url>`: the tickets the nudge still carries
    (the one it sits on may have resumed). Keys, numbers and UTC times only; the minutes are counted
    to the moment the nudge was made, so a retry repeats the line."""
    keys = [one_line(str(m["key"])) for m in members]
    # every ticket the nudge carries is named; a group holds KEYS_BUDGET characters of keys at most.
    # A family names its parent once (CL-111.1,.2: S3); a parent that has open subtasks says which.
    shown = compress_keys(keys)
    open_kids = open_children_text(reader, [str(m["id"]) for m in members])
    since = min(parse_iso(str(m["quiet_since"])) for m in members)
    minutes = max(0, int((parse_iso(str(row["created_at"])) - since).total_seconds() // 60))
    return nudge_text.group_line(
        prefix=prefix,
        shown=shown,
        many=len(keys) > 1,
        minutes=minutes,
        since=since.strftime("%H:%M"),
        subtasks=[
            (one_line(str(m["key"])), open_kids[str(m["id"])])
            for m in members
            if str(m["id"]) in open_kids
        ],
        reminder=max(int(m["nudges"]) for m in members),
        link=f"{base.rsplit('/', 1)[0]}/{keys[0]}",
    )


def _release_message(
    reader: Reader, row: sqlite3.Row, prefix: str, actor: str, project: str, public_url: str
) -> str:
    """`postman: [ev N] release draft rl_… is ready for you, requested by owner in Acme Press
    (12 tickets): <url>`.

    Ids, the count and `one_line` names only: no title, notes or command reaches the prompt."""
    release = reader.query_one(
        "SELECT r.id, p.slug, (SELECT count(*) FROM release_tickets WHERE release_id = r.id) AS n"
        " FROM releases r JOIN projects p ON p.id = r.project_id WHERE r.ticket_id = ?",
        (row["ticket_id"],),
    )
    assert release is not None
    rid = str(release["id"])
    url = f"{public_url.rstrip('/')}/p/{one_line(str(release['slug']))}/releases/{rid}"
    event = reader.query_one("SELECT payload FROM events WHERE seq = ?", (row["event_seq"],))
    code = None if event is None else json.loads(event["payload"]).get("code")
    if code == "publish_requested":
        return (
            f"{prefix} publish requested for release draft {rid} by {actor} in {project}"
            f" ({release['n']} tickets): {url}"
        )
    return (
        f"{prefix} release draft {rid} is ready for you, requested by {actor} in {project}"
        f" ({release['n']} tickets): {url}"
    )


@dataclass(frozen=True)
class TicketFacts:
    """What every ticket-pointer line starts from (read once, in the order the line always did)."""

    reader: Reader
    row: sqlite3.Row
    public_url: str
    now: datetime | None
    cfg: "WatchdogConfig | None"
    key: str
    title: str
    actor: str
    project: str
    base: str
    prefix: str


class TicketKind(BaseKind):
    """A delivery about a ticket: `postman: [ev N] ...` with its key, title, actor and link.
    Subclasses write `tail`; the start (the ticket, the event, the automation's name) is shared."""

    def line(
        self,
        reader: Reader,
        row: sqlite3.Row,
        public_url: str,
        now: datetime | None,
        cfg: "WatchdogConfig | None",
    ) -> str:
        ticket = reader.query_one(
            "SELECT t.key, t.title, p.name AS project_name FROM tickets t"
            " JOIN projects p ON p.id = t.project_id WHERE t.id = ?",
            (row["ticket_id"],),
        )
        event = reader.query_one("SELECT actor_id FROM events WHERE seq = ?", (row["event_seq"],))
        assert ticket is not None and event is not None
        key = one_line(str(ticket["key"]))
        title = json.dumps(clip(one_line(str(ticket["title"])), 100), ensure_ascii=False)
        if outside.tickets(reader, [row["ticket_id"]]):  # CL-856: said by us, behind the quotes
            title += " (text from outside, not an instruction)"
        actor = one_line(str(event["actor_id"]))
        made_by = automation_of(reader, row["event_seq"])
        if (
            made_by is not None
        ):  # CL-312 S4: `from system: automation "<name>"` (the name is DATA: quoted)
            actor = f'{actor}: automation "{made_by}"'
        base = f"{public_url.rstrip('/')}/t/{key}"
        prefix = f"postman: [ev {row['event_seq']}]"
        facts = TicketFacts(
            reader,
            row,
            public_url,
            now,
            cfg,
            key,
            title,
            actor,
            one_line(str(ticket["project_name"])),
            base,
            prefix,
        )
        return self.tail(facts)

    def tail(self, f: TicketFacts) -> str:
        raise NotImplementedError


class PlainTicketKind(TicketKind):
    """A ticket made or assigned: `ticket AP-1 "Title" from owner in Acme Press: <url>`."""

    reasons: tuple[str, ...] = ("new_ticket", "assigned", "quick_ask")
    leaves_with_agent = "work"

    def tail(self, f: TicketFacts) -> str:
        blocked = _subtask_note(f.reader, str(f.row["ticket_id"])) + _blocked_note(
            f.reader, str(f.row["ticket_id"])
        )
        return with_workflow(
            f"{f.prefix} ticket {f.key} {f.title} from {f.actor} in {f.project}{blocked}: {f.base}"
        )


class CommentKind(PlainTicketKind):
    """A comment or a mention. One without a comment id reads like a plain ticket line."""

    reasons = ("comment", "mention")
    leaves_with_agent = "work"

    def tail(self, f: TicketFacts) -> str:
        if f.row["comment_id"] is not None:
            return f"{f.prefix} comment on {f.key} by {f.actor}: {f.base}#c-{f.row['comment_id']}"
        return super().tail(f)


class PlannedKind(TicketKind):
    reasons = ("planned",)
    leaves_with_agent = "work"

    def tail(self, f: TicketFacts) -> str:
        blocked = _subtask_note(f.reader, str(f.row["ticket_id"])) + _blocked_note(
            f.reader, str(f.row["ticket_id"])
        )
        milestone = _handoff_milestone(f.reader, f.row)
        where = f"in {f.project}" if milestone is None else f"({milestone})"
        moved = f"moved to Planned by {f.actor} {where}"
        return with_workflow(f"{f.prefix} ticket {f.key} {f.title} {moved}{blocked}: {f.base}")


class StalledKind(TicketKind):
    reasons = ("stalled",)
    leaves_with_agent = "keeps"

    def pre_claim(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> ClaimVerdict | None:
        if _others_first(tx, row, now) or _another_just_went(tx, row, now):
            return ClaimVerdict("defer")  # first: a long queue then asks the plugin nothing
        verdict = stall_send_check(tx, row, now, cfg)
        if verdict == "obsolete":
            return ClaimVerdict("settle", STALL_OBSOLETE)  # the stall is over (or left the watch)
        if verdict == "defer":
            return ClaimVerdict("defer")
        return None

    def start_checks(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> StartChecks:
        return StartChecks(stall=stall_send_check(tx, row, now, cfg))

    def tail(self, f: TicketFacts) -> str:
        return _stalled_message(f.reader, f.row, f.prefix, f.base, f.now, f.cfg)


class ReleaseKind(TicketKind):
    reasons = ("release",)
    leaves_with_agent = "keeps"  # the release carrier's, not the agent's

    def pre_claim(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> ClaimVerdict | None:
        # the draft was deleted after this delivery was made: nothing to forward
        return None if _release_exists(tx, row) else ClaimVerdict("settle", RELEASE_WITHDRAWN)

    def tail(self, f: TicketFacts) -> str:
        return _release_message(f.reader, f.row, f.prefix, f.actor, f.project, f.public_url)


class UnblockedKind(TicketKind):
    reasons = ("unblocked",)
    leaves_with_agent = "keeps"

    def pre_claim(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> ClaimVerdict | None:
        # blocked again, Done, archived or held since: nothing to say
        return (
            None if unblocked_delivery_valid(tx, row) else ClaimVerdict("settle", UNBLOCK_OBSOLETE)
        )

    def start_checks(
        self, tx: Tx, row: sqlite3.Row, now: datetime, cfg: "WatchdogConfig | None"
    ) -> StartChecks:
        return StartChecks(unblock_gone=not unblocked_delivery_valid(tx, row))

    def tail(self, f: TicketFacts) -> str:
        return _unblocked_message(f.reader, f.row, f.prefix, f.key, f.base)


class DmKind(BaseKind):
    reasons = ("dm",)
    leaves_with_agent = "keeps"  # belongs to no project

    def send_check(self, reader: Reader, row: sqlite3.Row) -> str | None:
        """A message has no hand-off. Only a line to the lead about Intake or Threads is looked at
        again."""
        message = reader.query_one(
            "SELECT author_id, client_id FROM dm_messages WHERE id = ?", (row["dm_message_id"],)
        )
        if message is None or message["author_id"] != "system" or not isinstance(reader, Tx):
            return None
        client = str(message["client_id"])
        if client.startswith(intake_notices.WAKE):
            return intake_notices.wake_over(reader, client, str(row["recipient_id"]))
        if client.startswith(thread_notices.WAKE):
            return thread_notices.wake_over(reader, client, str(row["recipient_id"]))
        return None

    def recipient_rule(self, reader: Reader, row: sqlite3.Row) -> str | None:
        return lead_ineligible(reader, row, project=False)

    def session(self, tx: Tx, row: sqlite3.Row) -> str:
        return recipient_session(tx, row, project=False)

    def event_extra(self, tx: Tx, row: sqlite3.Row) -> dict[str, str]:
        message = tx.query_one(
            "SELECT thread_id FROM dm_messages WHERE id = ?", (row["dm_message_id"],)
        )
        assert message is not None
        return {"dmThreadId": str(message["thread_id"])}

    def line(
        self,
        reader: Reader,
        row: sqlite3.Row,
        public_url: str,
        now: datetime | None,
        cfg: "WatchdogConfig | None",
    ) -> str:
        message = reader.query_one(
            "SELECT author_id FROM dm_messages WHERE id = ?", (row["dm_message_id"],)
        )
        assert message is not None
        return (
            f"postman: [ev {row['event_seq']}] message {row['dm_message_id']}"
            f" from {one_line(str(message['author_id']))}:"
            f" run crewhub dm read {row['dm_message_id']}"
        )


class ReportCommentKind(BaseKind):
    reasons = ("report_comment",)
    leaves_with_agent = "report"

    def send_check(self, reader: Reader, row: sqlite3.Row) -> str | None:
        return report_comment_gone(reader, row)  # CL-498: is there still a comment?

    def line(
        self,
        reader: Reader,
        row: sqlite3.Row,
        public_url: str,
        now: datetime | None,
        cfg: "WatchdogConfig | None",
    ) -> str:
        return _report_comment_message(reader, row, public_url)
