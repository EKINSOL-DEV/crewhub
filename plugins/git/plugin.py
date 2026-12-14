"""The Git plugin, backend (CL-501 S3): the open pull requests, the latest commits and the open
issues of a project's GitHub repository, kept up to date in the background.

READ-ONLY, and the SERVER NEVER CALLS GITHUB and holds no token. The plugin asks THIS COMPUTER
(CL-768: crewhub runs on one device; `ctx.this_machine()`) for the core's fixed tasks
`git.gh.commits`, `git.gh.prs`, `git.gh.issues` and `git.gh.rate`; `gh` there answers with a
reduced, bounded result that the core has already parsed strictly. The plugin keeps
ONLY that result and the time of each try, never gh's raw output, and shows it. It declares no
secret and no outside host.

- The cycle (`ctx.every`, one tick a minute) asks about every 10 minutes per project, ONLY for a
  project that has the plugin switched on, a live repo and a person who switched it on, while
  crewhub can ask this computer
  (the person is `project_plugins.updated_by`, a task needs a person as `asked_by`). A kind is due
  when `now - newest(kept, last word, asked) >= 10 min + a jitter of up to a minute`; a failed,
  timed out or expired kind waits 10, 20, 40, then 60 minutes; `not_signed_in` and `no_gh` wait 60
  minutes (a person has to act) or a Refresh.
- The cycle first reads GitHub's allowance on this computer (`git.gh.rate`, not counted by GitHub;
  kept in `p_git_rate` under this computer's host id, one row in use) and asks the project tasks
  only while `remaining >= 200` for the resource each uses (commits: core; pull requests and issues:
  graphql); under that, nothing is asked until `reset` plus 30 s.
- The core allows ONE open task per plugin and task name on this computer: a task of another
  project that is open there is `busy` and is tried again at the next tick.
- Opening the tab only READS what is kept. A person's Refresh asks the three kinds now (at most
  once a minute per project); an older commit page (2 to 20) is asked on demand and dropped after
  24 hours.
- Every route has the project in its path, so the core's switch applies (409 `plugin_off`); every
  route needs a signed-in person; the plugin writes nothing to GitHub, a ticket or a core table."""

import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, Query
from pydantic import ValidationError

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain.report_export import require_member
from crewhub_loops.plugins.host_tasks import CORE_TASKS

log = logging.getLogger("crewhub_loops.plugins.git")

TICK_SECONDS = 60
CYCLE = timedelta(minutes=10)
JITTER_MAX_SECONDS = 60
REFRESH_GAP = timedelta(seconds=60)
BACKOFF_MINUTES = (10, 20, 40, 60)  # after the 1st, 2nd, 3rd and later failed try
PERSON_WAIT = timedelta(minutes=60)  # not_signed_in, no_gh: a person has to act
RATE_FLOOR = 200
RATE_GRACE = timedelta(seconds=30)
PAGE_KEEP = timedelta(hours=24)
OVERVIEW_ROWS = 10
MAX_PAGE = 20
# What one tick may do (the loader waits 20 s for a run at shutdown): look at a bounded slice of the
# projects, round-robin, do work for a bounded number of them, stop at a time budget well below
# that.
PROJECT_QUERY_LIMIT = 2000
MAX_EXAMINED = 200
MAX_WORKED = 10
TICK_BUDGET_SECONDS = 8.0
SWEEP_BATCH = 200
KEPT_MAX_BYTES = 64 * 1024  # of the stored text, by BYTES, before it is written
KEY_MAX = 256  # the width of `repo_key` in the table
COST = 1  # what a dispatched task is reserved against the last reading of the allowance
# the words the tables hold (their CHECK); any other word the core can pass (`no_twg`) is `failed`
STORED_WORDS = frozenset(
    {
        "ok",
        "no_gh",
        "not_signed_in",
        "timeout",
        "too_big",
        "failed",
        "unknown_task",
        "bad_values",
        "expired",
    }
)

# CL-521 "Search older": asked ONLY on a person's click (a member), once per ticket per minute and
# at most SEARCH_PER_PROJECT a minute per project; the result is kept per ticket, bounded, and
# dropped after a day
SEARCH_TASK = "git.gh.search"
SEARCH_GAP = timedelta(seconds=60)
SEARCH_PER_PROJECT = 5
SEARCH_KEEP = timedelta(hours=24)
SEARCH_ROWS_PER_PROJECT = 100
SEARCH_COLLECT_PER_TICK = 20
SEARCH_COLUMNS = (
    "repo_key",
    "task_id",
    "asked_at",
    "kept_result",
    "kept_at",
    "last_word",
    "last_word_at",
)
# CL-521: the ticket's Git card is made from what is KEPT (no task is asked); a cap on what is sent
CARD_PRS = 20
CARD_COMMITS = 30
CARD_MESSAGE = 200  # characters of a commit's first line


def key_pattern(key: str) -> re.Pattern[str]:
    """The ticket key as a whole word, whatever its case: `CL-497` matches `cl-497`, `[CL-497] x`,
    `feature/CL-497-card`, never `CL-4970` or `XCL-497` (a letter or digit directly before or
    after is part of another word). A hyphen or a slash around it is not."""
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(key) + r"(?![A-Za-z0-9])", re.IGNORECASE)


# kind -> (task, the key of its list in the result, the allowance it spends)
KINDS: dict[str, tuple[str, str, str]] = {
    "commits": ("git.gh.commits", "commits", "core"),
    "prs": ("git.gh.prs", "pullRequests", "graphql"),
    "issues": ("git.gh.issues", "issues", "graphql"),
}
RATE_TASK = "git.gh.rate"
BACKOFF_WORDS = frozenset({"failed", "timeout", "expired", "too_big", "bad_values", "unknown_task"})
PERSON_WORDS = frozenset({"not_signed_in", "no_gh"})
LAST_COLUMNS = (
    "repo_key",
    "task_id",
    "asked_at",
    "kept_result",
    "kept_at",
    "last_word",
    "last_word_at",
    "fails",
)
RATE_COLUMNS = (
    "core_remaining",
    "core_reset",
    "graphql_remaining",
    "graphql_reset",
    "read_at",
    "task_id",
    "asked_at",
    "last_word",
    "last_word_at",
)


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _newest(*texts: str | None) -> datetime | None:
    found = [t for t in (_when(x) for x in texts) if t is not None]
    return max(found, default=None)


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _jitter(project_id: str) -> timedelta:
    """A stable 0 to 59 seconds per project, so projects do not all fall on the same tick."""
    digest = hashlib.sha256(project_id.encode()).hexdigest()
    return timedelta(seconds=int(digest[:8], 16) % JITTER_MAX_SECONDS)


def _backoff(fails: int) -> timedelta:
    return timedelta(minutes=BACKOFF_MINUTES[min(max(fails, 1), len(BACKOFF_MINUTES)) - 1])


def register(ctx: Any) -> None:
    # -- what the project has --------------------------------------------------------------
    def project_id(slug: str) -> str:
        return str(ctx.project(slug)["id"])

    def repo_of(pid: str) -> dict[str, str] | None:
        """The release target first, else the first live repo by position (the repo administration's
        own rows); the plugin takes no repo from a request."""
        row = ctx.first_repo(pid)
        if row is None:
            return None
        return {"owner": row.owner, "repo": row.name, "branch": row.default_branch}

    def repo_key(repo: dict[str, str]) -> str:
        # GitHub's owner and repo names are case-insensitive; a branch is a Git ref and is NOT.
        # The longest valid key is 241 characters (the column holds 256); a key that is longer than
        # the column (a value the core would refuse anyway) becomes a short stable hash, never an
        # error from the table.
        key = f"{repo['owner']}/{repo['repo']}".lower() + "@" + repo["branch"]
        if len(key) > KEY_MAX:
            return "sha256:" + hashlib.sha256(key.encode()).hexdigest()
        return key

    def values_of(kind: str, repo: dict[str, str], page: int) -> dict[str, str]:
        base = {"owner": repo["owner"], "repo": repo["repo"]}
        if kind == "commits":
            return {**base, "branch": repo["branch"], "page": str(page)}
        return base

    def person_of(user_id: str) -> Principal | None:
        """The person who switched the plugin on, as a principal a task can be asked as; None when
        they are gone, disabled or no longer a person (the cycle then skips the project)."""
        row = ctx.user(user_id)
        if row is None or row.disabled:
            return None
        return Principal(
            id=user_id,
            kind="user",
            display_name=row.display_name,
            via="session",
            role=row.role,
        )

    # -- what is kept ------------------------------------------------------------------------
    def last_of(pid: str, kind: str, page: int) -> Any:
        return ctx.read.query_one(
            "SELECT * FROM p_git_last WHERE project_id = ? AND kind = ? AND page = ?",
            (pid, kind, page),
        )

    def save_last(pid: str, kind: str, page: int, key: str, **fields: Any) -> None:
        current = last_of(pid, kind, page)
        merged: dict[str, Any] = {
            c: (None if current is None else current[c]) for c in LAST_COLUMNS
        }
        if current is None or current["repo_key"] != key:
            merged = dict.fromkeys(LAST_COLUMNS)  # a row of another repo is nothing to build on
            merged["fails"] = 0
        merged["repo_key"] = key
        merged.update(fields)
        with ctx.write() as tx:
            # the column names are the module's own constants, never a request's text
            tx.execute(
                "INSERT INTO p_git_last (project_id, kind, page, " + ", ".join(LAST_COLUMNS) + ")"  # noqa: S608
                " VALUES (?, ?, ?, " + ", ".join("?" for _ in LAST_COLUMNS) + ")"
                " ON CONFLICT (project_id, kind, page) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in LAST_COLUMNS),
                (pid, kind, page, *(merged[c] for c in LAST_COLUMNS)),
            )

    def drop_project_rows(pid: str) -> None:
        with ctx.write() as tx:
            tx.execute("DELETE FROM p_git_last WHERE project_id = ?", (pid,))
            tx.execute("DELETE FROM p_git_search WHERE project_id = ?", (pid,))

    def rate_of(host_id: str) -> Any:
        return ctx.read.query_one("SELECT * FROM p_git_rate WHERE host_id = ?", (host_id,))

    def save_rate(host_id: str, **fields: Any) -> None:
        current = rate_of(host_id)
        merged: dict[str, Any] = {
            c: (None if current is None else current[c]) for c in RATE_COLUMNS
        }
        merged.update(fields)
        with ctx.write() as tx:
            tx.execute(
                "INSERT INTO p_git_rate (host_id, " + ", ".join(RATE_COLUMNS) + ")"  # noqa: S608
                " VALUES (?, " + ", ".join("?" for _ in RATE_COLUMNS) + ")"
                " ON CONFLICT (host_id) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in RATE_COLUMNS),
                (host_id, *(merged[c] for c in RATE_COLUMNS)),
            )

    # -- collecting an answer ----------------------------------------------------------------
    def settled(task: str, values: dict[str, str], found: dict[str, Any]) -> tuple[str, Any]:
        """(word, result to keep or None). A second strict parse of the core's own stored result
        against the task's values: whatever does not pass is `failed`, never kept."""
        word = str(found["answer"])
        if word != "ok":
            return word, None
        result = found["result"]
        if not isinstance(result, dict):
            return "failed", None
        try:
            checked = CORE_TASKS[task].check_result(result, values)
        except (ValueError, ValidationError):
            return "failed", None
        if "status" in checked:
            return str(checked["status"]), None
        return "ok", checked

    def keep_text(result: Any) -> str | None:
        """The result as stored: UTF-8 as it is (no escaping that grows it), at most 64 KB of
        BYTES, or None."""
        dumped = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        return dumped if len(dumped.encode()) <= KEPT_MAX_BYTES else None

    def collect(pid: str, kind: str, page: int, key: str, values: dict[str, str]) -> str:
        """The answer of the task this row asked, when it has come: "none" (nothing asked), "open"
        (still waiting) or "settled". A row that cannot be written settles as a failure with
        back-off and its task pointer cleared, so nothing wedges."""
        row = last_of(pid, kind, page)
        if row is None or not row["task_id"]:
            return "none"
        found = ctx.host_task_result(row["task_id"])
        if found is None or row["repo_key"] != key or found["values"] != values:
            save_last(pid, kind, page, key, task_id=None)  # not ours any more: nothing is taken
            return "settled"
        if found["state"] != "answered":
            return "open"
        word, result = settled(KINDS[kind][0], values, found)
        text = None if result is None else keep_text(result)
        if result is not None and text is None:
            word = "failed"  # over the cap once stored: a failure, never a wedge
        word = word if word in STORED_WORDS else "failed"
        fields: dict[str, Any] = {
            "task_id": None,
            "last_word": word,
            "last_word_at": found["answered_at"],
            "fails": row["fails"] + 1 if word in BACKOFF_WORDS else 0,
        }
        if word == "ok" and text is not None:
            fields["kept_result"] = text
            fields["kept_at"] = found["answered_at"]
        try:
            save_last(pid, kind, page, key, **fields)
        except Exception as exc:  # noqa: BLE001 - a rejected write never blocks the cycle
            log.warning("plugin git: a result could not be stored (%s)", type(exc).__name__)
            try:
                save_last(
                    pid, kind, page, key, task_id=None, last_word="failed",
                    last_word_at=found["answered_at"], fails=row["fails"] + 1,
                )  # fmt: skip
            except Exception:  # noqa: BLE001
                drop_row(pid, kind, page)
        return "settled"

    def drop_row(pid: str, kind: str, page: int) -> None:
        with ctx.write() as tx:
            tx.execute(
                "DELETE FROM p_git_last WHERE project_id = ? AND kind = ? AND page = ?",
                (pid, kind, page),
            )

    def collect_rate(host_id: str) -> str:
        row = rate_of(host_id)
        if row is None or not row["task_id"]:
            return "none"
        found = ctx.host_task_result(row["task_id"])
        if found is None:
            save_rate(host_id, task_id=None)
            return "settled"
        if found["state"] != "answered":
            return "open"
        word, result = settled(RATE_TASK, {}, found)
        word = word if word in STORED_WORDS else "failed"
        fields: dict[str, Any] = {
            "task_id": None,
            "last_word": word,
            "last_word_at": found["answered_at"],
        }
        if result is not None:
            fields.update(
                core_remaining=result["core"]["remaining"],
                core_reset=result["core"]["reset"],
                graphql_remaining=result["graphql"]["remaining"],
                graphql_reset=result["graphql"]["reset"],
                read_at=found["answered_at"],
            )
        try:
            save_rate(host_id, **fields)
        except Exception as exc:  # noqa: BLE001 - a rejected write never blocks the cycle
            log.warning("plugin git: a rate reading could not be stored (%s)", type(exc).__name__)
            save_rate(host_id, task_id=None, last_word="failed", last_word_at=found["answered_at"])
        return "settled"

    # -- the allowance -------------------------------------------------------------------------
    def rate_state(host_id: str, resource: str, now: datetime) -> tuple[str, datetime | None]:
        """("open" | "limited" | "unknown", the time asking may resume). `unknown`: no reading
        yet and no word that says why (the first tick waits for it); a reading that is under the
        floor limits asking until its reset plus 30 s. A computer whose rate task answered
        no_gh or not_signed_in has no allowance to read and spends none: its project tasks
        answer the same word, which is what the tab shows."""
        row = rate_of(host_id)
        if row is None:
            return "unknown", None
        remaining, reset = row[f"{resource}_remaining"], _when(row[f"{resource}_reset"])
        if remaining is None or reset is None:
            # no reading: only a computer that cannot reach GitHub at all (no gh, not signed in) may
            # go on, its tasks answer that word without spending anything; else it is unknown
            return ("open", None) if row["last_word"] in PERSON_WORDS else ("unknown", None)
        if remaining >= RATE_FLOOR:
            return "open", None
        resume = reset + RATE_GRACE
        return ("open", None) if now >= resume else ("limited", resume)

    def reserve(host_id: str, resource: str) -> None:
        """Spend the cost of a dispatched task against the last reading until a new one arrives, so
        a reading of 200 cannot keep authorizing requests for ever. (An upsert, not an UPDATE: the
        core's write guard for a plugin does not match a single-space `UPDATE name`.)"""
        with ctx.write() as tx:
            if resource == "core":
                tx.execute(
                    "INSERT INTO p_git_rate (host_id) VALUES (?)"
                    " ON CONFLICT (host_id) DO UPDATE SET"
                    " core_remaining = MAX(0, core_remaining - ?) WHERE core_remaining IS NOT NULL",
                    (host_id, COST),
                )
            else:
                tx.execute(
                    "INSERT INTO p_git_rate (host_id) VALUES (?)"
                    " ON CONFLICT (host_id) DO UPDATE SET"
                    " graphql_remaining = MAX(0, graphql_remaining - ?)"
                    " WHERE graphql_remaining IS NOT NULL",
                    (host_id, COST),
                )

    # -- asking --------------------------------------------------------------------------------
    def ask(
        pid: str,
        kind: str,
        page: int,
        repo: dict[str, str],
        host_id: str,
        principal: Principal,
    ) -> str:
        """ "asked", "busy" (another project's task of this kind is the open one on this computer)
        or "refused" (the core would not take the task: this computer changed, a value it refuses).
        `host_id` is this computer's id as the tick read it: the task goes to the host whose
        allowance was checked, or the core refuses it."""
        values = values_of(kind, repo, page)
        try:
            task = ctx.host_task(KINDS[kind][0], values, host_id, asked_by=principal)
        except ApiError:
            # the core would not take it (this computer changed, a value it refuses): settled as a
            # failure with the back-off, so it is not asked again at the next tick
            row = last_of(pid, kind, page)
            save_last(
                pid, kind, page, repo_key(repo), task_id=None, last_word="failed",
                last_word_at=ctx.now(), fails=(0 if row is None else row["fails"]) + 1,
            )  # fmt: skip
            return "refused"
        if task["values"] != values:
            return "busy"
        save_last(
            pid, kind, page, repo_key(repo), task_id=task["id"], asked_at=task["requested_at"]
        )
        reserve(host_id, KINDS[kind][2])
        return "asked"

    def due(row: Any, pid: str, now: datetime, *, force: bool) -> bool:
        newest = (
            None if row is None else _newest(row["kept_at"], row["last_word_at"], row["asked_at"])
        )
        if newest is None:
            return True
        word = None if row is None else row["last_word"]
        if force and now - newest < REFRESH_GAP:
            return False
        if word in BACKOFF_WORDS:
            return now - newest >= _backoff(row["fails"])
        if force:
            return True
        if word in PERSON_WORDS:
            return now - newest >= PERSON_WAIT
        return now - newest >= CYCLE + _jitter(pid)

    def ask_rate_if_due(host_id: str, principal: Principal, now: datetime) -> bool:
        """True when it did something (asked, or settled an answer)."""
        state = collect_rate(host_id)
        if state == "open":
            return False
        did = state == "settled"
        row = rate_of(host_id)
        newest = (
            None if row is None else _newest(row["read_at"], row["last_word_at"], row["asked_at"])
        )
        word = None if row is None else row["last_word"]
        wait = BACKOFF_MINUTES[0] * 60 if word in BACKOFF_WORDS else CYCLE.total_seconds()
        if word in PERSON_WORDS:
            wait = PERSON_WAIT.total_seconds()
        if newest is not None and (now - newest).total_seconds() < wait:
            return did
        try:
            task = ctx.host_task(RATE_TASK, {}, host_id, asked_by=principal)
        except ApiError:
            return did
        save_rate(host_id, task_id=task["id"], asked_at=task["requested_at"])
        return True

    # -- the cycle ------------------------------------------------------------------------------
    cursor = {"next": 0}

    def tick() -> None:
        started = time.monotonic()
        now = datetime.now(UTC)
        sweep(now)
        projects = ctx.enabled_projects(PROJECT_QUERY_LIMIT)
        if not projects:
            return
        first = cursor["next"] % len(
            projects
        )  # round-robin: each tick goes on where the last stopped
        here = ctx.this_machine()  # None: crewhub cannot ask this computer, nothing is asked
        host_id = None if here is None else here.id
        readied = [False]  # this tick readied the rate task of this computer
        examined = worked = 0
        for project in (projects[first:] + projects[:first])[:MAX_EXAMINED]:
            if worked >= MAX_WORKED or time.monotonic() - started > TICK_BUDGET_SECONDS:
                break
            examined += 1
            try:
                worked += 1 if handle_project(project, now, host_id, readied) else 0
            except Exception as exc:  # noqa: BLE001 - one project never stops the others
                log.warning("plugin git: a project's cycle failed: %s", type(exc).__name__)
        cursor["next"] = first + examined
        collect_open_searches()

    def sweep(now: datetime) -> None:
        """History pages 2 to 20 only exist because a person asked: dropped after 24 hours, a
        bounded batch per tick."""
        cutoff = _iso(now - PAGE_KEEP)
        with ctx.write() as tx:
            tx.execute(
                "DELETE FROM p_git_last WHERE (project_id, kind, page) IN ("
                "SELECT project_id, kind, page FROM p_git_last WHERE page > 1"
                " AND COALESCE(MAX(kept_at, asked_at), kept_at, asked_at, '') < ? LIMIT ?)",
                (cutoff, SWEEP_BATCH),
            )
            # CL-521: a ticket's "Search older" result is kept a day from when it was kept or asked
            tx.execute(
                "DELETE FROM p_git_search WHERE (project_id, ticket_key) IN ("
                "SELECT project_id, ticket_key FROM p_git_search"
                " WHERE COALESCE(MAX(kept_at, asked_at), kept_at, asked_at, '') < ? LIMIT ?)",
                (_iso(now - SEARCH_KEEP), SWEEP_BATCH),
            )

    def handle_project(
        project: Any, now: datetime, host_id: str | None, readied: list[bool]
    ) -> bool:
        """True when it did something: asked a task or settled an answer. `host_id` is this
        computer's (None: nothing is asked)."""
        pid = str(project.id)
        repo = repo_of(pid)
        person = person_of(str(project.updated_by))
        if repo is None or host_id is None or person is None:
            return False  # the tab says why (`problem`); nothing is asked
        key = repo_key(repo)
        stale = ctx.read.query_one(
            "SELECT 1 AS x FROM p_git_last WHERE project_id = ? AND repo_key <> ? LIMIT 1",
            (pid, key),
        )
        did = False
        if stale is not None:
            drop_project_rows(pid)  # the repo or its branch changed: what was kept is another's
            did = True
        if not readied[0]:
            readied[0] = True
            did = ask_rate_if_due(host_id, person, now) or did
        for kind in KINDS:
            values = values_of(kind, repo, 1)
            state = collect(pid, kind, 1, key, values)
            if state == "open":
                continue
            did = did or state == "settled"
            if not due(last_of(pid, kind, 1), pid, now, force=False):
                continue
            if rate_state(host_id, KINDS[kind][2], now)[0] != "open":
                continue
            did = ask(pid, kind, 1, repo, host_id, person) == "asked" or did
        return did

    ctx.every(TICK_SECONDS, tick)

    # -- reading ------------------------------------------------------------------------------
    def problem_of(pid: str, host_id: str | None) -> str | None:
        """Why nothing can be fetched, in one word for the tab: no_repo, no_machine (crewhub cannot
        ask this computer) or no_person."""
        if repo_of(pid) is None:
            return "no_repo"
        if host_id is None:
            return "no_machine"
        enabled = ctx.enabled_by(pid)
        if enabled is None or person_of(enabled) is None:
            return "no_person"
        return None

    def limited_until(host_id: str | None, now: datetime) -> str | None:
        if host_id is None:
            return None
        for resource in ("core", "graphql"):
            state, resume = rate_state(host_id, resource, now)
            if state == "limited" and resume is not None:
                return _iso(resume)
        return None

    def kind_view(pid: str, kind: str, page: int, repo: dict[str, str] | None, limit: int) -> Any:
        row = last_of(pid, kind, page)
        if row is None or repo is None or row["repo_key"] != repo_key(repo):
            return {
                "items": None,
                "keptAt": None,
                "lastWord": None,
                "lastWordAt": None,
                "taskOpen": False,
            }
        kept = None if row["kept_result"] is None else json.loads(row["kept_result"])
        items = None if kept is None else kept.get(KINDS[kind][1], [])
        return {
            "items": None if items is None else items[:limit],
            "keptAt": row["kept_at"],
            "lastWord": row["last_word"],
            "lastWordAt": row["last_word_at"],
            "taskOpen": bool(row["task_id"]),
        }

    def base_view(slug: str) -> tuple[str, Any, dict[str, str] | None, dict[str, Any]]:
        pid = project_id(slug)
        project_row = ctx.project(slug)
        repo = repo_of(pid)
        here = ctx.this_machine()
        host_id = None if here is None else here.id
        return (
            pid,
            project_row,
            repo,
            {
                "repo": None
                if repo is None
                else {"owner": repo["owner"], "name": repo["repo"], "branch": repo["branch"]},
                "problem": problem_of(pid, host_id),
                "rateLimitedUntil": limited_until(host_id, datetime.now(UTC)),
            },
        )

    def ask_now(
        slug: str,
        pid: str,
        repo: dict[str, str],
        principal: Principal,
        pages: list[tuple[str, int]],
        *,
        admin: bool,
    ) -> None:
        """Ask the kinds NOW, as the person who clicked. The domain asks again who may: a member of
        the project (the core's own rule), and an admin for a Refresh. Each kind only when it is due
        for a Refresh (a minute apart, the back-off of a failed one respected) and this computer's
        allowance is KNOWN to be open (an unknown allowance asks only the cheap rate task, on the
        cycle)."""
        require_member(ctx.read, slug, principal)
        if admin and not principal.is_admin:
            raise ApiError("forbidden", "Only an admin can refresh")
        here = ctx.this_machine()
        if here is None:
            return
        host_id = here.id
        ctx.active_project(pid)  # an archived project asks nothing
        now = datetime.now(UTC)
        key = repo_key(repo)
        for kind, page in pages:
            if collect(pid, kind, page, key, values_of(kind, repo, page)) == "open":
                continue
            if not due(last_of(pid, kind, page), pid, now, force=True):
                continue
            if rate_state(host_id, KINDS[kind][2], now)[0] != "open":
                continue
            ask(pid, kind, page, repo, host_id, principal)

    def seen_by(
        slug: str, principal: Any
    ) -> tuple[str, Any, dict[str, str] | None, dict[str, Any]]:
        require_member(ctx.read, slug, principal)  # the same 404 as a missing project
        pid, row, repo, head = base_view(slug)
        head["canRefresh"] = bool(principal.is_admin)  # the tab shows Refresh only to an admin
        return pid, row, repo, head

    @ctx.router.get("/projects/{slug}/overview")
    def overview(slug: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, Any]:
        pid, _row, repo, head = seen_by(slug, principal)
        return {
            **head,
            "commits": kind_view(pid, "commits", 1, repo, OVERVIEW_ROWS),
            "pullRequests": kind_view(pid, "prs", 1, repo, OVERVIEW_ROWS),
            "issues": kind_view(pid, "issues", 1, repo, OVERVIEW_ROWS),
        }

    @ctx.router.get("/projects/{slug}/commits")
    def commits(
        slug: str,
        principal: Annotated[Any, Depends(ctx.person)],
        page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
    ) -> dict[str, Any]:
        pid, _row, repo, head = seen_by(slug, principal)
        if page > 1 and repo is not None and head["problem"] is None:
            # an older page: asked on demand, as the caller (a member, no admin needed)
            ask_now(slug, pid, repo, principal, [("commits", page)], admin=False)
        return {**head, "page": page, **kind_view(pid, "commits", page, repo, 30)}

    @ctx.router.get("/projects/{slug}/pull-requests")
    def pull_requests(slug: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, Any]:
        pid, _row, repo, head = seen_by(slug, principal)
        return {**head, **kind_view(pid, "prs", 1, repo, 30)}

    @ctx.router.get("/projects/{slug}/issues")
    def issues(slug: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, Any]:
        pid, _row, repo, head = seen_by(slug, principal)
        return {**head, **kind_view(pid, "issues", 1, repo, 30)}

    # -- "Search older" (CL-521) -----------------------------------------------------------------
    def search_of(pid: str, tkey: str) -> Any:
        return ctx.read.query_one(
            "SELECT * FROM p_git_search WHERE project_id = ? AND ticket_key = ?", (pid, tkey)
        )

    def search_values(repo: dict[str, str], tkey: str) -> dict[str, str]:
        return {"owner": repo["owner"], "repo": repo["repo"], "key": tkey}

    def write_search(tx: Any, pid: str, tkey: str, key: str, current: Any, **fields: Any) -> None:
        """One upsert of a ticket's search row, in the caller's write transaction (`current` is the
        row as the caller read it THERE)."""
        merged: dict[str, Any] = {
            c: (None if current is None else current[c]) for c in SEARCH_COLUMNS
        }
        if current is None or current["repo_key"] != key:
            merged = dict.fromkeys(SEARCH_COLUMNS)  # a row of another repo is nothing to build on
        merged["repo_key"] = key
        merged.update(fields)
        if current is None:
            # at most SEARCH_ROWS_PER_PROJECT rows a project: the oldest goes for a new ticket
            tx.execute(
                "DELETE FROM p_git_search WHERE (project_id, ticket_key) IN ("
                "SELECT project_id, ticket_key FROM p_git_search WHERE project_id = ?"
                " ORDER BY COALESCE(MAX(kept_at, asked_at), kept_at, asked_at, '') LIMIT"
                " MAX(0, (SELECT count(*) FROM p_git_search WHERE project_id = ?) - ?))",
                (pid, pid, SEARCH_ROWS_PER_PROJECT - 1),
            )
        tx.execute(
            "INSERT INTO p_git_search (project_id, ticket_key, "  # noqa: S608
            + ", ".join(SEARCH_COLUMNS)
            + ") VALUES (?, ?, "
            + ", ".join("?" for _ in SEARCH_COLUMNS)
            + ") ON CONFLICT (project_id, ticket_key) DO UPDATE SET "
            + ", ".join(f"{c} = excluded.{c}" for c in SEARCH_COLUMNS),
            (pid, tkey, *(merged[c] for c in SEARCH_COLUMNS)),
        )

    def save_search(pid: str, tkey: str, key: str, **fields: Any) -> None:
        with ctx.write() as tx:
            current = tx.query_one(
                "SELECT * FROM p_git_search WHERE project_id = ? AND ticket_key = ?", (pid, tkey)
            )
            write_search(tx, pid, tkey, key, current, **fields)

    def settle_search(pid: str, tkey: str, key: str, expected_task: str, **fields: Any) -> bool:
        """Settle a collected answer ONLY WHERE the row still holds the task id that was read (a
        compare-and-swap in one write transaction): a click that asked again meanwhile has its own
        task now, and an old answer must not overwrite it. False when the row was changed."""
        with ctx.write() as tx:
            current = tx.query_one(
                "SELECT * FROM p_git_search WHERE project_id = ? AND ticket_key = ?", (pid, tkey)
            )
            if current is None or current["task_id"] != expected_task:
                return False
            write_search(tx, pid, tkey, key, current, **fields)
        return True

    def reserve_search(pid: str, tkey: str, key: str, now: datetime) -> tuple[bool, Any]:
        """The rate checks AND the reservation in ONE write transaction (two clicks at once cannot
        both see the same count): once per ticket per minute, at most SEARCH_PER_PROJECT a minute
        per project, both counted from the rows as this transaction reads them. The reservation is
        the row's `asked_at` set to now, so the next check, here or in another request, counts it
        before the task even exists. Returns (the row existed for this repo, its previous
        `asked_at`) so that a task that cannot be made can give the reservation back."""
        with ctx.write() as tx:
            current = tx.query_one(
                "SELECT * FROM p_git_search WHERE project_id = ? AND ticket_key = ?", (pid, tkey)
            )
            same = current is not None and current["repo_key"] == key
            newest = (
                _newest(current["kept_at"], current["last_word_at"], current["asked_at"])
                if same and current is not None
                else None
            )
            if newest is not None and now - newest < SEARCH_GAP:
                raise ApiError("too_many_requests", "This ticket was searched a moment ago")
            recent = tx.query_one(
                "SELECT count(*) AS n FROM p_git_search WHERE project_id = ? AND asked_at >= ?",
                (pid, _iso(now - SEARCH_GAP)),
            )
            if recent is not None and int(recent["n"]) >= SEARCH_PER_PROJECT:
                raise ApiError("too_many_requests", "This project was searched too often just now")
            previous = current["asked_at"] if same and current is not None else None
            write_search(tx, pid, tkey, key, current, asked_at=_iso(now))
        return same, previous

    def release_search(pid: str, tkey: str, key: str, same: bool, previous: Any) -> None:
        """Give the reservation back when no task was made (it must not count as a search)."""
        if same:
            save_search(pid, tkey, key, asked_at=previous)
            return
        with ctx.write() as tx:
            tx.execute(
                "DELETE FROM p_git_search WHERE project_id = ? AND ticket_key = ?"
                " AND task_id IS NULL AND kept_result IS NULL",
                (pid, tkey),
            )

    def collect_search(pid: str, tkey: str, key: str, values: dict[str, str]) -> str:
        """The answer of the search this row asked, when it has come: "none", "open" or "settled".
        Like `collect`: a row that cannot be written settles as a failure, so nothing wedges."""
        row = search_of(pid, tkey)
        if row is None or not row["task_id"]:
            return "none"
        found = ctx.host_task_result(row["task_id"])
        read_task = str(row["task_id"])  # what is settled below is THIS task and no other
        if found is None or row["repo_key"] != key or found["values"] != values:
            settle_search(pid, tkey, key, read_task, task_id=None)  # not ours: nothing is taken
            return "settled"
        if found["state"] != "answered":
            return "open"
        word, result = settled(SEARCH_TASK, values, found)
        text = None if result is None else keep_text(result)
        if result is not None and text is None:
            word = "failed"  # over the cap once stored: a failure, never a wedge
        word = word if word in STORED_WORDS else "failed"
        fields: dict[str, Any] = {
            "task_id": None,
            "last_word": word,
            "last_word_at": found["answered_at"],
        }
        if word == "ok" and text is not None:
            fields["kept_result"] = text
            fields["kept_at"] = found["answered_at"]
        try:
            settle_search(pid, tkey, key, read_task, **fields)
        except Exception as exc:  # noqa: BLE001 - a rejected write never blocks the cycle
            log.warning("plugin git: a search result could not be stored (%s)", type(exc).__name__)
            with ctx.write() as tx:
                tx.execute(
                    "DELETE FROM p_git_search WHERE project_id = ? AND ticket_key = ?"
                    " AND task_id = ?",
                    (pid, tkey, read_task),
                )
        return "settled"

    def collect_open_searches() -> None:
        """The cycle settles the answers of the searches that were asked (a bounded batch a tick):
        the card also settles its own ticket's when it is read."""
        rows = ctx.read.query(
            "SELECT project_id, ticket_key FROM p_git_search WHERE task_id IS NOT NULL LIMIT ?",
            (SEARCH_COLLECT_PER_TICK,),
        )
        for row in rows:
            pid = str(row["project_id"])
            repo = repo_of(pid)
            try:
                if repo is None:
                    with ctx.write() as tx:
                        tx.execute("DELETE FROM p_git_search WHERE project_id = ?", (pid,))
                    continue
                collect_search(
                    pid, str(row["ticket_key"]), repo_key(repo),
                    search_values(repo, str(row["ticket_key"])),
                )  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - one row never stops the others
                log.warning("plugin git: a search could not be settled: %s", type(exc).__name__)

    def search_view(
        pid: str, tkey: str, repo: dict[str, str] | None, now: datetime
    ) -> dict[str, Any]:
        """What the card needs to know about "Search older": the state, the last word, the
        times, and when it may be asked again (`nextAt`)."""
        row = None if repo is None else search_of(pid, tkey)
        if row is None or repo is None or row["repo_key"] != repo_key(repo):
            return {"state": "idle", "word": None, "keptAt": None, "nextAt": None}
        newest = _newest(row["kept_at"], row["last_word_at"], row["asked_at"])
        next_at = (
            None if newest is None or now - newest >= SEARCH_GAP else _iso(newest + SEARCH_GAP)
        )
        if row["task_id"]:
            state = "open"
        elif row["last_word"] == "ok":
            state = "done"
        elif row["last_word"] is not None:
            state = "failed"
        else:
            state = "idle"
        return {
            "state": state,
            "word": row["last_word"],
            "keptAt": row["kept_at"],
            "nextAt": next_at,
        }

    def searched_rows(
        pid: str, tkey: str, repo: dict[str, str] | None, pattern: re.Pattern[str]
    ) -> tuple[list[Any], list[Any]]:
        """(commits, pull requests) of the kept search that really name the key (the pattern is
        applied again here: GitHub's search is fuzzy)."""
        row = None if repo is None else search_of(pid, tkey)
        if (
            row is None
            or repo is None
            or row["repo_key"] != repo_key(repo)
            or not row["kept_result"]
        ):
            return [], []
        kept = json.loads(row["kept_result"])
        found_commits = [
            c
            for c in kept.get("commits", [])
            if pattern.search(str(c.get("message") or "").split("\n", 1)[0])
        ]
        found_prs = [
            p for p in kept.get("pullRequests", []) if pattern.search(str(p.get("title") or ""))
        ]
        return found_commits[:CARD_COMMITS], found_prs[:CARD_PRS]

    @ctx.router.get("/projects/{slug}/tickets/{ref}/git")
    def ticket_card(
        slug: str, ref: str, principal: Annotated[Any, Depends(ctx.person)]
    ) -> dict[str, Any]:
        """CL-521: the open pull requests and the commits that name the ticket's key, from what the
        Git tab already keeps. Asks nothing. A member of the project only (the same 404 as a missing
        project); a ticket of another project is a 404 too."""
        pid, _row, repo, head = seen_by(slug, principal)
        ticket = ctx.ticket(ref)
        if str(ticket["project_id"]) != pid:
            raise ApiError("not_found", "Ticket not found")
        key = str(ticket["key"])
        pattern = key_pattern(key)
        if repo is not None and search_of(pid, key) is not None:
            # the answer of a search that was asked lands within a watch pass: settle it now, for
            # this ticket only (the cycle settles the rest)
            collect_search(pid, key, repo_key(repo), search_values(repo, key))
        prs: list[Any] = []
        commits: list[Any] = []
        scanned = {"commits": 0, "prs": 0}
        oldest: str | None = None
        kept_at: str | None = None
        more = {"commits": False, "prs": False}
        if repo is not None:
            wanted = repo_key(repo)
            rows = ctx.read.query(
                "SELECT kind, page, repo_key, kept_result, kept_at FROM p_git_last"
                " WHERE project_id = ? AND kind IN ('commits', 'prs') AND kept_result IS NOT NULL"
                " ORDER BY kind, page",
                (pid,),
            )
            for row in rows:
                if row["repo_key"] != wanted:
                    continue
                if row["kind"] == "prs" and row["page"] != 1:
                    continue
                kept = json.loads(row["kept_result"])
                if row["kind"] == "prs":
                    for pr in kept.get("pullRequests", []):
                        scanned["prs"] += 1
                        if pattern.search(str(pr.get("title") or "")) or pattern.search(
                            str(pr.get("source") or "")
                        ):
                            if len(prs) < CARD_PRS:
                                prs.append(
                                    {
                                        name: pr.get(name)
                                        for name in (
                                            "id", "title", "author", "source", "target",
                                            "created", "updated", "draft", "url",
                                        )
                                    }
                                )  # fmt: skip
                            else:
                                more["prs"] = True
                else:
                    for commit in kept.get("commits", []):
                        scanned["commits"] += 1
                        date = commit.get("date")
                        if isinstance(date, str) and (oldest is None or date < oldest):
                            oldest = date
                        first_line = str(commit.get("message") or "").split("\n", 1)[0]
                        if pattern.search(first_line):
                            if len(commits) < CARD_COMMITS:
                                commits.append(
                                    {
                                        "sha": commit.get("sha"),
                                        "message": first_line[:CARD_MESSAGE],
                                        "author": commit.get("author"),
                                        "date": date,
                                        "url": commit.get("url"),
                                    }
                                )
                            else:
                                more["commits"] = True
                if row["kept_at"] and (kept_at is None or row["kept_at"] > kept_at):
                    kept_at = row["kept_at"]
        known_prs = {pr["id"] for pr in prs}
        known_commits = {c["sha"] for c in commits}
        found_commits, found_prs = searched_rows(pid, key, repo, pattern)
        return {
            **head,
            "key": key,
            "pullRequests": prs,  # all kept ones are open pull requests, as the Git tab keeps them
            "commits": commits,  # newest first: the kept pages are in that order
            "more": more,
            "searched": {"commits": scanned["commits"], "prs": scanned["prs"], "oldest": oldest},
            "keptAt": kept_at,
            # "Search older": what a person's search found that the kept pages did not have
            "search": search_view(pid, key, repo, datetime.now(UTC)),
            "foundCommits": [c for c in found_commits if c.get("sha") not in known_commits],
            "foundPullRequests": [p for p in found_prs if p.get("id") not in known_prs],
        }

    @ctx.router.post("/projects/{slug}/tickets/{ref}/git/search")
    def search_older(
        slug: str, ref: str, principal: Annotated[Any, Depends(ctx.person)]
    ) -> dict[str, Any]:
        """CL-521 "Search older": ask this computer for the commits and pull requests of
        the repo that name this ticket's key (`git.gh.search`). ONLY on a person's click, as that
        person (a member of the project, the core's own rule; no admin needed); once per ticket
        per minute and at most SEARCH_PER_PROJECT a minute per project; one open search on
        this computer (another ticket's open search is `busy`). The key is the ticket's own, never
        taken from the request."""
        pid, _row, repo, head = seen_by(slug, principal)
        ticket = ctx.ticket(ref)
        if str(ticket["project_id"]) != pid:
            raise ApiError("not_found", "Ticket not found")
        require_member(ctx.read, slug, principal)  # again, next to the ask (nobody can skip it)
        if repo is None or head["problem"] is not None:
            raise ApiError(
                "conflict", "Nothing can be fetched for this project", {"problem": head["problem"]}
            )
        ctx.active_project(pid)  # an archived project asks nothing
        tkey = str(ticket["key"])
        key = repo_key(repo)
        values = search_values(repo, tkey)
        now = datetime.now(UTC)
        if collect_search(pid, tkey, key, values) == "open":
            # still waiting: nothing new is asked
            return {"search": search_view(pid, tkey, repo, now)}
        # the rate checks and the reservation: ONE transaction
        same, previous = reserve_search(pid, tkey, key, now)
        try:
            try:
                task = ctx.host_task(SEARCH_TASK, values, asked_by=principal)
            except ApiError:
                raise ApiError("conflict", "The computer cannot be asked right now") from None
            if task["values"] != values:
                raise ApiError("conflict", "The computer is busy with another search; try again")
            save_search(pid, tkey, key, task_id=task["id"], asked_at=task["requested_at"])
        except BaseException:
            release_search(pid, tkey, key, same, previous)  # ANY end without a task gives it back
            raise
        return {"search": search_view(pid, tkey, repo, datetime.now(UTC))}

    @ctx.router.post("/projects/{slug}/refresh")
    def refresh(slug: str, principal: Annotated[Any, Depends(ctx.person)]) -> dict[str, Any]:
        if not principal.is_admin:
            raise ApiError("forbidden", "Only an admin can refresh")
        pid, _row, repo, head = seen_by(slug, principal)
        if repo is not None and head["problem"] is None:
            ask_now(slug, pid, repo, principal, [(kind, 1) for kind in KINDS], admin=True)
        return {
            **head,
            "commits": kind_view(pid, "commits", 1, repo, OVERVIEW_ROWS),
            "pullRequests": kind_view(pid, "prs", 1, repo, OVERVIEW_ROWS),
            "issues": kind_view(pid, "issues", 1, repo, OVERVIEW_ROWS),
        }
