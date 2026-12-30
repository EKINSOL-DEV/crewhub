"""Where the designated lead fetches one brief and leaves one answer.

It keeps the invitation (`LeadRuns`) under a random name that only the current holder
knows. A preview of edited instructions goes over the same desk: a made-up example, no
request, and its answer is shown to the admin and stored nowhere. Nothing here starts a
model or a timer; a brief waits until the lead's own command asks for it.
"""

import secrets
import threading
from dataclasses import dataclass, field
from typing import Final

from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.plugin_intake_runs import Invitation, LeadRuns, _agent

PREVIEW_SECONDS: Final = 60.0


@dataclass(frozen=True, slots=True)
class Work:
    run_id: str
    brief: advice.Brief = field(repr=False)


@dataclass(slots=True, eq=False)
class _Preview:
    lead: str
    brief: advice.Brief = field(repr=False)
    done: threading.Event = field(default_factory=threading.Event)
    run_id: str | None = None
    answer: advice.Advice | None = None


class LeadDesk:
    def __init__(self, runs: LeadRuns, *, preview_seconds: float = PREVIEW_SECONDS) -> None:
        self._runs = runs
        self._seconds = preview_seconds
        self._lock = threading.Lock()
        self._held: dict[str, tuple[str, str, Invitation]] = {}  # run: lead, project
        self._previews: dict[str, _Preview] = {}

    def forget_lapsed(self) -> None:
        """The text of a request is not kept longer than its run. Every call to Intake comes
        here (`intake_package.current_host`), so nothing waits for the lead to ask again."""
        with self._lock:
            held = list(self._held.items())
        if not held:
            return
        gone = []
        for run_id, (*_, invitation) in held:
            try:
                if self._runs.holds(invitation):
                    continue
            except store.UnavailableError:
                pass  # the service has stopped, and its runs with it
            gone.append(run_id)
        with self._lock:
            for run_id in gone:
                self._held.pop(run_id, None)

    def advise(self, lead: str, brief: advice.Brief) -> advice.Advice:
        """`intake_lead.Preview`: wait for the lead's command to answer one example."""
        self.forget_lapsed()
        job = _Preview(lead, brief)
        with self._lock:
            if self._previews.setdefault(lead, job) is not job:
                raise store.UnavailableError("The lead already has a preview")
        try:
            if not job.done.wait(self._seconds) or job.answer is None:
                raise store.UnavailableError("The lead did not answer the preview")
            return job.answer
        finally:
            with self._lock:
                self._previews.pop(lead, None)

    def next(self, actor: Principal, project: str) -> Work | None:
        """One brief, or none. An unanswered one is not offered again: at its deadline the
        request goes to a person."""
        self.forget_lapsed()
        _agent(actor)
        waiting = self._runs.waiting(actor, project)  # also checks that this is the lead
        with self._lock:
            job = self._previews.get(actor.id)
            if job is not None and job.run_id is None:
                job.run_id = secrets.token_urlsafe(24)
                return Work(job.run_id, job.brief)
        for request_id in waiting:
            try:
                invitation = self._runs.offer(actor, project, request_id)
            except store.ConflictError:
                continue  # changed since the list was read
            run_id = secrets.token_urlsafe(24)
            with self._lock:
                self._held[run_id] = actor.id, project, invitation
            return Work(run_id, invitation.brief)
        return None

    def answer(
        self, actor: Principal, project: str, run_id: str, answer: advice.Advice | None
    ) -> None:
        """None says that the lead's program failed: the request goes to a person."""
        self.forget_lapsed()
        _agent(actor)
        with self._lock:
            job = self._previews.get(actor.id)
            if job is not None and job.run_id == run_id:
                job.answer = answer
                job.done.set()
                return
            held = self._held.get(run_id)
            if held is None or held[:2] != (actor.id, project):
                raise store.ConflictError("This Intake run is no longer current")
            del self._held[run_id]
        if answer is None:
            self._runs.failed(actor, held[2])
        else:
            self._runs.record(actor, held[2], answer)
