"""CL-491.2 (PR-0b): the Linear team keys and the workspace are a host's own. The repository's config/links.yaml names neither and the
code has no default; a host gives its own through CHL_LINEAR_TEAMS and CHL_LINEAR_WORKSPACE, which win over a file. What a person sees:
a bare key (`ABC-1`) is a Linear link only when BOTH are set, to its workspace's address; otherwise it is not linked at all (never a
guessed address), while a full linear.app issue URL always is. And the project keys a host may not take (they stay Linear references)."""

import secrets
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from crewhub_loops.links.config import load_config
from crewhub_loops.links.fetcher import Fetcher
from crewhub_loops.links.registry import Registry
from crewhub_loops.seed.config_loader import linear_team_keys

CONFIG = Path(__file__).resolve().parents[3] / "config"
TEXT = "see ABC-1, x-123 and https://linear.app/acme-team/issue/ABC-2"
URL_ONLY = [("ABC-2", "https://linear.app/acme-team/issue/ABC-2")]


def _linear(monkeypatch: pytest.MonkeyPatch, teams: str, workspace: str) -> list[tuple[str, str]]:
    monkeypatch.setenv("CHL_LINEAR_TEAMS", teams)
    monkeypatch.setenv("CHL_LINEAR_WORKSPACE", workspace)
    found = Registry(load_config(CONFIG)).detect(TEXT)
    return [(m.ref, m.url) for m in found if m.type == "linear"]


@pytest.mark.parametrize(
    ("teams", "workspace", "linked"),
    [
        (
            "",
            "",
            URL_ONLY,
        ),  # the repository alone (compose's empty values): no team keys, no workspace
        (
            "ABC",
            "",
            URL_ONLY,
        ),  # team keys without a workspace: no address, so no link (never linear.app/issue/ABC-1)
        ("", "acme-team", URL_ONLY),  # a workspace without team keys: nothing to match
        (
            "ABC,XY2",
            "acme-team",
            [("ABC-1", "https://linear.app/acme-team/issue/ABC-1"), *URL_ONLY],
        ),
    ],
    ids=["neither", "teams only", "workspace only", "both"],
)
def test_a_bare_key_is_a_linear_link_only_with_the_hosts_teams_and_workspace(
    monkeypatch: pytest.MonkeyPatch, teams: str, workspace: str, linked: list[tuple[str, str]]
) -> None:
    assert _linear(monkeypatch, teams, workspace) == linked


def test_the_environment_wins_over_a_file_and_a_bad_value_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "links.yaml").write_text(
        "linear:\n  team_keys: [FILE]\n  workspace: from-the-file\n"
    )
    monkeypatch.setenv("CHL_LINEAR_TEAMS", "ABC")
    monkeypatch.setenv("CHL_LINEAR_WORKSPACE", "acme-team")
    cfg = load_config(tmp_path)
    assert (cfg.linear_teams, cfg.linear_workspace) == (("ABC",), "acme-team")
    for name, bad in (("CHL_LINEAR_WORKSPACE", "not a slug/"), ("CHL_LINEAR_TEAMS", "ABC,lower")):
        monkeypatch.setenv(name, bad)
        with pytest.raises(ValueError, match=name):
            load_config(CONFIG)
        monkeypatch.setenv(name, "ABC" if name == "CHL_LINEAR_TEAMS" else "acme-team")


def test_no_project_key_is_reserved_unless_the_host_names_its_teams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CHL_LINEAR_TEAMS", raising=False)
    assert linear_team_keys(CONFIG) == frozenset()
    monkeypatch.setenv("CHL_LINEAR_TEAMS", "ABC,XY2")
    assert linear_team_keys(CONFIG) == frozenset({"ABC", "XY2"})


async def test_outline_requires_a_configured_host(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://docs.example.com/doc/notes-123"
    read_key = Mock(return_value=secrets.token_urlsafe())
    monkeypatch.setattr("crewhub_loops.links.fetcher.read_secret", read_key)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": {"title": "Notes"}})

    transport = httpx.MockTransport(respond)
    monkeypatch.delenv("CHL_OUTLINE_HOST", raising=False)
    for invalid in (
        None,
        "docs.example.com@other.invalid",
        "docs.example.com\n",
        "xn--a.example",
        "xn--n3h.example",
        "xn--bcher-kva.example",
        "0x7f000001",
        "127.0.0.0x1",
        "127.0.0.1",
        "2130706433",
        "localhost",
        "example",
        "docs.example.com.",
    ):
        if invalid is not None:
            monkeypatch.setenv("CHL_OUTLINE_HOST", invalid)
        registry = Registry(load_config(CONFIG))
        assert all(t.id != "outline" for t in registry.types)
        assert all(m.type != "outline" for m in registry.detect(url))
        assert registry.resolve_ref("outline", "notes-123") is None
        assert (await Fetcher(registry, transport=transport).fetch("outline", "notes-123")).skipped
    read_key.assert_not_called()
    assert not requests

    monkeypatch.setenv("CHL_OUTLINE_HOST", "docs.example.com")
    registry = Registry(load_config(CONFIG))
    target = registry.resolve_text(url)
    assert target and (target.type, target.url) == ("outline", url)
    await Fetcher(registry, transport=transport).fetch(target.type, target.ref)
    [request] = requests
    assert str(request.url) == "https://docs.example.com/api/documents.info"
    assert request.headers["Authorization"] == f"Bearer {read_key.return_value}"
