"""Human Intake operations inside a host-owned transaction. No route activates them."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.intake import Destination
from crewhub_loops.domain import (
    agent_access,
    intake_advice,
    intake_notices,
    intake_rules,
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

type Events = tuple[store.StoredEvent, ...]
type Visibility = Literal["ticket", "outcome"]


def _text(value: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Invalid Intake text")
    return value.strip()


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

    def _current(self, scope: Scope, *, own: bool = False, accepted: bool = False) -> Events:
        events = self._request(scope.request_id, own=own)
        if self._scope(scope.request_id, events) != scope:
            raise store.ConflictError("Stale Intake request, policy or prompt")
        terminal = views.decision(events)
        if terminal and not (accepted and terminal.kind == "accept"):
            raise store.ConflictError("This request already has a decision")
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

    def _review(self, scope: Scope, events: Events) -> Review:
        """Replay the contiguous assessment chain, using current grants at each step."""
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

    def add_file(self, row: AttachmentRow, sha256: str) -> None:
        """A loose file of this person for this project, once its bytes are there."""
        action = self.may_send_files()
        files_of.add(self.tx, self.project_id, self.actor.id, action, row, sha256)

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
        return number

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
        review = self._handoff(scope, self._current(scope, own=True, accepted=True))[1]
        self._limit("reply", REPLIES_A_DAY)
        revision = self._append(scope, "reply", body=_text(body))
        if review and review.pending:  # nobody can answer a proposal about the text before this
            proposer = review.pending.author.person_id
            intake_notices.proposal_ended(
                self.tx, self.project_id, scope.request_id, proposer, "correction_lapsed"
            )
        return self._attach(scope.request_id, revision, files, "intake.reply")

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
        Assessment(scope, classes).current(scope)
        self._not_their_own(events)
        return self._append(
            scope, "correct", clarification=True, classes=sorted(classes), reason=_text(reason)
        )

    def correct(self, scope: Scope, classes: frozenset[str], reason: str) -> int:
        self.require("intake.reclassify")
        events = self._current(scope)
        review = self._review(scope, events)
        if review.pending:
            raise InvalidDecisionError("A second reviewer is required")
        correction = Correction(
            review.assessment,
            classes,
            reviewer(self.tx, self.project_id, self.actor.id),
            _text(reason),
        )
        correction.removed(scope, self._policy(events))
        self._not_their_own(events)
        return self._append(scope, "correct", classes=sorted(classes), reason=correction.reason)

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
            except InvalidDecisionError:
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
            self._tell(scope, "accepted")
        return str(ticket["key"])

    def decline(self, scope: Scope, reason: str) -> int:
        self.require("intake.decline")
        # Declining puts nothing on the board, so it needs no classes and no second person
        review = self._handoff(scope, self._current(scope))[1]
        classes = sorted(review.assessment.classes) if review else []
        revision = self._append(scope, "decline", reason=_text(reason, 500), classes=classes)
        self._tell(scope, "declined")
        return revision

    def moderate(self, scope: Scope, reply_revision: int) -> int:
        self.require("intake.note")
        events = self._current(scope, accepted=True)
        terminal = views.decision(events)
        if (
            terminal is None
            or type(reply_revision) is not int
            or not terminal.revision < reply_revision <= scope.revision
            or events[reply_revision - 1].kind != "reply"
            or reply_revision in views.approved(events)
        ):
            raise InvalidDecisionError("No follow-up awaiting review")
        if self.actor.id == events[0].actor_id:
            raise InvalidDecisionError("Somebody else than the requester reviews a follow-up")
        return self._append(scope, "ask", audience="ticket", reply_revision=reply_revision)

    def ticket_followups(self, ticket_id: str) -> tuple[views.Message, ...]:
        """Only approved follow-ups to the original accepted ticket, for inbox readers."""
        if self.actor.restricted:
            raise ApiError("forbidden", "Triage access is required")
        self.require_inbox()
        source = self.tx.query_one(
            "SELECT r.request_id FROM tickets t JOIN p_intake_requests r"
            " ON r.project_id=t.project_id AND r.number=t.number"
            " WHERE t.id=? AND t.project_id=? AND t.parent_id IS NULL",
            (ticket_id, self.project_id),
        )
        if source is None:
            return ()
        history = self._request(source["request_id"])
        decision = views.decision(history)
        if (
            decision is None
            or decision.kind != "accept"
            or decision.payload.get("ticket_id") != ticket_id
        ):
            return ()
        return views.followups(self.tx, self.project_id, source["request_id"], history)

    def publish_policy(self, rules: dict[str, Rule], expected_revision: int) -> int:
        self.require("intake.policy_publish")
        if self.host is None:
            raise store.UnavailableError("No policy notification service")
        owner = self.host.owner(self.tx)
        agent_access.require_owner(self.tx, owner, owner)
        policy = _rules(self.project_id, expected_revision + 1, rules)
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

    def visibility(self) -> tuple[int, Visibility]:
        self.require("intake.requester_view")
        versions = self._events("@visibility")
        if not versions:
            return 0, "ticket"
        value = versions[-1].payload.get("visibility")
        if value not in ("ticket", "outcome"):
            raise store.UnavailableError("Invalid Intake visibility")
        return versions[-1].revision, value

    def set_visibility(self, visibility: Visibility, expected_revision: int) -> int:
        self.require("intake.requester_view")
        if visibility not in ("ticket", "outcome"):
            raise ValueError("Invalid requester visibility")
        return store.append(
            self.tx,
            self.project_id,
            "@visibility",
            expected_revision,
            "publish_policy",
            self.actor.id,
            {"visibility": visibility},
        )

    def _render(self, request_id: str, events: Events) -> views.Request:
        versions = self._events("@visibility")
        visible = not versions or versions[-1].payload.get("visibility") == "ticket"
        number = store.reserved_number(self.tx, self.project_id, request_id)
        if number is None:
            raise store.UnavailableError("Missing Intake reservation")
        project = require_active_project(self.tx, self.project_id)
        key = f"{project['key']}-{number}"
        return views.render(
            self.tx, self.project_id, request_id, events, key, ticket_visible=visible
        )

    def requester(self, request_id: str) -> views.Request:
        self.require("intake.read_own")
        return self._render(request_id, self._request(request_id, own=True))

    def own(self) -> tuple[views.Request, ...]:
        self.require("intake.read_own")
        return tuple(
            self._render(row[0], self._request(row[0], own=True))
            for row in self.tx.query(
                "SELECT stream_id FROM p_intake_history WHERE project_id=? AND kind='submit'"
                " AND actor_id=? ORDER BY created_at DESC,stream_id",
                (self.project_id, self.actor.id),
            )
        )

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
                self.require("intake.read_own") if own else self.require_inbox()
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
        needs_other = False
        pending = None
        waiting: tuple[int, ...] = ()
        state, review = self._handoff(scope, events)
        if terminal is not None:
            classes = _names(terminal.payload.get("classes", []))  # none when withdrawn
            visible = views.approved(events)
            waiting = tuple(
                e.revision
                for e in events
                if e.revision > terminal.revision
                and e.kind == "reply"
                and e.revision not in visible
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
            pending = review.pending.after if review.pending else None
        return views.Triage(
            self._render(request_id, events),
            scope,
            views.person(self.tx, events[0].actor_id),
            classes,
            refused,
            needs_sensitive,
            self.actor.id == events[0].actor_id,
            needs_other,
            pending,
            views.answer(self.tx, events),
            notes,
            waiting,
            state,
            intake_advice.evidence(events, scope),
        )

    def inbox(self) -> tuple[views.Triage, ...]:
        """The open requests, and the closed ones with a reply that nobody looked at yet. The
        others are left out by the query: they keep growing, and each has a whole discussion."""
        self.require_inbox()
        return tuple(
            self._triage(row[0])
            for row in self.tx.query(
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
                "   AND json_extract(seen.payload,'$.audience')='ticket'"
                "   AND json_extract(seen.payload,'$.reply_revision')=reply.revision)))"
                " ORDER BY r.number",
                (self.project_id, self.project_id),
            )
        )
