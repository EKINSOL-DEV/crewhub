"""CL-592.6 B2 + C: the folder-list parser and the approved roots live once in `hostpath.py`; both CLIs keep their names, signatures and results for every input.
A TABLE over the inputs of both, with the expected values written out (they were taken on the code BEFORE the move and the same table passes after it): the agent CLI's
`approved_roots()` (the real path of HOME, nothing else), the deploy host's `approved_roots(layout, env)` (host.toml, fail closed: no root at all on anything invalid), and
`parse_folder_lines` of both (the same lines, the same answers). In memory (a temporary folder for host.toml only)."""

import functools
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"
sys.path.insert(0, str(CLIENTS))
import crewhub_host as host  # noqa: E402


@functools.cache  # the 14k-line script is compiled once for the whole file
def crewhub_cli() -> Any:
    spec = importlib.util.spec_from_file_location(
        "crewhub_cli_roots_under_test", CLIENTS / "crewhub.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------------------------------------- the agent CLI's roots: the real path of HOME, nothing else
def test_the_agent_clis_roots_are_the_real_path_of_home_or_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = crewhub_cli()
    real = Path(os.path.realpath(tmp_path))
    (real / "plain").mkdir()
    (real / "a b").mkdir()
    (real / "a$b").mkdir()
    (real / "link").symlink_to(real / "plain")
    for home, want in (
        (str(real / "plain"), [str(real / "plain")]),
        (str(real / "link"), [str(real / "plain")]),  # a link in HOME is gone: the real path
        (str(real / "a b"), [str(real / "a b")]),  # a space inside a part is the API's syntax
        (str(real / "a$b"), []),  # outside the API's folder syntax: no root at all
        (
            str(real / "missing"),
            [str(real / "missing")],
        ),  # a path that does not exist is not resolved further
        ("/", []),  # not a folder the API takes
    ):
        monkeypatch.setenv("HOME", home)
        assert cli.approved_roots() == want, home
    monkeypatch.setenv("HOME", str(real / "plain"))
    for error in (
        OSError("boom"),
        ValueError("embedded null byte"),
    ):  # a home that cannot be resolved: no root

        def refuse(_path: str, _error: Exception = error) -> str:
            raise _error

        monkeypatch.setattr(os.path, "realpath", refuse)
        assert cli.approved_roots() == []


# ---------------------------------------------------------------------------------------------------------- the deploy host's roots: host.toml, fail closed
def layout(base: Path) -> Any:
    return host.Layout(config=base / "config", data=base / "data", state=base / "state")


def roots_with(base: Path, toml: bytes | str | None, home: str = "/home/ann") -> list[str]:
    lay = layout(base)
    lay.config.mkdir(parents=True, exist_ok=True)
    path = lay.config / "host.toml"
    if path.is_dir():
        path.rmdir()
    if path.exists():
        path.unlink()
    if toml is not None:
        path.write_bytes(toml if isinstance(toml, bytes) else toml.encode())
    return host.approved_roots(lay, {"HOME": home})


SIXTEEN = ", ".join(f'"/srv/r{i}"' for i in range(16))
SEVENTEEN = ", ".join(f'"/srv/r{i}"' for i in range(17))


@pytest.mark.parametrize(
    ("toml", "want"),
    [
        (None, ["/home/ann"]),  # no file: the home
        ('[folders]\napproved_roots = ["/srv/a", "/srv/b c"]\n', ["/srv/a", "/srv/b c"]),
        ("[folders]\napproved_roots = []\n", []),  # an empty list is no root at all, not the home
        (f"[folders]\napproved_roots = [{SIXTEEN}]\n", [f"/srv/r{i}" for i in range(16)]),
        (f"[folders]\napproved_roots = [{SEVENTEEN}]\n", []),  # more than 16: nothing
        ("[other]\nx = 1\n", ["/home/ann"]),  # no [folders]: the home
        ("[folders]\nsomething = 1\n", ["/home/ann"]),  # [folders] without approved_roots: the home
        ("folders = 1\n", []),  # folders is not a table
        ('[folders]\napproved_roots = "/srv/a"\n', []),  # not a list
        ('[folders]\napproved_roots = ["/srv/a/"]\n', []),  # not normalised
        ('[folders]\napproved_roots = ["srv/a"]\n', []),  # not absolute
        ('[folders]\napproved_roots = ["/srv/a$b"]\n', []),  # outside the syntax
        ('[folders]\napproved_roots = ["/srv/a", 5]\n', []),  # a value that is not a string
        ("[folders\n", []),  # not toml
        (b'[folders]\napproved_roots = ["/srv/\xff"]\n', []),  # not utf-8
        (
            b"# " + b"x" * (64 * 1024) + b'\n[folders]\napproved_roots = ["/srv/a"]\n',
            [],
        ),  # larger than 64 KiB: refused, never read in part
    ],
)
def test_the_deploy_hosts_roots_fail_closed_on_anything_invalid(
    tmp_path: Path, toml: bytes | str | None, want: list[str]
) -> None:
    assert roots_with(tmp_path, toml) == want


def test_the_deploy_hosts_roots_for_an_unreadable_file_and_for_odd_homes(tmp_path: Path) -> None:
    lay = layout(tmp_path)
    (lay.config / "host.toml").mkdir(parents=True)  # a host.toml that cannot be read at all
    assert host.approved_roots(lay, {"HOME": "/home/ann"}) == []
    (lay.config / "host.toml").rmdir()
    for home, want in (
        ("/home/ann", ["/home/ann"]),
        ("/home/ann/", []),
        ("/home/a$b", []),
        ("relative", []),
        ("/home/a b", ["/home/a b"]),
    ):
        assert host.approved_roots(lay, {"HOME": home}) == want, (
            home
        )  # no host.toml: the home only when it has the API's syntax and is normalised
    assert host.MAX_APPROVED_ROOTS == 16 and host.MAX_HOST_TOML == 64 * 1024


@pytest.mark.parametrize("home_env", [None, ""], ids=["HOME missing", "HOME empty"])
def test_both_scripts_take_the_users_home_when_home_is_missing_or_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_env: str | None
) -> None:
    """Both read `os.environ.get("HOME") or str(Path.home())`: a missing or empty HOME falls to `Path.home()` (made up here, so no account of the machine is read). The agent CLI resolves it to its real
    path, the deploy host keeps it as it is (and still judges its syntax)."""
    real = Path(os.path.realpath(tmp_path))
    (real / "plain").mkdir()
    (real / "link").symlink_to(real / "plain")
    cli = crewhub_cli()

    def settle(home_dir: Path) -> None:
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls, _home=home_dir: _home))
        if home_env is None:
            monkeypatch.delenv("HOME", raising=False)
        else:
            monkeypatch.setenv("HOME", home_env)

    settle(real / "link")
    assert cli.approved_roots() == [
        str(real / "plain")
    ]  # the made-up home is a link: the agent CLI answers its real path
    lay = layout(tmp_path / "h2")
    env = {} if home_env is None else {"HOME": home_env}
    assert host.approved_roots(lay, env) == [str(real / "link")]  # the host keeps the path as it is
    settle(real / "a$b")
    assert (
        cli.approved_roots() == [] and host.approved_roots(lay, env) == []
    )  # outside the API's folder syntax: no root
    settle(Path("/home/ann"))
    assert host.approved_roots(lay, env) == ["/home/ann"]


# ---------------------------------------------------------------------------------------------------------- the parser: both CLIs, the same answers
LINE = {"project": "shop", "projectRevision": 1, "role": "root", "path": "/home/a/x"}
OTHER = {"project": "shop", "projectRevision": 2, "role": "extra", "path": "/home/a/y"}


def body(*lines: object) -> bytes:
    return json.dumps({"folders": list(lines)}).encode()


PARSER_CASES = [
    (b"not json", None),
    (b"[]", None),  # not an object
    (json.dumps({"folders": "x"}).encode(), None),
    (json.dumps({}).encode(), None),
    (b" " * (64 * 1024 + 1), None),  # over 64 KiB
    (body(*[{**LINE, "path": f"/home/a/p{i}"} for i in range(111)]), None),  # more than 110 lines
    (
        body(*[{**LINE, "path": f"/home/a/p{i}"} for i in range(110)]),
        [{**LINE, "path": f"/home/a/p{i}"} for i in range(110)],
    ),
    (body(LINE, OTHER), [LINE, OTHER]),
    (
        body(LINE, LINE, {**LINE, "role": "extra"}, OTHER),
        [LINE, OTHER],
    ),  # a duplicate (project, path): the first is kept
    (body({**LINE, "extra": 1}), []),  # another key
    (body({"project": "shop", "projectRevision": 1, "role": "root"}), []),  # a key missing
    (body({**LINE, "project": "Shop"}), []),  # not a slug
    (body({**LINE, "projectRevision": 0}), []),
    (body({**LINE, "projectRevision": True}), []),  # a bool is not an int here
    (body({**LINE, "projectRevision": 2**53}), []),
    (body({**LINE, "role": "other"}), []),
    (body({**LINE, "path": "relative"}), []),
    (body({**LINE, "path": "/home/a/x/"}), []),
    (body("a string", 5, None, LINE), [LINE]),  # a line it does not understand is dropped
    (
        body({**LINE, "project": "other"}, LINE),
        [{**LINE, "project": "other"}, LINE],
    ),  # the same path of another project is not a duplicate
]


@pytest.mark.parametrize(("raw", "want"), PARSER_CASES)
def test_both_clis_parse_the_folder_lines_the_same_way(
    raw: bytes, want: list[dict[str, Any]] | None
) -> None:
    assert crewhub_cli().parse_folder_lines(raw) == want
    assert host.parse_folder_lines(raw) == want
