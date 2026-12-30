"""CL-854: a check of a plugin can refuse a write. CLOSED for every plugin now (`OPEN_FOR`).

`role_asks` asks here, inside the write, after the roles said yes and only while they are on. A
plugin can only say no: a yes gives nobody anything. It sees `Change` and no more: not who, not
which ticket, no text. What it may be asked about stands in `GUARDABLE`; a plugin that wants
another check is left out at the start. Once it is open for a plugin, five things come first: the
roles are on, the plugin declares the check, an admin approves that for the project, the owner
allows it apart, and the plugin is on there. Without one of them it is not asked.

A fault (too late, a crash, no yes or no) refuses that one write. After `MOST_FAULTS` within
`WITHIN_S` the check stands still, and every admin sees that. What then happens, the plugin says in
its manifest and the owner allowed: writes go on without a check, unless it is `required`. That one
keeps refusing, also when the plugin is gone or did not start, until an admin switches the plugin
off; the next write tries it again, at most once a minute (`AGAIN_S`). The others are asked
again when an admin switches the plugin off and on, or after a start.

The required checks and the others share nothing: each kind of each plugin has a place and a count
of its own (`plugin_checks.Watch`), so one that hangs takes no place of another, nor of Intake. All
required checks together get `LIMIT_S` of one write and all others together get it too, so a write
waits for checks at most twice that. An ordinary check that is broken can thus never stop the work.

What this cannot do: a plugin inside one long call of C code holds the whole process. That is why a
plugin from outside decides nothing here until its check runs in a process of its own."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import replace
from time import monotonic
from typing import TYPE_CHECKING, Literal, NamedTuple

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.permission_transitions import MOVES
from crewhub_loops.contracts.common import STATUSES, Status
from crewhub_loops.domain import plugin_checks, plugin_permissions, project_access
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import intake_guard
from crewhub_loops.plugins.reviewed import ReviewedManifest

if TYPE_CHECKING:
    from crewhub_loops.plugins.loader import Installed, PluginRegistry

log = logging.getLogger(__name__)
LIMIT_S = 0.5  # of one write, for all required checks together, and again for all others
# The plugins that crewhub allows to have such a check: no setting, approval or yes of the owner
# adds one. Switch on only plugins you trust, because their code runs inside the server. A plugin
# from outside never stands here while checks run inside the server. An id is no proof that a folder
# is ours: whoever adds one of ours adds that proof too.
# Nothing comes on this list before its check runs in a process of its own and does not hold
# the database lock while it thinks.
# Intake is not here: it is part of the server and has its own road (`plugin_intake_host`).
OPEN_FOR: frozenset[str] = frozenset()
MOST_SHOWN = 40  # signs of a title in a sentence

_MOVED = ("move_plan", "move_work", "close", "reject", "reopen")
_AS_IT_IS = (
    "ticket.create",
    "ticket.create_done",
    "ticket.subtask",
    "ticket.mark_ready",
    "ticket.assign",
    "ticket.milestone",
    "release.draft",
    "release.publish",
    "release.tag",
)
# The writes that a plugin may check, each with the new status of the ticket (None: it has none
# here). Never on this list: switches, approvals, members, roles, settings, deleting, deploys,
# comments, answers and Intake. So taking something away never meets a check.
GUARDABLE: Mapping[str, frozenset[Status | None]] = {
    **{
        f"ticket.{name}": frozenset(
            status
            for status in STATUSES
            if any(m[1] == status and MOVES[m] == f"ticket.{name}" for m in MOVES)
        )
        for name in _MOVED
    },
    **{action: frozenset({None}) for action in _AS_IT_IS},
}


def not_allowed(plugin: ReviewedManifest) -> str | None:
    """What this plugin wants to check and may not, in words; None: nothing."""
    if plugin.access is None:
        return None
    if plugin.access.before_disable is not None:
        return "switching the plugin off (beforeDisable)"
    for rule in plugin.access.permissions:
        if rule.guards and rule.status not in GUARDABLE.get(rule.action, frozenset()):
            return rule.action + ("" if rule.status is None else f" with the status {rule.status}")
    return None


def may_check(plugin: ReviewedManifest) -> bool:
    """A plugin that this is open for, that declares a check and keeps to the list."""
    return (
        plugin.id in OPEN_FOR
        and plugin.id != intake_guard.ID
        and plugin.access is not None
        and any(rule.guards for rule in plugin.access.permissions)
        and not_allowed(plugin) is None
    )


class Vetoes:
    """One per database, set by the loader at every start."""

    def __init__(
        self, app: AppState, items: Iterable[Installed], away: Mapping[str, str] | None = None
    ) -> None:
        """`away`: the id and title of what may have such a check and does not run here."""
        self._app = app
        self._items = tuple(items)
        self._away = dict(away or {})

    def ask(self, tx: Tx, project_id: str, action: str, status: Status | None) -> None:
        if status not in GUARDABLE.get(action, frozenset()):
            return
        for item in self._items:
            self._ask(tx, item, project_id, action, status)
        for plugin, title in self._away.items():
            if (action, status) in _must_check(self._app, tx, project_id, plugin):
                raise ApiError(
                    "conflict",
                    f"The plugin {shown(title)} has to check this change, but it is not installed"
                    f" or did not start. Nothing was saved. {_SWITCH_IT_OFF}",
                    {"reason": "plugin_not_here", "plugin": plugin},
                )

    def _ask(
        self, tx: Tx, item: Installed, project_id: str, action: str, status: Status | None
    ) -> None:
        ordinary, required = item.watch, item.required_watch
        policy, plugin = item.permission_policy, item.manifest.id
        asked = (plugin, project_id, action, status)
        if ordinary is None or required is None or policy is None or asked in tx.checked:
            return
        wants = next((p for p in policy.permissions if (p.action, p.status) == asked[2:]), None)
        if wants is None or not (wants.required or (wants.guards and not ordinary.still)):
            return
        allowed = _allowed_here(self._app, tx, project_id, plugin)
        rule = allowed[0].permission(action, status) if allowed is not None else None
        if allowed is None or rule is None:
            return
        request, lacking = allowed
        if rule.required & lacking:
            raise ApiError(
                "conflict",
                f"The plugin {shown(required.title)} has to check this change, but the installed"
                f" version does not have that check. Nothing was saved. {_SWITCH_IT_OFF}",
                {"reason": "plugin_check_missing", "plugin": plugin},
            )
        change = plugin_permissions.Change(
            plugin, request.plugin.channel, project_id, action, status
        )
        for watch, names in (
            (required, rule.required),
            (ordinary, rule.guards - rule.required - lacking),
        ):
            if names:
                part = replace(rule, guards=names, required=names & rule.required)
                self._judge(tx, item, watch, policy, part, change)
        tx.checked.add(asked)

    def _judge(
        self,
        tx: Tx,
        item: Installed,
        watch: plugin_checks.Watch,
        policy: plugin_permissions.PluginPolicy,
        rule: plugin_permissions.Permission,
        change: plugin_permissions.Change,
    ) -> None:
        """Only a yes comes back, or nothing when it stands still and is not required. The required
        checks and the others of one rule come here apart, each with its own watch."""
        stood_still = watch.still
        if not watch.may_ask():
            if watch.required:
                raise _stands_still(watch)
            return
        said, whose = self._answer(tx, item, watch, policy, rule, change)
        if said in (None, "refused"):
            watch.works()
        if said is None:
            return
        name = shown(whose.title)
        if said == "refused":
            raise ApiError(
                "conflict",
                f"The plugin {name} refused this change. Nothing was saved.",
                {"reason": "plugin_refused", "plugin": whose.plugin},
            )
        if stood_still and whose is watch:
            raise _stands_still(watch)
        raise ApiError(
            "conflict",
            f"The plugin {name} has to check this change and gave no usable answer."
            " Nothing was saved. Try again.",
            {"reason": "plugin_no_answer", "plugin": whose.plugin},
        )

    def _answer(
        self,
        tx: Tx,
        item: Installed,
        watch: plugin_checks.Watch,
        policy: plugin_permissions.PluginPolicy,
        rule: plugin_permissions.Permission,
        change: plugin_permissions.Change,
    ) -> tuple[plugin_permissions.Said | None, plugin_checks.Watch]:
        """What it said (None: yes) and whose answer that is. One that still hangs in an earlier
        write is a fault at once: nobody waits."""
        if watch.hangs():
            watch.fault()
            return "fault", watch
        watch.ran()  # from here on: an earlier write is not this one's
        began = monotonic()
        waited = tx.required_checks_waited if watch.required else tx.checks_waited
        until = began + max(0.0, LIMIT_S - waited)
        said = plugin_permissions.guards_say(item, policy, rule, change, until, watch)
        waited += monotonic() - began
        if watch.required:
            tx.required_checks_waited = waited
        else:
            tx.checks_waited = waited
        ran = watch.ran()
        tx.checks_ran[watch] = tx.checks_ran.get(watch, 0.0) + ran
        if said in ("fault", "invalid"):
            watch.fault()
            return "fault", watch
        if said != "late":
            watch.answered(ran)
            return said, watch
        # together too late: the fault and the name go to whoever took the longest of the checks
        # that share this time, if any ran
        sharing = [one for one in tx.checks_ran if one.required == watch.required]
        slowest = max(sharing, key=lambda one: tx.checks_ran[one])
        if tx.checks_ran[slowest] <= 0:
            return said, watch
        slowest.fault()
        return said, slowest


def _allowed_here(
    app: AppState, reader: Reader, project_id: str, plugin: str
) -> tuple[plugin_permissions.AccessRequest, frozenset[str]] | None:
    """Of a plugin that runs: what an admin and the owner allowed here and still stand behind, while
    it is on; and the names of the checks in it that the plugin did not register."""
    try:
        _, policy = plugin_permissions._policy(app, reader, project_id, plugin)
        if policy is None:
            return None
        names = frozenset(name for rule in policy.permissions for name in rule.guards)
        lacking = frozenset(n for n in names if not callable(policy.checks.get((plugin, n))))
        # the yes of people is judged as if every check were there: what lacks is judged apart
        there = {**policy.checks, **{(plugin, name): _never_asked for name in lacking}}
        request = replace(policy, checks=there).review(app, reader, project_id)
        plugin_permissions._check_enabled(app, reader, request)
    except ApiError:
        return None
    return request, lacking


def _never_asked(_: plugin_permissions.Change) -> bool:
    return False


_SWITCH_IT_OFF = "An admin can switch it off in the project's Features."


def _stands_still(watch: plugin_checks.Watch) -> ApiError:
    return ApiError(
        "conflict",
        f"The plugin {shown(watch.title)} has to check this change, but its check does not work"
        " now. Nothing was saved. crewhub tries it again with the next change, at most once a"
        " minute. An admin can switch the plugin off in the project's Features.",
        {"reason": "plugin_stands_still", "plugin": watch.plugin},
    )


def shown(title: str) -> str:
    """A plugin's own title inside a sentence of crewhub: one short line between quotes, without
    signs that nobody sees (line breaks, and what turns the direction of the text)."""
    seen = "".join(" " if unicodedata.category(c)[0] in "CZ" or c == '"' else c for c in title)
    line = " ".join(seen.split())
    return f'"{line if len(line) <= MOST_SHOWN else line[: MOST_SHOWN - 1].rstrip() + "…"}"'


def install(app: AppState, registry: PluginRegistry) -> None:
    items = [item for item in registry.list() if item.watch is not None]
    titles = {p.id: p.title for p in registry.left_out}
    away = {
        plugin: titles.get(plugin, plugin)
        for plugin in sorted(OPEN_FOR - {intake_guard.ID})
        if registry.get(plugin) is None
    }
    plugin_checks.use(app.db, Vetoes(app, items, away) if items or away else None)


type Trouble = Literal[
    "failed", "failed_required", "gone", "gone_required", "missing_required", "slow"
]
_ALLOWED_ONCE = (
    "SELECT DISTINCT s.project_id, s.plugin_id, r.channel FROM project_plugins s"
    " JOIN projects p ON p.id = s.project_id AND p.archived_at IS NULL"
    " JOIN plugin_permission_receipts r"
    " ON r.project_id = s.project_id AND r.plugin_id = s.plugin_id"
    " WHERE s.enabled = 1 AND s.plugin_id != ?"
)


def in_trouble(
    app: AppState, reader: Reader, registry: PluginRegistry
) -> list[tuple[str, str, Trouble, int]]:
    """(id, title, what, how often) of every plugin whose check needs an admin: it failed too often;
    it is allowed somewhere and the plugin is not here or did not start; or it answers, and slowly.
    `_required`: somewhere that refuses changes now; `missing`: the version that runs does not have
    a check that is required. Two lines for a plugin of which one kind of checks refuses changes and
    the other lets them through."""
    if not project_access.surely_on(reader):
        return []
    titles = {p.id: p.title for p in registry.left_out}
    refuses: dict[str, Trouble] = {}  # by its required checks
    others: dict[str, tuple[Trouble, int]] = {}
    for item in registry.list():
        if item.watch is None or item.required_watch is None:
            continue
        plugin = item.manifest.id
        titles[plugin] = item.manifest.title
        slow = item.watch.slow() + item.required_watch.slow()
        if item.watch.still:
            others[plugin] = ("failed", 0)
        elif slow >= plugin_checks.OFTEN_SLOW:
            others[plugin] = ("slow", slow)
    for row in reader.query(_ALLOWED_ONCE, (intake_guard.ID,)):
        project, plugin = str(row["project_id"]), str(row["plugin_id"])
        runs = registry.get(plugin)
        if runs is None and plugin in OPEN_FOR:
            allows = _allowed(app, reader, project, plugin, row["channel"])
            if allows is not None and allows.must:
                refuses[plugin] = "gone_required"
            if allows is not None and allows.others:
                others[plugin] = ("gone", 0)
        elif runs is not None and runs.required_watch is not None:
            allowed = _allowed_here(app, reader, project, plugin)
            if allowed is None:
                continue
            required = {name for rule in allowed[0].permissions for name in rule.required}
            if required & allowed[1]:
                refuses[plugin] = "missing_required"
            elif required and runs.required_watch.still:
                refuses.setdefault(plugin, "failed_required")
    found: list[tuple[str, str, Trouble, int]] = []
    for plugin in sorted({*refuses, *others}):
        title = shown(titles.get(plugin, plugin))
        if plugin in refuses:
            found.append((plugin, title, refuses[plugin], 0))
        if plugin in others and (plugin not in refuses or others[plugin][0] != "slow"):
            found.append((plugin, title, *others[plugin]))
    return found


def _must_check(
    app: AppState, reader: Reader, project_id: str, plugin: str
) -> frozenset[tuple[str, Status | None]]:
    """Of a plugin that does not run here: what a required check stands for in this project."""
    found: frozenset[tuple[str, Status | None]] = frozenset()
    for row in reader.query(
        f"{_ALLOWED_ONCE} AND s.project_id = ? AND s.plugin_id = ?",
        (intake_guard.ID, project_id, plugin),
    ):
        allows = _allowed(app, reader, project_id, plugin, row["channel"])
        found |= allows.must if allows is not None else frozenset()
    return found


def refusing_while_gone(
    app: AppState, reader: Reader, registry: PluginRegistry, project_id: str
) -> frozenset[str]:
    """The plugins that do not run here and whose required check refuses changes in this project."""
    away = [plugin for plugin in OPEN_FOR - {intake_guard.ID} if registry.get(plugin) is None]
    if not away or not project_access.surely_on(reader):
        return frozenset()
    return frozenset(p for p in away if _must_check(app, reader, project_id, p))


class _Allows(NamedTuple):
    must: frozenset[tuple[str, Status | None]]  # the writes that a required check stands for
    others: bool  # it has a check that is not required


def _allowed(
    app: AppState, reader: Reader, project_id: str, plugin: str, channel: str
) -> _Allows | None:
    """None: not allowed. Else what an admin and the owner both said yes to."""
    from crewhub_loops.domain import agent_access, plugin_receipts

    try:
        kept = plugin_receipts.read(reader, project_id, plugin, channel)  # type: ignore[arg-type]
    except ApiError:
        return None
    if (
        kept.approval is None
        or kept.consent is None
        or not agent_access.is_human_admin(reader, kept.approval.actor_id)
        or not agent_access.is_owner(reader, kept.consent.actor_id, app.settings.owner_user_id)
    ):
        return None
    admin, owner = (
        said.plugin.access.permissions if said.plugin.access else ()
        for said in (kept.approval, kept.consent)
    )
    must = [
        frozenset((r.action, r.status) for r in rules if r.required) for rules in (admin, owner)
    ]
    return _Allows(must[0] & must[1], any(set(r.guards) - set(r.required) for r in owner))
