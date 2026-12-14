"""CL-268: the doctor never opens or presents a key; the admin commands read the admin key file only; host watch takes the key the service made and
never reads an old installer's host.toml (CL-768). In memory, tmp dirs only; no request leaves, no real tool runs."""

import importlib.util
import os
from pathlib import Path

HOST_KEY = "chh_" + "B" * 43
AGENT_KEY = "chl_" + "A" * 43


def cli():
    path = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    spec = importlib.util.spec_from_file_location("crewhub_cli_no_agent_key", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def secrets(tmp_path: Path, files: dict[str, str]) -> Path:
    folder = tmp_path / "secrets"
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        file = folder / name
        file.write_text(text)
        file.chmod(0o400)
    return folder


def test_the_doctor_never_opens_or_presents_a_key(tmp_path, monkeypatch) -> None:
    crewhub = cli()
    folder = secrets(tmp_path, {"agent-crewhub-lead.key": AGENT_KEY})
    key_path = str(folder / "agent-crewhub-lead.key")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(folder))
    monkeypatch.setenv("CREWHUB_AGENT", "crewhub-lead")
    requests: list[str] = []
    monkeypatch.setattr(crewhub.Api, "request", lambda self, *a, **k: requests.append(a[1]) or {})
    monkeypatch.setattr(crewhub.Api, "_open", lambda self, *a, **k: requests.append("open") or None)
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(
        os, "open", lambda p, *a, **k: (opened.append(str(p)), real_open(p, *a, **k))[1]
    )
    # plain doctor: the key line looks at the file (lstat) and makes no request
    assert crewhub._look_key().answer == "ok"
    assert (
        crewhub._look_key("someone-else").answer == "no_key"
    )  # a missing file is said, not opened
    # --report: the whole doctor, with the key left out of the list of checks
    monkeypatch.setattr(crewhub, "_look_python", lambda: crewhub.Check("python", "ok", ""))
    monkeypatch.setattr(
        crewhub, "_look_herdr", lambda s=None, **k: crewhub.Check("herdr", "ok", "")
    )
    monkeypatch.setattr(
        crewhub, "_look_herdr_integrations", lambda kinds: []
    )  # CL-578.1: no real herdr
    monkeypatch.setattr(crewhub, "_look_program", lambda k: crewhub.Check(k, "ok", ""))
    monkeypatch.setattr(crewhub, "_look_login", lambda k, *a: crewhub.Check(f"{k} login", "ok", ""))
    monkeypatch.setattr(
        crewhub, "_look_command", lambda: crewhub.Check("crewhub command", "ok", "")
    )
    monkeypatch.setattr(crewhub, "_look_api", lambda: crewhub.Check("api", "ok", ""))
    names = [c.name for c in crewhub.run_doctor(key=False)]
    assert "key" not in names
    assert "key" in [c.name for c in crewhub.run_doctor()]
    assert requests == []  # not a single request with any key
    assert key_path not in opened  # and the key file was never opened
    # a person's shell (no agent name): ok, nothing looked at
    monkeypatch.delenv("CREWHUB_AGENT")
    assert crewhub._look_key().answer == "ok"


def test_the_admin_name_and_the_admin_key_file_only(tmp_path, monkeypatch) -> None:
    crewhub = cli()
    folder = secrets(
        tmp_path, {"admin-crewhub-lead.key": "chl_" + "C" * 43, "agent-crewhub-lead.key": AGENT_KEY}
    )
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(folder))
    monkeypatch.setenv(
        "CREWHUB_SOCKET", str(tmp_path / "no-api.sock")
    )  # CL-637: a socket that is not there, never the default `/run/crewhub-loops/api.sock` of a live install
    monkeypatch.delenv("CREWHUB_AGENT", raising=False)
    monkeypatch.setenv("CREWHUB_ADMIN", "crewhub-lead")
    assert crewhub.admin_name() == "crewhub-lead"
    monkeypatch.setenv("CREWHUB_AGENT", "loop-lead")  # an agent's pane keeps its own name
    assert crewhub.admin_name() == "loop-lead"
    monkeypatch.delenv("CREWHUB_AGENT")
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(
        os, "open", lambda p, *a, **k: (opened.append(str(p)), real_open(p, *a, **k))[1]
    )
    api = crewhub.AdminApi(crewhub.admin_name())
    try:
        api._open("GET", "/x", None, 1.0)  # no API: the connection fails, after the key was read
    except crewhub.CliError:
        pass
    assert any(p.endswith("admin-crewhub-lead.key") for p in opened)
    assert not any("agent-crewhub-lead.key" in p for p in opened)  # never the agent key


def test_host_watch_takes_the_service_key_and_never_reads_a_host_toml(
    tmp_path, monkeypatch
) -> None:
    import pytest

    crewhub = cli()
    config = tmp_path / "config"
    (config / "secrets").mkdir(parents=True)
    for (
        name,
        text,
    ) in (  # the old installer's pair (CL-672), retired: it lies there and is never read
        ("host.toml", '[host]\nid = "hs_BBBBBBBBBBBB"\n'),
        ("secrets/host.key", "chh_" + "D" * 43),
    ):
        file = config / name
        file.write_text(text)
        file.chmod(0o400)
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(config))
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(empty))
    with pytest.raises(
        crewhub.CliError, match="no host key in"
    ):  # host.toml alone: the service road's refusal, never the old pair
        crewhub.host_credentials()
    folder = secrets(tmp_path, {"host-mac.key": HOST_KEY})
    (folder / "host.id").write_text("hs_AAAAAAAAAAAA\nlabel=mac\n")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(folder))
    assert crewhub.host_credentials() == (
        "hs_AAAAAAAAAAAA",
        HOST_KEY,
    )  # beside a host.toml: the service's pair


def test_an_admin_command_reaches_the_admin_name_not_the_agent_name(monkeypatch, capsys) -> None:
    crewhub = cli()
    monkeypatch.delenv("CREWHUB_AGENT", raising=False)
    monkeypatch.delenv("CREWHUB_ADMIN", raising=False)
    assert crewhub.main(["agent", "remove", "bob"]) == crewhub.EXIT_AUTH
    assert (
        "neither CREWHUB_AGENT nor CREWHUB_ADMIN" in capsys.readouterr().err
    )  # not "CREWHUB_AGENT is not set"


def test_host_watch_refuses_a_foreign_host_key_before_opening_it(tmp_path, monkeypatch) -> None:
    import pytest

    crewhub = cli()
    folder = secrets(tmp_path, {"host-deploy.key": HOST_KEY})  # a key and no host.id
    (folder / "host-deploy.key").chmod(0)  # opening it would fail with another message
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(folder))
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(tmp_path / "none"))
    with pytest.raises(crewhub.CliError, match="reports another way; nothing was sent"):
        crewhub.host_credentials()
