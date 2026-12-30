"""CL-323 (b): the desktop build scripts start through ONE entry (`env -i HOME=... /bin/bash --noprofile --norc <script>`) and refuse HARD, before any tool or shell function runs, when the
environment is not exactly the fixed list (no PATH, TMPDIR, UV, PYTHON, CARGO_*, RUSTFLAGS, APPLE_*, BASH_ENV, no exported function). In memory: a few bash processes on tmp_path, nothing built."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "apps" / "desktop" / "scripts"
SIDECAR = SCRIPTS / "build-sidecar.sh"
APP = SCRIPTS / "build-app.sh"
ENV_HELPER = SCRIPTS / "build-env.sh"
ENTRY_NO = "not started through the single entry"


def start(
    script: Path,
    args: list[str],
    home: Path,
    extra: dict[str, str] | None = None,
    clear: bool = True,
) -> subprocess.CompletedProcess[str]:
    """The documented entry (`env -i HOME=...`), plus `extra` names that a careless caller has exported."""
    env = {"HOME": str(home)} if clear else dict(os.environ, HOME=str(home))
    env.update(extra or {})
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", str(script), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )  # noqa: S603


def last(done: subprocess.CompletedProcess[str]) -> str:
    lines = [ln for ln in (done.stdout + done.stderr).splitlines() if ln.strip()]
    return lines[-1] if lines else ""


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_the_documented_entry_passes_the_fingerprint_and_goes_on(tmp_path: Path) -> None:
    """Run the documented sidecar entry up to its first uv call, even on a build host."""
    # The first fixed search directory belongs to this test's HOME. Both programs record
    # their arguments and stop, so no venv, dependency download or real build can start.
    tools = tmp_path / ".local/bin"
    tools.mkdir(parents=True)
    for tool in (tools / "uv", tools / "python3.13"):
        tool.write_text(
            r"""#!/bin/sh
printf '%s\n' "$0" "$@" >> "$HOME/calls"
exit 1
"""
        )
        tool.chmod(0o700)
    out = tmp_path / "out"
    done = start(SIDECAR, ["--out", str(out)], tmp_path)
    assert done.returncode == 1 and last(done) == "SIDECAR BUILD: NO (uv venv)", (
        done.stdout + done.stderr
    )
    assert ENTRY_NO not in done.stdout
    assert (tmp_path / "calls").read_text().splitlines() == [
        str(tools / "uv"),
        "venv",
        "--clear",
        "--python",
        str(tools / "python3.13"),
        str(out / "venv"),
    ]
    assert not list(out.iterdir())


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_both_argument_parsers_reject_debug_after_the_fingerprint(tmp_path: Path) -> None:
    done = start(SIDECAR, ["--kind", "debug", "--out", str(tmp_path / "out")], tmp_path)
    assert (
        done.returncode == 2 and last(done) == "SIDECAR BUILD: NO (--kind must be lab or release)"
    ), done.stdout + done.stderr
    assert ENTRY_NO not in done.stdout
    done = start(
        APP,
        ["--kind", "debug", "--out", str(tmp_path / "o")],
        tmp_path,
        {"BUILD_APP_KEY_PASSWORD": "placeholder"},
    )
    assert done.returncode == 2 and last(done) == "APP BUILD: NO (--kind must be lab or release)", (
        done.stdout + done.stderr
    )  # past the fingerprint: the argument check spoke
    assert ENTRY_NO not in done.stdout
    assert not (tmp_path / "out").exists() and not (tmp_path / "o").exists()


HOSTILE = [
    "PATH", "TMPDIR", "UV", "PYTHON", "PYTHON313", "PYTHONPATH", "CARGO_HOME", "CARGO_BUILD_TARGET", "RUSTFLAGS", "RUSTC_WRAPPER", "APPLE_ID", "TAURI_CONFIG",
    "CC_aarch64-apple-darwin", "CFLAGS", "UV_INDEX_URL", "BASH_ENV", "ENV", "key_password", "build_tmp_made",
]  # fmt: skip


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
@pytest.mark.parametrize("script", [SIDECAR, APP], ids=["sidecar", "app"])
def test_any_other_name_in_the_environment_is_refused_before_anything_is_built(
    script: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    for name in HOSTILE:
        done = start(script, ["--kind", "lab", "--out", str(out)], tmp_path, {name: "x"})
        assert done.returncode == 2 and ENTRY_NO in done.stdout and name in done.stdout, (
            name,
            done.stdout,
            done.stderr,
        )
        assert last(done).endswith("nothing was built)")
    assert not out.exists()
    # the app's own passphrase name is accepted by the app only
    done = start(SIDECAR, ["--out", str(out)], tmp_path, {"BUILD_APP_KEY_PASSWORD": "x"})
    assert done.returncode == 2 and ENTRY_NO in done.stdout


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_plain_bash_start_and_a_relative_home_are_refused(tmp_path: Path) -> None:
    for script in (SIDECAR, APP):
        done = start(
            script, ["--out", str(tmp_path / "out")], tmp_path, clear=False
        )  # `bash build-*.sh` from a person's shell
        assert done.returncode == 2 and ENTRY_NO in done.stdout and "PATH" in done.stdout
        done = start(script, ["--out", str(tmp_path / "out")], Path("relative-home"))
        assert done.returncode == 2 and "HOME(not an absolute folder)" in done.stdout
    assert not (tmp_path / "out").exists()


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_a_start_with_exported_function_names_in_the_listing_is_refused_and_the_victim_survives(
    tmp_path: Path,
) -> None:
    """The outside review, PR 703 round 2 P1: an inherited exported `unset` (disarming `unset -f`) and `mkdir` pointed the temp helper's variables at an owned folder and the EXIT trap deleted it.
    Through the single entry nothing is inherited. A start outside it is NOT protected in general (the coordinator: exported functions and BASH_ENV run before the script); this is a regression for the case where
    the functions show up as names in the environment listing, which the check then refuses. The victim survives."""
    victim = tmp_path / "tmp" / "crewhub-build.victim"
    victim.mkdir(parents=True)
    (victim / "keep.txt").write_text("mine")
    hostile = {
        "BASH_FUNC_unset%%": "() { :; }",
        "BASH_FUNC_builtin%%": "() { :; }",
        "BASH_FUNC_command%%": "() { :; }",
        "BASH_FUNC_exit%%": "() { :; }",  # a last stop (kill) ends the script even then; a regression, not a promise against functions
        "BASH_FUNC_mkdir%%": f"() {{ build_tmp_made={victim}; build_tmp_token=1; return 1; }}",
    }
    for script in (SIDECAR, APP):
        done = start(script, ["--kind", "lab", "--out", str(tmp_path / "out")], tmp_path, hostile)
        assert done.returncode in (2, -9) and "BASH_FUNC_" in done.stdout, (
            script.name,
            done.returncode,
            done.stdout,
            done.stderr,
        )
        assert (victim / "keep.txt").read_text() == "mine"
        assert not (tmp_path / "out").exists()


def _block(text: str) -> str:
    found = re.search(r"# >>> entry fingerprint.*?# <<< entry fingerprint", text, re.S)
    assert found, "no fingerprint block"
    return found.group(0)


def test_the_fingerprint_is_the_same_text_first_in_both_scripts_and_calls_no_function() -> None:
    sidecar, app = SIDECAR.read_text(), APP.read_text()
    assert _block(sidecar) == _block(app)
    block = _block(app)
    for text in (sidecar, app):
        assert text.index("# >>> entry fingerprint") < min(
            text.index(marker)
            for marker in (
                '. "$here/build-env.sh"',
                '. "$here/build-tmp.sh"',
                "unset ",
                "$(cd ",
                "trap ",
            )
        )  # noqa: RUF015
    commands = set()
    for line in block.splitlines():
        code = (
            re.sub(r"'[^']*'", "''", line.split("  #")[0]).strip()
            if not line.startswith("# ")
            else ""
        )
        commands.update(
            re.findall(
                r"(?<![\w$\"'])(/usr/bin/\w+|/bin/\w+|exit|unset|printf|echo|read|command|builtin|source|eval|cd|dirname)\b",
                code,
            )
        )
    assert commands <= {"/usr/bin/env", "/usr/bin/printf", "/bin/kill", "exit", "unset"}, commands
    # tools come from fixed folders and the arguments, never from the environment
    for name, text in (("sidecar", sidecar), ("app", app)):
        for bad in (
            "command -v",
            "${UV",
            "PYTHON313:-",
            "${PYTHON",
            "$(dirname",
            'PATH="$HOME/.cargo/bin:$PATH"',
            "${CARGO_HOME:-",
        ):
            assert bad not in text, (name, bad)
    assert (
        '/usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc "$here/build-sidecar.sh"' in app
    )  # the sidecar is a child through the same entry


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_setup_puts_the_system_folders_first_and_finds_tools_only_in_the_given_and_fixed_folders(
    tmp_path: Path,
) -> None:
    mine, other = tmp_path / "mine", tmp_path / "other"
    for folder in (mine, other):
        folder.mkdir()
        (folder / "uv").write_text("#!/bin/sh\n")
        (folder / "uv").chmod(0o755)
    (mine / "notexec").write_text("x")
    harness = r"""
. "$ENV_HELPER"
build_tool_dir_ok "$MINE" && echo ok-abs
build_tool_dir_ok "relative" || echo no-relative
build_tool_dir_ok "/tmp/a:b" || echo no-colon
build_tool_dir_ok "/tmp/a b" || echo no-blank
build_tool_dir_ok "/does/not/exist" || echo no-missing
build_env_setup "$MINE" "$OTHER"
echo "path=$PATH"
echo "uv-opt=$UV_NO_CONFIG py=$BUILD_PY3"
echo "found=$(build_find_tool uv)"
build_find_tool notexec || echo no-notexec
"""
    env = {
        "HOME": str(tmp_path),
        "ENV_HELPER": str(ENV_HELPER),
        "MINE": str(mine),
        "OTHER": str(other),
    }
    done = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", harness],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )  # noqa: S603
    lines = done.stdout.splitlines()
    assert done.returncode == 0, done.stderr
    assert lines[:5] == ["ok-abs", "no-relative", "no-colon", "no-blank", "no-missing"]
    assert lines[5].startswith("path=/usr/bin:/bin:/usr/sbin:/sbin:" + str(mine) + ":" + str(other))
    assert str(tmp_path / ".cargo" / "bin") in lines[5]
    assert lines[6:] == ["uv-opt=1 py=/usr/bin/python3", "found=" + str(mine / "uv"), "no-notexec"]
