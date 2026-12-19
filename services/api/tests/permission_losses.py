"""CL-853 S1: the intentional-loss list, generated: for every caller kind and standing, each action
whose answer goes down from today's catalogue (`permission_check.decide`) to the proposed roles
(`decide_by_roles` with the seed mapping `permission_roles.roles_for`).

Deterministic (the catalogue's order, the standings' order below), in memory, no app. Existing and
planned actions are separate sections: a planned action has no road, so its loss is a loss of a
right on paper. The owner decides which losses to keep before S6's press; S5's report and the press
compare against this list.

`uv run python tests/permission_losses.py` prints the list as Markdown."""

from __future__ import annotations

from dataclasses import dataclass

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth import permission_check, permission_roles

RANK = {"deny": 0, "conditional": 1, "allow": 2}

# (label, kind, member, project_admin right): every standing the seed mapping tells apart (the
# right is granted without membership, `domain/rights.py`, so each agent kind appears with it)
STANDINGS: tuple[tuple[str, str, bool, bool], ...] = (
    ("member", "member", True, False),
    ("admin", "admin", True, False),
    ("designated_lead", "designated_lead", True, False),
    ("operator", "operator", True, False),
    ("router", "router", False, False),
    ("agent (member)", "agent", True, False),
    ("agent (not a member)", "agent", False, False),
    ("agent (member, project_admin right)", "agent", True, True),
    ("agent (not a member, project_admin right)", "agent", False, True),
    ("router (project_admin right)", "router", False, True),
    ("designated_lead (project_admin right)", "designated_lead", True, True),
    ("operator (project_admin right)", "operator", True, True),
    ("admin_key", "admin_key", False, False),
    ("builder", "builder", False, False),
    ("reader", "reader", False, False),
    ("service", "service", False, False),
    ("intake_person", "intake_person", False, False),
)


@dataclass(frozen=True)
class Loss:
    standing: str
    action: str
    today: str
    proposed: str
    note: str


def losses(*, planned: bool) -> list[Loss]:
    """The losses on existing actions (`planned=False`) or on planned ones (`planned=True`)."""
    out: list[Loss] = []
    for label, kind, member, right in STANDINGS:

        def roles_of(
            k: str, member: bool = member, right: bool = right
        ) -> tuple[permission_roles.Role, ...]:
            return permission_roles.roles_for(k, member=member, admin_right=right)

        for a in catalogue.ACTIONS:
            if (a.status == "planned") is not planned:
                continue
            today = permission_check.decide(a.id, (kind,)).outcome
            proposed = permission_check.decide_by_roles(a.id, (kind,), roles_of).outcome
            if RANK[proposed] < RANK[today]:
                out.append(Loss(label, a.id, today, proposed, a.note))
    return out


def render() -> str:
    def table(rows: list[Loss]) -> str:
        head = "| Caller (standing) | Action | Today | Proposed | What decides it today |\n"
        head += "|---|---|---|---|---|\n"
        return head + "".join(
            f"| {r.standing} | `{r.action}` | {r.today} | {r.proposed} | {r.note.replace('|', '/')} |\n"
            for r in rows
        )

    existing, planned = losses(planned=False), losses(planned=True)
    return (
        f"## Existing actions: {len(existing)} losses (per standing)\n\n{table(existing)}\n"
        f"## Planned actions (no road yet): {len(planned)} losses\n\n{table(planned)}"
    )


if __name__ == "__main__":
    print(render())
