"""CL-851 (6c): the one interface to a project's feature state. A caller asks for a project's state
by feature ID and gets `FeatureState` rows; it never learns which side answered.

Two sides sit behind it: the table (`feature_state_store`, migration 113, kept equal to the old
tables by triggers) and the legacy reader (`feature_state_legacy`, the four old sources). A project
is read from the table only while it is CLEAN: the compare of the two sides found every row the
same and none of the twelve triggers is missing. Otherwise that project reads the legacy side, so a
screen is never wrong because of a drifted table.

LOCK ORDER: a project's check lock first, then the database lock. So inside a write transaction the
reader is the `Tx` (which never waits for a check lock, see `_is_clean`), never the `Database`
itself, and `verify` is never called with the `Tx`.

When the compare runs (never on a read of a project whose flag is set):
- `verify_all`, once at start;
- `verify`, for a project the flag has not seen, on its first read (a project made after the start);
- `verify`, by the caller, after a write that the triggers should have mirrored.

A trigger missing is ONE fact for the whole app, not one per project: found at any check, it makes
every project unclean and every read use the legacy side until a later check finds the triggers
again. It is looked for once per start pass and once per later `verify`, never per project.

What is logged: one ERROR when a project goes from clean to not clean (its ID, the feature IDs and
the NAMES of the differing fields, never a value), one INFO when it is clean again, one ERROR when
a trigger is missing (then every project is not clean), one WARNING for a plugin row with a
built-in ID (it changes no screen). With triggers a not-clean project is a bug to fix, not a state
to live in; the log line is how it is seen. A check that fails is not clean (it fails closed). A
compare that finds a difference is run once more before the flag is set: a real drift is stable, a
read torn by a write in between is not. A project that is not clean stays so until a later
`verify` (the write route of part 6d) or a restart.

WHEN THIS MODULE SHRINKS (steps 14 to 18, see `feature_state_compare`): `verify`, `verify_all`,
the flag and the fallback branch of `read` go with the compare and the legacy reader, as do their
calls in `main.py` and in the write route; `read` is then the table side alone.

The meaning of "on" is the one of the table (see `feature_state_store`). The default for a feature
never set (analysis 2.5) is NOT here: a feature with no row is absent, and the catalogue applies the
feature's default."""

import logging
import threading
from collections.abc import Container
from dataclasses import dataclass

from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_state_compare import Comparison, compare
from crewhub_loops.domain.feature_state_legacy import read_legacy
from crewhub_loops.domain.feature_state_store import (
    FeatureStateRow,
    missing_triggers,
    read_table,
)
from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

_FIELDS = ("enabled", "revision", "updated_by", "updated_at")


@dataclass(frozen=True)
class FeatureState:
    enabled: bool
    revision: int
    updated_by: str
    updated_at: str


def _plain(rows: dict[str, FeatureStateRow]) -> dict[str, FeatureState] | None:
    """None when a row is not plain (an `enabled` that is not exactly 0 or 1)."""
    out: dict[str, FeatureState] = {}
    for feature_id, r in rows.items():
        if r.enabled is None:
            return None
        out[feature_id] = FeatureState(r.enabled, r.revision, r.updated_by, r.updated_at)
    return out


@dataclass(frozen=True)
class _Switch:
    project_id: str
    old: FeatureState | None  # the row of `project_plugins`
    same: bool  # the mirror row says the same (or both have none)


def _sql_limit(limit: object) -> int:
    """The number SQLite's `LIMIT ?` made of the bound value: an integer, a whole float or a text
    that reads as a whole number (a plugin's configuration string); anything else it refused."""
    if isinstance(limit, bool | int):
        return int(limit)
    if isinstance(limit, float | str):
        try:
            number = float(limit)
        except ValueError:
            number = 0.5
        if number.is_integer():
            return int(number)
    raise ValueError("a limit is a whole number")


def _what(c: Comparison) -> str:
    if c.problem is not None:
        return f"{c.feature_id}:{c.problem}"
    if c.old is None or c.new is None:
        return f"{c.feature_id}:only in {'table' if c.old is None else 'legacy'}"
    names = [f for f in _FIELDS if getattr(c.old, f) != getattr(c.new, f)]
    return f"{c.feature_id}:{'+'.join(names)}"


class FeatureStateStore:
    """One per app (`AppState.feature_states`); it holds the per-project clean flag."""

    def __init__(self) -> None:
        self._clean: dict[str, bool] = {}
        self._warned: set[str] = set()
        self._missing: list[str] = []  # the triggers the last check did not find
        self._triggers_logged = False
        self._generation = 0  # +1 at every global invalidation (triggers missing, or found again)
        self._lock = threading.Lock()
        self._project_locks: dict[str, threading.Lock] = {}

    # ---- the interface ------------------------------------------------------------------------

    def read(
        self, reader: Reader, project_id: str, installed_plugins: Container[str] | None = None
    ) -> dict[str, FeatureState]:
        """The project's decisions by feature ID; a feature never set is absent.
        `installed_plugins`: when the project is read from the old tables, only these plugin IDs
        are decoded (the catalogue asks for the installed ones)."""
        if self._is_clean(reader, project_id):
            plain = _plain(read_table(reader, project_id))
            if plain is not None:
                return plain
            self._mark_unclean(project_id, "a table row is not plain")  # no compare: it is known
        return self.read_original(reader, project_id, installed_plugins)

    def read_original(
        self, reader: Reader, project_id: str, installed_plugins: Container[str] | None = None
    ) -> dict[str, FeatureState]:
        """Read the original switches for permission decisions, even on a clean project."""
        legacy, _ = read_legacy(reader, project_id, installed_plugins)
        return _plain(legacy) or {}

    def get(
        self,
        reader: Reader,
        project_id: str,
        feature_id: str,
        installed_plugins: Container[str] | None = None,
    ) -> FeatureState | None:
        return self.read(reader, project_id, installed_plugins).get(feature_id)

    def plugin_switch(self, reader: Reader, project_id: str, plugin_id: str) -> FeatureState | None:
        """A plugin's switch in one project: what `project_plugins` says (None: never set). Until
        the step that moves authority to the store, the OLD row decides, always, even for a project
        the store holds as clean (the mirror can drift after the check). The mirror row is read
        in the same statement; when it differs, the project is marked not clean, loudly, and
        the old row still answers."""
        if not isinstance(project_id, str):
            return None  # the old `project_id = ?` matched no row for a None or a non-id
        rows = self._switches(reader, plugin_id, project_id, live_only=False)
        if not rows:
            return None
        found = rows[0]
        self._compare_switch(found)
        return found.old

    def enabled_in(
        self, reader: Reader, plugin_id: str, limit: int, *, excluded: frozenset[str] = frozenset()
    ) -> list[tuple[str, FeatureState]]:
        """The live (not archived) projects a plugin is switched ON for, by project ID, at most
        `limit`, with the state: the answer of the old query on `project_plugins`, one statement
        (0 gives nothing; a negative limit is no limit, as SQLite's `LIMIT` was). The mirror is
        read in the same statement and compared; a project where it differs is marked not clean.
        A failure on one project is logged by class and counts that project as off."""
        limit = _sql_limit(limit)
        if limit == 0:
            return []
        out: list[tuple[str, FeatureState]] = []
        for found in self._switches(reader, plugin_id, None, live_only=True):
            try:
                self._compare_switch(found)
            except Exception as exc:  # noqa: BLE001 - one project never stops the listing
                log.warning(
                    "feature state: project %s plugin switch not compared (%s)",
                    found.project_id,
                    type(exc).__name__,
                )
            if found.old is not None and found.old.enabled and found.project_id not in excluded:
                out.append((found.project_id, found.old))
                if len(out) == limit:
                    break
        return out

    @staticmethod
    def _switches(
        reader: Reader, plugin_id: str, project_id: str | None, live_only: bool
    ) -> list["_Switch"]:
        params = (plugin_id, plugin_id, int(live_only), project_id, project_id)
        rows = reader.query(
            "SELECT p.id, pp.enabled AS oe, pp.revision AS orv, pp.updated_by AS ob,"
            " pp.updated_at AS oa, pfs.enabled AS ne, pfs.revision AS nrv, pfs.updated_by AS nb"
            " FROM projects p"
            " LEFT JOIN project_plugins pp ON pp.project_id = p.id AND pp.plugin_id = ?"
            " LEFT JOIN project_feature_state pfs ON pfs.project_id = p.id AND pfs.feature_id = ?"
            " WHERE (? = 0 OR p.archived_at IS NULL) AND (? IS NULL OR p.id = ?) ORDER BY p.id",
            params,
        )
        out: list[_Switch] = []
        for r in rows:
            old = (
                None
                if r["oe"] is None
                else FeatureState(bool(r["oe"]), int(r["orv"]), str(r["ob"]), str(r["oa"]))
            )
            mirror = None if r["ne"] is None else (r["ne"], r["nrv"], r["nb"])
            same = (old is None and mirror is None) or (
                old is not None and mirror == (r["oe"], r["orv"], r["ob"]) and mirror is not None
            )
            out.append(_Switch(str(r["id"]), old, same))
        return out

    def _compare_switch(self, found: "_Switch") -> None:
        if not found.same:
            self._mark_unclean(found.project_id, "plugin switch differs from the mirror")

    def unclean(self) -> list[str]:
        """The projects whose last check was not clean, by ID."""
        with self._lock:
            return sorted(p for p, clean in self._clean.items() if not clean)

    # ---- the check ----------------------------------------------------------------------------

    def verify(self, reader: Reader, project_id: str) -> bool:
        """Run the check now, set the flag, log a change. True = clean. The triggers are looked
        for first (once for this call); a project is verified by one caller at a time."""
        self._check_triggers(reader)
        with self._project_lock(project_id):
            return self._verify(reader, project_id)

    def verify_all(self, reader: Reader) -> dict[str, bool]:
        """The start-up pass: the triggers once, then every project."""
        self._check_triggers(reader)
        out: dict[str, bool] = {}
        for r in reader.query("SELECT id FROM projects"):
            pid = str(r["id"])
            with self._project_lock(pid):
                out[pid] = self._verify(reader, pid)
        return out

    # ---- inside -------------------------------------------------------------------------------

    def _project_lock(self, project_id: str) -> threading.Lock:
        with self._lock:
            return self._project_locks.setdefault(project_id, threading.Lock())

    def _is_clean(self, reader: Reader, project_id: str) -> bool:
        with self._lock:
            seen = None if self._missing else self._clean.get(project_id, None)
            missing = bool(self._missing)
        if missing:
            return False  # one fact for the app: no project reads the table
        if seen is not None:
            return seen
        if isinstance(reader, (Tx, ReadTx)):
            # a transaction or a read window holds the database lock: waiting here for a project's
            # check lock could deadlock with a thread that holds that lock and waits for the
            # database. And a flag computed from uncommitted rows must not outlive a rollback. So a
            # project not yet known is read from the old tables (the old answer), and nothing is
            # published.
            return False
        with self._project_lock(project_id):  # two first reads: one check, the other waits
            with self._lock:
                seen = self._clean.get(project_id)
            if seen is not None:
                return seen
            # as `verify`: a project is never clean past a missing trigger
            self._check_triggers(reader)
            return self._verify(reader, project_id)

    def _check_triggers(self, reader: Reader) -> None:
        """Look for the twelve triggers. Missing: every flag is false and stays so while they are
        missing; found again: every flag is forgotten, so each project is checked afresh.

        The generation is taken BEFORE the query. A "missing" answer always applies. A "found"
        answer that would end a missing state (a recovery) applies only if no other check changed
        the state since this one started: otherwise a newer check knows more, and this one is
        dropped."""
        with self._lock:
            started = self._generation
        try:
            missing = missing_triggers(reader)
        except Exception:  # noqa: BLE001 - a check that fails is not clean
            log.exception("feature state: the trigger check failed")
            missing = ["check failed"]
        with self._lock:
            was = self._missing
            if not missing and was and self._generation != started:
                return  # a stale recovery: a newer check found a trigger missing
            self._missing = missing
            if missing or was:
                self._generation += 1  # a verify that started before this must not publish clean
            if missing:
                for pid in self._clean:
                    self._clean[pid] = False
            elif was:
                self._clean.clear()
            first = bool(missing) and not self._triggers_logged
            if missing:
                self._triggers_logged = True
        if first:
            log.error(
                "feature state triggers are missing, every project reads the old tables: %s",
                ", ".join(missing),
            )

    def _problems(self, reader: Reader, project_id: str) -> tuple[list[str], bool]:
        """(what differs, a plugin row has a built-in ID). Run twice when it finds a difference:
        a real drift is the same twice, a read torn by a write in between is not."""
        for _ in (1, 2):
            problems: list[str] = []
            reserved = False
            try:
                for c in compare(reader, project_id):
                    if c.problem == "reserved_plugin_id":
                        reserved = True
                    elif not c.same:
                        problems.append(_what(c))
            except Exception:  # noqa: BLE001 - a check that fails is not clean
                log.exception("feature state check failed for project %s", project_id)
                problems = ["check failed"]
            if not problems:
                break
        return problems, reserved

    def _verify(self, reader: Reader, project_id: str) -> bool:
        """The compare and the flag; the caller holds this project's lock."""
        with self._lock:
            missing = list(self._missing)
            generation = self._generation  # taken BEFORE the compare
        if missing:
            problems, reserved = ["triggers missing"], False
        else:
            problems, reserved = self._problems(reader, project_id)
        return self._set(project_id, problems, reserved, generation)

    def _mark_unclean(self, project_id: str, why: str) -> None:
        self._set(project_id, [why], False, None)

    def _set(
        self, project_id: str, problems: list[str], reserved: bool, generation: int | None
    ) -> bool:
        """Publish the result; True = the project is now clean. A clean result is published only
        if no global invalidation happened since the check started (`generation`) and no trigger
        is missing now: otherwise the flag stays not clean (triggers missing) or unknown (the
        triggers came back meanwhile), and the project is checked again."""
        clean = not problems
        with self._lock:
            before = self._clean.get(project_id)
            if clean and generation is not None and generation != self._generation:
                clean = False
                if not self._missing:  # the invalidation was a recovery: forget, check again
                    return False
                problems = ["triggers missing"]
            if clean and self._missing:
                clean, problems = False, ["triggers missing"]
            self._clean[project_id] = clean
            warn = reserved and project_id not in self._warned
            if warn:
                self._warned.add(project_id)
        if warn:
            log.warning("project %s: a plugin row has a built-in feature ID (ignored)", project_id)
        if not clean and before is not False and problems != ["triggers missing"]:
            log.error(
                "feature state of project %s is NOT clean, it reads the old tables: %s",
                project_id,
                ", ".join(problems),
            )
        elif clean and before is False:
            log.info("feature state of project %s is clean again", project_id)
        return clean
