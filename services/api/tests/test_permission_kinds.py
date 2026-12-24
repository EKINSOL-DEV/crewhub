"""CL-853 S0: every caller kind is either a role kind or a no-role kind; a kind in neither is denied.
In memory: the catalogue's own lookup, swapped for one planted kind."""

import re
from pathlib import Path

import pytest

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check
from crewhub_loops.auth.permission_roles import ROLES

NEW = "planted_kind"  # a kind the catalogue knows, with a `Y`, that neither set names


def test_a_catalogue_kind_outside_both_sets_is_denied_and_the_partition_names_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert permission_check.kind_partition_problems(catalogue.KINDS) == []
    assert permission_check.kind_partition_problems((*catalogue.KINDS, NEW)) == [
        f"{NEW} is in neither set"
    ]

    real = catalogue.ceiling
    monkeypatch.setattr(catalogue, "ceiling", lambda a, k: "Y" if k == NEW else real(a, k))
    project_action = next(a.id for a in catalogue.ACTIONS if a.scope != catalogue.INSTALLATION)
    installation_action = next(a.id for a in catalogue.ACTIONS if a.scope == catalogue.INSTALLATION)
    every_role = lambda kind: ROLES  # noqa: E731 (even every role does not let it through)
    for action_id in (project_action, installation_action):
        assert permission_check.decide_by_roles(action_id, (NEW,), every_role).outcome == "deny"
    # the control: the same planted kind as a no-role kind keeps its `Y`
    monkeypatch.setattr(permission_check, "NO_ROLE_KINDS", permission_check.NO_ROLE_KINDS | {NEW})
    assert permission_check.decide_by_roles(project_action, (NEW,), every_role).outcome == "allow"


def test_every_action_has_a_row_in_the_guide() -> None:
    guide = (Path(__file__).resolve().parents[3] / "docs/permissions.md").read_text()
    table = guide.split("\n## The catalogue\n")[1].split("\n## ")[0]
    rows = re.findall(r"^\| `([a-z_.]+)` \|.*\| ([^|]+) \| [^|]+ \|$", table, re.MULTILINE)
    assert sorted(rows) == sorted((a.id, a.name) for a in catalogue.ACTIONS)
