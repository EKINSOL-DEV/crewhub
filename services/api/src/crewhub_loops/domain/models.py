"""The bundled model list (CL-291): the `models` array of `config/models.json`, a help for
choosing and never a whitelist.

The CLI reads the same file from the repo; the server reads it from its config folder (the folder
above it for the generic install, whose `config_dir` is `.../config/generic`). A missing,
unreadable or odd file is an empty list, never an error; an entry that is not plain is left out.
Only `kind`, `model`, `label` and `efforts` leave, nothing else of the file.
"""

import json
import re
from pathlib import Path
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.models import ModelOut
from crewhub_loops.domain import agent_validation as rules

FILE = "models.json"
# CL-676: what the web offers for a model the list does not hold when the program has no listed
# model at all (`DEFAULT_EFFORTS` in apps/web/src/components/settings/projects/leadFields.ts); the
# shared case fixture keeps the two equal
DEFAULT_EFFORTS = ("low", "medium", "high", "xhigh", "max")
KINDS = ("claude", "codex", "opencode")
_TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,79}")
MAX_ENTRIES = 500


def _entry(raw: Any) -> ModelOut | None:
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None
    model, label, efforts = raw.get("model"), raw.get("label"), raw.get("efforts", [])
    if not isinstance(model, str) or _TEXT.fullmatch(model) is None:
        return None
    if not isinstance(efforts, list) or not all(
        isinstance(e, str) and rules.LANE_EFFORT_RE.fullmatch(e) for e in efforts
    ):
        return None
    if not isinstance(label, str) or not 0 < len(label) <= 80 or not label.isprintable():
        label = None
    return ModelOut(kind=raw["kind"], model=model, label=label, efforts=efforts)


def read_models(config_dir: Path) -> list[ModelOut]:
    candidates = [config_dir / FILE]
    if config_dir.name == "generic":
        candidates.append(config_dir.parent / FILE)
    for path in candidates:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries = raw.get("models") if isinstance(raw, dict) else None
        if not isinstance(entries, list):
            continue
        found = (_entry(item) for item in entries[:MAX_ENTRIES])
        return [item for item in found if item is not None]
    return []


def efforts_offered(models: list[ModelOut], kind: str, model: str) -> list[str] | None:
    """CL-676: the efforts a form offers for this program and model: the web's `effortsOf`
    (leadFields.ts), case for case and in its order. opencode: None; a model the list holds: its own
    efforts (None when it names none); a model it does not hold: the union of the efforts the
    program's listed models name, in their order; and when the program has no listed model:
    `DEFAULT_EFFORTS`. None means the form names no effort (it sends `medium`). A test runs both
    over ONE case fixture (apps/web/src/components/settings/projects/effortsOf.cases.json)."""
    if kind == "opencode":
        return None
    mine = [m for m in models if m.kind == kind]
    own = next((m.efforts for m in mine if m.model == model), None)
    if own is not None:
        return list(own) or None
    union = list(dict.fromkeys(e for m in mine for e in m.efforts))
    return union or list(DEFAULT_EFFORTS)


def check_effort(models: list[ModelOut], kind: str, model: str, effort: str) -> None:
    """CL-676: an effort a start may take for this program and model: one of `efforts_offered`,
    else 400 `effort_not_offered` with the list; where the form names none (opencode, a listed
    model without efforts) the lane write's closed words (`validate_effort`: the form sends
    `medium`). Never a free word. Meant for every start road that takes a program, a model and an
    effort from a form (today the desktop assistant; CL-665 joins the new-lead road and the lane
    model write)."""
    offered = efforts_offered(models, kind, model)
    if offered is None:
        rules.validate_effort(effort)
        return
    if effort not in offered:
        listed = f"{', '.join(offered[:-1])} or {offered[-1]}" if len(offered) > 1 else offered[0]
        raise ApiError(
            "effort_not_offered",
            f"{model} takes the effort {listed}",
            {"field": "effort", "offered": offered},
            status=400,
        )
