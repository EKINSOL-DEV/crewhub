"""CL-642: a session write that reaches the API without a trusted Origin is counted and logged, per route and method (step 1), and REFUSED (step 2: Origin absent `403
origin_required`, counted first; foreign `403 origin_forbidden`, as always); a trusted Origin passes; a key, a host key, a terminal login and a session READ pass without one,
as before, and are not counted; and nothing secret is in the log line. Through the real door (`real_door`: nothing overridden)."""

import logging

from crewhub_loops.auth.service import SESSION_COOKIE
from owner_id import OWNER_ID


def test_a_session_write_without_an_origin_is_counted_and_logged_and_refused(
    real_door, caplog
) -> None:  # type: ignore[no-untyped-def]
    caplog.set_level(logging.INFO, logger="crewhub_loops.origin_watch")
    real_door.services.pop(
        "origin_watch", None
    )  # the world is shared by the module's tests: this one counts from nothing
    owner = real_door.session(OWNER_ID, "admin")
    key = real_door.key("loop-lead", "lead")
    body = {"project": "crewhub-loops", "title": "BODY-MARKER", "kind": "task"}
    with_origin = {"origin": real_door.origin}

    refused = owner.post("/api/tickets", json=body)  # a session write, NO Origin: refused (step 2)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "origin_required")
    made = owner.get("/api/tickets", params={"project": "crewhub-loops"}).json()["tickets"]
    assert all(t["title"] != "BODY-MARKER" for t in made)  # nothing was written
    assert (
        owner.post("/api/tickets", json=body, headers=with_origin).status_code == 201
    )  # with an Origin: not counted
    assert (
        key.post("/api/tickets", json=body).status_code == 201
    )  # a key without an Origin: not counted
    sent = owner.post(
        "/api/tickets", json=body, headers={"origin": "https://evil.example:8443/path"}
    )
    assert (sent.status_code, sent.json()["error"]["code"]) == (
        403,
        "origin_forbidden",
    )  # an untrusted Origin: refused as it always was, and counted

    counts = {
        (k[0], k[1], k[2], k[6]): n for k, n in real_door.services["origin_watch"].counts.items()
    }
    assert counts == {
        ("absent", "POST", "/api/tickets", "-"): 1,
        ("unknown", "POST", "/api/tickets", "evil.example"): 1,
    }
    lines = [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.origin_watch"]
    assert len(lines) == 2 and all(line.startswith("origin-watch kind=") for line in lines)
    assert "route=/api/tickets" in lines[0] and "method=POST" in lines[0]
    text = "\n".join(lines)
    for secret in (
        "BODY-MARKER",
        owner.cookies.get(SESSION_COOKIE),
        "8443",
        "https://",
        "/path",
        OWNER_ID,
    ):
        assert secret and secret not in text, (
            secret
        )  # no body, cookie, scheme, port, path or user name


def test_only_the_exact_session_cookie_name_is_counted(real_door) -> None:  # type: ignore[no-untyped-def]
    """An `unknown` is counted by the session cookie's EXACT name: a look-alike name, the name inside another cookie's value, and a name without a value are not."""
    real_door.services.pop("origin_watch", None)
    anonymous = real_door.anonymous()
    for cookie in (
        "xchl_session=a",
        "chl_session_2=a",
        "other=chl_session=a; third=1",
        "chl_session",
        "CHL_SESSION=a",
    ):
        sent = anonymous.post(
            "/api/tickets", json={}, headers={"origin": "https://evil.example", "cookie": cookie}
        )
        assert sent.status_code == 403, cookie  # refused as it always was
    watch = real_door.services.get("origin_watch")
    assert watch is None or watch.counts == {}  # none of them was counted
    evil = ("origin", "https://evil.example")
    for headers in (
        [evil, ("cookie", "a=1; chl_session=whatever")],  # the real name counts, valid or not
        [
            evil,
            ("cookie", "chl_session=abc"),
            ("cookie", "other=1"),
        ],  # two Cookie headers: the session one is not the last
        [
            evil,
            ("cookie", "chl_session =abc"),
        ],  # a space before the `=`, which a server reads as the name
    ):
        assert anonymous.post("/api/tickets", json={}, headers=headers).status_code == 403
    assert {k[:3]: n for k, n in real_door.services["origin_watch"].counts.items()} == {
        ("unknown", "POST", "/api/tickets"): 3
    }


def test_a_key_a_host_key_a_terminal_login_and_a_session_read_pass_without_an_origin(
    real_door,
) -> None:  # type: ignore[no-untyped-def]
    """CL-642 step 2 touches a person's SESSION write only: every other road without an Origin is answered as before and is not counted (an agent key's write is in the
    test above): the crewhub lead's ADMIN-scope key (`crewhub accounts check`), a HOST key (its own pane channel), the owner's TERMINAL LOGIN (`crewhub logout`) and the
    owner's session READING."""
    real_door.services.pop("origin_watch", None)
    owner = real_door.session(OWNER_ID, "admin")
    admin_key = real_door.key("loop-lead", "lead", scope="admin")
    host = real_door.host_key("lab")
    login = real_door.login(owner)
    checked = admin_key.put(
        "/api/claude-accounts/1/check", json={"state": "signed_in", "orgKey": "a" * 12}
    )
    assert checked.status_code == 200, checked.text[:120]
    polled = host.post(f"/api/hosts/{host.host_id}/pane-work", json={"boot": "abcdefgh12"})
    assert polled.status_code == 200, polled.text[:120]
    assert owner.get("/api/projects/crewhub-loops").status_code == 200
    assert login.post("/api/cli-logins/me/revoke").status_code == 204
    watch = real_door.services.get("origin_watch")
    assert watch is None or watch.counts == {}
