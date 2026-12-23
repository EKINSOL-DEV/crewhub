"""CL-852: the hooks an SDK 2 plugin can register today. `on_state_changed` is declared only (no
call site yet); `on_unload` runs at shutdown (`Dispatcher.unload`; the lifecycle port switches it
to execute) and the two event hooks of `hooks/events.py` are observed on every emitted event of a
project. Every hook starts in observe mode: nothing registered is called until it is switched."""

from crewhub_loops.hooks import nudge_views as views
from crewhub_loops.hooks.events import EVENT_HOOKS
from crewhub_loops.hooks.spec import HookSpec, Kind, Scope

ON_STATE_CHANGED = HookSpec(
    "on_state_changed",
    Kind.ISOLATE,
    args=("feature_id", "enabled"),
    declared_only=True,
    doc="A feature was switched on or off for the project of the call.",
)
ON_UNLOAD = HookSpec(
    "on_unload",
    Kind.COLLECT,
    scope=Scope.INSTALLATION,
    reverse=True,
    caller="hooks.dispatch.Dispatcher.unload",
    doc="The server is stopping: release what the feature holds.",
)
# CL-859 W1: the four decision hooks of the watchdog's nudges, declared only. Core will call ONE
# named implementation (the built-in `watchdog-nudge`), never every implementer, so each is a read
# whose answer core validates (a raise or a malformed answer is a denial): see `nudge_views`.
ON_OBSERVATION = HookSpec(
    "on_observation",
    Kind.COLLECT,
    args=("facts",),
    result=views.ObservationAnswer,
    declared_only=True,
    doc=(
        "Choose whether to nudge or escalate for one ticket. For an ongoing stall, observed"
        " is none so the decision uses the episode and send gate without the server's answer."
        " The server will ask one named implementation, and a failure is a refusal."
    ),
)
ON_PLANNED_SCAN = HookSpec(
    "on_planned_scan",
    Kind.COLLECT,
    args=("batch",),
    result=views.Eligibility,
    scope=Scope.INSTALLATION,
    declared_only=True,
    doc=(
        "The candidates of one Planned pass, installation wide: which notices are eligible."
        " The server will ask one named implementation, and a failure is a refusal."
    ),
)
DELIVERY_CHECK = HookSpec(
    "delivery_check",
    Kind.COLLECT,
    args=("facts",),
    result=views.DeliveryAnswer,
    declared_only=True,
    doc=(
        "A queued nudge or notice is about to be sent, settled or shown: allow or deny."
        " The server will ask one named implementation, and a failure is a denial."
    ),
)
COMPOSE_NUDGE = HookSpec(
    "compose_nudge",
    Kind.COLLECT,
    args=("input",),
    result=views.Composition,
    scope=Scope.INSTALLATION,
    declared_only=True,
    doc=(
        "The words, recipients and grouping of an intervention or notice; the server validates"
        " them. It will ask one named implementation, and a failure sends nothing."
    ),
)
COMPOSE_RELEASE_REPORT = HookSpec(
    "compose_release_report",
    Kind.COLLECT,
    args=("facts",),
    result=views.ReleaseReportComposition,
    scope=Scope.PROJECT,
    declared_only=True,
    doc=(
        "Compose plain text from ReleaseReportFacts for one project. Core supplies a redacted"
        " label (up to 80 characters), a UTC day (YYYY-MM-DD), the total ticket count and the"
        " first 50 tickets in release order. Each pair holds a key (up to 40 characters) and a"
        " redacted title (up to 120). Return a title (up to 120), a summary (up to 500), one or"
        " two lines (up to 500 each) and a bullet (up to 161) and fallback key (up to 40) per"
        " listed ticket. Core validates and saves the report. Only the bundled release-report"
        " implementation may register this hook."
    ),
)
PLAN_AUTOMATIONS = HookSpec(
    "plan_automations",
    Kind.COLLECT,
    args=("facts",),
    result=views.AutomationDecision,
    scope=Scope.PROJECT,
    declared_only=True,
    doc=(
        "Compare one event against up to 50 enabled automation rules. Only the bundled"
        " automations package may implement this hook. AutomationFacts uses per-call"
        " references and condition identifiers. Return the ordered rule indices, results"
        " and one boolean per action of each matching rule. Core validates the entire plan."
        " Quiet detection, action content and execution stay in core."
    ),
)
PLAN_SCHEDULED_SLOT = HookSpec(
    "plan_scheduled_slot",
    Kind.COLLECT,
    args=("facts",),
    result=views.ScheduledDecision,
    scope=Scope.PROJECT,
    declared_only=True,
    doc=(
        "Judge one due slot of a scheduled task. Only the bundled scheduled-tasks package may"
        " implement this hook. Return the reason to skip the slot, or none to run it. Core checks"
        " the answer and owns the clock, the pauses, the limits, the delivery and the history."
    ),
)
CHECK_SCHEDULED_TASK = HookSpec(
    "check_scheduled_task",
    Kind.COLLECT,
    args=("facts",),
    result=views.ScheduledTaskCheck,
    scope=Scope.INSTALLATION,  # a task is also saved while the project's switch is off
    declared_only=True,
    doc=(
        "Check the lengths and numbers of a scheduled task that is saved or proposed. Only the"
        " bundled scheduled-tasks package may implement this hook. Return the codes of the rules it"
        " breaks. Core checks the agent, the skill, the schedule and who may save, and does the"
        " write."
    ),
)
PLAN_DEPLOY = HookSpec(
    "plan_deploy",
    Kind.COLLECT,
    args=("facts",),
    result=views.DeployDecision,
    declared_only=True,
    doc=(
        "Plan a claim, owner cancellation or operator report for an existing deploy."
        " Only the host checks authority, the pinned commit and ticket movement."
    ),
)
PLAN_RELEASE = HookSpec(
    "plan_release",
    Kind.COLLECT,
    args=("facts",),
    result=views.ReleaseDecision,
    declared_only=True,
    doc=(
        "Plan a publication request, withdrawal or publication from flags."
        " The host retains all text, permissions and delivery control."
    ),
)
PLAN_MILESTONE = HookSpec(
    "plan_milestone",
    Kind.COLLECT,
    args=("facts",),
    result=views.MilestoneDecision,
    declared_only=True,
    doc=(
        "Plan a milestone state change or evaluate one hand-off candidate."
        " The host retains ticket protection and revision checks."
    ),
)
DECISION_SPECS = (
    ON_OBSERVATION,
    ON_PLANNED_SCAN,
    DELIVERY_CHECK,
    COMPOSE_NUDGE,
    COMPOSE_RELEASE_REPORT,
    PLAN_AUTOMATIONS,
    PLAN_SCHEDULED_SLOT,
    CHECK_SCHEDULED_TASK,
    PLAN_DEPLOY,
    PLAN_RELEASE,
    PLAN_MILESTONE,
)
SPECS = (ON_STATE_CHANGED, ON_UNLOAD, *EVENT_HOOKS, *DECISION_SPECS)
