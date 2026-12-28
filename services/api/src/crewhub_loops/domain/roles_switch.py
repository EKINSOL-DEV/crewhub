"""CL-853: the owner turns the project roles off, puts them on Log, or turns them on.

Off is the way out when something about the roles is wrong. So it asks one thing, whether this is
the owner, and reads no role, no project, no rule and no list. It also works when nobody can read
where the switch stands. The value and its audit line go together. The event for other open screens
comes after them, in a transaction of its own, and may fail.

Log and On are the other way round: they look at everything first, in the transaction that writes,
and one thing missing refuses. The answer names all that is missing, not only the first.

The owner can choose, with a reason, not to wait for a whole day on Log. Then the looks of `A_DAY`
make way for one that asks everything but the day (`_since_log`). Nothing else gives way."""

import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import role_counts
from crewhub_loops.auth.agents import FREEZE_KEY
from crewhub_loops.auth.role_counts import RoleCounts
from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import (
    audit,
    features,
    held_roles,
    journal_days,
    project_access,
    role_count_days,
    roles_open,
    settings_store,
)
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.plugins import fit
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

CHANGED = "The switch of the project roles was changed by someone else"
DAYS = 1
NAMED = 5  # so many plugins are named in one sentence, and then the number of the rest
To = Literal["log", "on"]
# the looks that wait for a whole day; by name, so that a new one never falls away by itself
A_DAY = frozenset({"log_days", "journal_days", "covered"})

Look = tuple[str, To, Callable[[], str | None]]  # its name, what it holds back, and the look


@dataclass(frozen=True)
class Missing:
    id: str
    sentence: str
    holds: To
    people: bool = False  # only people can say that it is done (`roles_open`)


def _counted(reader: Tx | ReadTx, counts: RoleCounts | None) -> list[str]:
    """The whole days counted on Log, as the page shows them. They count from the click that the
    audit log holds, so a value that somebody wrote by hand counts for nothing. Without a counter
    that counts now there is no day."""
    if counts is None:
        return []
    today = datetime.now(UTC).date()
    _, found = role_count_days.look(reader, counts.path, today, counts.live(), sums=True)
    return found.counted


def days_on_log(reader: Tx | ReadTx, counts: RoleCounts | None) -> int:
    return len(_counted(reader, counts))


def _covered(reader: Tx | ReadTx, counts: RoleCounts | None) -> str | None:
    """Log passes over a day with few questions and the write journal does not, so their good days
    can be two. From the one that Log counts until now no write may be uncovered."""
    days = _counted(reader, counts)
    if not days or not (n := journal_days.uncovered_since(reader, min(days))):
        return None  # no day at all: `log_days` says that
    return f"Writes since {min(days)}, the day that Log counts, were not covered: {n}."


def _journal(reader: Tx | ReadTx) -> str | None:
    """The write journal's own judgment of its days, read once: `enough` decides and nothing else.
    It is one good day, no uncovered write on it or today, no action that crewhub does not know, and
    a journal that watches now and did so since midnight. The rest only says why not."""
    found = journal_days.judged(reader)
    if found.enough:
        return None
    if found.good < journal_days.NEEDED:
        said = "The write journal has no good day yet."
        if found.stopped is None:
            return said
        return f"{said} {found.stopped} does not count, so a new whole day is needed."
    if found.uncovered:
        return f"Writes on the good day of the write journal were not covered: {found.uncovered}."
    if found.today:
        return f"Writes of today were not covered in the write journal: {found.today}."
    if found.gap:
        return (
            "The write journal did not watch today without a gap since midnight,"
            " or what it kept of today cannot be read."
        )
    return "The write journal does not watch now, or it met an action that crewhub does not know."


def _said_since_log(reader: Tx | ReadTx) -> tuple[journal_days.SinceLog | None, str | None]:
    """What the write journal can say from the click on Log until now, and why that is not enough
    to turn the roles on without a whole day. Each is asked apart, and all are named."""
    click = role_count_days.on_log_since(reader)
    if click is None:
        return None, "crewhub cannot see when the owner put the project roles on Log." + AGAIN
    found = journal_days.since_log(reader, click)
    said = []
    if found.uncovered:
        said.append(
            f"Writes since the day that the roles went on Log were not covered: {found.uncovered}."
        )
    if found.unknown:
        said.append("The write journal met an action that crewhub does not know.")
    if not found.watching:
        said.append("The write journal does not watch now.")
    elif found.lost is not None:
        said.append(LOST.get(found.lost, NOT_WATCHED) + AGAIN)
    return found, " ".join(said) or None


# Why the time since the click on Log is not proven, and the way to begin again.
NOT_WATCHED = (
    "The write journal did not watch the whole time since the roles went on Log: crewhub stopped"
    " without closing well, was away for too long, could not keep what it had counted, or could not"
    " show that nothing changed while it was stopped."
)
LOST = {
    "clock": "The clock of this computer jumped after the roles went on Log, so a part of what the"
    " write journal counted is gone.",
    "command": "A command changed something after the roles went on Log and was cut off, or it ran"
    " while crewhub was stopped, so the write journal is not sure of it.",
    **dict.fromkeys(
        ("went_on", "differs"),
        "Something was changed after the roles went on Log while this crewhub was stopped, and the"
        " write journal did not see it.",
    ),
}
AGAIN = " Turn the roles off and put them on Log again: the write journal then counts from there."


def _since_log(reader: Tx | ReadTx) -> str | None:
    return _said_since_log(reader)[1]


def _without_day(reader: ReadTx, found: list[Missing]) -> dict[str, object]:
    """For the window of On: what is still missing for the owner who does not wait for a whole day,
    and since when the write journal watched without a gap."""
    since: str | None = None

    def look() -> str | None:
        nonlocal since
        seen, sentence = _said_since_log(reader)
        if seen is not None and seen.alone is not None:
            since = role_counts.iso(seen.alone)
        return sentence

    rest = [m for m in found if m.id not in A_DAY]
    rest += _ask(reader, [("since_log", "on", look)])
    return {"missing": [_page(m) for m in rest], "watchedSince": since}


def _page(m: Missing) -> dict[str, object]:
    return {"id": m.id, "sentence": m.sentence, "holds": m.holds, "people": m.people}


def shown(
    reader: ReadTx, counts: RoleCounts | None = None, *, names: bool = False
) -> dict[str, object]:
    """For the page of On: the revision that its click sends back (None: it cannot be read) and all
    that is missing. The page of Off does not ask this, so Off waits for nothing. `names`: the
    owner reads it, and nobody else may see which plugin is on where."""
    try:
        now: int | None = revision(reader)
    except sqlite3.Error:
        now = None
    found = missing(reader, counts=counts, names=names)
    return {
        "revision": now,
        "missing": [_page(m) for m in found],
        "withoutDay": _without_day(reader, found),
    }


def revision(reader: Tx | ReadTx) -> int:
    row = reader.query_one(
        "SELECT revision FROM global_features WHERE key = ?", (project_access.ENFORCED_KEY,)
    )
    return 0 if row is None else int(row["revision"])


def _no_first_version(reader: Tx | ReadTx) -> str | None:
    if not project_access.is_seeded(reader):
        return None  # then no project has one, and that is said already
    try:
        project_access.require_first_versions(reader)
    except ApiError as exc:
        return f"{exc.message}."
    return None


def _boundary_on(reader: Tx | ReadTx) -> bool:
    """Its own setting: what it does now also hangs on the roles."""
    return features.get_global_feature(reader, features.AGENT_WRITE_BOUNDARY).value == "on"


def _other_plugins(reader: Tx | ReadTx, names: bool) -> str | None:
    """A plugin of somebody else that is on in any project, archived or not. The switch counts, not
    whether the plugin is loaded: it can be loaded again. The name says which plugins are ours.
    Which plugin it is, and in which project, is only for the owner (`names`)."""
    found = reader.query(
        "SELECT x.plugin_id || ' in ' || COALESCE(p.slug, x.project_id) AS place,"
        " p.archived_at IS NOT NULL AS archived"
        " FROM project_plugins x LEFT JOIN projects p ON p.id = x.project_id"
        " WHERE x.enabled = 1 AND x.plugin_id NOT IN (SELECT value FROM json_each(?))"
        " ORDER BY x.plugin_id, p.slug",
        (json.dumps(sorted(fit.OURS)),),
    )
    if not found:
        return None
    if not names:
        return "A plugin that does not come with crewhub is on in a project. Switch it off first."
    said = []
    for archived, first in (
        (0, "Switch it off first."),
        (1, "Take the project out of the archive, and switch it off there first."),
    ):
        places = [str(row["place"]) for row in found if row["archived"] == archived]
        if places:
            rest = len(places) - NAMED
            more = f" and {rest} more" if rest > 0 else ""
            listed = ", ".join(places[:NAMED])
            said.append(f"A plugin that does not come with crewhub is on: {listed}{more}. {first}")
    return " ".join(said)


def _looks(reader: Tx | ReadTx, counts: RoleCounts | None, names: bool) -> Iterator[Look]:
    """What the server can see itself, and what it holds back. Each look answers the sentence, or
    None when it is right."""

    def unless(good: Callable[[], bool], sentence: str) -> Callable[[], str | None]:
        return lambda: None if good() else sentence

    def log_days() -> str | None:
        return (
            None if days_on_log(reader, counts) >= DAYS else "Log has not counted a whole day yet."
        )

    at = project_access.position_or_none(reader)
    yield (
        "switch",
        "log",
        unless(
            lambda: at is not None,
            "crewhub cannot read whether the project roles are on.",
        ),
    )
    yield (
        "filled",
        "log",
        unless(
            lambda: project_access.is_seeded(reader),
            "The project roles have not been filled in yet.",
        ),
    )
    yield "first_version", "log", lambda: _no_first_version(reader)
    yield (
        "readable",
        "log",
        unless(lambda: held_roles.all_readable(reader), "The project roles cannot be read now."),
    )
    yield (
        "migration",
        "log",
        unless(
            lambda: reader.query_one("SELECT 1 FROM meta WHERE key = ?", (FREEZE_KEY,)) is None,
            "An identity migration runs now. Wait until it is done.",
        ),
    )
    yield (
        "on_log",
        "on",
        unless(
            lambda: at != "off",
            "The project roles do not stand on Log. Put them on Log first.",
        ),
    )
    yield (
        "boundary",
        "on",
        unless(
            lambda: _boundary_on(reader),
            "The agent write boundary is not On. Turn it on first.",
        ),
    )
    yield "other_plugins", "on", lambda: _other_plugins(reader, names)
    yield "log_days", "on", log_days
    yield "journal_days", "on", lambda: _journal(reader)
    yield "covered", "on", lambda: _covered(reader, counts)


def missing(
    reader: Tx | ReadTx,
    to: To = "on",
    *,
    counts: RoleCounts | None = None,
    names: bool = False,
    without_day: bool = False,
) -> list[Missing]:
    """Everything that is not right yet; what holds back Log holds back On too, and Log does not
    ask what holds back On only. `without_day`: the owner does not wait for a whole day on Log."""
    looks: list[Look] = [
        look
        for look in _looks(reader, counts, names)
        if (to == "on" or look[1] == "log") and not (without_day and look[0] in A_DAY)
    ]
    if without_day:
        looks.append(("since_log", "on", lambda: _since_log(reader)))
    return _ask(reader, looks) + [
        Missing(x.id, x.sentence, x.holds, people=True)
        for x in roles_open.OPEN
        if to == "on" or x.holds == "log"
    ]


def _ask(reader: Tx | ReadTx, looks: list[Look]) -> list[Missing]:
    """What cannot be looked at is not right either."""
    found = []
    for name, holds, look in looks:
        try:
            sentence = look()
        except Exception as exc:
            if isinstance(reader, Tx) and project_access.ended(reader):
                raise
            log.warning("Whether the roles can go on: %s failed (%s)", name, type(exc).__name__)
            sentence = "crewhub could not look at everything that this needs."
        if sentence is not None:
            found.append(Missing(name, sentence, holds))
    return found


def _refusal(to: To, found: list[Missing]) -> ApiError:
    first = (
        "The project roles cannot go on Log yet."
        if to == "log"
        else "The project roles cannot be turned on yet."
    )
    said = dict.fromkeys(m.sentence for m in found)  # the same sentence once
    return ApiError(
        "conflict",
        " ".join((first, *said)),
        {
            "reason": "roles_not_ready",
            "missing": [{"id": m.id, "sentence": m.sentence} for m in found],
        },
    )


def turn(
    db: Database,
    bus: Bus | None,
    to: To,
    *,
    expected: int,
    actor_id: str,
    owner_user_id: str,
    counts: RoleCounts | None = None,
    without_day: str | None = None,
) -> int:
    """To Log or On. `expected` is the revision that the page showed. Returns the new one.
    `counts`: the counter of the days on Log; without it there is no day. `without_day`: why the
    owner turns them on without a whole day on Log. It goes to the audit log and nowhere else."""
    key = project_access.ENFORCED_KEY
    with write_tx(db, bus) as tx:
        require_owner(tx, actor_id, owner_user_id)
        current = revision(tx)
        if current != expected:
            raise ApiError("version_conflict", CHANGED, {"currentRevision": current})
        before = project_access.position_or_none(tx)
        if before == to:
            return current  # it stands there already: nothing is asked and nothing is written
        if found := missing(tx, to, counts=counts, names=True, without_day=without_day is not None):
            raise _refusal(to, found)
        skipped = {} if without_day is None else {"withoutWholeDay": True, "reason": without_day}
        after = settings_store.cas_write(
            tx,
            "global_features",
            {"key": key},
            "true" if to == "on" else '"log"',
            expected=expected,
            actor_id=actor_id,
            now=now_iso(),
            conflict=CHANGED,
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action=audit.GLOBAL_FEATURE_SET,
            target_id=key,
            evidence={"revision": after, "value": True if to == "on" else "log", **skipped},
            transition=f"{before} -> {to}",
            outcome="set",
        )
        tx.emit("feature.updated", actor_id=actor_id, payload={"key": key, "revision": after})
    return after


def _write_off(tx: Tx, actor_id: str) -> int:
    """Whatever stands there, `false` stands there now. Returns the new revision."""
    key = project_access.ENFORCED_KEY
    try:
        row = tx.query_one("SELECT revision FROM global_features WHERE key = ?", (key,))
        return settings_store.cas_write(
            tx,
            "global_features",
            {"key": key},
            "false",
            expected=0 if row is None else int(row["revision"]),
            actor_id=actor_id,
            now=now_iso(),
            conflict=CHANGED,
        )
    except sqlite3.Error as exc:
        raise ApiError(
            "unavailable",
            "The settings of crewhub cannot be written, so the project roles were not turned off."
            " Ask whoever runs this crewhub.",
        ) from exc


def turn_off(db: Database, bus: Bus | None, *, actor_id: str, owner_user_id: str) -> None:
    with write_tx(db) as tx:
        require_owner(tx, actor_id, owner_user_id)
        # the stored value itself is never quoted
        before = project_access.position_or_none(tx) or "unreadable"
        revision = _write_off(tx, actor_id)
        audit.record(
            tx,
            actor_id=actor_id,
            action=audit.GLOBAL_FEATURE_SET,
            target_id=project_access.ENFORCED_KEY,
            evidence={"revision": revision, "value": False},
            transition=f"{before} -> off",
            outcome="set",
        )
    if before == "off":
        return
    try:
        with write_tx(db, bus) as tx:
            tx.emit(
                "feature.updated",
                actor_id=actor_id,
                payload={"key": project_access.ENFORCED_KEY, "revision": revision},
            )
    except Exception as exc:
        log.warning("The roles are off; other open screens were not told: %s", type(exc).__name__)
