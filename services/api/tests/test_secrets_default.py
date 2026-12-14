"""CL-491 A2, PR 3a: the default of the secrets folder is ONE rule on every platform, looked up only when it is NEEDED; the refusal that is said today gains
ONE guiding clause only when the caller named no folder (the variable not set or empty) AND the default folder does not exist.

Threat model: an honest mistake (a person or a script calls without the variable; an operator's keys stand in an older root-created folder), not hostile code.
THE ONE INVARIANT: a caller that names a folder gets exactly that folder; a caller that names none gets the default; no other folder is read or written.
In memory, with a FAKE home everywhere (the real home is never looked up); every assert that could hold a path is a plain bool with a message without one."""

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from test_start_proof import CLIENTS, load_crewhub

SEED = Path(__file__).resolve().parents[3] / "scripts/shots/seed.py"


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    return load_crewhub()


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_default_is_one_rule_on_every_platform() -> None:
    hostpath = _load("hostpath_for_test", CLIENTS / "hostpath.py")
    linux = hostpath.default_secrets_dir(platform="linux", home="/h")
    darwin = hostpath.default_secrets_dir(platform="darwin", home="/h")
    assert linux == "/h/.config/crewhub-loops/secrets"
    assert darwin == linux


def _named(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    else:
        monkeypatch.setenv("CREWHUB_SECRETS_DIR", value)


def _refusal(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, default: Path, named: str | None
) -> Any:
    """The refusal of reading an agent key file that is not there; `named` is the caller's CREWHUB_SECRETS_DIR (None: unset)."""
    monkeypatch.setattr(cli, "DEFAULT_SECRETS_DIR", str(default))
    _named(monkeypatch, named)
    folder = Path(cli.secrets_dir())
    with pytest.raises(cli.CliError) as refused:
        cli.read_key_file(folder / "agent-demo.key", cli.KEY_FORMAT, "chl_")
    return refused.value


@pytest.mark.parametrize(
    ("default_exists", "named", "hinted"),
    [
        (
            False,
            None,
            True,
        ),  # nothing named, the default folder does not exist: today's sentence + ONE clause pointing at the variable
        (False, "", True),  # an EMPTY variable names nothing: the same as not set
        (
            True,
            None,
            False,
        ),  # the default folder exists but holds no key: today's sentence, word for word
        (
            False,
            "named",
            False,
        ),  # the variable IS set and its folder does not exist: today's sentence (the person named it)
    ],
    ids=[
        "unset-and-no-default-folder",
        "empty-and-no-default-folder",
        "default-folder-without-key",
        "named-folder-missing",
    ],
)
def test_the_guided_refusal_only_when_nothing_is_named_and_the_default_folder_is_missing(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    default_exists: bool,
    named: str | None,
    hinted: bool,
) -> None:
    default = tmp_path / "home" / ".config" / "crewhub-loops" / "secrets"
    if default_exists:
        default.mkdir(parents=True, mode=0o700)
    error = _refusal(
        cli,
        monkeypatch,
        default,
        str(tmp_path / "named-but-missing") if named == "named" else named,
    )
    said = str(error)
    assert error.code == cli.EXIT_AUTH  # the same exit code in every row
    starts_as_today = said.startswith("the key file ") and " is not usable: " in said
    assert starts_as_today, "the sentence does not begin as today's"
    has_hint = said.endswith("; " + cli.SECRETS_HINT)
    assert has_hint is hinted, "the hint is there when it should not be, or missing"
    assert ("not set or empty" in said) is hinted


def test_the_hint_names_no_host_path(cli: ModuleType) -> None:
    assert "/etc" not in cli.SECRETS_HINT
    assert cli.SECRETS_HINT.startswith("no folder ~/.config/crewhub-loops/secrets")
    assert (
        len(cli.SECRETS_HINT) <= 120
    )  # one short clause: a lane's RESULT line keeps 300 characters of the whole sentence


def test_the_same_hint_rides_on_the_no_key_answers(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    default = tmp_path / "missing-default"
    monkeypatch.setattr(cli, "DEFAULT_SECRETS_DIR", str(default))
    _named(monkeypatch, None)
    word, detail, _ = cli.lead_key_answer("loop-lead", default, False)
    assert word == "no_key"
    assert detail.endswith(cli.SECRETS_HINT), "the hint is missing on the no_key answer"
    default.mkdir()
    word, detail, _ = cli.lead_key_answer("loop-lead", default, False)
    assert word == "no_key"
    unchanged = (
        detail
        == f"the key file agent-loop-lead.key is not in {default}: `lead start` never makes or registers a key"
    )
    assert unchanged, "the no_key sentence changed although the folder exists"


def _no_password_entry(cli: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """A uid with no entry in the password database (a container run with a bare user id): the lookup raises KeyError, as `pwd` does."""

    def missing(**_: Any) -> str:
        raise KeyError("getpwuid(): uid not found")

    monkeypatch.setattr(cli, "DEFAULT_SECRETS_DIR", None)
    monkeypatch.setattr(cli.hostpath, "default_secrets_dir", missing)


def test_no_password_entry_with_the_variable_set_works_as_before(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, str(tmp_path))
    same = cli.secrets_dir() == str(tmp_path)
    assert same, "a named folder is not used as it is"


def test_no_password_entry_and_no_variable_is_one_sentence_not_a_traceback(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    with pytest.raises(cli.CliError) as refused:
        cli.secrets_dir()
    assert str(refused.value) == cli.SECRETS_NO_HOME
    assert refused.value.code == cli.EXIT_AUTH
    with pytest.raises(
        cli.Answer
    ) as answered:  # the roads that answer with a fixed word: no_key, the same sentence
        cli.secrets_dir_answer()
    assert answered.value.word == "no_key"
    assert answered.value.detail == cli.SECRETS_NO_HOME


class _Refusing:
    """An API whose request fails as a missing key does when nothing can be resolved: the CliError of `secrets_dir`, no HTTP status."""

    def __init__(self, cli: ModuleType, *_: Any) -> None:
        self._cli = cli

    def request(self, *_: Any) -> Any:
        raise self._cli.CliError(self._cli.SECRETS_NO_HOME, self._cli.EXIT_AUTH)


def test_no_entry_no_folder_the_admin_road_answers_no_key(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, point 1 (admin_request): the answer word no_key with the one sentence, and no_key's exit code."""
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    with pytest.raises(cli.Answer) as answered:
        cli.admin_request(_Refusing(cli), "GET", "/api/agents")
    assert answered.value.word == "no_key"
    assert answered.value.detail == cli.SECRETS_NO_HOME
    assert cli.ANSWER_EXIT["no_key"] == cli.EXIT_AUTH


def test_no_entry_no_folder_the_lead_check_answers_no_key(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, point 1 (lead_caller_check): no_key with the one sentence."""
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    monkeypatch.delenv("CREWHUB_AGENT", raising=False)
    monkeypatch.setattr(cli, "AdminApi", lambda *a, **k: _Refusing(cli))
    monkeypatch.setattr(cli, "Api", lambda *a, **k: _Refusing(cli))
    assert cli.lead_caller_check("boss") == ("no_key", cli.SECRETS_NO_HOME)


def test_no_entry_no_folder_the_doctor_says_no_key_and_exits_1(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, point 2 (the doctor): its own structured no_key check, resolved inside it; the doctor's exit code for a check that is not ok is 1."""
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    check = cli._look_key("demo")
    assert (check.name, check.answer, check.detail) == ("key", "no_key", cli.SECRETS_NO_HOME)
    assert cli.EXIT_ERROR == 1


def test_no_entry_no_folder_a_first_key_request_is_answered_no_key(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, point 3 (first_key_for): the word no_key, so the start request is answered; nothing is made and nothing is sent."""
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    sent: list[Any] = []
    api = SimpleNamespace(host_id="hs_x", request=lambda *a: sent.append(a))
    assert cli.first_key_for(api, "rq_1", "demo") == "no_key"
    assert sent == []


@pytest.mark.parametrize(
    ("script", "existing"),
    [
        ("gen-agent-key.sh", "sys.exit('gen-agent-key: cannot create key file"),
        ("team-probe.sh", 'cannot read the key file $key_file" >&2; exit 1; }'),
    ],
)
def test_no_entry_no_folder_the_scripts_exit_as_their_existing_refusal(
    script: str, existing: str
) -> None:
    """Round 2, point 4: a failed lookup in the two scripts exits 1, the status of each script's existing refusal (a missing folder, a missing key).
    Read from the script (a test starts no process): the lookup's failure line, and the existing refusal it must match."""
    text = (CLIENTS.parent / "scripts" / script).read_text()
    lookup = [line for line in text.splitlines() if "has no entry in the password database" in line]
    assert len(lookup) == 1
    assert lookup[0].rstrip().endswith("exit 1; }")
    assert (
        existing in text
    )  # gen-agent-key's sys.exit(message) and team-probe's refusal both end with status 1


def test_no_entry_no_folder_setup_records_its_own_no_key_step(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Third read, P1 (the space setup and the session setup): setup's own structured no_key step, never an uncaught Answer; its exit code is no_key's (3).
    The three places use the ONE helper (read from the code: the setups need a live world to be run in memory)."""
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    steps: list[dict[str, str]] = []
    assert cli._setup_secrets_folder(steps) is None
    assert steps == [
        {
            "step": "secrets folder",
            "answer": "no_key",
            "detail": cli.SECRETS_NO_HOME,
            "again": "crewhub setup",
        }
    ]
    assert cli.ANSWER_EXIT["no_key"] == 3
    import inspect

    for function in (cli.run_space_setup, cli.run_setup):
        source = inspect.getsource(function)
        uses_helper = "_setup_secrets_folder(steps)" in source
        assert uses_helper, "a setup does not resolve through its helper"
        assert "secrets_dir_answer()" not in source, (
            "a setup can still raise an Answer outside a handler"
        )


def test_no_entry_no_folder_a_failed_key_read_is_not_looked_up_again(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Third read, P2: the handlers' sentence comes from the key reader's OWN failure; nothing asks the password database again."""
    asked: list[int] = []

    def counting(**_: Any) -> str:
        asked.append(1)
        raise KeyError("getpwuid(): uid not found")

    monkeypatch.setattr(cli, "DEFAULT_SECRETS_DIR", None)
    monkeypatch.setattr(cli.hostpath, "default_secrets_dir", counting)
    _named(monkeypatch, None)
    failure = cli.CliError(cli.SECRETS_NO_HOME, cli.EXIT_AUTH)
    assert (
        cli.missing_key_sentence("your admin key file is missing or not usable", failure)
        == cli.SECRETS_NO_HOME
    )
    assert asked == []


def test_no_entry_no_folder_host_credentials_answer_as_a_missing_folder(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Third read, P2 (the host key road): with no entry and nothing named, the missing folder's CliError with exit 3, as `host_key_file` refuses a folder it
    cannot read; no traceback."""
    _no_password_entry(cli, monkeypatch)
    _named(monkeypatch, None)
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(tmp_path / "no-host-toml"))
    with pytest.raises(cli.CliError) as refused:
        cli.host_credentials()
    assert str(refused.value) == cli.SECRETS_NO_HOME
    assert refused.value.code == cli.EXIT_AUTH


def test_the_mcp_key_read_resolves_once(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Third read, P2 (MCP, CREWHUB_KEY_FILE): `checked_key_file` resolves the folder ONCE and hands it to the key read."""
    asked: list[int] = []
    folder = tmp_path.resolve() / "home" / ".config" / "crewhub-loops" / "secrets"
    folder.mkdir(parents=True, mode=0o700)

    def counting(**_: Any) -> str:
        asked.append(1)
        return str(folder)

    monkeypatch.setattr(cli, "DEFAULT_SECRETS_DIR", None)
    monkeypatch.setattr(cli.hostpath, "default_secrets_dir", counting)
    _named(monkeypatch, None)
    monkeypatch.setenv("CREWHUB_KEY_FILE", str(folder / "agent-demo.key"))
    with pytest.raises(cli.CliError):  # the file is not there: today's missing-key refusal
        cli.McpApi("demo")._key()
    assert asked == [1]


def _seed(monkeypatch: pytest.MonkeyPatch, home: Path | None) -> Any:
    """The shots seed with a FAKE password-database entry (`home`; None: no entry)."""
    seed = _load("shots_seed_secrets", SEED)

    def lookup(_uid: int) -> Any:
        if home is None:
            raise KeyError("getpwuid(): uid not found")
        return SimpleNamespace(pw_dir=str(home))

    monkeypatch.setattr(seed.pwd, "getpwuid", lookup)
    return seed


def test_the_shots_seed_refuses_every_secrets_folder_it_is_told_of_and_any_under_etc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seed = _seed(monkeypatch, tmp_path / "fake-home")
    real = (
        tmp_path / "the-hosts-real-secrets"
    )  # stands for a host's real folder, which its `crewhub` wrapper exports
    real.mkdir()
    key = str(real / "agent-x.key")
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(real))
    monkeypatch.delenv("CHL_SECRETS_DIR", raising=False)
    assert seed.forbidden_in(key) is not None, "the folder CREWHUB_SECRETS_DIR names is not refused"
    assert seed.forbidden_in(str(real)) is not None, "the named folder itself is not refused"
    monkeypatch.delenv("CREWHUB_SECRETS_DIR")
    monkeypatch.setenv("CHL_SECRETS_DIR", str(real))
    assert seed.forbidden_in(key) is not None, "the folder CHL_SECRETS_DIR names is not refused"
    monkeypatch.delenv("CHL_SECRETS_DIR")
    assert seed.forbidden_in(key) is None, "a throwaway folder that nothing names is refused"
    company = (
        "/etc/" + "examplecorp" + "/secrets/crewhub-loops"
    )  # built here: no folder of any host is written in the test
    assert seed.forbidden_in(company + "/agent-x.key") == "a secrets folder under /etc"
    assert seed.forbidden_in("/etc/hosts") is None
    default = str(tmp_path / "fake-home" / ".config" / "crewhub-loops" / "secrets")
    assert seed.forbidden_in(default + "/agent-x.key") is not None, (
        "the (fake) default folder is not refused"
    )


def test_the_shots_seed_without_a_password_entry_stops_with_a_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed(monkeypatch, None)
    monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    monkeypatch.delenv("CHL_SECRETS_DIR", raising=False)
    with pytest.raises(seed.Stop) as stopped:
        seed.forbidden_in("/nowhere/x")
    assert "password database" in str(stopped.value)
