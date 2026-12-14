"""CL-342: a value typed into an agent's pane is QUOTED, not refused for a space (the owner's Mac: the app's key folder is under 'Application Support').
In memory: the line is read back with shlex.split, no shell is started."""

import shlex

import pytest

from test_start_proof import load_crewhub

APP_SECRETS = "/Users/user/Library/Application Support/be.ekinsol.crewhub/secrets"
APP_SOCKET = "/Users/user/Library/Application Support/be.ekinsol.crewhub/run/api.sock"


def test_a_key_folder_and_a_socket_with_a_space_are_typed_quoted_and_read_back_exactly(
    monkeypatch,
) -> None:
    monkeypatch.delenv("CREWHUB_LOOPBACK_PORT", raising=False)
    cli = load_crewhub()
    cli.check_typed_values(
        APP_SOCKET, APP_SECRETS, "main", "/Users/user/My Work"
    )  # what stopped `crewhub setup`
    exports = cli.pane_exports(
        [("CREWHUB_AGENT", "boing")], APP_SOCKET, cli.Path(APP_SECRETS), None, kind="claude"
    )
    lines = cli.export_lines(exports)
    typed = "; ".join(lines)
    words = shlex.split(typed.replace("; export", "\nexport"))
    assert words == [
        "export",
        "CREWHUB_AGENT=boing",
        "export",
        f"CREWHUB_SOCKET={APP_SOCKET}",
        "export",
        f"CREWHUB_SECRETS_DIR={APP_SECRETS}",
    ]
    assert (
        "\n" not in typed.replace("\n", "", 0) and typed.count("'") == 4
    )  # one quoted word per spaced value


def test_a_line_without_special_characters_is_byte_identical_to_what_it_was(monkeypatch) -> None:
    monkeypatch.delenv("CREWHUB_LOOPBACK_PORT", raising=False)
    cli = load_crewhub()
    exports = cli.pane_exports(
        [("CREWHUB_AGENT", "boing")],
        "/run/crewhub-loops/api.sock",
        cli.Path("/etc/example/secrets/crewhub-loops"),
        "/home/a.b/.claude-x",
        kind="claude",
    )
    assert cli.export_lines(exports) == [
        "export CREWHUB_AGENT=boing",
        "export CREWHUB_SOCKET=/run/crewhub-loops/api.sock",
        "export CREWHUB_SECRETS_DIR=/etc/example/secrets/crewhub-loops",
        "export CLAUDE_CONFIG_DIR=/home/a.b/.claude-x",
    ]


@pytest.mark.parametrize(
    "bad", ["/a\nrm -rf ~", "/a\rb", "/a\x00b", "/a\x1bb", "/a\x7fb", "/a\u2028b"]
)
def test_a_value_with_a_newline_or_another_control_character_is_refused(bad: str) -> None:
    cli = load_crewhub()
    with pytest.raises(cli.CliError):
        cli.pane_exports(
            [("CREWHUB_AGENT", "boing")], "/run/api.sock", cli.Path(bad), None, kind="claude"
        )
    with pytest.raises(cli.CliError):
        cli.check_typed_values("/run/api.sock", bad, "main", "/work")
    for relative in ("api.sock", "/a/../b"):  # absolute and no '..' stay
        with pytest.raises(cli.CliError):
            cli.check_typed_values("/run/api.sock", relative, "main", "/work")


def test_a_value_that_is_not_plain_is_always_in_single_quotes_so_zsh_expands_nothing() -> None:
    cli = load_crewhub()
    for value in ("/Users/user/:=sh", "/Users/it's here", "/a b/$HOME/`x`"):
        line = cli.export_lines([("CLAUDE_CONFIG_DIR", value)])[0]
        assert line.startswith("export CLAUDE_CONFIG_DIR='") and line.endswith("'"), line
        assert shlex.split(line) == ["export", f"CLAUDE_CONFIG_DIR={value}"]
