"""CL-536 slice 9: the one-line bootstrap (`scripts/bootstrap.sh`) and the acceptance scripts, IN MEMORY. Nothing here starts a shell or runs a script: the member check that the
bootstrap embeds (a few lines of Python between `<<'PY'` and `PY`) is taken out of the script's text and run in this process against a tarball held in memory, with the file
operations replaced by a recording fake; the order of the steps, the curl flags, the key, the fingerprint, the tag pattern and the conditions of the gate scripts are read from
the text. The shell script itself (the download, minisign, the digest, the hand-over) and the acceptance scripts are covered by the GATE: `accept-bootstrap.sh --precheck`, then
the full run as the throwaway user (`scripts/accept-bootstrap-card.sh`)."""

import builtins
import hashlib
import io
import os
import re
import shutil
import sys
import tarfile
from functools import cache
from pathlib import Path

import pytest
import release_members
import service_extract

from public_copy import IS_PRIVATE_COPY, private_path

ROOT = Path(__file__).resolve().parents[3]
REAL_KEY = (ROOT / "signing" / "minisign.pub").read_text().strip()
TAG = "v2026.10.30"


def install_sh() -> str:
    return private_path("install.sh").read_text()


@cache
def tar_installer() -> str:
    """Keep the tarball readers testable with a synthetic legacy helper in the public copy."""
    if IS_PRIVATE_COPY or (ROOT / "install.sh").exists():
        return install_sh()
    return synthetic_installer((ROOT / release_members.NAME).read_bytes())


def synthetic_installer(raw: bytes) -> str:
    required, roots, members, size = release_members.parse(raw)
    return (
        "HELPER='\n"
        f"REQUIRED = {required!r}\nALLOWED_ROOTS = {roots!r}\n"
        f"MAX_MEMBERS = {members}\nMAX_BYTES = {size}\n'\n"
    )


@pytest.fixture
def script() -> str:
    return private_path("scripts/bootstrap.sh").read_text()


@cache
def check_source() -> str:
    text = private_path("scripts/bootstrap.sh").read_text()
    return text.split("<<'PY' || die", 1)[1].split("\n", 1)[1].split("\nPY\n", 1)[0]


@cache
def required_members() -> tuple[str, ...]:
    return service_extract.helper_lists(tar_installer())[0]


def release_tar(
    extra: dict[str, bytes] | None = None,
    drop: tuple[str, ...] = (),
    links: dict[str, str] | None = None,
    version: str = TAG,
    modes: dict[str, int] | None = None,
    hardlinks: dict[str, str] | None = None,
) -> bytes:
    installer = tar_installer()
    files: dict[str, bytes] = {name: b"x\n" for name in required_members()}
    files.update(
        {
            "RELEASE": f"version={version}\ncommit={'a' * 40}\n".encode(),
            "install.sh": installer.encode(),
            "clients/crewhub.py": b"print(1)\n",
        }
    )
    files.update(extra or {})
    for name in drop:
        files.pop(name, None)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = (
                len(data),
                (modes or {}).get(name, 0o755 if name.endswith(".py") else 0o644),
            )
            tar.addfile(info, io.BytesIO(data))
        for name, target in (hardlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.LNKTYPE, target
            tar.addfile(info)
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buf.getvalue()


class Fake:
    """What the embedded check wrote: files by path, folders made, and what it printed."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.dirs: list[str] = []
        self.handles: dict[int, str] = {}
        self.code: object = 0
        self.removed: list[str] = []

    def remove_tree(self, path: str) -> None:
        """`shutil.rmtree` on the fake: the folder and everything under it are gone."""
        self.removed.append(path)
        self.files = {p: v for p, v in self.files.items() if not p.startswith(path + "/")}
        self.dirs = [d for d in self.dirs if d != path and not d.startswith(path + "/")]


def run_member_check(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tar_bytes: bytes,
    tag: str = TAG,
    fail_at: str | None = None,
) -> tuple[Fake, str]:
    """Run the check the bootstrap embeds, in this process, on a tarball in memory; files, folders and the RELEASE read are a recording fake.
    `fail_at`: the create of that member fails as a full disk would (ENOSPC), after the members before it were written."""
    source = check_source()
    fake = Fake()
    real_tarfile_open = tarfile.open

    class Writer(io.BytesIO):
        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

        def close(self) -> None:
            fake.files[self.path] = self.getvalue()
            super().close()

    def fake_os_open(path: str, flags: int, mode: int = 0o777) -> int:
        if fail_at is not None and path.endswith("/" + fail_at):
            raise OSError(28, "No space left on device", path)
        fd = 100 + len(fake.handles)
        fake.handles[fd] = path
        return fd

    with monkeypatch.context() as patch:
        patch.setattr(
            tarfile,
            "open",
            lambda path, mode: real_tarfile_open(fileobj=io.BytesIO(tar_bytes), mode=mode),
        )
        patch.setattr(os, "mkdir", lambda path, mode=0o777: fake.dirs.append(path))
        patch.setattr(
            os, "makedirs", lambda path, mode=0o777, exist_ok=False: fake.dirs.append(path)
        )
        patch.setattr(os, "open", fake_os_open)
        patch.setattr(os, "fdopen", lambda fd, mode: Writer(fake.handles[fd]))
        patch.setattr(shutil, "rmtree", lambda path, ignore_errors=False: fake.remove_tree(path))
        patch.setattr(
            builtins, "open", lambda path, *a, **k: io.StringIO(fake.files[path].decode())
        )
        patch.setattr(sys, "argv", ["-", "/dl/release.tar.gz", "/work/release", tag])
        try:
            exec(compile(source, "bootstrap-member-check", "exec"), {"__name__": "__main__"})  # noqa: S102
        except SystemExit as stop:
            fake.code = stop.code
    return fake, capsys.readouterr().err


def test_a_good_release_passes_the_member_check_and_is_written_only_after_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, err = run_member_check(monkeypatch, capsys, release_tar())
    assert fake.code == 0 and err == ""
    assert fake.dirs[0] == "/work/release" and fake.files["/work/release/RELEASE"].startswith(
        f"version={TAG}".encode()
    )
    assert set(required_members()) <= {
        path.removeprefix("/work/release/") for path in fake.files
    }, "every required member was written"
    assert all(path.startswith("/work/release/") and ".." not in path for path in fake.files), (
        "only below the destination"
    )


def test_an_extraction_that_fails_half_way_is_one_sentence_a_failure_and_leaves_no_folder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-672 (the coordinator's condition 5): the catch swallows nothing. The exit is not 0, the answer is one line (no traceback), and the
    half-written folder is removed. What this cannot see: the script's EXIT trap (`cleanup`) then removes the whole private work folder too."""
    fake, err = run_member_check(monkeypatch, capsys, release_tar(), fail_at="clients/crewhub.py")
    assert fake.code == 1
    assert (
        err
        == "crewhub: the release could not be extracted into its folder (No space left on device)\n"
    )
    assert fake.removed == ["/work/release"]
    assert fake.files == {} and fake.dirs == [], "nothing of the half-made release is left"


@pytest.mark.parametrize(
    ("label", "build", "sentence"),
    [
        (
            "a link",
            lambda: release_tar(links={"scripts/l": "/etc"}),
            "a link, a special file or a set-id member",
        ),
        (
            "a set-id member",
            lambda: release_tar(modes={"compose.yaml": 0o4755}),
            "a link, a special file or a set-id member",
        ),
        (
            "a hard link",
            lambda: release_tar(hardlinks={"scripts/h": "RELEASE"}),
            "a link, a special file or a set-id member",
        ),
        ("a name with ..", lambda: release_tar({"scripts/../evil": b"x"}), "an unsafe member name"),
        ("an absolute name", lambda: release_tar({"/etc/evil": b"x"}), "an unsafe member name"),
        (
            "an unexpected top-level name",
            lambda: release_tar({"evil/x": b"x"}),
            "an unexpected top-level member",
        ),
        (
            "a required member missing",
            lambda: release_tar(drop=("services/api/uv.lock",)),
            "lacks a required member",
        ),
        ("no install.sh", lambda: release_tar(drop=("install.sh",)), "no install.sh"),
        (
            "RELEASE for another version",
            lambda: release_tar(version="v1.0.0"),
            "does not name the release asked for",
        ),
    ],
)
def test_a_signed_tarball_with_a_bad_member_is_refused_before_anything_is_written(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    label: str,
    build,
    sentence: str,  # noqa: ANN001
) -> None:
    fake, err = run_member_check(monkeypatch, capsys, build())
    if label == "RELEASE for another version":
        assert fake.code == 1 and sentence in err, (
            err
        )  # the one check that needs the files: it is the last, and the whole folder is removed by the script's cleanup
        return
    assert fake.code == 1 and sentence in err, (label, err)
    assert fake.dirs == [] and fake.files == {}, (
        "nothing was written: the destination is not even made"
    )


def test_the_steps_run_in_the_order_the_design_says(script: str) -> None:
    """Read from the script's text: the signature, then the digest, then the member check, then (inside the check) every refusal before the first write, then the hand-over."""
    source = check_source()
    order = [
        script.index('minisign -V -m "$work/dl/SHA256SUMS"'),
        script.index('have=$(sha256sum "$work/dl/$name"'),
        script.index('[ "$have" = "$want" ]'),
        script.index('"$python" -I -S - "$work/dl/$name"'),
        script.index('if [ "$verify_only" -eq 1 ]'),
        script.index("service install --release-dir"),
    ]
    assert order == sorted(order), order
    assert script.index("fetch ") < order[0], (
        "everything is downloaded before the signature is checked, nothing is extracted before it"
    )
    writes = source.index("os.mkdir(dest")
    assert all(
        source.index(marker) < writes
        for marker in (
            "m.issym()",
            "parts[0] not in roots",
            "required if r not in names",
            "number(found[",
        )
    ), "every refusal is before the first write"
    assert "|| die" in script.split("<<'PY'")[1].split("\n")[0], "a failed check stops the script"
    assert (
        re.search(r'--verify-only"\s*\]; then\s+verify_only=1\s+shift', script)
        and "Nothing was installed." in script
    )


def test_the_downloads_follow_redirects_but_only_to_https(script: str) -> None:
    assert re.search(
        r'curl -fsS --location --max-redirs \d+ --proto "=\$scheme" --proto-redir "=https"', script
    ), "a redirect to http is refused by curl itself"
    assert "scheme=${BASE_URL%%://*}" in script and 'case "$scheme" in https | http)' in script


def test_the_tag_pattern_accepts_release_tags_and_nothing_that_could_be_an_option_or_a_path(
    script: str,
) -> None:
    pattern = re.search(r"grep -Eq '(\^v\?\[0-9\][^']*)'", script)
    assert pattern is not None
    rx = re.compile(pattern.group(1))
    for good in ("v2026.10.30", "2026.10.30", "v0.0.0-accept1", "v1"):
        assert rx.search(good), good
    for bad in ("../x", "v1;rm", "a b", "-o", "", "v1\nv2"[:2] + "/x", "v" + "1" * 60):
        assert not rx.fullmatch(bad), bad


def test_the_handover_gives_the_installer_a_terminal_and_the_callers_path(script: str) -> None:
    assert "(: </dev/tty)" in script and "</dev/tty" in script, (
        "from a pipe the installer still gets the terminal when there is one"
    )
    assert "trap cleanup EXIT HUP INT TERM" in script, "the private folder goes whatever happens"
    assert (
        "PATH=$CALLER_PATH" in script
        and "CALLER_PATH=${PATH:-" in script.split("PATH=/usr/local/bin")[0]
    ), "uv in the caller's path is found"
    assert 'case "$work" in\n\t"${TMPDIR:-/tmp}"/crewhub-bootstrap.*)' in script, (
        "the private folder is removed only if it is the one this script made"
    )


def test_the_key_in_the_script_is_the_release_key_and_its_fingerprint_is_the_one_the_docs_print() -> (
    None
):
    SCRIPT = private_path("scripts/bootstrap.sh").read_text()  # noqa: N806
    assert re.search(r'^PUBKEY="' + re.escape(REAL_KEY) + r'" # BOOTSTRAP-KEY', SCRIPT, re.M), (
        "the script carries signing/minisign.pub"
    )
    assert re.search(r'^BASE_URL="https://dl\.crewhub\.dev" # BOOTSTRAP-BASE', SCRIPT, re.M), (
        "one constant, the real host"
    )
    assert (
        SCRIPT.count("BOOTSTRAP-BASE") == 1
        and SCRIPT.count("BOOTSTRAP-KEY") == 1
        and SCRIPT.count("BOOTSTRAP-PATH") == 1
    )
    docs = private_path("docs/install.md").read_text()
    assert hashlib.sha256(REAL_KEY.encode()).hexdigest() in docs, (
        "docs/install.md prints the fingerprint the script computes"
    )
    assert REAL_KEY in docs and "dl.crewhub.dev/install" in docs
    assert private_path("scripts/bootstrap.sh").stat().st_mode & 0o111, "executable"
    body = SCRIPT.split("set -eu")[1]
    assert not re.search(r"\beval\b", body) and not re.search(r"\|\s*(ba)?sh\b", body), (
        "the script runs nothing it downloaded as shell"
    )
    assert "proves nothing on its own" in SCRIPT and "key sha256: $fingerprint" in SCRIPT, (
        "it prints the fingerprint and says what that is worth"
    )


def test_the_asset_names_are_the_ones_the_release_script_makes(script: str) -> None:
    make = private_path("scripts/make-release-assets.sh").read_text()
    assert (
        "crewhub-loops-$tag.tar.gz" in make
        and "SHA256SUMS" in make
        and "SHA256SUMS.minisig" in make
    )
    assert 'name="crewhub-loops-$tag.tar.gz"' in script


def test_the_acceptance_scripts_keep_the_coordinators_conditions_by_their_text() -> None:
    """The scripts themselves are covered by the gate (`--precheck`, then the full run as the throwaway user), never run by a test. What a test can pin, from the text alone: the
    conditions that must not be edited away."""
    accept = private_path("scripts/accept-bootstrap.sh").read_text()
    make = private_path("scripts/accept-make-release.sh").read_text()
    code = [line.split("#", 1)[0] for line in accept.splitlines()]
    for line in code:
        if "systemctl" in line and "printf" not in line:
            assert "--user" in line, line  # never a system manager
        assert not re.search(r"\brm\b", line), line  # it deletes nothing by itself
        assert "grep -q" not in line or "|" not in line.split("grep -q")[0], (
            line
        )  # no grep -q at the end of a pipe under pipefail
    assert "--bind 127.0.0.1" in accept and "0.0.0.0" not in "".join(code), "loopback only"
    assert "fport=$((10#$fport_raw))" in accept and accept.index("10#") < accept.index(
        "809[0-9]"
    ) < accept.index('"$fport" 8420 8421'), (
        "the port is normalised before the forbidden and in-use checks"
    )
    assert "cap_ok || refuse" in accept and "memory.max" in accept, "no memory cap, no run"
    assert 'export TMPDIR="$scratch/tmp"' in accept and 'export TMPDIR="$work/tmp"' in make, (
        "every child works inside the scratch"
    )
    assert "sudo -n true" in accept and "docker | sudo | wheel" in accept, (
        "no sudo and no docker group"
    )
    assert "ACCEPTANCE INCOMPLETE" in accept and "\n".join(code).count("exit 3") == 2, (
        "precheck and a missing user manager are incomplete, never OK"
    )
    assert accept.index('if [ "$mode" = precheck ]; then') < accept.index(
        "systemctl --user show-environment"
    ), "precheck stops before the first systemctl"
    precheck_part = accept.split('if [ "$mode" = precheck ]; then')[1].split("fi", 1)[0]
    assert "exit 3" in precheck_part and "systemctl" not in precheck_part.replace(
        "no systemctl", ""
    )
    assert 'kill -- "-$server_pgid"' in accept and "trap" in accept, (
        "the file server is ended by its own process group"
    )
    assert (
        'journalctl --user --no-pager -n 5000 >"$scratch/journal.txt"' in accept
        and "cannot be read" in accept
    ), "an unreadable journal is a FAIL"
    assert "leaks.txt" in accept and "journal.txt" in accept, (
        "the leak checks collect into a file first"
    )
    assert (
        "infra/web.Dockerfile" in make
        and 'node_run=(mise exec "node@$want_node" --)' in make
        and "mise install node@$want_node, nothing was made" in make
    )
    assert "MISE_AUTO_INSTALL=0" in make and '[[ $under == "v$want_node."* ]]' in make, (
        "the pinned node is checked before anything is made and never installed"
    )
    assert '${node_run[@]+"${node_run[@]}"} scripts/make-release-assets.sh' in make, (
        "the build runs under the pinned node"
    )
    assert make.index("# END node") < make.index('mkdir -m 0755 "$out"'), (
        "a missing node is refused before anything is made"
    )
    assert (
        "good.keyline" in make and 'CHL_RELEASE_PUBLIC_KEY="$out/private/good.keyline"' in make
    ), "the release script gets a file with ONLY the key line"
    assert (
        '[ "$head_now" = "$expected" ]' in make and 'git -C "$here" status --porcelain' in make
    ), "the release is made only from the commit the card names, clean"


# The card script's ONE check of HOME, as text: a case on the quoted value; `*[!...]*` refuses any other character (a newline, a space, a glob
# character), `/`, `*/..` and `*/../*` refuse the root and a dot-dot part, and only `/?*` (an absolute path) passes.
HOME_CASE = (
    'case "$HOME" in /|*/..|*/../*|*[!A-Za-z0-9._/+-]*) echo "HOME must be an absolute path of the characters A-Z a-z 0-9 . _ / + - (no space, no newline, no glob character), with no .. part and not / alone: refused"; exit 1 ;; '
    '/?*) ;; *) echo "HOME must be an absolute path of the characters A-Z a-z 0-9 . _ / + - (no space, no newline, no glob character), with no .. part and not / alone: refused"; exit 1 ;; esac'
)


def _printed_text_left_out(line: str) -> str:
    """CL-745, NARROW: the text inside an `echo "..."`'s quotes is printed for a person, not run, so a word in it (a look line such as `sudo ls -ld
    <path>`) is not a read. Left out ONLY when that quoted text holds no command substitution (no `$(` and no backquote): a substitution inside
    double quotes IS executed and still counts."""
    return re.sub(
        r'echo "([^"]*)"',
        lambda m: m.group(0) if ("$(" in m.group(1) or "`" in m.group(1)) else 'echo ""',
        line,
    )


def test_only_printed_text_without_a_substitution_is_left_out_of_the_reads() -> None:
    look = 'if [ $X = y ]; then echo "look with: sudo ls -ld /home/chl-accept-1"; fi'
    assert _printed_text_left_out(look) == 'if [ $X = y ]; then echo ""; fi'
    with_sub = (
        'echo "found: $(cat /home/chl-accept-1/x)"'  # executed inside the quotes: still a read
    )
    assert _printed_text_left_out(with_sub) == with_sub
    with_tick = 'echo "found: `cat /home/chl-accept-1/x`"'
    assert _printed_text_left_out(with_tick) == with_tick
    assert re.search(
        r"(^|[\s(`])cat\s", _printed_text_left_out(with_sub)
    )  # still counted as a read


def test_the_command_list_of_the_card_keeps_the_conditions() -> None:
    cards = private_path("scripts/accept-bootstrap-card.sh").read_text()
    commands = [
        line for line in cards.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    text = "\n".join(commands)
    assert "astral.sh" not in text and not re.search(r"\bcurl\b", text) and "| sh" not in text, (
        "no installer from the internet on this host"
    )
    assert (
        "sudo install -o chl-accept-1 -m 0755 $UV /home/chl-accept-1/.local/bin/uv" in text
        and "\nsha256sum $UV\n" in text
        and "\nsudo sha256sum /home/chl-accept-1/.local/bin/uv\n" in text
        and "cmp $UV" in text
    ), "the host's own uv, hashed before and after"
    assert (
        "sudo chown -R chl-accept-1: $GIVEN" in text
        and "GIVEN=/home/chl-accept-1/accept-assets-$STAMP" in text
        and "CHL_ACCEPT_ASSETS=$GIVEN" in text
    ), "the assets live in a folder the user owns"
    assert (
        "private" not in text
        and "$OUT/work" not in text
        and "*" not in text.replace("${ENTRY#*:*:*:*:*:}", "").replace(HOME_CASE, "")
    ), "exact paths: no globs, no secret keys, no build scratch"
    assert text.index("sudo useradd") < text.index("sudo cp -a") < text.index("sudo chown -R"), (
        "the user exists before the copy"
    )
    assert (
        'sudo useradd --home-dir /home/chl-accept-1 --create-home --shell /bin/bash --comment "$RUN_COMMENT" chl-accept-1'
        in text
    ), "no extra groups, a fixed home"
    assert (
        "COMMIT=${1:-}" in text
        and 'if [ -z "$COMMIT" ]; then' in text
        and "put-the-40-character" not in cards
    ), "the commit is the first argument; the file is never edited"
    assert text.index('if [ -z "$COMMIT" ]; then') < text.index("expr $COMMIT :"), (
        "a missing argument gets a sentence, not an expr error"
    )
    assert (
        "first argument" in cards.lower().split("\nset -eu\n")[0]
        and "never edit the file" in cards.lower().split("\nset -eu\n")[0]
    ), "the header says so"
    assert (
        "sudo sha256sum /home/chl-accept-1/.local/bin/uv" in text
        and "sudo cmp $UV /home/chl-accept-1/.local/bin/uv" in text
        and "readlink -f $UV" in text
    ), "the copy is read with sudo: its home is mode 700"
    readers = (
        "sha256sum",
        "cmp",
        "cat",
        "ls",
        "stat",
        "readlink",
        "grep",
        "head",
        "tail",
        "find",
        "du",
        "file",
        "diff",
        "test",
    )
    inside = [
        i
        for i, line in enumerate(commands)
        if re.search(
            r"(^|[\s(`])("
            + "|".join(readers)
            + r")\s",  # also right after $( or a backquote: a substitution is run
            _printed_text_left_out(line).replace("sudo ", "", 1),
        )
        and (
            "/home/chl-accept-1" in line.replace("/home/chl-accept-1:/bin/bash", "")
            or "$GIVEN" in line
        )
    ]
    assert (
        inside
        and inside == list(range(inside[0], inside[-1] + 1))
        and all(commands[i].startswith("sudo ") for i in inside)
    ), "every read inside that home is ONE block of consecutive sudo lines"
    assert (
        len(inside) == 2 and "sha256sum" in commands[inside[0]] and "cmp" in commands[inside[1]]
    ), "and it is the uv comparison only"
    for line in commands:  # every command that names a path inside the throwaway user's home runs with sudo (or as that user), never as a plain read
        if "/home/chl-accept-1" in line.replace("/home/chl-accept-1:/bin/bash", ""):
            assert "sudo " in line or line.startswith("GIVEN="), line
    entry_test = 'test "${ENTRY#*:*:*:*:*:}" = "/home/chl-accept-1:/bin/bash"'
    assert text.rindex(entry_test) < text.index("sudo userdel -r chl-accept-1"), (
        "the passwd entry's home is checked right before the deletion"
    )
    # The coordinator's order: every value is checked and the release is built BEFORE the first sudo line; the user step can be repeated
    first_sudo = min(
        text.index(marker)
        for marker in ("sudo -v", "sudo useradd", "sudo loginctl", "sudo install", "sudo cp")
    )
    for check in (
        "expr $COMMIT : '^[0-9a-f]\\{40\\}$'",
        "expr $PORT :",
        "test $HEAD_NOW = $COMMIT",
        'test -z "$CHANGES"',
        'test ! -e "$BUILD"',
        'accept-make-release.sh "$OUT" $COMMIT',
    ):
        assert text.index(check) < first_sudo, check
    assert text.index("sudo -v") == first_sudo and "sudo" not in text[
        : text.index("sudo -v")
    ].replace("ekinsol-gate-slot", ""), "no sudo before the checks and the build"
    assert (
        "getent passwd chl-accept-1 >/dev/null || PW_RC=$?" in text
        and "getent group chl-accept-1 >/dev/null || GR_RC=$?" in text
        and "if [ $PW_RC -eq 0 ] || [ $GR_RC -eq 0 ]; then echo " in text
        and text.index("if [ $PW_RC -eq 0 ] || [ $GR_RC -eq 0 ]; then") < first_sudo
    ), (
        "CL-745: an existing account or group of that name: the card refuses to start, before anything is made"
    )
    assert (
        "if [ $PW_RC -ne 0 ] && [ $PW_RC -ne 2 ]; then" in text
        and "if [ $GR_RC -ne 0 ] && [ $GR_RC -ne 2 ]; then" in text
    ), "any other getent answer is a stop"
    assert (
        '\nsudo useradd --home-dir /home/chl-accept-1 --create-home --shell /bin/bash --comment "$RUN_COMMENT" chl-accept-1\n'
        in text
    ), (
        "the card always makes its user itself, bound to this run in its comment field: it never reuses one"
    )
    assert 'test "$GROUP_LIST" = "chl-accept-1"' in text and text.index(entry_test) < text.index(
        "sudo loginctl enable-linger"
    ), "the user the card made is exactly the expected one before anything else is done with it"
    assert (
        text.count("ps -u chl-accept-1 -o pid,user,args || true") == 2
        and "PGREP_RC=$?" in text
        and "-ne 1" in text
        and "-eq 0" in text
    ), "an empty process list is fine, a pgrep error is a stop"
    assert 'accept-make-release.sh "$OUT" $COMMIT' in text and "COMMIT=" in text, (
        "the release is made from the commit the card names"
    )
    assert "accept-1073" not in cards and "crewhub-loops.worktrees" not in cards, (
        "no fixed worktree: the folder may be gone"
    )
    assert (
        "CHECKOUT=${2:-}" in text
        and 'if [ -z "$CHECKOUT" ]; then CHECKOUT=$(cd "$(dirname "$0")/.." && pwd); fi' in text
        and text.index("CHECKOUT=${2:-}") < text.index("COMMIT=${1:-}")
    ), "the checkout is the second argument, else the folder this file lives in"
    plain = "if [ -n \"$(printf '%s' \"$CHECKOUT\" | tr -d 'A-Za-z0-9._/+-')\" ]; then"
    assert text.index(plain) < text.index("expr $CHECKOUT :"), (
        "the characters of the value are refused (quoted, no glob) BEFORE any unquoted use of it; the expr shape check comes after"
    )
    # HOME: ONE case on the QUOTED value (no word splitting, no command substitution), this exact pattern, before the first use
    assert HOME_CASE in commands, (
        "the HOME check is exactly this case statement, on a line of its own"
    )
    assert commands[:2] == ["LC_ALL=C", "export LC_ALL"] and commands.index(
        "LC_ALL=C"
    ) < commands.index(HOME_CASE), (
        "the C locale is set first, before the case: its ranges mean ASCII only, whatever the caller's locale"
    )
    assert (
        text.index(HOME_CASE)
        < text.index('BUILD="$HOME/chl-accept-build-$STAMP"')
        < text.index('OUT="$BUILD/assets"')
        < text.index('test ! -e "$BUILD"')
        < text.index('mkdir -m 0700 "$BUILD"')
    ), "HOME is judged before the build folder is named, tested or made"
    before = text[: text.index(HOME_CASE)]
    assert before.count("$HOME") == 1 and 'it is: $HOME"' in before, (
        "before the check HOME is only printed, inside quotes"
    )
    prefix = 'test "${BUILD#"$HOME"/chl-accept-build-}" != "$BUILD"'
    for line in commands:  # every later use of HOME, BUILD and OUT is inside double quotes (the prefix test nests them on purpose)
        if line in (HOME_CASE, prefix):
            continue
        for word in ("$HOME", "$BUILD", "$OUT"):
            at = line.find(word)
            while at != -1:
                assert line[:at].count('"') % 2 == 1, line
                at = line.find(word, at + 1)
    assert "type the lines in ONE shell" not in cards, (
        "the header does not promise what does not hold (COMMIT is overwritten, $0 is the shell)"
    )
    assert text.index("expr $CHECKOUT :") < text.index(
        "test -f $CHECKOUT/scripts/accept-make-release.sh"
    ), (
        "an odd path is a stop before the checkout is read; its head must still be the commit the card names (a moving checkout is refused below)"
    )
    assert "mise" not in text and "node" not in text.replace("accept-make-release", ""), (
        "the node is chosen by the release maker itself, not by this list"
    )
    assert (
        "STAMP=$(date +%Y%m%d%H%M%S)" in text
        and 'BUILD="$HOME/chl-accept-build-$STAMP"' in text
        and 'OUT="$BUILD/assets"' in text
    ), "a fresh folder per run"
    assert (
        'mkdir -m 0700 "$BUILD"' in text
        and 'test "${BUILD#"$HOME"/chl-accept-build-}" != "$BUILD"' in text
    ), "mkdir refuses an existing folder; the removal only of a folder of this kind"
    assert text.index('test "${BUILD#"$HOME"/chl-accept-build-}"') < text.index('rm -r "$BUILD"'), (
        "checked right before the removal of exactly that folder"
    )
    prefix_test = 'test "${BUILD#"$HOME"/chl-accept-build-}" != "$BUILD"'
    assert (
        text.index(prefix_test) < text.index('chmod -R u+w "$BUILD"') < text.index('rm -r "$BUILD"')
    ), (
        "the run's read-only git objects are made writable first, so rm does not stop at a prompt; the prefix test stays first"
    )
    assert 'rm -r "$BUILD"' in text and "set -eu" in text and "sudo userdel -r chl-accept-1" in text
    unquoted = [re.sub(r"\"[^\"]*\"", "", line) for line in commands if line != HOME_CASE]
    assert not any(";" in line and not line.startswith("if ") for line in unquoted), (
        "one command per line"
    )
