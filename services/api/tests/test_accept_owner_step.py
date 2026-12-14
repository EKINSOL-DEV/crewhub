"""CL-491 (release 1's open proof): the owner step of the bootstrap card (`scripts/accept-owner.sh`, run by the card as its step 6b), read as TEXT
(it is never run here: it needs sudo, a throwaway user and a person). Its expected sentences and exit codes are held EQUAL to the code's own
constants or literals, so they cannot drift; no password can reach an argument; the card runs the step only after its acceptance, and says by
name when it did not run."""

import ast
import io
import re
import shlex
import sqlite3
import sys
from pathlib import Path

import pytest
import service_remove  # noqa: E402  (loaded by test_service_commands' sys.path)

from crewhub_loops.auth import owner, owner_name
from public_copy import private_path
from test_service_commands import service_cmd

ROOT = Path(__file__).resolve().parents[3]
STEP = private_path("scripts/accept-owner.sh").read_text()
CARD = private_path("scripts/accept-bootstrap-card.sh").read_text()
SERVICE_CMD = (ROOT / "clients" / "service_cmd.py").read_text()
SERVICE_REMOVE = (ROOT / "clients" / "service_remove.py").read_text()


def expected() -> dict[str, str]:
    """The script's `EXPECT_*=...` and `EXIT_*=...` lines, read as the shell reads them."""
    out: dict[str, str] = {}
    for line in STEP.splitlines():
        if line.startswith(("EXPECT_", "EXIT_")) and "=" in line:
            name, _, value = line.partition("=")
            (word,) = shlex.split(value)
            out[name] = word
    return out


def _named_once_template() -> str:
    """The code's named-once sentence (`cmd_owner`), its f-string read back with `{name}` where a value goes."""
    for node in ast.walk(ast.parse(SERVICE_CMD)):
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [
            "named_once"
        ]:
            parts = []
            for piece in node.value.values if isinstance(node.value, ast.JoinedStr) else []:
                if isinstance(piece, ast.Constant):
                    parts.append(piece.value)
                else:
                    parts.append("{" + ast.unparse(piece.value) + "}")
            return "".join(parts)
    raise AssertionError("named_once is not in clients/service_cmd.py")


def test_every_expected_sentence_is_the_codes_own() -> None:
    want = expected()
    assert want["EXPECT_NOT_PROVED"] == owner_name.NOT_PROVED
    assert want["EXPECT_TOO_MANY"] == owner_name.TOO_MANY
    assert want["EXPECT_DONE"] == owner_name.DONE
    assert want["EXPECT_ALREADY"] == owner_name.ALREADY
    assert (
        want["EXPECT_NOT_SERVICE"] == f"crewhub: {service_cmd.OWNER_NOT_SERVICE}"
    )  # a Refused is printed as `crewhub: <it>` (main)
    assert want["EXPECT_STATUS_NONE"] == service_cmd.OWNER_NONE_LINE
    assert want["EXPECT_START_NONE"] == owner.NONE_SERVICE
    assert want["EXPECT_NAMED_ONCE"] == _named_once_template()
    assert (
        want["EXPECT_KEYS_ATTENTION"] == service_cmd.KEYS_ATTENTION_START
    )  # CL-762: the status line's start
    assert (
        want["EXPECT_KEYS_LEFT"] == service_remove.KEYS_LEFT_START
    )  # CL-762: the purge's sentence about keys it left
    for name in (
        "EXPECT_RUNNING",
        "EXPECT_NO_TERMINAL",
    ):  # literals of `cmd_owner`'s Refused, printed with main's prefix
        sentence = want[name].removeprefix("crewhub: ")
        assert want[name].startswith("crewhub: ") and f'Refused("{sentence}")' in SERVICE_CMD, name
    assert 'print(f"crewhub: {exc}", file=sys.stderr)' in SERVICE_CMD
    assert f'deps.ask_password("{want["EXPECT_PASSWORD_PROMPT"]}")' in SERVICE_CMD
    assert want["EXPECT_UNINSTALL_PROMPT"] in SERVICE_REMOVE  # the install id prompt ends with it
    assert (
        "f\"crewhub is {'only PARTLY removed' if partly else 'removed'}: {count} entries deleted.\""
        in SERVICE_REMOVE
    )
    assert (want["EXPECT_UNINSTALL_DONE"], want["EXPECT_UNINSTALL_PARTLY"]) == (
        "crewhub is removed: ",
        "crewhub is only PARTLY removed: ",
    )
    assert (int(want["EXIT_OK"]), int(want["EXIT_RED"]), int(want["EXIT_REFUSED"])) == (
        service_cmd.EXIT_OK,
        service_cmd.EXIT_RED,
        service_cmd.EXIT_REFUSED,
    )


def test_every_case_of_the_plan_is_a_named_case_and_each_is_started_and_passed() -> None:
    cases_line = next(line for line in STEP.splitlines() if line.startswith("CASES=("))
    cases = cases_line.removeprefix("CASES=(").removesuffix(")").split()
    assert cases == [
        "uninstall", "second-install", "no-owner-state", "a-running", "b-no-terminal", "c-wrong-password", "d-member-and-unknown", "e-named",
        "f-second-run", "g-named-once", "h-no-manifest",
    ]  # fmt: skip
    for case in cases:
        assert STEP.count(f"start_case {case}\n") == 1, case
    assert STEP.count("\npassed ") == len(cases)  # one PASS per case, in the case's own block
    assert (
        '[ "${done_cases[*]}" = "${CASES[*]}" ] || fail "not exactly every case ran, once, in order'
        in STEP
    )  # fails closed: OK only when every case ran
    assert STEP.rstrip().endswith(
        'printf \'OWNER PROOF OK: %s cases passed (release %s+%s).\\n\' "${#done_cases[@]}" "$tag" "$commit"'
    )


def test_no_password_can_reach_an_argument_or_the_environment() -> None:
    assert (
        "--password " not in STEP
        and "--password=" not in STEP
        and "PASSWORD=" not in STEP.replace("EXPECT_PASSWORD_PROMPT=", "")
    )
    assert (
        "\n".join(line for line in STEP.splitlines() if not line.lstrip().startswith("#")).count(
            "--password-file"
        )
        == 2
    )  # the host tool reads the two made-up passwords from their 0600 files
    assert (
        'args+=(--answer "$EXPECT_PASSWORD_PROMPT=file:$1")' in STEP
    )  # the pty driver gets a FILE to read, never a value
    assert "os.O_EXCL" in STEP and "0o600" in STEP and "secrets.token_urlsafe" in STEP


def test_every_wait_has_a_deadline_and_every_call_is_this_users_own() -> None:
    for line in STEP.splitlines():
        stripped = line.strip()
        if "systemctl " in stripped and not stripped.startswith("#"):
            assert "systemctl --user" in stripped, stripped
        if "journalctl " in stripped and not stripped.startswith("#"):
            assert "journalctl --user" in stripped, stripped
        for word in ("loginctl", "sudo ", "rm ", "8091", "9443", "/run/crewhub-loops"):
            assert (
                word not in stripped
                or stripped.startswith("#")
                or "sudo -n true" in stripped
                or "case $fport" in stripped
                or "case $g" in stripped
            ), (word, stripped)
    assert "bounded 900 script -qefc" in STEP and STEP.count("$(feed ") == 2
    lines = STEP.splitlines()
    for i, line in enumerate(
        lines
    ):  # every sleep is inside a loop with an end: `for _ in $(seq 1 N)` or `while [ $SECONDS -lt $deadline ]`
        if line.strip().startswith("sleep "):
            header = next(
                lines[j].strip()
                for j in range(i - 1, -1, -1)
                if lines[j].strip().startswith(("for ", "while "))
            )
            assert header == "while [ $SECONDS -lt $deadline ]; do", (
                header,
                line,
            )  # a real elapsed-time deadline, never a count of tries


def test_the_card_runs_the_step_only_after_its_acceptance_and_names_it_when_it_did_not_run() -> (
    None
):
    lines = [
        line for line in CARD.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    accept = next(
        i
        for i, line in enumerate(lines)
        if line.endswith(" bash $GIVEN/accept-bootstrap.sh || ACCEPT_RC=$?")
    )  # CL-745: its failure is caught, the card cleans up first
    owner_line = next(
        i
        for i, line in enumerate(lines)
        if line.endswith(" timeout -k 30 5400 bash $GIVEN/accept-owner.sh || OWNER_RC=$?")
    )  # the OUTER limit, with a kill-after; its failure is caught, not left to set -e
    end = next(i for i, line in enumerate(lines) if i > owner_line and line == "sudo -v")
    assert accept < owner_line < end
    assert lines[owner_line - 4 : owner_line] == [
        "sudo -v",
        "OWNER_STEP=running",
        "STEP_RUNNING=6b",
        "OWNER_RC=0",
    ]
    assert (
        " sudo -n -u chl-accept-1 " in lines[owner_line]
    )  # never a password prompt inside the gate slot and the outer limit
    failed = lines[owner_line + 1 : lines.index("OWNER_STEP=done")]
    assert failed == [
        "if [ $OWNER_RC -ne 0 ]; then throwaway_failed 'the owner step (6b, under its outer limit of 5400 s: 124 is that limit, 137 a kill 30 s after it, unless the step gave that code itself)' $OWNER_RC; fi",
        "if [ $OWNER_RC -ne 0 ]; then exit $OWNER_RC; fi",
        "STEP_RUNNING=none",
    ]  # CL-745: the ONE clean-up of steps 6 and 6b, then the step's own exit code
    clean = [
        line
        for line in CARD[
            CARD.index("throwaway_failed() {") : CARD.index("gone_look() {")
        ].splitlines()
    ]
    assert "timeout -k 5 20 sudo -n true || SUDO_RC=$?" in clean
    assert any(
        line.startswith("if [ $SUDO_RC -eq 0 ]; then timeout -k 10 100 sudo -n -u chl-accept-1 -H ")
        and line.endswith(" /home/chl-accept-1/.local/bin/crewhub service stop || STOP_RC=$?; fi")
        for line in clean
    )  # the bound OUTSIDE sudo, sudo never asks: after a KILL the card stops the service itself, with the product's own stop as that user
    assert any(
        "could not run without a password" in line and "type this line yourself" in line
        for line in clean
    )
    assert not [
        line
        for line in clean
        if "sudo -u " in line and not line.startswith('if [ $SUDO_RC -ne 0 ]; then echo "sudo -u ')
    ]  # the only plain `sudo -u` is the line printed for the owner to type
    assert "trap card_end EXIT" in lines
    end_fn = CARD[CARD.index("card_end() {") : CARD.index("trap card_end EXIT")]
    assert "owner step NOT RUN" in end_fn
    assert (
        "if [ $USER_STATE = made ] || [ $USER_STATE = deleting ]; then step7_block; fi\n" in end_fn
    )  # CL-745: ONE question, the throwaway user (still) exists as far as the card knows
    failed_fn = CARD[
        CARD.index("step7_block() {") : CARD.index("\n}\n", CARD.index("step7_block() {")) + 3
    ]
    assert (
        CARD.index("step7_block() {")
        < CARD.index("\nUSER_STATE=maybe\n")
        < CARD.index("\nOWNER_STEP=running\n")
    )
    inventory_fn = CARD[CARD.index("inventory() {") : CARD.index("step7_block() {")]
    printer = failed_fn.rstrip().splitlines()[-2]
    assert printer == (
        "sed -n '/^# --- 7\\. /,$p' \"$0\" || echo 'step 7 of this card could not be read here: type its lines from the card itself'"
    ), "what is printed LAST is step 7 of the card, whole: no command picked out of it"
    # what that sed prints, byte for byte: from the first line that matches its address to the end of the file
    card_lines = CARD.splitlines(keepends=True)
    first = next(i for i, line in enumerate(card_lines) if re.match(r"^# --- 7\. ", line))
    assert card_lines[first].startswith("# --- 7. the end: ")
    printed = "".join(card_lines[first:])
    assert printed == CARD[CARD.index("\n# --- 7. ") + 1 :]
    assert (
        "sleep 5\n" in printed
        and "pgrep -u chl-accept-1" in printed
        and 'rm -r "$BUILD"' in printed
    )
    assert "sudo userdel -r chl-accept-1" in printed and printed.index(
        "sudo loginctl terminate-user"
    ) < printed.index("sudo userdel -r")
    assert (
        "ENABLED (a stop only stops them" in inventory_fn
        and "made by this run (the card's mark" in inventory_fn
        and "the copied assets at $GIVEN" in inventory_fn
        and "your build scratch stays at $BUILD" in end_fn
        and "this is step 7 of the card, printed whole" in failed_fn
        and "CL-745" in CARD
    )
    assert (
        lines.index("OWNER_STEP=not-run")
        < lines.index("trap card_end EXIT")
        < next(i for i, line in enumerate(lines) if line.startswith("sudo"))
    )
    assert "sudo cp -a $CHECKOUT/scripts/accept-owner.sh $GIVEN/accept-owner.sh" in lines
    assert "sudo cp -a $CHECKOUT/scripts/pty_feed.py $GIVEN/pty_feed.py" in lines
    same_env = (
        lines[accept].split(" systemd-run ")[0].replace("--label accept ", "--label accept-owner ")
    )
    assert (
        lines[owner_line].split(" systemd-run ")[0].replace(" sudo -n -u ", " sudo -u ") == same_env
    )  # the same user, the same environment and port as the acceptance


def test_the_units_are_the_codes_own_list_and_each_is_judged_by_positive_evidence() -> None:
    line = next(line for line in STEP.splitlines() if line.startswith("units=("))
    assert (
        tuple(line.removeprefix("units=(").removesuffix(")").split()) == service_cmd.UNITS
    )  # read from the code, not retyped
    assert (
        'state=$(timeout -k 5 30 systemctl --user show -p LoadState --value "$u" 2>/dev/null) || return 2'
        in STEP
    )  # a failed query is "could not inspect"
    assert '[ "$state" = not-found ] || return 1' in STEP


def test_every_request_has_an_end_and_every_status_check_needs_the_commands_own_success() -> None:
    code = [line.strip() for line in STEP.splitlines() if not line.lstrip().startswith("#")]
    assert [line for line in code if "curl " in line and not line.startswith("for tool in")] == [
        'curl --connect-timeout "$max" --max-time "$max" -fsS "$1"'
    ]
    assert (
        sum("[ \"$st_code\" -eq 0 ] && grep -q '^service: active$'" in line for line in code) == 2
    )  # e and g: a green status, then the content
    assert any(
        'grep -Fxq -e "RED: the install has no owner"' in line
        and '[ "$st_code" -eq "$EXIT_RED" ]' in line
        for line in code
    )


def test_every_timeout_has_a_kill_after_and_every_outside_command_is_bounded() -> None:
    code = [line.strip() for line in STEP.splitlines() if not line.lstrip().startswith("#")]
    for line in code:
        if line.startswith("for tool in"):
            continue
        for found in re.finditer(
            r"(?<![\w-])timeout ", line
        ):  # the word itself, not --connect-timeout
            assert line.startswith("timeout -k ", found.start()), line
    for word in (
        "systemctl ",
        "journalctl ",
        "getent ",
        "sudo -n",
        "ss -ltnH",
        "ps -o",
        "id -u",
        "id -n",
    ):
        for line in code:
            called = re.sub(r'"[^"]*"', '""', line)  # a word inside a sentence is not a call
            if word in called and not line.startswith("for tool in"):
                assert "timeout -k " in called, (word, line)
    raw = [line for line in code if '"$crewhub" service' in line]
    assert raw == [
        'timeout -k 10 "$s" "$crewhub" service "$@"',  # svc
        'bounded 90 "$crewhub" service stop >/dev/null 2>&1 || true',  # the exit trap
        'out=$(feed 120 --answer "$EXPECT_UNINSTALL_PROMPT=manifest-id:$xc/service.json" -- "$crewhub" service uninstall --purge-data) && code=0 || code=$?',
        'out=$(feed "$deadline" "${args[@]}" -- "$crewhub" service owner "$1") && code=0 || code=$?',
    ]
    assert [line for line in code if '"${tool[@]}"' in line] == [
        'users_tool() { timeout -k 10 60 "${tool[@]}" "$@"; } # the host tool, within 60 s'
    ]
    assert 'timeout -k 10 $((d + 30)) python3 -I "$assets/pty_feed.py" --deadline "$d" "$@"' in code


def test_no_command_substitution_hides_its_status_in_a_test() -> None:
    code = [line for line in STEP.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if '[ "$(' in line or "[ $(" in line], (
        "capture first, test the status, then compare"
    )
    assert not [line for line in code if line.strip().startswith("for ") and "$(" in line]
    assert "set -Eeuo pipefail" in STEP  # the ERR trap also reaches the functions


def test_any_exit_puts_back_what_the_step_started_or_moved_and_says_so() -> None:
    """Read as text: the trap acts on a real service and a real manifest, and the repository's test rule starts no process, so it is not RUN here."""
    body = STEP[STEP.index("on_exit() {") : STEP.index("on_exit_all() {")]
    assert "stop_server" in body
    assert '\tif [ "$service_started" != 1 ]; then' in body and "\telse\n" in body
    assert "nothing of this step's service is running (the second bootstrap had not begun)" in body
    assert "\tstop_server || true" in body
    assert (
        'bounded 90 "$crewhub" service stop >/dev/null 2>&1 || true' in body
    )  # the product's own stop, with an end and a kill-after
    assert (
        "the throwaway service is stopped" in body
        and "the throwaway service could NOT be stopped (the stop $bounded_how)" in body
    )
    assert "no crewhub command was installed to stop it with" in body
    assert (
        '[ -e "$xc/service.json.aside" ] && [ ! -e "$xc/service.json" ] && [ ! -L "$xc/service.json" ]'
        in body
    )
    assert "rm " not in body
    assert STEP.index("trap on_exit_all EXIT") < STEP.index("start_case uninstall")
    assert STEP.index("service_started=1") < STEP.index(
        "bounded 900 script"
    )  # from the moment the bootstrap BEGINS
    assert (
        'mv "$xc/service.json" "$xc/service.json.aside" || fail "the manifest could not be moved aside"\nmanifest_aside=1\n'
        in STEP
    )  # each move's status on its own line, the flag only after it
    stop = STEP[STEP.index("stop_server() {") : STEP.index("on_exit_all() {")]
    assert 'server_pgid=""\n\t\t\treturn 0' in stop and stop.count('server_pgid=""') == 1, (
        "the handle is kept until the group is confirmed gone"
    )
    assert "for sig in TERM KILL; do" in stop and "could NOT be stopped" in stop
    assert "pkill" not in STEP and "killall" not in STEP
    assert 'sed "s/x/y/"' not in STEP


def test_the_database_is_snapshotted_before_every_case_and_compared_right_after_each_command() -> (
    None
):
    """The coordinator's (a) and the order of (2): a snapshot right before each case; after EVERY command that could write (a refusal, the naming, a
    host-tool step), the database is read again at once and compared, before any later step could hide a change."""
    cases_line = next(line for line in STEP.splitlines() if line.startswith("CASES=("))
    cases = cases_line.removeprefix("CASES=(").removesuffix(")").split()
    for case in cases[cases.index("a-running") :]:
        text = STEP[STEP.index(f"start_case {case}\n") :]
        case_lines = text[: text.index("\npassed ")].splitlines()
        assert case_lines[1] == "db_begin", case
        for i, line in enumerate(case_lines):
            if line.startswith(("owner_cmd ", "out=$(svc 60 owner ", "users_tool ")):
                after = [n for n in case_lines[i + 1 :] if not n.startswith("keep ")]
                assert after[0].startswith("db_step ") and all(
                    n.startswith("keep ")
                    for n in case_lines[i + 1 : case_lines.index(after[0], i + 1)]
                ), (
                    case,
                    line,
                )  # compared IMMEDIATELY: only the saving of the captured output (a file in the scratch, no database) may come between
    assert (
        "\ndb_begin initial "
        in STEP[STEP.index("start_case no-owner-state\n") : STEP.index("start_case a-running\n")]
    )
    g = STEP[STEP.index("start_case g-named-once\n") :]
    g = g[: g.index("\npassed ")]
    steps = [line.split(" #")[0] for line in g.splitlines() if line.startswith("db_step ")]
    assert steps == [
        "db_step role:rob:admin",
        "db_step disabled:pat:1",
        "db_step same",
        "db_step disabled:pat:0",
        "db_step same",
    ]
    assert g.index("owner_cmd 60 -- rob\ndb_step same") < g.index(
        "users_tool enable pat"
    )  # the refusal before the recovery
    h = STEP[STEP.index("start_case h-no-manifest\n") :]
    assert h.index("db_step same") < h.index('mv "$xc/service.json.aside" "$xc/service.json"')
    begin = STEP[STEP.index("db_begin() {") : STEP.index("db_step() {")]
    step = STEP[STEP.index("db_step() {") : STEP.index("users_tool() {")]
    for body in (
        begin,
        step,
    ):  # 1 = not as expected, anything else (2, a time-out) = could not inspect: both FAIL
        assert (
            '[ "$rc" -ne 1 ] || fail ' in body
            and '[ "$rc" -eq 0 ] || fail ' in body
            and "could not inspect" in body
        )


class _Conn:
    """An in-memory database standing in for the install's file (the repository's test rule); `close` keeps it for the next read."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def execute(self, *a: object) -> sqlite3.Cursor:
        return self.db.execute(*a)  # type: ignore[arg-type]

    def close(self) -> None:
        pass


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "CREATE TABLE audit_entries (id INTEGER PRIMARY KEY, ts TEXT, actor_id TEXT, on_behalf_of TEXT, action TEXT, target_id TEXT,"
        " delegation_id TEXT, action_id TEXT, evidence TEXT, transition TEXT, outcome TEXT);"
        "CREATE TABLE users (principal_id TEXT PRIMARY KEY, role TEXT, disabled INTEGER, password_hash TEXT, cred_version INTEGER, updated_at TEXT);"
        "INSERT INTO users VALUES ('pat', 'admin', 0, 'h1', 0, 't0'), ('rob', 'member', 0, 'h2', 0, 't0');"
    )
    return db


def _helper(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str
) -> tuple[int, str]:
    """Run the step's own database reader (the text between its PY markers) in this process, on the in-memory database."""
    start = STEP.index("<<'PY'\n", STEP.index("db_py() {")) + len(
        "<<'PY'\n"
    )  # the reader's own block, not show_transcript's
    code = STEP[start : STEP.index("\nPY\n}", start)]
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: _Conn(db))
    monkeypatch.setattr(sys, "argv", ["-", "crewhub.db", *args])
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", out)
    try:
        exec(compile(code, "db_py", "exec"), {"__name__": "__main__"})
    except SystemExit as stop:
        return int(stop.code or 0), out.getvalue()
    return 0, out.getvalue()


NAMED_ROW = 'INSERT INTO audit_entries VALUES (1, \'t1\', \'pat\', NULL, \'owner.named\', \'pat\', NULL, NULL, \'{"before": "none", "proof": "password", "via": "host"}\', NULL, NULL)'


@pytest.mark.parametrize(
    ("change", "expect", "rc"),
    [
        ("", "same", 0),
        (
            "UPDATE users SET role = 'admin' WHERE principal_id = 'rob'",
            "same",
            1,
        ),  # a refusal that also promoted the member
        ("UPDATE users SET disabled = 1 WHERE principal_id = 'pat'", "same", 1),
        ("UPDATE users SET password_hash = 'h9' WHERE principal_id = 'rob'", "same", 1),
        ("INSERT INTO meta VALUES ('owner_named', 'rob')", "same", 1),
        (NAMED_ROW + "; INSERT INTO meta VALUES ('owner_named', 'pat')", "named:pat", 0),
        (
            "INSERT INTO meta VALUES ('owner_named', 'pat')",
            "named:pat",
            1,
        ),  # the key without its row
        (
            NAMED_ROW.replace("password", "other")
            + "; INSERT INTO meta VALUES ('owner_named', 'pat')",
            "named:pat",
            1,
        ),
        (
            NAMED_ROW
            + "; INSERT INTO meta VALUES ('owner_named', 'pat'); UPDATE users SET role = 'admin' WHERE principal_id = 'rob'",
            "named:pat",
            1,
        ),
        (
            "UPDATE users SET role = 'admin', updated_at = 't5', cred_version = 1 WHERE principal_id = 'rob'",
            "role:rob:admin",
            0,
        ),
        (
            "UPDATE users SET role = 'admin' WHERE principal_id = 'rob'; UPDATE users SET disabled = 1 WHERE principal_id = 'pat'",
            "role:rob:admin",
            1,
        ),
        (
            "UPDATE users SET disabled = 1, updated_at = 't5' WHERE principal_id = 'pat'",
            "disabled:pat:1",
            0,
        ),
    ],
)
def test_the_database_reader_sees_every_change_a_step_may_not_make(
    change: str, expect: str, rc: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db()
    snap, after = str(tmp_path / "db.snap"), str(tmp_path / "db.next")
    assert _helper(db, tmp_path, monkeypatch, "snap", snap, "initial")[0] == 0
    if change:
        db.executescript(change)
    code, printed = _helper(db, tmp_path, monkeypatch, "compare", snap, expect, after)
    assert code == rc, printed
    assert "before:" in printed and "after:" in printed  # it prints both sides of what it compared


def test_a_rewritten_audit_row_with_the_same_count_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db()
    db.executescript(NAMED_ROW + "; INSERT INTO meta VALUES ('owner_named', 'pat')")
    snap = str(tmp_path / "db.snap")
    assert _helper(db, tmp_path, monkeypatch, "snap", snap)[0] == 0
    db.execute("UPDATE audit_entries SET evidence = '{}' WHERE id = 1")
    assert _helper(db, tmp_path, monkeypatch, "compare", snap, "same", str(tmp_path / "n"))[0] == 1


def test_an_absent_key_and_a_stored_hyphen_print_differently_and_a_failed_read_is_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db()
    _code, absent = _helper(db, tmp_path, monkeypatch, "snap", str(tmp_path / "a"))
    db.execute("INSERT INTO meta VALUES ('owner_named', '-')")
    _code, hyphen = _helper(db, tmp_path, monkeypatch, "snap", str(tmp_path / "b"))
    assert "owner_named ABSENT" in absent and "owner_named '-'" in hyphen
    assert (
        _helper(db, tmp_path, monkeypatch, "snap", str(tmp_path / "c"), "initial")[0] == 1
    )  # not the starting state
    db.execute("DROP TABLE users")
    assert (
        _helper(db, tmp_path, monkeypatch, "snap", str(tmp_path / "d"))[0] == 2
    )  # could not inspect


def test_a_grep_that_could_not_run_is_a_failure_not_an_absence() -> None:
    """The coordinator's (c): only grep's status 1 means "no line"; 2 or more is "could not inspect"."""
    code = [line.strip() for line in STEP.splitlines() if not line.lstrip().startswith("#")]
    assert not [
        line for line in code if "! grep" in line or line.startswith(("if grep", "if ! grep"))
    ]
    for i, line in enumerate(code):
        if "grep " in line and "|| " in line and "_rc=$?" in line:
            name = line[line.index("|| ") + 3 : line.index("=$?")]
            after = "\n".join(code[i + 1 : i + 4])
            assert f'"${name}" -le 1 ]' in after or (
                f'"${name}" -ne 0 ]' in after and f'"${name}" -eq 1 ]' in after
            ), line
