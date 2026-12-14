"""CL-536 PR B, the ONE test: (1) every host label the service's provisioning can make is a `host-<label>.key` that the host watch finds (one name, a mixed-case
host name included), and on a service install a missing key says the `crewhub service ...` command, not install-mac.sh; (2) the daily backup's check accepts the
files macOS itself adds (on macOS only) and still fails on a missing or an extra file of ours, naming it."""

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

from crewhub_loops import service_provision

CLIENTS = Path(__file__).resolve().parents[3] / "clients"


def load(name: str):  # noqa: ANN201
    sys.path.insert(0, str(CLIENTS))
    spec = importlib.util.spec_from_file_location(name, CLIENTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


crewhub = load("crewhub")
service_backup = load("service_backup")


def test_provisioned_host_key_name_is_the_one_the_watch_reads_and_the_backup_check_is_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for host in ("EXAMPLEMAC-1.local", "Owner's MacBook Pro", "My_Host.Example.com", "x" * 90):
        monkeypatch.setattr(service_provision.socket, "gethostname", lambda host=host: host)
        label = service_provision.host_label()
        folder = tmp_path / label[:8] / "secrets"
        folder.mkdir(parents=True)
        (folder / f"host-{label}.key").write_text("")
        monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(folder))
        assert crewhub.host_key_file()[1] == label
    empty = tmp_path / "x" / "secrets"
    empty.mkdir(parents=True)
    (empty.parent / "service.json").write_text("{}")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(empty))
    with pytest.raises(crewhub.CliError) as missing:
        crewhub.host_key_file()
    assert "crewhub service" in str(missing.value) and "install-mac.sh" not in str(missing.value)

    folder = tmp_path / "daily"
    folder.mkdir()
    conn = sqlite3.connect(folder / "crewhub.db")
    conn.execute("create table t(x)")
    conn.commit()
    conn.close()
    service_backup._write_sums(folder, ["crewhub.db"])
    assert service_backup.verify_daily(folder) == 0
    (folder / ".DS_Store").write_text("")
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(service_backup.BackupFailed, match=r"extra: \.DS_Store"):
        service_backup.verify_daily(folder)  # only on macOS is it ignored
    monkeypatch.setattr(sys, "platform", "darwin")
    assert service_backup.verify_daily(folder) == 0
    (folder / ".DS_Store").unlink()
    # a folder, or a link, with a macOS name is an extra like any other
    (folder / ".DS_Store").mkdir()
    with pytest.raises(service_backup.BackupFailed, match=r"extra: \.DS_Store"):
        service_backup.verify_daily(folder)
    (folder / ".DS_Store").rmdir()
    (folder / "._x").symlink_to(folder / "crewhub.db")
    with pytest.raises(service_backup.BackupFailed, match=r"extra: \._x"):
        service_backup.verify_daily(folder)
    (folder / "._x").unlink()
    (folder / ".DS_Store").write_text("")
    (folder / "crewhub.db-wal").write_text(
        ""
    )  # a file of ours that should not be there: refused even on macOS
    with pytest.raises(service_backup.BackupFailed, match=r"extra: crewhub\.db-wal"):
        service_backup.verify_daily(folder)
    (folder / "crewhub.db-wal").unlink()
    (folder / "SHA256SUMS").unlink()
    with pytest.raises(service_backup.BackupFailed, match=r"missing: SHA256SUMS"):
        service_backup.verify_daily(folder)
