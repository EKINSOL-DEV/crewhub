"""CL-851 (6a, 6b, 6c): the legacy side against the table side, for one project. Read-only and
pure apart from the two reads in `compare`. `feature_states.FeatureStateStore` runs it (at start,
for a project it has not seen, and after a write of the one write route) and keeps the result as
a per-project clean flag; nothing runs it on a read.

The LEGACY side is `feature_state_legacy.read_legacy` (the old readers of the four sources); the
TABLE side is `feature_state_store.read_table` (`project_feature_state`, migration 113).

A row differs when its value, revision, actor or time differs, or when only one side has it. A
plugin row whose ID is one the catalogue uses for something else (`reserved_ids()`, the loader's
own set) is reported as `problem="reserved_plugin_id"` and never merged into that entry: the
plugin loader refuses such a plugin, and migration 113 skips such a row.

WHEN THESE TWO FILES GO: delete `feature_state_compare.py` AND `feature_state_legacy.py` together
(the store then keeps only its table side) when no code writes the four old tables for feature
state any more (after the engines move to the store, steps 14 to 17, and before step 18 retires the
adapters), and the compare has been clean for one full release cycle. Until then it is the only net
for drift between two writers of truth, and deleting it would remove that net, not simplify."""

from dataclasses import dataclass

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_inventory import BUILT_IN
from crewhub_loops.domain.feature_state_legacy import read_legacy
from crewhub_loops.domain.feature_state_store import FeatureStateRow, read_table


@dataclass(frozen=True)
class Comparison:
    feature_id: str
    old: FeatureStateRow | None
    new: FeatureStateRow | None
    problem: str | None = None

    @property
    def same(self) -> bool:
        return self.problem is None and self.old == self.new


def compare(reader: Reader, project_id: str) -> list[Comparison]:
    """One row per feature ID that either side has, in ID order."""
    old, reserved = read_legacy(reader, project_id)
    return diff(old, reserved, read_table(reader, project_id))


def diff(
    old: dict[str, FeatureStateRow], reserved: list[str], new: dict[str, FeatureStateRow]
) -> list[Comparison]:
    """The pure part: the two sides already read."""
    # an ID that only a reserved plugin row holds is reported once, as the problem it is. A built-in
    # ID is ALWAYS compared: a reserved plugin row never makes a built-in's drift look clean
    ids = [i for i in old.keys() | new.keys() if i in old or i in BUILT_IN or i not in reserved]
    rows = [Comparison(i, old.get(i), new.get(i)) for i in ids]
    rows += [Comparison(i, None, new.get(i), "reserved_plugin_id") for i in reserved]
    return sorted(rows, key=lambda c: (c.feature_id, c.problem or ""))
