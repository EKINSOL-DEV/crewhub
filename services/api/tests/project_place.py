"""An account's place in a project, given and taken by the app's own routes. A new installation starts
with the project roles on: a row written straight into the database gives nobody a role."""

from typing import Any


def member(owner: Any, agent: str, project: str = "crewhub-loops", **kw: Any) -> None:
    """The owner makes the agent a member (Settings > Agents). `owner`: a client that is the owner."""
    added = owner.put(f"/api/agents/{agent}/projects/{project}", **kw)
    assert added.status_code == 200, added.text


def role(owner: Any, change: str, name: str, who: str, project: str, **kw: Any) -> None:
    """The owner gives or takes one role on the roles page (`change`: give or take)."""
    url, body = f"/api/projects/{project}/access/{who}/roles", {"change": change, "role": name}
    seen = owner.post(f"{url}/preview", json=body, **kw)
    assert seen.status_code == 200, seen.text
    done = owner.post(url, json={**body, "hash": seen.json()["hash"]}, **kw)
    assert done.status_code == 200, done.text
