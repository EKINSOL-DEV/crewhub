"""CL-263 folders (v2): the folder lines `crewhub doctor --report` builds are accepted as a v2 report, tmp dirs only; a path outside HOME answers
`outside_roots` without the folder being opened."""

import importlib.util
import json
import os
from pathlib import Path

from crewhub_loops.contracts.hosts import HostReportIn
from owner_id import OWNER_ID


def cli():
    path = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    spec = importlib.util.spec_from_file_location("crewhub_cli_folders_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_folders_of_a_v2_report_are_checked_under_home_only(tmp_path, monkeypatch) -> None:
    crewhub = cli()
    home = tmp_path / OWNER_ID
    (home / "work").mkdir(parents=True)
    (tmp_path / f"{OWNER_ID}2").mkdir()  # a neighbour that a text prefix of the home would approve
    (home / "link").symlink_to(home / "work")
    home.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    roots = crewhub.approved_roots()
    assert roots == [os.path.realpath(home)]
    real = roots[0]
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(
        os, "open", lambda p, *a, **k: (opened.append(str(p)), real_open(p, *a, **k))[1]
    )
    outside = f"{real}2/x"  # /…/owner2/x: a text prefix of the home, not a path below it
    assert crewhub.check_folder(outside, roots) == "outside_roots"
    assert crewhub.check_folder("/etc", roots) == "outside_roots"
    assert opened == []  # nothing was opened to say so
    monkeypatch.setattr(os, "open", real_open)
    asked = [
        {"project": "shop", "projectRevision": 1, "role": "root", "path": f"{real}/work"},
        {"project": "shop", "projectRevision": 1, "role": "extra", "path": f"{real}/link"},
        {"project": "shop", "projectRevision": 1, "role": "extra", "path": f"{real}/nope"},
    ]
    checked = crewhub.check_folders(asked, roots)
    assert [c["problem"] for c in checked] == [None, "symlink", "missing"]
    raw = json.dumps({"folders": asked + [{"project": "x", "path": "/a", "role": "root"}]}).encode()
    assert crewhub.parse_folder_lines(raw) == asked  # a line it does not understand is dropped
    body = {
        "v": 2, "seq": 1, "observedAt": "2026-10-07T10:00:00.000Z", "doctorVersion": "crewhub-cli",
        "host": {"label": "mac", "os": "darwin", "arch": "arm64"},
        "herdr": {"installed": False}, "docker": {"installed": False}, "tailscale": {"installed": False},
        "tools": [], "folders": checked,
    }  # fmt: skip
    assert HostReportIn.model_validate_json(json.dumps(body)).root.v == 2  # the server accepts it


def test_report_is_refused_deliberately_beside_a_host_key_without_host_id(
    tmp_path, monkeypatch
) -> None:
    import argparse

    import pytest

    crewhub = cli()
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    key = secrets / "host-deploy.key"
    key.write_text("chh_" + "A" * 43)
    key.chmod(0)  # opening it would fail: the refusal must come from the listing alone
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(secrets))
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(tmp_path / "no-old-program"))
    args = argparse.Namespace(report=True, kind=None, cwd=None, session=None, json=False)
    with pytest.raises(crewhub.CliError, match="reports another way; nothing was sent"):
        crewhub.cmd_doctor(None, args)


def test_duplicate_lines_are_dropped_and_a_refused_v2_goes_again_as_v1_with_the_same_seq(
    tmp_path, monkeypatch
) -> None:
    import argparse

    crewhub = cli()
    line = {"project": "shop", "projectRevision": 1, "role": "root", "path": "/home/a/x"}
    again = {
        **line,
        "role": "extra",
    }  # the server counts (project, path): another role is a duplicate too
    raw = json.dumps({"folders": [line, line, again]}).encode()
    assert crewhub.parse_folder_lines(raw) == [line]

    sent: list[dict] = []

    def send(body):
        sent.append(dict(body))
        if body["v"] == 2:
            raise crewhub.CliError("validation_error: Invalid request", status=400)

    monkeypatch.delenv("CHL_HOST_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(tmp_path / "none"))
    monkeypatch.setattr(crewhub, "refuse_foreign_host_key", lambda: None)
    monkeypatch.setattr(crewhub, "run_doctor", lambda *a, **k: [])
    monkeypatch.setattr(crewhub, "_look_homebrew", lambda: None)
    monkeypatch.setattr(
        crewhub, "_look_herdr_integrations", lambda kinds: []
    )  # CL-578.1: no real herdr
    monkeypatch.setattr(
        crewhub, "_look_tailscale", lambda: None
    )  # CL-638: never the real `tailscale --version` of the machine that runs the suite
    monkeypatch.setattr(crewhub, "host_key_file", lambda: (tmp_path / "k", "mac"))
    monkeypatch.setattr(crewhub, "next_report_seq", lambda: 42)
    monkeypatch.setattr(crewhub, "fetch_folders", lambda: [line])
    monkeypatch.setattr(crewhub, "approved_roots", lambda: ["/nowhere"])
    monkeypatch.setattr(
        crewhub, "build_host_report", lambda checks, label, seq: {"v": 1, "seq": seq}
    )
    monkeypatch.setattr(crewhub, "send_host_report", send)
    args = argparse.Namespace(report=True, kind=None, cwd=None, session=None, json=False)
    crewhub.cmd_doctor(None, args)
    assert [(b["v"], b["seq"]) for b in sent] == [(2, 42), (1, 42)]  # not a second seq
    assert "folders" not in sent[1]


def test_host_id_must_name_the_label_of_its_key_file(tmp_path, monkeypatch) -> None:
    import pytest

    crewhub = cli()
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(tmp_path))
    ident = tmp_path / "host.id"
    ident.write_text(
        "hs_AAAAAAAAAAAA\n"
    )  # an older one-line file: made for the one key that is there
    assert crewhub.read_host_id("mac") == "hs_AAAAAAAAAAAA"
    ident.write_text("hs_AAAAAAAAAAAA\nlabel=mac\n")
    assert crewhub.read_host_id("mac") == "hs_AAAAAAAAAAAA"
    with pytest.raises(crewhub.CliError, match="another host key than host-deploy.key") as refused:
        crewhub.read_host_id("deploy")
    assert "mac" not in str(refused.value).replace(
        str(ident), ""
    )  # the file's own label line is never echoed


def test_the_deploy_host_drops_a_duplicate_project_and_path_as_the_agent_cli_does() -> None:
    """CL-592.6 B1: `crewhub_host.parse_folder_lines` (the deploy host's `folders check|report --deploy`) keeps the first line of a (project, path), so a report is not refused."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
    import crewhub_host as host

    line = {"project": "shop", "projectRevision": 1, "role": "root", "path": "/home/a/x"}
    other = {**line, "path": "/home/a/y", "role": "extra"}
    raw = json.dumps({"folders": [line, line, {**line, "role": "extra"}, other]}).encode()
    assert host.parse_folder_lines(raw) == [line, other] == cli().parse_folder_lines(raw)
