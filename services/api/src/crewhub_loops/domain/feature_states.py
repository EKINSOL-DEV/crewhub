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

What is logged: one ERROR when a project goes from clean to not clean (its ID, the feature IDs and
the NAMES of the differing fields, never a value), one INFO when it is clean again, one ERROR when
a trigger is missing (then every project is not clean), one WARNING for a plugin row with a
built-in ID (it changes no screen). With triggers a not-clean project is a bug to fix, not a state
to live in; the log line is how it is seen. A check that fails is not clean (it fails closed).

The meaning of "on" is the one of the table (see `feature_state_store`). The default for a feature
never set (analysis 2.5) is NOT here: a feature with no row is absent, and the catalogue applies the
feature's default."""

import logging
import threading
from dataclasses import dataclass

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_state_compare import Comparison, compare
from crewhub_loops.domain.feature_state_legacy import read_legacy
from crewhub_loops.domain.feature_state_store import FeatureStateRow, missing_triggers, read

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
        self._triggers_logged = False
        self._lock = threading.Lock()

    # ---- the interface ------------------------------------------------------------------------

    def read(self, reader: Reader, project_id: str) -> dict[str, FeatureState]:
        """The project's decisions by feature ID; a feature never set is absent."""
        if self._is_clean(reader, project_id):
            plain = _plain(read(reader, project_id))
            if plain is not None:
                return plain
            self.verify(reader, project_id)  # the table changed under the flag: it says so now
        legacy, _ = read_legacy(reader, project_id)
        return _plain(legacy) or {}

    def get(self, reader: Reader, project_id: str, feature_id: str) -> FeatureState | None:
        return self.read(reader, project_id).get(feature_id)

    def unclean(self) -> list[str]:
        """The projects whose last check was not clean, by ID."""
        with self._lock:
            return sorted(p for p, clean in self._clean.items() if not clean)

    # ---- the check ----------------------------------------------------------------------------

    def verify(self, reader: Reader, project_id: str) -> bool:
        """Run the compare now, set the flag, log a change. True = clean."""
        problems: list[str] = []
        reserved = False
        try:
            if self._triggers_missing(reader):
                problems.append("triggers missing")
            for c in compare(reader, project_id):
                if c.problem == "reserved_plugin_id":
                    reserved = True
                elif not c.same:
                    problems.append(_what(c))
        except Exception:  # noqa: BLE001 - a check that fails is not clean
            log.exception("feature state check failed for project %s", project_id)
            problems.append("check failed")
        clean = not problems
        with self._lock:
            before = self._clean.get(project_id)
            self._clean[project_id] = clean
            warn = reserved and project_id not in self._warned
            if warn:
                self._warned.add(project_id)
        if warn:
            log.warning("project %s: a plugin row has a built-in feature ID (ignored)", project_id)
        if not clean and before is not False:
            log.error(
                "feature state of project %s is NOT clean, it reads the old tables: %s",
                project_id,
                ", ".join(problems),
            )
        elif clean and before is False:
            log.info("feature state of project %s is clean again", project_id)
        return clean

    def verify_all(self, reader: Reader) -> dict[str, bool]:
        """The start-up pass: every project."""
        return {
            str(r["id"]): self.verify(reader, str(r["id"]))
            for r in reader.query("SELECT id FROM projects")
        }

    # ---- inside -------------------------------------------------------------------------------

    def _is_clean(self, reader: Reader, project_id: str) -> bool:
        with self._lock:
            seen = self._clean.get(project_id)
        return self.verify(reader, project_id) if seen is None else seen

    def _triggers_missing(self, reader: Reader) -> bool:
        missing = missing_triggers(reader)
        if missing:
            with self._lock:
                first = not self._triggers_logged
                self._triggers_logged = True
            if first:
                log.error(
                    "feature state triggers are missing, every project reads the old tables: %s",
                    ", ".join(missing),
                )
        return bool(missing)
