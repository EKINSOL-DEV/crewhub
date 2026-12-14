"""CL-532: the pane channel (a view of the screen and, with input on, closed key, text and
trust sends), IN MEMORY (docs/notes/cl532-agent-pane-in-the-web.md §2, §3, §6, §7).

A view session ("lease") is the owner's, for ONE agent's pane, bound to `(agent, host, session,
pane, lane
revision)` as the lane row says when it is opened (the pane instance, pid and start time, is a
later slice). Nothing
is written to disk: the leases, the queue and the newest snapshot live in this object, in the API
process, and are
dropped when a lease ends or the process restarts (the host's next poll then finds no lease and
reads nothing).

* ONE lease per owner and agent: opening again is refused (`open_elsewhere`) unless the same web
  session takes it over (`take_over`), which ends the first with the reason `taken_over`.
* A lease lasts `LEASE_S` seconds from its last heartbeat, ends after `IDLE_S` without OWNER
  ACTIVITY (a heartbeat
  is not activity), when the owner's session is gone, when its lane binding changes, and when its
  host stops
  polling for `HOST_GONE_S`. Ending it deletes its queued item and drops its snapshot.
* The page's read enqueues at most ONE open read per lease; per PANE (so two tabs do not double
  it) a read may
  start at most once per 1.5 s and 40 times a minute (`slow_down`).
* The host gets the oldest item once, and answers it with the binding echoed whole; an answer
  whose binding
  differs from the lease's, or for a lease that ended, is dropped. Item kinds are a closed set:
  `read`, `key`, `text`, `trust`.
"""

import functools
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from crewhub_loops.api.errors import ApiError

LEASE_S = 20
IDLE_S = 600  # ten minutes without owner activity
HOST_GONE_S = 30
READ_TTL_S = 5  # a read nobody took in this time is dropped
READ_GAP_S = 1.5
READS_PER_MINUTE = 40
REFRESH_S = 2
GONE_KEEP_S = (
    60  # how long the reason a view ended is kept, for that view's next call (no screen, no text)
)
OPEN_ELSEWHERE = "This agent's terminal is already open in another tab or window."


def _locked[F: Callable[..., Any]](method: F) -> F:
    """Every channel operation runs under the channel's ONE lock: two opens cannot both win, and the
    API's sweep timer cannot run through a half-made change."""

    @functools.wraps(method)
    def wrapper(self: "PaneChannel", *args: Any, **kwargs: Any) -> Any:
        with self.lock:
            return method(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


SEND_TTL_S = 10  # a send nobody ran in this time is dropped and never run
SEND_GAP_S = 1.0
SENDS_PER_MINUTE = 20
TRUST_WORDS = frozenset(
    {"answered", "folder_untrusted", "not_shown"}
)  # what a `trust` item answers


@dataclass
class Work:
    id: str
    lease: str
    kind: str
    seq: int
    deadline: float
    created: float = 0.0
    value: str = ""  # a send: the key word, or the text line (memory only, never audited)
    state: str = "queued"  # queued -> claimed -> done


@dataclass
class Lease:
    id: str
    agent: str
    host: str
    session: str
    pane: str
    revision: int
    program: str
    owner: str  # the owner's principal id
    owner_session: str  # the hash of the owner's web session
    opened: float
    expires: float
    last_activity: float
    reads: int = 0
    seq: int = 0
    snapshot: dict[str, Any] | None = None
    work: Work | None = None
    instance: dict[str, Any] | None = None  # {pid, start}: bound by the host's first proof
    input: bool = False  # the owner's "Enable input" tap, for THIS view session only
    send: Work | None = None  # at most one open send
    ended: str | None = None


@dataclass
class Ended:
    """A lease that ended, for the audit row the caller writes (no screen text, only the count of
    reads)."""

    lease: str
    agent: str
    host: str
    owner: str
    reason: str
    reads: int


@dataclass
class SendDone:
    """A send that finished or was cut off, for its audit row: the kind, the key word or the text's
    LENGTH (never the text), and how it ended."""

    lease: str
    agent: str
    host: str
    owner: str
    kind: str
    size: str
    outcome: str


@dataclass
class PaneChannel:
    clock: Callable[[], float] = time.monotonic
    leases: dict[str, Lease] = field(default_factory=dict)
    works: dict[str, Work] = field(default_factory=dict)
    starts: dict[tuple[str, str, str], deque[float]] = field(
        default_factory=dict
    )  # per (host, session, pane)
    host_seen: dict[str, float] = field(default_factory=dict)
    ended: list[Ended] = field(default_factory=list)
    session_alive: Callable[[str], bool] | None = None  # is the owner's web session still valid
    host_alive: Callable[[str], bool] | None = (
        None  # is the computer still enrolled, enabled and keyed
    )
    sends: dict[tuple[str, str, str], deque[float]] = field(default_factory=dict)
    boots: dict[str, str] = field(default_factory=dict)  # host -> the boot token of its process
    sent: list[SendDone] = field(default_factory=list)
    lock: Any = field(default_factory=threading.RLock, repr=False)
    gone: dict[str, tuple[str, str, str, float]] = field(
        default_factory=dict
    )  # lease -> reason, owner session, agent, when

    # -- the owner's side --------------------------------------------------------------------------

    @_locked
    def open(
        self,
        owner: str,
        owner_session: str,
        agent: str,
        host: str,
        session: str,
        pane: str,
        revision: int,
        take_over: bool = False,
        program: str = "",
    ) -> Lease:
        """ONE view per owner and agent. A second open does NOT silently win: it is refused
        (`open_elsewhere`) unless the owner said so (`take_over`, "Open here instead"), which
        ends the
        first view with that reason."""
        self.sweep()
        now = self.clock()
        for old in [x for x in self.leases.values() if x.owner == owner and x.agent == agent]:
            # only the SAME web session may take its own view over; another session of the owner
            # (another browser, another device) is refused and must close the first view itself
            if not take_over or old.owner_session != owner_session:
                raise ApiError(
                    "open_elsewhere", OPEN_ELSEWHERE, {"reason": "open_elsewhere"}, status=409
                )
            self._end(old, "taken_over")
        lease = Lease(
            id="pl_" + secrets.token_urlsafe(16),
            agent=agent,
            host=host,
            session=session,
            pane=pane,
            revision=revision,
            program=program,
            owner=owner,
            owner_session=owner_session,
            opened=now,
            expires=now + LEASE_S,
            last_activity=now,
        )
        self.leases[lease.id] = lease
        self.host_seen.setdefault(host, now)
        return lease

    @_locked
    def lease_of(self, lease_id: str, owner_session: str, agent: str) -> Lease:
        """The owner's live lease, or the refusal: another session's lease is an unknown one."""
        self.sweep()
        found = self.leases.get(lease_id)
        if found is None or found.owner_session != owner_session or found.agent != agent:
            why = self.gone.get(lease_id)
            reason = None if why is None or why[1] != owner_session or why[2] != agent else why[0]
            raise ApiError("view_closed", "This view is closed", {"reason": reason}, status=410)
        return found

    @_locked
    def heartbeat(self, lease: Lease) -> None:
        lease.expires = self.clock() + LEASE_S

    @_locked
    def activity(self, lease: Lease) -> None:
        lease.last_activity = self.clock()

    @_locked
    def close(self, lease: Lease, reason: str = "closed") -> None:
        self._end(lease, reason)

    @staticmethod
    def _rate_window(
        table: dict[tuple[str, str, str], deque[float]],
        lease: Lease,
        now: float,
        gap: float,
        cap: int,
        message: str,
    ) -> None:
        """One start per pane at most every `gap` seconds and `cap` a minute (`slow_down`, 429);
        a start that passes is recorded."""
        starts = table.setdefault((lease.host, lease.session, lease.pane), deque())
        while starts and now - starts[0] >= 60:
            starts.popleft()
        if (starts and now - starts[-1] < gap) or len(starts) >= cap:
            raise ApiError("slow_down", message, status=429)
        starts.append(now)

    @_locked
    def read(self, lease: Lease) -> dict[str, Any] | None:
        """The newest snapshot, and an open read when none is open (the caps hold: `slow_down`)."""
        now = self.clock()
        if lease.work is None:
            self._rate_window(
                self.starts, lease, now, READ_GAP_S, READS_PER_MINUTE, "Reading too fast: slow down"
            )
            lease.seq += 1
            work = Work(
                id="pw_" + secrets.token_hex(8),
                lease=lease.id,
                kind="read",
                seq=lease.seq,
                deadline=now + READ_TTL_S,
                created=now,
            )
            lease.work = work
            self.works[work.id] = work
        return lease.snapshot

    @_locked
    def enable_input(self, lease: Lease) -> None:
        """The owner's ONE tap for this view session. It ends with the view (close, sign-out, idle,
        a binding change): the next view starts read-only again."""
        lease.input = True
        lease.last_activity = self.clock()

    @_locked
    def send(self, lease: Lease, kind: str, value: str) -> Work:
        """Queue ONE send (a key, or a text line). Refused unless input is on, the instance is
        bound (a screen was proven), none is open, and the caps hold."""
        if kind not in ("key", "text", "trust"):
            raise ApiError("bad_values", "Unknown item", status=422)
        if not lease.input:
            raise ApiError("control_off", "Input is not enabled in this view", status=409)
        if lease.instance is None:
            raise ApiError("not_ready", "This view has not read the terminal yet", status=409)
        if kind == "trust" and (lease.snapshot is None or lease.snapshot.get("hint") != "trust"):
            raise ApiError(
                "no_dialog", "The terminal does not show the folder-trust question", status=409
            )  # the host said so on its last read; it proves the dialog again before every key
        if kind != "trust" and lease.snapshot is not None and lease.snapshot.get("hint") == "trust":
            raise ApiError(
                "use_trust", "Use the trust answer for this question", status=409
            )  # the folder-trust dialog is up: a plain key or line is never how it is answered
        if lease.send is not None:
            raise ApiError("send_busy", "The last send is still running", status=409)
        now = self.clock()
        self._rate_window(
            self.sends, lease, now, SEND_GAP_S, SENDS_PER_MINUTE, "Sending too fast: slow down"
        )
        lease.last_activity = now
        work = Work(
            id="pw_" + secrets.token_hex(8),
            lease=lease.id,
            kind=kind,
            seq=0,
            deadline=now + SEND_TTL_S,
            created=now,
            value=value,
        )
        lease.send = work
        self.works[work.id] = work
        return work

    def _finish_send(self, lease: Lease, outcome: str) -> None:
        work = lease.send
        if work is None:
            return
        lease.send = None
        self.works.pop(work.id, None)
        size = (
            work.value
            if work.kind == "key"
            else ""
            if work.kind == "trust"
            else str(len(work.value))
        )
        if work.kind == "trust" and lease.snapshot is not None:
            lease.snapshot["hint"] = "none"  # a second click needs a new read that shows the dialog
        self.sent.append(
            SendDone(lease.id, lease.agent, lease.host, lease.owner, work.kind, size, outcome)
        )

    @_locked
    def pending_sends(self) -> list[SendDone]:
        """The audit records not yet committed (kept until `done_sends` removes them)."""
        return list(self.sent)

    @_locked
    def done_sends(self, record: SendDone) -> None:
        self.sent.remove(record)

    # -- the host's side
    # ----------------------------------------------------------------------------

    @_locked
    def poll(self, host: str, boot: str | None = None) -> tuple[int, list[tuple[Work, Lease]]]:
        """The open leases of `host` and its oldest queued item (a send first), handed out once.
        A NEW boot token means the host process restarted: every send it had claimed is cancelled
        (it keeps nothing, so it presses nothing)."""
        self.host_seen[host] = self.clock()  # polling now = alive, before the sweep judges it
        if boot is not None:
            before = self.boots.get(host)
            self.boots[host] = boot
            if before is not None and before != boot:
                for lease in self.leases.values():
                    if (
                        lease.host == host
                        and lease.send is not None
                        and lease.send.state == "claimed"
                    ):
                        self._finish_send(lease, "cancelled")
        self.sweep()
        mine = [x for x in self.leases.values() if x.host == host]
        for lease in mine:
            for work in (lease.send, lease.work):
                if work is not None and work.state == "queued":
                    work.state = "claimed"
                    return len(mine), [(work, lease)]
        return len(mine), []

    @_locked
    def check(self, host: str, lease_id: str, work_id: str | None = None) -> bool:
        """Is this lease still the host's to serve: live, not ended, bound to this host. With a
        work id (the host asks before each dispatch): that item is the lease's, claimed and not past
        its deadline, and a send also needs the owner's input to be on in THIS view."""
        self.sweep()
        found = self.leases.get(lease_id)
        if found is None or found.host != host:
            return False
        if work_id is None:
            return True
        work = self.works.get(work_id)
        if work is None or work.lease != lease_id or work.state != "claimed":
            return False
        if self.clock() >= work.deadline:
            return False
        return work.kind == "read" or found.input

    @_locked
    def answer(
        self,
        host: str,
        work_id: str,
        binding: dict[str, Any],
        word: str,
        lines: list[str],
        at: str,
        hint: str = "none",
    ) -> None:
        self.sweep()
        work = self.works.get(work_id)
        lease = None if work is None else self.leases.get(work.lease)
        if work is None or lease is None or lease.host != host or work.state != "claimed":
            raise ApiError("not_found", "No such work for this host")
        work.state = "done"
        if work.kind != "read":
            self._answer_send(lease, work, binding, word)
            return
        lease.work = None
        self.works.pop(work_id, None)
        mine = self._binding(lease)
        if word == "ok" and binding.get("instance") is None:
            return  # an ok without an instance is no proven screen: dropped (the model refuses it)
        first = lease.instance is None and word == "ok"
        if (
            first
        ):  # the host's first proof binds the instance, in the same answer that carries the screen
            mine["instance"] = binding["instance"]
        if binding != mine:  # a late answer after a change is dropped, never shown
            return
        if word == "ok":
            if first:
                lease.instance = binding["instance"]
            lease.reads += 1
            shown = hint if hint == "trust" and lease.program == "claude" else "none"
            lease.snapshot = {"lines": lines, "hint": shown, "at": at, "seq": work.seq}
        elif word in ("binding_changed", "no_pane"):
            self._end(lease, "binding_changed")
        elif word == "not_agent":
            self._end(lease, "not_agent")

    @staticmethod
    def _binding(lease: Lease) -> dict[str, Any]:
        """What a host's answer must echo whole: the lease's binding, the pane instance included."""
        return {
            "lease": lease.id,
            "agent": lease.agent,
            "host": lease.host,
            "session": lease.session,
            "pane": lease.pane,
            "revision": lease.revision,
            "instance": lease.instance,
        }

    def _answer_send(self, lease: Lease, work: Work, binding: dict[str, Any], word: str) -> None:
        """The host's word for a send. The binding must be the lease's WHOLE, instance included
        (a send is only ever for a proven process); a foreign one is dropped."""
        mine = self._binding(lease)
        if lease.instance is None or binding != mine:
            self._finish_send(lease, "dropped")
            return
        if word == "use_trust" and work.kind != "trust":
            lease.send = (
                None  # nothing was pressed and nothing is logged as a key: the dialog is up
            )
            self.works.pop(work.id, None)
            # the hint is NOT set from this refusal: only a read saying the dialog AND `blocked`
        elif work.kind == "trust" and word in TRUST_WORDS:
            self._finish_send(lease, word)
        elif word == "sent" and work.kind != "trust":
            self._finish_send(lease, "sent")
        elif word in ("refused", "bad_values"):
            self._finish_send(lease, word)
        elif word in ("binding_changed", "no_pane"):
            self._finish_send(lease, "refused")
            self._end(lease, "binding_changed")
        elif word == "not_agent":
            self._finish_send(lease, "refused")
            self._end(lease, "not_agent")
        else:
            self._finish_send(lease, "dropped")

    @_locked
    def change(self, lease_id: str, session: str, pane: str, revision: int, host: str) -> None:
        """The lane row says something else than the lease was bound to: the lease ends."""
        found = self.leases.get(lease_id)
        if found is not None and (
            found.session != session
            or found.pane != pane
            or found.revision != revision
            or found.host != host
        ):
            self._end(found, "binding_changed")

    # -- time
    # ---------------------------------------------------------------------------------------

    @_locked
    def sweep(self) -> None:
        """Time passes: every lease whose end has come ends, and a read older than its TTL is
        dropped whether
        queued or claimed (the next ask makes another). Called by every operation AND by the
        API's own timer,
        so nothing waits for somebody to call."""
        now = self.clock()
        session_alive, host_alive = self.session_alive, self.host_alive
        for lease in list(self.leases.values()):
            if now >= lease.expires:
                self._end(lease, "expired")
            elif now - lease.last_activity >= IDLE_S:
                self._end(lease, "idle")
            elif now - self.host_seen.get(lease.host, lease.opened) >= HOST_GONE_S:
                self._end(lease, "host_gone")
            elif host_alive is not None and not host_alive(lease.host):
                self._end(lease, "host_gone")  # the computer was disabled or its keys revoked
            elif session_alive is not None and not session_alive(lease.owner_session):
                self._end(lease, "signed_out")
            else:
                if lease.work is not None and now >= lease.work.deadline:
                    self.works.pop(lease.work.id, None)
                    lease.work = None
                if lease.send is not None and now >= lease.send.deadline:
                    self._finish_send(lease, "expired")  # past its 10 s: never run, never re-queued
        for old, (_reason, _session, _agent, when) in list(self.gone.items()):
            if now - when >= GONE_KEEP_S:
                del self.gone[old]

    @_locked
    def work_age_ms(self, work: Work) -> int:
        return max(0, int((self.clock() - work.created) * 1000))

    @_locked
    def lease_for_work(self, work_id: str) -> Lease | None:
        work = self.works.get(work_id)
        return None if work is None else self.leases.get(work.lease)

    def _end(self, lease: Lease, reason: str) -> None:
        if lease.ended is not None:
            return
        lease.ended = reason
        self.gone[lease.id] = (reason, lease.owner_session, lease.agent, self.clock())
        lease.snapshot = None  # dropped with the lease
        lease.input = False
        self._finish_send(lease, "cancelled")  # a send of a view that ends is never run
        if lease.work is not None:
            self.works.pop(lease.work.id, None)  # queued and claimed items are cancelled
            lease.work = None
        self.leases.pop(lease.id, None)
        self.ended.append(
            Ended(lease.id, lease.agent, lease.host, lease.owner, reason, lease.reads)
        )

    @_locked
    def pending_ended(self) -> list[Ended]:
        return list(self.ended)

    @_locked
    def done_ended(self, record: Ended) -> None:
        self.ended.remove(record)
