"""CL-592.8 C2: the command line reads its closed word lists from the generated mirror `clients/vocab.py`. This table is written FIRST, out in full, and passes on the code BEFORE the change
and the same file passes AFTER it: the nine blocks of `crewhub.py` (words and ORDER), the two sentence tables whole (every sentence and exit code), the two lead-start filters over all 22 answers plus
`no_skill` and an invented word, and the `choices` of every `--kind` and `--where` of the parser. `SETUP_ONLY_ANSWERS` and `AUTH_ERROR_CODES` stay literals of the command line (nothing is aligned).
The script is loaded ONCE for the file (the existing tests load it the same way)."""

import argparse
import functools
import importlib.util
import types
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import STATUS_BY_CODE

CLIENTS = Path(__file__).resolve().parents[3] / "clients"


@functools.cache
def cli() -> Any:
    spec = importlib.util.spec_from_file_location(
        "crewhub_cli_word_lists_under_test", CLIENTS / "crewhub.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ANSWERS = (
    "ok", "no_herdr", "no_program", "not_logged_in", "no_api", "no_key", "pane_busy", "name_taken", "not_your_team", "folder_untrusted", "start_unproven",
    "start_unconfirmed", "old_python", "no_lead", "no_postman", "no_lane", "no_session", "in_use", "lane_exists", "already_running", "restarted", "stale",
)  # fmt: skip
SETUP_ONLY = (
    "no_lead",
    "no_postman",
    "no_skill",
    "in_use",
    "lane_exists",
    "already_running",
    "restarted",
)
AUTH = {
    "agent_disabled",
    "ambiguous_auth",
    "invalid_api_key",
    "origin_forbidden",
    "too_many_attempts",
    "unauthenticated",
    "user_disabled",
}

OWNER = {
    "login_ended": ('this login has ended (it expired, was revoked, or its web session ended): run  eval "$(crewhub login)"  again', 3),
    "pairing_not_allowed": ("the server does not let a terminal login call that route: update crewhub, or use the web", 3),
    "operation_unsupported": ("this server cannot do that with a login yet", 2),
    "too_many_requests": ("10 requests of this login are open already: approve or decline them in the web, then try again", 1),
    "not_approved": ("the request is not approved yet", 1),
    "request_ended": ("the request ended (declined or expired): run the command again", 1),
    "request_used": ("this request was already carried out", 1),
    "request_stale": ("something changed while you waited (the project, the agent or its lane): nothing was written; run the command again", 1),
    "not_your_team": ("a login can only do this for a plain lead (not the crewhub lead, the postman, a router or a protected name)", 1),
    "exists": ("an agent with that name already exists: choose another name", 1),
    "conflict": ("the agent already has a key, or its state does not allow this: nothing was changed", 1),
    "authority_files": ("the lanes of this install belong to its files, not to the database: the owner changes them in the files", 1),
    "too_many_attempts": ("too many tries on this request: wait a few seconds, then run the command again", 1),
}  # fmt: skip

CLONE = {
    "cloned": "the repo was cloned",
    "not_empty": "the folder {folder} already holds files, so nothing was cloned: empty it or choose another root folder, then run crewhub lead new again",
    "no_gh": "gh is not installed on this computer: install it, sign in (gh auth login), then run crewhub lead new again",
    "not_signed_in": "gh is not signed in on this computer: run gh auth login, then run crewhub lead new again",
    "no_folder": "this computer has no usable folder for the project (it is not here, or cannot be made): nothing was cloned",
    "unsafe_folder": "the folder {folder} cannot be used (a link, or a folder that others can write into): nothing was cloned",
    "exists_not_folder": "{folder} is a file, not a folder: nothing was cloned",
    "failed": "the repo could not be cloned: it may not exist, or this login cannot read it",
    "timeout": "the clone took longer than 10 minutes: nothing was kept",
    "too_big": "the repo is bigger than 2 GiB: nothing was kept",
}  # fmt: skip

PROGRAMS = ("claude", "codex", "opencode")
PLACES = ("split", "tab", "space")
TICKET_KINDS = ("task", "feature", "bug", "question", "grill")
CHOICES = [
    ("doctor", "--kind", PROGRAMS),
    ("models refresh", "--kind", PROGRAMS),
    ("models list", "--kind", PROGRAMS),
    ("agent start", "--kind", PROGRAMS),
    ("agent start", "--where", PLACES),
    ("lead new", "--kind", PROGRAMS),
    ("lead new", "--where", PLACES),
    ("lead start", "--kind", PROGRAMS),
    ("lead start", "--where", PLACES),
    ("setup", "--kind", PROGRAMS),
    ("ticket new", "--kind", TICKET_KINDS),
    ("ticket subtask add", "--kind", TICKET_KINDS),
    ("ticket progress", "--kind", ("start", "update", "done", "question")),
    ("milestone ticket new", "--kind", TICKET_KINDS),
    ("lane start", "--where", PLACES),
]


def test_the_nine_blocks_are_these_words_in_this_order() -> None:
    found = cli()
    assert found.STATUSES == ("backlog", "planned", "in_progress", "review", "done")
    assert found.WHERE_WORDS == PLACES
    assert (
        set(found.ANSWERS) == set(ANSWERS) and len(found.ANSWERS) == 22
    )  # a SET: the order of `ANSWERS` is visible nowhere (only `word in ANSWERS`), so C2 may join the mirror's two lists
    assert found.KINDS == PROGRAMS
    assert (
        found.SETUP_ONLY_ANSWERS == SETUP_ONLY
    )  # a literal of the command line: `no_skill` is only local, the server's list has `stale` and `start_unconfirmed`
    assert found.HOST_TASK_WORDS == (
        "ok",
        "no_twg",
        "not_signed_in",
        "timeout",
        "too_big",
        "failed",
        "unknown_task",
        "bad_values",
    )
    assert set(found.AUTH_ERROR_CODES) == AUTH and isinstance(
        found.AUTH_ERROR_CODES, frozenset
    )  # a literal of the command line
    assert not hasattr(found, "NEW_ANSWERS")


def test_every_auth_code_of_the_command_line_is_a_key_of_the_servers_error_table() -> None:
    assert AUTH <= set(STATUS_BY_CODE)


def test_the_two_sentence_tables_are_whole_every_sentence_and_exit_code() -> None:
    found = cli()
    assert dict(found.OWNER_SENTENCES) == OWNER and list(found.OWNER_SENTENCES) == list(OWNER)
    assert dict(found.CLONE_SENTENCES) == CLONE and list(found.CLONE_SENTENCES) == list(CLONE)


FILTER = 'word if word in ANSWERS and word not in SETUP_ONLY_ANSWERS and word != "start_unconfirmed" else "start_unproven"'
PASSES = {
    "ok",
    "no_herdr",
    "no_program",
    "not_logged_in",
    "no_api",
    "no_key",
    "pane_busy",
    "name_taken",
    "not_your_team",
    "folder_untrusted",
    "start_unproven",
    "old_python",
    "no_lane",
    "no_session",
    "stale",
}


@pytest.mark.parametrize("word", [*ANSWERS, "no_skill", "bogus"])
def test_the_two_lead_start_filters_give_this_word_for_every_answer(word: str) -> None:
    source = (CLIENTS / "crewhub.py").read_text()
    assert (
        source.count(FILTER) == 2
    )  # the two places that turn a start word into the one the server takes (agent start and the lane runner)
    found = cli()
    got = eval(
        FILTER,
        {"word": word, "ANSWERS": found.ANSWERS, "SETUP_ONLY_ANSWERS": found.SETUP_ONLY_ANSWERS},
    )  # noqa: S307 - the line of the script, with its own names
    assert got == (word if word in PASSES else "start_unproven")


def test_the_choices_of_every_kind_and_where_option_of_the_parser() -> None:
    found: list[tuple[str, str, tuple[str, ...]]] = []

    def walk(parser: argparse.ArgumentParser, path: list[str]) -> None:
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    walk(sub, [*path, name])
            elif (
                action.option_strings
                and action.choices is not None
                and set(action.option_strings) & {"--kind", "--where"}
            ):
                found.append((" ".join(path), action.option_strings[-1], tuple(action.choices)))

    walk(cli().build_parser(), [])
    assert found == CHOICES


# ---------------------------------------------------------------------------------------------------------- the load at import: a missing or broken mirror ends the command with ONE sentence
NOT_USABLE = "crewhub: vocab.py next to crewhub is not usable:"
NOT_USABLE_SENTENCE = "crewhub: vocab.py next to crewhub is not usable: the program cannot start; install or update it again"
GOOD = "\n".join(
    f"{name} = ('a', 'b')"
    for name in (
        "STATUSES",
        "OWNER_VERDICTS",
        "LANE_PLACEMENTS",
        "LEAD_START_ANSWERS",
        "SETUP_ANSWERS",
        "PROGRAM_KINDS",
        "HOST_TASK_WORDS",
        "CLONE_WORDS",
    )
)


def fake_loader(monkeypatch: pytest.MonkeyPatch, source: str | BaseException) -> None:
    def load_helper(name: str) -> tuple[Any, Any]:
        assert name == "vocab"
        if isinstance(
            source, BaseException
        ):  # whatever it is given, a SystemExit included (an `Exception` test would let it fall through to `compile`)
            raise source
        return types.ModuleType("vocab"), compile(source, "vocab.py", "exec")

    monkeypatch.setattr(cli(), "load_helper", load_helper)


@pytest.mark.parametrize(
    ("source", "starts"),
    [
        (FileNotFoundError("vocab.py"), "crewhub: vocab.py is missing next to crewhub"),
        ("HELPER_REFUSED", "the file rule said no"),  # the loader's own sentence is kept as it is
        (
            SyntaxError("invalid syntax"),
            "crewhub: vocab.py next to crewhub is not usable:",
        ),
        (
            "raise RuntimeError('boom')",
            "crewhub: vocab.py next to crewhub is not usable:",
        ),
        (
            GOOD.replace("CLONE_WORDS = ('a', 'b')", "OTHER = 1"),
            "crewhub: vocab.py next to crewhub is not usable:",
        ),  # a required name missing
        (
            GOOD.replace("STATUSES = ('a', 'b')", "STATUSES = ['a', 'b']"),
            "crewhub: vocab.py next to crewhub is not usable:",
        ),  # not a tuple
        (
            GOOD.replace("STATUSES = ('a', 'b')", "STATUSES = ()"),
            "crewhub: vocab.py next to crewhub is not usable:",
        ),  # empty
        (
            "raise SystemExit(0)",
            NOT_USABLE,
        ),  # a file that ends the process "quietly" while it runs: refused, status 1
        (
            "raise SystemExit('first line\\nsecond line')",
            NOT_USABLE,
        ),  # a text of two lines chosen by the file: never shown
        (SystemExit(0), NOT_USABLE),  # raised by the loader itself
        (
            "raise type('A\\nB', (Exception,), {})()",
            NOT_USABLE,
        ),  # an error whose NAME holds a newline: its name is never shown
    ],
)
def test_a_missing_or_broken_vocab_ends_the_command_with_one_sentence_and_exit_1(
    monkeypatch: pytest.MonkeyPatch, source: str | BaseException, starts: str
) -> None:
    fake_loader(
        monkeypatch,
        cli().HelperRefused("the file rule said no") if source == "HELPER_REFUSED" else source,
    )
    with pytest.raises(SystemExit) as stopped:
        cli()._load_vocab()
    message = stopped.value.code
    assert (
        isinstance(message, str) and message.startswith(starts) and "\n" not in message
    )  # a string code: printed once on stderr, exit 1
    if starts == NOT_USABLE:
        assert (
            message == NOT_USABLE_SENTENCE
        )  # fixed text: nothing of the file, not even the name of its error


def test_a_good_vocab_loads_and_a_sentence_table_that_names_other_words_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_loader(monkeypatch, GOOD)
    assert cli()._load_vocab().STATUSES == ("a", "b")
    assert cli()._words_with_texts(("a", "b"), {"b": 2, "a": 1}, "x") == {
        "a": 1,
        "b": 2,
    }  # the order is the mirror's
    for texts in ({"a": 1}, {"a": 1, "b": 2, "c": 3}, {"a": 1, "c": 3}):
        with pytest.raises(SystemExit) as stopped:
            cli()._words_with_texts(("a", "b"), texts, "the owner sentences")
        assert (
            stopped.value.code
            == "crewhub: the owner sentences and vocab.py name different words: the program cannot start; install or update it again"
        )


def test_a_real_import_of_a_copy_with_a_broken_vocab_beside_it_stops_with_the_one_sentence(
    tmp_path: Path,
) -> None:
    """What a person would see: the script's text up to and including its load of vocab.py is imported from a folder of its own, with `hostpath.py` and a vocab.py that ends the process quietly beside it; the import stops at the load, with the one sentence
    (a string code: printed once, exit 1), before anything else of the script has run."""
    here = tmp_path / "clients"
    here.mkdir(mode=0o755)
    source = (CLIENTS / "crewhub.py").read_text()
    stop = "_vocab = _load_vocab()\n"
    assert source.count(stop) == 1
    (here / "crewhub.py").write_text(
        source[: source.index(stop) + len(stop)]
    )  # the script's own text up to and including the load: nothing after it can run, and compiling the whole file would cost 0.14 s
    (here / "hostpath.py").write_bytes((CLIENTS / "hostpath.py").read_bytes())
    for name in ("crewhub.py", "hostpath.py"):
        (here / name).chmod(0o644)
    (here / "vocab.py").write_text("raise SystemExit(0)\n")
    (here / "vocab.py").chmod(0o644)
    spec = importlib.util.spec_from_file_location(
        "crewhub_copy_with_broken_vocab", here / "crewhub.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(SystemExit) as stopped:
        spec.loader.exec_module(module)
    assert stopped.value.code == NOT_USABLE_SENTENCE
    assert not hasattr(module, "ANSWERS") and not hasattr(
        module, "main"
    )  # nothing after the load had run
