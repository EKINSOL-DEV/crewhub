"""The CLOSED list of host tasks (CL-259 step 5): what a plugin may ask the machine to do, and the
rules for a task's values and its answer. A task is a NAME the core knows; the
command that runs it is built in the CLI's own code (`clients/crewhub.py`) and nowhere else. A
plugin can add nothing to this list, and can never name a command, a path or an
argument: it passes a name and the values this module checks.

`twg.bitbucket.prs` (version 1): the open pull requests of ONE Bitbucket repository, read by `twg`
on the machine with the person's own login. The machine reduces Atlassian's
answer before it is sent; the server parses the reduced answer again and stores only that.

CL-501: `git.gh.commits`, `git.gh.prs`, `git.gh.issues` and `git.gh.rate` (version 1), and
CL-521's `git.gh.search`: the same
road for GitHub, read by `gh` on the machine with the person's own login. Read-only: the server
never calls GitHub and holds no token. A value is a checked owner, repo, branch or page and
nothing else; a link in an answer must name the SAME owner and repo the task asked about.

CL-529: `git.clone` (version 1), asked only by the CORE (`CORE_ONLY_TASKS`) on the owner's click on
"Clone now": the owner, repo, branch and folder come from the project's start row and root folder,
never from a request body. The only task that WRITES on the machine; its engine is the CLI's own
`clone_checkout`."""

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.host_tasks import (
    CloneV1,
    CommitsV1,
    GhStatusV1,
    IssuesV1,
    PullRequestsGhV1,
    PullRequestsV1,
    RateV1,
    SearchV1,
)
from crewhub_loops.domain.repos import NAME_RE, OWNER_RE
from crewhub_loops.ids import PROJECT_SLUG_RE

NAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,61}$"
)  # first sign a letter or digit: a value is never read as a flag


def _bitbucket_values(values: dict[str, Any]) -> dict[str, str]:
    if set(values) != {"workspace", "repo"}:
        raise ApiError(
            "validation_error", "This task takes a workspace and a repo, and nothing else"
        )
    out: dict[str, str] = {}
    for key in ("workspace", "repo"):
        value = values[key]
        if not isinstance(value, str) or NAME.fullmatch(value) is None:
            raise ApiError(
                "validation_error", f"The {key} is a plain name (letters, digits, . _ -)"
            )
        out[key] = value
    return out


# Tasks the CORE asks for itself; a plugin can never declare or ask one, and no plugin may take
# the id the core asks under
CORE_PLUGIN = "crewhub-core"
CORE_ONLY_TASKS = frozenset({"git.clone"})


@dataclass(frozen=True)
class HostTaskDef:
    version: int
    check_values: Callable[[dict[str, Any]], dict[str, str]]
    # the strict parse of an `ok` answer's result against the task's own values; raises ValueError
    check_result: Callable[[Any, dict[str, str]], dict[str, Any]]


def _pull_requests(result: Any, values: dict[str, str]) -> dict[str, Any]:
    return PullRequestsV1.model_validate(result).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )


# -- CL-501: GitHub ------------------------------------------------------------------------
# Each value is checked by a FULL match; the first sign of owner and branch is a letter or a
# digit and no value holds a character that could end an argument or a query, so a value is
# never read as a flag. The machine checks the same rules again (`clients/crewhub.py`, `gh_*`).
GH_OWNER = OWNER_RE  # 1-39, no hyphen at either end (domain/repos.py)
GH_REPO = NAME_RE  # not `.`, `..`, nor a name that starts with `-` (domain/repos.py)
GH_BRANCH = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}"
)  # narrower than `domain.repos.branch_ok`, on purpose
GH_PAGE = re.compile(r"[1-9]|1[0-9]|20")
# CL-521: a ticket key (`CL-497`, a subtask `AP-214.1`): a letter first, then the project's own
# shape; nothing that could end a query or start a flag
GH_KEY = re.compile(r"[A-Za-z][A-Za-z0-9]{1,7}-[0-9]{1,9}(?:\.[0-9]{1,4})?")


def gh_repo_ok(repo: str) -> bool:
    return GH_REPO.fullmatch(repo) is not None and repo not in (".", "..") and repo[0] != "-"


def gh_branch_ok(branch: str) -> bool:
    """The rules of `git check-ref-format --branch` inside the narrower character set above:
    no `..` or `//`, no trailing `.` or `/`, no `.lock` ending, no component that starts with
    `.` or ends in `.lock`."""
    if GH_BRANCH.fullmatch(branch) is None:
        return False
    if ".." in branch or "//" in branch or branch[-1] in "./" or branch.endswith(".lock"):
        return False
    return not any(p.startswith(".") or p.endswith(".lock") for p in branch.split("/"))


def _gh_values(keys: set[str]) -> Callable[[dict[str, Any]], dict[str, str]]:
    def check(values: dict[str, Any]) -> dict[str, str]:
        if set(values) != keys:
            raise ApiError(
                "validation_error",
                "This task takes "
                + (", ".join(sorted(keys)) or "no values")
                + ", and nothing else",
            )
        out: dict[str, str] = {}
        for key in sorted(keys):
            value = values[key]
            ok = isinstance(value, str) and (
                (key == "owner" and GH_OWNER.fullmatch(value) is not None)
                or (key == "repo" and gh_repo_ok(value))
                or (key == "branch" and gh_branch_ok(value))
                or (key == "page" and GH_PAGE.fullmatch(value) is not None)
                or (key == "key" and GH_KEY.fullmatch(value) is not None)
            )
            if not ok:
                raise ApiError("validation_error", f"The {key} is not a valid GitHub {key}")
            out[key] = value
        return out

    return check


def _urls_name(result: dict[str, Any], values: dict[str, str], kind: str, rows: str) -> None:
    """Every link names the task's own owner and repo and the kind of thing the task lists (a
    commit, a pull request, an issue): a result that points anywhere else is refused whole."""
    prefix = f"https://github.com/{values['owner']}/{values['repo']}/{kind}/".casefold()
    for row in result.get(rows, []):
        url = row.get("url")
        if url is not None and not url.casefold().startswith(prefix):
            raise ValueError("a link names another repository or kind than the task asked for")


def _gh_list(model: Any, rows: str, kind: str) -> Callable[[Any, dict[str, str]], dict[str, Any]]:
    def check(result: Any, values: dict[str, str]) -> dict[str, Any]:
        if (
            isinstance(result, dict) and "status" in result
        ):  # a condition, not a list: nothing else with it
            return GhStatusV1.model_validate(result).model_dump(mode="json", exclude_none=True)
        done: dict[str, Any] = model.model_validate(result).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
        _urls_name(done, values, kind, rows)
        return done

    return check


def _gh_rate(result: Any, values: dict[str, str]) -> dict[str, Any]:
    if isinstance(result, dict) and "status" in result:
        return GhStatusV1.model_validate(result).model_dump(mode="json", exclude_none=True)
    return RateV1.model_validate(result).model_dump(mode="json", exclude_none=True)


def _gh_search(result: Any, values: dict[str, str]) -> dict[str, Any]:
    """`git.gh.search`: a condition (`no_gh`), or the commits and pull requests that name the key;
    every link names the task's own owner and repo and the right kind, or the whole answer is
    refused."""
    if isinstance(result, dict) and "status" in result:
        return GhStatusV1.model_validate(result).model_dump(mode="json", exclude_none=True)
    done: dict[str, Any] = SearchV1.model_validate(result).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )
    _urls_name(done, values, "commit", "commits")
    _urls_name(done, values, "pull", "pullRequests")
    return done


CLONE_FOLDER_MAX = 255


CLONE_PROJECT = re.compile(r"pr_[0-9A-HJKMNP-TV-Z]{12}")


def _clone_values(values: dict[str, Any]) -> dict[str, str]:
    """`git.clone`: owner, repo, folder, the project's id and slug and, only when the start named
    one, branch. The project id binds the task AND its settlement to ONE project. Owner and repo
    follow the host-task rules; the branch follows the CLONE's own rule (`branch_ok`, the one the
    project's creation and the CLI use), not the narrower one of the GitHub reads. The folder is an
    absolute, normalised path of printable characters; that it lies under the machine's HOME is the
    machine's check (the server does not know it)."""
    from crewhub_loops.domain.repos import branch_ok  # lazy: the domain imports this module

    keys = {"owner", "repo", "folder", "project", "slug"} | ({"branch"} & set(values))
    if set(values) != keys or not all(isinstance(v, str) for v in values.values()):
        raise ApiError(
            "validation_error",
            "This task takes owner, repo, folder, project, slug and a branch, and nothing else",
        )
    out = _gh_values({"owner", "repo"})({k: values[k] for k in ("owner", "repo")})
    folder = values["folder"]
    if (
        not 2 <= len(folder) <= CLONE_FOLDER_MAX
        or not folder.startswith("/")
        or posixpath.normpath(folder) != folder
        or not folder.isprintable()
        or out["owner"][0] == "-"
        or out["repo"][0] == "-"
        or CLONE_PROJECT.fullmatch(values["project"]) is None
        or PROJECT_SLUG_RE.fullmatch(values["slug"]) is None
        or ("branch" in values and not branch_ok(values["branch"]))
    ):
        raise ApiError("validation_error", "The values of this clone are not valid")
    return {k: values[k] for k in sorted(keys)}


def _clone_result(result: Any, values: dict[str, str]) -> dict[str, Any]:
    return CloneV1.model_validate(result).model_dump(mode="json", exclude_none=True)


CORE_TASKS: dict[str, HostTaskDef] = {
    "twg.bitbucket.prs": HostTaskDef(
        version=1, check_values=_bitbucket_values, check_result=_pull_requests
    ),
    "git.gh.commits": HostTaskDef(
        version=1,
        check_values=_gh_values({"owner", "repo", "branch", "page"}),
        check_result=_gh_list(CommitsV1, "commits", "commit"),
    ),
    "git.gh.prs": HostTaskDef(
        version=1,
        check_values=_gh_values({"owner", "repo"}),
        check_result=_gh_list(PullRequestsGhV1, "pullRequests", "pull"),
    ),
    "git.gh.issues": HostTaskDef(
        version=1,
        check_values=_gh_values({"owner", "repo"}),
        check_result=_gh_list(IssuesV1, "issues", "issues"),
    ),
    "git.gh.rate": HostTaskDef(version=1, check_values=_gh_values(set()), check_result=_gh_rate),
    # CL-521: "Search older" on a ticket's Git card: the commits and pull requests of the project's
    # repo that name ONE ticket key. Asked only on a person's click (the plugin).
    "git.gh.search": HostTaskDef(
        version=1,
        check_values=_gh_values({"owner", "repo", "key"}),
        check_result=_gh_search,
    ),
    # CL-529: "Clone now": asked by the core only, on the owner's click (`domain/project_starts.py`)
    "git.clone": HostTaskDef(version=1, check_values=_clone_values, check_result=_clone_result),
}
