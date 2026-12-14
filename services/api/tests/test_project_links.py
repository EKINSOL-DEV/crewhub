"""CL-546, the ONE test (in memory, no process): who may change a project's links, what an address may be, the cap of 12, the Origin of a
session, and ONE audit row per change that holds the actor and the host of the address and never the address."""

from typing import Any

import pytest
from starlette.requests import Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.project_links import link_writer
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import project_links as pl
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


def person(id_: str = OWNER_ID, role: str = "admin", via: str = "session") -> Principal:
    return Principal(id=id_, kind="user", display_name=id_, via=via, role=role)  # type: ignore[arg-type]


def agent(id_: str, scope: str = "agent", role: str = "lead") -> Principal:
    return Principal(  # type: ignore[call-arg]
        id=id_,
        kind="agent",
        display_name=id_,
        via="key",
        role="lead",
        key_scope=scope,
        agent_role=role,
    )


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in (
            (OWNER_ID, "user"),
            ("kate", "user"),
            ("boing", "agent"),
            ("other", "agent"),
            ("worker", "agent"),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?), ('kate', 'admin', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead'), ('other', 's', 'lead'), ('worker', 's', 'router')"
        )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'demo', 'DM', 'Demo', 'boing', ?, ?)",
            (now, now),
        )
    return db


def add(
    db: Database, who: Principal, label: str = "Site", url: str = "http://localhost:8420/x"
) -> dict[str, Any]:
    return pl.add_link(db, None, "demo", who, OWNER_ID, label, url)


def refused(call: Any, code: str) -> None:
    with pytest.raises(ApiError) as err:
        call()
    assert err.value.code == code


def request(origin: str | None) -> Request:
    headers = [] if origin is None else [(b"origin", origin.encode())]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers})


def test_cl546_who_changes_links_what_an_address_may_be_and_one_audit_row_each() -> None:
    db = world()
    first = add(db, person())  # the owner
    assert first["host"] == "localhost:8420"
    second = add(
        db, agent("boing"), "Tailnet", "https://acme-press.tail1234.ts.net/"
    )  # the project's own lead, with its own key
    assert second["host"] == "acme-press.tail1234.ts.net"
    for who in (
        agent("other"),
        agent("worker", role="router"),
        agent("boing", scope="admin"),
        person("kate"),
        person(via="key"),
    ):
        refused(
            lambda who=who: add(db, who), "forbidden"
        )  # another lead, a plain agent, an admin-scope key, another person, a key as the owner
    reader = Principal(
        id="rd",
        kind="agent",
        display_name="rd",
        via="key",
        role="member",
        key_scope="agent",
        agent_role="probe",
    )  # type: ignore[call-arg]
    refused(lambda: add(db, reader), "forbidden")
    refused(
        lambda: add(
            db, Principal(id="hs_X", kind="host", display_name="h", via="key", role="member")
        ),
        "forbidden",
    )  # type: ignore[call-arg]
    refused(
        lambda: pl.remove_link(db, None, "demo", first["id"], agent("other"), OWNER_ID), "forbidden"
    )
    refused(
        lambda: pl.edit_link(db, None, "demo", first["id"], agent("other"), OWNER_ID, "x", None),
        "forbidden",
    )
    for bad in (
        "javascript:alert(1)",
        "data:text/html,x",
        "file:///etc/passwd",
        "mailto:a@b.c",
        "ftp://h/x",
        "/relative",
        "http://",
        "https://u:p@host/",
        "http://a b/",
        "https://" + "a" * 2000 + ".com",
    ):
        refused(lambda bad=bad: add(db, person(), "Bad", bad), "validation_error")
    refused(
        lambda: add(db, person(), "x" * 61), "validation_error"
    )  # a label of 1 to 60 characters
    refused(lambda: add(db, person(), "  "), "validation_error")
    refused(
        lambda: add(db, person(), "Key", "https://h.example/chl_" + "A" * 20), "validation_error"
    )  # never a key
    markup = add(
        db, person(), "<b>bold</b> **x**", "http://127.0.0.1:3000"
    )  # a label is text: stored as typed, never markup (the web renders it as text)
    assert markup["label"] == "<b>bold</b> **x**"
    for n in range(9):
        add(db, person(), f"L{n}", f"http://192.168.1.{n}/")
    assert len(pl.list_links(db, "demo")) == 12
    refused(lambda: add(db, person(), "13th"), "conflict")  # the 13th link
    pl.edit_link(
        db, None, "demo", first["id"], person(), OWNER_ID, "Local crewhub", "http://localhost:9000/"
    )
    pl.remove_link(db, None, "demo", second["id"], agent("boing"), OWNER_ID)
    assert second["id"] not in [link["id"] for link in pl.list_links(db, "demo")]
    rows = db.query(
        "SELECT actor_id, action, evidence FROM audit_entries WHERE action LIKE 'project.link.%' ORDER BY id"
    )
    assert len(rows) == 12 + 2 and [r["action"] for r in rows[-2:]] == [
        "project.link.edit",
        "project.link.remove",
    ]  # ONE row per change, none for a refusal
    assert (rows[1]["actor_id"], rows[-1]["actor_id"]) == ("boing", "boing") and rows[0][
        "actor_id"
    ] == OWNER_ID
    assert (
        '"host": "acme-press.tail1234.ts.net"' in rows[1]["evidence"].replace('":"', '": "')
        and "https://" not in rows[1]["evidence"]
    )
    with db.write() as conn:  # an archived project's links are read only
        conn.execute("UPDATE projects SET archived_at = ? WHERE id = 'pr_1'", (now_iso(),))
    refused(lambda: add(db, person(), "Late"), "project_archived")
    refused(
        lambda: pl.remove_link(db, None, "demo", first["id"], person(), OWNER_ID),
        "project_archived",
    )
    assert len(pl.list_links(db, "demo")) == 11  # still readable


def test_cl546_a_session_needs_the_owner_and_a_trusted_origin_a_key_needs_none() -> None:
    class State:
        class settings:  # noqa: N801
            owner_user_id = OWNER_ID
            allowed_origins = ["https://crewhub.example"]

        db = world()

    state: Any = State()
    assert link_writer(request("https://crewhub.example"), person(), state).id == OWNER_ID
    for origin in (None, "https://evil.example"):
        refused(
            lambda origin=origin: link_writer(request(origin), person(), state), "origin_required"
        )
    refused(
        lambda: link_writer(request("https://crewhub.example"), person("kate"), state), "owner_only"
    )  # a session that is not the owner
    assert (
        link_writer(request(None), agent("boing"), state).id == "boing"
    )  # a key has no Origin; the domain judges it


def test_cl546_the_cli_reads_the_servers_real_answers_for_list_add_and_remove(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib.util
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    from crewhub_loops.api.routers.project_links import ProjectLinkResponse, ProjectLinksResponse
    from crewhub_loops.contracts.project_links import ProjectLinkOut

    cli = sys.modules.get(
        "crewhub"
    )  # another test may have loaded the client already: loading it again costs 0.1 s
    if cli is None or not hasattr(cli, "cmd_project_link"):
        spec = importlib.util.spec_from_file_location(
            "crewhub", Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
        )
        assert spec is not None and spec.loader is not None
        cli = importlib.util.module_from_spec(spec)
        sys.modules["crewhub"] = cli
        spec.loader.exec_module(cli)
    db = world()
    row = add(db, person(), "Site", "https://acme-press.tail1234.ts.net/")
    served = {
        "GET": ProjectLinksResponse(links=[ProjectLinkOut(**row)]).dump(),
        "POST": ProjectLinkResponse(link=ProjectLinkOut(**row)).dump(),
        "DELETE": {},
    }  # the server's own serializer, as the route sends it

    class Api:
        sent: list[tuple[str, str]] = []

        def request(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
            self.sent.append((method, path))
            return served[method]

    api = Api()
    base = {"json": False, "slug": "demo"}
    cli.cmd_project_link(api, SimpleNamespace(link_cmd="list", **base))
    assert (
        f"{row['id']}  Site  https://acme-press.tail1234.ts.net/  (acme-press.tail1234.ts.net)"
        in capsys.readouterr().out
    )
    cli.cmd_project_link(api, SimpleNamespace(link_cmd="add", label="Site", url=row["url"], **base))
    assert f"added {row['id']}" in capsys.readouterr().out
    cli.cmd_project_link(api, SimpleNamespace(link_cmd="remove", id=row["id"], **base))
    assert api.sent == [
        ("GET", "/api/projects/demo/links"),
        ("POST", "/api/projects/demo/links"),
        ("DELETE", f"/api/projects/demo/links/{row['id']}"),
    ]
    served["GET"] = {
        "links": [{"id": "pl_1", "label": "x", "url": "http://h", "hostname": "h"}]
    }  # a renamed key fails, never prints
    with pytest.raises(cli.CliError):
        cli.cmd_project_link(api, SimpleNamespace(link_cmd="list", **base))


def test_cl546_an_address_is_read_the_way_a_browser_reads_it_so_the_host_shown_is_the_destination() -> (
    None
):
    db = world()
    for bad in (
        "https://evil.example\\trusted.example/",  # a browser takes the backslash for a slash
        "https://trusted.example\\@evil.example/",
        "http://trusted.example/a\\b",
        "http://trusted.example:80@evil.example/",  # a login that hides the host
        "http://evil.example\ttrusted.example/",  # a tab (a browser drops it)
        "http://evil.example\n.trusted.example/",
        "http://tru sted.example/",
        "http://trusted.example:99999/",
        "http://trusted.example:/",
        "http://[::1/",
    ):
        refused(lambda bad=bad: add(db, person(), "Bad", bad), "validation_error")
    assert pl.list_links(db, "demo") == []
    link = add(db, person(), "Real", "https://trusted.example:8443/a?b=c#d")
    assert (
        link["host"] == "trusted.example:8443"
    )  # what is shown (and audited) is the real destination


def test_cl546_the_scheme_is_stored_in_lower_case_so_a_valid_address_never_fails_the_table_check() -> (
    None
):
    db = world()
    link = add(
        db, person(), "Upper", "HTTPS://Host.Example/Path"
    )  # the table's CHECK is case sensitive: this used to be a 500
    assert link["url"] == "https://Host.Example/Path" and link["host"] == "host.example"
    edited = pl.edit_link(
        db, None, "demo", link["id"], person(), OWNER_ID, None, "HtTp://LOCALHOST:3000/X"
    )
    assert edited["url"] == "http://LOCALHOST:3000/X" and edited["host"] == "localhost:3000"


def test_cl546_a_host_a_browser_reads_as_a_different_ipv4_number_is_refused() -> None:
    db = world()
    for bad in (
        "http://0x7f.1/",
        "http://2130706433/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://1.2.3/",
        "http://127.0.0.01/",
        "http://1.2.3.256/",
        "http://1.2.3.4./",
        "http://a.123/",
    ):
        refused(lambda bad=bad: add(db, person(), "Odd", bad), "validation_error")
    for good in (
        "http://127.0.0.1:3000/",
        "http://192.168.1.20/",
        "http://0.0.0.0/",
        "http://localhost/",
        "https://host-1.example/",
    ):
        assert add(db, person(), "Ok", good)["url"] == good
