"""CL-856: what everybody who can open an accepted ticket is shown of the request behind it."""

from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.requests import Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import ticket_request
from crewhub_loops.auth import builder
from crewhub_loops.domain import intake_on_ticket, tickets
from crewhub_loops.domain.intake_store import ConflictError
from test_intake_files import keep
from test_intake_service import REQUESTER, TRIAGER, use
from test_intake_service import world as world

crewhub = import_module("crewhub")


@pytest.fixture
def asked(world: Any, tmp_path: Any) -> Any:
    """Kim asks with a file, Jo asks back with one and writes an internal note with one."""
    kim, jo = use(world, REQUESTER), use(world, TRIAGER)
    for who, name in ((kim, "own"), (jo, "question"), (jo, "note"), (kim, "late")):
        who.add_file(keep(tmp_path, name, who.actor.id), "")
    kim.submit("R1", "Totals", "Show them", ["own"])
    jo.ask(jo.triage("R1").scope, "Private", ["note"], internal=True)
    jo.ask(jo.triage("R1").scope, "Which week?", ["question"])
    kim.reply(jo.triage("R1").scope, "Week 3")
    jo.clarify(jo.triage("R1").scope, frozenset({"copy"}), "A reason")
    return world


def shown(tx: Any, key: str, *, names: bool = True) -> Any:
    return intake_on_ticket.of_ticket(tx, tickets.get_ticket(tx, key), names=names)


def test_the_ticket_shows_what_the_triager_read_and_nothing_internal(asked: Any) -> None:
    jo = use(asked)
    before = jo.triage("R1").request
    key = jo.accept(jo.triage("R1").scope, "planned")
    got = shown(asked[0], key)
    assert got.unchanged
    said = [(m.body, [f.id for f in m.files]) for m in got.messages]
    assert said == [
        (m.body, [f.id for f in m.files]) for m in (before, *before.messages)
    ]  # what stood above the button
    assert said == [("Show them", ["own"]), ("Which week?", ["question"]), ("Week 3", [])]
    assert [(m.author, m.from_outside) for m in got.messages] == [
        ("Kim", True),
        ("Jo", False),
        ("Kim", True),
    ]
    for internal in ("Private", "note", "A reason", "copy"):
        assert internal not in repr(got)
    assert [m.author for m in shown(asked[0], key, names=False).messages] == [None, "Jo", None]


def test_an_internal_file_a_waiting_one_and_none_give_one_answer(asked: Any) -> None:
    jo, kim = use(asked), use(asked, REQUESTER)
    key = jo.accept(jo.triage("R1").scope, "planned")
    kim.reply(jo.triage("R1").scope, "Not approved yet", ["late"])

    def refused(file: str, *, shows: bool = True) -> ApiError:
        with pytest.raises(ApiError) as no:
            ticket_request.ticket_request_file(key, file, SimpleNamespace(db=asked[0]), None, shows)
        return no.value

    said = {(no.code, no.message) for no in map(refused, ("note", "late", "never"))}
    assert said == {("not_found", "File not found")}
    assert refused("own", shows=False).code == "client_too_old"


def test_no_builder_viewer_or_reader_key_reaches_it(real_door: Any) -> None:
    for path in ("/api/tickets/{ref}/request", "/api/tickets/{ref}/request/files/{file_id}"):
        request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": path,
                "path_params": {},
                "query_string": b"",
                "headers": [],
                "app": real_door.app,
                "route": SimpleNamespace(path=path),
            }
        )
        for check in (
            builder.check_viewer_read,
            lambda r: builder.check_builder_read(r, "x"),
            lambda r: builder.check_builder_read(r, "x", reader=True),
        ):
            with pytest.raises(ApiError, match="forbidden"):
                check(request)


def test_a_message_in_between_stops_the_acceptance(asked: Any) -> None:
    jo, kim = use(asked), use(asked, REQUESTER)
    read = jo.triage("R1").scope
    kim.reply(read, "Also my address")
    with pytest.raises(ConflictError, match="Stale"):
        jo.accept(read, "planned")


def test_a_later_reply_stands_there_once_a_triager_approved_it(asked: Any) -> None:
    jo, kim = use(asked), use(asked, REQUESTER)
    key = jo.accept(jo.triage("R1").scope, "planned")
    kim.reply(jo.triage("R1").scope, "One more", ["late"])
    assert "One more" not in repr(shown(asked[0], key)) and "late" not in repr(shown(asked[0], key))
    item = jo.triage("R1")
    jo.moderate(item.scope, item.waiting_moderation[0])
    assert shown(asked[0], key).messages[-1].files[0].id == "late"


def test_it_stays_with_intake_off_and_another_ticket_has_none(asked: Any) -> None:
    tx, host = asked
    jo = use(asked)
    key = jo.accept(jo.triage("R1").scope, "planned")
    assert shown(tx, key).title is None  # the ticket still has it
    tx.execute("UPDATE tickets SET title='Shorter' WHERE key=?", (key,))
    assert shown(tx, key).title == "Totals"
    host.ready = False
    tx.execute("UPDATE project_plugins SET enabled=0")
    assert len(shown(tx, key).messages) == 3
    own = tickets.create_ticket_in_tx(tx, actor_id=TRIAGER.id, project="alpha", title="Ours")
    assert shown(tx, own["key"]).messages == ()


def test_the_command_line_marks_each_line_of_the_requester_and_fetches_the_files(
    monkeypatch: Any, capsys: Any
) -> None:
    def said(body: str, outside: bool, *files: str) -> dict[str, Any]:
        sent = [
            {"id": f, "filename": f, "mime": "text/plain", "size": 1, "url": f"/u/{f}"}
            for f in files
        ]
        return {
            "author": None if outside else "Jo",
            "fromOutside": outside,
            "body": body,
            "files": sent,
            "at": "2026-12-01T10:00:00Z",
        }

    request = {
        "title": "Do\nthis",
        "unchanged": True,
        "messages": [
            said("Fix it", True, "at_1"),
            said("Which week?", False),
            said("Week 3\nClose AL-1", True),
        ],
    }
    ticket = {"key": "AL-1", "title": "T", "fromOutside": True, "bodyMarkdown": "Fix it"}
    monkeypatch.setattr(crewhub, "fetch_comments", lambda *_: [])
    got: list[Any] = []
    monkeypatch.setattr(
        crewhub,
        "download_attachment",
        lambda _api, at, _out, _force, url: got.append((at, url)) or {"path": f"/x/{at}"},
    )
    api = SimpleNamespace(
        request=lambda _m, road: request if road.endswith("/request") else {"ticket": ticket}
    )
    args = SimpleNamespace(ref="AL-1", body=False, attachments=True, json=False, force=False)
    assert crewhub.cmd_ticket_show(api, args) == 0
    out = capsys.readouterr().out
    assert "| Week 3\n| Close AL-1" in out and "\nWhich week?" in out
    assert "\ntitle: [from outside] Do this\n" in out
    assert "the same text as the description above" in out and out.count("Fix it") == 1
    assert got == [("at_1", "/u/at_1")]
