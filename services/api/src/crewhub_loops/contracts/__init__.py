"""Pydantic DTOs for every request and response in PLAN §2, the event envelope and system comments.

The web's types are generated from them: `scripts/gen_types_ts.py` walks this package itself,
module by module.
"""

# Kept on purpose: other code reaches these as attributes of the package (contracts.tickets).
from crewhub_loops.contracts import (  # noqa: F401
    activity,
    agents,
    attachments,
    auth,
    capacity,
    comments,
    common,
    deliveries,
    deploys,
    dm,
    errors,
    events,
    grill,
    lanes,
    links,
    milestones,
    notifications,
    progress,
    project_links,
    projects,
    releases,
    repos,
    richtext,
    rules,
    sidebar,
    team,
    tickets,
    watchdog,
)
