"""CL-852 (S6): jobs, in observation mode. A job is a function a feature wants run on a timer: an
id, a cadence in seconds, the handler and an optional budget (the seconds one run may take; kept
for the scheduler of step 16, nothing enforces it yet).

The cadence is checked against the same 60 to 86400 s as `ctx.every` for an ordinary plugin. The
core's own registrations (`Registration(core=True)`, a built-in owner) may go down to 20 s, for the
scheduler of step 16; no plugin loader sets `core`. Nothing here starts anything: the loader still
starts its own timers, and the registry's start list is only COMPARED with them
(`Dispatcher.observe_start_list`). This package imports nothing of the server."""

from collections.abc import Callable
from dataclasses import dataclass

from crewhub_loops.hooks.errors import HookRegistrationError

JOB_MIN_SECONDS = 60  # as `ctx.every`
JOB_MAX_SECONDS = 86400  # as `ctx.every`
CORE_JOB_MIN_SECONDS = 20  # only a core-owned registration may use it


@dataclass(frozen=True)
class Job:
    id: str  # unique within the feature
    cadence: int  # seconds between the end of one run and the start of the next
    handler: Callable[[], object]
    budget: int | None = None  # seconds one run may take; not enforced yet


def check_job(feature_id: str, job: Job, *, core: bool) -> None:
    """Refuse a job a builder wrote wrongly, naming the feature and the job."""
    if not isinstance(job, Job):
        raise HookRegistrationError(f"feature {feature_id}: a job is a Job")
    where = f"feature {feature_id}, job {job.id!r}"
    if not isinstance(job.id, str) or not job.id:
        raise HookRegistrationError(f"feature {feature_id}: a job has an id")
    if not callable(job.handler):
        raise HookRegistrationError(f"{where}: the handler is a function to call")
    low = CORE_JOB_MIN_SECONDS if core else JOB_MIN_SECONDS
    if type(job.cadence) is not int or not low <= job.cadence <= JOB_MAX_SECONDS:
        raise HookRegistrationError(
            f"{where}: the cadence is a whole number of seconds from {low} to {JOB_MAX_SECONDS}"
        )
    if job.budget is not None and (type(job.budget) is not int or job.budget < 1):
        raise HookRegistrationError(f"{where}: the budget is a whole number of seconds, or none")
