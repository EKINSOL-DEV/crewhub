"""CL-962 on the installed service: the launcher, the commands and the removal ask or answer the one
question of `has_run.py`. No process starts: the question runs in this one, with the environment
that the caller made for it."""

import contextlib
import io
import subprocess
from pathlib import Path

import crewhub_launch
import pytest
import service_release

from crewhub_loops import has_run
from test_never_an_empty_database import _cut_off
from test_service_commands import Recorder, deps_for, fake_tools, install, release_dir  # noqa: F401
from test_service_commands import service_cmd as commands
from test_service_remove import XS
from test_service_update import World as UpdateWorld
from test_the_launcher_opens_no_database import in_this_process

WAITS = "crewhub ran here before, but its database is not there"


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """(XC, XS, a release that has the question). `subprocess.run` answers it in this process."""
    release = tmp_path / "release"
    for path in (release.joinpath(*service_release.QUESTION), release / ".venv/bin/python"):
        path.parent.mkdir(parents=True)
        path.write_text("")
    xc, xs = tmp_path / "config", tmp_path / "disk" / "data"
    xc.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))

    def run(argv: list[str], *, env: dict[str, str], **_kw: object):  # noqa: ANN202
        assert argv[1:4] == ["-I", "-m", "crewhub_loops.has_run"]
        said = io.StringIO()
        with pytest.MonkeyPatch.context() as mp, contextlib.redirect_stdout(said):
            for name, value in env.items():
                mp.setenv(name, value)
            mp.setattr(has_run.log, "error", lambda form, what: said.write(form % what))
            code = has_run.main(argv[4:])
        return subprocess.CompletedProcess(argv, code, said.getvalue(), "")

    monkeypatch.setattr(service_release.ask_whether_it_ran, "__kwdefaults__", {"run": run})
    return xc, xs, release


def _database(xs: Path) -> None:
    (xs / "state").mkdir(parents=True, exist_ok=True)
    (xs / "state/crewhub.db").write_bytes(b"a database")


def test_the_launcher_waits_for_a_disk_and_makes_nothing_in_its_place(place, capsys) -> None:  # noqa: ANN001
    xc, xs, _release = place
    assert crewhub_launch.it_ran_here(*place) == 0  # a first installation
    has_run.write_note(
        xc / service_release.HAS_RUN, has_run.Note(str(xs / "state/crewhub.db"), "x")
    )
    for said in (True, False):  # the second try, a new process, within the hour
        assert crewhub_launch.it_ran_here(*place) == 7
        assert ("cannot see whether its database is there" in capsys.readouterr().err) is said
        assert not xs.parent.exists()
    _database(xs)
    assert crewhub_launch.it_ran_here(*place) == 0  # the disk came: nobody had to do a thing
    (xs / "state/crewhub.db").unlink()
    assert crewhub_launch.it_ran_here(*place) == 7
    assert WAITS in capsys.readouterr().err and list((xs / "state").iterdir()) == []


def test_the_launcher_never_goes_on_after_a_question_without_an_answer(place, monkeypatch) -> None:  # noqa: ANN001
    ask = "ask_whether_it_ran"
    with monkeypatch.context() as mp:
        mp.setattr(crewhub_launch.service_release, ask, lambda *_a: (1, "a traceback"))
        with pytest.raises(crewhub_launch.Refused, match="exit 1") as refused:
            crewhub_launch.it_ran_here(*place)
        assert "traceback" not in str(refused.value)

        def hangs(*_a: object) -> None:
            raise subprocess.TimeoutExpired("question", 120)

        mp.setattr(crewhub_launch.service_release, ask, hangs)
        assert crewhub_launch.it_ran_here(*place) == 7
    place[2].joinpath(*service_release.QUESTION).unlink()  # a step back to an older release
    assert crewhub_launch.it_ran_here(*place) == 0


@pytest.mark.parametrize("linked", [False, True])
def test_a_first_start_that_was_cut_off_does_not_stop_the_launcher(
    place, monkeypatch, linked
) -> None:  # noqa: ANN001
    _xc, xs, release = place
    (xs / "state").mkdir(parents=True)
    _cut_off(xs / "state", "-journal")
    journal = xs / "state/crewhub.db-journal"
    if linked:  # SQLite puts the journal beside the file itself
        real = (xs / "state/crewhub.db").rename(xs / "work.db")
        journal = journal.rename(xs / "work.db-journal")
        (xs / "state/crewhub.db").symlink_to(real)
    monkeypatch.setattr(crewhub_launch, "migrations_known", lambda _release: 1)
    monkeypatch.setattr(crewhub_launch, "run_helper", in_this_process)
    assert crewhub_launch.it_ran_here(*place) == 0
    assert crewhub_launch.backup_gate(xs, release, "i" * 20) is None  # no database yet to back up
    held = journal.read_bytes()  # the server takes it back, through its own door
    journal.write_bytes(held[:16] + (5).to_bytes(4, "big") + held[20:])  # there WAS something in it
    with pytest.raises(crewhub_launch.Refused, match="no migration, no start"):
        crewhub_launch.backup_gate(xs, release, "i" * 20)


def test_the_question_and_the_server_look_at_the_same_places(place) -> None:  # noqa: ANN001
    xc, xs, release = place
    (xc / "secrets").mkdir()
    key = xc / "secrets/plugin-secrets.key"
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    xs.mkdir(parents=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(crewhub_launch, "SOCKET_PATH_LIMIT", 4096)
        server = crewhub_launch.server_env(xc, xc, xs, release, "i" * 20, "v1+a", 8420, 9, None)
    question = service_release.question_env(server["HOME"], xc, xs, release)
    same = {"CHL_HAS_RUN_FILE", "CHL_STATE_DIR", "CHL_UPLOADS_DIR", "CHL_SERVICE_PROFILE"}
    assert {k: question[k] for k in same} == {k: server[k] for k in same}


def test_install_start_and_status_say_it_where_a_person_reads(tmp_path: Path) -> None:
    out: list[str] = []
    said = {"ran_before": lambda _lay, _rel: f"{WAITS}: PATH.", "out": out.append}
    home, run = tmp_path / "home", Recorder()
    home.mkdir()
    run.when("show-user", "tester", "-p", "Linger", "--value", out="yes\n")
    deps = deps_for(home, run, **said)
    args = ["service", "install", "--release-dir", str(release_dir(tmp_path))]
    assert commands.main(args, deps) == 6
    assert "installed, but it does not start yet" in out[-2] and WAITS in out[-1]
    assert (
        home / ".config/crewhub-loops/service.json"
    ).is_file()  # the command to begin anew works
    run.when("is-active", "crewhub.service", code=3, out="activating\n")
    out.clear()
    assert commands.main(["service", "status"], deps) == 1
    assert any(WAITS in line for line in out)
    assert commands.main(["service", "start"], deps) == 6


def test_an_update_without_a_database_changes_nothing() -> None:
    world = UpdateWorld()
    before = (
        dict(world.fs.removed) if isinstance(world.fs.removed, dict) else list(world.fs.removed)
    )
    deps = world.deps()
    deps.ran_before = lambda _lay, _rel: f"{WAITS}: PATH."
    assert (
        commands.main(["service", "update", str(world.dl / "crewhub-loops-v2.tar.gz")], deps) == 6
    )
    assert world.seen == [] and world.fs.removed == before and world.active
    assert not world.fs.exists(XS / "update/journal")


def test_beginning_anew_waits_for_a_stopped_service_and_a_person(tmp_path: Path) -> None:
    home, run, deps, lay, _manifest = install(tmp_path)
    run.when("is-active", "crewhub.service", code=3, out="activating\n")  # it tries again
    calls = len(run.calls)
    assert commands.main(["service", "begin-anew"], deps) == 6  # no terminal
    deps.isatty = lambda: True
    assert commands.main(["service", "begin-anew"], deps) == 6
    assert not any("crewhub_loops.begin_anew" in c for c in run.calls[calls:])
    run.when("is-active", "crewhub.service", code=3, out="inactive\n")
    with pytest.MonkeyPatch.context() as mp:  # macOS, between two tries: not active, still loaded
        mp.setattr(deps, "platform", "darwin")
        mp.setattr(commands, "_mac_loaded", lambda *_: True)
        mp.setattr(commands, "layout", lambda _deps: lay)
        assert commands.main(["service", "begin-anew"], deps) == 6
    assert commands.main(["service", "begin-anew"], deps) == 6  # a release of before the command
    assert not any("crewhub_loops.begin_anew" in c for c in run.calls[calls:])
    program = lay.xd / "current" / Path(*service_release.QUESTION[:-1])
    program.mkdir(parents=True, exist_ok=True)
    (program / "begin_anew.py").touch()
    assert commands.main(["service", "begin-anew"], deps) == 0
    assert run.calls[-1][1:] == ["-I", "-m", "crewhub_loops.begin_anew"]
