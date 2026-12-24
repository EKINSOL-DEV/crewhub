"""CL-497 S2: the scheduled-tasks routes. camelCase JSON.

The REQUEST bodies are not pydantic models on purpose: the ONE validator
(`domain/scheduled_tasks.py`)
reads the raw object and reports every problem with its path, a stable code and a sentence.
The responses are typed here.
"""

from typing import Any

from pydantic import Field

from crewhub_loops.contracts.automations import AgentRemovedOut
from crewhub_loops.contracts.common import Response


class ScheduledTaskOut(Response):
    id: str
    project_slug: str
    name: str
    state: str  # draft | on | off (proposed and declined belong to the proposal road, S3)
    agent: str
    instruction: str
    skill: str | None
    schedule: dict[str, Any]
    schedule_text: str  # the schedule in plain words
    may_produce: list[str]
    mcp_names: list[str]  # empty and unused until a later slice
    fast: bool  # an interval under 2 minutes: the fast tick looks at it
    last_run_at: str | None
    next_run_at: str | None  # UTC; set only while the task is on
    version: int
    saved_by: str | None
    saved_at: str | None
    created_by: str
    created_at: str
    updated_by: str
    updated_at: str
    deleted_at: str | None = None  # non-null only on the answer to a DELETE
    # the counter of the task page: runs AND skips, last hour and last 24 hours (the list only)
    counts: dict[str, int] | None = None
    proposed_by: str | None = None
    reason: str | None = None
    change_of: str | None = None
    agent_removed: AgentRemovedOut | None = None  # CL-952 (the lists only)


class ScheduledTasksSettingsOut(Response):
    enabled: bool
    version: int  # 0 = never set (no row): off
    updated_by: str | None
    updated_at: str | None


class ScheduledTaskResponse(Response):
    task: ScheduledTaskOut


class ScheduledTasksResponse(Response):
    tasks: list[ScheduledTaskOut]
    proposals: list[
        ScheduledTaskOut
    ]  # the OPEN proposals of leads (state `proposed`), oldest first
    settings: ScheduledTasksSettingsOut
    zone: str  # the install's one zone: every time of day is in it
    paused: bool  # the emergency brake is on: nothing runs
    scheduler_unavailable: bool = False  # its plugin is not there: no new run starts
    # the ids of the tasks that are on and start nothing: its plugin gave no usable answer for them
    unanswered: list[str] = Field(default_factory=list)


class ScheduledTasksSettingsResponse(Response):
    settings: ScheduledTasksSettingsOut


class ScheduledTaskRunOut(Response):
    id: str
    task_id: str
    due_at: str
    state: str
    reason: str | None
    note: str | None
    started_at: str | None
    finished_at: str | None
    summary: str | None
    tickets: int
    reports: int
    chats: int
    outputs: list[dict[str, str | int | None]] = []  # what the run made: {kind, id, key}


class ScheduledTaskRunsResponse(Response):
    runs: list[ScheduledTaskRunOut]


class ScheduledTasksLimitsResponse(Response):
    limits: dict[str, Any]


class ScheduledRunBriefResponse(Response):
    brief: dict[
        str, Any
    ]  # the run, the task, the instruction (the person's request), the limits left


class ScheduledRunEndResponse(Response):
    run: dict[str, Any]
