"""CL-851 (6c): the one interface to a project's feature state. A caller asks for a project's state
by feature ID and gets `FeatureState` rows; it never learns which side answered.

Two sides sit behind it: the table (`feature_state_store`, migration 113, kept equal to the old
tables by triggers) and the legacy reader (`feature_state_legacy`, the four old sources). A project
is read from the table only while it is CLEAN: the compare of the two sides found every row the
same and none of the twelve triggers is missing. Otherwise that project reads the legacy side, so a
screen is never wrong because of a drifted table.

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

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_state_compare import Comparison, compare
from crewhub_loops.domain.feature_state_legacy import read_legacy
from crewhub_loops.domain.feature_state_store import (
    FeatureStateRow,
    missing_triggers,
    read_feature_rows,
    read_table,
)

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


def _fields(r: FeatureStateRow) -> tuple[bool, int, str, str]:
    assert r.enabled is not None  # the caller checked it is plain
    return (r.enabled, r.revision, r.updated_by, r.updated_at)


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

    def enabled_in(
        self, reader: Reader, feature_id: str, limit: int
    ) -> list[tuple[str, FeatureState]]:
        """The live (not archived) projects where `feature_id` is ON, by project ID, at most
        `limit`, with the state. Same answer as `read` project by project: a clean project from the
        table (one query for the feature's rows), a project that is not clean from the old tables
        (one reading of that project, only for this ID). A feature with no row is not on here (the
        default of a built-in is the catalogue's, as for `read`)."""
        if limit <= 0:
            return []
        live = [
            str(r["id"])
            for r in reader.query("SELECT id FROM projects WHERE archived_at IS NULL ORDER BY id")
        ]
        rows: dict[str, FeatureStateRow] | None = None
        out: list[tuple[str, FeatureState]] = []
        for project_id in live:
            state: FeatureState | None
            if self._is_clean(reader, project_id):
                if rows is None:
                    rows = read_feature_rows(reader, feature_id)
                row = rows.get(project_id)
                if row is not None and row.enabled is None:
                    self._mark_unclean(project_id, "a table row is not plain")
                    state = self.get(reader, project_id, feature_id, {feature_id})
                else:
                    state = None if row is None else FeatureState(*_fields(row))
            else:
                state = self.get(reader, project_id, feature_id, {feature_id})
            if state is not None and state.enabled:
                out.append((project_id, state))
                if len(out) == limit:
                    break
        return out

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
