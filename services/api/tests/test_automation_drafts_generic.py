"""CL-783: an install seeds from config/generic, which holds no automation-drafts.json of its own. The draft rules are read from the
folder above it, as models, project types and ticket templates are, so the New project wizard of an install offers the generic rules."""

import json
from pathlib import Path

from crewhub_loops.domain import automation_drafts

CONFIG = Path(__file__).resolve().parents[3] / "config"


def test_an_install_offers_the_generic_draft_rules() -> None:
    generic = CONFIG / "generic"
    assert not (generic / automation_drafts.FILE).exists()  # no own file: the generic one above it
    shipped = json.loads((CONFIG / automation_drafts.FILE).read_text(encoding="utf-8"))
    names = [d["name"] for d in shipped["types"]["development"]["drafts"]]
    offered = automation_drafts.for_type(generic, "development")["drafts"]
    assert names and [d["name"] for d in offered] == names
