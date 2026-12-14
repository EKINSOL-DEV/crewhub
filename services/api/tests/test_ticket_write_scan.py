"""CL-610 (ticket writes): a ticket's version is bumped in ONE place, `domain/ticket_write.change_ticket`.

A source scan (precedent: the body_revisions test that no other statement writes a description). The
hand-written bumps that are still to move are counted per file; a NEW one anywhere fails this, and each
PR that moves sites lowers the numbers. The scan reads text only, in the files directly under `domain/`.
It tolerates case and spacing (`update  tickets set ... VERSION=version+1`). It does NOT see: a statement
put together from variables or pieces, a quoted table name, a statement in a subfolder of `domain/`, in a
router, in `auth/`, in a script or in a `.sql` file. It is a tripwire for the common mistake (a new
hand-written bump next to the others), not a proof that no other road writes a version."""

import re
from pathlib import Path

DOMAIN = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops" / "domain"
BUMP = re.compile(
    r"UPDATE\s+tickets\s+SET(?:(?!UPDATE\s)[^;]){0,500}?version\s*=\s*version\s*\+\s*1", re.S | re.I
)
STILL_TO_MOVE = {  # file -> hand-written `UPDATE tickets ... version = version + 1` statements left
    "board.py": 1,  # the move: its SET names waiting_on_id so trg_tutorial_no_agent_update sees it
    "release_actions.py": 1,
}


def test_no_new_hand_written_version_bump_of_a_ticket() -> None:
    found = {p.name: len(BUMP.findall(p.read_text())) for p in sorted(DOMAIN.glob("*.py"))}
    found = {name: count for name, count in found.items() if count and name != "ticket_write.py"}
    assert found == STILL_TO_MOVE
    assert len(BUMP.findall((DOMAIN / "ticket_write.py").read_text())) == 1  # the one place
