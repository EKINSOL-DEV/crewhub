"""CL-335 (closes CL-326): the desktop app's keys live in the app's OWN folder, and its CLI knows who it is from the app's own database.

In memory / tmp folders, no real home: HOME is a tmp folder in every test."""

import importlib.util
import json
import os
from pathlib import Path

import pytest

from world_db import on_conn

ROOT = Path(__file__).resolve().parents[3]
SIDECAR = ROOT / "apps" / "desktop" / "sidecar"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def world(tmp_path, monkeypatch):
    import subprocess

    real_run = subprocess.run  # a job's gate replaces subprocess.run for the postman's one call: every test gets the real one back
    yield _world(tmp_path, monkeypatch)
    subprocess.run = real_run  # type: ignore[assignment]


def _world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in (
        "CREWHUB_ADMIN",
        "CREWHUB_AGENT",
        "CREWHUB_SECRETS_DIR",
        "CREWHUB_HERDR_SESSION",
        "CREWHUB_ADMIN_HINT",
    ):
        monkeypatch.setenv(
            name, "x"
        )  # recorded, so the test's own changes to os.environ are undone afterwards
        monkeypatch.delenv(name)
    data = tmp_path / "data"
    (data / "state").mkdir(parents=True)
    os.chmod(data, 0o700)
    keys = load("appkeys_t", SIDECAR / "appkeys.py")
    entry = load("entry_t", SIDECAR / "entry.py")
    return SimpleWorld(home, data, keys, entry)


class SimpleWorld:
    def __init__(self, home, data, keys, entry):
        self.home, self.data, self.keys, self.entry = home, data, keys, entry
        self.old = home / ".config" / "crewhub-loops" / "secrets"

    def database(self):
        from conftest import template
        from crewhub_loops.db.connection import Database

        db = Database(self.data / "state" / "crewhub.db")
        on_conn(db, template().backup)
        return db

    def name_lead(self, name="boing", session="default"):
        db = self.database()
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, '2026-01-01T00:00:00Z')",
                (name, name),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES (?, ?, 'lead', 1)",
                (name, session),
            )
        db.close()

    def old_host(self, host_id="hst_abc", registered=True):
        self.old.mkdir(parents=True)
        (self.old / "host.id").write_text(f"{host_id}\nlabel=mac\n")
        (self.old / "admin-boing.key").write_text("DECOY")
        if registered:
            db = self.database()
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, 'mac', 1, 1)",
                    (host_id,),
                )
            db.close()

    def snapshot(self, folder: Path):
        return sorted((p.name, p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir())


def test_a_new_data_folder_gets_its_own_secrets_folder_recorded_once_at_0600(world) -> None:
    chosen = world.keys.secrets_dir(world.data)
    assert chosen == world.data / "secrets"
    record = world.data / "keys.json"
    assert json.loads(record.read_text()) == {"v": 1, "secrets": str(chosen)}
    assert oct(record.stat().st_mode & 0o777) == "0o600" and record.stat().st_nlink == 1
    assert world.keys.secrets_dir(world.data) == chosen
    assert [
        p.name for p in world.data.iterdir() if p.name.startswith(".keys")
    ] == []  # no temporary name is left


def test_a_look_or_a_missing_data_folder_writes_nothing(world, tmp_path) -> None:
    assert world.keys.secrets_dir(world.data, record=False) == world.data / "secrets"
    assert not (world.data / "keys.json").exists()
    assert world.keys.secrets_dir(tmp_path / "nothing") == tmp_path / "nothing" / "secrets"
    assert not (tmp_path / "nothing").exists()


@pytest.mark.parametrize(
    "what", ["other-path", "old-shared", "link", "mode", "hardlink", "not-json"]
)
def test_a_record_that_is_anything_but_the_one_plain_file_naming_the_own_folder_is_refused(
    world, tmp_path, what
) -> None:
    record = world.data / "keys.json"
    own = str(world.data / "secrets")
    if what == "link":
        (tmp_path / "target").write_text(json.dumps({"v": 1, "secrets": own}))
        record.symlink_to(tmp_path / "target")
    else:
        text = {
            "other-path": json.dumps({"v": 1, "secrets": str(tmp_path / "elsewhere")}),
            "old-shared": json.dumps({"v": 1, "secrets": str(world.old)}),
            "not-json": "{",
        }.get(what, json.dumps({"v": 1, "secrets": own}))
        record.write_text(text)
        os.chmod(record, 0o644 if what == "mode" else 0o600)
        if what == "hardlink":
            os.link(record, tmp_path / "second-name")
    before = sorted(p.name for p in world.data.iterdir())
    with pytest.raises(world.keys.KeyError_):
        world.keys.secrets_dir(world.data)
    assert sorted(p.name for p in world.data.iterdir()) == before  # nothing was changed


def test_the_old_shared_folder_is_never_read_written_or_deleted_whatever_it_holds(
    world, monkeypatch
) -> None:
    """CL-335 / the coordinator: no exception. A host.id there that names a host of THIS database is not looked at; the app's folder is its own; the old one is untouched."""
    world.old_host(registered=True)
    before = world.snapshot(world.old)
    assert world.keys.secrets_dir(world.data) == world.data / "secrets"
    assert json.loads((world.data / "keys.json").read_text())["secrets"] == str(
        world.data / "secrets"
    )
    assert world.snapshot(world.old) == before
    text = (SIDECAR / "appkeys.py").read_text()
    assert (
        "host.id" not in text.split("def secrets_dir", 1)[1].split("def open_secrets", 1)[0]
        and "_old_folder_is_this_apps" not in text
    )
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(
        os, "open", lambda path, *a, **k: (opened.append(str(path)), real_open(path, *a, **k))[1]
    )
    world.keys.secrets_dir(world.data)
    assert not [p for p in opened if str(world.old) in p]


def test_the_record_is_published_whole_by_one_rename(world, monkeypatch) -> None:
    """Atomic: a temporary name is written, fchmod 0600 and fsynced, then renamed onto keys.json; the folder is fsynced."""
    calls: list[str] = []
    real_rename, real_fsync = os.rename, os.fsync
    monkeypatch.setattr(
        os, "rename", lambda *a, **k: (calls.append("rename"), real_rename(*a, **k))[1]
    )
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append("fsync"), real_fsync(fd))[1])
    world.keys.secrets_dir(world.data)
    assert calls == [
        "fsync",
        "rename",
        "fsync",
    ]  # the file, ONE rename (no second link is ever visible), the folder
    (world.data / "keys.json").unlink()
    (world.data / "keys.json").write_text(
        "{}"
    )  # another writer was first: its (invalid) file stands, nothing is replaced
    os.chmod(world.data / "keys.json", 0o600)
    with pytest.raises(world.keys.KeyError_):
        world.keys.secrets_dir(world.data)


def test_the_cli_of_a_person_takes_its_identity_from_the_apps_database_and_ignores_the_shells_variables(
    world, monkeypatch
) -> None:
    world.name_lead("boing", "mine")
    monkeypatch.setenv("CREWHUB_ADMIN", "someone-else")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(world.old))
    monkeypatch.setenv("CREWHUB_HERDR_SESSION", "other-session")
    world.entry.app_identity(world.data)
    assert os.environ["CREWHUB_ADMIN"] == "boing"
    assert os.environ["CREWHUB_SECRETS_DIR"] == str(world.data / "secrets")
    assert os.environ["CREWHUB_HERDR_SESSION"] == "mine"
    assert "CREWHUB_ADMIN_HINT" not in os.environ


def test_a_session_that_could_be_read_as_a_flag_is_not_passed_on(world, monkeypatch) -> None:
    from crewhub_loops.settings import LEAD_SESSION_PATTERN

    world.name_lead("boing", "--no-focus")
    world.entry.app_identity(world.data)
    assert os.environ["CREWHUB_ADMIN"] == "boing" and "CREWHUB_HERDR_SESSION" not in os.environ
    assert LEAD_SESSION_PATTERN == r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


def test_with_no_assistant_named_the_cli_says_where_to_name_it(world, monkeypatch) -> None:
    monkeypatch.setenv("CREWHUB_ADMIN", "stale")
    world.entry.app_identity(world.data)
    assert "CREWHUB_ADMIN" not in os.environ
    hint = os.environ["CREWHUB_ADMIN_HINT"]
    assert (
        hint
        == "Name your assistant first: in the app, Setup, step Your assistant. Then run crewhub setup again."
    )
    cli = (ROOT / "clients" / "crewhub.py").read_text()
    assert 'os.environ.get("CREWHUB_ADMIN_HINT") or "neither CREWHUB_AGENT nor CREWHUB_ADMIN' in cli


def pane_record(world, agent="postman", panes=("w1:p2",), mode=0o600):
    folder = world.data / "runtime" / "panes"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{agent}.json"
    path.write_text(json.dumps({"v": 1, "agent": agent, "panes": list(panes)}))
    os.chmod(path, mode)
    return path


def test_a_pane_the_app_started_keeps_its_own_identity_and_folder(world, monkeypatch) -> None:
    world.name_lead("boing")
    pane_record(world)
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(world.data / "secrets"))
    world.entry.app_identity(world.data)
    assert os.environ["CREWHUB_AGENT"] == "postman" and "CREWHUB_ADMIN" not in os.environ
    assert os.environ["CREWHUB_SECRETS_DIR"] == str(world.data / "secrets")


@pytest.mark.parametrize(
    "what", ["no-record", "other-pane", "no-pane-id", "wide-mode", "other-agent"]
)
def test_a_forged_crewhub_agent_in_an_ordinary_terminal_is_a_person(
    world, monkeypatch, what
) -> None:
    world.name_lead("boing", "mine")
    if what != "no-record":
        pane_record(
            world,
            agent="builder" if what == "other-agent" else "postman",
            mode=0o644 if what == "wide-mode" else 0o600,
        )
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    if what != "no-pane-id":
        monkeypatch.setenv("HERDR_PANE_ID", "w9:p9" if what == "other-pane" else "w1:p2")
    world.entry.app_identity(world.data)
    assert "CREWHUB_AGENT" not in os.environ  # dropped, like CREWHUB_ADMIN
    assert os.environ["CREWHUB_ADMIN"] == "boing" and os.environ["CREWHUB_HERDR_SESSION"] == "mine"
    assert os.environ["CREWHUB_SECRETS_DIR"] == str(world.data / "secrets")


def test_a_vouched_pane_with_another_keys_folder_is_refused_and_an_unvouched_one_is_a_person(
    world, monkeypatch
) -> None:
    pane_record(world)
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    monkeypatch.setenv(
        "CREWHUB_SECRETS_DIR", str(world.old)
    )  # started before the app moved its keys
    with pytest.raises(SystemExit) as refused:
        world.entry.app_identity(world.data)
    assert refused.value.code == 3
    monkeypatch.delenv(
        "HERDR_PANE_ID"
    )  # not vouched for: a person; the exported folder is not honoured, not even to refuse
    world.entry.app_identity(world.data)
    assert "CREWHUB_AGENT" not in os.environ and os.environ["CREWHUB_SECRETS_DIR"] == str(
        world.data / "secrets"
    )


def issue_credential(world, name, *, write_record=True, record_for=None):
    """What the supervisor does for one job start: a random credential, a pipe holding it, and ONLY its sha256 in runtime/jobs.json under the job's name."""
    import hashlib

    supervisor = load("supervisor_t", SIDECAR / "supervisor.py")
    credential = os.urandom(32)
    read_end, write_end = os.pipe()
    os.write(write_end, credential)
    os.close(write_end)
    if write_record:
        supervisor.record_job_credential(
            world.data, record_for or name, hashlib.sha256(credential).hexdigest()
        )
    return credential, read_end


def hand_the_job(monkeypatch, name, read_end):
    monkeypatch.setenv("CHL_JOB_CRED_FD", str(read_end))
    monkeypatch.setenv("CHL_JOB_NAME", name)


def test_a_job_started_by_hand_refuses_and_never_opens_the_shared_folder(
    world, monkeypatch
) -> None:
    """The outside review, PR 683 rounds 2-3 (P1-B): without the supervisor's credential a job acts as nobody - it refuses, with a forged identity and the shared folder in its environment."""
    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(world.old))
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(
        os, "open", lambda path, *a, **k: (opened.append(str(path)), real_open(path, *a, **k))[1]
    )
    with pytest.raises(SystemExit) as refused:
        world.entry.app_defaults("job", "postman-watch")
    assert refused.value.code == 3
    assert not [p for p in opened if str(world.old) in p]


def test_a_job_with_the_supervisors_credential_has_the_identity_of_its_mode_and_the_folder_is_forced(
    world, monkeypatch
) -> None:
    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    monkeypatch.setenv(
        "CREWHUB_AGENT", "someone-else"
    )  # the exported one is not the job's identity
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(world.old))
    credential, read_end = issue_credential(world, "postman-watch")
    hand_the_job(monkeypatch, "postman-watch", read_end)
    monkeypatch.setattr(
        world.entry.subprocess if hasattr(world.entry, "subprocess") else __import__("subprocess"),
        "Popen",
        __import__("subprocess").Popen,
    )  # keep the real class
    world.entry.app_defaults("job", "postman-watch")
    assert os.environ["CREWHUB_AGENT"] == "postman" and os.environ["CREWHUB_SECRETS_DIR"] == str(
        world.data / "secrets"
    )
    assert (
        "CHL_JOB_CRED_FD" not in os.environ and "CHL_JOB_NAME" not in os.environ
    )  # taken once, not passed on by the environment
    with pytest.raises(OSError):
        os.fstat(read_end)  # and the descriptor is closed
    assert credential  # (kept in memory for the job's own helpers only)


def test_a_credential_for_another_job_a_stale_record_and_a_missing_descriptor_are_not_ours(
    world, monkeypatch
) -> None:
    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    # (1) the credential of team-probe presented as the postman's
    credential, read_end = issue_credential(world, "team-probe")
    hand_the_job(monkeypatch, "postman-watch", read_end)
    with pytest.raises(SystemExit):
        world.entry.app_defaults("job", "postman-watch")
    # (2) a stale record: it holds the digest of a credential nobody has any more (the supervisor was killed -9 and its job is gone)
    issue_credential(world, "postman-watch")
    _, other_end = issue_credential(
        world, "postman-watch", write_record=False
    )  # a process that holds some OTHER credential
    hand_the_job(monkeypatch, "postman-watch", other_end)
    with pytest.raises(SystemExit):
        world.entry.app_defaults("job", "postman-watch")
    # (3) no descriptor at all, or a name nobody knows
    monkeypatch.setenv("CHL_JOB_NAME", "postman-watch")
    with pytest.raises(SystemExit):
        world.entry.app_defaults("job", "postman-watch")
    _, third = issue_credential(world, "postman-watch", write_record=False)
    hand_the_job(monkeypatch, "not-a-job", third)
    with pytest.raises(SystemExit):
        world.entry.app_defaults("job", "postman-watch")
    assert credential


def test_the_jobs_entry_is_replaced_alone_and_the_record_is_private(world) -> None:
    supervisor = load("supervisor_t2", SIDECAR / "supervisor.py")
    supervisor.record_job_credential(world.data, "postman-watch", "a" * 64)
    supervisor.record_job_credential(world.data, "team-probe", "b" * 64)
    supervisor.record_job_credential(
        world.data, "postman-watch", "c" * 64
    )  # a restart replaces ONLY that job's entry
    path = world.data / "runtime" / "jobs.json"
    assert json.loads(path.read_text())["jobs"] == {
        "postman-watch": "c" * 64,
        "team-probe": "b" * 64,
    }
    assert (
        oct(path.stat().st_mode & 0o777) == "0o600"
        and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    )
    assert not [p.name for p in path.parent.iterdir() if p.name.startswith(".jobs")]
    assert (
        "supervisor.json"
        not in (SIDECAR / "supervisor.py").read_text().split("def serve_supervisor", 1)[1]
    )


def test_the_postmans_deliver_call_runs_in_the_jobs_own_process_and_every_other_call_is_untouched(
    world, monkeypatch
) -> None:
    """The coordinator / outside review round 4 (P1): no child ever gets the credential. `crewhub deliver next` with its fixed argv runs IN the job (no process is started); `python -c`, another
    mode, a script, an `executable=` and a shell are the ordinary calls: no environment, no descriptor added."""
    import subprocess
    import sys

    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    credential, read_end = issue_credential(world, "postman-watch")
    hand_the_job(monkeypatch, "postman-watch", read_end)
    ordinary: list[tuple] = []
    monkeypatch.setattr(
        subprocess, "run", lambda args, *a, **k: ordinary.append((args, k)) or "ordinary"
    )
    monkeypatch.setattr(
        subprocess.Popen,
        "__init__",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("a child process was started")),
    )
    in_process: list[list[str]] = []

    def fake_script(path, args):  # noqa: ANN001
        in_process.append(list(args))
        print('{"results": []}')
        return 0

    monkeypatch.setattr(world.entry, "run_main", fake_script)
    world.entry.app_defaults("job", "postman-watch")
    crewhub = str(world.entry.script_folder("crewhub.py") / "crewhub.py")
    good = [sys.executable, crewhub, "deliver", "next", "--reason", "lane", "--json", "--no-drain"]
    for bad_args, bad_kwargs in [
        ([sys.executable, "-c", "print(1)"], {}),
        ([sys.executable, "serve", "--data-dir", "x"], {}),
        ([sys.executable, "setup-code", "--data-dir", "x"], {}),
        ([sys.executable, crewhub, "me"], {}),
        ([sys.executable, crewhub, "deliver", "next", "--reason", "other"], {}),
        ([sys.executable, crewhub, "deliver", "next", "--evil"], {}),
        ([sys.executable, crewhub, "deliver", "next", "x"], {}),
        ([sys.executable, "/tmp/other.py", "deliver", "next"], {}),
        (good, {"executable": "/bin/sh"}),
        (good, {"shell": True}),
        (["/bin/sh", "-c", "env"], {}),
    ]:
        ordinary.clear()
        in_process.clear()
        assert subprocess.run(bad_args, **bad_kwargs) == "ordinary"
        assert ordinary == [(bad_args, bad_kwargs)] and in_process == [], (
            bad_args,
            bad_kwargs,
        )  # passed through, nothing added
    done = subprocess.run(good, capture_output=True, text=True, timeout=5)
    assert (
        in_process == [good[2:]]
        and done.returncode == 0
        and done.stdout.strip() == '{"results": []}'
    )
    for flags in (["--reason", "dm"], ["--json"], []):  # the other shapes the postman uses
        in_process.clear()
        assert (
            subprocess.run(
                [sys.executable, crewhub, "deliver", "next", *flags], capture_output=True, text=True
            ).returncode
            == 0
        )
        assert len(in_process) == 1
    saved = list(sys.argv)
    monkeypatch.setattr(
        world.entry,
        "run_main",
        lambda path, args: (_ for _ in ()).throw(RuntimeError("the client crashed")),
    )
    assert (
        subprocess.run(good, capture_output=True, text=True).returncode == 1
    )  # a crash is a failed run, not a dead job
    assert sys.argv == saved
    assert credential and "CHL_JOB_CRED_FD" not in os.environ


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_shell_under_the_job_inherits_nothing(world, monkeypatch) -> None:
    """A pane's shell or an agent started under a job: the descriptor is not inheritable and the environment names none (the job took both variables)."""
    import subprocess

    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    credential, read_end = issue_credential(world, "postman-watch")
    hand_the_job(monkeypatch, "postman-watch", read_end)
    world.entry.app_defaults("job", "postman-watch")
    shell = subprocess.run(
        [
            "/bin/sh",
            "-c",
            "echo ${CHL_JOB_CRED_FD:-none} ${CHL_JOB_NAME:-none}; ls /dev/fd | wc -l",
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert shell.stdout.split()[:2] == ["none", "none"]
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    world.entry.app_defaults("cli")
    assert "CREWHUB_AGENT" not in os.environ  # a descendant that chose its own identity is a person
    assert credential


def test_every_road_passes_the_one_identity_rule_before_anything_runs(
    world, monkeypatch, tmp_path
) -> None:
    """The outside review, PR 683 round 2 (P1-A): the whitelisted crewhub.py script and the direct job modes are decided by the same `app_defaults` as `cli`."""
    import inspect

    text = inspect.getsource(world.entry.main)
    assert text.index("app_defaults(*road)") < text.index("return run_script(*form)")
    assert (
        '"crewhub.py": ("cli", None)' in text
        and '"postman-watch": ("job", "postman-watch")' in text
        and '"team-probe.py": ("job", "team-probe")' in text
    )
    assert '"cli": ("cli", None), "host-watch": ("job", "host-watch")' in text
    # by hand, a job mode refuses before its script runs
    entry = world.entry
    monkeypatch.setattr(
        entry, "require_own_folder", lambda *a, **k: True
    )  # the folder rule has its own tests; here only the road matters
    monkeypatch.setattr(entry, "bind_write_destinations", lambda *a, **k: None)
    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(world.old))
    ran: list[object] = []
    monkeypatch.setattr(entry, "run_script", lambda *a, **k: ran.append(a) or 0)
    for mode in ("postman-watch", "team-probe", "host-watch"):
        with pytest.raises(SystemExit) as refused:
            entry.main(["crewhub-sidecar", mode])
        assert refused.value.code == 3, mode
    assert ran == []
    # the script form of crewhub.py by hand: a PERSON (the forged variables are dropped, the folder is forced), then it runs
    script = entry.script_folder("crewhub.py") / "crewhub.py"
    world.name_lead("boing", "mine")
    assert entry.main(["crewhub-sidecar", str(script), "me"]) == 0
    assert "CREWHUB_AGENT" not in os.environ and os.environ["CREWHUB_ADMIN"] == "boing"
    assert os.environ["CREWHUB_SECRETS_DIR"] == str(world.data / "secrets")
    assert len(ran) == 1


def test_agent_start_records_its_pane_and_stop_removes_the_record_and_nothing_secret_is_in_it(
    world, monkeypatch
) -> None:
    crewhub = load("crewhub_t", ROOT / "clients" / "crewhub.py")
    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    crewhub.record_pane("postman", "w1:p2")
    path = world.data / "runtime" / "panes" / "postman.json"
    assert (
        oct(path.stat().st_mode & 0o777) == "0o600"
        and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    )
    assert json.loads(path.read_text()) == {"v": 1, "agent": "postman", "panes": ["w1:p2"]}
    crewhub.record_pane("postman", "w1:p5")  # a new start REPLACES the one record of that agent
    assert json.loads(path.read_text())["panes"] == ["w1:p5"]
    crewhub.record_pane("builder", "w1:p6")
    crewhub.record_pane("builder", "w1:p7")  # the shared worker name lists its panes
    assert json.loads((path.parent / "builder.json").read_text())["panes"] == ["w1:p6", "w1:p7"]
    crewhub.forget_pane("postman")
    crewhub.forget_pane("postman")  # a missing record is fine
    assert not path.exists()
    monkeypatch.delenv("CHL_APP_DATA")
    crewhub.record_pane("postman", "w1:p2")  # outside the app nothing is written
    assert not path.exists()
    text = (ROOT / "clients" / "crewhub.py").read_text()
    assert text.index(
        'record_pane(dict(environment).get("CREWHUB_AGENT", name), pane)'
    ) < text.index("exports = pane_exports(environment, socket_value")
    assert "forget_pane(name)" in text


def test_every_secrets_folder_in_the_sidecar_is_asked_with_the_data_folder_and_the_wrapper_is_unchanged() -> (
    None
):
    text = (SIDECAR / "entry.py").read_text()
    assert "secrets_dir()" not in text, (
        "a caller that asks without the data folder would use the shared folder"
    )
    assert "ensure_plugin_secrets_key(data)" in text
    assert (
        "CHL_APP_DATA={shlex.quote(str(data))} exec" in text
    )  # the wrapper still sets only the data folder


def test_a_linked_panes_folder_is_not_followed_and_stop_deletes_only_a_verified_record(
    world, monkeypatch, tmp_path
) -> None:
    """The outside review, PR 683 round 2: every component is opened without following a link; a record that is not a plain 0600 file of ours is neither written over nor deleted."""
    crewhub = load("crewhub_t2", ROOT / "clients" / "crewhub.py")
    monkeypatch.setenv("CHL_APP_DATA", str(world.data))
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    (outside / "postman.json").write_text(
        json.dumps({"v": 1, "agent": "postman", "panes": ["w1:p2"]})
    )
    os.chmod(outside / "postman.json", 0o600)
    (world.data / "runtime").mkdir(mode=0o700)
    (world.data / "runtime" / "panes").symlink_to(outside)
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    assert (
        world.entry.pane_is_vouched_for(world.data, "postman") is False
    )  # the identity side does not follow it
    with pytest.raises(crewhub.CliError):
        crewhub.record_pane("postman", "w1:p9")
    crewhub.forget_pane("postman")
    assert (outside / "postman.json").exists()  # nothing outside was deleted
    (world.data / "runtime" / "panes").unlink()
    folder = world.data / "runtime" / "panes"
    folder.mkdir(mode=0o700)
    (folder / "postman.json").write_text("{}")
    os.chmod(folder / "postman.json", 0o644)  # not 0600: not a record of the app
    crewhub.forget_pane("postman")
    assert (folder / "postman.json").exists()


def test_a_worker_is_recorded_under_the_name_its_pane_exports() -> None:
    text = (ROOT / "clients" / "crewhub.py").read_text()
    assert 'record_pane(dict(environment).get("CREWHUB_AGENT", name), pane)' in text
    assert 'environment = [("CREWHUB_AGENT", BUILDER_AGENT), ("CREWHUB_BUILDER", name)]' in text
