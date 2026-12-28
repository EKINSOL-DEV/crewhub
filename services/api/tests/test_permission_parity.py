"""CL-850 (part A): the parity test. Every catalogue row against the guard that decides it today.

The catalogue (`auth/permission_catalogue.py`) says, per action and caller kind, Y (allowed), - (refused),
C (a state or a standing decides) or O (the author only). This test sends the REAL request of each action
through the real app, in memory, as each caller kind, and fails on any difference:

* Y: the guard does not refuse the caller; -: it refuses (401 or 403);
* C or O: refused in the unfavourable state the probe builds and not refused in the favourable one.

It never reads a letter as truth: a row that differs is a bug of the catalogue (fixed there, in data only; the
guards are not changed here) or a guard to report. A row the test could not probe is in `NOT_YET_PROBED`, which
the test asserts, so a new row never joins it silently, and enforcement never starts while it is not empty.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import hashlib
import inspect
import io
import itertools
import json
import os
import re
import stat
import textwrap
import threading
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from fastapi import FastAPI
from starlette.requests import Request

from conftest import record_in_memory_for_module_app
from crewhub_loops.api import security
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import (
    milestone_members,
    milestones,
    projects,
    releases,
    repos,
    rights,
    tickets,
    users,
)
from crewhub_loops.api.routers import plugins as plugin_routes
from crewhub_loops.api.routers import project_access as project_access_router
from crewhub_loops.api.security import _depends_on, iter_api_routes
from crewhub_loops.auth import deps, permission_check
from crewhub_loops.auth import permission_catalogue as cat
from crewhub_loops.auth import permission_verification as verification
from crewhub_loops.auth.deps import (
    Principal,
    current_principal,
    require_admin,
    restricted_routes,
)
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import (
    features,
    filling_obstacles,
    plugin_answers,
    plugins,
    project_access,
    role_asks,
    roles_open,
)
from crewhub_loops.domain.in_time import InTime
from crewhub_loops.plugins.hook_load import HOOKS_SERVICE_KEY
from crewhub_loops.plugins.loader import Installed
from first_filling import NamedCopy
from owner_id import OWNER_ID
from permission_parity_world import (
    ADMIN2,
    CREWHUB_LEAD,
    FREEZE_ONLY,
    OTHER_AGENT,
    OUTSIDER,
    PROJECT,
    PROJECT_LEAD,
    VAULT,
    WHO,
    MemoryExports,
    Probe,
    Watch,
    World,
    _stdlib,
    app_tasks,
    in_memory,
    make_client,
    proxy_keys,
)
from sdk2_context import opened_sdk2_context
from test_entity_images import png

# Only the door kinds are checked separately, through the real current_principal. The scoped
# credentials reach their own guards AFTER the principal override and run every action probe.
# Off, on and on Log answer the same for these rows; with the roles on: `test_permission_parity_roles_on`.
BEFORE_THE_ROLES = "the answers of before the roles, which the first roles are made to give again"
PROBED = (
    "member",
    "admin",
    "agent",
    "designated_lead",
    "operator",
    "router",
    "admin_key",
    "service",
)


def test_framework_aliases_only_hide_frames_in_the_standard_library() -> None:
    aliases = {
        "framework": "python",
        "library/contextlib.py": "python/contextlib.py",
        "library/plugin.py": "python/site-packages/plugin.py",
        "library/app.py": "python-extra/app.py",
        "site-packages/other.py": "python/other.py",
    }

    def resolve(name: str) -> str:
        return aliases[name].replace("/", os.sep)

    assert _stdlib("library/contextlib.py", "framework", resolve)
    assert not _stdlib("library/plugin.py", "framework", resolve)
    assert not _stdlib("library/app.py", "framework", resolve)
    assert not _stdlib("site-packages/other.py", "framework", resolve)


def test_only_one_portal_started_directly_by_the_test_client_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = [
        ("packages/anyio/from_thread.py", "start_blocking_portal", 1),
        ("packages/starlette/testclient.py", "__enter__", 2),
    ]
    thread = threading.Thread(name="test-portal")  # never started
    watch = Watch()
    monkeypatch.setattr(watch, "chain", lambda: frames)
    watch.thread(thread)
    assert watch.portals == 1 and not watch.found
    watch.thread(thread)
    assert len(watch.found) == 1

    frames.insert(1, ("application.py", "start", 3))
    other = Watch()
    monkeypatch.setattr(other, "chain", lambda: frames)
    other.thread(thread)
    assert other.portals == 0 and len(other.found) == 1


def test_exports_use_memfd_when_present_even_if_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = MemoryExports(Path("example"))
    name = "reports.zip"
    if hasattr(os, "memfd_create"):
        fd = folder.create(name)
        try:
            assert isinstance(fd, int)
            with os.fdopen(fd, "w+b") as writer:
                writer.write(b"reports")
            assert folder.response(folder.path / name).body == b"reports"
        finally:
            folder.discard(folder.path / name)

    def refused(filename: str) -> int:
        assert filename == name
        raise OSError("creation refused")

    monkeypatch.setattr(os, "memfd_create", refused, raising=False)
    with pytest.raises(OSError, match="creation refused"):
        folder.create(name)
    assert not folder.names()


def test_exports_without_memfd_keep_the_zip_until_discard(monkeypatch: pytest.MonkeyPatch) -> None:
    from crewhub_loops.domain import report_export

    monkeypatch.delattr(os, "memfd_create", raising=False)
    watch = Watch()
    with in_memory(watch):
        folder = report_export._open_exports_dir(Path("example"), create=True)
        assert folder is not None
        name = "reports.zip"
        path = folder.path / name
        stream = folder.create(name)
        folder.close()
        with (
            report_export.os.fdopen(stream, "w+b") as writer,
            zipfile.ZipFile(writer, "w") as archive,
        ):
            archive.writestr("report.txt", b"sample")
        body = folder.response(path).body
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            assert archive.read("report.txt") == b"sample"
        info = folder.lstat(name)
        assert stat.S_ISREG(info.st_mode) and info.st_mtime > 0
        assert info.st_size == path.stat().st_size == len(body)
        report_export.discard(path)
        assert not folder.names() and stream.closed
    assert not watch.found


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    # nothing on disk, no thread, for the module's whole life (test rule 2; `Watch`, `in_memory`);
    # the in-memory write-boundary record stays as a second net (its worker is not started)
    folder = tmp_path_factory.mktemp("parity")
    watch = Watch()
    with record_in_memory_for_module_app(), in_memory(watch):
        for client in make_client(folder, watch):
            yield World(client, watch=watch)
        left = sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))
    if watch.found or left:
        pytest.fail(
            f"the parity world touched the disk, started a thread or reached the network: {watch.found[:5]}"
            f"{' and more' if len(watch.found) > 5 else ''}; left in its folder: {left}",
            pytrace=False,
        )


def test_the_world_writes_no_file_and_starts_no_thread(world: World) -> None:
    """Test rule 2 for the world itself, as far as it has run: nothing written, made or started, and no
    outgoing connection (the test's name is older than the network watch).
    The fixture checks the same at the module's end, after every row and the app's shutdown."""
    assert world.watch.found == []
    assert [(what, got is world.client.app) for what, got in world.watch.checks] == FREEZE_ONLY
    assert proxy_keys() == []
    assert app_tasks(world.client) == []
    assert list(world.client.app.state.chl.settings.state_dir.iterdir()) == []


def soon() -> str:
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


COUNTER = itertools.count(1)
PROBES: dict[str, Probe] = {}


# The favourable states a probe can build, by name: a closed vocabulary (the PR 51 architecture review, candidate A).
# A STANDING is what the caller is (step 8 maps these to roles and grants); a CONDITION is what the state is.
STANDINGS: dict[str, str] = {
    "assignee": "the ticket's current assignee",
    "author": "the author of the comment",
    "creator": "the agent that created the ticket",
    "crewhub_lead": "the crewhub lead's own admin-scope key",
    "delegation": "an owner-confirmed delegation to the admin key",
    "milestone_owner": "the milestone's owner agent",
    "not_assignee": "an agent that is not the ticket's assignee",
    "original_asker": "the agent that asked the wait, while still a member of the project",
    "owner": "the instance owner (the unfavourable admin is the second admin, ADMIN2)",
    "parent_assignee": "the assignee of the parent ticket",
    "project_lead": "the project's own lead agent",
    "project_admin": (
        "an agent with a live project_admin right scoped to the target's project (a right for every "
        "project, project NULL, is shown on global labels)"
    ),
    "project_member": "a member of the project",
    "requested_lead": "the release's requested lead",
    "round_asker": "the agent that asked the round, while still a member of the project or the ticket's assignee",
    "uploader": "the uploader of the attachment",
    "wait_addressed_to_them": "the person the ticket's wait is addressed to",
}
CONDITIONS: dict[str, str] = {
    "asks_a_person": "the wait or the question is addressed to a person",
    "draft": "the release is a draft",
    "no_lead_change": "the change does not touch the requested lead",
    "no_member_change": "the change does not touch the release's members",
    "not_rejected": "the ticket was not rejected",
    "open_publish_request": "a publish request is open",
    "outside_done": "the move is not inside Done",
    "plain_update": "a plain progress update, not a question card",
    "same_project": "both tickets are of the same project",
    "untagged": "the release has no tag",
}
CONDS = ("state", "author")  # what a probe's unfavourable state is


@dataclass(frozen=True)
class Meta:
    """What a probe's states are, as data.

    `cond`: what the unfavourable state is: `author` (the caller is not the author) or `state` (anything else).
    `states`: the names of the favourable states the probe's body builds (`STANDINGS` or `CONDITIONS`); the body
    takes one of them, or None for the unfavourable state. A probe with no names builds one state for both: it can
    only show `Y` or `-`, except for the `admin` kind, whose unfavourable request is always the second admin
    (`ADMIN2`, the owner-only rows). `standing`: per caller kind whose catalogue letter is `C` or `O`, the favourable
    states it is shown in (each must be allowed; the unfavourable one refused). Written only where it is not the
    probe's one state: with one state, every `C` or `O` cell is shown in it (`standing_of`). `roads`: the (method, route template)
    the probe sends, needed when its action has more than one road in `ROADS`."""

    cond: str = "state"
    states: tuple[str, ...] = ()
    standing: tuple[tuple[str, tuple[str, ...]], ...] = ()
    roads: tuple[tuple[str, str], ...] = ()


META: dict[str, Meta] = {}


def probe(
    action_id: str,
    cond: str = "state",
    *,
    states: tuple[str, ...] = (),
    standing: dict[str, str | tuple[str, ...]] | None = None,
    roads: tuple[tuple[str, str], ...] = (),
) -> Any:
    named = {k: (v,) if isinstance(v, str) else tuple(v) for k, v in (standing or {}).items()}

    def register(fn: Probe) -> Probe:
        PROBES[action_id] = fn
        META[action_id] = Meta(cond, states, tuple(sorted(named.items())), roads)
        return fn

    return register


# -- tickets --------------------------------------------------------------------------------------
@probe("ticket.create")
def _create(w: World, who: Any, state: str | None) -> Any:
    return w.send(who, "POST", "/api/tickets", json={"project": PROJECT, "title": "P"})


@probe("ticket.create_done")
def _create_done(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who, "POST", "/api/tickets", json={"project": PROJECT, "title": "P", "status": "done"}
    )


@probe("ticket.move_plan")
def _move_plan(w: World, who: Any, state: str | None) -> Any:
    return w.move(w.ticket(), "planned", who)


@probe("ticket.move_work")
def _move_work(w: World, who: Any, state: str | None) -> Any:
    return w.move(w.planned(), "in_progress", who)


@probe("ticket.close")
def _close(w: World, who: Any, state: str | None) -> Any:
    return w.move(w.in_progress(), "done", who)


@probe("ticket.set_fields", roads=(("PATCH", "/api/tickets/{ref}"),))
def _set_fields(w: World, who: Any, state: str | None) -> Any:
    return w.patch(w.ticket(), who, priority="high")


def give(w: World, key: str, who: Any) -> None:
    """Make `who` the assignee (the favourable state of every "the assignee" condition)."""
    w.patched(key, assigneeId=who.id)


@probe(
    "ticket.reorder",
    states=("outside_done",),
)
def _reorder(w: World, who: Any, state: str | None) -> Any:
    good = state == "outside_done"
    key = w.planned() if good else w.done()  # a reorder inside Done is a person's
    return w.move(key, "planned" if good else "done", who)


@probe("ticket.reject")
def _reject(w: World, who: Any, state: str | None) -> Any:
    return w.move(w.in_progress(), "done", who, resolution="rejected", reason="no")


@probe(
    "ticket.reopen",
    states=("not_rejected",),
)
def _reopen(w: World, who: Any, state: str | None) -> Any:
    good = state == "not_rejected"
    key = w.done() if good else w.in_progress()
    if not good:  # a rejection is never an agent's to take back
        assert w.move(key, "done", resolution="rejected", reason="no").status_code == 200
    return w.move(key, "planned", who)


@probe("ticket.archive", roads=(("POST", "/api/tickets/{ref}/archive"),))
def _archive(w: World, who: Any, state: str | None) -> Any:
    key = w.done()
    return w.send(who, "POST", f"/api/tickets/{key}/archive", json={"version": w.version(key)})


@probe("ticket.unarchive")
def _unarchive(w: World, who: Any, state: str | None) -> Any:
    key = w.done()
    arch = w.admin("POST", f"/api/tickets/{key}/archive", json={"version": w.version(key)})
    assert arch.status_code == 200, arch.text
    w.changed(key)
    return w.send(who, "POST", f"/api/tickets/{key}/unarchive", json={"version": w.version(key)})


@probe("ticket.mark_ready")
def _mark_ready(w: World, who: Any, state: str | None) -> Any:
    key = w.in_progress()
    return w.send(
        who,
        "POST",
        f"/api/tickets/{key}/ready-for-deploy",
        json={"version": w.version(key), "ready": True},
    )


@probe("ticket.edit_text", states=("assignee",))
def _edit_text(w: World, who: Any, state: str | None) -> Any:
    good = state == "assignee"
    key = w.ticket()
    if good and who.kind == "agent":
        give(w, key, who)
    return w.patch(key, who, title="Edited")


@probe("ticket.assign")
def _assign(w: World, who: Any, state: str | None) -> Any:
    return w.patch(w.ticket(), who, assigneeId=WHO["agent"].id)


@probe(
    "ticket.set_wait",
    roads=(("PATCH", "/api/tickets/{ref}"),),
    states=("assignee",),
)
def _set_wait(w: World, who: Any, state: str | None) -> Any:
    good = state == "assignee"
    key = w.ticket()
    if good and who.kind == "agent":
        give(w, key, who)
    return w.patch(key, who, waitingOnId="member-a")


@probe(
    "ticket.park",
    states=("not_assignee",),
)
def _park(w: World, who: Any, state: str | None) -> Any:
    good = state == "not_assignee"
    key = w.planned()
    if not good and who.kind == "agent":
        give(w, key, who)  # an agent never parks its own ticket
    return w.send(
        who,
        "PUT",
        f"/api/tickets/{key}/park",
        json={"version": w.version(key), "until": soon(), "reason": "later"},
    )


@probe("ticket.unpark")
def _unpark(w: World, who: Any, state: str | None) -> Any:
    key = w.planned()
    parked = w.admin(
        "PUT",
        f"/api/tickets/{key}/park",
        json={"version": w.version(key), "until": soon(), "reason": "later"},
    )
    assert parked.status_code == 200, parked.text
    w.changed(key)
    return w.send(who, "DELETE", f"/api/tickets/{key}/park?version={w.version(key)}")


@probe("ticket.quick_ask")
def _quick_ask(w: World, who: Any, state: str | None) -> Any:
    return w.send(who, "POST", "/api/quick-ask", json={"target": PROJECT, "text": "q"})


@probe("ticket.override_rules")
def _override_rules(w: World, who: Any, state: str | None) -> Any:
    key = w.ticket()
    return w.send(who, "PUT", f"/api/tickets/{key}/rules", json={"overrides": {}, "revision": 0})


@probe("ticket.create_override_rules")
def _create_override(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who,
        "POST",
        "/api/tickets",
        json={"project": PROJECT, "title": "P", "ruleOverrides": {}},
    )


# -- comments and cards ---------------------------------------------------------------------------
def setup_author(who: Principal, own: bool = True) -> Principal:
    """Only for creating the target. An admin key cannot author it, but the same agent's
    ordinary key can. A service cannot author it at all, so it acts on two other authors'
    objects. The request being judged always carries the original scoped principal."""
    if not own:
        return WHO["admin"] if who is not WHO["admin"] else WHO["member"]
    if who is WHO["admin_key"]:
        assert WHO["operator"].id == who.id
        return WHO["operator"]
    if who is WHO["service"]:
        return WHO["operator"]
    return who


def comment_by(w: World, author: Any, key: str) -> str:
    made = w.send(author, "POST", f"/api/tickets/{key}/comments", json={"bodyMarkdown": "hello"})
    assert made.status_code == 201, made.text
    return str(made.json()["comment"]["id"])


@probe("comment.create", roads=(("POST", "/api/tickets/{ref}/comments"),))
def _comment(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who, "POST", f"/api/tickets/{w.ticket()}/comments", json={"bodyMarkdown": "hello"}
    )


@contextlib.contextmanager
def hello_enabled(w: World) -> Iterator[None]:
    """Set up availability through the same revision-checked domain write as the switch route."""
    app = w.client.app.state.chl  # type: ignore[attr-defined]
    enabled, revision = plugins.state_of(app.db, project_id(w, PROJECT), "hello")
    if enabled:
        yield
        return
    on, changed = plugins.set_enabled(
        app, PROJECT, "hello", True, revision=revision, principal=WHO["admin"]
    )
    assert on
    try:
        yield
    finally:
        restored, _ = plugins.set_enabled(
            app, PROJECT, "hello", False, revision=changed, principal=WHO["admin"]
        )
        assert not restored


@probe("plugin.hello.say_hello")
def _hello(w: World, who: Any, state: str | None) -> Any:
    with hello_enabled(w):
        key = w.ticket()
        got = w.send(who, "POST", f"/api/plugins/hello/tickets/{key}/say-hello")
        comments = w.admin("GET", f"/api/tickets/{key}/comments").json()["comments"]
        if got.status_code == 201:
            (comment,) = comments
            assert comment["id"] == got.json()["commentId"] and comment["author"]["id"] == who.id
            assert comment["bodyMarkdown"] == "Hello from the hello plugin: Hello, world"
        else:
            assert got.status_code == 403 and not comments
        return got


@probe(
    "comment.edit_own",
    cond="author",
    states=("author",),
)
def _comment_edit(w: World, who: Any, state: str | None) -> Any:
    good = state == "author"
    key = w.ticket()
    author = setup_author(who, good)
    if who.kind == "agent" and good:
        give(w, key, who)
    cid = comment_by(w, author, key)
    return w.send(who, "PATCH", f"/api/comments/{cid}", json={"bodyMarkdown": "edited"})


@probe(
    "comment.delete",
    cond="author",
    states=("author",),
)
def _comment_delete(w: World, who: Any, state: str | None) -> Any:
    good = state == "author"
    key = w.ticket()
    author = setup_author(who, good)
    cid = comment_by(w, author, key)
    return w.send(who, "DELETE", f"/api/comments/{cid}")


@probe("comment.erase_text", roads=(("POST", "/api/comments/{comment_id}/erase"),))
def _comment_erase(w: World, who: Any, state: str | None) -> Any:
    cid = comment_by(w, WHO["admin"], w.ticket())
    assert w.admin("DELETE", f"/api/comments/{cid}").status_code == 204
    return w.send(
        who, "POST", f"/api/comments/{cid}/erase", json={"what": "text", "editedAt": None}
    )


@probe("ticket.progress", states=("assignee",))
def _progress(w: World, who: Any, state: str | None) -> Any:
    """A question card: an ordinary agent may ask it only as the ticket's assignee (the lead and an operator always)."""
    good = state == "assignee"
    key = w.ticket()
    if good and who.kind == "agent" and who.id == WHO["agent"].id:
        give(w, key, who)
    return w.send(
        who, "POST", f"/api/tickets/{key}/progress", json={"kind": "question", "text": "Which one?"}
    )


@probe("ticket.link", roads=(("POST", "/api/tickets/{ref}/blockers"),), states=("same_project",))
def _link(w: World, who: Any, state: str | None) -> Any:
    good = state == "same_project"
    key = w.ticket()
    other = w.ticket()
    if not good:  # a blocker on a ticket of another project
        made = w.admin("POST", "/api/tickets", json={"project": "acme-reach", "title": "X"})
        assert made.status_code == 201, made.text
        other = str(made.json()["ticket"]["key"])
    return w.send(who, "POST", f"/api/tickets/{key}/blockers", json={"by": other})


@probe(
    "ticket.withdraw_wait",
    standing={"member": "wait_addressed_to_them", "agent": "assignee", "router": "assignee"},
    states=("assignee", "wait_addressed_to_them"),
)
def _withdraw(w: World, who: Any, state: str | None) -> Any:
    key = w.ticket()
    if who.kind == "agent" and state == "assignee":
        give(w, key, who)  # the assignee withdraws
    # a person withdraws a wait addressed to them
    asked = "member-a" if state == "wait_addressed_to_them" else "member-b"
    w.patched(key, waitingOnId=asked)
    return w.send(who, "POST", f"/api/tickets/{key}/withdraw")


# -- settings and project administration (people and the owner) -----------------------------------
@probe(
    "project.links",
    roads=(("POST", "/api/projects/{slug}/links"),),
    standing={"admin": "owner"},
)
def _project_links(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who,
        "POST",
        f"/api/projects/{PROJECT}/links",
        json={"label": "Docs", "url": "https://example.test/docs"},
    )


@probe("settings.instance_brand", standing={"admin": "owner"})
def _brand(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who, "PUT", "/api/instance/brand", json={"subtitle": "Acme", "markColour": "#112233"}
    )


@probe("settings.users", roads=(("POST", "/api/users"),))
def _users(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who,
        "POST",
        "/api/users",
        json={"id": f"u-{next(COUNTER)}", "displayName": "U", "role": "member"},
    )


@probe("settings.users_admin", roads=(("POST", "/api/users"),), standing={"admin": "owner"})
def _users_admin(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who,
        "POST",
        "/api/users",
        json={"id": f"a-{next(COUNTER)}", "displayName": "A", "role": "admin"},
    )


@probe(
    "ticket.subtask",
    roads=(("POST", "/api/tickets"),),
    states=("parent_assignee",),
)
def _subtask(w: World, who: Any, state: str | None) -> Any:
    good = state == "parent_assignee"
    parent = w.ticket()
    if good and who.kind == "agent":
        give(w, parent, who)
    return w.send(
        who, "POST", "/api/tickets", json={"project": PROJECT, "title": "S", "parent": parent}
    )


@probe("project.reports", roads=(("POST", "/api/projects/{slug}/reports"),))
def _report(w: World, who: Any, state: str | None) -> Any:
    return w.send(
        who, "POST", f"/api/projects/{PROJECT}/reports", json={"title": "R", "summary": "s"}
    )


@probe("project.features", states=("delegation",))
def _features(w: World, who: Any, state: str | None) -> Any:
    """Turning a feature on, on a new project (an allowed request changes it: off before)."""
    slug = new_project(w)["slug"]
    got = w.admin("GET", f"/api/projects/{slug}/features").json()["features"]
    feature = next(f for f in got if f["key"] == "milestones")
    assert feature["value"] is False, feature
    sent = sent_by(
        w,
        who,
        state == "delegation",
        "PUT",
        f"/api/projects/{slug}/features",
        json={"key": "milestones", "value": True, "revision": feature.get("revision", 0)},
    )
    wrote(
        sent, lambda b: next(f for f in b["features"] if f["key"] == "milestones")["value"] is True
    )
    return sent


@probe("settings.templates", roads=(("POST", "/api/ticket-templates/starters"),))
def _templates(w: World, who: Any, state: str | None) -> Any:
    return w.send(who, "POST", "/api/ticket-templates/starters")


@probe("settings.assistant", standing={"admin": "owner"})
def _assistant(w: World, who: Any, state: str | None) -> Any:
    return w.send(who, "PUT", "/api/assistant", json={})


@probe(
    "settings.global_feature",
    roads=(("PUT", "/api/features/global/{key}"),),
    standing={"admin": "owner"},
)
def _global_feature(w: World, who: Any, state: str | None) -> Any:
    got = w.admin("GET", "/api/features/global/agent_write_boundary").json()["feature"]
    return w.send(
        who,
        "PUT",
        "/api/features/global/agent_write_boundary",
        json={"value": "log", "revision": got["revision"]},
    )


# -- the ten rows the step 2 reviews doubted most (CL-850, the coordinator's condition d) ---------
def releases_on(w: World, slug: str) -> None:
    """The releases feature of a new project on, by the domain's own write (its route is async)."""
    app = w.client.app.state.chl  # type: ignore[attr-defined]
    features.set_feature(
        app.db,
        app.bus,
        slug,
        "releases",
        True,
        revision=0,
        actor_id=OWNER_ID,
        authorization=WHO["admin"],
        owner_user_id=OWNER_ID,
    )


def release(w: World, *, request: bool = False, own_note: bool = False) -> dict[str, Any]:
    """A draft release on a project of its own (a project holds one draft), led by the project's
    designated lead: the project, its releases feature, a repo and target, one Done ticket, the release."""
    n = next(COUNTER)
    slug, key = f"par{n}", "P" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    w.made(
        projects.create_project,
        json={"slug": slug, "key": key, "name": slug, "leadId": PROJECT_LEAD},
    )
    releases_on(w, slug)
    made = w.made(
        repos.create_repo,
        slug,
        json={"owner": "acme", "name": slug, "defaultBranch": "main", "releaseScheme": "semver"},
    )
    w.made(
        repos.put_release_target,
        slug,
        json={
            "projectRevision": w.made(projects.get_project, slug)["project"]["revision"],
            "repoId": made["repo"]["id"],
            "seen": {"repo": f"acme/{slug}", "branch": "main"},
        },
    )
    if own_note:
        revision = w.made(projects.get_project, slug)["project"]["revision"]
        w.made(projects.patch_project, slug, json={"appNote": "own", "revision": revision})
    # an admin creates it already Done: one step instead of four
    ticket = w.made(
        tickets.create_ticket, json={"project": slug, "title": "Ship", "status": "done"}
    )["ticket"]
    created = w.made(
        releases.create_release,
        slug,
        json={
            "tickets": [{"id": ticket["id"], "version": ticket["version"]}],
            "version": "1.0.0",
        },
    )["release"]
    rid, revision = created["id"], created["revision"]
    if request:
        asked = w.made(releases.request_publish, rid, json={"revision": revision})
        revision = asked["release"]["revision"]
    return {"id": rid, "slug": slug, "repo": slug, "revision": revision}


SHA = "0123456789abcdef0123456789abcdef01234567"  # a fixed 40-hex test value, no secret


@probe(
    "release.tag",
    states=("open_publish_request",),
)
def _release_tag(w: World, who: Any, state: str | None) -> Any:
    good = state == "open_publish_request"
    r = release(w, request=good)  # the designated lead records a tag only while a request is open
    return w.send(
        who,
        "POST",
        f"/api/releases/{r['id']}/tag",
        json={
            "revision": r["revision"],
            "url": f"https://github.com/acme/{r['repo']}/releases/tag/v1.0.0",
            "sha": SHA,
        },
    )


@probe("release.app_note")
def _release_app_note(w: World, who: Any, state: str | None) -> Any:
    r = release(w, own_note=True)
    return w.send(
        who,
        "POST",
        f"/api/releases/{r['id']}/app-note",
        json={"revision": r["revision"], "skipped": "no app note"},
    )


@probe(
    "release.edit",
    standing={
        "member": "no_lead_change",
        "agent": "requested_lead",
        "designated_lead": "no_lead_change",  # the project's lead is the release's requested lead in both states
        "operator": "requested_lead",
    },
    states=("requested_lead", "no_lead_change"),
)
def _release_edit(w: World, who: Any, state: str | None) -> Any:
    r = release(w)
    if who.kind == "agent" and who.agent_role == "lead" and state == "requested_lead":
        done = w.admin(
            "PATCH",
            f"/api/releases/{r['id']}",
            json={"revision": r["revision"], "requestedLeadId": who.id},
        )
        assert done.status_code == 200, done.text
        r["revision"] = done.json()["release"]["revision"]
    # a lead change is an admin's; the requested lead (or a member) changes the rest
    change = (
        {"title": "T"}
        if state in ("requested_lead", "no_lead_change")
        else {"requestedLeadId": OTHER_AGENT}
    )
    return w.send(
        who, "PATCH", f"/api/releases/{r['id']}", json={"revision": r["revision"], **change}
    )


def membership(w: World, agent_id: str, yes: bool) -> None:
    """Make an agent a member of PROJECT or not (the unfavourable state of a standing)."""
    with w.client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            "DELETE FROM agent_projects WHERE agent_id = ? AND project_id ="
            " (SELECT id FROM projects WHERE slug = ?)",
            (agent_id, PROJECT),
        )
        if yes:
            conn.execute(
                "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
                " SELECT ?, id, ?, '2026-10-10T00:00:00Z' FROM projects WHERE slug = ?",
                (agent_id, OWNER_ID, PROJECT),
            )


@contextlib.contextmanager
def proposal_membership(w: World, who: Principal, good: bool) -> Iterator[None]:
    ordinary = who.kind == "agent" and who.id in (WHO["agent"].id, WHO["operator"].id)
    if ordinary:
        membership(
            w, who.id, good
        )  # the project's lead or a member proposes; the operator flag alone does not
    try:
        yield
    finally:
        if who.id == WHO["agent"].id:
            membership(w, who.id, True)  # catalog-lead is a member of PROJECT in every other probe
        elif who.id == WHO["operator"].id:
            membership(w, who.id, False)


@probe(
    "automation.propose",
    roads=(("POST", "/api/projects/{slug}/automations/proposals"),),
    states=("project_member",),
)
def _propose(w: World, who: Any, state: str | None) -> Any:
    w.label("board")  # the rule's label
    with proposal_membership(w, who, state == "project_member"):
        return w.send(
            who,
            "POST",
            f"/api/projects/{PROJECT}/automations/proposals",
            json={
                "reason": "r",
                "automation": {
                    "name": "Label new tickets",
                    "when": {"type": "created"},
                    "actions": [{"type": "add_label", "label": "board"}],
                },
            },
        )


def draft_attachment(w: World, uploader: Any) -> str:
    """An unbound upload of `uploader`, as `UploadService` stores its row (no file on disk)."""
    import hashlib

    from crewhub_loops.ids import PREFIXES, new_id
    from crewhub_loops.timeutil import now_iso, utcnow
    from crewhub_loops.uploads import store

    at_id = new_id(PREFIXES["attachment"])
    with w.client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256,"
            " width, height, storage_key, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                at_id,
                uploader.id,
                "n.txt",
                "text/plain",
                5,
                hashlib.sha256(b"hello").hexdigest(),
                None,
                None,
                store.storage_key(at_id, utcnow()),
                now_iso(),
            ),
        )
    return at_id


@probe(
    "attachment.delete",
    cond="author",
    states=("uploader",),
)
def _attachment_delete(w: World, who: Any, state: str | None) -> Any:
    """A BOUND attachment: the uploader binds it to a ticket (a comment), then `who` deletes it. The
    draft is seeded as the upload road stores it (its row; no file: the delete reads only the row)."""
    good = state == "uploader"
    uploader = setup_author(who, good)
    key = w.ticket()
    if uploader.kind == "agent":
        give(w, key, uploader)
    attachment = draft_attachment(w, uploader)
    bound = w.send(
        uploader,
        "POST",
        f"/api/tickets/{key}/comments",
        json={"bodyMarkdown": "see", "attachmentIds": [attachment]},
    )
    assert bound.status_code == 201, bound.text
    return w.send(who, "DELETE", f"/api/attachments/{attachment}")


@probe("card.answer", roads=(("POST", "/api/tickets/{ref}/grill/{position}/answer"),))
def _card_answer(w: World, who: Any, state: str | None) -> Any:
    key = w.ticket()
    asker = WHO["agent"]
    give(w, key, asker)
    asked = w.send(asker, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Why?"]})
    assert asked.status_code in (200, 201), asked.text
    return w.send(who, "POST", f"/api/tickets/{key}/grill/1/answer", json={"text": "Because"})


def wrote(got: Any, shows: Callable[[dict[str, Any]], bool], status: int = 200) -> None:
    """A positive row proves its write: an allowed request is a 200 (a 201 for a create) whose answer shows the change
    (a 2xx that changed nothing must not pass as allowed)."""
    if got.status_code < 300:
        assert got.status_code == status, got.text
        assert shows(got.json()), got.text


CHECKLIST_RULE = (
    "au_PARITYCHECKLIST"  # the one seeded rule (state off) the checklist rows' lists name
)


def checklist_line(w: World) -> tuple[str, str, str]:
    """A fresh ticket with ONE list of one line, as an automation's `add_checklist` action leaves it (rows seeded in
    memory, the rule is never run): the automation is `off`, in the ticket's own project, with a well-formed action.
    The row proves who may tick a line, not how a list is made."""
    from crewhub_loops.ids import PREFIXES, new_id
    from crewhub_loops.timeutil import now_iso

    key = w.ticket()
    now = now_iso()
    checklist, item = new_id(PREFIXES["checklist"]), new_id(PREFIXES["checklist_item"])
    with w.client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        ticket_id, project_id = conn.execute(
            "SELECT id, project_id FROM tickets WHERE key = ?", (key,)
        ).fetchone()
        if "checklist_rule" not in w.seeded:
            conn.execute(
                "INSERT INTO automations (id, project_id, name, state, when_type, actions_json,"
                " created_by, created_at, updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    CHECKLIST_RULE,
                    project_id,
                    "Checklist",
                    "off",
                    "created",
                    '[{"type": "add_checklist", "title": "Check", "items": ["One"]}]',
                    OWNER_ID,
                    now,
                    OWNER_ID,
                    now,
                ),
            )
            w.seeded.add("checklist_rule")
        conn.execute(
            "INSERT INTO ticket_checklists (id, ticket_id, automation_id, title, created_at)"
            " VALUES (?,?,?,?,?)",
            (checklist, ticket_id, CHECKLIST_RULE, "Check", now),
        )
        conn.execute(
            "INSERT INTO ticket_checklist_items (id, checklist_id, position, text) VALUES (?,?,?,?)",
            (item, checklist, 0, "One"),
        )
    return key, checklist, item


@probe("ticket.checklist")
def _checklist(w: World, who: Any, state: str | None) -> Any:
    """A person ticks the one line of a seeded list (`checklist_line`, a fresh ticket per request): an allowed tick
    is a 200 and is the caller's; the caller then unticks it and the attribution clears."""
    key, checklist, item = checklist_line(w)
    road = f"/api/tickets/{key}/checklists/{checklist}/items/{item}"

    def done_by() -> Any:
        db = w.client.app.state.chl.db  # type: ignore[attr-defined]
        row = db.query_one("SELECT done_by FROM ticket_checklist_items WHERE id = ?", (item,))
        return row["done_by"]

    got = w.send(who, "PUT", road, json={"done": True})
    wrote(got, lambda _: done_by() == who.id)
    if got.status_code == 200:
        cleared = w.send(who, "PUT", road, json={"done": False})
        assert cleared.status_code == 200, cleared.text
        assert done_by() is None
    return got


def archive_report_batch(w: World, slug: str, who: Principal) -> Any:
    from datetime import timedelta

    from crewhub_loops.timeutil import to_iso, utcnow

    base = f"/api/projects/{slug}/reports"
    made = w.admin("POST", base, json={"title": "Old", "summary": "s"})
    assert made.status_code == 201, made.text
    number = int(made.json()["report"]["number"])
    with w.client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            "UPDATE reports SET created_at = ? WHERE number = ? AND project_id ="
            " (SELECT id FROM projects WHERE slug = ?)",
            (to_iso(utcnow() - timedelta(days=30)), number, slug),
        )
    preview = w.admin("GET", f"{base}/archive/preview", params={"olderThanDays": 7}).json()
    assert preview["count"] == 1, preview
    reports = [{"number": r["number"], "version": r["version"]} for r in preview["reports"]]
    return w.send(who, "POST", f"{base}/archive", json={"olderThanDays": 7, "reports": reports})


@probe("project.reports_bulk", roads=(("POST", "/api/projects/{slug}/reports/archive"),))
def _reports_bulk(w: World, who: Any, state: str | None) -> Any:
    """Each request on a project of its own with exactly ONE report, made 30 days old: the preview (7 days) lists it,
    the caller confirms it, and an allowed archive takes exactly that one; the batch is undone after."""
    project = new_project(w)
    base = f"/api/projects/{project['slug']}/reports"
    got = archive_report_batch(w, project["slug"], who)
    if got.status_code < 300:
        body = got.json()
        undone = w.admin("POST", f"{base}/archive/{body['batch']}/undo")  # before any assertion
        assert got.status_code == 200, got.text
        assert (body["count"], body["changed"], body["added"]) == (1, [], []), body
        assert undone.status_code == 200, undone.text
    archive_fixture_project(w, project)
    return got


# -- S4 (CL-850 follow-up): deploy.manage. The owner's press pins the branch's commit, read through the app's seam
# `deploy_head.resolver(state)`: the world's fake answers a fixed sha, so no credential file is read and no request
# leaves the process. Nothing claims or runs the deploy (no operator, no runner): each allowed press is cancelled.
DEPLOY_SHA = SHA
DEPLOY_SLUG, DEPLOY_KEY = "deployp", "DPLY"
DEPLOY_SEEN = {"repo": f"acme/{DEPLOY_SLUG}", "branch": "main", "sha": DEPLOY_SHA}


def deploy_seen(w: World) -> dict[str, Any]:
    """What the owner saw: the target, its commit and the one ready ticket."""
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    ticket = db.query_one("SELECT id FROM tickets WHERE key = ?", (f"{DEPLOY_KEY}-1",))
    return {**DEPLOY_SEEN, "tickets": [ticket["id"]]}


def fake_head(owner: str, name: str, branch: str) -> Any:
    """The commit of any branch: a fixed 40-hex sha (the seam's `HeadResolver`)."""
    from crewhub_loops.domain.deploy_head import Head

    return Head(DEPLOY_SHA)


def deploy_world(w: World) -> str:
    """A project of its own, made once by the first press and cached on the world (no other row shares it): the deploy
    feature on, a repo through the repos road set as the release target at the project's current revision, and one
    unarchived In progress ticket marked ready for deploy; the fake sha installed at the seam. Each answer's status is
    asserted where it is made, before its body is read. Returns that ticket's key."""
    from crewhub_loops.domain.deploy_head import SERVICE_KEY

    ticket = f"{DEPLOY_KEY}-1"
    if "deploy_world" in w.seeded:
        return ticket
    base = f"/api/projects/{DEPLOY_SLUG}"

    def ok(got: Any, status: int) -> Any:
        assert got.status_code == status, got.text
        return got.json()

    ok(
        w.admin(
            "POST",
            "/api/projects",
            json={
                "slug": DEPLOY_SLUG,
                "key": DEPLOY_KEY,
                "name": DEPLOY_SLUG,
                "leadId": PROJECT_LEAD,
            },
        ),
        201,
    )
    ok(
        w.admin("PUT", f"{base}/features", json={"key": "deploy", "value": True, "revision": 0}),
        200,
    )
    repo = ok(
        w.admin(
            "POST",
            f"{base}/repos",
            json={"owner": "acme", "name": DEPLOY_SLUG, "defaultBranch": "main"},
        ),
        201,
    )["repo"]["id"]
    revision = ok(w.admin("GET", base), 200)["project"]["revision"]
    ok(
        w.admin(
            "PUT",
            f"{base}/release-target",
            json={
                "projectRevision": revision,
                "repoId": repo,
                "seen": {"repo": f"acme/{DEPLOY_SLUG}", "branch": "main"},
            },
        ),
        200,
    )
    made = ok(
        w.admin(
            "POST",
            "/api/tickets",
            json={"project": DEPLOY_SLUG, "title": "Ship", "status": "in_progress"},
        ),
        201,
    )["ticket"]
    assert made["key"] == ticket, made
    ok(
        w.admin(
            "POST",
            f"/api/tickets/{ticket}/ready-for-deploy",
            json={"version": made["version"], "ready": True},
        ),
        200,
    )
    w.client.app.state.chl.services[SERVICE_KEY] = fake_head  # type: ignore[attr-defined]
    w.seeded.add("deploy_world")
    return ticket


@probe(
    "deploy.manage",
    standing={"admin": "owner"},
    roads=(("POST", "/api/projects/{slug}/deploys"),),
)
def _deploy(w: World, who: Any, state: str | None) -> Any:
    """The press. A person passes the road's `require_human` and the domain's owner check refuses all but the owner
    (`owner_only`); an agent kind is refused by `require_human` first (`Humans only`). An allowed press is a 201
    holding the fake sha and the ready ticket; it is cancelled at once (a request nobody took ends), so the next
    press does not meet `deploy_in_flight`. The cancel is sent before any assertion, so it cannot hide the first
    failure."""
    from crewhub_loops.domain import deploy_head

    ticket = deploy_world(w)
    assert deploy_head.resolver(w.client.app.state.chl) is fake_head  # type: ignore[attr-defined]
    got = w.send(who, "POST", f"/api/projects/{DEPLOY_SLUG}/deploys", json=deploy_seen(w))
    if got.status_code < 300:
        deploy = got.json()["deploy"]
        cancelled = w.admin(
            "POST", f"/api/deploys/{deploy['id']}/cancel", json={"revision": deploy["revision"]}
        )
        wrote(
            got,
            lambda b: (
                (b["deploy"]["sha"], [t["key"] for t in b["deploy"]["tickets"]])
                == (DEPLOY_SHA, [ticket])
            ),
            status=201,
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["deploy"]["state"] == "cancelled", cancelled.text
    return got


# -- S3 (CL-850 follow-up): the admin key's delegation, all over HTTP. The crewhub lead's admin-scope key does an
# owner-confirmed write the way a real lead does it (CL-240): the owner's chat line, the bound write naming it in the
# `crewhub-request-message` header, the owner's click, the identical write again.
def owner_message(w: World) -> str:
    """A chat line from the owner to the crewhub lead, sent on the chat road: the message a delegated write names
    (the server reads nothing out of its words). One message binds one write."""
    made = w.admin(
        "POST",
        f"/api/dm/threads/{CREWHUB_LEAD.id}/messages",
        json={"bodyMarkdown": "Please do this.", "clientId": f"parity{next(COUNTER)}"},
    )
    assert made.status_code == 200, made.text
    return str(made.json()["message"]["id"])


def error_code(response: Any) -> Any:
    return response.json().get("error", {}).get("code") if response.content else None


def delegated(w: World, method: str, url: str, **kw: Any) -> Any:
    """The crewhub lead's key does one owner-confirmed write; the request (`url`, `kw`) is built once by the caller
    and sent unchanged, since the bound payload's hash covers every argument:

    1. an admin-scope key that is not the crewhub lead's, naming the same message, is refused by `require_lead`
       (403 `owner_only`): the other clause of the standing;
    2. the lead's write naming the message: 409 `confirmation_required`, whose `detail.delegationId` is read;
    3. the owner's click: `POST /api/delegations/{id}/confirm`;
    4. the identical write again: its answer is returned, for the row to judge;
    5. when it was allowed, the same write once more: 409 `delegation_used` (a delegation is used once).
    Any other answer at steps 1, 2, 3 or 5 fails the row.

    Not proved here: the key itself (the world's principals carry no key fingerprint, so `require_lead`'s check of a
    live admin-scope key row is skipped; the door tests cover keys), and the binding to the payload (a confirmed
    message refusing a changed body, 403 `delegation_invalid`): the cell does not need it and it would cost a
    request per row."""
    head = {"crewhub-request-message": owner_message(w)}
    other = w.send(WHO["admin_key"], method, url, headers=head, **kw)
    assert (other.status_code, error_code(other)) == (403, "owner_only"), other.text
    assert other.json()["error"]["message"].startswith(
        "Only the owner or crewhub lead may do this"
    ), other.text
    first = w.send(CREWHUB_LEAD, method, url, headers=head, **kw)
    assert (first.status_code, error_code(first)) == (409, "confirmation_required"), first.text
    ident = first.json()["error"]["detail"]["delegationId"]
    clicked = w.admin("POST", f"/api/delegations/{ident}/confirm")
    assert clicked.status_code == 200, clicked.text
    got = w.send(CREWHUB_LEAD, method, url, headers=head, **kw)
    if got.status_code < 300:
        again = w.send(CREWHUB_LEAD, method, url, headers=head, **kw)
        assert (again.status_code, error_code(again)) == (409, "delegation_used"), again.text
    return got


def sent_by(w: World, who: Any, confirmed: bool, method: str, url: str, **kw: Any) -> Any:
    """Send `who`'s request. An admin-scope key is sent as the crewhub lead's: `confirmed` (the probe's state
    `delegation`) goes through `delegated`; otherwise the lead sends it naming no message (refused: 403
    `delegation_invalid`, the cell's pin)."""
    if who.kind != "agent" or who.key_scope != "admin":
        return w.send(who, method, url, **kw)
    if confirmed:
        return delegated(w, method, url, **kw)
    return w.send(CREWHUB_LEAD, method, url, **kw)


# -- S1 and S2 (CL-850 follow-up): the six project-admin actions. A person is sent as is; an agent kind holds a
# project_admin right, granted by the owner on its own road (`project_admin_right`); the admin key is sent as the
# crewhub lead's, through `sent_by` and `delegated` (S3). Each request works on a target of its own.
AGENT_KINDS = ("agent", "designated_lead", "operator", "router")
RIGHT_OR_DELEGATION = {**dict.fromkeys(AGENT_KINDS, "project_admin"), "admin_key": "delegation"}


def project_id(w: World, slug: str) -> str:
    """A project's ID (a right names the project by ID, never by slug)."""
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    return str(db.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))["id"])


@contextlib.contextmanager
def project_admin_right(w: World, who: Any, slug: str | None) -> Iterator[None]:
    """While open, an agent caller holds a LIVE project_admin right on the project `slug`: granted by the owner
    through the function of `POST /api/agent-rights` with the project's ID, the answer checked to be that right on that project with
    `revokedAt` null, and revoked after. A person, or an admin-scope key (its standing is a delegation, S3), is
    sent as is: a grant to a person is refused. Once the right exists, its revoke is sent whatever happens next
    (the live check included) and is checked; when something failed before it, that first failure is raised and
    a failed revoke is only added to it as a note.

    A `C` probe opens it on the target's project in the favourable state and on OTHER in the unfavourable one: a
    live right on another project, not no right, so the row shows the right's scope."""
    if who.kind != "agent" or who.key_scope == "admin":
        yield
        return
    target = (
        project_id(w, slug) if slug is not None else None
    )  # global labels require a global grant
    right = w.made(
        rights.grant_right,
        json={"agentId": who.id, "right": "project_admin", "projectId": target},
    )["right"]
    first: BaseException | None = None
    try:
        assert (right["agentId"], right["projectId"], right["right"], right["revokedAt"]) == (
            who.id,
            target,
            "project_admin",
            None,
        ), right
        yield
    except BaseException as failed:
        first = failed
        raise
    finally:
        undone = revoke(w, right["id"])
        if undone and first is not None:
            first.add_note(f"and the right's revoke failed too: {undone}")
        elif undone:
            raise AssertionError(f"the right's revoke failed: {undone}")


def revoke(w: World, right_id: str) -> str:
    """Revoke a right; what went wrong, or "" when the answer shows it revoked."""
    try:
        gone = w.made(rights.revoke_right, right_id)
    except Exception as failed:  # it was refused, or it broke
        return repr(failed)
    return "" if gone["right"]["revokedAt"] is not None else str(gone)[:200]


@probe(
    "milestone.admin",
    states=("project_admin", "delegation"),
    standing=RIGHT_OR_DELEGATION,
    roads=(("PATCH", "/api/milestones/{ref}"),),
)
def _milestone_admin(w: World, who: Any, state: str | None) -> Any:
    ms = milestone(w)
    with project_admin_right(w, who, PROJECT if state == "project_admin" else OTHER):
        got = sent_by(
            w,
            who,
            state == "delegation",
            "PATCH",
            f"/api/milestones/{ms['key']}",
            json={"revision": ms["revision"], "title": "Renamed"},
        )
    wrote(got, lambda b: b["milestone"]["title"] == "Renamed")
    return got


@probe("project.admin_fields", states=("delegation",), roads=(("PATCH", "/api/projects/{slug}"),))
def _admin_fields(w: World, who: Any, state: str | None) -> Any:
    """A field only a human admin changes (the release setting that stays on the project). An agent holds a live
    right on the project: it passes the right check and is refused by the human-admin line after it (a right that
    failed to apply would answer "right required", not the pinned refusal)."""
    p = new_project(w)
    with project_admin_right(w, who, p["slug"]):
        got = sent_by(
            w,
            who,
            state == "delegation",
            "PATCH",
            f"/api/projects/{p['slug']}",
            json={"revision": p["revision"], "appNote": "own"},
        )
    wrote(got, lambda b: b["project"]["appNote"] == "own")
    return got


@probe(
    "project.configure",
    states=("project_admin", "delegation"),
    standing=RIGHT_OR_DELEGATION,
    roads=(("PATCH", "/api/projects/{slug}"),),
)
def _configure(w: World, who: Any, state: str | None) -> Any:
    """A field a project_admin right reaches (name, description, colour, icon)."""
    p = new_project(w)
    with project_admin_right(w, who, p["slug"] if state == "project_admin" else OTHER):
        got = sent_by(
            w,
            who,
            state == "delegation",
            "PATCH",
            f"/api/projects/{p['slug']}",
            json={"revision": p["revision"], "description": "Changed"},
        )
    wrote(got, lambda b: b["project"]["description"] == "Changed")
    return got


@probe(
    "project.labels",
    states=("project_admin", "delegation"),
    standing=RIGHT_OR_DELEGATION,
    roads=(("PATCH", "/api/projects/{slug}/labels/{label_id}"),),
)
def _labels(w: World, who: Any, state: str | None) -> Any:
    """A label of the project itself (a global label has its own roads and standing)."""
    n = next(COUNTER)
    label = w.made(projects.create_label, PROJECT, json={"name": f"pl{n}", "color": "coral"})[
        "label"
    ]
    with project_admin_right(w, who, PROJECT if state == "project_admin" else OTHER):
        got = sent_by(
            w,
            who,
            state == "delegation",
            "PATCH",
            f"/api/projects/{PROJECT}/labels/{label['id']}",
            json={"revision": label["revision"], "name": f"pl{n}b"},
        )
    wrote(got, lambda b: b["label"]["name"] == f"pl{n}b")
    return got


def new_repo(w: World, project: str = PROJECT) -> dict[str, Any]:
    given = {"owner": "acme", "name": f"r{next(COUNTER)}"}
    return dict(w.made(repos.create_repo, project, json=given)["repo"])


def change_repo(
    w: World, who: Any, slug: str, repo: dict[str, Any], confirmed: bool = False
) -> Any:
    got = sent_by(
        w,
        who,
        confirmed,
        "PATCH",
        f"/api/projects/{slug}/repos/{repo['id']}",
        json={
            "revision": repo["revision"],
            "defaultBranch": "dev",
            "seen": {"repo": repo["fullName"], "branch": repo["defaultBranch"]},
        },
    )
    wrote(got, lambda b: b["repo"]["defaultBranch"] == "dev")
    return got


@probe(
    "project.repos",
    states=("project_admin", "delegation"),
    standing=RIGHT_OR_DELEGATION,
    roads=(("PATCH", "/api/projects/{slug}/repos/{repo_id}"),),
)
def _repos(w: World, who: Any, state: str | None) -> Any:
    repo = new_repo(w)
    with project_admin_right(w, who, PROJECT if state == "project_admin" else OTHER):
        return change_repo(w, who, PROJECT, repo, state == "delegation")


@probe(
    "project.repo_admin",
    states=("delegation",),
    roads=(("POST", "/api/projects/{slug}/repos/{repo_id}/retire"),),
)
def _repo_admin(w: World, who: Any, state: str | None) -> Any:
    """Retiring a repo of its own, in a project of its own (never a release target); a retirement is undone, the
    unretire sent before any assertion so it cannot hide the first failure.

    An ordinary agent holds a live right on that project and first shows it by changing another repo
    through `project.repos`. A probe must be refused even with that right. The retire road's own check
    (`require_admin_or_lead`) refuses an ordinary agent before any right is read. The refusal shows the
    route's behaviour even when a valid right exists."""
    slug = new_project(w)["slug"]
    repo = new_repo(w, slug)
    base = f"/api/projects/{slug}/repos/{repo['id']}"
    with project_admin_right(w, who, slug):
        if who.kind == "agent" and who.key_scope != "admin":
            shown = change_repo(w, who, slug, new_repo(w, slug))
            if who is WHO["service"]:  # even a live grant cannot get the probe past its scope
                assert classify(shown, "project.repos", "service") == "refused", shown.text
            else:
                assert shown.status_code == 200, shown.text  # the right is live on this project
        got = sent_by(
            w,
            who,
            state == "delegation",
            "POST",
            f"{base}/retire",
            json={"revision": repo["revision"]},
        )
    if got.status_code < 300:
        revision = got.json()["repo"]["revision"]
        back = w.admin("POST", f"{base}/unretire", json={"revision": revision})
        wrote(got, lambda b: b["repo"]["retiredAt"] is not None)
        assert back.status_code == 200, back.text
        assert back.json()["repo"]["retiredAt"] is None, back.text
    return got


def new_project(w: World) -> dict[str, Any]:
    n = next(COUNTER)
    key = "Q" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    made = w.made(
        projects.create_project,
        json={"slug": f"prj{n}", "key": key, "name": f"prj{n}", "leadId": PROJECT_LEAD},
    )
    return dict(made["project"])


@probe("project.create_archive", states=("delegation",), roads=(("POST", "/api/projects"),))
def _project_create(w: World, who: Any, state: str | None) -> Any:
    n = next(COUNTER)
    key = "Z" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    got = sent_by(
        w,
        who,
        state == "delegation",
        "POST",
        "/api/projects",
        json={"slug": f"new{n}", "key": key, "name": f"new{n}", "leadId": PROJECT_LEAD},
    )
    wrote(got, lambda b: b["project"]["slug"] == f"new{n}", status=201)
    return got


@probe(
    "project.lead",
    roads=(("PATCH", "/api/projects/{slug}"),),
    states=("crewhub_lead",),
)
def _project_lead(w: World, who: Any, state: str | None) -> Any:
    """`leadId` alone. An agent kind holds a live right on the new project in both requests, so it passes the right
    check and is refused by the human-admin line after it (there is no separate lead-change sentence); it is not
    the crewhub lead, whose admin-scope key is its own door (the admin_key row)."""
    good = state == "crewhub_lead"
    if who.key_scope == "admin" and good:
        who = CREWHUB_LEAD  # the lead-only PATCH is the crewhub lead's own door (no delegation)
    if who.kind == "agent" and who.key_scope != "admin":
        db = w.client.app.state.chl.db  # type: ignore[attr-defined]
        flag = db.query_one("SELECT is_crewhub_lead FROM agents WHERE principal_id = ?", (who.id,))
        assert flag is not None and not flag["is_crewhub_lead"], who.id
    p = new_project(w)
    with project_admin_right(w, who, p["slug"]):
        got = w.send(
            who,
            "PATCH",
            f"/api/projects/{p['slug']}",
            json={"revision": p["revision"], "leadId": "loop-lead"},
        )
    wrote(got, lambda b: b["project"]["lead"]["id"] == "loop-lead")
    return got


# -- batch 1 (CL-850 part B): milestones, held tickets, grill cards, releases -----------------------
def milestones_on(w: World, project: str = PROJECT) -> None:
    """The project's `milestones` feature on (every milestone route answers 409 `feature_off` without it)."""
    if (project, "milestones") in w.features_on:
        return
    got = w.admin("GET", f"/api/projects/{project}/features").json()["features"]
    revision = next((f["revision"] for f in got if f["key"] == "milestones"), 0)
    made = w.admin(
        "PUT",
        f"/api/projects/{project}/features",
        json={"key": "milestones", "value": True, "revision": revision},
    )
    assert made.status_code == 200, made.text
    w.features_on.add((project, "milestones"))


def milestone(w: World, owner: str | None = None, project: str = PROJECT) -> dict[str, Any]:
    milestones_on(w, project)
    body: dict[str, Any] = {"title": "M"}
    if owner:
        body["ownerId"] = owner
    return dict(w.made(milestones.create_milestone, project, json=body)["milestone"])


def held_ticket(w: World, ms: dict[str, Any]) -> dict[str, Any]:
    return dict(
        w.made(milestone_members.create_held_ticket, ms["key"], json={"title": "H"})["ticket"]
    )


def organiser_state(w: World, who: Any, good: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """A milestone and a fresh, unassigned ticket of its project. Favourable: `who` owns the milestone (a lead agent
    only), in PROJECT. Unfavourable: an unowned milestone, of the other project (which no agent of the world leads) for
    every kind but the designated lead. The two states change the project AND the ownership; that is sound for the
    kinds sent here (agent, operator), which lead neither project, and their pin is the guard's own sentence. The
    designated lead stays in its own project in both states, so only the ownership changes: the project's own lead
    always passes, and its row shows `Y` (the owner's answer A on CL-850)."""
    slug = PROJECT if good or who.id == PROJECT_LEAD else OTHER
    leads = (
        good and who.kind == "agent" and who.agent_role == "lead"
    )  # only a lead agent can own one
    ms = milestone(w, who.id if leads else None, slug)
    return ms, dict(w.made(tickets.create_ticket, json={"project": slug, "title": "T"})["ticket"])


@probe("milestone.delete")
def _milestone_delete(w: World, who: Any, state: str | None) -> Any:
    ms = milestone(w)
    return w.send(who, "DELETE", f"/api/milestones/{ms['key']}?revision={ms['revision']}")


@probe(
    "milestone.members",
    roads=(("POST", "/api/milestones/{ref}/attach"),),
    states=("milestone_owner",),
)
def _milestone_members(w: World, who: Any, state: str | None) -> Any:
    good = state == "milestone_owner"
    ms, t = organiser_state(w, who, good)
    got = w.send(
        who,
        "POST",
        f"/api/milestones/{ms['key']}/attach",
        json={"revision": ms["revision"], "tickets": [{"id": t["id"], "version": t["version"]}]},
    )
    if (
        got.status_code < 300
    ):  # allowed: the ticket is attached, not a no-op (it was in no milestone)
        assert [a["id"] for a in got.json()["attached"]] == [t["id"]], got.text
    return got


@probe(
    "ticket.milestone",
    states=("milestone_owner",),
)
def _ticket_milestone(w: World, who: Any, state: str | None) -> Any:
    good = state == "milestone_owner"
    ms, t = organiser_state(w, who, good)
    if who.kind == "agent" and who.id != PROJECT_LEAD:
        # the designated lead's ticket stays unassigned: its row shows the lead's standing, no assignment beside it
        give(w, t["key"], who)
        w.changed(t["key"])
    got = w.patch(t["key"], who, milestoneId=ms["id"])
    if got.status_code < 300:  # allowed: the ticket now holds the milestone
        assert got.json()["ticket"]["milestone"]["id"] == ms["id"], got.text
    return got


@probe("ticket.release_held")
def _release_held(w: World, who: Any, state: str | None) -> Any:
    t = held_ticket(w, milestone(w))
    return w.patch(t["key"], who, held=False)


@probe("milestone.handoff", roads=(("POST", "/api/milestones/{ref}/handoff"),))
def _milestone_handoff(w: World, who: Any, state: str | None) -> Any:
    ms = milestone(w)
    t = held_ticket(w, ms)
    return w.send(
        who,
        "POST",
        f"/api/milestones/{ms['key']}/handoff",
        json={
            "revision": ms["revision"],
            "tickets": [{"id": t["id"], "version": t["version"]}],
            "requestId": f"req-{next(COUNTER):06d}",
        },
    )


@probe(
    "card.ask",
    states=("assignee",),
)
def _card_ask(w: World, who: Any, state: str | None) -> Any:
    good = state == "assignee"
    if good:
        key = w.ticket()
        if who.kind == "agent":
            give(w, key, who)  # the assignee may ask (the project's lead too, an operator anywhere)
    else:  # a ticket of the other project, assigned to nobody: only an operator may ask there
        # (the project changes with the assignment: sound for agent and router, which lead neither project);
        # the designated lead keeps its own project, so only the assignment changes: it may always ask there
        lead = who.id == PROJECT_LEAD
        made = w.admin(
            "POST", "/api/tickets", json={"project": PROJECT if lead else OTHER, "title": "Q"}
        )
        assert made.status_code == 201, made.text
        key = str(made.json()["ticket"]["key"])
    asked = f"Why {next(COUNTER)}?"
    got = w.send(who, "POST", f"/api/tickets/{key}/grill", json={"questions": [asked]})
    if got.status_code < 300:  # allowed: the round holds this question
        assert asked in [q["question"] for q in got.json()["grill"]["questions"]], got.text
    return got


@probe("card.withdraw", states=("round_asker",))
def _card_withdraw(w: World, who: Any, state: str | None) -> Any:
    """One round taken back (CL-813): an ordinary agent only as the agent that asked it, while still a member of the
    project or the ticket's assignee; the lead, an operator and an admin person always, a member person never. The unfavourable state keeps
    the caller the ticket's assignee: the round is the project lead's, so being the assignee is not enough."""
    good = state == "round_asker"
    key = w.ticket()
    asker = setup_author(who) if good and who.kind == "agent" else WHO["designated_lead"]
    give(w, key, who if who.kind == "agent" else asker)
    asked = w.send(asker, "POST", f"/api/tickets/{key}/grill", json={"questions": ["Why?"]})
    assert asked.status_code == 201, asked.text
    round_no = max(q["round"] for q in asked.json()["grill"]["questions"])
    return w.send(who, "POST", f"/api/tickets/{key}/grill/rounds/{round_no}/withdraw")


@probe(
    "release.publish",
    standing={
        "agent": "requested_lead",
        "designated_lead": "open_publish_request",
        "operator": "requested_lead",
    },
    states=("requested_lead", "open_publish_request"),
)
def _release_publish(w: World, who: Any, state: str | None) -> Any:
    """An admin forces it; an agent only as the requested lead, while a publish request is open. The favourable state
    holds both clauses; the unfavourable one removes ONE per kind: an agent that is not the project's lead is not the
    requested lead (the request stays open); the designated lead, the requested lead in both, has no open request."""
    good = state in ("requested_lead", "open_publish_request")
    lead_agent = who.kind == "agent" and who.agent_role == "lead"
    r = release(w)
    lead = who.id if good and lead_agent else PROJECT_LEAD
    prepared = w.admin(
        "PATCH",
        f"/api/releases/{r['id']}",
        json={"revision": r["revision"], "bodyMarkdown": "Notes", "requestedLeadId": lead},
    )
    assert prepared.status_code == 200, prepared.text
    revision = prepared.json()["release"]["revision"]
    if good or (lead_agent and who.id != PROJECT_LEAD):  # the request is open
        asked = w.admin(
            "POST", f"/api/releases/{r['id']}/publish-request", json={"revision": revision}
        )
        assert asked.status_code == 200, asked.text
        revision = asked.json()["release"]["revision"]
    return w.send(
        who,
        "POST",
        f"/api/releases/{r['id']}/publish",
        json={"revision": revision, "force": not who.kind == "agent"},
    )


@probe("release.draft", roads=(("POST", "/api/releases/{release_id}/publish-request"),))
def _release_draft(w: World, who: Any, state: str | None) -> Any:
    r = release(w)
    return w.send(
        who, "POST", f"/api/releases/{r['id']}/publish-request", json={"revision": r["revision"]}
    )


@probe("release.delete", states=("untagged",))
def _release_delete(w: World, who: Any, state: str | None) -> Any:
    good = state == "untagged"
    r = release(w, request=not good)
    if not good:  # a tagged release is an admin's to delete
        tagged = w.admin(
            "POST",
            f"/api/releases/{r['id']}/tag",
            json={
                "revision": r["revision"],
                "url": f"https://github.com/acme/{r['repo']}/releases/tag/v1.0.0",
                "sha": SHA,
            },
        )
        assert tagged.status_code == 200, tagged.text
        r["revision"] = tagged.json()["release"]["revision"]
    return w.send(who, "DELETE", f"/api/releases/{r['id']}?revision={r['revision']}")


@probe("release.report")
def _release_report(w: World, who: Any, state: str | None) -> Any:
    r = release(w)
    with w.client.app.state.chl.db.write() as conn:  # published, and its report was given up
        conn.execute(
            "UPDATE releases SET state = 'published', published_at = ?, published_by = created_by,"
            " report_retry_label = '1.0.0', report_retry_step = 6, report_retry_at = ?,"
            " report_retry_expired_at = ? WHERE id = ?",
            (*["2026-01-01T00:00:00.000Z"] * 3, r["id"]),
        )
    return w.send(who, "POST", f"/api/releases/{r['id']}/report")


# -- batch 2 (CL-850 part B2b): a human admin only, the owner only, the reports -----------------------------------
@probe("project.rules")
def _rules(w: World, who: Any, state: str | None) -> Any:
    rule = w.admin("GET", f"/api/projects/{PROJECT}/rules").json()["rules"][0]
    change = {"key": rule["key"], "value": rule["value"], "revision": rule["revision"]}
    return w.send(who, "PUT", f"/api/projects/{PROJECT}/rules", json={"changes": [change]})


@probe("settings.project_order")
def _project_order(w: World, who: Any, state: str | None) -> Any:
    got = w.admin("GET", "/api/projects").json()
    slugs = [p["slug"] for p in got["projects"]]
    return w.send(
        who,
        "PUT",
        "/api/projects/order",
        json={"orderRevision": got["orderRevision"], "slugs": slugs},
    )


@contextlib.contextmanager
def first_version(w: World, *, of_the_project: bool = True, filled: bool = True) -> Iterator[None]:
    """The project has the first version of its roles (or only the installation has its roles, or
    not even that: the probe itself fills them in), for this moment only: the other rows of this file count on an installation without them. The rows
    are append-only, so their own triggers are put aside for the clean-up and put back."""
    tables = (
        "project_own_role_actions",
        "project_own_roles",
        "project_status_rules",
        "project_roles",
        "project_access_revisions",
        "project_access_seed",
    )
    if filled and project_access.is_seeded(w.client.app.state.chl.db):
        yield  # an installation with the roles on: every project has its first version already
        return
    with w.client.app.state.chl.db.write() as conn:
        if filled:
            conn.execute("INSERT INTO project_access_seed VALUES (1,'parity',?,'t')", (OWNER_ID,))
        if filled and of_the_project:
            conn.execute(
                "INSERT INTO project_access_revisions SELECT id,1,'parity','seed',?,'t','' FROM"
                " projects WHERE slug=?",
                (OWNER_ID, PROJECT),
            )
    try:
        yield
    finally:
        with w.client.app.state.chl.db.write() as conn:
            triggers = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name IN"
                " (SELECT value FROM json_each(?))",
                (json.dumps(tables),),
            ).fetchall()
            for name, _ in triggers:
                conn.execute(f"DROP TRIGGER {name}")
            for table in tables:
                conn.execute(f"DELETE FROM {table}")
            for _, sql in triggers:
                conn.execute(sql)


def alive_session(w: World, who: Any) -> None:
    """The change asks for a session that is alive. The first request of the second admin stores
    them, so these rows count alone too."""
    if who.kind == "user":
        w.send(who, "GET", "/api/projects")
    with w.client.app.state.chl.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions (token_hash,user_id,created_at,last_seen_at,"
            "expires_at) VALUES (?,?,'t','t','2999-01-01T00:00:00Z')",
            (token_hash("parity"), who.id if who.kind == "user" else OWNER_ID),
        )


@probe(
    "project.manage_access",
    roads=(("POST", "/api/projects/{slug}/access/{principal_id}/roles"),),
)
def _manage_access(w: World, who: Any, state: str | None) -> Any:
    person = new_person(w)
    url = f"/api/projects/{PROJECT}/access/{person['id']}/roles"
    body = {"change": "give", "role": "triager"}

    def held() -> set[str]:
        page = w.admin("GET", f"/api/projects/{PROJECT}/access/roles").json()
        found = next(a for a in page["accounts"] if a["id"] == person["id"])["roles"]
        assert len({r["role"] for r in found}) == len(found)
        return {r["role"] for r in found}

    with first_version(w):
        before = held()
        assert "triager" not in before
        shown = w.admin("POST", f"{url}/preview", json=body)
        assert shown.status_code == 200, shown.text
        alive_session(w, who)
        sent = {**body, "hash": shown.json()["hash"]}
        got = w.send(who, "POST", url, json=sent, headers={"cookie": f"{SESSION_COOKIE}=parity"})
        # what a new person has by itself: nothing, or the ordinary roles where the roles are on
        assert held() - before == ({"triager"} if got.status_code == 200 else set())
    return got


@probe(
    "project.first_roles",
    standing={"admin": "owner"},
    roads=(("POST", "/api/projects/{slug}/access/first-version"),),
)
def _first_roles(w: World, who: Any, state: str | None) -> Any:
    """Nobody may lose anything by it, so for this moment every agent is a member."""
    url = f"/api/projects/{PROJECT}/access/first-version"
    db = w.client.app.state.chl.db
    joined = "added_at='first-roles'"
    with first_version(w, of_the_project=False):
        with db.write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO agent_projects SELECT a.principal_id,p.id,?,'first-roles'"
                " FROM agents a, projects p WHERE p.slug=?",
                (OWNER_ID, PROJECT),
            )
            conn.execute(
                "INSERT OR REPLACE INTO sessions (token_hash,user_id,created_at,last_seen_at,"
                "expires_at) VALUES (?,?,'t','t','2999-01-01T00:00:00Z')",
                (token_hash("parity"), OWNER_ID),
            )
        try:
            shown = w.admin("POST", f"{url}/preview")  # the owner
            assert shown.status_code == 200, shown.text
            sent = {"reason": "parity", "hash": shown.json()["hash"]}
            got = w.send(
                who, "POST", url, json=sent, headers={"cookie": f"{SESSION_COOKIE}=parity"}
            )
            wrote = db.query("SELECT 1 FROM project_access_revisions")
            assert bool(wrote) is (got.status_code == 200)
        finally:
            with db.write() as conn:
                conn.execute(f"DELETE FROM agent_projects WHERE {joined}")
    return got


@probe("plugin.secrets", roads=(("PUT", "/api/plugins/{plugin_id}/secrets/{name}"),))
def _plugin_secret(w: World, who: Any, state: str | None) -> Any:
    value = f"value-{next(COUNTER)}"  # a test value, no secret
    return w.send(
        who, "PUT", f"/api/plugins/{VAULT}/secrets/token", json={"value": value}
    )  # the world's vault


SETTINGS = "/api/plugin-settings/parity-texts"


@contextlib.contextmanager
def a_plugin_with_settings(w: World) -> Iterator[None]:
    """A plugin that declares one setting, as the loader leaves it: no files, no routes."""
    state = w.client.app.state.chl  # type: ignore[attr-defined]
    field = {"name": "days", "title": "Days", "type": "number", "default": 7}
    manifest = PluginManifest.model_validate(
        {
            "id": "parity-texts",
            "version": "0.1.0",
            "title": "Texts",
            "sdk": 2,
            "settings": [{"id": "texts", "title": "Texts", "fields": [field]}],
        }
    )
    installed = state.services["plugins"].installed
    context = opened_sdk2_context(manifest, state.db, state.bus)
    installed["parity-texts"] = Installed(manifest, Path("."), context=context)
    try:
        yield
    finally:
        del installed["parity-texts"]


def _settings_before(w: World) -> dict[str, Any]:
    """As `_settings_now`, for what a question needs first; what it did is read by a request."""
    return dict(w.made(plugin_routes.get_settings, "parity-texts")["sections"][0])


def _settings_now(w: World) -> dict[str, Any]:
    got = w.admin("GET", SETTINGS)
    assert got.status_code == 200, got.text
    return got.json()["sections"][0]  # type: ignore[no-any-return]


@probe("plugin.settings", roads=(("PUT", "/api/plugin-settings/{plugin_id}/{section}/draft"),))
def _plugin_settings_draft(w: World, who: Any, state: str | None) -> Any:
    with a_plugin_with_settings(w):
        now = _settings_before(w)
        seen = {"draftRev": now["draftRev"], "revision": now["revision"]}
        return w.send(who, "PUT", f"{SETTINGS}/texts/draft", json={"values": {"days": 3}, **seen})


@probe("plugin.remove", roads=(("PUT", "/api/builtin-plugins/{plugin_id}/removal"),))
def _plugin_removal(w: World, who: Any, state: str | None) -> Any:
    got = w.admin("GET", "/api/plugins").json()["builtins"]
    now = next((b for b in got if b["id"] == "release-report"), {"state": "ok", "revision": 0})
    removed = now["state"] != "removed"
    return w.send(
        who,
        "PUT",
        "/api/builtin-plugins/release-report/removal",
        json={
            "removed": removed,
            "reason": "a probe" if removed else "",
            "revision": now["revision"],
        },
    )


@probe("plugin.retry", roads=(("PUT", "/api/builtin-plugins/{plugin_id}/retry"),))
def _plugin_retry(w: World, who: Any, state: str | None) -> Any:
    place = InTime("release-report")
    place.shut = True  # it decides, and stays closed
    before = plugin_answers._armed
    plugin_answers._armed = ({"release-report": (place, place)}, lambda *_: None, w)
    try:
        return w.send(who, "PUT", "/api/builtin-plugins/release-report/retry")
    finally:
        plugin_answers._armed = before


@probe("plugin.switch", roads=(("PUT", "/api/projects/{slug}/plugins/{plugin_id}"),))
def _plugin_switch(w: World, who: Any, state: str | None) -> Any:
    got = w.admin("GET", f"/api/plugins?project={PROJECT}").json()["plugins"]
    hello = next(p for p in got if p["id"] == "hello")
    return w.send(
        who,
        "PUT",
        f"/api/projects/{PROJECT}/plugins/hello",
        json={"enabled": bool(hello["enabled"]), "revision": hello["revision"]},
    )


@probe("project.automations", roads=(("PUT", "/api/projects/{slug}/automations/settings"),))
def _automations(w: World, who: Any, state: str | None) -> Any:
    base = f"/api/projects/{PROJECT}/automations/settings"
    got = w.admin("GET", base).json()["settings"]
    return w.send(who, "PUT", base, json={"enabled": got["enabled"], "version": got["version"]})


@probe("project.create_setup", roads=(("POST", "/api/projects"),))
def _create_setup(w: World, who: Any, state: str | None) -> Any:
    # Reach the installDrafts guard itself. An ordinary admin key stops at require_admin_or_lead.
    if who.key_scope == "admin":
        who = CREWHUB_LEAD
    kinds = {t["id"] for t in w.admin("GET", "/api/project-types").json()["types"]}
    assert "development" in kinds, sorted(kinds)
    n = next(COUNTER)
    key = "S" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    body = {"slug": f"set{n}", "key": key, "name": f"set{n}", "leadId": PROJECT_LEAD}
    made = w.send(
        who, "POST", "/api/projects", json={**body, "type": "development", "installDrafts": True}
    )
    if (
        made.status_code == 201
    ):  # the project is made even when the install is refused: the install is the cell
        drafts = made.json()["drafts"]
        assert drafts["created"] and drafts["skipped"] == [], drafts
    return made


def member_of(w: World, agent: str, slug: str) -> bool:
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    found = db.query_one(
        "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
        (agent, project_id(w, slug)),
    )
    return found is not None


def archive_fixture_project(w: World, project: dict[str, Any]) -> None:
    """Retire one-use project fixtures. The order probe must send every active
    project, and the real order request accepts at most 200."""
    given = {"revision": project["revision"]}
    w.made(projects.archive_project, project["slug"], json=given)


@probe("project.members_remove", states=("delegation",))
def _members_remove(w: World, who: Any, state: str | None) -> Any:
    """An ordinary agent's membership of a new project (made by the admin) ends: an allowed request removes it."""
    project = new_project(w)
    slug = project["slug"]
    added = w.admin("PUT", f"/api/agents/{OTHER_AGENT}/projects/{slug}")
    assert added.status_code == 200 and member_of(w, OTHER_AGENT, slug), added.text
    got = sent_by(
        w, who, state == "delegation", "DELETE", f"/api/agents/{OTHER_AGENT}/projects/{slug}"
    )
    wrote(got, lambda _: not member_of(w, OTHER_AGENT, slug))
    archive_fixture_project(w, project)
    return got


@probe("project.feature_switch")
def _feature_switch(w: World, who: Any, state: str | None) -> Any:
    # a built-in feature (deploy, on in the world, unchanged): the door's admin check decides the features,
    # automations and scheduled-tasks systems; the plugin branch is exercised separately
    got = w.admin("GET", f"/api/projects/{PROJECT}/feature-states").json()["entries"]
    deploy = next(f for f in got if f["id"] == "deploy")
    return w.send(
        who,
        "PUT",
        f"/api/projects/{PROJECT}/features/deploy",
        json={"enabled": bool(deploy["value"]), "revision": deploy["revision"]},
    )


@probe(
    "project.image", roads=(("DELETE", "/api/projects/{slug}/image"),), standing={"admin": "owner"}
)
def _project_image(w: World, who: Any, state: str | None) -> Any:
    return _image_write(w, who, None, ("DELETE", "/api/projects/{slug}/image"))


@probe("project.members_add", states=("delegation",), standing={"admin": "owner"})
def _members_add(w: World, who: Any, state: str | None) -> Any:
    p = new_project(w)  # a project of its own, so the outsider stays a non-member of PROJECT
    got = sent_by(
        w, who, state == "delegation", "PUT", f"/api/agents/{OTHER_AGENT}/projects/{p['slug']}"
    )
    wrote(got, lambda _: member_of(w, OTHER_AGENT, p["slug"]))
    archive_fixture_project(w, p)
    return got


def report_by(w: World, author: Any, project: str = PROJECT) -> int:
    made = w.send(
        author, "POST", f"/api/projects/{project}/reports", json={"title": "R", "summary": "s"}
    )
    assert made.status_code == 201, made.text
    return int(made.json()["report"]["number"])


def someone_else(who: Any) -> Any:
    """Another author of the caller's own sort: a person for a person, a member agent of PROJECT for an agent, so a
    report or comment keeps its source (`agent` or `human`) and only its author changes."""
    if who.kind != "agent":
        return WHO["member"] if who is WHO["admin"] else WHO["admin"]
    return WHO["designated_lead"] if who.id == WHO["agent"].id else WHO["agent"]


@probe("project.report_comment_edit", cond="author", states=("author",))
def _report_comment_edit(w: World, who: Any, state: str | None) -> Any:
    """The same report (the owner's) and the same caller in both states: only the comment's author changes."""
    number = report_by(w, WHO["admin"])
    base = f"/api/projects/{PROJECT}/reports/{number}/comments"
    author = setup_author(who) if state == "author" else someone_else(who)
    made = w.send(author, "POST", base, json={"bodyMarkdown": "hello"})
    assert made.status_code == 201, made.text
    cid = made.json()["comment"]["id"]
    return w.send(who, "PATCH", f"{base}/{cid}", json={"bodyMarkdown": "edited"})


@probe(
    "project.reports_change",
    cond="author",
    roads=(("PATCH", "/api/projects/{slug}/reports/{number}"),),
    states=("author",),
)
def _reports_change(w: World, who: Any, state: str | None) -> Any:
    """Authorship only: the other author is of the caller's own sort, so the report's source is the same."""
    number = report_by(w, setup_author(who) if state == "author" else someone_else(who))
    return w.send(
        who, "PATCH", f"/api/projects/{PROJECT}/reports/{number}", json={"title": "Changed"}
    )


@probe("project.reports_export", states=("project_member",))
def _reports_export(w: World, who: Any, state: str | None) -> Any:
    ordinary = who.id in (WHO["agent"].id, WHO["router"].id)
    if ordinary:
        membership(w, who.id, state == "project_member")
    try:
        return w.send(who, "POST", f"/api/projects/{PROJECT}/reports/export")
    finally:
        if ordinary:  # catalog-lead is a member of PROJECT in every other probe; the router is not
            membership(w, who.id, who.id == WHO["agent"].id)


# -- the rows: one test per (row, caller kind), each well under 50 ms -------------------------------
# A cell is VERIFIED only when a probe shows the real guard giving the letter's answer, with a refusal that comes from
# THAT guard. A `C` or `O` cell is sent in each favourable state its standing names and in the unfavourable state; any
# other cell in the probe's first favourable state and the unfavourable one. The letter follows from the outcomes (allowed
# in all: Y; allowed in every favourable state and refused in the unfavourable one: C, or O when the condition is
# authorship; refused in all: -) and is compared with the catalogue. The one exception: a probe that builds one state for
# both (it names no state) sends it once and uses its outcome twice (it can only show Y or -), except as the admin, whose
# unfavourable request, as the second admin (`ADMIN2`), is always sent. A refusal counts only when it is the cell's pinned
# refusal in `permission_parity_refusals.txt` (status, code and the guard's own sentence), never any 403 or 404.
def principal_kinds(kind: str) -> tuple[str, ...]:
    """The catalogue kinds of the world's principal, through the central check's own resolver."""
    return permission_check.caller_kinds(WHO[kind], designated_lead=kind == "designated_lead")


def letter(action_id: str, kind: str) -> str:
    return permission_check.decide(action_id, principal_kinds(kind)).letter


def test_every_world_principal_is_the_kind_it_stands_for() -> None:
    for kind in WHO:
        assert principal_kinds(kind) == (kind,), kind
    assert permission_check.caller_kinds(CREWHUB_LEAD) == ("admin_key",)


Road = tuple[str, str]


def load_refusals() -> dict[tuple[str, str, Road | None], tuple[str, str]]:
    """The ONE refusal each (action, caller kind) cell must give: status, code and the guard's own sentence (a prefix).
    A line naming a road (`action kind METHOD template`) pins that route. For two branches of the same
    route, `action:variant kind METHOD template` pins the alternate branch. Otherwise the cell pin applies."""
    out: dict[tuple[str, str, Road | None], tuple[str, str]] = {}
    for line in REFUSALS_FILE.read_text().splitlines():
        cell, status_code, sentence = (x.strip() for x in line.split(" | ", 2))
        action_id, kind, *road = cell.split()
        assert len(road) in (0, 2), line
        key = (action_id, kind, (road[0], road[1]) if road else None)
        assert key not in out, line  # one refusal per cell and road
        out[key] = (status_code, sentence)
    return out


REFUSALS_FILE = Path(__file__).with_name("permission_parity_refusals.txt")
REFUSALS = load_refusals()


def classify(
    response: Any,
    action_id: str,
    kind: str,
    road: Road | None = None,
    *,
    variant: str | None = None,
) -> str:
    """allowed, refused (exactly the pinned refusal of this cell, or of this road of it: status, code, the guard's
    sentence) or inconclusive."""
    if response.status_code < 300:
        return "allowed"
    error = response.json().get("error", {}) if response.content else {}
    got = (f"{response.status_code} {error.get('code')}", str(error.get("message", "")))
    # A branch of one route can have its own exact guard sentence.
    pinned = REFUSALS.get((variant, kind, road)) if variant else None
    if pinned is None:
        pinned = REFUSALS.get((action_id, kind, road)) or REFUSALS.get((action_id, kind, None))
    if pinned and got[0] == pinned[0] and got[1].startswith(pinned[1]):
        return "refused"
    return f"inconclusive {got[0]} {got[1][:60]}"


def observed_letter(favourable: list[str], unfavourable: str, meta: Meta) -> str:
    """Allowed in every favourable state and in the unfavourable one: Y; allowed in every favourable state and
    refused in the unfavourable one: C (O when the condition is authorship); refused in all: -."""
    if all(x == "allowed" for x in favourable):
        if unfavourable == "allowed":
            return "Y"
        if unfavourable == "refused":
            return "O" if meta.cond == "author" else "C"
    if all(x == "refused" for x in [*favourable, unfavourable]):
        return "-"
    return "?"


# The six project-admin actions (their admin-key rows go through `delegated`, S3).
PROJECT_ADMIN_ACTIONS = (
    "milestone.admin",
    "project.admin_fields",
    "project.configure",
    "project.labels",
    "project.repos",
    "project.repo_admin",
)
# Cells moved to the unprobed list, each with its reason. None since S5: the three designated-lead cells the guard and
# the catalogue disagreed on (the project's own lead always passes) are `Y` by the owner's answer A on CL-850.
SKIPPED: dict[tuple[str, str], str] = {}
# The admin-key rows: the crewhub lead's key in its favourable state, the key sent naming no message (or, for
# project.lead, an ordinary admin key) in the unfavourable one.
DELEGATED_ACTIONS = (
    *PROJECT_ADMIN_ACTIONS,
    "project.create_archive",
    "project.features",
    "project.members_add",
    "project.members_remove",
)
ROW_CELLS = sorted((a, k) for a in PROBES for k in PROBED if (a, k) not in SKIPPED)


def declared_roads(action_id: str) -> tuple[tuple[str, str], ...]:
    """The roads a probe sends: its declared `roads`, or the action's only road."""
    roads = cat.roads_of(action_id)
    return META[action_id].roads or (roads if len(roads) == 1 else ())


@functools.cache
def _routes_by_method(app: Any) -> dict[str, tuple[tuple[Any, str], ...]]:
    found: dict[str, list[tuple[Any, str]]] = {}
    for route in iter_api_routes(app):
        for method in route.methods or ():
            found.setdefault(method, []).append((route.path_regex, route.path))
    return {method: tuple(routes) for method, routes in found.items()}


def sent_road(app: Any, response: Any) -> tuple[str, str] | None:
    """The road of the built app that the probe's own request reached: the first route, in the app's order, whose
    method and path pattern match it (the setup requests before it do not count)."""
    request = response.request
    for pattern, template in _routes_by_method(app).get(request.method, ()):
        if pattern.match(request.url.path):
            return str(request.method), template
    return None


def standing_of(action_id: str, kind: str) -> tuple[str, ...]:
    """The favourable states a cell is shown in: its written standing, or the probe's one state for a `C` or `O`
    cell (a kind of another letter is sent in the probe's first state, never shown in one)."""
    meta = META[action_id]
    written = dict(meta.standing).get(kind)
    if written:
        return written
    return meta.states if len(meta.states) == 1 and letter(action_id, kind) in "CO" else ()


# The swept actions, each with the FastAPI dependency that refuses on every swept road of it: the sweep's premise (a
# dependency refuses before any lookup or body), read from each swept route's dependencies by a test, not taken from
# the docs. A swept action's swept roads are not written out: they are every road of it in `ROADS` (and its mounted
# plugin write roads) that its probe does not send and `ROAD_COVERAGE` does not name (the PR 55 architecture review,
# candidate 3). A new road of a swept action is therefore swept at once, and checked like the others.
SWEPT_BY: dict[str, Any] = {
    "project.automations": require_admin,
    "settings.templates": require_admin,
}


def swept_roads(action_id: str) -> list[Road]:
    if action_id not in SWEPT_BY:
        return []
    roads = set(cat.roads_of(action_id)) | plugin_roads(action_id)
    return sorted(roads - set(declared_roads(action_id)) - set(ROAD_COVERAGE.get(action_id, {})))


def fill(template: str) -> str:
    """A road's path with a dummy value for each parameter: a dependency guard refuses before any lookup or body."""
    return re.sub(r"\{[^}]+\}", "1", template)


def requests_of(action_id: str, kind: str) -> list[tuple[Any, str | None]]:
    """The requests of one row, the unfavourable one last: a `C` or `O` kind is sent in each favourable state it
    names; any other kind in the probe's first favourable state; the admin's unfavourable request is the second admin,
    except for an authorship probe (`cond="author"`), which keeps the admin. An authorship probe's admin `Y` cell is
    also sent by the second admin, on something the owner authored: it must be allowed too."""
    meta, who = META[action_id], WHO[kind]
    # the second admin is the unfavourable caller of the owner-only rows; an authorship probe keeps its caller, and
    # the body makes someone else the author, so the two states differ in authorship alone
    bad = ADMIN2 if kind == "admin" and meta.cond != "author" else who
    if not meta.states:  # one state
        return [(who, None)] + ([(bad, None)] if kind == "admin" else [])
    favourable = [(who, state) for state in standing_of(action_id, kind) or meta.states[:1]]
    if meta.cond == "author" and kind == "admin" and letter(action_id, kind) == "Y":
        # "the author or an admin": also the second admin, on what the owner authored, so an "author or owner"
        # guard cannot pass (the body makes the owner the author when ADMIN2 is the caller)
        favourable.append((ADMIN2, None))
    return favourable + [(bad, None)]


# The first filling goes over every project there is, and the rows below leave more than two hundred:
# this variant (the others are in `test_a_variant_against_its_guard`) is judged before them.
FIRST_FILLING = "project.first_roles:all-at-once-road"
FILLING_CELLS = [(FIRST_FILLING, ("POST", "/api/access/first-filling"), kind) for kind in PROBED]


@pytest.mark.parametrize(("name", "road", "kind"), FILLING_CELLS, ids=PROBED)
def test_the_first_filling_against_its_guard(
    world: World, name: str, road: tuple[str, str], kind: str
) -> None:
    assert variant_roads(name) == {road}
    check_variant(world, name, road, kind, VARIANT_PROBES[name])


@pytest.mark.parametrize(("action_id", "kind"), ROW_CELLS, ids=[f"{a}-{k}" for a, k in ROW_CELLS])
def test_a_row_against_its_guard(world: World, action_id: str, kind: str) -> None:
    assert (
        world.mode == "log"
    )  # the rows are judged in the default boundary mode (the next section: all three)
    meta = META[action_id]
    seen: list[str] = []
    for who, state in requests_of(action_id, kind):
        response = PROBES[action_id](world, who, state)
        road = sent_road(world.client.app, response)
        assert road in declared_roads(action_id), (
            action_id,
            kind,
            road,
        )  # the road it says it sends
        seen.append(classify(response, action_id, kind, road))
    if len(seen) == 1:
        seen.append(seen[0])  # one state: a second request would only repeat the first
    assert observed_letter(seen[:-1], seen[-1], meta) == letter(action_id, kind), (
        action_id,
        kind,
        seen,
        letter(action_id, kind),
    )
    if (
        letter(action_id, kind) == "-"
    ):  # refused on every swept road too, with the guard's real refusal there
        for road in swept_roads(action_id):
            response = world.send(WHO[kind], road[0], fill(road[1]), json={})
            assert sent_road(world.client.app, response) == road, (action_id, kind, road)
            got = classify(response, action_id, kind, road)
            assert got == "refused", (action_id, kind, road, got)


def _body(fn: Probe) -> Any:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef))


def reads_state(fn: Probe) -> bool:
    """Whether a probe's body reads its `state` argument (from its source, so no interpreter detail)."""
    return any(isinstance(n, ast.Name) and n.id == "state" for n in ast.walk(_body(fn)))


def compared_names(fn: Probe) -> set[str]:
    """The state names a probe's body compares `state` with (`state == "x"`, `state in ("x", "y")`): what it
    builds by name. Any other string of the body does not count."""
    out: set[str] = set()
    for node in ast.walk(_body(fn)):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        if not any(isinstance(o, ast.Name) and o.id == "state" for o in operands):
            continue
        for o in operands:
            for c in o.elts if isinstance(o, ast.Tuple) else [o]:
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    out.add(c.value)
    return out


def test_every_probe_names_its_states_and_the_standing_of_each_conditional_kind() -> None:
    """A probe's favourable states are names from the closed vocabulary, exactly the names its body compares `state`
    with (a body that takes no state names none); `cond` is one of its two values; a one-state probe is used only
    where the letter is `Y` or `-` (the admin's second state is the second admin); every `C` or `O` cell of `ROW_CELLS`
    names the favourable states it is shown in, from the probe's own; a standing is named only for a cell the rows
    send, and only for a kind whose letter is `C` or `O`."""
    assert compared_names(_reorder) == {"outside_done"} and not reads_state(_create)  # the controls
    assert not set(STANDINGS) & set(CONDITIONS)
    for action_id, fn in PROBES.items():
        meta = META[action_id]
        cells = {k for a, k in ROW_CELLS if a == action_id}
        assert meta.cond in CONDS, action_id
        assert reads_state(fn) == bool(meta.states), action_id
        assert compared_names(fn) == set(meta.states), (action_id, compared_names(fn))
        assert len(set(meta.states)) == len(meta.states), action_id
        assert set(meta.states) <= set(STANDINGS) | set(CONDITIONS), action_id
        for kind, names in meta.standing:
            assert kind in cells, (
                action_id,
                kind,
            )  # a standing on a cell no row sends shows nothing
            assert names and cat.ceiling(action_id, kind) in "CO", (action_id, kind)
            own = kind == "admin" and names == ("owner",)  # the second admin, built by the row
            assert own or set(names) <= set(meta.states), (action_id, kind, names)
            assert not (len(meta.states) == 1 and names == meta.states), (
                action_id,
                kind,
            )  # the default, repeated
        for kind in cells:
            if not meta.states and kind != "admin":
                assert letter(action_id, kind) in "Y-", (action_id, kind)
            if letter(action_id, kind) in "CO":
                assert standing_of(action_id, kind), (action_id, kind)
            # `sent_by` honours a delegation for an admin-scope key only: the standing is theirs alone
            assert ("delegation" in standing_of(action_id, kind)) == (
                kind == "admin_key" and action_id in DELEGATED_ACTIONS
            ), (action_id, kind)


# The clauses a conditional row's catalogue note names, written out independently of the probes (the PR 47 and PR 51
# architecture reviews): each is shown by a probe's standing or listed here with why not. A clause the note names that no
# probe isolates is visible here instead of passing for verified.
CLAUSES: dict[str, tuple[str, ...]] = {
    "attachment.delete": ("uploader",),
    "automation.propose": ("project_member",),
    "card.ask": ("assignee", "project_lead", "asks_a_person"),
    "card.withdraw": ("round_asker", "project_lead"),
    "comment.delete": ("author",),
    "comment.edit_own": ("author",),
    "deploy.manage": ("owner",),
    "milestone.admin": ("project_admin", "delegation"),
    "milestone.members": ("milestone_owner", "project_lead"),
    "project.admin_fields": ("delegation",),
    "project.configure": ("project_admin", "delegation"),
    "project.create_archive": ("delegation",),
    "project.features": ("delegation",),
    "project.first_roles": ("owner",),
    "project.image": ("owner",),
    "project.lead": ("crewhub_lead",),
    "project.labels": ("project_admin", "delegation"),
    "project.links": ("owner",),
    "project.members_add": ("owner", "delegation"),
    "project.members_remove": ("delegation",),
    "project.repo_admin": ("delegation",),
    "project.report_comment_edit": ("author",),
    "project.reports_change": ("author",),
    "project.reports_export": ("project_member", "project_lead"),
    "project.repos": ("project_admin", "delegation"),
    "release.delete": ("untagged",),
    "release.edit": ("requested_lead", "no_lead_change", "no_member_change", "draft"),
    "release.publish": ("requested_lead", "open_publish_request"),
    "release.tag": ("open_publish_request",),
    "settings.assistant": ("owner",),
    "settings.global_feature": ("owner",),
    "settings.instance_brand": ("owner",),
    "settings.users_admin": ("owner",),
    "ticket.edit_text": ("assignee", "creator"),
    "ticket.milestone": ("milestone_owner", "project_lead"),
    "ticket.park": ("not_assignee",),
    "ticket.progress": ("assignee", "plain_update"),
    "ticket.reopen": ("not_rejected",),
    "ticket.reorder": ("outside_done",),
    "ticket.set_wait": ("assignee", "asks_a_person"),
    "ticket.subtask": ("parent_assignee",),
    "ticket.withdraw_wait": ("assignee", "wait_addressed_to_them", "original_asker"),
}
CLAUSES_LISTED: dict[tuple[str, str], str] = {
    ("project.reports_export", "project_lead"): (
        "the lead is shown by the designated lead's own row (Y); the agent and router rows are not the lead"
    ),
    (
        "card.ask",
        "asks_a_person",
    ): "the probe asks the board, not a person: the extra ask checks are not built",
    ("release.edit", "no_member_change"): (
        "the unfavourable state is the lead change; a members change is refused by its own check"
        " (domain/release_actions.py:244) and is not sent"
    ),
    ("release.edit", "draft"): "a release that is no longer a draft is not built for this row",
    ("ticket.progress", "plain_update"): (
        "a plain update is sent per agent kind and boundary mode by the mode test (MODE_ROWS); the row sends a"
        " question card"
    ),
    ("ticket.set_wait", "asks_a_person"): (
        "the probe's wait is on a person, the clause's own case; a wait on an agent is not under this clause"
    ),
    ("card.ask", "project_lead"): (
        "the lead is shown by the designated lead's own row (Y): it may ask on an unassigned ticket of its project"
    ),
    ("card.withdraw", "project_lead"): (
        "the lead is shown by the designated lead's own row (Y); the agent and router rows are not the lead"
    ),
    ("milestone.members", "project_lead"): (
        "the lead is shown by the designated lead's own row (Y): it may organise an unowned milestone of its project"
    ),
    ("ticket.milestone", "project_lead"): (
        "the lead is shown by the designated lead's own row (Y): it may organise an unowned milestone of its project"
    ),
    (
        "ticket.edit_text",
        "creator",
    ): "an agent that created the ticket is not built: the world's tickets are an admin's",
    (
        "ticket.withdraw_wait",
        "original_asker",
    ): "an agent that asked the wait (still a member) is not built",
}
# The note each entry of `CLAUSES` was read from (sha256, first 12): a changed note fails until it is read again.
CLAUSES_READ: dict[str, str] = {
    "attachment.delete": "dbdfd2884a05",
    "automation.propose": "626aba969f42",
    "card.ask": "30ea61db3e90",
    "card.withdraw": "f771a0a9734c",
    "comment.delete": "0dc102594982",
    "comment.edit_own": "36e93749111f",
    "deploy.manage": "26a33ff6b1be",
    "milestone.admin": "5c5d1c0705e1",
    "milestone.members": "86b8d3f7835e",
    "project.admin_fields": "fdab41e6dfc7",
    "project.configure": "e30afe83f26d",
    "project.create_archive": "50c394d7d88e",
    "project.features": "14cc735bacc4",
    "project.first_roles": "f74b518016f8",
    "project.image": "7f42aa55681a",
    "project.labels": "13ef806c10f3",
    "project.lead": "854ec0342ab3",
    "project.links": "9e2cd2c279ba",
    "project.members_add": "b1b7143714a7",
    "project.members_remove": "f55db65248c6",
    "project.repo_admin": "184b2a54ced0",
    "project.report_comment_edit": "556e38490c48",
    "project.reports_change": "0dc102594982",
    "project.reports_export": "ded94753804c",
    "project.repos": "50a003a0b3d4",
    "release.delete": "ab3ab22a3d77",
    "release.edit": "e228a6cb1513",
    "release.publish": "d47f772d86c9",
    "release.tag": "003f8e725156",
    "settings.assistant": "7f42aa55681a",
    "settings.global_feature": "7f42aa55681a",
    "settings.instance_brand": "f74b518016f8",
    "settings.users_admin": "bb8513e3eccb",
    "ticket.edit_text": "6a23271286c8",
    "ticket.milestone": "1e752b0604cd",
    "ticket.park": "35d29e428604",
    "ticket.progress": "05c1aac192a2",
    "ticket.reopen": "5924c6b42813",
    "ticket.reorder": "6b1b8fb4607f",
    "ticket.set_wait": "48c33077f16f",
    "ticket.subtask": "636b919a54c8",
    "ticket.withdraw_wait": "7f9776cf8b24",
}


def note_pin(action_id: str) -> str:
    return hashlib.sha256(cat.action(action_id).note.encode()).hexdigest()[:12]


def test_every_clause_of_a_conditional_row_is_shown_or_listed() -> None:
    """`CLAUSES` is written by hand from each note; the note it was read from is pinned (`CLAUSES_READ`), so a changed
    note fails until its clauses are read again. Each clause is a vocabulary name, shown by the standing of a cell the
    rows send, or listed with a reason."""
    conditional = {a for a in PROBES if any(cat.ceiling(a, k) in "CO" for k in cat.kinds())}
    assert set(CLAUSES) == conditional
    assert {a: note_pin(a) for a in CLAUSES} == CLAUSES_READ
    assert set(CLAUSES_LISTED) <= {(a, c) for a, cs in CLAUSES.items() for c in cs}
    assert all(CLAUSES_LISTED.values())
    for action_id, clauses in CLAUSES.items():
        assert set(clauses) <= set(STANDINGS) | set(CONDITIONS), action_id
        sent = {k for a, k in ROW_CELLS if a == action_id}
        shown = {name for kind in sent for name in standing_of(action_id, kind)}
        assert shown <= set(clauses), (
            action_id,
            shown - set(clauses),
        )  # the list names every standing shown
        for clause in clauses:
            assert (clause in shown) != ((action_id, clause) in CLAUSES_LISTED), (action_id, clause)


# -- the three boundary modes (the step 2 reviews' doubtful agent-open rows) -------------------------
MODES = ("off", "log", "on")
OTHER = "acme-reach"  # the project of a cross-project blocker


def mode_link_blocker(w: World, who: Any) -> Any:
    key, other = w.ticket(), w.admin("POST", "/api/tickets", json={"project": OTHER, "title": "X"})
    return w.send(
        who, "POST", f"/api/tickets/{key}/blockers", json={"by": other.json()["ticket"]["key"]}
    )


def mode_link_ordinary(w: World, who: Any) -> Any:
    key, other = w.ticket(), w.ticket()
    return w.send(who, "POST", f"/api/tickets/{key}/links", json={"type": "ticket", "ref": other})


def mode_progress(w: World, who: Any) -> Any:
    return w.send(who, "POST", f"/api/tickets/{w.ticket()}/progress", json={"text": "working"})


# name -> (the catalogue action, a probe of one request, the projects whose standing it needs)
MODE_ROWS: dict[str, tuple[str, Any, tuple[str, ...]]] = {
    "ticket.create": (
        "ticket.create",
        lambda w, who: PROBES["ticket.create"](w, who, None),
        (PROJECT,),
    ),
    "ticket.move_plan": (
        "ticket.move_plan",
        lambda w, who: PROBES["ticket.move_plan"](w, who, None),
        (PROJECT,),
    ),
    "ticket.move_work": (
        "ticket.move_work",
        lambda w, who: PROBES["ticket.move_work"](w, who, None),
        (PROJECT,),
    ),
    "ticket.set_fields": (
        "ticket.set_fields",
        lambda w, who: PROBES["ticket.set_fields"](w, who, None),
        (PROJECT,),
    ),
    "ticket.assign": (
        "ticket.assign",
        lambda w, who: PROBES["ticket.assign"](w, who, None),
        (PROJECT,),
    ),
    "ticket.unpark": (
        "ticket.unpark",
        lambda w, who: PROBES["ticket.unpark"](w, who, None),
        (PROJECT,),
    ),
    "comment.create": (
        "comment.create",
        lambda w, who: PROBES["comment.create"](w, who, None),
        (PROJECT,),
    ),
    "project.reports": (
        "project.reports",
        lambda w, who: PROBES["project.reports"](w, who, None),
        (PROJECT,),
    ),
    "ticket.progress": ("ticket.progress", mode_progress, (PROJECT,)),
    "ticket.link:ordinary": ("ticket.link", mode_link_ordinary, (PROJECT,)),
    "ticket.link:blocker-cross-project": ("ticket.link", mode_link_blocker, (PROJECT, OTHER)),
}
# an ordinary NON-member agent is a mode kind of its own (`agent` in the catalogue)
MODE_WHO: dict[str, Any] = {
    "agent": WHO["agent"],
    "non_member_agent": OUTSIDER,
    "router": WHO["router"],
    "designated_lead": WHO["designated_lead"],
    "operator": WHO["operator"],
}
MODE_CASES = [
    (row, who, mode)
    for row in MODE_ROWS
    for who in MODE_WHO
    for mode in MODES
    if not (
        row == "ticket.unpark" and who == "router"
    )  # a router never unparks (a role), in every mode
]


def set_mode(w: World, mode: str) -> None:
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    now = features.get_global_feature(db, "agent_write_boundary")
    if now.value != mode:
        body: dict[str, Any] = {"value": mode, "revision": now.revision}
        if mode == "on":  # only this one asks for the list that the owner saw
            shown = w.admin("POST", "/api/write-boundary/before-on").json()
            body["list"] = {"since": shown["since"], "mark": shown["mark"]}
        done = w.admin("PUT", "/api/features/global/agent_write_boundary", json=body)
        assert done.status_code == 200, done.text
        assert done.json()["feature"]["value"] == mode, done.text
    w.mode = mode


def has_standing(w: World, principal: Any, slug: str) -> bool:
    """The write boundary's own standing rule (`write_boundary.judge`, the one place it lives), for a project."""
    from crewhub_loops.auth import write_boundary

    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    project = db.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
    return bool(
        write_boundary.judge(db, principal, str(project["id"]), None, comment_only=False).allowed
    )


@pytest.mark.parametrize(
    ("row", "who", "mode"), MODE_CASES, ids=[f"{r}-{w}-{m}" for r, w, m in MODE_CASES]
)
def test_an_agent_open_row_under_a_boundary_mode(
    world: World, row: str, who: str, mode: str
) -> None:
    action_id, send, slugs = MODE_ROWS[row]
    principal = MODE_WHO[who]
    try:
        set_mode(world, mode)
        response = send(world, principal)
    finally:
        set_mode(world, "log")
    # `off` and `log` refuse nothing for standing; `on` asks for standing in EVERY project the request names (the
    # boundary's own 404; each of these agents can read the target, so it says why); a role the row denies is the row's own 403.
    # The designation is the one of PROJECT (the target project), not of any project.
    answer = permission_check.decide(
        action_id,
        permission_check.caller_kinds(principal, designated_lead=who == "designated_lead"),
    )
    lacks = mode == "on" and not all(has_standing(world, principal, slug) for slug in slugs)
    if lacks:
        expected = (404, "not_a_member")
    elif answer.outcome == "deny":
        expected = (403, "forbidden")
    else:
        expected = None
    if expected is None:
        assert response.status_code < 300, (
            row,
            who,
            mode,
            response.status_code,
            response.text[:160],
        )
    else:
        error = response.json().get("error", {})
        assert (response.status_code, error.get("code")) == expected, (row, who, mode, error)


# Explicit fixture expectations for standing, so that a `judge` that allowed everybody (or nobody) fails here.
FIXTURE_STANDING: dict[tuple[str, str], bool] = {
    ("agent", PROJECT): True,  # a member
    ("agent", OTHER): False,
    ("non_member_agent", PROJECT): False,
    ("non_member_agent", OTHER): False,
    ("designated_lead", PROJECT): True,  # the project's own lead ...
    ("designated_lead", OTHER): False,  # ... and nothing on another project
    ("operator", PROJECT): True,  # the operator flag stands everywhere
    ("operator", OTHER): True,
}


@pytest.mark.parametrize(
    ("who", "slug"), sorted(FIXTURE_STANDING), ids=[f"{w}-{p}" for w, p in sorted(FIXTURE_STANDING)]
)
def test_the_boundary_standing_is_what_the_fixture_says(world: World, who: str, slug: str) -> None:
    assert has_standing(world, MODE_WHO[who], slug) is FIXTURE_STANDING[(who, slug)]


# -- supplemental first-road checks for service and admin keys ------------------------------------
# The first road can differ from the action probe's road. Keep its smoke check, but derive
# verification exclusively from ROW_CELLS, with a real target, body and pinned refusal.
CENTRAL = (
    "service",
    "admin_key",
)  # builder: its real guard is skipped by the principal override (listed)


def first_road(action_id: str) -> tuple[str, str] | None:
    for (method, template), acts in cat.ROADS.items():
        if action_id in acts:
            return method, template
    return None


CENTRAL_CELLS = sorted(
    (a.id, k)
    for a in cat.actions(status="existing")
    if first_road(a.id) is not None
    for k in CENTRAL
    if cat.ceiling(a.id, k)
    == "-"  # an admin key's conditional rows (a delegation) are not built here
)


@pytest.mark.parametrize(
    ("action_id", "kind"), CENTRAL_CELLS, ids=[f"{a}-{k}" for a, k in CENTRAL_CELLS]
)
def test_a_credential_that_only_reads_or_serves_is_refused(
    world: World, action_id: str, kind: str
) -> None:
    """Each smoke check needs a separate real action probe for this caller."""
    assert (action_id, kind) in ROW_CELLS
    method, template = first_road(action_id) or ("", "")
    response = world.send(WHO[kind], method, re.sub(r"\{[^}]+\}", "x", template), json={})
    code = response.json().get("error", {}).get("code") if response.content else None
    assert response.status_code in (401, 403) and code in ("forbidden", "owner_only"), (
        action_id,
        kind,
        method,
        template,
        response.status_code,
        response.text[:120],
    )


# -- the named must-cover set: an INDEPENDENT list, each probed or listed with a reason ----------------
# Every action the CL-847 reviews doubted (`cl850-doubtful.md`) plus the project-administration rows the CL-850
# review named. Each is either probed (in PROBES) or in `MUST_COVER_LISTED` with why not. A rename, a removal or a
# silent move to the unprobed file fails here.
MUST_COVER = (
    "ticket.reorder", "ticket.link", "ticket.set_wait", "ticket.assign", "ticket.set_fields",
    "ticket.mark_ready", "ticket.subtask", "ticket.unpark", "ticket.park", "ticket.unarchive",
    "release.tag", "release.app_note", "release.edit", "automation.propose", "project.links",
    "project.features", "attachment.delete", "settings.users_admin", "card.answer",
    "ticket.checklist", "ticket.reopen", "comment.edit_own", "comment.delete",
    "settings.instance_brand", "project.reports_bulk", "project.lead", "project.create_archive",
    "ticket.create", "ticket.move_plan", "ticket.move_work", "comment.create", "project.reports",
    "ticket.progress", "ticket.edit_text", "project.configure", "project.admin_fields", "project.repo_admin",
    "project.repos", "project.labels", "milestone.admin", "ticket.release_held",
)  # fmt: skip
MUST_COVER_LISTED: dict[str, str] = {}  # every must-cover action has a probe (CL-850 S1)


def test_every_must_cover_action_is_probed_or_listed_with_a_reason() -> None:
    names = {a.id for a in cat.ACTIONS}
    for action_id in MUST_COVER:
        assert action_id in names, f"{action_id} is no catalogue action any more"
        assert (action_id in PROBES) != (action_id in MUST_COVER_LISTED), action_id
    assert set(MUST_COVER_LISTED.values()) <= set(verification.REASONS)
    assert set(MUST_COVER_LISTED) <= set(MUST_COVER)


# The doubted caller kinds: for these actions each of these kinds must be probed, or listed here with a reason.
MUST_COVER_KINDS: dict[str, tuple[str, ...]] = {
    "ticket.mark_ready": ("designated_lead", "operator"),
    "ticket.unarchive": ("designated_lead", "operator"),
    "release.tag": ("designated_lead", "operator"),
    "release.app_note": ("designated_lead", "operator"),
    "automation.propose": ("designated_lead", "operator"),
    "project.links": ("designated_lead", "operator", "admin_key"),
    "ticket.park": ("designated_lead", "operator", "router"),
    "ticket.unpark": ("designated_lead", "operator", "router"),
    "ticket.create": ("router",),
    "ticket.assign": ("router",),
    "ticket.edit_text": ("router",),
    "ticket.subtask": ("router",),
    "project.lead": ("admin_key",),
    "project.features": ("admin_key",),
    "project.create_archive": ("admin_key",),
}
KIND_LISTED: dict[tuple[str, str], str] = {}


def test_every_doubted_caller_kind_is_probed_or_listed_with_a_reason() -> None:
    for action_id, kinds in MUST_COVER_KINDS.items():
        assert action_id in MUST_COVER, action_id
        for kind in kinds:
            assert ((action_id, kind) in set(ROW_CELLS)) != ((action_id, kind) in KIND_LISTED), (
                action_id,
                kind,
            )
    assert set(KIND_LISTED.values()) <= set(verification.REASONS)


# -- the alternate paths of an action: named variants, each probed or listed (never silent) --------------
# Split an action only where its guard differs AND the variant is probed; until then it is listed here.
# The variants inside one road (`IN_ROAD_VARIANTS`) are written out independently; the road variants' names are read
# from `ROAD_COVERAGE`, so a road variant dropped from the table and the module together is caught by the road equality.
# Every other road of a probed action belongs to a named variant or a sweep (`SWEPT_BY`). A
# swept action's other roads are read from `ROADS` and every refused kind is sent there (the allowed kinds are then
# `verification.ALLOW_ONE_ROAD`). One table (the PR 51 architecture review, candidate B): the names of the road
# variants are read from it. Each variant is either probed on every named road or listed in the module.
ROAD_COVERAGE: dict[str, dict[tuple[str, str], str]] = {
    "plugin.switch": {
        (
            "PUT",
            "/api/projects/{slug}/plugins/{plugin_id}/access/{channel}",
        ): "plugin.switch:review-road",
    },
    "project.manage_access": {
        ("POST", "/api/projects/{slug}/access/contents"): "project.manage_access:contents-road",
    },
    "project.first_roles": {
        ("POST", "/api/access/first-filling"): "project.first_roles:all-at-once-road",
    },
    "plugin.secrets": {
        ("DELETE", "/api/plugins/{plugin_id}/secrets/{name}"): "plugin.secrets:delete-road",
    },
    "plugin.settings": {
        (
            "POST",
            "/api/plugin-settings/{plugin_id}/{section}/discard",
        ): "plugin.settings:discard-publish-back-roads",
        (
            "POST",
            "/api/plugin-settings/{plugin_id}/{section}/publish",
        ): "plugin.settings:discard-publish-back-roads",
        (
            "POST",
            "/api/plugin-settings/{plugin_id}/{section}/back",
        ): "plugin.settings:discard-publish-back-roads",
    },
    "project.image": {
        ("PUT", "/api/projects/{slug}/image"): "project.image:upload-road",
    },
    "project.reports_change": {
        (
            "DELETE",
            "/api/projects/{slug}/reports/{number}",
        ): "project.reports_change:delete-archive-restore-comment-roads",
        (
            "DELETE",
            "/api/projects/{slug}/reports/{number}/comments/{comment_id}",
        ): "project.reports_change:delete-archive-restore-comment-roads",
        (
            "POST",
            "/api/projects/{slug}/reports/{number}/archive",
        ): "project.reports_change:delete-archive-restore-comment-roads",
        (
            "POST",
            "/api/projects/{slug}/reports/{number}/restore",
        ): "project.reports_change:delete-archive-restore-comment-roads",
    },
    "comment.erase_text": {
        (
            "POST",
            "/api/tickets/{ref}/grill/{position}/erase",
        ): "comment.erase_text:question-and-report-roads",
        (
            "POST",
            "/api/projects/{slug}/reports/{number}/comments/{comment_id}/erase",
        ): "comment.erase_text:question-and-report-roads",
        (
            "POST",
            "/api/threads/{thread_id}/messages/{number}/erase",
        ): "comment.erase_text:threads-roads",
        ("POST", "/api/threads/{thread_id}/title/erase"): "comment.erase_text:threads-roads",
    },
    "automation.propose": {
        (
            "POST",
            "/api/projects/{slug}/scheduled-tasks/proposals",
        ): "automation.propose:scheduled-task-road",
    },
    "card.answer": {
        ("POST", "/api/tickets/{ref}/grill/send"): "card.answer:send-road",
    },
    "milestone.handoff": {
        (
            "POST",
            "/api/milestones/{ref}/handoffs/{handoff_id}/withdraw",
        ): "milestone.handoff:handoff-and-withdraw",
    },
    "milestone.members": {
        ("POST", "/api/milestones/{ref}/detach"): "milestone.members:held-creation-detach",
        ("POST", "/api/milestones/{ref}/tickets/new"): "milestone.members:held-creation-detach",
        ("POST", "/api/tickets"): "milestone.members:held-creation-detach",
    },
    "project.create_archive": {
        ("POST", "/api/projects/{slug}/archive"): "project.create_archive:archive-and-restore",
        ("POST", "/api/projects/{slug}/restore"): "project.create_archive:archive-and-restore",
    },
    "project.lead": {
        ("POST", "/api/projects"): "project.lead:create-road",
    },
    "project.links": {
        ("DELETE", "/api/projects/{slug}/links/{link_id}"): "project.links:change-and-delete-roads",
        ("PATCH", "/api/projects/{slug}/links/{link_id}"): "project.links:change-and-delete-roads",
    },
    "comment.create": {
        ("POST", "/api/projects/{slug}/threads"): "comment.create:threads-roads",
        ("POST", "/api/threads/{thread_id}/messages"): "comment.create:threads-roads",
        ("POST", "/api/threads/{thread_id}/close"): "comment.create:close-thread-roads",
        ("POST", "/api/threads/{thread_id}/reopen"): "comment.create:close-thread-roads",
    },
    "project.reports": {
        ("POST", "/api/projects/{slug}/reports/{number}/comments"): "project.reports:comment-road",
    },
    "deploy.manage": {
        ("POST", "/api/deploys/{ident}/cancel"): "deploy.manage:cancel-and-force-release",
        ("POST", "/api/deploys/{ident}/force-release"): "deploy.manage:cancel-and-force-release",
    },
    "milestone.admin": {
        ("POST", "/api/milestones/{ref}/archive"): "milestone.admin:archive-move-restore-create",
        ("POST", "/api/milestones/{ref}/move"): "milestone.admin:archive-move-restore-create",
        ("POST", "/api/milestones/{ref}/restore"): "milestone.admin:archive-move-restore-create",
        ("POST", "/api/projects/{slug}/milestones"): "milestone.admin:archive-move-restore-create",
    },
    "project.labels": {
        ("POST", "/api/projects/{slug}/labels"): "project.labels:create-and-delete",
        ("DELETE", "/api/projects/{slug}/labels/{label_id}"): "project.labels:create-and-delete",
        ("POST", "/api/labels"): "project.labels:global-labels",
        ("PATCH", "/api/labels/{label_id}"): "project.labels:global-labels",
        ("DELETE", "/api/labels/{label_id}"): "project.labels:global-labels",
    },
    "project.repos": {
        ("POST", "/api/projects/{slug}/repos"): "project.repos:create-road",
    },
    "project.repo_admin": {
        (
            "POST",
            "/api/projects/{slug}/repos/{repo_id}/unretire",
        ): "project.repo_admin:unretire-and-release-target",
        (
            "PUT",
            "/api/projects/{slug}/release-target",
        ): "project.repo_admin:unretire-and-release-target",
    },
    "project.reports_bulk": {
        (
            "POST",
            "/api/projects/{slug}/reports/archive/{batch}/undo",
        ): "project.reports_bulk:undo-road",
    },
    "release.draft": {
        (
            "DELETE",
            "/api/releases/{release_id}/publish-request",
        ): "release.draft:create-and-withdraw-roads",
        ("POST", "/api/projects/{slug}/releases"): "release.draft:create-and-withdraw-roads",
    },
    "settings.global_feature": {
        ("POST", "/api/project-access/enforcing"): "settings.global_feature:roles-on-road",
        ("POST", "/api/project-access/enforcing/off"): "settings.global_feature:roles-off-road",
    },
    "settings.users": {
        ("PATCH", "/api/users/{user_id}"): "settings.users:change-road",
        ("POST", "/api/users/{user_id}/restriction"): "settings.users:restriction-roads",
        ("POST", "/api/users/{user_id}/conversion"): "settings.users:restriction-roads",
    },
    "settings.users_admin": {
        ("PATCH", "/api/users/{user_id}"): "settings.users_admin:promote-disable-password",
    },
    "ticket.archive": {
        ("POST", "/api/projects/{slug}/archive-done"): "ticket.archive:archive-done-road",
    },
    "ticket.link": {
        ("DELETE", "/api/tickets/{ref}/blockers/{other}"): "ticket.link:links-and-blockers-roads",
        ("DELETE", "/api/tickets/{ref}/links/{link_id}"): "ticket.link:links-and-blockers-roads",
        ("POST", "/api/tickets/{ref}/links"): "ticket.link:links-and-blockers-roads",
    },
    "ticket.set_fields": {
        ("POST", "/api/tickets/{ref}/move"): "ticket.set_fields:plugin-word-road",
    },
    "ticket.set_wait": {
        ("POST", "/api/tickets/{ref}/move"): "ticket.set_wait:move-road",
    },
    "ticket.subtask": {
        ("PATCH", "/api/tickets/{ref}"): "ticket.subtask:patch-assignee-road",
    },
}
# The variants inside one road (a transfer, a PATCH field): written out independently, as before.
IN_ROAD_VARIANTS = frozenset(
    {
        "milestone.members:transfer-source-check",
        "project.create_setup:start-from-repo",
        "project.feature_switch:plugin-system",
        "release.delete:published",
        "ticket.create:fields-assignee-wait-links",
        "ticket.set_wait:creation-person-wait",
        "ticket.mark_ready:creation-label",
        "ticket.mark_ready:generic-patch-label",
        "ticket.milestone:transfer-and-clear",
        "ticket.set_wait:replace-person-wait",
    }
)
REQUIRED_VARIANTS = IN_ROAD_VARIANTS | {
    name for roads in ROAD_COVERAGE.values() for name in roads.values()
}
VARIANTS_LISTED = verification.VARIANTS  # the module holds them: the preview reads them too


# A variant has its own probe. Each request must reach the exact alternate route, and
# its caller and state use the same catalogue letter and refusal rules as the primary row.
VariantProbe = Callable[[World, Principal, str | None, Road], Any]


def _revoke_plugin_access(w: World, who: Principal, state: str | None, road: Road) -> Any:
    # A previous installation left an obsolete declaration. The project keeps its
    # switch and the admin must still be able to revoke the old grant.
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    plugin = f"old-{next(COUNTER)}"
    project = project_id(w, PROJECT)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO plugin_permission_receipts"
            " (project_id,receipt_id,plugin_id,channel,revision,decision,actor_id,saved_at,scope)"
            " VALUES (?,?,?,'stable',1,'approve',?,'t','{}')",
            (project, f"{plugin}:stable:1", plugin, WHO["admin"].id),
        )
    base = f"/api/projects/{PROJECT}/plugins"
    rows = w.admin("GET", f"{base}/access").json()["reviews"]
    row = next(r for r in rows if r["pluginId"] == plugin)
    result = w.send(
        who,
        "PUT",
        f"{base}/{plugin}/access/stable",
        json={"revision": 1, "decision": "revoke", "comparison": row["comparison"]},
    )
    wrote(result, lambda response: response["revision"] == 2)
    latest = db.query_one(
        "SELECT decision FROM plugin_permission_receipts"
        " WHERE project_id=? AND plugin_id=? ORDER BY revision DESC LIMIT 1",
        (project, plugin),
    )
    assert latest["decision"] == ("revoke" if result.status_code == 200 else "approve")
    return result


def _role_contents(w: World, who: Principal, state: str | None, road: Road) -> Any:
    url = road[1].format(slug=PROJECT)
    with first_version(w):
        alive_session(w, who)  # before the preview: a new person makes that stale
        made_from = w.admin("GET", url).json()["contentsRevision"]
        body = {"roles": {"reviewer": ["ticket.close"]}, "contentsRevision": made_from}
        shown = w.admin("POST", f"{url}/preview", json=body)
        assert shown.status_code == 200, shown.text
        sent = {**body, "hash": shown.json()["hash"], "reason": "Less"}
        got = w.send(who, "POST", url, json=sent, headers={"cookie": f"{SESSION_COOKIE}=parity"})
        page = w.admin("GET", url).json()
        reviewer = next(role for role in page["roles"] if role["id"] == "reviewer")
        assert reviewer["own"] is (got.status_code == 200)
        assert (reviewer["actions"] == ["ticket.close"]) is (got.status_code == 200)
    return got


def _fill_first_roles(w: World, who: Principal, state: str | None, road: Road) -> Any:
    """Nobody loses anything here, so that is not what refuses."""
    with (
        first_version(w, filled=False),
        mock.patch.object(filling_obstacles, "of_report", lambda _: ()),
        mock.patch.object(project_access_router, "CopyBefore", NamedCopy),
    ):
        alive_session(w, WHO["admin"])
        shown = w.admin("POST", "/api/permissions/preview", json={})
        assert shown.status_code == 200, shown.text
        assert shown.json()["fillingObstacles"] == []
        sent = {"reason": "parity", "version": shown.json()["version"]}
        got = w.send(
            who, "POST", road[1], json=sent, headers={"cookie": f"{SESSION_COOKIE}=parity"}
        )
        for table in ("project_access_seed", "project_access_revisions", "project_roles"):
            wrote_rows = w.client.app.state.chl.db.query(f"SELECT 1 FROM {table}")  # noqa: S608
            assert bool(wrote_rows) is (got.status_code == 200)
    return got


def _remove_plugin_value(w: World, who: Principal, state: str | None, road: Road) -> Any:
    made = _plugin_secret(w, WHO["admin"], None)
    assert made.status_code == 200 and made.json()["secrets"][0]["state"] == "present"
    got = w.send(who, "DELETE", f"/api/plugins/{VAULT}/secrets/token")
    wrote(got, lambda b: b["secrets"][0]["state"] == "missing")
    plugins = w.admin("GET", "/api/plugins").json()["plugins"]
    vault = next(p for p in plugins if p["id"] == VAULT)
    assert vault["secrets"][0]["state"] == ("missing" if got.status_code == 200 else "present")
    return got


def _plugin_settings_post(w: World, who: Principal, state: str | None, road: Road) -> Any:
    what = road[1].rsplit("/", 1)[1]
    with a_plugin_with_settings(w):

        def seen() -> dict[str, Any]:
            now = _settings_before(w)
            return {"draftRev": now["draftRev"], "revision": now["revision"]}

        def draft(days: int) -> None:
            body = {"values": {"days": days}, **seen()}
            assert w.admin("PUT", f"{SETTINGS}/texts/draft", json=body).status_code == 200

        if what == "back":  # two published versions, the first one to go back to
            for days in (4, 5):
                draft(days)
                body = {"reason": "parity", **seen()}
                assert w.admin("POST", f"{SETTINGS}/texts/publish", json=body).status_code == 200
        draft(6)
        before = _settings_before(w)
        more = {"publish": {"reason": "parity"}, "back": {"reason": "parity", "to": 1}}
        url = f"{SETTINGS}/texts/{what}"
        got = w.send(who, "POST", url, json={**more.get(what, {}), **seen()})
        after = _settings_now(w)
        if got.status_code == 200:
            assert (after["draft"] is None) is (what != "back")
            assert after["revision"] == before["revision"] + (what != "discard")
        else:
            assert after == before
    return got


def _plugin_feature(w: World, who: Principal, state: str | None, road: Road) -> Any:
    base = f"/api/projects/{PROJECT}"
    entries = w.admin("GET", f"{base}/feature-states").json()["entries"]
    entry = next(e for e in entries if e["system"] == "plugins" and e["key"] == "hello")
    url = f"{base}/features/{entry['id']}"
    enabled = not entry["value"]
    got = w.send(who, "PUT", url, json={"enabled": enabled, "revision": entry["revision"]})
    wrote(got, lambda b: b["system"] == "plugins" and b["key"] == "hello" and b["value"] is enabled)
    plugins = w.admin("GET", f"/api/plugins?project={PROJECT}").json()["plugins"]
    saved = next(p for p in plugins if p["id"] == "hello")
    assert saved["enabled"] is (enabled if got.status_code == 200 else entry["value"])
    if got.status_code == 200:
        back = w.admin("PUT", url, json={"enabled": entry["value"], "revision": saved["revision"]})
        assert back.status_code == 200 and back.json()["value"] == entry["value"]
    return got


def _scheduled_proposal(w: World, who: Principal, state: str | None, road: Road) -> Any:
    # A proposal only. No task is activated or scheduled.
    url = f"/api/projects/{PROJECT}/scheduled-tasks"
    task = {
        "name": f"Proposal {next(COUNTER)}",
        "agent": "@lead",
        "instruction": "Summarize the board.",
        "schedule": {"kind": "every_hours", "n": 6},
    }
    with proposal_membership(w, who, state == "project_member"):
        got = w.send(
            who, "POST", f"{url}/proposals", json={"task": task, "reason": "Weekly review"}
        )
    wrote(got, lambda b: b["task"]["state"] == "proposed" and b["task"]["nextRunAt"] is None, 201)
    listed = w.admin("GET", url).json()["proposals"]
    assert [p["proposedBy"] for p in listed if p["name"] == task["name"]] == (
        [who.id] if got.status_code == 201 else []
    )
    return got


def _send_answers(w: World, who: Principal, state: str | None, road: Road) -> Any:
    key = w.ticket()
    give(w, key, WHO["agent"])
    url = f"/api/tickets/{key}/grill"
    asked = w.send(WHO["agent"], "POST", url, json={"questions": ["Where?", "When?"]})
    assert asked.status_code == 201, asked.text
    # Answer only the first question. The last answer would already send the round.
    one = w.admin("POST", f"{url}/1/answer", json={"text": "Here"})
    assert one.status_code == 200 and one.json()["grill"]["unsent"] == 1, one.text
    got = w.send(who, "POST", f"{url}/send")
    wrote(got, lambda b: b["grill"]["unsent"] == 0 and b["grill"]["questions"][0]["sent"])
    return got


def _change_project_link(w: World, who: Principal, state: str | None, road: Road) -> Any:
    base = f"/api/projects/{PROJECT}/links"
    made = _project_links(w, WHO["admin"], None)
    assert made.status_code == 201, made.text
    link = made.json()["link"]
    url = f"{base}/{link['id']}"
    if road[0] == "PATCH":
        got = w.send(who, "PATCH", url, json={"label": "Updated"})
        wrote(got, lambda b: b["link"]["label"] == "Updated")
    else:
        got = w.send(who, "DELETE", url)
        if got.status_code < 300:
            assert got.status_code == 204
    links = w.admin("GET", base).json()["links"]
    labels = [r["label"] for r in links if r["id"] == link["id"]]
    expected = {200: ["Updated"], 204: []}.get(got.status_code, [link["label"]])
    assert labels == expected
    if labels:  # each test gives back its slot in the project's shared list
        assert w.admin("DELETE", url).status_code == 204
    return got


def _report_comment(w: World, who: Principal, state: str | None, road: Road) -> Any:
    number = report_by(w, WHO["admin"])
    url = f"/api/projects/{PROJECT}/reports/{number}/comments"
    got = w.send(who, "POST", url, json={"bodyMarkdown": "New comment"})
    wrote(got, lambda b: b["comment"]["author"]["id"] == who.id, 201)
    comments = w.admin("GET", url).json()["comments"]
    assert [c["author"]["id"] for c in comments] == ([who.id] if got.status_code == 201 else [])
    return got


def _write_in_threads(w: World, who: Principal, state: str | None, road: Road) -> Any:
    app = w.client.app.state.chl  # type: ignore[attr-defined]
    with app.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO project_plugins VALUES (?, 'threads', 1, 1, 't', ?)",
            (project_id(w, PROJECT), OWNER_ID),
        )
        if who.kind == "agent":  # who is not of the project: `test_real_door_threads.py`
            conn.execute(
                "INSERT OR IGNORE INTO agent_projects VALUES (?, ?, ?, 't')",
                (who.id, project_id(w, PROJECT), OWNER_ID),
            )
    url, body = f"/api/projects/{PROJECT}/threads", {"title": "T", "spoken": "Hello"}
    with (
        pytest.MonkeyPatch.context() as mp
    ):  # its package is there, also in a world without plugins
        mp.setitem(app.services["plugins"].installed, "threads", object())
        if road[1] != "/api/projects/{slug}/threads":
            made = w.send(WHO["admin"], "POST", url, json={**body, "clientId": uuid.uuid4().hex})
            assert made.status_code == 201, made.text
            url = f"/api/threads/{made.json()['thread']['id']}/messages"
            del body["title"]
        got = w.send(who, "POST", url, json={**body, "clientId": uuid.uuid4().hex})
    wrote(got, lambda b: b["thread"]["lastMessageAt"] != "", 201)
    return got


def _close_thread(w: World, who: Principal, state: str | None, road: Road) -> Any:
    """An agent as the lead of the project; one that is not: `test_threads.py`."""
    app = w.client.app.state.chl  # type: ignore[attr-defined]
    here = project_id(w, PROJECT)
    lead = app.db.query_one("SELECT lead_id FROM projects WHERE id = ?", (here,))["lead_id"]
    with app.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO project_plugins VALUES (?, 'threads', 1, 1, 't', ?)",
            (here, OWNER_ID),
        )
        if who.kind == "agent":
            conn.execute("UPDATE projects SET lead_id = ? WHERE id = ?", (who.id, here))
    body = {"title": "T", "spoken": "Hello", "clientId": uuid.uuid4().hex}
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setitem(app.services["plugins"].installed, "threads", object())
            made = w.admin("POST", f"/api/projects/{PROJECT}/threads", json=body)
            assert made.status_code == 201, made.text
            url = f"/api/threads/{made.json()['thread']['id']}"
            opens = road[1].endswith("/reopen")
            if opens:
                assert w.admin("POST", f"{url}/close", json={"seen": 1}).status_code == 200
            got = w.send(
                who,
                "POST",
                f"{url}/reopen" if opens else f"{url}/close",
                json=None if opens else {"seen": 1},
            )
            closed = w.admin("GET", url).json()["thread"]["closed"] is not None
    finally:
        with app.db.write() as conn:
            conn.execute("UPDATE projects SET lead_id = ? WHERE id = ?", (lead, here))
    assert closed == ((got.status_code == 200) != opens)
    return got


def _erase_in_threads(w: World, who: Principal, state: str | None, road: Road) -> Any:
    app = w.client.app.state.chl  # type: ignore[attr-defined]
    with app.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO project_plugins VALUES (?, 'threads', 1, 1, 't', ?)",
            (project_id(w, PROJECT), OWNER_ID),
        )
    body = {"title": "T", "spoken": "Hello", "clientId": uuid.uuid4().hex}
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(app.services["plugins"].installed, "threads", object())
        made = w.admin("POST", f"/api/projects/{PROJECT}/threads", json=body)
        assert made.status_code == 201, made.text
        url = f"/api/threads/{made.json()['thread']['id']}"
        title = road[1].endswith("/title/erase")
        got = w.send(who, "POST", f"{url}/{'title' if title else 'messages/1'}/erase")
        now = w.admin("GET", url).json()
    gone = (now["thread"]["title"], now["messages"][0]["spoken"])
    left = ("", "Hello") if title else ("T", "")
    assert gone == (left if got.status_code == 204 else ("T", "Hello"))
    return got


def _erase_text(w: World, who: Principal, state: str | None, road: Road) -> Any:
    seen = {"editedAt": None}
    if "/grill/" in road[1]:
        key = w.ticket()
        asked = w.send(
            WHO["designated_lead"],
            "POST",
            f"/api/tickets/{key}/grill",
            json={"questions": ["Why?"]},
        )
        assert asked.status_code == 201, asked.text
        given = w.admin("POST", f"/api/tickets/{key}/grill/1/answer", json={"text": "So"})
        assert given.status_code == 200, given.text
        got = w.send(who, "POST", f"/api/tickets/{key}/grill/1/erase", json=seen)
        [now] = w.admin("GET", f"/api/tickets/{key}/grill").json()["grill"]["questions"]
        assert (now["question"] == "") == (got.status_code == 204)
        return got
    if road not in w.report_projects:
        w.report_projects[road] = new_project(w)["slug"]
    slug = w.report_projects[road]
    url = f"/api/projects/{slug}/reports/{report_by(w, WHO['admin'], slug)}/comments"
    cid = w.admin("POST", url, json={"bodyMarkdown": "Erase me"}).json()["comment"]["id"]
    assert w.admin("DELETE", f"{url}/{cid}").status_code == 204
    got = w.send(who, "POST", f"{url}/{cid}/erase", json=seen)
    [now] = w.admin("GET", url).json()["comments"]
    assert (now["erased"] is not None) == (got.status_code == 204)
    return got


def _change_report(w: World, who: Principal, state: str | None, road: Road) -> Any:
    author = setup_author(who) if state == "author" else someone_else(who)
    comment = road[1].endswith("/comments/{comment_id}")
    # Keep each road within the project's daily publication cap without making and
    # retiring a project on every request. Each request still gets its own fresh report.
    if road not in w.report_projects:
        w.report_projects[road] = new_project(w)["slug"]
    slug = w.report_projects[road]
    number = report_by(w, WHO["admin"] if comment else author, slug)
    url = f"/api/projects/{slug}/reports/{number}"
    if comment:
        made = w.send(author, "POST", f"{url}/comments", json={"bodyMarkdown": "Remove me"})
        assert made.status_code == 201, made.text
        cid = made.json()["comment"]["id"]
        got = w.send(who, "DELETE", f"{url}/comments/{cid}")
        saved = w.admin("GET", f"{url}/comments").json()["comments"]
        assert len(saved) == 1 and saved[0]["id"] == cid
        assert bool(saved[0]["deletedAt"]) == (got.status_code == 204)
    elif road[0] == "DELETE":
        got = w.send(who, "DELETE", url)
        assert w.admin("GET", url).status_code == (404 if got.status_code == 204 else 200)
    else:
        operation = road[1].rsplit("/", 1)[1]
        restore = operation == "restore"
        if restore:
            archived = w.admin("POST", f"{url}/archive")
            assert archived.status_code == 200 and archived.json()["report"]["archivedAt"]
        got = w.send(who, "POST", f"{url}/{operation}")
        wrote(got, lambda b: bool(b["report"]["archivedAt"]) != restore)
        report = w.admin("GET", url).json()["report"]
        assert bool(report["archivedAt"]) == (restore != (got.status_code == 200))
    if road[0] == "DELETE" and got.status_code < 300:
        assert got.status_code == 204
    return got


def _undo_reports(w: World, who: Principal, state: str | None, road: Road) -> Any:
    project = new_project(w)
    base = f"/api/projects/{project['slug']}/reports"
    archived = archive_report_batch(w, project["slug"], WHO["admin"])
    assert archived.status_code == 200 and archived.json()["count"] == 1
    batch = archived.json()["batch"]
    got = w.send(who, "POST", f"{base}/archive/{batch}/undo")
    wrote(got, lambda b: b["batch"] == batch and b["count"] == 1)
    assert w.admin("GET", base).json()["archivedCount"] == (0 if got.status_code == 200 else 1)
    archive_fixture_project(w, project)
    return got


def _label_variant(w: World, who: Principal, state: str | None, road: Road) -> Any:
    method, template = road
    scope = PROJECT if "{slug}" in template else None
    base = f"/api/projects/{PROJECT}/labels" if scope else "/api/labels"
    name = f"Label {next(COUNTER)}"
    body = {"name": name, "color": "coral"}
    url, options = base, {"json": body}
    if method != "POST":
        made = (
            w.made(projects.create_label, PROJECT, json=body)
            if scope
            else w.made(projects.create_global_label, json=body)
        )
        target = made["label"]
        url = f"{base}/{target['id']}"
        if method == "DELETE":
            url += f"?revision={target['revision']}"
            options = {}
        else:
            assert method == "PATCH"
            options = {"json": {"revision": target["revision"], "name": f"{name} edited"}}
    # A project grant, even one on the caller's own project, cannot change a global label.
    wrong = OTHER if scope else PROJECT
    with project_admin_right(w, who, scope if state == "project_admin" else wrong):
        got = sent_by(w, who, state == "delegation", method, url, **options)
    labels = w.admin("GET", base).json()["labels"]
    if method == "POST":
        wrote(got, lambda b: b["label"]["name"] == name, 201)
        assert any(row["name"] == name for row in labels) == (got.status_code == 201)
    else:
        matches = [row["name"] for row in labels if row["id"] == target["id"]]
        expected = [name]
        if got.status_code < 300:
            assert got.status_code == (204 if method == "DELETE" else 200)
            expected = [] if method == "DELETE" else [f"{name} edited"]
        assert matches == expected
    return got


def _create_repo(w: World, who: Principal, state: str | None, road: Road) -> Any:
    url = f"/api/projects/{PROJECT}/repos"
    name = f"repo{next(COUNTER)}"
    with project_admin_right(w, who, PROJECT if state == "project_admin" else OTHER):
        got = sent_by(
            w, who, state == "delegation", "POST", url, json={"owner": "acme", "name": name}
        )
    wrote(got, lambda b: b["repo"]["fullName"] == f"acme/{name}", 201)
    assert any(r["name"] == name for r in w.admin("GET", url).json()["repos"]) == (
        got.status_code == 201
    )
    return got


def _restore_or_target(w: World, who: Principal, state: str | None, road: Road) -> Any:
    project = new_project(w)
    slug = project["slug"]
    repo = new_repo(w, slug)
    url = f"/api/projects/{slug}"
    with project_admin_right(w, who, slug):
        if road[0] == "POST":
            base = f"{url}/repos/{repo['id']}"
            retired = w.admin("POST", f"{base}/retire", json={"revision": repo["revision"]})
            assert retired.status_code == 200 and retired.json()["repo"]["retiredAt"]
            got = sent_by(
                w,
                who,
                state == "delegation",
                "POST",
                f"{base}/unretire",
                json={"revision": retired.json()["repo"]["revision"]},
            )
            wrote(got, lambda b: b["repo"]["retiredAt"] is None)
        else:
            got = sent_by(
                w,
                who,
                state == "delegation",
                "PUT",
                f"{url}/release-target",
                json={
                    "projectRevision": project["revision"],
                    "repoId": repo["id"],
                    "seen": {"repo": repo["fullName"], "branch": repo["defaultBranch"]},
                },
            )
            wrote(
                got,
                lambda b: b["repos"][0]["id"] == repo["id"] and b["repos"][0]["isReleaseTarget"],
            )
    after = w.admin("GET", f"{url}/repos?includeRetired=true").json()
    saved = next(r for r in after["repos"] if r["id"] == repo["id"])
    if road[0] == "POST":
        assert bool(saved["retiredAt"]) == (got.status_code != 200)
    else:
        assert saved["isReleaseTarget"] == (got.status_code == 200)
    archive_fixture_project(w, {**project, "revision": after["projectRevision"]})
    return got


def _archive_or_restore(w: World, who: Principal, state: str | None, road: Road) -> Any:
    project = new_project(w)
    url = f"/api/projects/{project['slug']}"
    op = road[1].rsplit("/", 1)[1]
    if op == "restore":
        archive_fixture_project(w, project)
        project = w.admin("GET", url).json()["project"]
        assert project["archivedAt"]
    got = sent_by(
        w, who, state == "delegation", "POST", f"{url}/{op}", json={"revision": project["revision"]}
    )
    wrote(got, lambda b: bool(b["project"]["archivedAt"]) == (op == "archive"))
    after = w.admin("GET", url).json()["project"]
    assert bool(after["archivedAt"]) == ((op == "archive") == (got.status_code == 200))
    if not after["archivedAt"]:
        archive_fixture_project(w, after)
    return got


def _project_with_lead(w: World, who: Principal, state: str | None, road: Road) -> Any:
    # Creation includes a lead and requires the creation delegation as well. Unlike a
    # lead-only PATCH, a request by the lead without a confirmed message must fail.
    n = next(COUNTER)
    slug = f"lead{n}"
    key = "L" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    body = {"slug": slug, "key": key, "name": slug, "leadId": PROJECT_LEAD}
    if who.key_scope == "admin" and state == "crewhub_lead":
        alone = w.send(CREWHUB_LEAD, "POST", "/api/projects", json=body)
        assert classify(alone, "project.create_archive", "admin_key") == "refused", alone.text
        got = delegated(w, "POST", "/api/projects", json=body)
    else:
        got = w.send(who, "POST", "/api/projects", json=body)
    wrote(got, lambda b: b["project"]["lead"]["id"] == PROJECT_LEAD, 201)
    if got.status_code == 201:
        archive_fixture_project(w, got.json()["project"])
    return got


def _project_from_repo(w: World, who: Principal, state: str | None, road: Road) -> Any:
    # Only a pending start is created. There is no clone, filesystem access or host command.
    n = next(COUNTER)
    slug = f"setup{n}"
    key = "F" + "".join(chr(65 + int(d)) for d in f"{n:03d}")
    got = w.send(
        CREWHUB_LEAD if who.key_scope == "admin" else who,
        "POST",
        "/api/projects",
        json={
            "slug": slug,
            "key": key,
            "name": slug,
            "leadId": PROJECT_LEAD,
            "rootFolder": f"/work/{slug}",
            "startFrom": {"repo": "acme/site", "branch": "main"},
        },
    )
    wrote(got, lambda b: b["project"]["repoCount"] == 1, 201)
    if got.status_code == 201:
        start = w.admin("GET", f"/api/projects/{slug}/start").json()["start"]
        assert (start["state"], start["owner"], start["repo"], start["branch"]) == (
            "pending",
            "acme",
            "site",
            "main",
        )
        archive_fixture_project(w, got.json()["project"])
    return got


def _milestone_variant(w: World, who: Principal, state: str | None, road: Road) -> Any:
    milestones_on(w)
    op = road[1].rsplit("/", 1)[1]
    body: dict[str, Any]
    if op == "milestones":
        url = f"/api/projects/{PROJECT}/milestones"
        body = {"title": f"Milestone {next(COUNTER)}"}
    else:
        if op == "move":
            milestone(w)  # put another milestone before the one being moved to the top
        target = milestone(w)
        base = f"/api/milestones/{target['key']}"
        if op in ("archive", "restore"):
            closed = w.admin(
                "PATCH", base, json={"revision": target["revision"], "state": "cancelled"}
            )
            assert closed.status_code == 200, closed.text
            target = closed.json()["milestone"]
            if op == "restore":
                archived = w.admin("POST", f"{base}/archive", json={"revision": target["revision"]})
                assert archived.status_code == 200 and archived.json()["milestone"]["archivedAt"]
                target = archived.json()["milestone"]
        url = f"{base}/{op}"
        body = {"revision": target["revision"]}
        if op == "move":
            body["afterId"] = None
    with project_admin_right(w, who, PROJECT if state == "project_admin" else OTHER):
        got = sent_by(w, who, state == "delegation", "POST", url, json=body)
    if op == "milestones":
        wrote(got, lambda b: b["milestone"]["title"] == body["title"], 201)
    elif op == "move":
        wrote(got, lambda b: b["milestone"]["position"] < target["position"])
    else:
        wrote(got, lambda b: bool(b["milestone"]["archivedAt"]) == (op == "archive"))
    return got


def read_ticket(w: World, key: str) -> dict[str, Any]:
    read = w.admin("GET", f"/api/tickets/{key}")
    assert read.status_code == 200, read.text
    return dict(read.json()["ticket"])


def _create_with_fields(w: World, who: Principal, state: str | None, road: Road) -> Any:
    assignee = who.id if who.kind == "agent" else WHO["agent"].id
    return _create_waiting_ticket(w, who, assignee)


def _initial_person_wait(w: World, who: Principal, state: str | None, road: Road) -> Any:
    assignee = who.id if state == "assignee" and who.kind == "agent" else None
    return _create_waiting_ticket(w, who, assignee)


def _create_waiting_ticket(w: World, who: Principal, assignee: str | None) -> Any:
    other = w.ticket()
    title = f"Follow-up {next(COUNTER)}"
    got = w.send(
        who,
        "POST",
        "/api/tickets",
        json={
            "title": title,
            "project": PROJECT,
            "priority": "high",
            "assigneeId": assignee,
            "waitingOnId": "member-a",
            "links": [{"type": "ticket", "ref": other}],
        },
    )
    wrote(got, lambda b: b["ticket"]["title"] == title, 201)
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    rows = db.query("SELECT id, waiting_asker_id FROM tickets WHERE title = ?", (title,))
    assert len(rows) == (1 if got.status_code == 201 else 0)
    if rows:
        ticket = read_ticket(w, rows[0]["id"])
        assert ticket["priority"] == "high" and rows[0]["waiting_asker_id"] is None
        assert (ticket["assignee"] or {}).get("id") == assignee
        assert ticket["waitingOn"]["id"] == "member-a"
        assert [(link["type"], link["ref"]) for link in ticket["links"]] == [("ticket", other)]
    return got


def _archive_done(w: World, who: Principal, state: str | None, road: Road) -> Any:
    # Two tickets are in the confirmed snapshot. A third Done ticket stays out of it.
    base = f"/api/projects/{PROJECT}"
    first, second = w.ticket(status="done"), w.ticket(status="done")
    preview = w.admin("GET", f"{base}/archive-preview").json()["tickets"]
    snapshot = [
        {"id": t["id"], "version": t["version"]} for t in preview if t["key"] in (first, second)
    ]
    assert len(snapshot) == 2
    later = w.ticket(status="done")
    got = w.send(who, "POST", f"{base}/archive-done", json={"tickets": snapshot})
    wrote(got, lambda b: b["archived"] == 2 and bool(b["batchId"]))
    for key in (first, second):
        assert bool(read_ticket(w, key)["archivedAt"]) == (got.status_code == 200)
    assert read_ticket(w, later)["archivedAt"] is None
    return got


def _ticket_link(w: World, who: Principal, state: str | None, road: Road) -> Any:
    key = w.ticket()
    other = w.ticket(project=PROJECT if state == "same_project" else OTHER)
    base = f"/api/tickets/{key}"
    if road[1].endswith("/blockers/{other}"):
        made = w.admin("POST", f"{base}/blockers", json={"by": other})
        assert made.status_code == 201 and made.json()["ticket"]["blockedBy"][0]["key"] == other
        got = w.send(who, "DELETE", f"{base}/blockers/{other}")
        assert [r["key"] for r in read_ticket(w, key)["blockedBy"]] == (
            [] if got.status_code == 204 else [other]
        )
        assert [r["key"] for r in read_ticket(w, other)["blocking"]] == (
            [] if got.status_code == 204 else [key]
        )
    else:
        body = {"type": "ticket", "ref": other}
        if road[0] == "POST":
            got = w.send(who, "POST", f"{base}/links", json=body)
            wrote(got, lambda b: b["link"]["ref"] == other, 201)
            present = got.status_code == 201
        else:
            made = w.admin("POST", f"{base}/links", json=body)
            assert made.status_code == 201, made.text
            got = w.send(who, "DELETE", f"{base}/links/{made.json()['link']['id']}")
            present = got.status_code != 204
        assert [link["ref"] for link in read_ticket(w, key)["links"]] == (
            [other] if present else []
        )
    if road[0] == "DELETE" and got.status_code < 300:
        assert got.status_code == 204
    return got


def _wait_move(w: World, who: Principal, state: str | None, road: Road) -> Any:
    key = w.ticket()
    if state == "assignee" and who.kind == "agent":
        give(w, key, who)
    before = w.version(key)
    got = w.move(key, "planned", who, waitingOnId="member-a")
    ticket = read_ticket(w, key)
    if got.status_code < 300:
        assert got.status_code == 200 and ticket["status"] == "planned"
        assert ticket["waitingOn"]["id"] == "member-a"
    else:
        # A refused wait also leaves the move and ticket version untouched.
        assert ticket["status"] == "backlog" and ticket["waitingOn"] is None
        assert ticket["version"] == before
    return got


def _plugin_word(w: World, who: Principal, state: str | None, road: Road) -> Any:
    """CL-854: no word of a plugin, on the status the ticket has: the ticket keeps its place."""
    key = w.ticket()
    before = read_ticket(w, key)
    got = w.move(key, before["status"], who, pluginStatus=None)
    after = read_ticket(w, key)
    assert after["status"] == before["status"]
    assert (after["version"] > before["version"]) is (got.status_code == 200)
    return got


def _change_person_wait(
    w: World, who: Principal, state: str | None, road: Road, *, clear: bool = False
) -> Any:
    key = w.ticket()
    if state == "assignee" and who.kind == "agent":
        give(w, key, who)
    w.patched(key, waitingOnId="member-a")
    before = w.version(key)
    waiting = None if clear else "member-b"
    got = w.patch(key, who, waitingOnId=waiting)
    ticket = read_ticket(w, key)
    if got.status_code < 300:
        assert got.status_code == 200 and ticket["version"] > before
        expected = waiting
    else:
        assert ticket["version"] == before
        expected = "member-a"
    assert (ticket["waitingOn"] or {}).get("id") == expected
    return got


@pytest.mark.parametrize("clear", [False, True])
def test_member_changes_a_wait_addressed_to_another(world: World, clear: bool) -> None:
    key = world.ticket()
    who = WHO["member"]
    assert who.id != "member-b"
    before = world.patch(key, WHO["admin"], waitingOnId="member-b")
    assert before.status_code == 200 and before.json()["ticket"]["waitingOn"]["id"] == "member-b"
    target = None if clear else new_person(world)["id"]
    got = world.patch(key, who, waitingOnId=target)
    assert got.status_code == 200, got.text
    saved = read_ticket(world, key)
    assert saved["version"] > before.json()["ticket"]["version"]
    assert (saved["waitingOn"] or {}).get("id") == target


@pytest.mark.parametrize("member", [True, False])
def test_original_asker_after_reassignment(world: World, member: bool) -> None:
    """A past asker may clear an existing wait while still a member. Replacing it
    also asks a new person and needs current standing for that second action."""
    asker = WHO["agent"]
    key = world.ticket(assigneeId=asker.id)
    assert world.patch(key, asker, waitingOnId="member-a").status_code == 200
    give(world, key, WHO["designated_lead"])
    version = world.version(key)
    road = ("PATCH", "/api/tickets/{ref}")
    variant = "ticket.set_wait:replace-person-wait"
    if not member:
        membership(world, asker.id, False)
    try:
        changed = world.patch(key, asker, waitingOnId="member-b")
        # A former member cannot clear the first wait. A member can, then fails
        # at the second guard because the ticket has a different assignee.
        assert (
            classify(changed, "ticket.set_wait", "agent", road, variant=None if member else variant)
            == "refused"
        )
        current = read_ticket(world, key)
        assert current["waitingOn"]["id"] == "member-a" and current["version"] == version
        cleared = world.patch(key, asker, waitingOnId=None)
        if member:
            assert cleared.status_code == 200 and read_ticket(world, key)["waitingOn"] is None
        else:
            assert classify(cleared, "ticket.set_wait", "agent", road, variant=variant) == "refused"
            assert read_ticket(world, key)["waitingOn"]["id"] == "member-a"
    finally:
        if not member:
            membership(world, asker.id, True)


def _assign_subtask(w: World, who: Principal, state: str | None, road: Road) -> Any:
    parent = w.ticket()
    if state == "parent_assignee" and who.kind == "agent":
        give(w, parent, who)
    child = w.ticket(parent=parent, assigneeId="member-a")
    got = w.patch(child, who, assigneeId=WHO["agent"].id)
    wrote(got, lambda b: b["ticket"]["assignee"]["id"] == WHO["agent"].id)
    assert read_ticket(w, child)["assignee"]["id"] == (
        WHO["agent"].id if got.status_code == 200 else "member-a"
    )
    return got


def _withdraw_handoff(w: World, who: Principal, state: str | None, road: Road) -> Any:
    made = _milestone_handoff(w, WHO["admin"], None)
    assert made.status_code == 201, made.text
    handoff = made.json()["handoff"]
    assert handoff["withdrawable"] and handoff["count"] == 1
    base = f"/api/milestones/{handoff['milestoneId']}"
    revision = w.admin("GET", base).json()["milestone"]["revision"]
    got = w.send(
        who, "POST", f"{base}/handoffs/{handoff['id']}/withdraw", json={"revision": revision}
    )
    wrote(got, lambda b: b["handoff"]["withdrawnBy"]["id"] == who.id)
    ticket = read_ticket(w, handoff["tickets"][0]["key"])
    if got.status_code == 200:
        assert ticket["held"] and ticket["status"] == "backlog" and ticket["assignee"] is None
    else:
        assert not ticket["held"] and ticket["status"] == "planned"
        assert ticket["assignee"]["id"] == handoff["recipient"]["id"]
    return got


def _milestone_member(w: World, who: Principal, state: str | None, road: Road) -> Any:
    owner = who.id if state == "milestone_owner" and who.agent_role == "lead" else None
    ms = milestone(w, owner)
    base = f"/api/milestones/{ms['key']}"
    if road[1].endswith("/detach"):
        key = w.ticket()
        target = w.patched(key, milestoneId=ms["id"])
        got = w.send(
            who,
            "POST",
            f"{base}/detach",
            json={
                "revision": ms["revision"],
                "reason": "Rescheduled",
                "tickets": [{"id": target["id"], "version": target["version"]}],
            },
        )
        wrote(got, lambda b: [t["id"] for t in b["detached"]] == [target["id"]])
        saved = read_ticket(w, key)
        assert (saved["milestone"] or {}).get("id") == (
            None if got.status_code == 200 else ms["id"]
        )
    else:
        title = f"Prepared {next(COUNTER)}"
        if road[1] == "/api/tickets":
            got = w.send(
                who,
                "POST",
                "/api/tickets",
                json={
                    "project": PROJECT,
                    "title": title,
                    "milestoneId": ms["id"],
                    "held": True,
                },
            )
        else:
            got = w.send(who, "POST", f"{base}/tickets/new", json={"title": title})
        wrote(got, lambda b: b["ticket"]["held"] and b["ticket"]["status"] == "backlog", 201)
        rows = w.admin("GET", f"{base}/tickets").json()["tickets"]
        assert [(r["title"], r["held"]) for r in rows] == (
            [(title, True)] if got.status_code == 201 else []
        )
    return got


def _transfer(
    w: World, who: Principal, state: str | None, road: Road, *, missing: str = "source"
) -> Any:
    # In the negative case leave the caller standing on exactly one side. The
    # designated lead stays on its own project and has standing on both regardless.
    owner = who.id if who.agent_role == "lead" and who.id != PROJECT_LEAD else None
    good = state == "milestone_owner"
    source = milestone(w, owner if good or missing == "target" else None)
    target = milestone(w, owner if good or missing == "source" else None)
    key = w.ticket()
    ticket = w.patched(key, milestoneId=source["id"])
    if road[0] == "PATCH":
        got = w.patch(key, who, milestoneId=target["id"])
        wrote(got, lambda b: b["ticket"]["milestone"]["id"] == target["id"])
    else:
        got = w.send(
            who,
            "POST",
            f"/api/milestones/{target['key']}/attach",
            json={
                "revision": target["revision"],
                "tickets": [{"id": ticket["id"], "version": ticket["version"]}],
            },
        )
        wrote(
            got,
            lambda b: (
                [(t["id"], t["source"]["id"]) for t in b["transferred"]]
                == [(ticket["id"], source["id"])]
            ),
        )
    saved = read_ticket(w, key)
    assert saved["milestone"]["id"] == (target["id"] if got.status_code == 200 else source["id"])
    if got.status_code != 200:
        assert saved["version"] == ticket["version"]
    return got


def _clear_milestone(w: World, who: Principal, state: str | None, road: Road) -> Any:
    owner = who.id if state == "milestone_owner" and who.agent_role == "lead" else None
    source = milestone(w, owner)
    key = w.ticket()
    w.patched(key, milestoneId=source["id"])
    got = w.patch(key, who, milestoneId=None)
    wrote(got, lambda b: b["ticket"]["milestone"] is None)
    saved = read_ticket(w, key)
    assert (saved["milestone"] or {}).get("id") == (
        None if got.status_code == 200 else source["id"]
    )
    return got


def new_person(w: World, role: str = "member", *, restricted: bool = False) -> dict[str, Any]:
    user = w.made(
        users.create_user,
        json={
            "id": f"parity-{next(COUNTER)}",
            "displayName": "Original",
            "role": role,
            "restricted": restricted,
        },
    )["user"]
    assert user["role"] == role and user["restricted"] is restricted and not user["disabled"]
    return dict(user)


def read_person(w: World, ident: str) -> dict[str, Any]:
    listed = w.admin("GET", "/api/users")
    assert listed.status_code == 200
    return next(row for row in listed.json()["users"] if row["id"] == ident)


def _change_person(w: World, who: Principal, state: str | None, road: Road) -> Any:
    before = new_person(w)
    got = w.send(who, "PATCH", f"/api/users/{before['id']}", json={"displayName": "Updated"})
    wrote(got, lambda b: b["user"]["displayName"] == "Updated")
    expected = {**before, "displayName": "Updated"} if got.status_code == 200 else before
    assert read_person(w, before["id"]) == expected
    return got


def _restrict_or_convert(w: World, who: Principal, state: str | None, road: Road) -> Any:
    convert = road[1].endswith("/conversion")
    before = new_person(w, restricted=convert)
    url = road[1].format(user_id=before["id"])
    body = {"roles": []} if convert else {}
    preview = w.send(who if who.is_admin else WHO["admin"], "POST", f"{url}/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["kind"] == ("conversion" if convert else "marking")
    stands = w.admin("GET", "/api/access/state").json()
    has_roles = stands["position"] == "on"
    loses = has_roles and not convert  # only then is there something to write down
    assert preview.json()["principalId"] == before["id"]
    assert preview.json()["state"] == ("active" if has_roles else "unseeded")
    seq = stands["lastRestrictionSeq"]
    got = w.send(who, "POST", url, json={**body, "hash": preview.json()["hash"]})
    wrote(got, lambda b: b["principalId"] == before["id"] and bool(b["revisions"]) is loses)
    changed = got.status_code == 200
    access = w.admin("GET", "/api/access/state").json()
    assert access["lastRestrictionSeq"] == (got.json()["seq"] if changed else seq)
    if changed:
        assert access["lastRestrictionSeq"] > seq
    expected = not convert if changed else convert
    assert (before["id"] in access["restricted"]) is expected
    assert read_person(w, before["id"]) == {**before, "restricted": expected}
    return got


def _stop_deploy(w: World, who: Principal, state: str | None, road: Road) -> Any:
    """The operator is a principal in the in-memory world. No executor runs."""
    from crewhub_loops.contracts.deploys import FORCE_PHRASE
    from crewhub_loops.domain import deploy_head, deploys
    from crewhub_loops.timeutil import iso_after

    deploy_world(w)
    assert deploy_head.resolver(w.client.app.state.chl) is fake_head  # type: ignore[attr-defined]
    pressed = w.admin("POST", f"/api/projects/{DEPLOY_SLUG}/deploys", json=deploy_seen(w))
    assert pressed.status_code == 201, pressed.text
    before = pressed.json()["deploy"]
    assert before["state"] == "requested" and before["sha"] == DEPLOY_SHA
    base = f"/api/deploys/{before['id']}"
    url = road[1].format(ident=before["id"])
    force = url.endswith("/force-release")
    with pytest.MonkeyPatch.context() as clock:
        if force:
            claimed = w.send(
                WHO["operator"], "POST", f"{base}/claim", json={"revision": before["revision"]}
            )
            assert claimed.status_code == 200, claimed.text
            before = claimed.json()["deploy"]
            assert before["state"] == "running" and before["claimedBy"]["id"] == WHO["operator"].id
            body = {"revision": before["revision"], "confirm": FORCE_PHRASE}
            live = w.admin("POST", url, json=body)
            assert live.status_code == 409 and live.json()["error"]["code"] == "lease_alive"
            clock.setattr(deploys, "now_iso", lambda: iso_after(1800))
        else:
            body = {"revision": before["revision"]}
        got = w.send(who, "POST", url, json=body)
        outcome = "released" if force else "cancelled"
        wrote(got, lambda b: b["deploy"]["outcome"] == outcome)
        saved = w.admin("GET", base).json()["deploy"]
        if got.status_code == 200:
            assert saved == got.json()["deploy"] and saved["state"] == "cancelled"
            assert saved["revision"] == before["revision"] + 1 and saved["leaseExpiresAt"] is None
        else:
            assert saved == before
            cleanup = w.admin("POST", url, json=body)
            assert cleanup.status_code == 200 and cleanup.json()["deploy"]["outcome"] == outcome
    return got


def make_draft(w: World, who: Principal) -> tuple[Any, str]:
    """An unversioned test project with no release target. Each case uses a fresh Done
    ticket and removes any remaining draft to leave room for the next one."""
    slug = "drafts"
    base = f"/api/projects/{slug}"
    if slug not in w.seeded:
        project = w.admin(
            "POST",
            "/api/projects",
            json={"name": "Drafts", "key": "DRFT", "slug": slug, "leadId": PROJECT_LEAD},
        )
        assert project.status_code == 201, project.text
        enabled = w.admin(
            "PUT", f"{base}/features", json={"key": "releases", "value": True, "revision": 0}
        )
        assert enabled.status_code == 200, enabled.text
        w.seeded.add(slug)
    ticket = w.made(
        tickets.create_ticket, json={"project": slug, "title": "Ship", "status": "done"}
    )["ticket"]
    got = w.send(
        who,
        "POST",
        f"{base}/releases",
        json={"tickets": [{"id": ticket["id"], "version": ticket["version"]}]},
    )
    return got, ticket["key"]


def discard_draft(w: World, draft: dict[str, Any]) -> None:
    assert draft["state"] == "draft"
    dropped = w.admin("DELETE", f"/api/releases/{draft['id']}?revision={draft['revision']}")
    assert dropped.status_code == 204, dropped.text


def _create_or_withdraw_release(w: World, who: Principal, state: str | None, road: Road) -> Any:
    create = road[0] == "POST"
    made, key = make_draft(w, who if create else WHO["admin"])
    if create:
        wrote(made, lambda b: b["release"]["createdBy"]["id"] == who.id, 201)
        ticket = read_ticket(w, key)
        drafts = w.admin("GET", "/api/projects/drafts/releases?state=draft").json()["releases"]
        if made.status_code == 201:
            draft = made.json()["release"]
            assert [r["id"] for r in drafts] == [draft["id"]]
            assert ticket["archivedAt"] and ticket["release"]["id"] == draft["id"]
            discard_draft(w, draft)
        else:
            assert drafts == [] and ticket["archivedAt"] is None and ticket["release"] is None
        return made
    assert made.status_code == 201, made.text
    draft = made.json()["release"]
    url = f"/api/releases/{draft['id']}"
    asked = w.admin("POST", f"{url}/publish-request", json={"revision": draft["revision"]})
    assert asked.status_code == 200 and asked.json()["release"]["publishRequest"]
    before = asked.json()["release"]
    got = w.send(who, "DELETE", f"{url}/publish-request?revision={before['revision']}")
    wrote(got, lambda b: b["release"]["publishRequest"] is None)
    saved = w.admin("GET", url).json()["release"]
    if got.status_code == 200:
        assert saved == got.json()["release"] and saved["revision"] > before["revision"]
    else:
        assert saved == before
    discard_draft(w, saved)
    return got


def _delete_published(w: World, who: Principal, state: str | None, road: Road) -> Any:
    made, key = make_draft(w, WHO["admin"])
    assert made.status_code == 201, made.text
    before = made.json()["release"]
    url = f"/api/releases/{before['id']}"
    published = state != "untagged"
    if published:
        notes = w.admin(
            "PATCH", url, json={"revision": before["revision"], "bodyMarkdown": "Notes"}
        )
        assert notes.status_code == 200, notes.text
        sent = w.admin(
            "POST",
            f"{url}/publish",
            json={"revision": notes.json()["release"]["revision"], "force": True},
        )
        assert sent.status_code == 200, sent.text
        before = sent.json()["release"]
        assert before["state"] == "published" and before["githubTagUrl"] is None
    got = w.send(who, "DELETE", f"{url}?revision={before['revision']}")
    saved = w.admin("GET", url)
    if got.status_code < 300:
        assert got.status_code == 204
        ticket = read_ticket(w, key)
        if published:
            # Deleting a publication leaves a tombstone and preserves its members.
            after = saved.json()["release"]
            assert after["deletedAt"] and after["tickets"] == before["tickets"]
            assert ticket["archivedAt"] and ticket["release"]["id"] == before["id"]
        else:
            assert saved.status_code == 404 and saved.json()["error"]["code"] == "not_found"
            assert ticket["archivedAt"] is None and ticket["release"] is None
    else:
        assert saved.status_code == 200 and saved.json()["release"] == before
        if not published:
            discard_draft(w, before)
    return got


def _change_admin(w: World, who: Principal, state: str | None, road: Road, *, disable: bool) -> Any:
    before = new_person(w, role="admin" if disable else "member")
    fields = {"disabled": True} if disable else {"role": "admin"}
    got = w.send(who, "PATCH", f"/api/users/{before['id']}", json=fields)
    wrote(got, lambda b: b["user"] == {**before, **fields})
    expected = {**before, **fields} if got.status_code == 200 else before
    assert read_person(w, before["id"]) == expected
    return got


# An admin editing their own account has a separate rule. The redirect to the
# password-change form is a specific validation outcome, never a permission pin.
ADMIN_VARIANT = "settings.users_admin:promote-disable-password"
ACCOUNT_CASES = [
    (kind, who) for kind in PROBED for who, _ in requests_of("settings.users_admin", kind)
]


def test_admin_variant_covers_both_admins_and_each_other_caller() -> None:
    assert ADMIN_VARIANT in VARIANT_PROBES and ADMIN_VARIANT not in VARIANTS_LISTED
    expected = {(kind, WHO[kind]) for kind in ALL_KINDS if kind not in DOOR_KINDS}
    expected.add(("admin", ADMIN2))
    assert len(ACCOUNT_CASES) == len(expected) and set(ACCOUNT_CASES) == expected


@pytest.mark.parametrize(
    ("kind", "actor"),
    ACCOUNT_CASES,
    ids=["owner" if who == WHO["admin"] else kind for kind, who in ACCOUNT_CASES],
)
def test_account_patch_redirects_both_admins_and_refuses_other_callers(
    world: World, kind: str, actor: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service requests a digest before the transaction checks authorization.
    Return an inert marker there. The real hasher must never run for this test."""
    (road,) = variant_roads(ADMIN_VARIANT)
    if actor.is_admin:
        # Seed the second admin through the same fixture as the promotion tests.
        assert world.send(actor, "GET", "/api/users").status_code == 200
    ident = actor.id if actor.is_human else OWNER_ID
    url = f"/api/users/{ident}"
    state = world.client.app.state.chl  # type: ignore[attr-defined]
    service = state.services["auth"]
    sample = "synthetic form field"

    def inert_digest(value: str) -> str:
        assert actor.is_admin and value == sample
        return "unused test marker"

    def unexpected_hash(*args: object, **kwargs: object) -> None:
        pytest.fail("the form check reached the password hasher")

    def version() -> int:
        row = state.db.query_one("SELECT cred_version FROM users WHERE principal_id = ?", (ident,))
        assert row is not None
        return int(row["cred_version"])

    monkeypatch.setattr(service, "hash_password", inert_digest)
    monkeypatch.setattr(service, "_hash", unexpected_hash)
    before = read_person(world, ident)
    original_version = version()
    got = world.send(actor, "PATCH", url, json={"password": sample, "displayName": "Rejected"})
    assert sent_road(world.client.app, got) == road
    assert version() == original_version and read_person(world, ident) == before
    if not actor.is_admin:
        assert classify(got, "settings.users_admin", kind, road) == "refused"
        return
    assert got.status_code == 400
    error = got.json()["error"]
    assert error["code"] == "validation_error"
    assert error["message"] == "Change your own password through POST /api/auth/password"

    # The same admin can edit their own display name when the form omits that field.
    changed = world.send(actor, "PATCH", url, json={"displayName": "Renamed"})
    assert changed.status_code == 200
    assert read_person(world, ident) == {**before, "displayName": "Renamed"}
    restored = world.send(actor, "PATCH", url, json={"displayName": before["displayName"]})
    assert restored.status_code == 200 and read_person(world, ident) == before
    assert version() == original_version


@pytest.mark.parametrize("actor", [WHO["admin"], ADMIN2], ids=["owner", "admin"])
def test_own_password_redirect_at_the_update_rule(world: World, actor: Principal) -> None:
    """Only the boolean intent reaches the rule here. A validation response cannot
    count as a permission refusal or as evidence for the entire PATCH route."""
    from crewhub_loops.auth.store import UserRow
    from crewhub_loops.domain.user_access import authorize_update

    # As in the route tests, both actors exist as admins in the in-memory application.
    assert world.send(actor, "GET", "/api/users").status_code == 200
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    target = UserRow(actor.id, actor.display_name, "admin", None, "en", "light", False, 0)
    with pytest.raises(ApiError) as caught:
        authorize_update(db, actor.id, OWNER_ID, target, role=None, disabled=None, password=True)
    assert (caught.value.status, caught.value.code, caught.value.message) == (
        400,
        "validation_error",
        "Change your own password through POST /api/auth/password",
    )


class MemoryImage(io.BytesIO):
    """The multipart parser writes to this buffer. The image checks read it as a path."""

    def open(self, mode: str) -> io.BytesIO:
        assert mode == "rb"
        return io.BytesIO(self.getvalue())

    def read_bytes(self) -> bytes:
        return self.getvalue()


def _image_write(w: World, who: Principal, state: str | None, road: Road) -> Any:
    """Replace only the storage and decode worker. Both owner checks, the upload gate,
    multipart parser, PNG checks, database swap and attachment retirement run normally."""
    from types import SimpleNamespace

    from crewhub_loops.uploads import entity_images, intake, store

    service = w.client.app.state.chl.services["uploads"]  # type: ignore[attr-defined]
    source, result = png(3), png(128)
    files: dict[str, bytes] = {}
    buffers: list[MemoryImage] = []

    def open_tmp(root: Path) -> tuple[MemoryImage, MemoryImage]:
        assert root == service.root
        buffer = MemoryImage()
        buffers.append(buffer)
        return buffer, buffer

    def decode(path: MemoryImage, mime: str, *, thumb: MemoryImage, thumb_size: int) -> None:
        assert path.read_bytes() == source and mime == "image/png" and thumb_size == 128
        thumb.write(result)

    def commit(root: Path, tmp: MemoryImage, key: str) -> MemoryImage:
        assert root == service.root and key not in files
        files[key] = tmp.read_bytes()
        tmp.close()
        return tmp

    # Closing the writer leaves the in-memory file available until commit or discard.
    file_ops = SimpleNamespace(
        write=MemoryImage.write, fsync=lambda fd: None, close=lambda fd: None
    )
    base = f"/api/projects/{PROJECT}"
    url = f"{base}/image"
    upload = {"file": ("sample.png", source, "image/png")}
    with pytest.MonkeyPatch.context() as mp:
        for module in (intake, entity_images):
            mp.setattr(module, "os", file_ops)
        mp.setattr(store, "open_tmp", open_tmp)
        mp.setattr(store, "discard", MemoryImage.close)
        mp.setattr(store, "commit", commit)
        mp.setattr(store, "remove", lambda root, key: files.pop(key))
        mp.setattr(service.worker, "decode", decode)
        initial = w.admin("PUT", url, files=upload)
        assert initial.status_code == 200, initial.text
        before = entity_images.current(service, "project", PROJECT)
        assert before and files == {before.storage_key: result}
        created = len(buffers)
        got = (
            w.send(who, "PUT", url, files=upload)
            if road[0] == "PUT"
            else w.send(who, "DELETE", url)
        )
        saved = entity_images.current(service, "project", PROJECT)
        image = w.admin("GET", base).json()["project"]["imageUrl"]
        if got.status_code >= 300:
            assert len(buffers) == created and saved == before
            assert image == initial.json()["imageUrl"] and files == {before.storage_key: result}
        elif road[0] == "PUT":
            assert got.status_code == 200 and saved and saved.id != before.id
            assert image == got.json()["imageUrl"] == f"{url}?v={saved.id}"
            assert saved.uploader_id == who.id and files == {saved.storage_key: result}
        else:
            assert got.status_code == 204 and saved is None and image is None and not files
        if got.status_code < 300:
            assert service.get(before.id, images=True) is None
        if saved:
            assert w.admin("DELETE", url).status_code == 204
        assert not files and all(buffer.closed for buffer in buffers)
    return got


# Independent of the core ceiling. Each pair is (Hello write, core write).
HELLO_OUTCOMES = {
    "member": (True, True),
    "admin": (True, True),
    "agent": (False, True),
    "designated_lead": (False, True),
    "operator": (False, True),
    "router": (False, True),
    "admin_key": (False, False),
    "service": (False, False),
}


def test_only_the_hello_entry_point_requires_a_person(world: World) -> None:
    assert set(HELLO_OUTCOMES) == set(ALL_KINDS) - set(DOOR_KINDS)
    assert {k for a, k in ROW_CELLS if a == "plugin.hello.say_hello"} == set(HELLO_OUTCOMES)
    (hello,) = declared_roads("plugin.hello.say_hello")
    assert hello == ("POST", "/api/plugins/hello/tickets/{ref}/say-hello")
    assert cat.actions_for(*hello, plugin_route=True) == ("plugin.hello.say_hello",)
    sibling = ("PUT", "/api/plugins/hello/projects/{slug}/greeting")
    assert cat.actions_for(*sibling, plugin_route=True) == ()
    assert cat.actions_for(*sibling) is None
    (core,) = declared_roads("comment.create")
    app = world.client.app
    registry = app.state.chl.services[HOOKS_SERVICE_KEY].registry  # type: ignore[attr-defined]
    declared = registry.describe_installed()["capabilities"]
    assert {"feature": "hello", "commands": ["comment.create"], "host_tasks": []} in declared
    routes = {
        (method, route.path): route
        for route in iter_api_routes(app)
        for method in route.methods or ()
    }
    assert cat.is_plugin_route(app, routes[hello]) and not cat.is_plugin_route(app, routes[core])
    assert _depends_on(routes[hello].dependant, deps.require_human)
    assert not _depends_on(routes[core].dependant, deps.require_human)


def test_hello_still_needs_its_project_switch_even_when_commenting_is_allowed(world: World) -> None:
    key = world.ticket()
    switch = f"/api/projects/{PROJECT}/plugins/hello"
    rows = world.admin("GET", f"/api/plugins?project={PROJECT}").json()["plugins"]
    plugin = next(p for p in rows if p["id"] == "hello")
    enabled = world.admin("PUT", switch, json={"enabled": True, "revision": plugin["revision"]})
    assert enabled.status_code == 200 and enabled.json()["enabled"]
    back = world.admin(
        "PUT", switch, json={"enabled": False, "revision": enabled.json()["revision"]}
    )
    assert back.status_code == 200 and not back.json()["enabled"]
    try:
        got = world.send(WHO["member"], "POST", f"/api/plugins/hello/tickets/{key}/say-hello")
        assert got.status_code == 409 and got.json()["error"]["code"] == "plugin_off"
        assert not world.admin("GET", f"/api/tickets/{key}/comments").json()["comments"]
        assert comment_by(world, WHO["member"], key)
    finally:
        if plugin["enabled"]:
            restored = world.admin(
                "PUT", switch, json={"enabled": True, "revision": back.json()["revision"]}
            )
            assert restored.status_code == 200 and restored.json()["enabled"]


@pytest.mark.parametrize("kind", HELLO_OUTCOMES)
def test_hello_checks_people_separately_from_comment_creation(world: World, kind: str) -> None:
    """Compare the same caller on the same ticket through both entry points."""
    hello_allowed, core_allowed = HELLO_OUTCOMES[kind]
    assert letter("plugin.hello.say_hello", kind) == ("Y" if hello_allowed else "-")
    assert letter("comment.create", kind) == ("Y" if core_allowed else "-")
    (road,) = declared_roads("plugin.hello.say_hello")
    (core,) = declared_roads("comment.create")
    with hello_enabled(world):
        for who, _ in requests_of("comment.create", kind):
            key = world.ticket()
            got = world.send(who, "POST", f"/api/plugins/hello/tickets/{key}/say-hello")
            assert sent_road(world.client.app, got) == road
            comments = world.admin("GET", f"/api/tickets/{key}/comments").json()["comments"]
            if hello_allowed:
                assert got.status_code == 201 and len(comments) == 1
                comment = comments[0]
                assert (
                    comment["id"] == got.json()["commentId"] and comment["author"]["id"] == who.id
                )
                assert comment["bodyMarkdown"] == "Hello from the hello plugin: Hello, world"
            elif not core_allowed:
                assert not comments and classify(got, "comment.create", kind, road) == "refused"
                assert classify(got, "plugin.hello.say_hello", kind, road) == "refused"
            else:
                assert not comments and got.status_code == 403
                error = got.json()["error"]
                assert error["code"] == "forbidden" and error["message"] == "Humans only"

            url = f"/api/tickets/{key}/comments"
            direct = world.send(who, "POST", url, json={"bodyMarkdown": "Direct comment"})
            assert sent_road(world.client.app, direct) == core
            saved = world.admin("GET", url).json()["comments"]
            if core_allowed:
                assert direct.status_code == 201
                expected = {c["id"]: c["bodyMarkdown"] for c in comments}
                ident = direct.json()["comment"]["id"]
                assert ident not in expected
                expected[ident] = "Direct comment"
                assert {c["id"]: c["bodyMarkdown"] for c in saved} == expected
                assert all(c["author"]["id"] == who.id for c in saved)
            else:
                assert not saved and classify(direct, "comment.create", kind, core) == "refused"


def assert_ready(ticket: dict[str, Any], marked: bool) -> None:
    assert ticket["status"] == "in_progress" and ticket["readyForDeploy"] is marked
    assert {label["id"] for label in ticket["labels"]} == (
        {"lb_awaiting_deploy"} if marked else set()
    )


def _edit_ready_labels(
    w: World, who: Principal, state: str | None, road: Road, *, adding: bool = True
) -> Any:
    key = w.ticket(status="in_progress")
    if not adding:
        marked = w.admin(
            "POST",
            f"/api/tickets/{key}/ready-for-deploy",
            json={"version": w.version(key), "ready": True},
        )
        assert marked.status_code == 200, marked.text
        w.changed(key)
    before = read_ticket(w, key)
    assert_ready(before, not adding)
    got = w.patch(key, who, labels=["lb_awaiting_deploy"] if adding else [])
    saved = read_ticket(w, key)
    if got.status_code < 300:
        assert got.status_code == 200 and saved["version"] == before["version"] + 1
        assert_ready(got.json()["ticket"], adding)
        assert_ready(saved, adding)
    else:
        assert_ready(saved, not adding)
        assert saved["version"] == before["version"]
    return got


def _create_ready_ticket(w: World, who: Principal, state: str | None, road: Road) -> Any:
    title = f"Prepared for deployment {next(COUNTER)}"
    got = w.send(
        who,
        "POST",
        "/api/tickets",
        json={
            "project": PROJECT,
            "title": title,
            "status": "in_progress",
            "labels": ["lb_awaiting_deploy"],
        },
    )
    db = w.client.app.state.chl.db  # type: ignore[attr-defined]
    rows = db.query("SELECT id FROM tickets WHERE title = ?", (title,))
    if got.status_code < 300:
        assert got.status_code == 201 and len(rows) == 1
        assert got.json()["ticket"]["id"] == rows[0]["id"]
        assert_ready(got.json()["ticket"], True)
        assert_ready(read_ticket(w, rows[0]["id"]), True)
    else:
        assert not rows
    return got


def _roles_off(w: World, who: Principal, state: str | None, road: Road) -> Any:
    got = w.send(who, *road)
    wrote(got, lambda b: b == {"position": "off"})
    return got


def _roles_on(w: World, who: Principal, state: str | None, road: Road) -> Any:
    """To Log, with nothing left in the list of what only people can say."""
    with first_version(w), mock.patch.object(roles_open, "OPEN", ()):
        db = w.client.app.state.chl.db
        with db.write() as conn:  # every other project has one too
            conn.execute(
                "INSERT INTO project_access_revisions SELECT id,1,'parity','seed',?,'t','' FROM"
                " projects WHERE slug<>?",
                (OWNER_ID, PROJECT),
            )
        now = w.admin("GET", "/api/access/state?missing=true").json()
        assert now["position"] == "off" and not [m for m in now["missing"] if m["holds"] == "log"]
        got = w.send(who, *road, json={"to": "log", "revision": now["revision"]})
        wrote(got, lambda b: b == {"position": "log", "revision": now["revision"] + 1})
        after = w.admin("GET", "/api/access/state").json()["position"]
        assert after == ("log" if got.status_code == 200 else "off")
        with db.write() as conn:
            conn.execute("DELETE FROM global_features WHERE key='roles_enforced'")
    return got


VARIANT_PROBES: dict[str, VariantProbe] = {
    "automation.propose:scheduled-task-road": _scheduled_proposal,
    "card.answer:send-road": _send_answers,
    "deploy.manage:cancel-and-force-release": _stop_deploy,
    "milestone.admin:archive-move-restore-create": _milestone_variant,
    "milestone.handoff:handoff-and-withdraw": _withdraw_handoff,
    "milestone.members:held-creation-detach": _milestone_member,
    "milestone.members:transfer-source-check": _transfer,
    "project.manage_access:contents-road": _role_contents,
    "project.first_roles:all-at-once-road": _fill_first_roles,
    "plugin.secrets:delete-road": _remove_plugin_value,
    "plugin.settings:discard-publish-back-roads": _plugin_settings_post,
    "plugin.switch:review-road": _revoke_plugin_access,
    "project.create_archive:archive-and-restore": _archive_or_restore,
    "project.create_setup:start-from-repo": _project_from_repo,
    "project.feature_switch:plugin-system": _plugin_feature,
    "project.image:upload-road": _image_write,
    "project.labels:create-and-delete": _label_variant,
    "project.labels:global-labels": _label_variant,
    "project.lead:create-road": _project_with_lead,
    "project.links:change-and-delete-roads": _change_project_link,
    "project.repo_admin:unretire-and-release-target": _restore_or_target,
    "comment.create:threads-roads": _write_in_threads,
    "comment.create:close-thread-roads": _close_thread,
    "project.reports:comment-road": _report_comment,
    "project.reports_bulk:undo-road": _undo_reports,
    "project.reports_change:delete-archive-restore-comment-roads": _change_report,
    "comment.erase_text:question-and-report-roads": _erase_text,
    "comment.erase_text:threads-roads": _erase_in_threads,
    "project.repos:create-road": _create_repo,
    "release.delete:published": _delete_published,
    "release.draft:create-and-withdraw-roads": _create_or_withdraw_release,
    "settings.global_feature:roles-off-road": _roles_off,
    "settings.global_feature:roles-on-road": _roles_on,
    "settings.users:change-road": _change_person,
    "settings.users:restriction-roads": _restrict_or_convert,
    ADMIN_VARIANT: functools.partial(_change_admin, disable=False),
    "ticket.archive:archive-done-road": _archive_done,
    "ticket.link:links-and-blockers-roads": _ticket_link,
    "ticket.create:fields-assignee-wait-links": _create_with_fields,
    "ticket.set_wait:creation-person-wait": _initial_person_wait,
    "ticket.mark_ready:creation-label": _create_ready_ticket,
    "ticket.mark_ready:generic-patch-label": _edit_ready_labels,
    "ticket.milestone:transfer-and-clear": _transfer,
    "ticket.set_fields:plugin-word-road": _plugin_word,
    "ticket.set_wait:move-road": _wait_move,
    "ticket.set_wait:replace-person-wait": _change_person_wait,
    "ticket.subtask:patch-assignee-road": _assign_subtask,
}


# These fields follow the ceiling of the form that carries them, not the ceiling of the
# dedicated action: whoever may create or edit the ticket may set them there.
FORM_CEILING = {
    "ticket.mark_ready:creation-label": "ticket.create",
    "ticket.mark_ready:generic-patch-label": "ticket.set_fields",
    "ticket.set_wait:creation-person-wait": "ticket.create",
}


def variant_roads(name: str) -> set[Road]:
    action = name.split(":")[0]
    # Exercise the actual form, separate from the dedicated request.
    if name in ("ticket.mark_ready:creation-label", "ticket.set_wait:creation-person-wait"):
        return set(declared_roads("ticket.create"))
    if name == "ticket.mark_ready:generic-patch-label":
        return set(declared_roads("ticket.set_fields"))
    if name in IN_ROAD_VARIANTS:
        return set(declared_roads(action))
    return {r for r, group in ROAD_COVERAGE[action].items() if group == name}


VariantCase = tuple[str, Road, str]
LATER_CELLS = sorted(
    (name, road, kind)
    for name in VARIANT_PROBES
    if name != FIRST_FILLING
    for road in variant_roads(name)
    for kind in PROBED
)
VARIANT_CELLS = sorted([*FILLING_CELLS, *LATER_CELLS])


@pytest.mark.parametrize(
    ("name", "road", "kind"),
    LATER_CELLS,
    ids=[f"{name}-{road[0]}-{road[1]}-{kind}" for name, road, kind in LATER_CELLS],
)
def test_a_variant_against_its_guard(world: World, name: str, road: Road, kind: str) -> None:
    check_variant(world, name, road, kind, VARIANT_PROBES[name])


# Extra branches share one road with their main probe. Keep the required branches
# independent of the functions and parameters that exercise them.
REQUIRED_EXTRA = {
    (ADMIN_VARIANT, "disable-admin"),
    ("ticket.mark_ready:generic-patch-label", "remove-ready"),
    ("ticket.set_wait:replace-person-wait", "clear-wait"),
    ("ticket.milestone:transfer-and-clear", "clear-milestone"),
    ("ticket.milestone:transfer-and-clear", "patch-without-target"),
    ("milestone.members:transfer-source-check", "attach-without-target"),
}
EXTRA_PROBES: dict[tuple[str, str], VariantProbe] = {
    (ADMIN_VARIANT, "disable-admin"): functools.partial(_change_admin, disable=True),
    ("ticket.mark_ready:generic-patch-label", "remove-ready"): functools.partial(
        _edit_ready_labels, adding=False
    ),
    ("ticket.set_wait:replace-person-wait", "clear-wait"): functools.partial(
        _change_person_wait, clear=True
    ),
    ("ticket.milestone:transfer-and-clear", "clear-milestone"): _clear_milestone,
    ("ticket.milestone:transfer-and-clear", "patch-without-target"): functools.partial(
        _transfer, missing="target"
    ),
    ("milestone.members:transfer-source-check", "attach-without-target"): functools.partial(
        _transfer, missing="target"
    ),
}
ExtraCase = tuple[str, str, str]
EXTRA_CELLS = sorted((name, branch, kind) for name, branch in EXTRA_PROBES for kind in PROBED)


@pytest.mark.parametrize(
    ("name", "branch", "kind"),
    EXTRA_CELLS,
    ids=[f"{branch}-{kind}" for _, branch, kind in EXTRA_CELLS],
)
def test_a_second_branch_on_the_same_road(world: World, name: str, branch: str, kind: str) -> None:
    assert name in VARIANT_PROBES
    (road,) = variant_roads(name)
    check_variant(world, name, road, kind, EXTRA_PROBES[name, branch])


def check_variant(world: World, name: str, road: Road, kind: str, run: VariantProbe) -> None:
    assert world.mode == "log"
    action = name.split(":")[0]
    ceiling = FORM_CEILING.get(name, action)
    seen = []
    for who, state in requests_of(action, kind):
        response = run(world, who, state, road)
        assert sent_road(world.client.app, response) == road
        seen.append(classify(response, ceiling, kind, road, variant=name))
    expected = letter(ceiling, kind)
    assert observed_letter(seen[:-1] or seen, seen[-1], META[ceiling]) == expected, seen


def variants_complete(pending: set[str], cells: list[VariantCase], extras: list[ExtraCase]) -> bool:
    """Derive coverage independently of the parameter list. A variant on several roads
    needs each road. A field needs its form's road for every caller."""
    done = set(VARIANT_PROBES)
    if pending & done or pending | done != REQUIRED_VARIANTS:
        return False
    expected = {
        (name, road, kind)
        for roads in ROAD_COVERAGE.values()
        for road, name in roads.items()
        if name in done
        for kind in ALL_KINDS
        if kind not in DOOR_KINDS
    }
    forms = {
        "ticket.mark_ready:creation-label": (("POST", "/api/tickets"),),
        "ticket.set_wait:creation-person-wait": (("POST", "/api/tickets"),),
        "ticket.mark_ready:generic-patch-label": (("PATCH", "/api/tickets/{ref}"),),
    }
    for name in IN_ROAD_VARIANTS & done:
        action = name.split(":")[0]
        for road in forms.get(name, declared_roads(action)):
            expected.update((name, road, k) for k in ALL_KINDS if k not in DOOR_KINDS)
    required = {
        (name, branch, kind)
        for name, branch in REQUIRED_EXTRA
        if name in done
        for kind in ALL_KINDS
        if kind not in DOOR_KINDS
    }
    return (
        len(cells) == len(expected)
        and set(cells) == expected
        and len(extras) == len(required)
        and set(extras) == required
    )


def test_a_partial_probe_cannot_clear_a_variant() -> None:
    pending = set(VARIANTS_LISTED)
    assert not variants_complete(pending, VARIANT_CELLS[1:], EXTRA_CELLS)
    # A dedicated Ready request cannot stand in for the label field on either form.
    for field in ("ticket.mark_ready:creation-label", "ticket.mark_ready:generic-patch-label"):
        (dedicated,) = declared_roads("ticket.mark_ready")
        wrong = [(name, dedicated if name == field else road, k) for name, road, k in VARIANT_CELLS]
        assert not variants_complete(pending, wrong, EXTRA_CELLS)
    assert not variants_complete(pending, VARIANT_CELLS, EXTRA_CELLS[1:])
    for name, branch in REQUIRED_EXTRA:
        without_branch = [case for case in EXTRA_CELLS if case[:2] != (name, branch)]
        assert not variants_complete(pending, VARIANT_CELLS, without_branch)
    assert not variants_complete(pending | set(VARIANT_PROBES), VARIANT_CELLS, EXTRA_CELLS)
    assert not variants_complete(
        pending, [case for case in VARIANT_CELLS if case[1][0] != "DELETE"], EXTRA_CELLS
    )


def test_every_road_of_a_probed_action_is_sent_by_its_probe_or_covered() -> None:
    """A cell counts as verified through ONE road of its action; every other road of that action (its mounted plugin
    write roads included) is in `ROAD_COVERAGE`, under a variant of that action or swept, so a road no probe sends is
    never silent. A swept road serves its own action alone, and every caller kind of a swept action is probed, at
    least one of them refused: a sweep with no refused row would send nothing and still count."""
    assert set(ROAD_COVERAGE) <= set(
        PROBES
    )  # an unprobed action keeps all its cells listed already
    for action_id in PROBES:
        # a probe sends ONE request and the row checks that one response, so it declares exactly one road: a second
        # declared road would count as sent without any request reaching it (a multi-road probe needs a per-road record)
        assert len(declared_roads(action_id)) == 1, (
            f"{action_id}: declares {len(declared_roads(action_id))} roads; a probe declares exactly one"
        )
        declared, covered = set(declared_roads(action_id)), ROAD_COVERAGE.get(action_id, {})
        assert not declared & set(covered), action_id  # sent and covered at once
        roads = set(cat.roads_of(action_id)) | plugin_roads(action_id)
        swept = set(
            swept_roads(action_id)
        )  # for a swept action this checks only stale variant names
        assert roads == declared | set(covered) | swept, (
            action_id,
            sorted(roads - declared - set(covered) - swept),
            sorted(set(covered) - roads),
        )
        for road, how in covered.items():
            assert how.startswith(f"{action_id}:"), (action_id, road, how)
        if swept_roads(action_id):  # a sweep proves refusals only: the action's rows are all Y or -
            rows = {k: letter(a, k) for a, k in ROW_CELLS if a == action_id}
            assert set(rows.values()) <= set("Y-"), action_id
            assert set(PROBED) <= set(rows) and "-" in rows.values(), (action_id, sorted(rows))
            for road in swept_roads(action_id):
                assert cat.ROADS.get(road) == (action_id,), (action_id, road, cat.ROADS.get(road))
    assert set(SWEPT_BY) <= set(PROBES) and all(swept_roads(a) for a in SWEPT_BY), sorted(SWEPT_BY)


def plugin_roads(action_id: str) -> set[tuple[str, str]]:
    """The mounted plugin write roads that perform the action (`PLUGIN_WRITE_ACTIONS`)."""
    return {road for road, actions in PLUGIN_WRITE_ACTIONS.items() if action_id in actions}


def test_every_swept_road_is_guarded_by_its_dependency(world: World) -> None:
    """The sweep's premise, read from the built app: each swept road's route depends on the action's refusing
    dependency (`SWEPT_BY`). A guard in the handler or the domain would answer a dummy path differently from a real
    one, so its roads stay named variants."""
    routes = {
        (method, route.path): route
        for route in iter_api_routes(world.client.app)
        for method in route.methods or ()
    }
    for action_id, guard in SWEPT_BY.items():
        for road in swept_roads(action_id):
            assert road in routes, (action_id, road)
            assert _depends_on(routes[road].dependant, guard), (action_id, road, guard.__name__)


def test_the_cells_allowed_on_one_road_are_exactly_the_marked_ones() -> None:
    """An allowed cell of an action whose other roads are swept is shown on one road only: the module marks it."""
    derived = {(a, k) for a, k in ROW_CELLS if swept_roads(a) and letter(a, k) == "Y"}
    assert verification.ALLOW_ONE_ROAD == derived


def test_every_refusal_pin_is_a_refusal_the_rows_check() -> None:
    """A pin is read only where a row expects a refusal: a cell pin on a cell whose unfavourable request is refused
    (`C`, `O` or `-`), a road pin on a probed road of such a cell or on a swept road of a `-` cell. A pin for a
    request no row sends (another kind, an open variant, a `Y` cell) would pin nothing, and so would a cell pin
    whose every probed or swept road has its own road pin: each pin line is the one
    compared for some request. A validation error is never a guard's refusal: an empty or wrong body must not pass
    as one."""
    rows = set(ROW_CELLS)
    alternates: dict[tuple[str, str], set[Road]] = {}
    for name, route, kind in VARIANT_CELLS:
        alternates.setdefault((name.split(":")[0], kind), set()).add(route)
    for (name, k, road), (status_code, _) in REFUSALS.items():
        a = name.split(":")[0]
        if name != a:
            assert name in IN_ROAD_VARIANTS and (name, road, k) in VARIANT_CELLS
        refused = (a, k) in rows and letter(a, k) in "CO-"
        assert refused, (a, k, road)
        reached = set(declared_roads(a)) | (set(swept_roads(a)) if letter(a, k) == "-" else set())
        reached.update(alternates.get((a, k), set()))
        if road is not None:
            assert road in reached, (a, k, road)
        else:  # the cell pin applies on the roads without a pin of their own: at least one
            assert any((a, k, r) not in REFUSALS for r in reached), (a, k, "shadowed on every road")
        assert not status_code.startswith("422") and status_code != "400 validation_error", (
            a,
            k,
            road,
        )


def test_every_required_variant_is_fully_probed_or_listed_with_a_reason() -> None:
    assert variants_complete(set(VARIANTS_LISTED), VARIANT_CELLS, EXTRA_CELLS)
    for name, why in VARIANTS_LISTED.items():
        assert name.split(":")[0] in {a.id for a in cat.ACTIONS} or name.startswith("milestone."), (
            name
        )
        assert why, name


# -- what is NOT probed: asserted, so a new row or kind never joins it silently ---------------------
# Each unverified cell has a status (`auth/permission_verification.py`): planned_no_route, credential_door,
# smoke_only or unprobed. A status is a claim the tests below prove; it is never a quiet way to empty the list.
ALL_KINDS = cat.kinds()
MODULE_FILE = Path(verification.__file__)
DOOR_KINDS = ("reader", "builder", "intake_person")


def probed_cells() -> set[tuple[str, str]]:
    return set(ROW_CELLS)


def why_unprobed(action_id: str, kind: str) -> str:
    """The reason KEY (`verification.REASONS`) of a cell the probes do not verify."""
    if (action_id, kind) in SKIPPED:
        return SKIPPED[(action_id, kind)]
    if (action_id, kind) in set(CENTRAL_CELLS):
        return "smoke"
    if action_id in MUST_COVER_LISTED:
        return MUST_COVER_LISTED[action_id]
    if action_id not in PROBES:
        return "no_probe"
    return "no_probe"  # this kind is not sent on this row (a credential another test covers, or no road)


def status_and_reason(action_id: str, kind: str) -> tuple[str, str]:
    # planned comes before the door kinds: a reader or builder cell of a planned action is still
    # planned_no_route, so the planned count stays the same when a door kind changes
    if cat.action(action_id).status == "planned":
        assert not any(action_id in acts for acts in cat.ROADS.values()), action_id  # no road yet
        return "planned_no_route", "planned"
    if cat.action(action_id).status == "by_roles":
        return "by_roles", "roles"
    if kind in DOOR_KINDS:
        # CL-853 S3: a restricted person is no credential but a standing; the same door proof
        return "credential_door", "restricted" if kind == "intake_person" else "door"
    reason = why_unprobed(action_id, kind)
    return ("smoke_only" if reason == "smoke" else "unprobed"), reason


def unprobed_cells() -> list[str]:
    done = probed_cells()
    return sorted(
        f"{a.id} {kind}" for a in cat.ACTIONS for kind in ALL_KINDS if (a.id, kind) not in done
    )


def render_block() -> str:
    rows = "".join(
        f'    ("{a}", "{k}", "{s}", "{r}"),\n'
        for a, k in (c.split() for c in unprobed_cells())
        for s, r in [status_and_reason(a, k)]
    )
    return f"UNVERIFIED: tuple[tuple[str, str, str, str], ...] = (\n{rows})\n"


def written_block() -> str:
    text = MODULE_FILE.read_text()
    return text.split("# BEGIN GENERATED\n")[1].split("# END GENERATED\n")[0]


PERMITTED_STATUSES = frozenset(
    {"planned_no_route", "credential_door", "by_roles", "smoke_only", "unprobed"}
)
# The coordinator's word (CL-856): exactly these, only Intake's. A new one here needs a new word.
BY_ROLES = frozenset(
    {
        "intake.submit",
        "intake.reply",
        "intake.note",
        "intake.reclassify",
        "intake.sensitive_review",
        "intake.admit",
        "intake.decline",
        "intake.policy_publish",
        "intake.requester_view",
        # CL-857, the coordinator's word: the project's lead, for its two routes
        "intake.lead_delivery",
        "intake.classify",
        "intake.ask",
        "intake.escalate",
        "intake.erase",
    }
)


def test_only_these_actions_are_decided_by_the_project_roles_alone() -> None:
    assert {a.id for a in cat.actions(status="by_roles")} == BY_ROLES
    assert {a.status for a in cat.ACTIONS} == {"existing", "planned", "by_roles"}


def derived_rows() -> tuple[tuple[str, str, str, str], ...]:
    return tuple((a, k, *status_and_reason(a, k)) for a, k in (c.split() for c in unprobed_cells()))


def test_the_unverified_cells_are_exactly_the_listed_ones(world: World) -> None:
    """Every (action, caller kind) cell is probed or listed in `auth/permission_verification.py` WITH a status and a
    reason, at the boundary mode `log` (the agent-open rows are probed in all three modes above). A new row, a new
    kind, a lost probe or a changed status fails here until the module says so (`--write`). The imported tuple is
    compared directly (not only its generated text), every status is justified by its own proof, and the four
    permitted statuses are pinned here, so a status may run empty (the last open cell verified) but never be added."""
    assert written_block() == render_block()
    assert verification.UNVERIFIED == derived_rows()
    assert set(verification.STATUSES) == PERMITTED_STATUSES
    assert {s for _, _, s, _ in verification.UNVERIFIED} <= PERMITTED_STATUSES
    for _, _, _, reason in verification.UNVERIFIED:
        assert reason in verification.REASONS, reason
    app = world.client.app
    assert not unjustified_rows(verification.UNVERIFIED, performed_actions(app), door_leaks(app))
    for a, k, status, _ in verification.UNVERIFIED:
        assert verification.status_of(a, k) == status


# -- credential_door: the rule behind the status, proved ----------------------------------------------------
# `reader` (an external reader or viewer key) and `builder` (the shared read-only key) are refused by the
# authentication door (`current_principal` calls `check_viewer_read` / `check_builder_read`, auth/deps.py) before any
# route runs, whatever the route is: the door looks up (method, route template) in an exact table and refuses what is
# not in it. The only route-specific exceptions are listed here: a table that holds a write is named and has no
# catalogue action (`builder_run`: two scheduled-run routes, `system_role`), so no catalogue cell hangs on them.
class _Route:
    def __init__(self, path: str) -> None:
        self.path = path


class _Request:
    def __init__(self, method: str, template: str) -> None:
        self.method = method
        self.scope = {"route": _Route(template)}


def _refused(call: Any, *args: Any, **kwargs: Any) -> bool:
    try:
        call(*args, **kwargs)
    except ApiError as err:
        return err.status == 403 and err.code == "forbidden"
    return False


def _door_tables_are_reads_and_the_exceptions_have_no_action() -> None:
    from crewhub_loops.auth import builder

    for table in (builder.builder_read_routes(), builder.reader_read_routes()):
        assert {method for method, _ in table} == {"GET"}
    assert {method for method, _ in builder.viewer_read_routes()} == {"GET"}
    for method, template in builder.builder_run_routes():  # the builder's ONE write exception
        assert cat.actions_for(method, template) == (), (
            method,
            template,
        )  # out of scope: no cell hangs on it
    for method, template in builder.builder_run_routes():
        assert (method, template) not in cat.ROADS


def test_the_reader_door_refuses_every_catalogue_road() -> None:
    from crewhub_loops.auth import builder

    assert all(a.ceilings["reader"] == "-" for a in cat.ACTIONS)  # every letter of the kind is `-`
    _door_tables_are_reads_and_the_exceptions_have_no_action()
    for method, template in cat.ROADS:
        request = _Request(method, template)
        assert _refused(builder.check_viewer_read, request), (method, template)
        assert _refused(builder.check_builder_read, request, "r", reader=True), (method, template)


def test_the_builder_door_refuses_every_catalogue_road() -> None:
    from crewhub_loops.auth import builder

    assert all(a.ceilings["builder"] == "-" for a in cat.ACTIONS)
    for method, template in cat.ROADS:
        assert _refused(builder.check_builder_read, _Request(method, template), "b"), (
            method,
            template,
        )


# -- the built app: the routes the statuses are proved against (never a fixed list) --------------------------
VIEWER = Principal(
    id="viewer-x", kind="agent", display_name="v", via="key", agent_role="lead", viewer=True
)
# CL-853 S3: a restricted person, as `resolve_principal` builds one from a session (a member's row
# whose newest restriction event is `set`)
RESTRICTED = Principal(
    id="intake-x", kind="user", display_name="i", via="session", role="member", restricted=True
)
# The ONLY requests a restricted person may make, written out here on their own (never read from
# `restricted_routes()`): a route added to the allowlist by accident changes the code, not this pin.
RESTRICTED_ALLOWED = frozenset(
    {
        ("GET", "/api/health"),
        ("GET", "/api/auth/me"),
        ("POST", "/api/auth/logout"),
        # Intake (CL-856, the coordinator's word): their own requests only, one answer for the rest
        ("GET", "/api/intake"),
        ("POST", "/api/intake/{project_id}/files"),
        ("GET", "/api/intake/{project_id}/requests/{request_id}/files/{attachment_id}"),
        ("GET", "/api/intake/{project_id}/requests"),
        ("POST", "/api/intake/{project_id}/requests"),
        ("POST", "/api/intake/{project_id}/requests/{request_id}/reply"),
        ("POST", "/api/intake/{project_id}/requests/{request_id}/withdraw"),
    }
)


def boundary_scope(app: Any, method: str, template: str) -> dict[str, Any]:
    """A request for the route, every path parameter filled with one plain value, as the boundary
    (`AuthGuard`) sees it."""
    path = re.sub(r"\{[^}]*\}", "v1", template)
    return {
        "type": "http",
        "method": method,
        "path": path,
        "root_path": "",
        "app": app,
        "headers": [],
    }


def expected_boundary_status(method: str, template: str) -> int:
    """What the boundary must answer a restricted person, written out here: 0 (let through) for the
    pinned pairs only, 404 for a route that names an object in its path, 403 for every other."""
    if (method, template) in RESTRICTED_ALLOWED:
        return 0
    return 404 if "{" in template else 403


def boundary_walk(app: Any) -> dict[tuple[str, str], int]:
    """EVERY mounted (method, template) pair of the built app, the plugins' included, through the real
    `restricted_refusal` (what `AuthGuard` calls for a restricted principal): 0 when it lets the request
    through, else the refusal's status. Nothing is skipped or assumed. Cached per app (`_WALKS`)."""
    key = id(app)
    if key not in _WALKS:
        _WALKS[key] = {
            (method, route.path): (
                0
                if (refusal := security.restricted_refusal(boundary_scope(app, method, route.path)))
                is None
                else refusal.status
            )
            for route in iter_api_routes(app)
            for method in sorted(route.methods or ())
        }
    return _WALKS[key]


_WALKS: dict[int, dict[tuple[str, str], int]] = {}


DOOR_PRINCIPALS: dict[str, tuple[Principal, ...]] = {
    "reader": (WHO["reader"], VIEWER),
    "builder": (WHO["builder"],),
    "intake_person": (RESTRICTED,),
}


@functools.cache
def app_roads(app: Any) -> tuple[tuple[str, Any, tuple[str, ...]], ...]:
    """Every write route of the BUILT app (`create_app`, the plugin routes the loader mounted included) that performs
    a catalogue action, with its actions. A write route that nobody classified fails here."""
    roads = []
    for route in iter_api_routes(app):
        plugin = cat.is_plugin_route(app, route)
        for method in sorted(route.methods or ()):
            if method not in cat.WRITE_METHODS:
                continue
            actions = cat.actions_for(method, route.path, plugin_route=plugin)
            assert actions is not None, ("unclassified", method, route.path)
            if plugin and not actions:
                actions = PLUGIN_WRITE_ACTIONS.get((method, route.path), ())
            if actions:
                roads.append((method, route, actions))
    return tuple(roads)


# Every MOUNTED plugin write route is mapped to an action in ROADS or listed here, route by route, with a reason:
# a plugin route nobody classified would otherwise map to `()` and drop out of every check below.
_OWN = (
    "a plugin's own route, no catalogue action; its permission declaration comes with CL-845 step 9"
)
# Plugin writes that perform a catalogue action without their own entry in ROADS must join the
# door proof and have their guard covered separately. Hello now has its own action and road.
PLUGIN_WRITE_ACTIONS: dict[tuple[str, str], tuple[str, ...]] = {}
PLUGIN_WRITES_EXEMPT: dict[tuple[str, str], str] = {
    ("POST", "/api/plugins/bitbucket/projects/{slug}/refresh"): _OWN + " (re-reads the repo)",
    (
        "PUT",
        "/api/plugins/bitbucket/projects/{slug}/repo",
    ): "asks `project.repos` beside its own admin"
    " check, so it lets in fewer than that right: test_bitbucket_plugin.py",
    ("POST", "/api/plugins/git/projects/{slug}/refresh"): _OWN + " (re-reads the repo)",
    ("POST", "/api/plugins/git/projects/{slug}/tickets/{ref}/git/search"): _OWN + " (a search)",
    (
        "PUT",
        "/api/plugins/hello/projects/{slug}/greeting",
    ): "asks `project.configure`, but lets in people"
    " only, so fewer than that right with the roles on: test_plugins.py",
}


def plugin_writes(app: Any) -> list[tuple[str, str]]:
    return sorted(
        (method, route.path)
        for route in iter_api_routes(app)
        if cat.is_plugin_route(app, route)
        for method in (route.methods or ())
        if method in cat.WRITE_METHODS
    )


def plugin_write_problems(
    mounted: list[tuple[str, str]],
    roads: Any = cat.ROADS,
    exempt: dict[tuple[str, str], str] = PLUGIN_WRITES_EXEMPT,
    declared: dict[tuple[str, str], tuple[str, ...]] = PLUGIN_WRITE_ACTIONS,
) -> list[str]:
    found = [
        f"{m} {p}: a plugin write route with no action and no exemption"
        for m, p in mounted
        if (m, p) not in roads and (m, p) not in exempt and (m, p) not in declared
    ]
    found += [
        f"{m} {p}: declared but not mounted (stale)" for m, p in declared if (m, p) not in mounted
    ]
    found += [
        f"{m} {p}: declared and also a road or exempt"
        for m, p in declared
        if (m, p) in roads or (m, p) in exempt
    ]
    found += [
        f"{m} {p}: declared with an unknown action"
        for (m, p), acts in declared.items()
        if not acts or any(a not in {x.id for x in cat.ACTIONS} for a in acts)
    ]
    found += [f"{m} {p}: exempt without a reason" for (m, p), why in exempt.items() if not why]
    found += [f"{m} {p}: exempt but also a road" for m, p in exempt if (m, p) in roads]
    found += [
        f"{m} {p}: exempt but not mounted (stale)" for m, p in exempt if (m, p) not in mounted
    ]
    return found


def performed_actions(app: Any) -> frozenset[str]:
    return frozenset(a for _, _, actions in app_roads(app) for a in actions)


def _door_request(app: Any, method: str, route: Any, who: Principal) -> Request:
    request = Request(
        {
            "type": "http",
            "method": method,
            "path": route.path,
            "headers": [],
            "query_string": b"",
            "app": app,
            "route": route,
            "path_params": {},
        }
    )
    request.state.principal = who  # what `_resolved` reads: a resolved credential of that kind
    return request


@functools.cache
def door_leaks(app: Any) -> dict[str, tuple[tuple[str, str, str], ...]]:
    """For each door kind: the roads of the built app that its credentials get through, or that do not
    depend on `current_principal` at all. Each probe is a FRESH request through the real `current_principal`
    (its credential dispatch, its `builder_checked` flag and its order), as the route's dependency would call it."""
    leaks: dict[str, list[tuple[str, str, str]]] = {kind: [] for kind in DOOR_PRINCIPALS}
    for method, route, _ in app_roads(app):
        uses_door = _depends_on(route.dependant, current_principal)
        for kind, principals in DOOR_PRINCIPALS.items():
            if not uses_door:
                leaks[kind].append((method, route.path, "no current_principal"))
                continue
            for who in principals:
                try:
                    current_principal(_door_request(app, method, route, who))
                except ApiError as err:
                    if not (err.status == 403 and err.code == "forbidden"):
                        leaks[kind].append((method, route.path, f"{who.id}: {err.code}"))
                else:
                    if kind == "intake_person" and (method, route.path) in RESTRICTED_ALLOWED:
                        continue  # pinned above, and judged again by the boundary below
                    leaks[kind].append((method, route.path, who.id))
    # CL-853 S3: the restricted door is also the request boundary, judged over EVERY mounted route
    # (reads, previews, own-state writes like a password change or an upload, the plugins' routes),
    # not only the catalogue's roads: anything it lets through beyond the pin is a leak, and so is
    # an allowlist that differs from the pin
    if deps.restricted_routes() != RESTRICTED_ALLOWED:
        leaks["intake_person"].append(("*", "*", "the allowlist differs from the pin"))
    for (method, path), status in boundary_walk(app).items():
        if status != expected_boundary_status(method, path):
            leaks["intake_person"].append((method, path, f"boundary: {status}"))
    return {kind: tuple(found) for kind, found in leaks.items()}


def planned_ids() -> frozenset[str]:
    return frozenset(a.id for a in cat.ACTIONS if a.status == "planned")


def justified(
    action_id: str,
    kind: str,
    status: str,
    performed: frozenset[str],
    leaks: dict[str, tuple[tuple[str, str, str], ...]],
    planned: frozenset[str] | None = None,
) -> bool:
    """The proof each status rests on. `unprobed` and `smoke_only` claim nothing, so they need none."""
    if status == "planned_no_route":
        return action_id in (planned_ids() if planned is None else planned) and (
            action_id not in performed
        )
    if status == "credential_door":
        # a restricted person holds letters on the Intake rows only (`planned_no_route` or
        # `by_roles`): its door is proven over the existing actions
        existing = [a for a in cat.ACTIONS if kind != "intake_person" or a.status == "existing"]
        return (
            kind in DOOR_PRINCIPALS
            and not leaks[kind]
            and all(a.ceilings[kind] == "-" for a in existing)
        )
    if status == "by_roles":
        return action_id in BY_ROLES and action_id in performed
    return status in {"smoke_only", "unprobed"}


def unjustified_rows(
    rows: tuple[tuple[str, str, str, str], ...],
    performed: frozenset[str],
    leaks: dict[str, tuple[tuple[str, str, str], ...]],
) -> list[tuple[str, str, str, str]]:
    return [r for r in rows if not justified(r[0], r[1], r[2], performed, leaks)]


def test_the_door_refuses_every_route_of_every_action_through_current_principal(
    world: World,
) -> None:
    """COORDINATOR CONDITION 2. Reader, viewer and builder credentials, in fresh requests through the real
    `current_principal`, on EVERY write route of the built app that performs a catalogue action (a new route is
    probed the day it exists; no fixed list). Each must also depend on `current_principal`, or the door never runs."""
    app = world.client.app
    assert {(m, r.path) for m, r, _ in app_roads(app)} >= set(
        cat.ROADS
    )  # every road is a mounted route
    assert set(PLUGIN_WRITE_ACTIONS) <= {
        (m, r.path) for m, r, _ in app_roads(app)
    }  # in the door proof
    assert door_leaks(app) == {"reader": (), "builder": (), "intake_person": ()}
    # CL-853 S3: the boundary walked every mounted route, a plugin's too, and answered each as written out
    walked = boundary_walk(app)
    assert any(path.startswith("/api/plugins/") for _, path in walked)
    assert {pair for pair, status in walked.items() if status == 0} == RESTRICTED_ALLOWED
    assert walked == {pair: expected_boundary_status(*pair) for pair in walked}
    # CL-853 S3: of the catalogue's roads only a requester's own two are on the restricted allowlist
    assert {(m, r.path) for m, r, _ in app_roads(app)} & restricted_routes() == {
        ("POST", "/api/intake/{project_id}/files"),
        ("POST", "/api/intake/{project_id}/requests"),
        ("POST", "/api/intake/{project_id}/requests/{request_id}/reply"),
        ("POST", "/api/intake/{project_id}/requests/{request_id}/withdraw"),
    }


def test_every_plugin_write_route_is_declared_or_exempt(world: World) -> None:
    """A mounted plugin write route either performs a catalogue action (ROADS) or is in `PLUGIN_WRITES_EXEMPT` with
    a reason. Intake and the other plugins that come with steps 10-11 cannot slip past the checks below as `()`."""
    assert plugin_write_problems(plugin_writes(world.client.app)) == []
    # a road that asks is mounted, stands on that list, and is watched for a question it forgets
    assert set(cat.PLUGIN_ROADS) <= set(PLUGIN_WRITES_EXEMPT)
    assert all(role_asks.must_ask(*road) for road in cat.PLUGIN_ROADS)


def test_a_new_road_of_our_own_plugins_is_red(world: World) -> None:
    """CL-853: beside a road that is listed, a new one is not covered by it."""
    mounted, new = plugin_writes(world.client.app), "/api/plugins/hello/projects/{slug}/new"
    found = plugin_write_problems([*mounted, ("POST", new)])
    assert found == [f"POST {new}: a plugin write route with no action and no exemption"]
    # the start lets it through: it is also what a road of somebody else's plugin looks like
    assert cat.actions_for("POST", new, plugin_route=True) == ()


def test_the_door_credentials_are_what_their_labels_say() -> None:
    """Each door probe resolves to the catalogue kind it stands for, and the flag combinations are the three real
    ones (reader, viewer, builder), so swapping or dropping a credential fails here."""
    assert {k: tuple(p.id for p in ps) for k, ps in DOOR_PRINCIPALS.items()} == {
        "reader": ("reader-x", "viewer-x"),
        "builder": ("build-reader",),
        "intake_person": ("intake-x",),
    }
    assert permission_check.caller_kinds(RESTRICTED) == ("intake_person",)
    flags = set()
    for kind, principals in DOOR_PRINCIPALS.items():
        for who in principals:
            if kind == "intake_person":
                continue  # a person, asserted above
            assert who.kind == "agent"
            assert permission_check.caller_kinds(who) == (kind,), who.id
            flags.add((who.reader, who.viewer, who.builder_reader))
    assert flags == {(True, False, False), (False, True, False), (False, False, True)}


def test_a_planned_action_has_no_route_in_the_built_app(world: World) -> None:
    """COORDINATOR CONDITION 1. `planned_no_route` is checked against the REAL routes of the built app (plugin
    routes included): a planned action that gains a route fails here."""
    planned = {a.id for a in cat.actions(status="planned")}
    assert planned
    assert not planned & performed_actions(world.client.app)
    assert not any(a in planned for acts in cat.ROADS.values() for a in acts)


def test_a_status_moved_without_its_proof_fails_the_suite(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """COORDINATOR CONDITION 3, the negative test. SYNTHETIC controls (never the catalogue's current planned or
    unprobed cells, which may all be gone one day): a cell moved to `planned_no_route` while a route exists, to
    `credential_door` for a kind that is no door kind, or to `credential_door` while the door does not refuse, is
    caught by the same check the exact test runs over every row; so is a plugin route that implements a planned
    action, and a plugin write route nobody classified."""
    app = world.client.app
    planned, performed = frozenset({"x.planned"}), frozenset({"x.live"})
    clean: dict[str, tuple[tuple[str, str, str], ...]] = {
        "reader": (),
        "builder": (),
        "intake_person": (),
    }
    assert justified(
        "x.planned", "member", "planned_no_route", performed, clean, planned
    )  # the controls
    assert justified("x.live", "reader", "credential_door", performed, clean, planned)
    assert not justified("x.live", "member", "planned_no_route", performed, clean, planned)
    assert not justified(
        "x.planned", "member", "planned_no_route", performed | planned, clean, planned
    )
    for kind in ("member", "admin_key", "service"):
        assert not justified("x.live", kind, "credential_door", performed, clean, planned)
    leaky = {"reader": (("POST", "/api/x", "reader-x"),), "builder": ()}
    assert not justified("x.live", "reader", "credential_door", performed, leaky, planned)
    # a plugin route that implements a planned action (a real mounted route, a road for it): the action is performed
    victim = sorted(planned_ids() or {"x.planned"})[0]
    plugin_app = FastAPI()

    async def _go() -> None: ...

    plugin_app.add_api_route("/api/plugins/zz/go", _go, methods=["POST"])
    plugin_app.add_api_route("/api/plugins/zz/stray", _go, methods=["POST"])
    plugin_app.state.plugin_routes = list(plugin_app.routes)
    monkeypatch.setitem(cat.ROADS, ("POST", "/api/plugins/zz/go"), (victim,))
    assert victim in performed_actions(plugin_app) or victim == "x.planned"
    assert not justified(
        victim,
        "member",
        "planned_no_route",
        performed_actions(plugin_app),
        clean,
        frozenset({victim}),
    )
    stray = plugin_write_problems(plugin_writes(plugin_app), exempt={}, declared={})
    assert stray == [
        "POST /api/plugins/zz/stray: a plugin write route with no action and no exemption"
    ]
    # the real door, switched open one dispatch at a time: each credential reaches ITS OWN branch of the door
    from crewhub_loops.auth import builder

    real_viewer, real_builder = builder.check_viewer_read, builder.check_builder_read
    monkeypatch.setattr(builder, "check_viewer_read", lambda *a, **k: None)
    only_viewer = door_leaks.__wrapped__(app)
    assert {who for _, _, who in only_viewer["reader"]} == {"viewer-x"} and not only_viewer[
        "builder"
    ]
    monkeypatch.setattr(builder, "check_viewer_read", real_viewer)

    def open_builder_branch(request: Any, principal_id: str, *, reader: bool = False) -> None:
        if not reader:
            return None
        return real_builder(request, principal_id, reader=reader)

    monkeypatch.setattr(builder, "check_builder_read", open_builder_branch)
    only_builder = door_leaks.__wrapped__(app)
    assert only_builder["builder"] and not only_builder["reader"]
    monkeypatch.setattr(builder, "check_builder_read", lambda *a, **k: None)
    open_door = door_leaks.__wrapped__(app)
    assert open_door["reader"] and open_door["builder"]
    assert not justified("x.live", "reader", "credential_door", performed, open_door, planned)
    assert not justified("x.live", "builder", "credential_door", performed, open_door, planned)
    # CL-853 S3: the restricted door, switched open (its second lock gone): the boundary's proof fails
    every_road = frozenset((m, r.path) for m, r, _ in app_roads(app))
    monkeypatch.setattr(deps, "restricted_routes", lambda: every_road)
    open_restricted = door_leaks.__wrapped__(app)
    assert open_restricted["intake_person"]
    # ... and an allowlist widened by ONE own-state route (a password change), in the boundary too:
    # the boundary's walk finds it, whatever the catalogue calls that route
    widened = RESTRICTED_ALLOWED | {("POST", "/api/auth/password")}
    monkeypatch.setattr(deps, "restricted_routes", lambda: widened)
    monkeypatch.setattr(security, "restricted_routes", lambda: widened)
    _WALKS.clear()  # the walk is cached per app: this one is walked under the widened list
    try:
        one_more = door_leaks.__wrapped__(app)["intake_person"]
    finally:
        _WALKS.clear()  # and never kept for the tests after this one
    assert ("POST", "/api/auth/password", "boundary: 0") in one_more
    assert not justified(
        "x.live", "intake_person", "credential_door", performed, open_restricted, planned
    )


def test_nothing_enforces_while_a_cell_of_an_existing_action_is_unverified(world: World) -> None:
    """THE GATE. Enforcement needs zero cells that are `unprobed` or `smoke_only`, and no listed variant.
    The cells it counts are derived HERE, independently of the module's statuses: the catalogue's cells, minus the
    verified ones (the probes), minus the proven exemptions (a planned action no route of the built app performs; a
    door kind whose every road the real door refuses). Both sets are pinned, so exempting a new kind or widening the
    gate fails this test instead of silently emptying it. The other two statuses are proved above."""
    app = world.client.app
    assert verification.GATE_STATUSES == {"unprobed", "smoke_only"}
    assert DOOR_KINDS == (
        "reader",
        "builder",
        "intake_person",
    )  # a kind is exempt only with a door probe (DOOR_PRINCIPALS)
    assert set(DOOR_PRINCIPALS) == set(DOOR_KINDS)
    performed, leaks = performed_actions(app), door_leaks(app)
    exempt_kinds = {  # a restricted person's letters are on the Intake rows only (as in `justified`)
        k
        for k in DOOR_KINDS
        if not leaks[k]
        and all(
            a.ceilings[k] == "-"
            for a in cat.ACTIONS
            if k != "intake_person" or a.status == "existing"
        )
    }
    # candidates on their own (no helper the generator uses): every catalogue cell that no probe row sends
    candidates = {(a.id, k) for a in cat.ACTIONS for k in cat.kinds()} - set(ROW_CELLS)
    expected = {
        (a, k)
        for a, k in candidates
        if k not in exempt_kinds
        and a not in BY_ROLES
        and not (a in planned_ids() and a not in performed)
    }
    assert set(verification.open_cells()) == expected
    assert not (permission_check.ENFORCING and (expected or verification.VARIANTS))
    # A form in FORM_CEILING may do more than the action its write is recorded under. Enforcing the
    # recorded action would refuse what the form allows today: settle those entries first (CL-853).
    assert not (permission_check.ENFORCING and FORM_CEILING), sorted(FORM_CEILING)


if __name__ == "__main__":  # `uv run python tests/test_permission_parity.py --write`
    import sys

    if "--write" in sys.argv:
        text = MODULE_FILE.read_text()
        head, rest = text.split("# BEGIN GENERATED\n")
        tail = rest.split("# END GENERATED\n")[1]
        MODULE_FILE.write_text(f"{head}# BEGIN GENERATED\n{render_block()}# END GENERATED\n{tail}")
