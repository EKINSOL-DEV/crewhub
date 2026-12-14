"""CL-491 A2, line 201 step B: inside a unit's user namespace a KEY folder under the caller's own real home is judged with the home list; every other key
folder gets NO unmapped-owner exception at all (the old secrets root's list is gone). Outside a namespace nothing changes: the strict rule decides alone.

Threat model (as in hostpath): inside the namespace another user's folder shows as the same unmapped owner as root's.
THE ONE INVARIANT of step B: no route refused before is accepted; inside a namespace a key folder outside the caller's own real home is refused.
In memory: a fake file system (stat results only), a fake password-database home, a fake realpath; the real namespace walk; no unit, no key, nothing started.
The old root's list is rebuilt here with a MADE-UP company name (its real path is never written); no assert prints a path."""

import importlib.util
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"
OVER = 65534  # the overflow uid: how a namespace shows every unmapped owner, root and another user alike
ME = os.getuid()
HOME = "/home/u"  # the fake real home (the password database's answer in this test)
WORKDIR = "/work"  # the fake working directory: what `realpath("")` would give
OLD_ROOT = (
    "/etc/" + "examplecorp" + "/secrets/crewhub-loops"
)  # the old secrets root's SHAPE, with a made-up company name
OLD_LIST = (
    "/",
    "/etc",
    "/etc/examplecorp",
    "/etc/examplecorp/secrets",
    OLD_ROOT,
)  # what line 201 listed, in that shape


def _host() -> Any:
    sys.path.insert(0, str(CLIENTS))
    try:
        spec = importlib.util.spec_from_file_location(
            "crewhub_host_key_route_b", CLIENTS / "crewhub_host.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(CLIENTS))


@pytest.fixture(scope="module")
def host() -> Any:
    return _host()


def fake_realpath(path: str) -> str:
    """`realpath` on the FAKE tree only: the one link resolves to another user's folder; the empty string is the working directory."""
    if path == "":
        return WORKDIR
    norm = os.path.normpath(path)
    if norm == "/rootlink" or norm.startswith("/rootlink/"):  # a home that is a LINK to the root
        return "/" + norm[len("/rootlink/") :] if norm != "/rootlink" else "/"
    link = HOME + "/keys-link"
    if norm == link or norm.startswith(link + "/"):
        return "/home/v/.config/crewhub-loops/secrets" + norm[len(link) :]
    return norm


def _directory(uid: int, mode: int = 0o755) -> Any:
    return SimpleNamespace(st_mode=stat.S_IFDIR | mode, st_uid=uid)


def _world() -> dict[str, Any]:
    """Every directory of every route, owner and mode as a namespace shows them; one link."""
    world: dict[str, Any] = {"/": _directory(OVER)}
    parts = OLD_ROOT.strip("/").split("/")
    for i in range(
        1, len(parts) + 1
    ):  # the old root and its parents: root's above, the key folder the user's own (700)
        world["/" + "/".join(parts[:i])] = (
            _directory(ME, 0o700) if i == len(parts) else _directory(OVER)
        )
    world.update(
        {
            "/home": _directory(OVER),
            HOME: _directory(ME, 0o700),
            HOME + "/.config": _directory(ME, 0o700),
            HOME + "/.config/crewhub-loops": _directory(ME, 0o700),
            HOME + "/.config/crewhub-loops/secrets": _directory(ME, 0o700),
            "/home/v": _directory(OVER, 0o700),
            "/home/v/.config": _directory(OVER, 0o700),
            "/home/v/.config/crewhub-loops": _directory(OVER, 0o700),
            "/home/v/.config/crewhub-loops/secrets": _directory(OVER, 0o700),
            "/etc/other": _directory(OVER),
            "/etc/other/keys": _directory(OVER, 0o700),
            "/tmp": _directory(OVER, 0o1777),
            "/tmp/keys": _directory(ME, 0o700),
            WORKDIR: _directory(OVER),
            WORKDIR + "/keys": _directory(ME, 0o700),
            HOME + "/keys-link": SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=ME),
        }
    )
    return world


ROUTES = {  # (route, accepted on main 9262e6e7 = step A, accepted after step B), inside a user namespace
    "the old secrets root": (OLD_ROOT, True, False),
    "the config folder under the real home": (HOME + "/.config/crewhub-loops/secrets", True, True),
    "another user's home": ("/home/v/.config/crewhub-loops/secrets", False, False),
    "a folder under /etc outside the old list": ("/etc/other/keys", False, False),
    "a folder under /tmp": ("/tmp/keys", False, False),
    "a link under the home to another user's folder": (HOME + "/keys-link", False, False),
    "a folder under the working directory": (WORKDIR + "/keys", False, False),
}


def _before(host: Any, path: str) -> tuple[str, ...]:
    """Step A's choice, as on main 9262e6e7: the home list under the real home, else the old root's list (rebuilt in its shape)."""
    after = host.key_route_dirs(Path(path), realpath=fake_realpath)
    return after if after else OLD_LIST


def _accepted(host: Any, world: dict[str, Any], path: str, dirs: tuple[str, ...]) -> bool:
    def lstat(p: Any) -> Any:
        found = world.get(str(p))
        if found is None:
            raise FileNotFoundError(str(p))
        return found

    try:
        host.hostpath.check_route_in_user_namespace(
            Path(path),
            dirs,
            include_self=True,
            lstat=lstat,
            overflow=OVER,
            readlink=lambda _p: "/home/v/.config/crewhub-loops/secrets",
        )
    except host.hostpath.Refused:
        return False
    return True


@pytest.mark.parametrize("route", list(ROUTES))
def test_inside_a_namespace_step_b_is_never_wider_and_narrower_only_outside_the_home(
    host: Any, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=HOME))
    path, expected_before, expected_after = ROUTES[route]
    world = _world()
    before = _accepted(host, world, path, _before(host, path))
    after = _accepted(host, world, path, host.key_route_dirs(Path(path), realpath=fake_realpath))
    assert (before, after) == (expected_before, expected_after)
    assert not (after and not before), "a route refused before is accepted"  # 1. NOT WIDER
    narrower = before and not after
    outside_home = not path.startswith(HOME + "/") or path == HOME + "/keys-link"
    assert not narrower or outside_home, (
        "a route under the real home became narrower"
    )  # 2. narrower only outside the home


def test_the_list_is_gone_and_the_choice_is_the_home_list_or_none(
    host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not hasattr(host.hostpath, "SECRETS_USERNS_DIRS")
    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=HOME))
    choose = lambda path: host.key_route_dirs(Path(path), realpath=fake_realpath)  # noqa: E731
    assert choose(HOME + "/.config/crewhub-loops/secrets") == host.hostpath.HOME_USERNS_DIRS
    assert choose(OLD_ROOT) == ()
    assert choose(HOME) == ()  # the home itself is not "under" it
    assert choose("/home/user2/keys") == ()  # whole components
    assert choose(HOME + "/keys-link") == ()  # a link under the home that points outside it
    monkeypatch.setenv(
        "HOME", "/home/v"
    )  # the home comes from the password database, never from $HOME
    assert choose("/home/v/keys") == ()


@pytest.mark.parametrize(
    "home",
    ["", "u", "./home/u", "/home/../home/u", "/home/./u", None],
    ids=["empty", "relative", "dot-relative", "dot-dot", "dot", "no-entry"],
)
def test_a_home_that_cannot_be_taken_at_its_word_gives_no_exception(
    host: Any, monkeypatch: pytest.MonkeyPatch, home: str | None
) -> None:
    def lookup(_uid: int) -> Any:
        if home is None:
            raise KeyError("getpwuid(): uid not found")
        return SimpleNamespace(pw_dir=home)

    monkeypatch.setattr(host.pwd, "getpwuid", lookup)
    assert host.key_route_dirs(Path(WORKDIR + "/keys"), realpath=fake_realpath) == ()
    assert (
        host.key_route_dirs(Path(HOME + "/.config/crewhub-loops/secrets"), realpath=fake_realpath)
        == ()
    )


def _read_refusal(
    host: Any,
    monkeypatch: pytest.MonkeyPatch,
    namespace: bool,
    dirs: tuple[str, ...],
    unmapped: bool = False,
) -> str:
    """`read_agent_key_file` with the route check refusing (its own sentence "THE-RULE'S-OWN"): what the person reads, and that it is exit 6."""

    def refuse(_path: Any, _dirs: Any, **_: Any) -> None:
        raise (host.hostpath.UnmappedOwner if unmapped else host.hostpath.Refused)("THE-RULE'S-OWN")

    monkeypatch.setattr(host.hostpath, "check_route", refuse)
    monkeypatch.setattr(host.hostpath, "in_user_namespace", lambda: namespace)
    monkeypatch.setattr(host, "key_route_dirs", lambda _folder, **_: dirs)
    with pytest.raises(host.Refused) as refused:
        host.read_agent_key_file(Path("/somewhere/agent-x.key"))
    assert refused.value.code == 6
    return str(refused.value)


def test_the_sentence_for_a_key_outside_the_home_inside_a_namespace(
    host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3. THE SENTENCE: fixed words, exit 6, no path of the machine, never a part of the key; it says where a key belongs, without the old folder."""
    said = _read_refusal(host, monkeypatch, True, (), unmapped=True)
    assert said == host.KEY_OUTSIDE_HOME
    assert "~/.config/crewhub-loops/secrets" in said
    assert "/etc" not in said
    assert "/somewhere" not in said


@pytest.mark.parametrize(
    ("namespace", "dirs"),
    [(False, ()), (False, ("/", "/home")), (True, ("/", "/home"))],
    ids=["outside-no-list", "outside-home-list", "inside-home-list"],
)
def test_every_other_refusal_keeps_todays_sentence(
    host: Any, monkeypatch: pytest.MonkeyPatch, namespace: bool, dirs: tuple[str, ...]
) -> None:
    """Outside a namespace (the strict rule decides alone, as today) and under the home: today's sentence, word for word."""
    assert _read_refusal(host, monkeypatch, namespace, dirs) == "THE-RULE'S-OWN"


def _through_the_walk(
    host: Any, monkeypatch: pytest.MonkeyPatch, world: dict[str, Any], key: str, home: str
) -> str:
    """`read_agent_key_file` with the REAL namespace walk on a fake tree (a namespace, the given home, the real choice with the fake realpath)."""

    def lstat(p: Any) -> Any:
        found = world.get(str(p))
        if found is None:
            raise FileNotFoundError(str(p))
        return found

    walk = host.hostpath.check_route_in_user_namespace
    choose = host.key_route_dirs
    monkeypatch.setattr(
        host.hostpath,
        "check_route",
        lambda path, dirs, include_self=True: walk(
            path, dirs, include_self=include_self, lstat=lstat, overflow=OVER
        ),
    )
    monkeypatch.setattr(host.hostpath, "in_user_namespace", lambda: True)
    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=home))
    monkeypatch.setattr(
        host, "key_route_dirs", lambda folder, **_: choose(folder, realpath=fake_realpath)
    )
    with pytest.raises(host.Refused) as refused:
        host.read_agent_key_file(Path(key))
    assert refused.value.code == 6
    return str(refused.value)


def _etc_home_world(home: str) -> dict[str, Any]:
    world = {"/": _directory(OVER), "/etc": _directory(OVER)}
    resolved = os.path.normpath(home)
    world[resolved] = _directory(ME, 0o700)
    for sub in ("/.config", "/.config/crewhub-loops", "/.config/crewhub-loops/secrets"):
        world[resolved + sub] = _directory(ME, 0o700)
    return world


@pytest.mark.parametrize(
    ("home", "on_main"),
    [("/etc/u", False), ("/etc/./u", True)],
    ids=["etc-home", "etc-home-with-a-dot-part"],
)
def test_a_home_under_etc_on_main_and_after(
    host: Any, monkeypatch: pytest.MonkeyPatch, home: str, on_main: bool
) -> None:
    """Round 1 (P1), the lead's reading checked on MAIN's choice (step A, 9262e6e7, rebuilt): a NORMAL home under /etc (/etc/u) is refused on main too (the
    home list does not hold /etc); the SAME home spelled with a dot part (/etc/./u) was accepted on main only through the old list's fallback. After: both refused."""
    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=home))
    world = _etc_home_world(home)
    key_folder = os.path.normpath(home) + "/.config/crewhub-loops/secrets"
    before = _accepted(host, world, key_folder, _before(host, key_folder))
    after = _accepted(
        host, world, key_folder, host.key_route_dirs(Path(key_folder), realpath=fake_realpath)
    )
    assert (before, after) == (on_main, False)


def test_the_dot_home_under_etc_is_refused_with_the_sentence(
    host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 1 (P1) pinned: the narrower case (a home the password database spells with a dot part, under /etc): refused now, with the sentence."""
    world = _etc_home_world("/etc/./u")
    said = _through_the_walk(
        host, monkeypatch, world, "/etc/u/.config/crewhub-loops/secrets/agent-x.key", "/etc/./u"
    )
    assert said == host.KEY_OUTSIDE_HOME


@pytest.mark.parametrize(
    ("world", "sentence"),
    [
        (
            {"/": _directory(0), "/keys": _directory(ME, 0o777)},
            "main's",
        ),  # mapped owners, a WRITABLE key directory: main's own words
        (
            {"/": _directory(OVER), "/keys": _directory(ME, 0o700)},
            "new",
        ),  # an unmapped owner outside the home: the new sentence
        (
            {"/": _directory(0), "/opt": _directory(OVER), "/opt/keys": _directory(ME, 0o777)},
            "new",
        ),  # both on one route: the unmapped /opt comes first
    ],
    ids=["writable-directory", "unmapped-owner", "both-the-first-failing-directory-wins"],
)
def test_the_sentence_only_for_an_unmapped_owner(
    host: Any, monkeypatch: pytest.MonkeyPatch, world: dict[str, Any], sentence: str
) -> None:
    """Round 1 (P3): the new sentence ONLY when the reason is an unmapped owner; every other refusal keeps main's words. The walk goes from / down: the
    FIRST failing directory decides, as on main (and within one directory the unmapped-owner test comes before the mode test)."""
    key = ("/opt/keys" if "/opt" in world else "/keys") + "/agent-x.key"
    said = _through_the_walk(host, monkeypatch, world, key, HOME)
    if sentence == "new":
        assert said == host.KEY_OUTSIDE_HOME
    else:
        assert said != host.KEY_OUTSIDE_HOME
        assert "writable by group or others" in said


@pytest.mark.parametrize(
    "home", ["/", "/rootlink"], ids=["home-is-the-root", "home-is-a-link-to-the-root"]
)
def test_a_home_that_is_the_root_has_no_accepted_key_folder_inside_a_namespace(
    host: Any, monkeypatch: pytest.MonkeyPatch, home: str
) -> None:
    """Review round 2: a caller whose home IS the root (or a link to it): step A counted no folder as under such a home, so every key folder of such a caller
    is OUTSIDE the real home and gets no exception: a caller-owned key folder under an unmapped root, inside a namespace, is refused with the sentence (exit 6)."""
    world = {"/": _directory(OVER), "/keys": _directory(ME, 0o700)}
    said = _through_the_walk(host, monkeypatch, world, "/keys/agent-x.key", home)
    assert said == host.KEY_OUTSIDE_HOME


@pytest.mark.parametrize(
    "home", ["/", "/rootlink"], ids=["home-is-the-root", "home-is-a-link-to-the-root"]
)
def test_a_home_that_is_the_root_outside_a_namespace_reads_as_main(
    host: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home: str
) -> None:
    """Review round 2: the same two homes OUTSIDE a namespace: the strict rule decides alone, no list is ever reached, the key is read as on main.
    The strict rule is faked to accept; the namespace walk would fail the row if it were ever called. The key is made here (never a real one)."""
    import secrets as secrets_module

    key = "chl_" + secrets_module.token_urlsafe(32)
    folder = tmp_path / "keys"
    folder.mkdir(mode=0o700)
    path = folder / "agent-x.key"
    path.write_text(key + "\n")
    path.chmod(0o400)

    def no_walk(*_: Any, **__: Any) -> None:
        raise AssertionError("the namespace walk was reached outside a namespace")

    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=home))
    monkeypatch.setattr(host.hostpath, "in_user_namespace", lambda: False)
    monkeypatch.setattr(host.hostpath, "check_ancestry", lambda _path: None)
    monkeypatch.setattr(
        host, "_key_dir_rule", lambda _name, _info: None
    )  # CL-757: pytest's folder lies under the sticky /tmp, which the key reading now refuses (its own rows)
    monkeypatch.setattr(host.hostpath, "check_route_in_user_namespace", no_walk)
    assert host.read_agent_key_file(path) == key
