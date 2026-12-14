"""CL-491 (PR B): `crewhub service owner <id>` names the FIRST owner of an install that has none, on the host, with the server stopped.

The coordinator's rules, each a case here: only while the install has NO owner (checked again inside the write transaction: two runs one after the
other, the second refuses); only an EXISTING, ENABLED admin who proves it with their PASSWORD, checked by the login's own `check_password`; ONE
sentence for every failed proof (a wrong password, an unknown id, a disabled account, a member), so the command never says which ids exist; three
tries at most; the password never in argv, the environment, a log, the audit or an error text; no enabled admin with a password: one fixed sentence,
nothing asked; one meta key and one audit row. In memory; the host command runs whole with the recorder's fakes."""

import fcntl
import json
import logging
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.auth import owner, owner_name
from crewhub_loops.auth import setup_token as st
from crewhub_loops.auth.service import AuthService
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings
from test_service_commands import (
    fake_tools,  # noqa: F401  (the autouse fixture: the host cases find no real tool)
    install,
    service_cmd,
)

SECRET = "a-password-typed-at-the-prompt-7f3c"
NO_ADMIN = "no enabled admin of this install has a password: set one first (the test's sentence)"
NAMED_ONCE = "the owner named earlier is no longer an enabled admin (the test's sentence)"
DEFAULT_ID = "the-code-default"  # the code's default owner id, as the command asks with it (`owner_name.owner_settings`)
SETTINGS = Settings.model_construct(service_profile=True, owner_user_id=DEFAULT_ID)


def _password(db: Database, who: str = "ada") -> None:
    hashed = AuthService(db).hash_password(SECRET)
    with db.write() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE principal_id = ?", (hashed, who))


def _typed(*words: str) -> tuple[list[str], object]:
    asked: list[str] = []
    answers: Iterator[str] = iter(words)

    def read() -> str:
        asked.append("asked")
        return next(answers)

    return asked, read


def _run(db: Database, user_id: str, *words: str) -> tuple[int, list[str], list[str], list[float]]:
    shown: list[str] = []
    paused: list[float] = []
    asked, read = _typed(*words)
    code = owner_name.name_owner(
        db,
        user_id,
        read_password=read,
        out=shown.append,
        sleep=paused.append,
        no_admin_sentence=NO_ADMIN,  # type: ignore[arg-type]
        named_once_sentence=NAMED_ONCE,
        settings=SETTINGS,
    )
    return code, shown, asked, paused


def _written(db: Database) -> tuple[list[tuple[str, str]], int]:
    meta = [
        (r["key"], r["value"]) for r in db.conn.execute("SELECT key, value FROM meta ORDER BY key")
    ]
    audits = db.conn.execute("SELECT COUNT(*) AS n FROM audit_entries").fetchone()["n"]
    return meta, audits


def _state(db: Database) -> str:
    return owner.owner_state(db, Settings(service_profile=True, owner_user_id="the-code-default"))[
        0
    ]


@pytest.fixture
def none_db(project_db: Database) -> Database:
    """`project_db` closed by `system` (its admin `ada` came before setup): NO owner, and ada has a password."""
    assert st.get(project_db, st.COMPLETED_BY) == "system"
    _password(project_db)
    assert _state(project_db) == "none"
    return project_db


def test_an_enabled_admin_with_their_password_becomes_the_owner_one_key_one_audit_row(
    none_db: Database,
) -> None:
    meta_before, audits_before = _written(none_db)
    code, shown, asked, _ = _run(none_db, "ada", SECRET)
    assert code == owner_name.OK and len(asked) == 1
    assert shown == [
        "ada is now the owner of this install (written in its audit log). Start it again: crewhub service start"
    ]
    meta_after, audits_after = _written(none_db)
    assert (
        sorted(set(meta_after) - set(meta_before)) == [(owner.OWNER_NAMED, "ada")]
        and audits_after == audits_before + 1
    )
    row = none_db.conn.execute("SELECT * FROM audit_entries ORDER BY id DESC LIMIT 1").fetchone()
    assert (row["actor_id"], row["action"], row["target_id"]) == ("ada", "owner.named", "ada")
    assert json.loads(row["evidence"]) == {"before": "none", "proof": "password", "via": "host"}
    assert _state(none_db) == "present"


def test_the_second_run_refuses_the_owner_is_named_once(none_db: Database) -> None:
    assert _run(none_db, "ada", SECRET)[0] == owner_name.OK
    written = _written(none_db)
    code, shown, asked, _ = _run(none_db, "ada", SECRET)
    assert (code, shown, asked) == (owner_name.REFUSED, [owner_name.ALREADY], [])
    assert _written(none_db) == written


def test_a_name_written_while_the_password_was_asked_wins_and_this_run_writes_nothing(
    none_db: Database,
) -> None:
    def read() -> str:  # another road names an owner between the first check and the write
        with none_db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, 'ada', 'now')",
                (owner.OWNER_NAMED,),
            )
        return SECRET

    shown: list[str] = []
    before = _written(none_db)
    code = owner_name.name_owner(
        none_db,
        "ada",
        read_password=read,
        out=shown.append,
        sleep=lambda _s: None,
        no_admin_sentence=NO_ADMIN,
        named_once_sentence=NAMED_ONCE,
        settings=SETTINGS,
    )
    assert (code, shown) == (owner_name.REFUSED, [owner_name.ALREADY])
    assert _written(none_db)[1] == before[1]  # no audit row


@pytest.mark.parametrize(
    ("who", "change"),
    [
        ("ada", ""),  # a wrong password
        ("nobody-here", ""),  # an unknown id
        ("NOT AN ID", ""),  # not even an id
        ("bea", "member"),  # an enabled MEMBER with that very password
        ("ada", "disabled"),  # the admin, disabled, with the right password
    ],
)
def test_every_failed_proof_says_the_same_sentence_three_tries_then_stops_and_writes_nothing(
    none_db: Database, who: str, change: str
) -> None:
    if change == "member":
        with none_db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('bea', 'user', 'bea', 'now')"
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('bea', 'member', 'now')"
            )
        _password(none_db, "bea")
    if change == "disabled":
        with none_db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('cy', 'user', 'cy', 'now')"
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('cy', 'admin', 'now')"
            )
        _password(none_db, "cy")  # another admin keeps "an enabled admin has a password" true
        with none_db.write() as conn:
            conn.execute("UPDATE users SET disabled = 1 WHERE principal_id = 'ada'")
    typed = SECRET if change else "wrong"
    before = _written(none_db)
    code, shown, asked, paused = _run(none_db, who, typed, typed, typed, SECRET)
    assert (
        code == owner_name.REFUSED and len(asked) == 3 and paused == [2.0, 2.0, 2.0]
    )  # three tries, never a fourth
    assert shown == [owner_name.NOT_PROVED] * 3 + [
        owner_name.TOO_MANY
    ]  # word for word the same for every case
    assert (
        owner_name.NOT_PROVED
        == "that id and password do not name an enabled admin of this install: nothing was changed"
    )
    assert _written(none_db) == before and _state(none_db) == "none"


def test_a_right_password_on_the_second_try_names_the_owner(none_db: Database) -> None:
    code, shown, asked, _ = _run(none_db, "ada", "wrong", SECRET)
    assert code == owner_name.OK and len(asked) == 2 and shown[0] == owner_name.NOT_PROVED


def test_with_no_enabled_admin_that_has_a_password_it_says_so_and_asks_nothing(
    project_db: Database,
) -> None:
    before = _written(project_db)
    code, shown, asked, _ = _run(project_db, "ada", SECRET)  # `ada` has no password
    assert (code, shown, asked) == (owner_name.REFUSED, [NO_ADMIN], [])
    assert _written(project_db) == before


def test_an_install_that_has_an_owner_or_an_open_setup_is_refused_before_anything_is_asked(
    none_db: Database,
) -> None:
    with none_db.write() as conn:
        st.put(conn, st.COMPLETED_BY, "ada")  # a person completed the browser setup
    assert _run(none_db, "ada", SECRET)[1:3] == ([owner_name.ALREADY], [])
    with none_db.write() as conn:
        st.put(conn, st.STATE, "open")
    assert _run(none_db, "ada", SECRET)[1:3] == ([owner_name.SETUP_OPEN], [])


def test_the_password_reaches_no_output_log_audit_or_meta(
    none_db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    shown: list[str] = []
    with caplog.at_level(logging.DEBUG):
        shown += _run(none_db, "ada", "wrong-" + SECRET, SECRET)[1]  # a failed try, then the name
        shown += _run(none_db, "ada", SECRET)[1]  # the second run: already
    everything = (
        caplog.text
        + "\n".join(shown)
        + json.dumps([dict(r) for r in none_db.conn.execute("SELECT * FROM audit_entries")])
    )
    everything += json.dumps([dict(r) for r in none_db.conn.execute("SELECT key, value FROM meta")])
    assert SECRET not in everything


def test_the_proof_is_the_logins_own_check(
    none_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.api.errors import ApiError

    seen: list[str] = []
    real = AuthService.check_password

    def spy(self: AuthService, row: object, password: str) -> bool:
        seen.append("check")
        return real(self, row, password)  # type: ignore[arg-type]

    monkeypatch.setattr(AuthService, "check_password", spy)
    with pytest.raises(ApiError):
        AuthService(none_db).login("ada", "wrong", user_agent=None)
    assert seen == ["check"]  # the login goes through it
    _run(none_db, "ada", SECRET)
    assert seen == ["check", "check"]  # and so does the command


def test_an_install_whose_setup_person_is_no_longer_an_enabled_admin_is_not_named_again(
    none_db: Database,
) -> None:
    """Found in the read of round 1's diff: a person completed the browser setup and was later disabled (the host tool). `resolve_owner` reads that
    person first, so a name written here would change nothing: the same refusal as a named-once owner, nothing asked, nothing written."""
    with none_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('sue', 'user', 'Sue', 'now')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, disabled, updated_at) VALUES ('sue', 'admin', 1, 'now')"
        )
        st.put(conn, st.COMPLETED_BY, "sue")
    assert _state(none_db) == "none"
    before = _written(none_db)
    assert _run(none_db, "ada", SECRET)[:3] == (owner_name.REFUSED, [NAMED_ONCE], [])
    assert _written(none_db) == before


@pytest.mark.parametrize(
    "change",
    [
        "the default owner becomes an enabled admin",
        "the proving admin is demoted",
        "the proving admin's password changes",
    ],
)
def test_the_whole_question_is_asked_again_under_the_write_lock(
    none_db: Database, change: str
) -> None:
    """Review round 1 (P2-1): between the prompt and the write, something else gives the install an owner, or changes the proving account."""

    def read() -> str:
        with none_db.write() as conn:
            if change.startswith("the default owner"):
                conn.execute(
                    "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'Default', 'now')",
                    (DEFAULT_ID,),
                )
                conn.execute(
                    "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', 'now')",
                    (DEFAULT_ID,),
                )
            elif change.endswith("demoted"):
                conn.execute("UPDATE users SET role = 'member' WHERE principal_id = 'ada'")
            else:
                conn.execute(
                    "UPDATE users SET cred_version = cred_version + 1 WHERE principal_id = 'ada'"
                )
        return SECRET

    shown: list[str] = []
    before = _written(none_db)[1]
    code = owner_name.name_owner(
        none_db, "ada", read_password=read, out=shown.append, sleep=lambda _s: None, no_admin_sentence=NO_ADMIN,
        named_once_sentence=NAMED_ONCE, settings=SETTINGS,
    )  # fmt: skip
    expected = (
        owner_name.ALREADY if change.startswith("the default owner") else owner_name.NOT_PROVED
    )
    assert (code, shown) == (owner_name.REFUSED, [expected])
    assert (
        _written(none_db)[1] == before and owner.named(none_db) is None
    )  # no meta key, no audit row


def _host_tool(db_folder: Path, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    """The host tool `crewhub-users`, its real `main`, run the way the command's sentence says it is typed on a service install."""
    from crewhub_loops.auth import users_cli

    monkeypatch.setenv("CHL_STATE_DIR", str(db_folder))
    monkeypatch.setenv(
        "CHL_CONFIG_DIR", str(Path(__file__).resolve().parents[3] / "config" / "generic")
    )
    return users_cli.main(list(argv))


@pytest.mark.parametrize(
    ("away", "back"),
    [
        (("disable", "ada"), ("enable", "ada")),
        (("set-role", "ada", "member"), ("set-role", "ada", "admin")),
    ],
)
def test_a_named_owner_who_is_disabled_or_demoted_is_brought_back_by_the_host_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, away: tuple[str, ...], back: tuple[str, ...]
) -> None:
    """The coordinator's condition (round 1): the way out REALLY exists while the install says none. The web cannot (`domain/user_access.py`: any
    change to the owner's account, and re-enabling or promoting an admin, is owner-only), so it is the host tool, with its real functions."""
    from conftest import runner

    db = Database(str(tmp_path / "crewhub.db"))
    runner.migrate(db.conn)
    with db.write() as conn:
        for who in ("ada", "bo"):  # the host tool refuses to take away the LAST enabled admin
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', ?, 'now')",
                (who, who),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', 'now')",
                (who,),
            )
    _password(db)
    assert _run(db, "ada", SECRET)[0] == owner_name.OK and _state(db) == "present"
    db.close()
    assert _host_tool(tmp_path, monkeypatch, *away) == 0
    db = Database(str(tmp_path / "crewhub.db"))
    assert _state(db) == "none"
    assert _run(db, "bo", SECRET)[1:3] == (
        [NAMED_ONCE],
        [],
    )  # once: nobody else is named, nothing is asked
    db.close()
    assert _host_tool(tmp_path, monkeypatch, *back) == 0
    db = Database(str(tmp_path / "crewhub.db"))
    assert _state(db) == "present" and owner.named(db) == "ada"
    db.close()


# --- the host command: `crewhub service owner <id>` (the folder, the terminal, the service marker, the lock), then the road above


def _host(
    tmp_path: Path,
    *,
    road: str = "service",
    other_install: bool = False,
    lock_file: bool = True,
    no_install_key: bool = False,
) -> tuple[Path, object, Path]:
    from conftest import runner

    home, run, _deps, lay, manifest = install(tmp_path)
    state = lay.xs / "state"
    state.mkdir(parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    db = Database(str(state / "crewhub.db"))
    runner.migrate(db.conn)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ada', 'user', 'Ada', 'now')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', 'now')"
        )
    _password(db)
    db.close()
    if (
        lock_file
    ):  # what the service's launcher leaves in its own lock file (owner_lock._write_record)
        install_id = "another-install" if other_install else manifest["install_id"]
        record = {
            "v": 1,
            "road": road,
            "pid": 1,
            "host": "h",
            "release": "r",
            "install": install_id,
            "since": "now",
        }
        if no_install_key:
            del record["install"]
        (state / service_cmd.LOCK_NAME).write_text(json.dumps(record))
        os.chmod(state / service_cmd.LOCK_NAME, 0o600)
    return home, run, state


def _owner_cmd(home: Path, run: object, *argv: str, **over: object) -> tuple[int, list[str]]:
    from test_service_commands import deps_for

    shown: list[str] = []
    base: dict[str, object] = {
        "uid": os.getuid, "isatty": lambda: True, "ask_password": lambda _prompt: SECRET, "out": shown.append,
    }  # fmt: skip
    base.update(over)
    return service_cmd.main(["service", "owner", *argv], deps_for(home, run, **base)), shown  # type: ignore[arg-type]


def _named(state: Path) -> str | None:
    db = Database(str(state / "crewhub.db"))
    try:
        return owner.named(db)
    finally:
        db.close()


def test_the_host_command_names_the_owner_with_the_server_stopped(tmp_path: Path) -> None:
    home, run, state = _host(tmp_path)
    prompts: list[str] = []
    code, shown = _owner_cmd(
        home, run, "ada", ask_password=lambda prompt: prompts.append(prompt) or SECRET
    )
    assert code == 0 and shown[-1].startswith("ada is now the owner of this install")
    assert prompts == ["password of the admin: "]
    assert _named(state) == "ada"


@pytest.mark.parametrize("case", ["not-a-terminal", "lock-held", "writable-by-others"])
def test_the_host_command_refuses_and_changes_nothing(
    tmp_path: Path, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    home, run, state = _host(tmp_path)
    over: dict[str, object] = {}
    held = None
    if case == "not-a-terminal":
        over["isatty"] = lambda: False
    if case == "lock-held":
        held = os.open(state / service_cmd.LOCK_NAME, os.O_RDWR)
        fcntl.flock(held, fcntl.LOCK_EX)
    if case == "writable-by-others":
        os.chmod(state, 0o777)
    asked: list[str] = []
    over["ask_password"] = lambda _p: asked.append("asked") or SECRET
    try:
        code, _ = _owner_cmd(home, run, "ada", **over)
    finally:
        if held is not None:
            os.close(held)
        os.chmod(state, 0o700)
    said = capsys.readouterr().err
    assert code == service_cmd.EXIT_REFUSED and asked == [] and "nothing was changed" in said
    assert _named(state) is None


@pytest.mark.parametrize(
    "case",
    [
        "no manifest",
        "another install id",
        "a container's lock record",
        "no lock record",
        "an empty lock file",
        "no manifest and a record without an install id",
    ],
)
def test_only_a_database_of_this_service_install_is_opened(
    tmp_path: Path, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review round 1 (P2-4): the manifest with its install id AND a lock record of this install's own service; anything else: one sentence."""
    home, run, state = _host(
        tmp_path, road="container" if case.startswith("a container") else "service", other_install=case == "another install id",
        lock_file=case not in ("no lock record",), no_install_key=case.endswith("without an install id"),
    )  # fmt: skip
    if case.startswith("no manifest"):
        (home / ".config" / "crewhub-loops" / "service.json").unlink()
    if case == "an empty lock file":
        (state / service_cmd.LOCK_NAME).write_text("")
    asked: list[str] = []
    code, _ = _owner_cmd(home, run, "ada", ask_password=lambda _p: asked.append("asked") or SECRET)
    assert code == service_cmd.EXIT_REFUSED and asked == []
    assert capsys.readouterr().err == f"crewhub: {service_cmd.OWNER_NOT_SERVICE}\n"
    assert _named(state) is None
    if case == "no lock record":  # (e) a refusal creates no lock file
        assert not (state / service_cmd.LOCK_NAME).exists()


def test_a_terminal_that_cannot_hide_the_password_is_a_refusal_before_anything_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review round 1 (P2-2): getpass warns and falls back to an ECHOING read when it cannot switch the echo off: here that warning stops it."""
    import getpass
    import warnings

    home, run, state = _host(tmp_path)
    read: list[str] = []

    def echoing(_prompt: str) -> str:
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        read.append("read")  # getpass would now read the password, echoed
        return SECRET

    code, _ = _owner_cmd(home, run, "ada", ask_password=echoing)
    assert code == service_cmd.EXIT_REFUSED and read == []
    assert capsys.readouterr().err == f"crewhub: {service_cmd.OWNER_NO_HIDING}\n"
    assert _named(state) is None


@pytest.mark.parametrize(
    "extra",
    [
        ["ada", "--password", SECRET],
        ["ada", f"--password={SECRET}"],
        ["ada", SECRET],
        [f"--password={SECRET}"],
        [],
    ],
)
def test_any_other_argument_is_refused_before_argparse_could_print_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    """Review round 1 (P2-3): the value is nowhere in the output."""
    home, run, state = _host(tmp_path)
    code, shown = _owner_cmd(home, run, *extra)
    said = capsys.readouterr()
    assert (
        code == service_cmd.EXIT_USAGE
        and said.err == f"crewhub: {service_cmd.OWNER_USAGE}\n"
        and said.out == ""
        and shown == []
    )
    assert SECRET not in said.err + said.out and _named(state) is None


def test_a_bad_shell_variable_shows_one_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review round 1 (d): the command builds its settings from code values alone; and should anything still read the shell, one sentence."""
    home, run, state = _host(tmp_path)
    monkeypatch.setenv("CHL_PORT", "not-a-port")
    code, shown = _owner_cmd(home, run, "ada")
    assert code == 0 and shown[-1].startswith(
        "ada is now the owner"
    )  # the shell's value is never read
    (tmp_path / "second").mkdir()
    home2, run2, _state2 = _host(tmp_path / "second")

    def reads_the_shell(*_a: object, **_k: object) -> int:
        Settings()  # a road that WOULD read the shell: CHL_PORT is not a number
        return owner_name.OK

    monkeypatch.setattr(owner_name, "name_owner", reads_the_shell)
    code, _ = _owner_cmd(home2, run2, "ada")
    said = capsys.readouterr()
    assert (
        code == service_cmd.EXIT_REFUSED
        and said.err == f"crewhub: {service_cmd.OWNER_BAD_SHELL}\n"
        and "Traceback" not in said.err
    )


def test_the_sentences_name_the_host_tool_exactly_as_it_is_typed_on_a_service_install(
    tmp_path: Path,
) -> None:
    """The coordinator (round 1): the real way out, typed as the release exposes it: the state folder and the release's own seed folder in front
    (without the seed folder the tool reads the image's default seed folder, which a host does not have, and stops)."""
    home, run, state = _host(tmp_path)
    xd = home / ".local" / "share" / "crewhub-loops"
    tool = f"CHL_STATE_DIR={state} CHL_CONFIG_DIR={xd / 'current' / 'config' / 'generic'} {xd / 'current' / '.venv' / 'bin' / 'crewhub-users'}"
    db = Database(str(state / "crewhub.db"))
    with db.write() as conn:
        conn.execute("UPDATE users SET password_hash = NULL")
    db.close()
    code, shown = _owner_cmd(home, run, "ada")
    assert code == service_cmd.EXIT_REFUSED and shown == [
        f"no enabled admin of this install has a password: set one first, with the service stopped: {tool} set-password <id>, then run this again:"
        " nothing was changed"
    ]
