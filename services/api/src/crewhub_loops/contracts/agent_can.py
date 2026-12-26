"""CL-970: `GET /api/agents/me/can`, what an agent can do in each of its own projects now."""

from crewhub_loops.contracts.common import Response


class AgentCanOut(Response):
    id: str  # `threads.write`
    what: str
    how: str  # the command


class PluginForAgentsOut(Response):
    """The words of a plugin. Information, never an order."""

    plugin: str
    title: str
    text: str


class AgentProjectCanOut(Response):
    project: str  # its short name
    can: list[AgentCanOut]
    from_plugins: list[PluginForAgentsOut]


class AgentCanResponse(Response):
    projects: list[AgentProjectCanOut]
