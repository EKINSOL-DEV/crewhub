"""`GET /api/models` (CL-291): the bundled list of models per program (config/models.json)."""

from crewhub_loops.contracts.common import Response
from crewhub_loops.contracts.vocab import ProgramKind


class ModelOut(Response):
    kind: ProgramKind
    model: str
    label: str | None = None
    efforts: list[str]  # empty = the program takes none (opencode)


class ModelsResponse(Response):
    models: list[ModelOut]
