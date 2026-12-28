"""CL-970: what can this agent do here? It holds no rule: each card asks what its real request asks.

First the door of that route (`scoped_principal`, `write_boundary`), as the same caller with the
same key; then the first questions of the feature. The real request decides again.

Nothing is saved or counted, and nobody is woken. When the roles of an agent cannot be read, the
server remembers that in memory to look again, as with every page. Off, not allowed, not there and
a fault all leave a card out, without a word about it in the answer."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace

from fastapi import Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.ordinary_read import asked_as
from crewhub_loops.api.routers.threads import installed as threads_installed
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, current_principal, scoped_principal
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.agent_can import (
    AgentCanOut,
    AgentCanResponse,
    AgentProjectCanOut,
    PluginForAgentsOut,
)
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import project_access, threads
from crewhub_loops.domain.features import write_boundary_mode
from crewhub_loops.plugins.loader import switched_on

log = logging.getLogger(__name__)

# The codes of an ordinary no to a card. Everything else, also a code that is new here, is a fault.
PLAIN_NO = frozenset({"feature_off", "forbidden", "not_a_member", "not_found", "wake_not_allowed"})


@dataclass(frozen=True)
class Card:
    id: str
    what: str
    how: str  # `{project}` is the short name of the project
    method: str
    route: str
    installed: Callable[[AppState], None]
    ask: Callable[[ReadTx, Principal, str], None]  # raises the refusal of the real request


# Five texts say that this list is about Threads only. Another card changes them too:
# docs/external-bot.md, docs/integrators/cli.md, docs/integrators/read-model.md,
# skills/crewhub-project-lead/SKILL.md and the help of `crewhub can` in clients/crewhub.py.
CARDS = (
    Card(
        "threads.read",
        "Read what people write in Threads.",
        "crewhub thread list --project {project} --unread",
        "GET",
        "/api/threads",
        threads_installed,
        threads.ask_read,
    ),
    Card(
        "threads.write",
        "Answer in a thread.",
        'crewhub thread reply ID --body "..." --client-id ID',
        "POST",
        "/api/projects/{slug}/threads",
        threads_installed,
        threads.ask_write,
    ),
)


def _door(
    request: Request, state: AppState, principal: Principal, card: Card, project: str
) -> None:
    params = {"slug": project} if "{slug}" in card.route else {}
    asked = asked_as(request, principal, card.method, card.route, params)
    caller = scoped_principal(asked, current_principal(asked))
    if card.method == "GET":  # the boundary is about writes
        return
    # Not readable is a no for every write, and here before anything would note it in the counts.
    if not project_access.readable(state.db):
        raise project_access.SwitchUnreadableError
    write_boundary_mode(state.db, owner_user_id=state.settings.owner_user_id)
    # No services, so no recorder: a question is no attempt.
    bare = SimpleNamespace(db=state.db, settings=state.settings, services={})
    asked.scope["app"] = SimpleNamespace(state=SimpleNamespace(chl=bare))
    write_boundary(asked, caller)


def _open(
    request: Request, state: AppState, principal: Principal, card: Card, project_id: str, slug: str
) -> bool:
    try:
        _door(request, state, principal, card, slug)
        card.installed(state)
        with state.db.reading() as reader:
            card.ask(reader, principal, project_id)
    except Exception as exc:  # noqa: BLE001 - every no and every fault leaves it out
        if isinstance(exc, ApiError) and exc.code in PLAIN_NO:
            log.debug("%s is left out: %s", card.id, type(exc).__name__)
        else:
            log.info("%s is left out: %s", card.id, type(exc).__name__)
        return False
    return True


def _from_plugins(state: AppState, project_id: str) -> list[PluginForAgentsOut]:
    registry = state.services.get("plugins")
    if not project_access.readable(state.db):  # some plugins ask the roles whether they are on
        return []
    reviewed = [item.current_review() for item in registry.list()] if registry is not None else []
    return [
        PluginForAgentsOut(plugin=p.id, title=p.title, text=p.for_agents)
        for p in reviewed
        if p is not None and p.for_agents and switched_on(state, project_id, p.id)
    ]


def answer(request: Request, state: AppState, principal: Principal) -> AgentCanResponse:
    """Only the projects it is a member or the lead of: about others it says nothing at all."""
    own = state.db.query(
        "SELECT id, slug FROM projects WHERE archived_at IS NULL AND (lead_id = :who OR id IN"
        " (SELECT project_id FROM agent_projects WHERE agent_id = :who)) ORDER BY slug",
        {"who": principal.id},
    )
    return AgentCanResponse(
        projects=[
            AgentProjectCanOut(
                project=row["slug"],
                can=[
                    AgentCanOut(id=c.id, what=c.what, how=c.how.replace("{project}", row["slug"]))
                    for c in CARDS
                    if _open(request, state, principal, c, str(row["id"]), str(row["slug"]))
                ],
                from_plugins=_from_plugins(state, str(row["id"])),
            )
            for row in own
        ]
    )
