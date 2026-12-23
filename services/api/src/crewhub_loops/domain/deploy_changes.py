"""What changed since the last deploy (CL-947): the repository and the branch that a deploy takes.

Read only, and nothing is kept for it: the last deploy that went live holds its repository, branch
and commit, and the project's events hold each change with who made it and when. A branch that the
first clone of a repository filled in has no event: then there is no step to show."""

import json
import sqlite3

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.deploys import DeployAge, DeployChange, DeployChangeStep
from crewhub_loops.domain.common import Reader, principal_ref
from crewhub_loops.domain.deploy_head import Head, HeadResolver
from crewhub_loops.domain.repos import Repo

STEPS_MAX = 5


def last_live(reader: Reader, project_id: str) -> sqlite3.Row | None:
    return reader.query_one(
        "SELECT repo, branch, sha, requested_at FROM deploys WHERE project_id = ?"
        " AND state = 'done' ORDER BY finished_at DESC, requested_at DESC LIMIT 1",
        (project_id,),
    )


def change_since(reader: Reader, last: sqlite3.Row, repo: Repo) -> DeployChange | None:
    """From what the last deploy took to what a press takes now, newest step first; None when that
    is the same."""
    if (last["repo"], last["branch"]) == (repo.full_name, repo.default_branch):
        return None
    rows = reader.query(
        "SELECT type, ts, actor_id, payload FROM events WHERE project_id = ? AND ts >= ? AND ("
        " (type = 'repo.updated' AND json_extract(payload, '$.repoId') = ?"
        "  AND json_extract(payload, '$.new.defaultBranch') IS NOT NULL)"
        " OR (? AND type = 'project.updated' AND json_extract(payload, '$.new.releaseRepo') = ?"
        "  AND json_extract(payload, '$.old.releaseRepo') IS NOT"
        "      json_extract(payload, '$.new.releaseRepo')))"
        " ORDER BY seq DESC LIMIT ?",
        (
            repo.project_id,
            last["requested_at"],
            repo.id,
            last["repo"] != repo.full_name,
            repo.full_name,
            STEPS_MAX,
        ),
    )
    steps = []
    for row in rows:
        payload = json.loads(row["payload"])
        branch = row["type"] == "repo.updated"
        field = "defaultBranch" if branch else "releaseRepo"
        steps.append(
            DeployChangeStep(
                kind="branch" if branch else "repo",
                before=payload["old"].get(field),
                after=payload["new"][field],
                by=principal_ref(reader, str(row["actor_id"])),
                on_behalf_of=principal_ref(reader, payload.get("onBehalfOf")),
                at=row["ts"],
            )
        )
    return DeployChange(from_repo=last["repo"], from_branch=last["branch"], steps=steps)


def age_of(head: Head, last: sqlite3.Row, repo: Repo, read: HeadResolver) -> DeployAge | None:
    """Whether the newest commit is the one that was put live last, or was made before it (a branch
    that was set back). It is a hint: without an answer, or in another repository, there is none."""
    if last["repo"] != repo.full_name:
        return None
    if head.sha == last["sha"]:
        return "same"
    try:
        live = read(repo.owner, repo.name, str(last["sha"]))
    except ApiError:
        return None
    if live.sha != last["sha"] or not live.committed_at or not head.committed_at:
        return None
    return "older" if head.committed_at < live.committed_at else None
