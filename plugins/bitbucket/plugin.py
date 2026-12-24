"""The Bitbucket plugin (CL-259 step 5, piece C): the open pull requests of ONE repository per
project, read on THIS computer (CL-768: crewhub runs on one device) by Atlassian's `twg` with the
login signed in there. The plugin is only a proxy: it asks this computer for the core's fixed task
`twg.bitbucket.prs` (`ctx.host_task`), keeps the reduced answer that comes back later, and shows
it. It declares no secret and no outside host, never sees twg's token, and writes nothing to
Bitbucket or to a ticket.

- every route has the project in its path (`/projects/{slug}/...`), so the core's switch applies
  (409 `plugin_off`), also for this computer's twg state;
- a human ADMIN couples a project; everyone else who may open the tab reads. There is no machine to
  pick: `p_bitbucket_machine` (an applied migration) is no longer read or written;
- the kept answer and the last word are PER PROJECT: a project never sees another's list, not even
  through `busy`."""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field

from crewhub_loops.api.errors import ApiError

TASK = "twg.bitbucket.prs"
NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,61}$"  # the core's rule for a workspace and a repo
STALE = timedelta(seconds=30)  # the kept answer is asked again when it is older than this
REFRESH_GAP = timedelta(seconds=5)  # a refresh by hand is not sent twice within this


class RepoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: str = Field(pattern=NAME)
    repo: str = Field(pattern=NAME)


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def register(ctx: Any) -> None:
    def project_id(slug: str) -> str:
        return str(ctx.project(slug)["id"])

    def require_admin(principal: Any) -> None:
        if not principal.is_admin:
            raise ApiError("forbidden", "Only an admin can change this")

    def this() -> dict[str, Any] | None:
        """This computer's twg state, or None when crewhub cannot ask this computer."""
        here = ctx.this_machine()
        return None if here is None else {"twgInstalled": here.twg_installed}

    def repo_of(pid: str) -> dict[str, str] | None:
        row = ctx.read.query_one(
            "SELECT workspace, repo FROM p_bitbucket_repos WHERE project_id = ?", (pid,)
        )
        return None if row is None else {"workspace": row["workspace"], "repo": row["repo"]}

    def last_of(pid: str) -> Any:
        return ctx.read.query_one("SELECT * FROM p_bitbucket_last WHERE project_id = ?", (pid,))

    def save_last(pid: str, **fields: Any) -> None:
        columns = ["task_id", "asked_at", "kept_result", "kept_at", "last_word", "last_word_at"]
        current = last_of(pid)
        merged = {c: (None if current is None else current[c]) for c in columns}
        merged.update(fields)
        with ctx.write() as tx:
            tx.execute(
                "INSERT INTO p_bitbucket_last"
                " (project_id, task_id, asked_at, kept_result, kept_at, last_word, last_word_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (project_id) DO UPDATE SET task_id = excluded.task_id,"
                " asked_at = excluded.asked_at, kept_result = excluded.kept_result,"
                " kept_at = excluded.kept_at, last_word = excluded.last_word,"
                " last_word_at = excluded.last_word_at",
                (pid, *(merged[c] for c in columns)),
            )

    def collect(pid: str) -> bool:
        """The answer of the task this project asked, when it has come: kept (`ok`) or just its
        word. True while the task is still open."""
        last = last_of(pid)
        if last is None or not last["task_id"]:
            return False
        found = ctx.host_task_result(last["task_id"])
        if found is None:
            save_last(pid, task_id=None)
            return False
        if found["state"] != "answered":
            return True
        if found["answer"] == "ok" and found["result"] is not None:
            save_last(
                pid,
                task_id=None,
                kept_result=json.dumps(found["result"], separators=(",", ":")),
                kept_at=found["answered_at"],
                last_word="ok",
                last_word_at=found["answered_at"],
            )
        else:
            save_last(
                pid, task_id=None, last_word=found["answer"], last_word_at=found["answered_at"]
            )
        return False

    def view(pid: str, *, busy: bool, open_task: bool) -> dict[str, Any]:
        here = this()
        last = last_of(pid)
        kept = (
            None if last is None or last["kept_result"] is None else json.loads(last["kept_result"])
        )
        return {
            "coupled": repo_of(pid) is not None,
            "thisComputer": here,
            "pullRequests": None if kept is None else kept.get("pullRequests", []),
            "keptAt": None if last is None else last["kept_at"],
            "lastWord": None if last is None else last["last_word"],
            "lastWordAt": None if last is None else last["last_word_at"],
            "taskOpen": open_task,
            "busy": busy,
        }

    def ask_if_due(pid: str, principal: Any, *, force: bool) -> tuple[bool, bool]:
        """(a task of THIS project is open, this computer is busy with another repository). Asks a
        new task when the project is coupled, crewhub can ask this computer, twg is not known
        to be missing, nothing of this project is open, and the last ask or answer is older than
        the gap (30 s; 5 s for a refresh by hand)."""
        if collect(pid):
            return True, False
        here, repo = this(), repo_of(pid)
        if here is None or repo is None or here["twgInstalled"] is False:
            return False, False
        last = last_of(pid)
        newest = (
            max(
                (
                    t
                    for t in (
                        _when(last["kept_at"]),
                        _when(last["last_word_at"]),
                        _when(last["asked_at"]),
                    )
                    if t is not None
                ),
                default=None,
            )
            if last is not None
            else None
        )
        gap = REFRESH_GAP if force else STALE
        if newest is not None and datetime.now(UTC) - newest < gap:
            return False, False
        try:
            task = ctx.host_task(TASK, repo, asked_by=principal)
        except ApiError:
            return False, False
        if (
            task["values"] != repo
        ):  # the one open task of this plugin on this computer is for ANOTHER repository
            return False, True
        save_last(pid, task_id=task["id"], asked_at=task["requested_at"])
        return True, False

    @ctx.router.get("/projects/{slug}/repo")
    def read_repo(slug: str) -> dict[str, Any]:
        return {"repo": repo_of(project_id(slug))}

    @ctx.router.put("/projects/{slug}/repo")
    def write_repo(
        slug: str, body: RepoIn, principal: Annotated[Any, Depends(ctx.person)]
    ) -> dict[str, Any]:
        require_admin(principal)
        pid = project_id(slug)
        ctx.active_project(pid)
        with ctx.write() as tx:
            tx.ask(principal.id, "project.repos", pid)  # beside `require_admin`, not instead of it
            tx.execute(
                "INSERT INTO p_bitbucket_repos"
                " (project_id, workspace, repo, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (project_id) DO UPDATE SET workspace = excluded.workspace,"
                " repo = excluded.repo, updated_at = excluded.updated_at,"
                " updated_by = excluded.updated_by",
                (pid, body.workspace, body.repo, ctx.now(), principal.id),
            )
            # a new repository: what was kept belongs to the old one
            tx.execute("DELETE FROM p_bitbucket_last WHERE project_id = ?", (pid,))
        return {"repo": repo_of(pid)}

    @ctx.router.get("/projects/{slug}/machine")
    def read_machine(slug: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, Any]:
        """This computer's twg state for everyone, and whether the caller may change the settings
        (CL-768: no list of computers, no id, no label)."""
        project_id(slug)
        return {"thisComputer": this(), "canChange": bool(principal.is_admin)}

    @ctx.router.get("/projects/{slug}/pull-requests")
    def read_pull_requests(
        slug: str, principal: Annotated[Any, Depends(ctx.person)]
    ) -> dict[str, Any]:
        pid = project_id(slug)
        open_task, busy = ask_if_due(pid, principal, force=False)
        return view(pid, busy=busy, open_task=open_task)

    @ctx.router.post("/projects/{slug}/refresh")
    def refresh(slug: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, Any]:
        pid = project_id(slug)
        open_task, busy = ask_if_due(pid, principal, force=True)
        return view(pid, busy=busy, open_task=open_task)
