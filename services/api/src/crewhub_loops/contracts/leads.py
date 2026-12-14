"""CL-530 part 2: a NEW lead, with its project, made from the web on a SERVER install.

The desktop's plan card and one-transaction click (`domain/desktop_lead.py`), plus the computer
that holds the project's folder and, optionally, a repo to clone.

    POST /api/leads/plan   O  the card: the fields as they will be written, the server's
                              problems (fixed words) and the digest the click carries.
                              Nothing is written.
    POST /api/leads        O  the owner's click: ONE transaction makes the project (bound to
                              the chosen computer), the lead's agent row, its lane and ONE
                              lead-start request. No key, nothing started.

O is the OWNER's signed-in session with an Origin (the click is the confirmation): an agent
key, a reader or another person is refused. The page then reads
`GET /api/agents/{lead}/start-request` for the start's fixed answer words.
"""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response
from crewhub_loops.contracts.desktop import LeadFields, LeadProblemWord


class StartFromIn(Request):
    """The GitHub repo the project starts from (CL-500): `owner/name` and an optional branch."""

    repo: Annotated[str, Field(min_length=3, max_length=141)]
    branch: Annotated[str, Field(min_length=1, max_length=200)] | None = None


class ServerLeadFields(LeadFields):
    """The desktop's fields plus, optionally, a repo to clone. CL-768 (one device): no computer is
    named; the lead runs on this install's own computer. The lead works in the project's root
    folder: `folder` and `rootFolder` are the same."""

    start_from: StartFromIn | None = None


class ServerLeadPlanOut(Response):
    fields: ServerLeadFields
    problems: list[LeadProblemWord]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    drafts: list[str] = []


class ServerLeadCreateIn(ServerLeadFields):
    plan_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
