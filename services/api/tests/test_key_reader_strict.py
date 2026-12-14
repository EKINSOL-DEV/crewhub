"""CL-757: the host units' key reader (`read_agent_key_file`) reads through `hostpath.read_private` AFTER the route check, closing four gaps:
a shared (sticky, writable) folder on the way, a link in any part, a hard-linked key file, and a file larger than a key and its line end.
Threat model: honest mistakes. THE ONE INVARIANT: every key file a released writer makes (gen-agent-key.sh: the token alone, 0400, one link, in a folder
under the home) is read as before; each of the four mistakes is refused with fixed words, exit 6, no path, never a part of the key.

IN MEMORY, nothing disabled (review round 1): a fake file system stands in for `os` inside `hostpath` only (lstat, open relative to a descriptor, fstat,
read, close, readlink), so the WHOLE reader runs: step B's route check, then `read_private`, then the folder rule. The few ON-DISK rows test only what
the kernel itself answers (a real link refused by O_NOFOLLOW, a real hard link's count, a real linked home, a real sticky folder for another caller):
they set the route check aside, and the folder rule where pytest's own folders may lie under /tmp. Keys are made in the test; no real key."""

import errno
import importlib.util
import os
import secrets
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"
ME = os.getuid()
OVER = 65534  # the overflow uid: how a user namespace shows every unmapped owner, root included
HOME = "/home/u"
SECRETS = HOME + "/.config/crewhub-loops/secrets"
KEY = SECRETS + "/agent-x.key"


@pytest.fixture(scope="module")
def host() -> Any:
    sys.path.insert(0, str(CLIENTS))
    try:
        spec = importlib.util.spec_from_file_location(
            "crewhub_host_key_strict", CLIENTS / "crewhub_host.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(CLIENTS))


def _token() -> str:
    return "chl_" + secrets.token_urlsafe(32)


# -- the fake file system (in memory) ---------------------------------------------------------------------------------------------------------------


def _d(uid: int, mode: int = 0o700) -> tuple[Any, ...]:
    return ("d", uid, mode)


def _f(content: str, uid: int = ME, mode: int = 0o400, links: int = 1) -> tuple[Any, ...]:
    return ("f", uid, mode, content.encode(), links)


def _l(target: str, uid: int = ME) -> tuple[Any, ...]:
    return ("l", uid, target)


class _Node:
    """One file-system OBJECT (a folder, a file or a link); a folder holds its entries by name. A swap replaces an entry in its folder; an open handle keeps
    the object it opened (as the kernel does)."""

    def __init__(self, entry: tuple[Any, ...]) -> None:
        self.kind, self.uid = entry[0], entry[1]
        self.mode = entry[2] if self.kind != "l" else 0o777
        self.data: bytes = entry[3] if self.kind == "f" else b""
        self.links: int = entry[4] if self.kind == "f" else (2 if self.kind == "d" else 1)
        self.target: str = str(entry[2]) if self.kind == "l" else ""
        self.children: dict[str, _Node] = {}

    def stat(self) -> os.stat_result:
        kind = {"d": stat.S_IFDIR, "f": stat.S_IFREG, "l": stat.S_IFLNK}[self.kind]
        size = len(self.data) if self.kind == "f" else len(self.target)
        return os.stat_result(
            (kind | self.mode, id(self), 1, self.links, self.uid, self.uid, size, 0, 0, 0)
        )


class FakeOS:
    """`os` for `hostpath` on a tree of OBJECTS built from {path: entry} (review round 2): an open returns a handle bound to the object it opened; fstat,
    read and a descriptor-relative open act on THAT object, whatever the tree says by name afterwards. Anything else is the real `os`. Counts how many
    descriptors are open at once; `on_open(fs, path)` runs after each open (a row may swap an entry there)."""

    def __init__(self, tree: dict[str, tuple[Any, ...]]) -> None:
        self.root = _Node(tree["/"])
        for path in sorted((p for p in tree if p != "/"), key=lambda p: p.count("/")):
            self._parent(path).children[os.path.basename(path)] = _Node(tree[path])
        self.handles: dict[int, tuple[_Node, str]] = {}
        self.next, self.most, self.opened, self.on_open = 1000, 0, [], None

    @property
    def fds(self) -> dict[int, tuple[_Node, str]]:
        return self.handles

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)

    def _parent(self, path: str) -> "_Node":
        node, _here = self._find(os.path.dirname(path), None, follow_last=True)
        return node

    def swap(self, path: str, entry: tuple[Any, ...]) -> None:
        """Replace the entry at `path` in its folder by a NEW object (what was opened before keeps its object)."""
        self._parent(path).children[os.path.basename(path)] = _Node(entry)

    def _find(
        self, path: Any, dir_fd: int | None, follow_last: bool, depth: int = 0
    ) -> tuple["_Node", str]:
        if depth > 40:
            raise OSError(errno.ELOOP, "fake: too many links")
        text = os.fspath(path)
        node, here = (
            (self.root, "/") if text.startswith("/") or dir_fd is None else self.handles[dir_fd]
        )
        parts = [part for part in text.split("/") if part not in ("", ".")]
        for at, part in enumerate(parts):
            if node.kind != "d":
                raise NotADirectoryError(errno.ENOTDIR, "fake: not a folder")
            child = node.children.get(part)
            if child is None:
                raise FileNotFoundError(errno.ENOENT, "fake: not there")
            here = os.path.join(here, part)
            if child.kind == "l" and (at < len(parts) - 1 or follow_last):
                target = (
                    child.target
                    if child.target.startswith("/")
                    else os.path.join(os.path.dirname(here), child.target)
                )
                node, here = self._find(target, None, True, depth + 1)
            else:
                node = child
        return node, here

    def lstat(self, path: Any, *, dir_fd: int | None = None) -> os.stat_result:
        return self._find(path, dir_fd, follow_last=False)[0].stat()

    def readlink(self, path: Any, *, dir_fd: int | None = None) -> str:
        node = self._find(path, dir_fd, follow_last=False)[0]
        assert node.kind == "l"
        return node.target

    def open(self, path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        node, here = self._find(path, dir_fd, follow_last=False)
        if node.kind == "l":
            if flags & os.O_NOFOLLOW:
                raise OSError(errno.ELOOP, "fake: a link")
            node, here = self._find(path, dir_fd, follow_last=True)
        if flags & os.O_DIRECTORY and node.kind != "d":
            raise NotADirectoryError(errno.ENOTDIR, "fake: not a folder")
        self.next += 1
        self.handles[self.next] = (node, here)
        self.opened.append(here)
        self.most = max(self.most, len(self.handles))
        if self.on_open is not None:
            self.on_open(self, here)
        return self.next

    def fstat(self, fd: int) -> os.stat_result:
        return self.handles[fd][0].stat()

    def read(self, fd: int, limit: int) -> bytes:
        return self.handles[fd][0].data[:limit]

    def close(self, fd: int) -> None:
        del self.handles[fd]


def _home_tree(content: str, **changes: tuple[Any, ...]) -> dict[str, tuple[Any, ...]]:
    """`/` and `/home` root's, the home and the key folders the caller's (0700), the key as gen-agent-key.sh writes it; `changes` replace or add entries."""
    tree = {
        "/": _d(0, 0o755),
        "/home": _d(0, 0o755),
        HOME: _d(ME),
        HOME + "/.config": _d(ME),
        HOME + "/.config/crewhub-loops": _d(ME),
        SECRETS: _d(ME),
        KEY: _f(content),
    }
    tree.update({path.replace("~", HOME): entry for path, entry in changes.items()})
    return tree


def _same(path: str) -> str:
    """The fake tree's realpath: no link resolves (a row with a linked home passes its own)."""
    return os.path.normpath(path) or "/"


@pytest.fixture
def fake(host: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Installs a fake tree and runs the WHOLE reader on it: `run(tree, key=KEY, namespace=False, realpath=_same)` -> (the key, None) or (None, the refusal)."""
    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=HOME))
    monkeypatch.setattr(host.hostpath, "overflow_uid", lambda *_a, **_k: OVER)

    def run(
        tree: dict[str, tuple[Any, ...]],
        key: str = KEY,
        namespace: bool = False,
        realpath: Any = _same,
        prepare: Any = None,
    ) -> tuple[str | None, Any]:
        fs = FakeOS(tree)
        if prepare is not None:
            prepare(fs)
        monkeypatch.setattr(host.hostpath, "os", fs)
        monkeypatch.setattr(host.hostpath, "in_user_namespace", lambda *_a, **_k: namespace)
        run.fs = fs  # type: ignore[attr-defined]
        try:
            return host.read_agent_key_file(Path(key), realpath=realpath), None
        except host.Refused as refused:
            return None, refused  # `_said` checks exit 6

    return run


def _said(refused: Any) -> str:
    assert refused is not None and refused.code == 6
    return str(refused)


# -- the whole reader in memory, nothing disabled ---------------------------------------------------------------------------------------------------


def test_a_key_as_the_writer_makes_it_is_read(fake: Any) -> None:
    """Senders first: gen-agent-key.sh's key (the token alone, 0400, one link, a folder under the home, mode 0700): the same key comes back."""
    token = _token()
    assert fake(_home_tree(token)) == (token, None)


@pytest.mark.parametrize(
    ("tail", "read"),
    [
        ("", True),
        ("\n", True),
        ("\r\n", True),
        ("\n" + "x" * 200, False),
        ("\n" + " " * 100, False),
    ],
    ids=[
        "the-token-alone",
        "a-line-end",
        "a-windows-line-end",
        "text-after-the-token",
        "blank-padding-after-the-token",
    ],
)
def test_4_more_than_a_key_and_its_line_end_is_refused(
    host: Any, fake: Any, tail: str, read: bool
) -> None:
    """Gap 4: main read the first 129 bytes, so a valid token followed by anything passed; now a file larger than a key and a line end is refused."""
    token = _token()
    got, refused = fake(_home_tree(token + tail))
    assert (got == token) if read else (_said(refused) == host.KEY_TOO_BIG)


def test_4_the_longest_key_with_a_line_end_is_read(host: Any, fake: Any) -> None:
    token = "k" * host.DEPLOY_KEY_MAX
    assert fake(_home_tree(token + "\r\n")) == (token, None)


def test_1_a_shared_sticky_key_folder_is_refused(host: Any, fake: Any) -> None:
    """Gap 1: the route check passes a sticky folder writable by all (the shared rule); the reading refuses it."""
    _got, refused = fake(_home_tree(_token(), **{SECRETS: _d(ME, 0o1777)}))
    assert _said(refused) == host.KEY_SHARED_FOLDER


def test_2_a_link_in_a_part_of_the_path_is_refused(host: Any, fake: Any) -> None:
    """Gap 2: `.config` is a link of the caller's to a real folder: the route check follows it and passes; the reading refuses it."""
    token = _token()
    tree = {
        "/": _d(0, 0o755),
        "/home": _d(0, 0o755),
        HOME: _d(ME),
        HOME + "/.config": _l(HOME + "/real"),
        HOME + "/real": _d(ME),
        HOME + "/real/crewhub-loops": _d(ME),
        HOME + "/real/crewhub-loops/secrets": _d(ME),
        HOME + "/real/crewhub-loops/secrets/agent-x.key": _f(token),
    }
    _got, refused = fake(tree)
    assert _said(refused) == host.KEY_LINK
    assert fake(tree, key=HOME + "/real/crewhub-loops/secrets/agent-x.key") == (token, None)


def test_3_a_hard_linked_key_is_refused(host: Any, fake: Any) -> None:
    _got, refused = fake(_home_tree(_token(), **{KEY: _f(_token(), links=2)}))
    assert _said(refused) == host.KEY_HARD_LINK


def test_step_b_a_writable_folder_keeps_main_s_words(host: Any, fake: Any) -> None:
    """Outside a namespace the strict rule refuses a folder writable by others (not sticky) FIRST, with main's own words, as before."""
    _got, refused = fake(_home_tree(_token(), **{SECRETS: _d(ME, 0o777)}))
    assert "writable by group or others" in _said(refused) and str(refused) not in (
        host.KEY_SHARED_FOLDER,
        host.KEY_OUTSIDE_HOME,
    )


def test_step_b_inside_a_namespace_a_key_under_the_home_is_read(fake: Any) -> None:
    """Step B unchanged: root's folders show as the overflow uid; under the real home the home list takes them for root's: read."""
    token = _token()
    assert fake(
        _home_tree(token, **{"/": _d(OVER, 0o755), "/home": _d(OVER, 0o755)}), namespace=True
    ) == (token, None)


def test_step_b_inside_a_namespace_a_key_outside_the_home_gets_its_sentence(
    host: Any, fake: Any
) -> None:
    tree = {
        "/": _d(OVER, 0o755),
        "/srv": _d(OVER, 0o755),
        "/srv/keys": _d(ME),
        "/srv/keys/agent-x.key": _f(_token()),
    }
    _got, refused = fake(tree, key="/srv/keys/agent-x.key", namespace=True)
    assert _said(refused) == host.KEY_OUTSIDE_HOME


def test_step_b_inside_a_namespace_another_reason_keeps_main_s_words(host: Any, fake: Any) -> None:
    tree = {"/": _d(0, 0o755), "/keys": _d(ME, 0o777), "/keys/agent-x.key": _f(_token())}
    _got, refused = fake(tree, key="/keys/agent-x.key", namespace=True)
    assert "writable by group or others" in _said(refused) and str(refused) != host.KEY_OUTSIDE_HOME


def _linked_home(token: str, other: str) -> dict[str, tuple[Any, ...]]:
    """`/home` is root's link to `/var/home`; the key lives under `/var/home/u`; another key under `/elsewhere/u` (where a retargeted link would lead)."""
    tree: dict[str, tuple[Any, ...]] = {
        "/": _d(0, 0o755),
        "/home": _l("/var/home", uid=0),
        "/var": _d(0, 0o755),
        "/var/home": _d(0, 0o755),
        "/elsewhere": _d(0, 0o755),
    }
    for base, content in (("/var/home/u", token), ("/elsewhere/u", other)):
        for sub in ("", "/.config", "/.config/crewhub-loops", "/.config/crewhub-loops/secrets"):
            tree[base + sub] = _d(ME)
        tree[base + "/.config/crewhub-loops/secrets/agent-x.key"] = _f(content)
    return tree


def test_a_key_under_a_home_named_through_a_link_is_read(fake: Any) -> None:
    """The coordinator's word: a home the password database names through a link is read resolved, as step A takes it."""
    token = _token()
    assert fake(_linked_home(token, _token()), realpath=_resolve) == (token, None)


def test_the_home_is_resolved_once_and_that_path_is_judged_and_read(
    host: Any, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 1 (P2): a resolver that answers differently the second time (a link retargeted between two looks). The FIRST answer is used for
    the route check AND for the read: the key under /var/home/u comes back, the one under /elsewhere/u is never opened."""
    token, other = _token(), _token()
    asked: dict[str, int] = {}

    def flipping(p: str) -> str:
        asked[p] = asked.get(p, 0) + 1
        base = "/var/home/u" if asked[p] == 1 else "/elsewhere/u"
        return base + p[len(HOME) :] if p == HOME or p.startswith(HOME + "/") else _same(p)

    judged: list[str] = []
    real_check = host.hostpath.check_route
    monkeypatch.setattr(
        host.hostpath,
        "check_route",
        lambda path, dirs, include_self=True: (
            judged.append(str(path)),
            real_check(path, dirs, include_self=include_self),
        )[1],
    )
    assert fake(_linked_home(token, other), realpath=flipping) == (token, None)
    assert judged == [
        SECRETS,
        "/var/home/u/.config/crewhub-loops/secrets",
    ]  # r2: the route as written (as main), then the resolved one
    assert not [p for p in fake.fs.opened if p.startswith("/elsewhere")]
    assert all(n == 1 for n in asked.values())


def test_a_deep_key_holds_at_most_two_folders_and_the_file(fake: Any) -> None:
    """Review round 1 (P2): the reading closes the folder above once the next is open and judged: a key 40 folders deep is read with at most three
    descriptors open at once (main's open-by-path held one; holding every ancestor would have held 41)."""
    token = _token()
    tree = {"/": _d(0, 0o755), "/home": _d(0, 0o755), HOME: _d(ME)}
    deep = HOME
    for n in range(40):
        deep += f"/d{n}"
        tree[deep] = _d(ME)
    tree[deep + "/agent-x.key"] = _f(token)
    assert fake(tree, key=deep + "/agent-x.key") == (token, None)
    assert fake.fs.most <= 3 and not fake.fs.fds


def test_every_other_caller_of_read_private_gets_the_same_answers(
    host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`check_dir` is optional and closing the folder above changes no answer: without `check_dir`, `read_private` reads under a sticky folder, refuses a
    link with its own sentence and a hard link with its own reason, and leaves no descriptor open."""
    token = _token()
    tree = _home_tree(token, **{SECRETS: _d(ME, 0o1777)})
    fs = FakeOS(tree)
    monkeypatch.setattr(host.hostpath, "os", fs)

    def refuse(reason: str, _os_error: bool) -> Exception:
        return RuntimeError(reason)

    assert host.hostpath.read_private(Path(KEY), SECRETS, (0o400,), 129, refuse) == token.encode()
    fs.swap(KEY, _f(token, links=2))
    with pytest.raises(RuntimeError, match="^more than one link to the file$"):
        host.hostpath.read_private(Path(KEY), SECRETS, (0o400,), 129, refuse)
    fs.swap(HOME + "/.config", _l("/elsewhere"))
    with pytest.raises(RuntimeError, match=r" is a link\. Use a real folder"):
        host.hostpath.read_private(Path(KEY), SECRETS, (0o400,), 129, refuse)
    assert not fs.fds


def _home_link(owner: int, token: str) -> dict[str, tuple[Any, ...]]:
    """The HOME itself (`/home/u`) is a link of `owner`'s to the real home `/var/home/u`, where the key lives."""
    tree: dict[str, tuple[Any, ...]] = {
        "/": _d(0, 0o755),
        "/home": _d(0, 0o755),
        HOME: _l("/var/home/u", uid=owner),
        "/var": _d(0, 0o755),
        "/var/home": _d(0, 0o755),
    }
    for sub in ("", "/.config", "/.config/crewhub-loops", "/.config/crewhub-loops/secrets"):
        tree["/var/home/u" + sub] = _d(ME)
    tree["/var/home/u/.config/crewhub-loops/secrets/agent-x.key"] = _f(token)
    return tree


def test_r2_a_home_link_of_another_user_is_refused_as_on_main(host: Any, fake: Any) -> None:
    """Review round 2 (P1): the route AS WRITTEN is judged as on main, the home link and its owner included: a home link of ANOTHER user is refused with
    main's own words (it was refused on main; judging only the resolved route had accepted it)."""
    _got, refused = fake(_home_link(4242, _token()), realpath=_resolve)
    assert "is a link that belongs to somebody else" in _said(refused)


@pytest.mark.parametrize("owner", [ME, 0], ids=["the-caller-s-own-home-link", "root-s-home-link"])
def test_r2_a_home_link_of_the_caller_or_root_is_read(fake: Any, owner: int) -> None:
    token = _token()
    assert fake(_home_link(owner, token), realpath=_resolve) == (token, None)


def test_r2_a_foreign_link_in_the_middle_of_the_written_route_is_refused_as_on_main(
    host: Any, fake: Any
) -> None:
    """A link in the middle of the written route is judged as main judges it: another user's link is refused with main's words (the caller's own link
    passes the route check as on main and is then refused by the reading: gap 2)."""
    tree = _home_tree(
        _token(),
        **{
            HOME + "/.config": _l(HOME + "/real", uid=4242),
            HOME + "/real": _d(ME),
            HOME + "/real/crewhub-loops": _d(ME),
            HOME + "/real/crewhub-loops/secrets": _d(ME),
        },
    )
    _got, refused = fake(tree)
    assert "is a link that belongs to somebody else" in _said(refused)


def _elsewhere(tree: dict[str, tuple[Any, ...]], other: str) -> dict[str, tuple[Any, ...]]:
    tree.update(
        {
            "/elsewhere": _d(ME),
            "/elsewhere/secrets": _d(ME),
            "/elsewhere/secrets/agent-x.key": _f(other),
        }
    )
    return tree


def test_r2_a_folder_swapped_for_a_link_after_the_route_check_is_refused(
    host: Any, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 2 (P2), a replacement: the key folder passes the route check, then is SWAPPED for a link to another folder holding another key,
    before the reading: the reading meets the link and refuses (the other key is never opened)."""
    other = _token()
    real_check = host.hostpath.check_route
    holder: dict[str, Any] = {}

    def check_then_swap(path: Any, dirs: Any, include_self: bool = True) -> None:
        real_check(path, dirs, include_self=include_self)
        holder["fs"].swap(SECRETS, _l("/elsewhere/secrets"))

    monkeypatch.setattr(host.hostpath, "check_route", check_then_swap)
    _got, refused = fake(
        _elsewhere(_home_tree(_token()), other), prepare=lambda fs: holder.update(fs=fs)
    )
    assert _said(refused) == host.KEY_LINK
    assert not [p for p in holder["fs"].opened if p.startswith("/elsewhere")]


def test_r2_a_folder_swapped_after_the_reading_opened_it_keeps_the_opened_folder(fake: Any) -> None:
    """Review round 2 (P2), the other replacement: the key folder is swapped for a link to another folder AFTER the reading opened it: the reading goes
    on in the folder it HOLDS (by its descriptor) and returns the key that was there; the link and the other key are never followed."""
    token, other = _token(), _token()

    def swap_on_open(fs: Any, here: str) -> None:
        if here == SECRETS:
            fs.swap(SECRETS, _l("/elsewhere/secrets"))

    assert fake(
        _elsewhere(_home_tree(token), other),
        prepare=lambda fs: setattr(fs, "on_open", swap_on_open),
    ) == (token, None)
    assert not [p for p in fake.fs.opened if p.startswith("/elsewhere")]


# -- the folder rule and the home rule as functions -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "refused"),
    [
        (0o41777, True),
        (0o40777, True),
        (0o40775, True),
        (0o40755, False),
        (0o41755, False),
        (0o40700, False),
    ],
    ids=[
        "sticky-writable-by-all",
        "writable-by-all",
        "writable-by-group",
        "ordinary",
        "sticky-not-writable",
        "private",
    ],
)
def test_1_a_folder_others_can_write_is_refused_sticky_or_not(
    host: Any, mode: int, refused: bool
) -> None:
    info = SimpleNamespace(st_mode=mode, st_uid=ME)
    if refused:
        with pytest.raises(host.Refused) as said:
            host._key_dir_rule("/somewhere", info)
        assert str(said.value) == host.KEY_SHARED_FOLDER
    else:
        host._key_dir_rule("/somewhere", info)


def test_1_the_shared_rules_keep_their_sticky_exception(host: Any) -> None:
    """The installer's rule still accepts a sticky folder (only the key reading is stricter)."""
    host.hostpath.strict_directory_rule("/tmp", SimpleNamespace(st_mode=0o41777, st_uid=0))


def _resolve(path: str) -> str:
    return (
        "/var/home/u" + path[len(HOME) :] if path == HOME or path.startswith(HOME + "/") else path
    )


@pytest.mark.parametrize(
    ("home", "given", "read_by"),
    [
        (HOME, KEY, "/var/home/u/.config/crewhub-loops/secrets/agent-x.key"),
        (HOME, "/srv/keys/agent-x.key", "/srv/keys/agent-x.key"),
        (HOME, HOME, HOME),
        (HOME + "/", HOME + "/k/agent-x.key", "/var/home/u/k/agent-x.key"),
        ("/var/home/u", "/var/home/u/k/agent-x.key", "/var/home/u/k/agent-x.key"),
        ("/home/./u", HOME + "/k/agent-x.key", HOME + "/k/agent-x.key"),
        ("relative", HOME + "/k/agent-x.key", HOME + "/k/agent-x.key"),
    ],
    ids=[
        "under-a-linked-home",
        "outside-the-home",
        "the-home-itself",
        "a-trailing-slash",
        "a-home-without-a-link",
        "a-dotted-home-is-no-home",
        "a-relative-home-is-no-home",
    ],
)
def test_key_read_path_takes_only_a_linked_home_resolved(
    host: Any, monkeypatch: pytest.MonkeyPatch, home: str, given: str, read_by: str
) -> None:
    monkeypatch.setattr(host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=home))
    assert host.key_read_path(Path(given), realpath=_resolve) == Path(read_by)


def test_the_four_sentences_name_no_path_and_no_key(host: Any) -> None:
    for said in (host.KEY_SHARED_FOLDER, host.KEY_LINK, host.KEY_HARD_LINK, host.KEY_TOO_BIG):
        assert (
            "chl_" not in said
            and "chh_" not in said
            and "/home" not in said
            and "/run" not in said
            and ".config" not in said
        )


# -- ON DISK: only what the kernel itself answers -----------------------------------------------------------------------------------------------------


@pytest.fixture
def on_disk(host: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The real file system; the route check (its own rows above) and the folder rule (pytest's folders may lie under the sticky /tmp) set aside."""
    monkeypatch.setattr(host.hostpath, "check_route", lambda _path, _dirs, include_self=True: None)
    monkeypatch.setattr(host, "_key_dir_rule", lambda _name, _info: None)
    monkeypatch.setattr(
        host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir="/nonexistent-home-of-the-test")
    )
    return host


def _key(folder: Path, content: str, name: str = "agent-x.key") -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / name
    path.write_text(content)
    path.chmod(0o400)
    return path


def _refused_on_disk(host: Any, path: Path) -> str:
    with pytest.raises(host.Refused) as refused:
        host.read_agent_key_file(path)
    assert refused.value.code == 6
    assert str(path.parent) not in str(refused.value)
    return str(refused.value)


def test_on_disk_the_kernel_refuses_a_real_link_in_an_ancestor(
    on_disk: Any, tmp_path: Path
) -> None:
    token = _token()
    real = _key(tmp_path / "real" / "secrets", token)
    (tmp_path / "alias").symlink_to(tmp_path / "real")
    assert _refused_on_disk(on_disk, tmp_path / "alias" / "secrets" / real.name) == on_disk.KEY_LINK
    assert on_disk.read_agent_key_file(real) == token


def test_on_disk_a_real_hard_link_is_counted(on_disk: Any, tmp_path: Path) -> None:
    path = _key(tmp_path / "secrets", _token())
    os.link(path, tmp_path / "secrets" / "second-name.key")
    assert _refused_on_disk(on_disk, path) == on_disk.KEY_HARD_LINK


def test_on_disk_a_real_linked_home_is_read_and_a_link_below_it_is_not(
    on_disk: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = _token()
    (tmp_path / "var" / "home" / "u").mkdir(parents=True)
    _key(tmp_path / "var" / "home" / "u" / "secrets", token)
    (tmp_path / "home").symlink_to(tmp_path / "var" / "home")
    monkeypatch.setattr(
        on_disk.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(tmp_path / "home" / "u"))
    )
    assert on_disk.read_agent_key_file(tmp_path / "home" / "u" / "secrets" / "agent-x.key") == token
    (tmp_path / "var" / "home" / "u" / "alias").symlink_to(
        tmp_path / "var" / "home" / "u" / "secrets"
    )
    assert (
        _refused_on_disk(on_disk, tmp_path / "home" / "u" / "alias" / "agent-x.key")
        == on_disk.KEY_LINK
    )


def test_on_disk_the_rule_meets_a_real_sticky_folder(
    host: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A real folder like /tmp (sticky, writable by all), made here: the key reading refuses it; `read_private` without `check_dir` reads it as before."""
    monkeypatch.setattr(host.hostpath, "check_route", lambda _path, _dirs, include_self=True: None)
    monkeypatch.setattr(
        host.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir="/nonexistent-home-of-the-test")
    )
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    token = _token()
    path = _key(shared / "secrets", token)
    assert _refused_on_disk(host, path) == host.KEY_SHARED_FOLDER
    assert (
        host.hostpath.read_private(
            path, str(path.parent), (0o400,), 129, lambda reason, _os: RuntimeError(reason)
        )
        == token.encode()
    )
