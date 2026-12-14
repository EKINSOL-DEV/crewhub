"""`GET /api/capacity`: the machine, the suggested limits, the limits and the live count (CL-88)."""

from crewhub_loops.contracts.common import Response


class CapacitySuggestion(Response):
    total: int
    project: int


class CapacityTotal(Response):
    limit: int | None  # null = no limit
    live: int
    unobserved: int  # of `live`: lanes without any observation, counted as live


class CapacityProject(Response):
    slug: str
    key: str
    name: str
    limit: int | None
    live: int


class CapacityResponse(Response):
    threads: int  # measured by the server
    suggestion: CapacitySuggestion
    total: CapacityTotal
    projects: list[CapacityProject]


class LimitsAgents(Response):
    limit: int | None
    live: int


class LimitsResponse(Response):
    """`GET /api/limits` (CL-118): what a lead checks before it starts a builder."""

    builders_per_lead: int | None  # null = no limit
    you_run: int | None  # live builders crewhub knows for the caller; null = it leads no project
    simultaneous_agents: LimitsAgents
