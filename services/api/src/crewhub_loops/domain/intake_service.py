"""Human Intake operations inside a host-owned transaction. No route activates them."""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.intake import Destination
from crewhub_loops.domain import (
    agent_access,
    intake_advice,
    intake_erase,
    intake_notices,
    intake_reopened,
    intake_rules,
    status_rules,
    tickets,
)
from crewhub_loops.domain import intake_files as files_of
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain import intake_views as views
from crewhub_loops.domain.intake_access import Session, absent, reviewer
from crewhub_loops.domain.intake_history import (
    Assessment,
    Correction,
    Guardrails,
    InvalidDecisionError,
    Reviewer,
    Rule,
    Scope,
    admit,
)
from crewhub_loops.domain.intake_rules import names as _names
from crewhub_loops.domain.intake_rules import saved as _rules
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.ids import new_ticket_id
from crewhub_loops.timeutil import iso_after, utcnow
from crewhub_loops.uploads.service import AttachmentRow

# What one person may send to one project within 24 hours
REQUESTS_A_DAY = 20
REPLIES_A_DAY = 100
TITLE_OF_REPLY = 80  # a reply has no title: the start of its first line
CANNOT_ASK = (
    "This person can send no requests here any more."
    " You can keep the reply with the ticket, or say no."
)
CLOSED = 20  # closed requests per page: each has a whole discussion

log = logging.getLogger(__name__)

type Events = tuple[store.StoredEvent, ...]
type Visibility = Literal["ticket", "outcome"]


def _text(value: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Invalid Intake text")
    return value.strip()


def _kinds(names: Iterable[str]) -> None:
    """What a person typed. Said in its own words: the names are theirs to repair."""
    if any(name != name.strip().lower() for name in names):
        raise ApiError(
            "validation_error",
            "Write each kind in lower case, without spaces around it",
            {"reason": "kind_name"},
        )


def _binding(scope: Scope) -> dict[str, object]:
    return {
        "request_revision": scope.revision,
        "policy_revision": scope.policy_revision,
        "prompt_revision": scope.prompt_revision,
    }


@dataclass(frozen=True)
class Review:
    assessment: Assessment
    pending: Correction | None = None


class Intake(Session):
    # This write showed somebody less than before, so it stands even when the record of changes
    # fails at its very end. Who may say so is a fixed list (`tests/test_before_save.py`)
    closed = False

    def _events(self, stream: str) -> Events:
        return store.history(self.tx, self.project_id, stream)

    def _request(self, request_id: str, *, own: bool = False) -> Events:
        events = self._events(request_id)
        if (
            not events
            or events[0].kind != "submit"
            or (own and events[0].actor_id != self.actor.id)
        ):
            raise ApiError("not_found", "Request not found")
        return events

    def _scope(self, request_id: str, events: Events) -> Scope:
        return Scope(
            self.project_id,
            request_id,
            events[-1].revision,
            len(self._events("@policy")),
            len(self._events("@prompt")),
        )

    def open_proposal(self, request_id: str) -> tuple[str, frozenset[str]] | None:
        """For erasing: who proposed other classes that a second person must still decide on, and
        who cannot be that person. None also when it cannot be read: that never stops an erase."""
        with self.tx.savepoint():  # its end fails when the database gave up the whole change
            try:
                events = self._request(request_id)
                if views.decision(events):
                    return None
                pending = self._review(self._scope(request_id, events), events).pending
            except Exception as exc:
                log.warning(
                    "intake: no proposal could be read at an erase (%s)", type(exc).__name__
                )
                return None
        if pending is None:
            return None
        return pending.author.person_id, intake_rules.first_persons(events)

    def _current(
        self, scope: Scope, *, own: bool = False, accepted: bool = False, erased: bool = False
    ) -> Events:
        """`erased`: also for an open request without its words. Otherwise it can only be closed."""
        events = self._request(scope.request_id, own=own)
        if self._scope(scope.request_id, events) != scope:
            raise store.ConflictError("Stale Intake request, policy or prompt")
        terminal = views.decision(events)
        if terminal and not (accepted and terminal.kind == "accept"):
            raise store.ConflictError("This request already has a decision")
        if events[0].erased and terminal is None and not erased:
            raise store.ConflictError("The text of this request was erased")
        try:  # what the list cannot show, nobody decides on
            self._render(scope.request_id, events) if own else self._triage(scope.request_id)
        except ApiError:
            raise
        except intake_notices.DAMAGED:
            raise InvalidDecisionError("This request cannot be read") from None
        return events

    def _policy(self, events: Events) -> Guardrails:
        """The rules as they count for this request; without one, those of today."""
        return intake_rules.for_request(self.tx, self.project_id, events)

    def _append(self, scope: Scope, kind: str, **fields: object) -> int:
        return store.append(
            self.tx,
            self.project_id,
            scope.request_id,
            scope.revision,
            kind,
            self.actor.id,
            {**_binding(scope), **fields},
        )

    def _previous_reviewer(self, who: str) -> Reviewer:
        try:
            return reviewer(self.tx, self.project_id, who)
        except ApiError as exc:
            if exc.code not in {"forbidden", "identity_frozen"}:
                raise
            # An invalid historical grant invalidates the decision only. Other
            # triagers must still be able to read and reassess this request.
            raise InvalidDecisionError("The previous reviewer is unavailable") from None

    def _held(self, events: Events, policy: Guardrails) -> frozenset[str]:
        """What a person's own classification may not drop alone: every class of this request
        that was not simply allowed all the time since it was named, and the doubt of a lead
        that gave no classes. Only a removal that two people confirmed, who both still have that
        right, takes one out, and only the classes the second one saw go."""
        held: set[str] = set()
        proposal: tuple[str, frozenset[str]] | None = None
        for i, event in enumerate(events):
            if event.kind == "escalate":
                held.add("unclassified")
            elif event.kind == "assess":
                held |= _names(event.payload.get("classes"))
            elif event.kind == "correct":
                proposal = (event.actor_id, _names(event.payload.get("classes")))
                held |= proposal[1]
            elif event.kind == "confirm_correction" and proposal is not None:
                try:
                    author = self._previous_reviewer(proposal[0])
                    confirmer = self._previous_reviewer(event.actor_id)
                    intake_rules.second_person(events[:i], event.actor_id)
                except InvalidDecisionError:
                    continue
                if author.triager and confirmer.sensitive:
                    held -= _names(event.payload.get("gone"))
            elif event.kind in ("sensitive_review", "retract"):
                proposal = None  # refused or taken back: nothing goes
        return frozenset(name for name in held if policy.rule(name) != "allow")

    def _review(self, scope: Scope, events: Events, *, closing: bool = False) -> Review:
        """Replay the contiguous assessment chain, using current grants at each step."""
        # Nobody can judge it any more, and an open proposal lapses
        if events[0].erased and not closing:
            raise InvalidDecisionError("The text of this request was erased")
        policy = self._policy(events)
        assessment = None
        pending = None
        start = next(
            (
                i
                for i in reversed(range(len(events)))
                if events[i].kind == "assess"
                or (events[i].kind == "correct" and events[i].payload.get("clarification") is True)
            ),
            len(events),
        )
        for event in events[start:]:
            before = replace(scope, revision=event.revision - 1)
            after = replace(scope, revision=event.revision)
            if any(
                type(event.payload.get(k)) is not int or event.payload[k] != v
                for k, v in _binding(before).items()
            ):
                raise InvalidDecisionError("The assessment is stale")
            if event.kind == "correct" and event.payload.get("clarification") is True:
                # A person names the classes. Alone, unless that drops something held: then a
                # separate sensitive reviewer confirms it, as for every other correction.
                named = _names(event.payload.get("classes"))
                held = self._held(events[: event.revision - 1], policy)
                if held <= named:
                    self._previous_reviewer(event.actor_id).require_triage()
                    assessment = Assessment(after, named)
                    assessment.current(after)
                    continue
                assessment = Assessment(before, held)
            if event.kind == "assess":
                # A fresh answer never drops silently what an earlier one found
                kept = self._held(events[: event.revision - 1], policy) - {"unclassified"}
                assessment = Assessment(after, _names(event.payload.get("classes")) | kept)
            elif (
                event.kind == "ask"
                and event.payload.get("audience") == "internal"
                and assessment is not None
            ):
                # A private note advances the request revision without changing
                # evidence or replacing a pending reviewer's original proposal.
                assessment = replace(assessment, scope=after)
            elif event.kind == "correct" and assessment is not None and pending is None:
                correction = Correction(
                    assessment,
                    _names(event.payload.get("classes")),
                    self._previous_reviewer(event.actor_id),
                    str(event.payload["reason"]),
                )
                if correction.removed(before, policy):
                    pending = correction
                else:
                    assessment = correction.resolve(before, policy)
            elif event.kind == "confirm_correction" and pending is not None:
                accepted = pending.resolve(
                    pending.before.scope,
                    policy,
                    confirmer=self._previous_reviewer(event.actor_id),
                )
                assessment = replace(accepted, scope=after)
                pending = None
            elif event.kind in ("sensitive_review", "retract") and pending is not None:
                # Said no to, or taken back: the classes stay what they were before it
                assessment = replace(pending.before, scope=after)
                pending = None
            else:
                raise InvalidDecisionError("A new assessment is required")
        if assessment is None:
            raise InvalidDecisionError("A current assessment is required")
        return Review(assessment, pending)

    def _limit(self, kind: Literal["submit", "reply"], most: int) -> None:
        """What one person sends to one project in a day. Counted in the write itself."""
        sent = self.tx.query_one(
            "SELECT count(*) AS n FROM p_intake_history WHERE project_id=? AND actor_id=?"
            " AND kind=? AND created_at>?",
            (self.project_id, self.actor.id, kind, iso_after(-86_400)),
        )
        if sent is None or sent["n"] >= most:
            raise ApiError("rate_limited", "You sent many messages today. Try again tomorrow.")

    def may_send_files(self) -> str:
        """The right by which this person sends messages here. Asked before a byte is kept."""
        for action in files_of.SEND:
            if action == "intake.note" and self.actor.restricted:
                continue
            try:
                self.require(action)
            except ApiError as exc:
                if exc.code != "forbidden":
                    raise
                continue
            return action
        raise ApiError("forbidden", "This Intake action is unavailable")

    def add_file(self, row: AttachmentRow) -> None:
        """A loose file of this person for this project, once its bytes are there."""
        action = self.may_send_files()
        files_of.add(self.tx, self.project_id, self.actor.id, action, row)

    def _attach(self, request_id: str, revision: int, files: Sequence[str], action: str) -> int:
        """The caller's loose files join the message this transaction has just written."""
        files_of.join(self.tx, self.project_id, request_id, revision, files, self.actor.id, action)
        return revision

    def submit(self, request_id: str, title: str, body: str, files: Sequence[str] = ()) -> int:
        self.require("intake.submit")
        self._limit("submit", REQUESTS_A_DAY)
        number = store.submit(
            self.tx,
            self.project_id,
            request_id,
            self.actor.id,
            {"title": _text(title, 200), "body": _text(body)},
        )
        self._attach(request_id, 1, files, "intake.submit")
        intake_notices.submitted(self.tx, self.project_id, request_id, self.actor.id)
        self._wake_lead(request_id)
        return number

    def _wake_lead(self, request_id: str) -> None:
        """The requester wrote: the lead hears it, when it takes part and may still give advice."""
        events = self._events(request_id)
        state = intake_advice.state(events, utcnow(), self._scope(request_id, events))
        if state == "waiting" and self._lead_takes_part():
            intake_notices.wake_lead(self.tx, self.project_id)

    def _tell(self, scope: Scope, what: intake_notices.What) -> None:
        intake_notices.answered(self.tx, self.project_id, scope.request_id, what, self.actor.id)

    def reply_to(
        self, request_id: str, expected_revision: int, body: str, files: Sequence[str] = ()
    ) -> int:
        """Bind a public revision without asking the requester for private policy state."""
        self.require("intake.reply")
        scope = self._scope(request_id, self._request(request_id, own=True))
        if type(expected_revision) is not int or expected_revision != scope.revision:
            raise store.ConflictError("Stale Intake request")
        return self.reply(scope, body, files)

    def reply(self, scope: Scope, body: str, files: Sequence[str] = ()) -> int:
        self.require("intake.reply")
        events = self._current(scope, own=True, accepted=True)
        review = self._handoff(scope, events)[1]
        self._limit("reply", REPLIES_A_DAY)
        revision = self._append(scope, "reply", body=_text(body))
        told = {self.actor.id}
        if review and review.pending:  # nobody can answer a proposal about the text before this
            proposer = review.pending.author.person_id
            intake_notices.proposal_ended(
                self.tx, self.project_id, scope.request_id, proposer, "correction_lapsed"
            )
            told.add(proposer)
        if not views.answered(events):  # a second message before anybody looked is the same news
            what: intake_notices.What = "followup" if views.decision(events) else "answered"
            intake_notices.wrote(self.tx, self.project_id, scope.request_id, what, told)
        self._wake_lead(scope.request_id)
        return self._attach(scope.request_id, revision, files, "intake.reply")

    def withdraw(self, request_id: str) -> int:
        """Whoever asked takes their request back, while nobody accepted or declined it. Not bound
        to the version they last saw: a question that came in between does not stop them. Closed
        like a decline: nothing is deleted, and an open proposal ends with it."""
        self.require("intake.reply")
        events = self._request(request_id, own=True)
        if views.decision(events):
            raise store.ConflictError("This request already has a decision")
        scope = self._scope(request_id, events)
        review = self._handoff(scope, events)[1]
        revision = self._append(scope, "withdraw")
        intake_notices.withdrawn(
            self.tx,
            self.project_id,
            request_id,
            self.actor.id,
            proposal=bool(review and review.pending),
        )
        return revision

    def ask(
        self, scope: Scope, body: str, files: Sequence[str] = (), *, internal: bool = False
    ) -> int:
        self.require("intake.note")
        self._current(scope)
        revision = self._append(
            scope, "ask", audience="internal" if internal else "requester", body=_text(body)
        )
        self._attach(scope.request_id, revision, files, "intake.note")
        if not internal:
            self._tell(scope, "question")
        return revision

    def _handoff(self, scope: Scope, events: Events) -> tuple[intake_advice.State, Review | None]:
        state = intake_advice.state(events, utcnow(), scope)
        if state != "review":
            return state, None
        try:
            return state, self._review(scope, events)
        except InvalidDecisionError:
            # Lost reviewer rights invalidate the whole decision. A fresh human
            # clarification still requires a separate sensitive reviewer.
            return "clarify", None

    def _closing(self, scope: Scope, events: Events) -> Review | None:
        """The classes that an erased request had: they stay, also in the decision."""
        try:
            return self._review(scope, events, closing=True)
        except InvalidDecisionError:
            return None

    def _not_their_own(self, events: Events) -> None:
        """The account that asked never says what kind of request it is, admin and owner included:
        the lead or another triager does."""
        if self.actor.id == events[0].actor_id:
            raise InvalidDecisionError("Somebody else than the requester names the classes")

    def clarify(self, scope: Scope, classes: frozenset[str], reason: str) -> int:
        self.require("intake.reclassify")
        events = self._current(scope)
        if self._handoff(scope, events)[0] == "review":
            raise InvalidDecisionError("Correct the current classes instead")
        _kinds(classes)
        Assessment(scope, classes).current(scope)
        self._not_their_own(events)
        revision = self._append(
            scope, "correct", clarification=True, classes=sorted(classes), reason=_text(reason)
        )
        self._tell_who_decides(scope)
        return revision

    def _tell_who_decides(self, scope: Scope, before: Assessment | None = None) -> None:
        """After classes were named (or changed, from `before`): does somebody else have to look?"""
        events = self._request(scope.request_id)
        review = self._review(self._scope(scope.request_id, events), events)
        policy = self._policy(events)

        def needs(assessment: Assessment | None) -> set[str]:
            names = assessment.classes if assessment else frozenset()
            return {c for c in names if policy.rule(c) == "needs_human"}

        # Not again for a class that waited for them already
        if review.pending or needs(review.assessment) - needs(before):
            intake_notices.decision_waits(
                self.tx,
                self.project_id,
                scope.request_id,
                self.actor.id,
                events[0].actor_id,
                intake_rules.first_persons(events),
                proposal=review.pending is not None,
            )

    def correct(self, scope: Scope, classes: frozenset[str], reason: str) -> int:
        self.require("intake.reclassify")
        events = self._current(scope)
        review = self._review(scope, events)
        if review.pending:
            raise InvalidDecisionError("A second reviewer is required")
        _kinds(classes)
        correction = Correction(
            review.assessment,
            classes,
            reviewer(self.tx, self.project_id, self.actor.id),
            _text(reason),
        )
        correction.removed(scope, self._policy(events))
        self._not_their_own(events)
        revision = self._append(scope, "correct", classes=sorted(classes), reason=correction.reason)
        self._tell_who_decides(scope, review.assessment)
        return revision

    def review_correction(self, request_id: str) -> views.PendingCorrection:
        """The second person reads the one request they decide on, while the proposal is open.
        They have no inbox."""
        events, scope, change = self._proposal(request_id)
        request = self._render(request_id, events)
        return views.PendingCorrection(
            scope,
            request.view.key,
            request.view.title,
            request.body,
            request.files,
            # Numbered here: a gap would tell how many notes there are
            tuple(replace(m, revision=i) for i, m in enumerate(request.messages, 1)),
            any(e.kind == "ask" and e.payload.get("audience") == "internal" for e in events),
            change.before.classes,
            change.after,
            change.reason,
            views.person(self.tx, change.author.person_id),
        )

    def _proposal(self, request_id: str) -> tuple[Events, Scope, Correction]:
        """The open proposal of somebody else, for a person who holds the role now. Their own one,
        none, a decided one: the answer of a request that does not exist."""
        self.require("intake.sensitive_review")
        try:
            return self._pending_for_me(request_id)
        except (ApiError, InvalidDecisionError):
            raise absent() from None

    def _answer(self, scope: Scope) -> tuple[Events, Correction]:
        """The proposal this person read. After any change they read it again first."""
        events, current, change = self._proposal(scope.request_id)
        if current != scope:
            raise store.ConflictError("Stale Intake proposal")
        return events, change

    def class_rules(self) -> dict[str, Rule]:
        """The kinds this project knows, for who names them. Any other kind needs a person."""
        self.require("intake.reclassify")
        return dict(self._policy(()).rules)

    def review_targets(self) -> list[str]:
        """Only current proposals addressed to a different sensitive reviewer."""
        self.require("intake.sensitive_review")
        result = []
        for row in self.tx.query(
            "SELECT r.request_id FROM p_intake_requests r WHERE r.project_id=?"  # noqa: S608
            " AND EXISTS (SELECT 1 FROM p_intake_history h WHERE h.project_id=r.project_id"
            " AND h.stream_id=r.request_id AND h.kind='correct')"
            " AND NOT EXISTS (SELECT 1 FROM p_intake_history h WHERE h.project_id=r.project_id"
            f" AND h.stream_id=r.request_id AND h.kind IN {store.ENDINGS_SQL}) ORDER BY r.number",
            (self.project_id,),
        ):
            try:
                self._pending_for_me(row[0])
            except (
                intake_notices.DAMAGED
            ):  # no proposal for this person, or one that cannot be read
                continue
            result.append(str(row[0]))
        return result

    def _pending_for_me(self, request_id: str) -> tuple[Events, Scope, Correction]:
        events = self._request(request_id)
        scope = self._scope(request_id, events)
        if views.decision(events):
            raise InvalidDecisionError("No correction needs confirmation")
        change = self._review(scope, events).pending
        if change is None or self.actor.id in intake_rules.first_persons(events):
            raise InvalidDecisionError("No correction needs this reviewer's confirmation")
        return events, scope, change

    def confirm_correction(self, scope: Scope) -> int:
        events, change = self._answer(scope)
        change.resolve(
            change.before.scope,
            self._policy(events),
            confirmer=reviewer(self.tx, self.project_id, self.actor.id),
        )
        # What this person saw go. Nothing else leaves the request with this confirmation
        gone = sorted(change.before.classes - change.after)
        revision = self._append(scope, "confirm_correction", gone=gone)
        proposer = change.author.person_id
        intake_notices.proposal_ended(
            self.tx, self.project_id, scope.request_id, proposer, "correction_confirmed"
        )
        return revision

    def refuse_correction(self, scope: Scope, reason: str) -> int:
        """The second person says no. The proposal is closed and the classes stay as they were."""
        _, change = self._answer(scope)
        revision = self._append(
            scope, "sensitive_review", reason=_text(reason), refused=sorted(change.after)
        )
        proposer = change.author.person_id
        intake_notices.proposal_ended(
            self.tx, self.project_id, scope.request_id, proposer, "correction_refused"
        )
        return revision

    def retract_correction(self, scope: Scope) -> int:
        """The proposer takes their own open proposal back. The classes are what they were before
        it, and `_held` keeps holding what it held, the proposal's own classes included."""
        self.require("intake.reclassify")
        change = self._review(scope, self._current(scope)).pending
        if change is None or change.author.person_id != self.actor.id:
            raise InvalidDecisionError("No open proposal of this person")
        revision = self._append(scope, "retract")
        intake_notices.proposal_gone(
            self.tx, self.project_id, scope.request_id, self.actor.id, self._asked_by(scope)
        )
        return revision

    def _asked_by(self, scope: Scope) -> str:
        return self._request(scope.request_id)[0].actor_id

    def _decide(self, scope: Scope, events: Events) -> Assessment:
        review = self._review(scope, events)
        if review.pending:
            raise InvalidDecisionError("A second reviewer is required")
        review.assessment.current(scope)
        return review.assessment

    def accept(self, scope: Scope, destination: Destination) -> str:
        self.require("intake.admit", destination=destination)
        events = self._current(scope)
        assessment = self._decide(scope, events)
        policy = self._policy(events)
        if any(policy.rule(c) == "needs_human" for c in assessment.classes):
            self.require("intake.sensitive_review")
            intake_rules.second_person(events, self.actor.id)
        admit(
            scope,
            policy,
            assessment,
            reviewer(self.tx, self.project_id, self.actor.id),
            destination,
        )
        project = require_active_project(self.tx, self.project_id)
        source = events[0].payload
        body = str(source["body"])
        with self.tx.savepoint():
            self._append(
                scope,
                "accept",
                destination=destination,
                classes=sorted(assessment.classes),
                ticket_id=new_ticket_id(),
            )
            ticket = tickets.create_ticket_in_tx(
                self.tx,
                actor_id=self.actor.id,
                project=project["slug"],
                title=str(source["title"]),
                body=tickets.plain_doc(body),
                body_text=body,
                status=destination,
                creation_road="intake.admit",
                intake_request=scope.request_id,
            )
            status_rules.require_accept(self.tx, self.actor.id, ticket)
            self._tell(scope, "accepted")
        return str(ticket["key"])

    def decline(self, scope: Scope, reason: str) -> int:
        self.require("intake.decline")
        # Declining puts nothing on the board, so it needs no classes and no second person
        events = self._current(scope, erased=True)
        erased = events[0].erased
        review = self._closing(scope, events) if erased else self._handoff(scope, events)[1]
        classes = sorted(review.assessment.classes) if review else []
        revision = self._append(scope, "decline", reason=_text(reason, 500), classes=classes)
        self._tell(scope, "declined")
        return revision

    def _followup(self, scope: Scope, reply_revision: int) -> Events:
        """A reply after the acceptance that nobody chose anything for yet. Each gets one choice."""
        self.require("intake.note")
        events = self._current(scope, accepted=True)
        terminal = views.decision(events)
        if (
            terminal is None
            or type(reply_revision) is not int
            or not terminal.revision < reply_revision <= scope.revision
            or events[reply_revision - 1].kind != "reply"
            or reply_revision in views.looks(events)
        ):
            raise InvalidDecisionError("No follow-up awaiting review")
        if self.actor.id == events[0].actor_id:
            raise InvalidDecisionError("Somebody else than the requester reviews a follow-up")
        return events

    def moderate(self, scope: Scope, reply_revision: int) -> int:
        """The reply goes with the ticket. The requester hears every choice."""
        self._followup(scope, reply_revision)
        revision = self._append(scope, "ask", audience="ticket", reply_revision=reply_revision)
        self._tell(scope, "reply_kept")
        return revision

    def request_from_reply(self, scope: Scope, reply_revision: int, new_id: str) -> int:
        """The reply asks for something else: a request of its own, IN THE NAME OF ITS REQUESTER.
        Only this road writes in the name of somebody who did not click. It takes the text of the
        reply as it stands and nothing of what was decided; both requests say who clicked."""
        events = self._followup(scope, reply_revision)
        asker, body = events[0].actor_id, str(events[reply_revision - 1].payload["body"])
        if self.host is None or not (
            intake_notices.may_ask(self.tx, asker, self.project_id)
            and self.host.permits(self.tx, self.actor, self.project_id, "intake.submit")
        ):
            raise ApiError("forbidden", CANNOT_ASK, {"reason": "cannot_ask"})
        title = next((line.strip() for line in body.splitlines() if line.strip()), "")
        if not title:  # erased
            raise InvalidDecisionError("The reply has no text any more")
        source = {
            "request_id": scope.request_id,
            "revision": reply_revision,
            "by": self.actor.id,
        }
        with self.tx.savepoint():
            store.submit(
                self.tx,
                self.project_id,
                new_id,
                asker,
                {"title": title[:TITLE_OF_REPLY].rstrip(), "body": body, "from": source},
            )
            revision = self._append(
                scope,
                "ask",
                audience="new_request",
                reply_revision=reply_revision,
                request_id=new_id,
            )
            intake_notices.submitted(self.tx, self.project_id, new_id, asker, self.actor.id)
            self._wake_lead(new_id)
            self._tell(scope, "reply_new")
        return revision

    def refuse_followup(self, scope: Scope, reply_revision: int, reason: str) -> int:
        """No to the reply, with a reason that the requester reads. The acceptance stands."""
        self._followup(scope, reply_revision)
        revision = self._append(
            scope,
            "ask",
            audience="refused_reply",
            reply_revision=reply_revision,
            body=_text(reason, 500),
        )
        self._tell(scope, "reply_refused")
        return revision

    def publish_policy(self, rules: dict[str, Rule], expected_revision: int) -> int:
        self.require("intake.policy_publish")
        if self.host is None:
            raise store.UnavailableError("No policy notification service")
        owner = self.host.owner(self.tx)
        agent_access.require_owner(self.tx, owner, owner)
        _kinds(rules)
        policy = _rules(self.project_id, expected_revision + 1, rules)
        try:
            looser = intake_rules.looser(self._policy(()), policy)
        except InvalidDecisionError:  # what these rules replace cannot be read
            looser = ()
        with self.tx.savepoint():
            revision = store.append(
                self.tx,
                self.project_id,
                "@policy",
                expected_revision,
                "publish_policy",
                self.actor.id,
                {"rules": dict(policy.rules), "owner_id": owner},
            )
            self.host.notify(self.tx, owner, self.project_id, revision)
            if looser:
                intake_notices.looser(
                    self.tx, self.project_id, owner, self.actor.id, looser, self._count_held()
                )
        return revision

    def policy_history(self) -> tuple[views.Policy, ...]:
        self.require("intake.policy_publish")
        return tuple(
            views.Policy(
                e.revision,
                dict(_rules(self.project_id, e.revision, e.payload["rules"]).rules),
                views.person(self.tx, e.actor_id),
                e.created_at,
            )
            for e in self._events("@policy")
        )

    def visibility(self) -> views.Visible:
        self.require("intake.requester_view")
        now = intake_reopened.choice(self.tx, self.project_id)
        versions = self._events("@visibility")
        accepted = len(intake_reopened.accepted(self.tx, self.project_id)) if now.open else 0
        return views.Visible(
            versions[-1].revision if versions else 0,
            now.visibility,
            str(intake_reopened.closed(self.tx, self.project_id)),
            views.Choose(
                accepted, intake_reopened.written_since(self.tx, self.project_id, now.since)
            )
            if accepted
            else None,
        )

    def set_visibility(
        self, visibility: Visibility, expected_revision: int, opened: str = ""
    ) -> int:
        """`opened`: where the reader saw it stand. Closed since then: the whole ticket is not shown
        on what they read before. Showing less never waits for that."""
        self.require("intake.requester_view")
        if visibility not in ("ticket", "outcome"):
            raise ValueError("Invalid requester visibility")
        now = intake_reopened.closed(self.tx, self.project_id)
        if visibility == "ticket" and opened != str(now):
            raise store.ConflictError("Intake was closed here since this was read")
        stricter = visibility == "outcome" and self.shows_ticket()
        revision = store.append(
            self.tx,
            self.project_id,
            "@visibility",
            expected_revision,
            "publish_policy",
            self.actor.id,
            {"visibility": visibility, "after": now.kept()},
        )
        self.closed = stricter
        return revision

    def shows_ticket(self) -> bool:
        """Whether a requester reads the ticket now."""
        return intake_reopened.shows_ticket(self.tx, self.project_id)

    def _render(self, request_id: str, events: Events, *, team: bool = False) -> views.Request:
        visible = self.shows_ticket()
        number = store.reserved_number(self.tx, self.project_id, request_id)
        if number is None:
            raise store.UnavailableError("Missing Intake reservation")
        project = require_active_project(self.tx, self.project_id)
        key = f"{project['key']}-{number}"
        return views.render(
            self.tx,
            self.project_id,
            request_id,
            events,
            key,
            ticket_visible=visible,
            reader_id=self.actor.id,
            team=team,
        )

    def requester(self, request_id: str) -> views.Request:
        self.require("intake.read_own")
        return self._render(request_id, self._request(request_id, own=True))

    def own_page(self) -> views.Own:
        """The caller's own requests, and the numbers of those that cannot be shown now."""
        self.require("intake.read_own")
        found, unreadable = [], []
        for row in self.tx.query(
            "SELECT stream_id FROM p_intake_history WHERE project_id=? AND kind='submit'"
            " AND actor_id=? ORDER BY created_at DESC,stream_id",
            (self.project_id, self.actor.id),
        ):
            try:
                found.append(self._render(row[0], self._request(row[0], own=True)))
            except intake_notices.DAMAGED:
                log.warning("intake: a request cannot be read, project=%s", self.project_id)
                unreadable.append(store.key_of(self.tx, self.project_id, row[0]))
        return views.Own(tuple(found), tuple(unreadable))

    def own(self) -> tuple[views.Request, ...]:
        return self.own_page().requests

    def file(self, request_id: str, file_id: str) -> AttachmentRow | None:
        """Where a file is, for a person who may read it: it stands in what the request shows
        them now, as its requester or as a triager. None: a file of a comment on the accepted
        ticket, which is stored as every other attachment. Any other id is "not found"."""
        refused: Exception | None = None
        shown: set[str] = set()
        readable = False
        for own in (True, False):
            try:
                # Switched off here, a triager still reads: then the first road is closed
                self.require("intake.read_own") if own else self.require_page()
            except (ApiError, store.UnavailableError) as exc:
                if isinstance(exc, ApiError) and exc.code != "forbidden":
                    raise
                refused = exc
                continue
            readable = True
            try:
                if own:
                    request = self._render(request_id, self._request(request_id, own=True))
                    shown |= views.file_ids(request)
                else:
                    item = self._triage(request_id)
                    shown |= views.file_ids(item.request, item)
            except ApiError as exc:
                if exc.code != "not_found":
                    raise
        try:
            # The second person: the files of the one request they decide on, and only while they do
            self.require("intake.sensitive_review")
        except (ApiError, store.UnavailableError):
            pass
        else:
            readable = True
            try:
                events = self._pending_for_me(request_id)[0]
                shown |= views.file_ids(self._render(request_id, events))
            except (ApiError, InvalidDecisionError):
                pass
        if not readable and refused is not None:
            raise refused
        if file_id not in shown:
            raise absent()
        return files_of.stored(self.tx, self.project_id, file_id)

    def triage(self, request_id: str) -> views.Triage:
        self.require_inbox()
        return self._triage(request_id)

    def _triage(self, request_id: str) -> views.Triage:
        events = self._request(request_id)
        scope = self._scope(request_id, events)
        terminal = views.decision(events)
        notes = tuple(
            views.message(self.tx, self.project_id, request_id, e)
            for e in events
            if e.kind == "ask" and e.payload.get("audience") == "internal"
        )
        classes: frozenset[str] = frozenset()
        refused: tuple[str, ...] = ()
        needs_sensitive: tuple[str, ...] = ()
        needs_other = nobody = False
        pending = proposal = None
        waiting: tuple[int, ...] = ()
        state, review = self._handoff(scope, events)
        if terminal is not None:
            classes = _names(terminal.payload.get("classes", []))  # none when withdrawn
            looked = views.looks(events)
            waiting = tuple(
                e.revision
                for e in events
                if e.revision > terminal.revision and e.kind == "reply" and e.revision not in looked
            )
        elif review is not None:
            classes = review.assessment.classes
            policy = self._policy(events)
            refused = tuple(sorted(c for c in classes if policy.rule(c) == "refuse"))
            # What `accept` will ask of this reader
            person = tuple(sorted(c for c in classes if policy.rule(c) == "needs_human"))
            needs_other = bool(person) and self.actor.id in intake_rules.first_persons(events)
            if needs_other or not reviewer(self.tx, self.project_id, self.actor.id).sensitive:
                needs_sensitive = person
            to_drop = bool(review.pending or refused)
            nobody = (to_drop or bool(person)) and not self._left(events, to_accept=not to_drop)
            if change := review.pending:
                pending = change.after
                proposal = views.Proposal(
                    change.after,
                    change.reason,
                    views.person(self.tx, change.author.person_id),
                    change.author.person_id == self.actor.id,
                )
        request = self._render(request_id, events, team=True)
        erase = intake_erase.here(self, request_id, scope.revision)
        if erase:
            gone = intake_erase.for_eraser(self.tx, self.project_id, request_id, request.gone)
            request = replace(request, gone=gone)
        return views.Triage(
            request,
            scope,
            views.person(self.tx, events[0].actor_id),
            classes,
            refused,
            needs_sensitive,
            self.actor.id == events[0].actor_id,
            needs_other,
            intake_rules.kept(self.tx, self.project_id, events) if terminal is None else {},
            nobody,
            terminal is None and not self._left(events, to_accept=True, but=self.actor.id),
            views.Acceptance(
                views.person(self.tx, terminal.actor_id),
                terminal.created_at,
                terminal.actor_id == events[0].actor_id,
            )
            if terminal is not None and terminal.kind == "accept"
            else None,
            pending,
            proposal,
            views.answer(self.tx, events),
            notes,
            waiting,
            "no_lead" if state == "unanswered" and not self._lead_takes_part() else state,
            views.answered(events),
            intake_advice.evidence(events, scope),
            erase,
        )

    def waiting_for_me(self) -> int:
        """How many requests this person can do something with now. Not those that wait for
        the requester's answer or for somebody else's yes, nor their own."""
        found: set[str] = set()
        try:
            found.update(self.review_targets())
        except ApiError as exc:
            if exc.code not in {"forbidden", "conflict"}:
                raise
        try:
            requests = [] if self.require_inbox() else self._open()
        except ApiError as exc:
            if exc.code not in {"forbidden", "conflict"}:
                raise
            requests = []
        found.update(request for request in requests if self._waits(request))
        return len(found)

    @cached_property
    def _reviewers(self) -> tuple[frozenset[str], frozenset[str]]:
        """Every sensitive reviewer here, and those who are a triager too. Once for a whole list."""
        reviewers = intake_notices.holders(self.tx, self.project_id, "sensitive_reviewer")
        triagers = intake_notices.holders(self.tx, self.project_id, "triager") if reviewers else ()
        return frozenset(reviewers), frozenset(reviewers) & frozenset(triagers)

    def _left(self, events: Events, *, to_accept: bool, but: str = "") -> bool:
        """Somebody here may still be the second person of this request."""
        here = self._reviewers[1 if to_accept else 0]
        return bool(here - intake_rules.first_persons(events) - {but})

    def held(self) -> int:
        """How many open requests have a class that asks for a person, whatever is published now."""
        self.require("intake.policy_publish")
        return self._count_held()

    def _count_held(self) -> int:
        found = 0
        for request in self._open():
            try:
                events = self._request(request)
                if views.decision(events) is None:
                    found += bool(self._held(events, self._policy(events)))
            except intake_notices.DAMAGED:
                continue
        return found

    def classified(self) -> int:
        """How many open requests lose something when guardrails or instructions are published:
        their classes, or a change that waits for a second person. Only the number."""
        self.require("intake.policy_publish")
        found = 0
        for request in self._open():
            try:
                item = self._triage(request)
            except intake_notices.DAMAGED:
                continue  # nothing of it stands
            found += item.lead_state == "review" and bool(item.classes)
        return found

    def _lead_takes_part(self) -> bool:
        return self.host is not None and self.host.lead_takes_part(self.tx, self.project_id)

    def _waits(self, request_id: str) -> bool:
        """One that cannot be read waits for a person: it is never counted as nothing, and it takes
        neither the other requests nor the project from the list."""
        try:
            item = self._triage(request_id)
        except intake_notices.DAMAGED:
            log.warning("intake: a request cannot be read, project=%s", self.project_id)
            return True
        if item.own or item.pending is not None:
            return False
        return bool(item.waiting_moderation) or item.lead_state not in ("asked", "closed")

    def page(self, *, closed: bool = False, before: str | None = None) -> views.Page:
        """What a triager reads, and a project admin to erase: the open requests, or a page of those
        that ended, newest first, `before` that one. One that cannot be read is named by its
        number, and hides no other."""
        only_erase = self.require_page()
        requests = self._closed(before) if closed else self._open()
        items, unreadable, damaged = [], [], []
        for request in requests:
            try:
                item = self._triage(request)
                items.append(views.to_erase(item) if only_erase else item)
            except intake_notices.DAMAGED:
                log.warning("intake: a request cannot be read, project=%s", self.project_id)
                key = store.key_of(self.tx, self.project_id, request)
                unreadable.append(key)
                if found := intake_erase.damaged(self, request, key):
                    damaged.append(found)
        more = requests[-1] if closed and len(requests) == CLOSED else None
        return views.Page(tuple(items), tuple(unreadable), tuple(damaged), more)

    def inbox(self) -> tuple[views.Triage, ...]:
        return self.page().requests

    def _closed(self, before: str | None) -> list[str]:
        rows = self.tx.query(
            "SELECT r.request_id FROM p_intake_requests r WHERE r.project_id=?"  # noqa: S608
            " AND EXISTS (SELECT 1 FROM p_intake_history h WHERE h.project_id=r.project_id"
            f" AND h.stream_id=r.request_id AND h.kind IN {store.ENDINGS_SQL})"
            " AND (? IS NULL OR r.number < (SELECT o.number FROM p_intake_requests o"
            " WHERE o.project_id=r.project_id AND o.request_id=?))"
            " ORDER BY r.number DESC LIMIT ?",
            (self.project_id, before, before, CLOSED),
        )
        return [str(row[0]) for row in rows]

    def _open(self) -> list[str]:
        """The open requests, and the closed ones with a reply that nobody looked at yet. The
        others are left out by the query: they keep growing, and each has a whole discussion."""
        rows = self.tx.query(
            "SELECT r.request_id FROM p_intake_requests r"  # noqa: S608
            " LEFT JOIN (SELECT stream_id, min(revision) AS revision FROM p_intake_history"
            f"  WHERE project_id=? AND kind IN {store.ENDINGS_SQL} GROUP BY stream_id) closed"
            "  ON closed.stream_id=r.request_id"
            " WHERE r.project_id=? AND (closed.revision IS NULL OR EXISTS ("
            "  SELECT 1 FROM p_intake_history reply WHERE reply.project_id=r.project_id"
            "  AND reply.stream_id=r.request_id AND reply.revision>closed.revision"
            "  AND reply.kind='reply' AND NOT EXISTS ("
            "   SELECT 1 FROM p_intake_history seen WHERE seen.project_id=reply.project_id"
            "   AND seen.stream_id=reply.stream_id AND seen.kind='ask'"
            f"   AND json_extract(seen.payload,'$.audience') IN {views.LOOKS_SQL}"
            "   AND json_extract(seen.payload,'$.reply_revision')=reply.revision)))"
            " ORDER BY r.number",
            (self.project_id, self.project_id),
        )
        return [str(row[0]) for row in rows]
