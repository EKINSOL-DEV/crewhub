"""CL-677: the trusted Origins (`CHL_ALLOWED_ORIGINS`) are plain origins or the start stops. An honest config mistake (`/`, `null`, a path) can never make a
value trusted that a page which is not ours can send, and what loads today still loads (an empty comma-separated field is dropped, as always). In memory:
the settings are built, nothing is started."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from crewhub_loops.api.security import HostOriginGuard
from crewhub_loops.settings import NAMES_NOTHING_ORIGIN, Settings

GOOD = "https://crewhub.example:9443"
# an EXISTING entry, in both forms (a comma-separated field and a JSON string)
REFUSED = [
    "/",  # normalises to empty: today it became "" in the guard's list
    "//",
    "null",  # would trust every opaque origin a browser sends
    "NULL",
    "*",
    "https://crewhub.example/app",  # a path
    "https://crewhub.example?x=1",  # a query
    "https://crewhub.example#top",  # a fragment
    "https://me@crewhub.example",  # a user
    "ftp://crewhub.example",  # another scheme
    "crewhub.example",  # no scheme
    "https://",  # no host
    "https://crewhub.example:99999",  # a port above 65535
    "HTTPS://crewhub.example",  # an upper-case scheme (a browser's Origin never has one)
    "https://*.example",  # a wildcard in the host
    "https://crew hub.example",  # whitespace inside
]
# an explicit empty or blank string: only the JSON form can hold one (the split drops such a field)
REFUSED_JSON = ["", "   "]


def test_an_entry_that_is_not_a_plain_origin_stops_the_start_in_both_forms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    texts = [t for e in REFUSED for t in (f"{GOOD},{e}", json.dumps([GOOD, e]))]
    for text in texts + [json.dumps([GOOD, e]) for e in REFUSED_JSON]:
        monkeypatch.setenv("CHL_ALLOWED_ORIGINS", text)
        with pytest.raises(ValidationError) as refused:
            Settings()
        assert "CHL_ALLOWED_ORIGINS" in str(refused.value), text
    # a URL pasted with a login: the refusal (and so the start-up log) names the setting and the
    # entry with its login hidden; neither the name nor the password is in it, nor pydantic's echo
    pasted = [
        "https://user:pa/ss@host",  # a login with a / in it: never cut as a host
        "https://user:secret@host/path?k=v",
        "user:secret@host",  # no scheme
        "https://" + "user:secret@" * 24 + "host",  # 300 characters, a login many times over
    ]
    for entry in pasted:
        monkeypatch.setenv("CHL_ALLOWED_ORIGINS", json.dumps([GOOD, entry]))
        with pytest.raises(ValidationError) as refused:
            Settings()
        said = str(refused.value)
        assert "CHL_ALLOWED_ORIGINS entry 2" in said, entry
        assert not any(word in said for word in ("user", "pa", "ss", "secret", "k=v")), entry
    monkeypatch.setenv("CHL_ALLOWED_ORIGINS", f"{GOOD},https://user:secret@host/path?k=v")
    with pytest.raises(ValidationError) as cut:
        Settings()
    assert "CHL_ALLOWED_ORIGINS entry 2 (https://***@host...)" in str(cut.value)


def test_plain_origins_load_normalised_as_the_guard_normalises_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What loads today still loads: spaces and trailing slashes go (the guard's own normalising, now ONE helper), and the list holds the normalised
    values, the same set the guard trusts."""
    # `http://127.0.0.1:0`: what the desktop sidecar's tool modes load with (setup code, provision)
    wanted = [
        GOOD,
        "http://127.0.0.1:8091",
        "http://localhost",
        "http://[::1]:8091",
        "http://127.0.0.1:0",
    ]
    for text in (
        f" {GOOD}/ , http://127.0.0.1:8091//,http://localhost,http://[::1]:8091,http://127.0.0.1:0",
        json.dumps(
            [
                f"{GOOD}/",
                "http://127.0.0.1:8091",
                " http://localhost ",
                "http://[::1]:8091",
                "http://127.0.0.1:0",
            ]
        ),
    ):
        monkeypatch.setenv("CHL_ALLOWED_ORIGINS", text)
        loaded = Settings().allowed_origins
        assert loaded == wanted, text
        assert HostOriginGuard(None, hosts=[], origins=loaded).origins == frozenset(wanted)  # type: ignore[arg-type]
    # an empty or blank comma-separated field is dropped, as today: a trailing comma and `a,,b` load
    for text in (f"{GOOD},", f"{GOOD},,http://localhost", f"{GOOD}, ,http://localhost"):
        monkeypatch.setenv("CHL_ALLOWED_ORIGINS", text)
        assert (
            Settings().allowed_origins
            == [GOOD, "http://localhost"][: 1 if text.endswith(",") else 2]
        )
    # unusual but not dangerous shapes load as written: an underscore host, and a trailing dot,
    # which is KEPT (`http://localhost.` stays another origin than `http://localhost`)
    monkeypatch.setenv("CHL_ALLOWED_ORIGINS", "http://crew_hub,http://localhost.,http://localhost")
    assert Settings().allowed_origins == [
        "http://crew_hub",
        "http://localhost.",
        "http://localhost",
    ]
    monkeypatch.setenv("CHL_ALLOWED_ORIGINS", "")
    assert Settings().allowed_origins == []  # a blank setting is no entry, as before


async def _ok(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
    """The app behind the guard: what passes the guard is answered 200."""
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def guarded(hosts: list[str], origins: list[str], base_url: str) -> TestClient:
    return TestClient(HostOriginGuard(_ok, hosts=hosts, origins=origins), base_url=base_url)


def test_a_run_that_sets_nothing_names_no_host_or_origin_of_any_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-491 (the public URL, step 3): the code defaults name no production host. A run that sets nothing (the tests, a dev run) gets
    the hosts localhost, 127.0.0.1 and `api` (the container alias, not a loopback name) and ONE origin no browser can send (port 0).
    The row proves: those three hosts exactly; a host outside them is refused by default and passes once it is configured, as
    production's env file configures its own; a loopback page's origin is refused. `crewhub.example` stands for a configured name."""
    for name in ("CHL_PUBLIC_URL", "CHL_ALLOWED_HOSTS", "CHL_ALLOWED_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    default = Settings()
    # the links' base and the trusted origin are the same origin: they stay consistent
    assert default.public_url == NAMES_NOTHING_ORIGIN == "http://127.0.0.1:0"
    assert default.allowed_origins == [NAMES_NOTHING_ORIGIN]
    assert default.allowed_hosts == ["localhost", "127.0.0.1", "api"]
    hosts, origins = default.allowed_hosts, default.allowed_origins
    # a host that is not loopback: refused by default
    assert guarded(hosts, origins, "https://crewhub.example").get("/").status_code == 403
    loopback = guarded(hosts, origins, "http://127.0.0.1")
    # a loopback page's origin (this host's live web listens on 8091): refused too
    assert loopback.get("/", headers={"origin": "http://127.0.0.1:8091"}).status_code == 403
    # no Origin (a CLI, a server-side call): the host decides, as before
    assert loopback.get("/").status_code == 200
    # a configured name and origin: accepted, as production's are
    configured = Settings(
        allowed_hosts=[*hosts, "crewhub.example"], allowed_origins=["https://crewhub.example"]
    )
    client = guarded(
        configured.allowed_hosts, configured.allowed_origins, "https://crewhub.example"
    )
    assert client.get("/", headers={"origin": "https://crewhub.example"}).status_code == 200
