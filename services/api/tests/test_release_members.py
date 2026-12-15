"""CL-672 step 1: the release's member lists have ONE neutral home, `scripts/release-members.json`, read by the strict `clients/release_members.parse`.

ONE table of files (the good one and every refusal of the coordinator's condition 2) is run against EVERY reader, and every reader gives the same verdict per row:
  * the service updater (`service_extract.extract_release`, on a verified tarball held in memory, `FakeFs`);
  * the one-line bootstrap (`scripts/bootstrap.sh`): its member check, the python between `<<'PY'` and `PY`, taken out of the script's text and run in this
    process with the file operations replaced by a recording fake (`test_bootstrap.run_member_check`, as the bootstrap's own tests do);
  * the maker's check (`scripts/check_release_members.py --tar`, on a small temporary tarball: the subject is a file it opens by path);
  * `check.sh`'s step (`--tree`, the tree's own file replaced by the row).
A file that is present and wrong is refused by all of them; it never falls back to install.sh. A tarball WITHOUT the file (made before CL-672) is read through its
install.sh by the updater and the bootstrap (the fallback, for two releases), and refused by the maker (from now on every made release carries it). Invented values only."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import release_members
import service_extract

from fake_service_fs import FakeFs
from public_copy import private_path
from test_bootstrap import (
    ROOT,
    TAG,
    check_source,
    install_sh,
    release_tar,
    run_member_check,
    synthetic_installer,
    tar_installer,
)

NAME = release_members.NAME
GOOD_BYTES = (ROOT / NAME).read_bytes()
GOOD = json.loads(GOOD_BYTES)


def _spec() -> object:
    spec = importlib.util.spec_from_file_location(
        "check_release_members", ROOT / "scripts" / "check_release_members.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK = _spec()


def with_(**changes: object) -> bytes:
    data = dict(GOOD)
    for key, value in changes.items():
        if value is ...:
            data.pop(key)
        else:
            data[key] = value
    return json.dumps(data).encode()


ROWS: dict[str, bytes | None] = {
    "the good file": GOOD_BYTES,
    "an unknown key": with_(EXTRA=1),
    "a missing key": with_(MAX_BYTES=...),
    "REQUIRED is a string": with_(REQUIRED="RELEASE"),
    "ALLOWED_ROOTS is an object": with_(ALLOWED_ROOTS={"a": 1}),
    "MAX_MEMBERS is a string": with_(MAX_MEMBERS="50000"),
    "MAX_BYTES is a fraction": with_(MAX_BYTES=1.5),
    "MAX_MEMBERS is a boolean": with_(MAX_MEMBERS=True),
    "a limit of zero": with_(MAX_MEMBERS=0),
    "a limit below zero": with_(MAX_BYTES=-1),
    "MAX_MEMBERS above today's": with_(MAX_MEMBERS=50_001),
    "MAX_BYTES above today's": with_(MAX_BYTES=600 * 1024 * 1024 + 1),
    "an empty list": with_(REQUIRED=[]),
    "an empty name": with_(REQUIRED=[*GOOD["REQUIRED"], ""]),
    "an absolute name": with_(REQUIRED=[*GOOD["REQUIRED"], "/etc/x"]),
    "a name with ..": with_(REQUIRED=[*GOOD["REQUIRED"], "a/../b"]),
    "a name with an empty part": with_(REQUIRED=[*GOOD["REQUIRED"], "a//b"]),
    "a name ending in a slash": with_(REQUIRED=[*GOOD["REQUIRED"], "a/"]),
    "a name with a backslash": with_(REQUIRED=[*GOOD["REQUIRED"], "a\\b"]),
    "a name with a control character": with_(REQUIRED=[*GOOD["REQUIRED"], "a\x01b"]),
    "a name that is not a string": with_(REQUIRED=[*GOOD["REQUIRED"], 7]),
    "a top-level name with a slash": with_(ALLOWED_ROOTS=[*GOOD["ALLOWED_ROOTS"], "a/b"]),
    "a name listed twice": with_(ALLOWED_ROOTS=[*GOOD["ALLOWED_ROOTS"], "apps"]),
    "a duplicate key": GOOD_BYTES.replace(
        b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": 50000, "MAX_MEMBERS": 50000'
    ),
    "NaN as a limit": GOOD_BYTES.replace(b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": NaN'),
    "not JSON": b"REQUIRED = ()\n",
    "not UTF-8": b'{"REQUIRED": ["\xff"]}',
    "a JSON array": b"[]",
    "above the size cap": GOOD_BYTES
    + b" " * (release_members.MAX_FILE_BYTES + 1 - len(GOOD_BYTES)),
    # The outside review's rows on #1414 (round 1)
    "a name ./a": with_(REQUIRED=[*GOOD["REQUIRED"], "./a"]),
    "a name with DEL": with_(REQUIRED=[*GOOD["REQUIRED"], "a\x7fb"]),
    "a limit 50000.0": GOOD_BYTES.replace(b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": 50000.0'),
    "a limit 5e4": GOOD_BYTES.replace(b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": 5e4'),
    "a huge integer": GOOD_BYTES.replace(b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": ' + b"9" * 400),
    "Infinity": GOOD_BYTES.replace(b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": Infinity'),
    "-Infinity": GOOD_BYTES.replace(b'"MAX_MEMBERS": 50000', b'"MAX_MEMBERS": -Infinity'),
    "a duplicate key in a nested object": GOOD_BYTES.replace(
        b'"REQUIRED": [', b'"REQUIRED": [{"a": 1, "a": 2}, ', 1
    ),
    "a BOM": b"\xef\xbb\xbf" + GOOD_BYTES,
    "an empty file": b"",
    "null": b"null",
    "trailing bytes": GOOD_BYTES + b"x",
    "8,000 [ (a deep nesting)": b"[" * 8000,
}
ACCEPTED = {"the good file"}


def tar_with(extra: list[tuple[str, bytes | None]]) -> bytes:
    """The test release (`release_tar`, without the file) with these members added as they are spelled (None: a directory)."""
    import io
    import tarfile

    base = tarfile.open(fileobj=io.BytesIO(release_tar()), mode="r:gz")
    buf = io.BytesIO()
    with base, tarfile.open(fileobj=buf, mode="w:gz") as out:
        for m in base:
            out.addfile(m, base.extractfile(m))
        for name, data in extra:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                out.addfile(info)
            else:
                info.size, info.mode = len(data), 0o644
                out.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def as_tar(raw: bytes | None) -> bytes:
    return release_tar(extra={} if raw is None else {NAME: raw})


def by_updater(raw: bytes | None, tar: bytes | None = None) -> bool:
    fs = FakeFs()
    tarball, dest = Path("/w/crewhub-loops-x.tar.gz"), Path("/r/new")
    fs.put(tarball, as_tar(raw) if tar is None else tar)
    fs.mkdirs(dest)
    fs.sync_all()
    try:
        service_extract.extract_release(fs, tarball, dest, TAG)
    except service_extract.AssetsRefused:
        return False
    return True


def by_bootstrap(
    raw: bytes | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tar: bytes | None = None,
) -> bool:
    fake, _ = run_member_check(monkeypatch, capsys, as_tar(raw) if tar is None else tar)
    return fake.code == 0


def by_maker(
    raw: bytes | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tar: bytes | None = None
) -> bool:
    path = tmp_path / "made.tar.gz"
    path.write_bytes(as_tar(raw) if tar is None else tar)
    monkeypatch.setattr(sys, "argv", ["check_release_members.py", "--tar", str(path)])
    return CHECK.main() == 0  # type: ignore[attr-defined]


def by_tree(raw: bytes, monkeypatch: pytest.MonkeyPatch, installer: Path | None = None) -> bool:
    monkeypatch.setattr(CHECK, "tree_json", lambda: raw)
    monkeypatch.setattr(
        CHECK, "tree_problems", lambda roots: []
    )  # the index's names are not the subject here
    argv = ["check_release_members.py", "--tree"]
    if installer is not None:
        argv.extend(["--install-sh", str(installer)])
    monkeypatch.setattr(sys, "argv", argv)
    return CHECK.main() == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize("row", list(ROWS))
def test_every_reader_gives_the_same_verdict(
    row: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = ROWS[row]
    assert raw is not None
    want = row in ACCEPTED
    try:
        release_members.parse(raw)
        parsed = True
    except release_members.MembersRefused:
        parsed = False
    # Assert the shared readers before the private bootstrap can skip this row.
    verdicts = {
        "the strict reader": parsed,
        "the updater": by_updater(raw),
        "the maker": by_maker(raw, tmp_path, monkeypatch),
        "check.sh": by_tree(raw, monkeypatch),
    }
    assert verdicts == dict.fromkeys(verdicts, want), verdicts
    assert by_bootstrap(raw, monkeypatch, capsys) == want


def test_a_tarball_without_the_file_is_read_through_its_install_sh_but_never_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A release made before CL-672: the updater and the bootstrap read its install.sh, as today (the fallback, for two releases); the maker refuses a made
    tarball without the file."""
    assert by_updater(None)
    assert not by_maker(None, tmp_path, monkeypatch)
    assert by_bootstrap(None, monkeypatch, capsys)


def test_when_the_fallback_ends_a_tarball_without_the_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import test_bootstrap

    monkeypatch.setattr(release_members, "INSTALL_SH_FALLBACK", False)
    assert not by_updater(None)
    source = check_source()
    assert source.count("INSTALL_SH_FALLBACK = True") == 1
    monkeypatch.setattr(
        test_bootstrap,
        "check_source",
        lambda: source.replace("INSTALL_SH_FALLBACK = True", "INSTALL_SH_FALLBACK = False"),
    )
    assert not by_bootstrap(None, monkeypatch, capsys)


def test_a_present_but_wrong_file_never_falls_back_to_install_sh(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tarball's install.sh is fine, the file is wrong: refused, by the updater and by the bootstrap (no silent fall-back to any other lists)."""
    bad = ROWS["MAX_MEMBERS above today's"]
    assert bad is not None and service_extract.helper_lists(
        tar_installer()
    )  # the install.sh beside it holds good lists
    assert not by_updater(bad) and not by_bootstrap(bad, monkeypatch, capsys)


def test_the_lists_of_the_file_rule_the_member_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the file present, ITS lists are applied (not install.sh's): a file that lowers MAX_MEMBERS below the tarball's member count is refused by the
    readers of a downloaded release; the same file without that change passes."""
    small = with_(MAX_MEMBERS=3)
    assert release_members.parse(small)[2] == 3
    assert not by_updater(small) and not by_bootstrap(small, monkeypatch, capsys)


DIFFERING_LISTS = (
    with_(MAX_MEMBERS=49_999),
    with_(ALLOWED_ROOTS=list(reversed(GOOD["ALLOWED_ROOTS"]))),
)


def current_installer(tmp_path: Path) -> Path:
    installer = tmp_path / "install.sh"
    installer.write_text(synthetic_installer(GOOD_BYTES))
    return installer


def test_the_maker_and_tree_refuse_lists_that_differ_from_the_synthetic_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installer = current_installer(tmp_path)
    assert by_tree(GOOD_BYTES, monkeypatch, installer)
    for raw in DIFFERING_LISTS:
        assert by_updater(raw)
        assert not by_maker(raw, tmp_path, monkeypatch)
        assert not by_tree(raw, monkeypatch, installer)


def test_the_tree_by_default_checks_lists_against_the_real_installer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_path("install.sh")
    assert by_tree(GOOD_BYTES, monkeypatch)
    for raw in DIFFERING_LISTS:
        assert not by_tree(raw, monkeypatch)


def test_the_file_in_the_tree_is_install_sh_s_four_values() -> None:
    assert len(GOOD_BYTES) < release_members.MAX_FILE_BYTES
    assert release_members.parse(GOOD_BYTES) == service_extract.helper_lists(install_sh())


def test_the_bootstrap_holds_the_same_limits_and_cap_as_the_strict_reader() -> None:
    """The inline copy's constants are the module's (the table proves the rules; this pins the numbers it is built on)."""
    assert release_members.CEILINGS == {"MAX_MEMBERS": 50000, "MAX_BYTES": 600 * 1024 * 1024}
    source = check_source()
    assert f'LISTS, LISTS_MAX_BYTES = "{NAME}", {release_members.MAX_FILE_BYTES}' in source
    assert 'CEILINGS = {"MAX_MEMBERS": 50000, "MAX_BYTES": 600 * 1024 * 1024}' in source


BAD = ROWS["MAX_MEMBERS above today's"]
assert BAD is not None
SPELLINGS = [f"{NAME}/", NAME.replace("/", "//"), NAME.replace("/", "/./")]
C1_NAME = (
    "clients//\x9b31m"  # U+009B, a C1 control a terminal reads as the start of a control sequence
)
C1_ROW = "a member 'clients//' + U+009B + '31m'"
MEMBER_ROWS: dict[str, list[tuple[str, bytes | None]]] = {
    **{f"{name!r} with bad content": [(name, BAD)] for name in SPELLINGS},
    **{f"{name!r} with good content": [(name, GOOD_BYTES)] for name in SPELLINGS},
    **{f"the good file AND {name!r}": [(NAME, GOOD_BYTES), (name, BAD)] for name in SPELLINGS},
    "the exact name as a directory": [(NAME, None)],
    "the exact name listed twice": [(NAME, GOOD_BYTES), (NAME, GOOD_BYTES)],
    # CL-672, the member-name rule (`release_members.name_problems`): with the good file present, so only the rule can refuse
    "a member 'clients//x.py'": [(NAME, GOOD_BYTES), ("clients//x.py", b"x\n")],
    "a FILE 'clients/x.py/'": [(NAME, GOOD_BYTES), ("clients/x.py/", b"x\n")],
    "a file 'clients/x.py/.'": [(NAME, GOOD_BYTES), ("clients/x.py/.", b"x\n")],
    "'clients/X.py' beside 'clients/x.py'": [
        (NAME, GOOD_BYTES),
        ("clients/X.py", b"x\n"),
        ("clients/x.py", b"y\n"),
    ],
    "'clients/A' beside 'clients/a/x' (a name against a folder)": [
        (NAME, GOOD_BYTES),
        ("clients/A", b"x\n"),
        ("clients/a/x", b"y\n"),
    ],
    "the file in another case, alone": [
        (NAME.replace("release-members", "Release-Members"), GOOD_BYTES)
    ],
    # Outside review round 1 on #1433: P3 (the maker's own case check is reached: the exact file is there) and P1 (a C1 control in a refused name)
    "the exact file AND its case variant": [
        (NAME, GOOD_BYTES),
        (NAME.replace("release-members", "Release-Members"), GOOD_BYTES),
    ],
    C1_ROW: [(NAME, GOOD_BYTES), (C1_NAME, b"x\n")],
    "a directory entry as git writes it ('clients/')": [(NAME, GOOD_BYTES), ("clients/", None)],
}
MEMBER_ACCEPTED = {"a directory entry as git writes it ('clients/')"}


@pytest.mark.parametrize("row", list(MEMBER_ROWS))
def test_every_tarball_reader_gives_the_same_verdict_on_a_member_name(
    row: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The outside review on #1414 (P1 1): a member whose name made plain is the file's must be spelled exactly so; another spelling is refused (never taken for
    absent, which would read install.sh and still extract the member to the file's path). CL-672: a name that is not already plain, or two names
    that are one path when case is ignored, is refused LAST by every reader; a directory entry as git writes it is not. The strict reader and
    --tree have no member name."""
    tar = tar_with(MEMBER_ROWS[row])
    verdicts = {
        "the updater": by_updater(None, tar),
        "the maker": by_maker(None, tmp_path, monkeypatch, tar),
    }
    assert verdicts == dict.fromkeys(verdicts, row in MEMBER_ACCEPTED), verdicts
    assert by_bootstrap(None, monkeypatch, capsys, tar) == (row in MEMBER_ACCEPTED)


def test_a_refusal_sentence_prints_no_character_that_is_not_printable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outside review round 1 on #1433 (P1): the module's sentence and the bootstrap's end with the name made safe, `?` for the U+009B; `shown` itself."""
    tar = tar_with(MEMBER_ROWS[C1_ROW])
    problems = release_members.name_problems([(NAME, False), (C1_NAME, False)])
    assert problems == ["the release has a member name that is not plain: clients//?31m"]
    shown = release_members.shown
    assert [shown("a\x07b"), shown("a\x7fb"), shown("a\x9bb"), shown("a\u202eb"), shown("a b")] == [
        "a?b",
        "a?b",
        "a?b",
        "a?b",
        "a b",
    ]
    assert shown("x" * 500) == "x" * release_members.MAX_SHOWN + "..."
    fake, err = run_member_check(monkeypatch, capsys, tar)
    assert (
        fake.code == 1
        and err == "crewhub: the release has a member name that is not plain: clients//?31m\n"
    )


def test_a_recursion_error_of_the_decoder_is_the_refusal_sentence(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The outside review on #1414 (P1 2): the pure-Python decoder raises RecursionError on a deep nesting; every reader turns it into its refusal sentence (the
    module: MembersRefused; the bootstrap block: exit 1 with its sentence)."""
    import json as json_module

    def deep(*args: object, **kw: object) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    tar = as_tar(GOOD_BYTES)
    monkeypatch.setattr(json_module, "loads", deep)  # the bootstrap block imports the same module
    with pytest.raises(release_members.MembersRefused, match="is not JSON"):
        release_members.parse(GOOD_BYTES)
    fake, err = run_member_check(monkeypatch, capsys, tar)
    assert fake.code == 1 and f"crewhub: {NAME} is not JSON" in err


# CL-672 (the raw-names follow-up, the coordinator's choice (a)): a refusal line of a release reader prints no character of the tarball that is not
# printable. Per sentence a tarball whose member name, lists-file name or lists-file key holds a C1 control, a direction override or a lone surrogate
# (what tarfile makes of an invalid UTF-8 byte); every reader that prints that sentence names it with `?` in that place. Invented values only.
UNPRINTABLE = {"C1 U+009B": "\x9b", "override U+202E": "\u202e", "lone surrogate": "\udc80"}


def raw_tar(extra: list[tuple[str, str, bytes]], lists: bytes = GOOD_BYTES) -> bytes:
    """The test release plus the good (or given) lists file plus `extra` (name, kind, data), GNU format with surrogateescape: a lone surrogate in
    a name is written as its raw byte, as a real tarball would hold it."""
    import io
    import tarfile

    base = tarfile.open(fileobj=io.BytesIO(release_tar()), mode="r:gz")
    buf = io.BytesIO()
    with (
        base,
        tarfile.open(
            fileobj=buf,
            mode="w:gz",
            format=tarfile.GNU_FORMAT,
            encoding="utf-8",
            errors="surrogateescape",
        ) as out,
    ):
        for m in base:
            out.addfile(m, base.extractfile(m))
        for name, kind, data in [(NAME, "file", lists), *extra]:
            info = tarfile.TarInfo(name)
            info.mode = 0o4755 if kind == "setid" else 0o644
            if kind in ("file", "setid"):
                info.size = len(data)
                out.addfile(info, io.BytesIO(data))
                continue
            info.type, info.linkname = (
                (tarfile.SYMTYPE, "x") if kind == "link" else (tarfile.FIFOTYPE, "")
            )
            out.addfile(info)
    return buf.getvalue()


def lists_with_key_twice(key: str) -> bytes:
    return GOOD_BYTES.rstrip()[:-1] + f", {json.dumps(key)}: 1, {json.dumps(key)}: 2}}".encode()


def updater_says(tar: bytes) -> str:
    fs = FakeFs()
    tarball, dest = Path("/w/crewhub-loops-x.tar.gz"), Path("/r/new")
    fs.put(tarball, tar)
    fs.mkdirs(dest)
    fs.sync_all()
    with pytest.raises(service_extract.AssetsRefused) as refused:
        service_extract.extract_release(fs, tarball, dest, TAG)
    return str(refused.value)


def bootstrap_says(
    tar: bytes, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    fake, err = run_member_check(monkeypatch, capsys, tar)
    assert fake.code == 1
    return err


def maker_says(
    tar: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    capsys.readouterr()
    assert not by_maker(None, tmp_path, monkeypatch, tar)
    return capsys.readouterr().err


# sentence -> (the tarball for a character, the readers that print that sentence, what the refusal must hold where the character was)
RAW_ROWS = {
    "a top-level member not in the roots": (
        lambda k: raw_tar([(f"zz{k}/x", "file", b"x\n")]),
        ("updater", "maker", "bootstrap"),
        "zz?",
    ),
    "a required name of the lists file missing": (
        lambda k: raw_tar(
            [], json.dumps({**GOOD, "REQUIRED": [*GOOD["REQUIRED"], f"clients/r{k}"]}).encode()
        ),
        ("updater", "maker"),
        "clients/r?",
    ),
    "a key of the lists file twice": (
        lambda k: raw_tar([], lists_with_key_twice(f"x{k}")),
        ("updater", "maker", "bootstrap"),
        "x?",
    ),
    "a link": (lambda k: raw_tar([(f"clients/l{k}", "link", b"")]), ("maker",), "clients/l?"),
    "a special file": (
        lambda k: raw_tar([(f"clients/f{k}", "fifo", b"")]),
        ("maker",),
        "clients/f?",
    ),
    "a set-id member": (
        lambda k: raw_tar([(f"clients/s{k}", "setid", b"x\n")]),
        ("maker",),
        "clients/s?",
    ),
    "a member twice": (
        lambda k: raw_tar([(f"clients/d{k}", "file", b"x\n"), (f"clients/d{k}", "file", b"y\n")]),
        ("maker",),
        "clients/d?",
    ),
}


@pytest.mark.parametrize("kind", list(UNPRINTABLE))
@pytest.mark.parametrize("row", list(RAW_ROWS))
def test_a_refusal_line_prints_no_character_of_the_tarball_that_is_not_printable(
    row: str,
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    build, readers, holds = RAW_ROWS[row]
    tar = build(UNPRINTABLE[kind])
    says = {
        "updater": lambda: updater_says(tar),
        "bootstrap": lambda: bootstrap_says(tar, monkeypatch, capsys),
        "maker": lambda: maker_says(tar, tmp_path, monkeypatch, capsys),
    }
    for reader in readers:
        text = says[reader]()
        assert all(
            c.isprintable() for c in text if c != "\n"
        ), (  # every character: a separator `splitlines` eats counts too
            reader,
            ascii(text),
        )
        assert holds in text, (reader, ascii(text))


def test_a_lists_file_key_with_a_real_escape_never_reaches_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The worst case of the note: an ESC sequence that colours the terminal, in a key named twice; every Python reader names it as `x?[31m`."""
    tar = raw_tar([], lists_with_key_twice("x\x1b[31m"))
    assert updater_says(tar) == f"{NAME} names x?[31m twice"
    assert (
        maker_says(tar, tmp_path, monkeypatch, capsys)
        == f"check_release_members: {NAME} names x?[31m twice\n"
    )
    assert bootstrap_says(tar, monkeypatch, capsys) == f"crewhub: {NAME} names x?[31m twice\n"


@pytest.mark.parametrize("kind", list(UNPRINTABLE))
def test_the_case_guard_prints_one_sentence_even_on_a_strict_stdout(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`check_case_clash.py --tar` prints on STDOUT, which Python opens `strict` under a usual UTF-8 locale: a lone surrogate there was a
    UnicodeEncodeError traceback. Set up in memory (a strict UTF-8 stdout), never the machine's locale: one line, exit 1."""
    import io

    spec = importlib.util.spec_from_file_location(
        "check_case_clash", ROOT / "scripts" / "check_case_clash.py"
    )
    assert spec is not None and spec.loader is not None
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    k = UNPRINTABLE[kind]
    path = tmp_path / "made.tar.gz"
    path.write_bytes(
        raw_tar([(f"clients/X{k}", "file", b"x\n"), (f"clients/x{k}", "file", b"y\n")])
    )
    raw = io.BytesIO()
    strict = io.TextIOWrapper(raw, encoding="utf-8", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stdout", strict)
    assert guard.main(["check_case_clash.py", "--tar", str(path)]) == 1
    strict.flush()
    assert raw.getvalue().decode("utf-8") == "case clash: clients/X?  vs  clients/x?\n"


def test_a_fallback_install_sh_whose_required_holds_a_non_string_is_refused_not_a_type_error() -> (
    None
):
    """CL-672 (the side-find of the raw-names note): a tarball WITHOUT the lists file is read through its install.sh helper; a REQUIRED that holds a
    non-string was a TypeError at the "lacks" line, which escaped `extract_release` and the updater's except (the staged folder stayed). Now it is
    the fallback's own refusal sentence, and nothing was written."""
    installer = tar_installer()
    assert "REQUIRED = (" in installer
    tar = release_tar(
        extra={"install.sh": installer.replace("REQUIRED = (", "REQUIRED = (1, ", 1).encode()}
    )
    fs = FakeFs()
    tarball, dest = Path("/w/crewhub-loops-x.tar.gz"), Path("/r/new")
    fs.put(tarball, tar)
    fs.mkdirs(dest)
    fs.sync_all()
    with pytest.raises(
        service_extract.AssetsRefused, match="^the release's member lists are not lists$"
    ):
        service_extract.extract_release(fs, tarball, dest, TAG)
    assert fs.listdir(dest) == [], "refused before anything was written"


def test_a_fallback_helper_that_does_not_parse_is_one_fixed_sentence_in_both_readers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outside review round 1 on #1441 (P1): a tarball WITHOUT the lists file whose install.sh helper has a syntax error. The bootstrap's block ended in a
    SyntaxError traceback that shows the helper's source line, tarball text, raw (here a U+202E). Now each reader answers with its own fixed
    sentence, exit 1 for the bootstrap, and nothing is made."""
    helper = '#!/bin/sh\nHELPER=\'\nREQUIRED = ("clients/r\u202e",) +\nALLOWED_ROOTS = ("clients",)\nMAX_MEMBERS = 100\nMAX_BYTES = 100000\n\'\n'
    tar = release_tar(extra={"install.sh": helper.encode()})
    fs = FakeFs()
    tarball, dest = Path("/w/crewhub-loops-x.tar.gz"), Path("/r/new")
    fs.put(tarball, tar)
    fs.mkdirs(dest)
    fs.sync_all()
    with pytest.raises(
        service_extract.AssetsRefused, match="^the release's install.sh helper cannot be read$"
    ):
        service_extract.extract_release(fs, tarball, dest, TAG)
    assert fs.listdir(dest) == []
    fake, err = run_member_check(monkeypatch, capsys, tar)
    assert (fake.code, err) == (1, "crewhub: the release's helper lists cannot be read\n")
    assert fake.dirs == [] and fake.files == {}, "the destination is not made"


# CL-491 road 1 (round 1): the release set judged per FILE and per line, in memory (`set_problems` on a made-up tree)
SET_FILES = [
    "install.sh",
    "services/api/src/crewhub_loops/serve.py",
    "services/api/src/crewhub_loops/db/migrations/001_init.sql",
    "services/api/tests/test_x.py",
    "services/api/tests/conftest.py",
    "clients/crewhub.py",
    "clients/test_y.py",
    "clients/pytest.ini",
    "clients/fixtures/lanes/a.txt",
    "config/project-types.json",
]
SET_TEXT = """install.sh
services/api/
!services/api/tests/    # kind: tests
clients/
!clients/test_*.py      # kind: tests
!clients/pytest.ini     # kind: pytest-config
!clients/fixtures/      # kind: fixtures
config/
"""
ROOTS = ("install.sh", "services", "clients", "config")


@pytest.mark.parametrize(
    ("extra", "red"),
    [
        ("", False),  # the existing kinds of exclude: green
        (
            "!services/api/src/crewhub_loops/serve.py\n",
            True,
        ),  # one module of the API's source, no kind: red by the PARSE rule (an exclude must name its kind)
        (
            "!services/api/src/crewhub_loops/serve.py   # kind: tests\n",
            True,
        ),  # the same module marked tests: red by the PER-FILE kind rule (it drops a file that is not a test)
        (
            "!config/project-types.json\n",
            True,
        ),  # one run-time config file, no kind: red by the PARSE rule
        (
            "!clients/fixtures/lanez/   # kind: fixtures\n",
            True,
        ),  # a misspelled exclude: red by the LINE rule (every line matches a tracked file)
        ("docs/\n", True),  # an include that matches no tracked file: red by the LINE rule
        (
            "!config/project-types.json   # kind: host-seed\n",
            True,
        ),  # CL-491.2: host-seed is a closed list of paths: any other config file under it is red by the PER-FILE kind rule
    ],
)
def test_the_release_set_is_judged_per_file_and_per_line(extra: str, red: bool) -> None:
    problems = CHECK.set_problems(
        SET_TEXT + extra, SET_FILES, ("install.sh",), ROOTS, {"config": "x", "clients": "y"}
    )  # type: ignore[attr-defined]
    assert bool(problems) is red, problems


# CL-491 road 1 (round 2): the kind's second half: no shipped file may need an excluded one (an import, or a path it names)
NEEDS_FILES = {
    "install.sh": "#!/bin/sh\n",
    "services/api/src/crewhub_loops/serve.py": "from crewhub_loops import policy\n",
    "services/api/src/crewhub_loops/policy.py": "X = 1\n",
    "services/api/src/crewhub_loops/test_policy.py": "X = 2\n",
    "services/api/tests/test_x.py": "import pytest\n",
    "clients/crewhub.py": "import json\nfrom pathlib import Path\nHERE = Path(__file__).parent\n",
    "clients/conftest.py": "X = 3\n",
    "clients/fixtures/lanes/data.json": "{}\n",
}
NEEDS_SET = """install.sh
services/api/
!services/api/tests/    # kind: tests
clients/
!clients/fixtures/      # kind: fixtures
!clients/conftest.py    # kind: pytest-config
"""


@pytest.mark.parametrize(
    ("change", "extra", "red"),
    [
        ({}, "", False),  # today's kinds, nothing needs them: green
        # a product module IMPORTS a file named like a test, which an accepted kind excludes: red
        (
            {"services/api/src/crewhub_loops/serve.py": "from crewhub_loops import test_policy\n"},
            "!services/api/src/crewhub_loops/test_policy.py   # kind: tests\n",
            True,
        ),
        # run-time data kept under a folder named fixtures, which a shipped module opens: red
        (
            {
                "clients/crewhub.py": 'from pathlib import Path\nDATA = Path(__file__).parent / "fixtures" / "lanes" / "data.json"\n'
            },
            "",
            True,
        ),
        # an imported conftest.py: red
        ({"clients/crewhub.py": "import conftest\n"}, "", True),
        # the same through importlib with a constant name: red
        (
            {"clients/crewhub.py": 'import importlib\nm = importlib.import_module("conftest")\n'},
            "",
            True,
        ),
    ],
)
def test_no_shipped_file_may_need_an_excluded_one(
    change: dict[str, str], extra: str, red: bool
) -> None:
    files = {**NEEDS_FILES, **change}
    problems = CHECK.set_problems(
        NEEDS_SET + extra,
        sorted(files),
        ("install.sh",),
        ("install.sh", "services", "clients"),
        {},
        files.get,
    )  # type: ignore[attr-defined]
    assert bool(problems) is red, problems


# CL-491 road 1 (round 3): what the units RUN must ship; the whole-shipped folders ship whole; the build's .gitignore ships
RUN_FILES = {
    "install.sh": "",
    ".gitignore": "*.pyc\n",
    "clients/crewhub.py": "",
    "config/generic/users.yaml": "",
    "config/models.json": "{}\n",
    "infra/service/crewhub-postman-watch.service": "ExecStart=@XD@/current/.venv/bin/python @XD@/current/scripts/postman-watch\n",
    "scripts/postman-watch": "",
}
RUN_SET = "install.sh\n.gitignore\nclients/\nconfig/\ninfra/service/\nscripts/postman-watch\n"


@pytest.mark.parametrize(
    ("text", "red"),
    [
        (
            RUN_SET,
            False,
        ),  # everything a unit runs ships, the whole folders whole, the .gitignore: green
        (
            RUN_SET.replace("scripts/postman-watch\n", ""),
            True,
        ),  # a script a unit RUNS is not in the set: red by the RUN-PATH rule
        (
            RUN_SET.replace("config/\n", "config/generic/\n"),
            True,
        ),  # config/ no longer whole (models.json left out): red by the WHOLE-FOLDER rule
        (
            RUN_SET.replace(".gitignore\n", ""),
            True,
        ),  # the build's .gitignore left out: red by the BUILD rule
    ],
)
def test_what_a_release_runs_and_builds_with_ships(text: str, red: bool) -> None:
    roots = ("install.sh", ".gitignore", "clients", "config", "infra", "scripts")
    problems = CHECK.set_problems(
        text, sorted(RUN_FILES), ("install.sh",), roots, {}, RUN_FILES.get
    )  # type: ignore[attr-defined]
    assert bool(problems) is red, problems


def test_the_set_becomes_these_git_pathspecs() -> None:
    """What the maker hands to `git archive`: an include is literal, a folder exclude covers everything under it, a "*" stays one name.
    (That the check's own reading equals git's is compared by `--set` in check.sh against the real index: it runs git, so not here.)"""
    assert CHECK.pathspecs(
        ["clients/", "install.sh"], ["clients/fixtures/", "clients/test_*.py"]
    ) == [  # type: ignore[attr-defined]
        ":(literal)clients",
        ":(literal)install.sh",
        ":(exclude,glob)clients/fixtures/**",
        ":(exclude,glob)clients/test_*.py",
    ]


def test_the_release_set_never_ships_the_ci_workflows() -> None:
    def github_includes(text: str) -> list[str]:
        includes, _, problems = CHECK.parse_set(text)  # type: ignore[attr-defined]
        assert problems == []
        return [
            f"release-set.txt:{number}: {path}"
            for number, path in includes
            if path.partition("/")[0] == ".github"
        ]

    text = (ROOT / "scripts" / "release-set.txt").read_text()
    assert github_includes(text) == []
    assert github_includes("clients/\n.github/workflows/\n") == [
        "release-set.txt:2: .github/workflows/"
    ]


def test_the_two_test_fakes_are_not_in_the_shipped_list() -> None:
    """CL-760: clients/fixtures/fake_docker.py and fake_herdr.py are test material; the REAL set (scripts/release-set.txt, read here, judged in
    memory) leaves both out, while a product file beside them ships. They are where the tests find them, and not where they were before."""
    includes, excludes, problems = CHECK.parse_set(  # type: ignore[attr-defined]
        (ROOT / "scripts" / "release-set.txt").read_text()
    )
    assert problems == []
    fakes = ["clients/fixtures/fake_docker.py", "clients/fixtures/fake_herdr.py"]
    for fake in fakes:
        assert (ROOT / fake).is_file(), fake
        assert not (ROOT / fake.replace("fixtures/", "")).exists(), fake
    shipped = CHECK.shipped_of(  # type: ignore[attr-defined]
        [*fakes, "clients/crewhub.py"], [p for _n, p in includes], [p for _n, p, _k in excludes]
    )
    assert shipped == ["clients/crewhub.py"]


def test_no_host_owned_file_of_config_is_in_the_shipped_list() -> None:
    """CL-491.2 (PR-0, PR-0b, PR-2d): the two seed files of the host that develops crewhub still in config/ (its Linear links, its starter
    feature tickets) stay in git as the tests' and the design's sample data, and the REAL set leaves them out of every release (its
    agents, projects and users left config/ in PR-2d); every other file under config/ ships (the generic seed an install reads, and the lists the service and the clients read)."""
    includes, excludes, problems = CHECK.parse_set(  # type: ignore[attr-defined]
        (ROOT / "scripts" / "release-set.txt").read_text()
    )
    assert problems == []
    files = sorted(
        p.relative_to(ROOT).as_posix() for p in (ROOT / "config").rglob("*") if p.is_file()
    )
    shipped = CHECK.shipped_of(  # type: ignore[attr-defined]
        files, [p for _n, p in includes], [p for _n, p, _k in excludes]
    )
    assert sorted(
        set(files) - set(shipped)
    ) == [  # CL-491.2 PR-2d: the registers are no longer in config/ at all
        "config/links.yaml",
        "config/seed/features.yaml",
    ]
    for needed in (
        "config/generic/agents.yaml",
        "config/lane-signals.yaml",
        "config/models.json",
        "config/project-types.json",
        "config/ticket-templates.json",
        "config/automation-drafts.json",
    ):
        assert needed in shipped, needed


# CL-491 road 1 (round 3, the third read): one row per new rule of the needs pass; the preflight's judgement is `judge`, the same as --set
NEED2_FILES = {
    "install.sh": "",
    "services/api/src/crewhub_loops/__init__.py": "",
    "services/api/src/crewhub_loops/serve.py": "X = 1\n",
    "services/api/src/crewhub_loops/tests/__init__.py": "",
    "services/api/src/crewhub_loops/tests/helpers.py": "X = 2\n",
    "services/api/src/crewhub_loops/tests/test_a.py": "X = 3\n",
    "services/api/src/crewhub_loops/test_policy.py": "X = 4\n",
}
NEED2_SET = "install.sh\nservices/api/\n"
SERVE = "services/api/src/crewhub_loops/serve.py"


@pytest.mark.parametrize(
    ("serve", "extra"),
    [
        # the ancestor rule: importing a shipped submodule needs the __init__.py of its excluded package
        (
            "from crewhub_loops.tests import helpers\n",
            "!services/api/src/crewhub_loops/tests/__init__.py   # kind: tests\n",
        ),
        # the star rule: a star import from a package with ANY excluded direct submodule
        (
            "from crewhub_loops.tests import *\n",
            "!services/api/src/crewhub_loops/tests/test_a.py   # kind: tests\n",
        ),
        # the alias rule: import_module bound under another name
        (
            'from importlib import import_module as load\nload("crewhub_loops.test_policy")\n',
            "!services/api/src/crewhub_loops/test_policy.py   # kind: tests\n",
        ),
        # the alias rule: importlib bound under another name
        (
            'import importlib as il\nil.import_module("crewhub_loops.test_policy")\n',
            "!services/api/src/crewhub_loops/test_policy.py   # kind: tests\n",
        ),
        # the relative-name rule: a constant relative name, resolved against the file's own package
        (
            'import importlib\nimportlib.import_module(".test_policy", __package__)\n',
            "!services/api/src/crewhub_loops/test_policy.py   # kind: tests\n",
        ),
    ],
)
def test_each_new_rule_of_the_needs_pass_is_red(serve: str, extra: str) -> None:
    files = {**NEED2_FILES, SERVE: serve}
    problems = CHECK.set_problems(
        NEED2_SET + extra, sorted(files), ("install.sh",), ("install.sh", "services"), {}, files.get
    )  # type: ignore[attr-defined]
    assert problems, (serve, extra)


def test_the_preflight_judges_as_much_as_the_set_check() -> None:
    """The maker's preflight calls `judge`, the full judgement --set makes: a correctly annotated exclusion of an IMPORTED module, which
    the line rules alone let through, is refused (here on a made-up tree and installer; the real preflight reads the TAG's tree)."""
    files = {**NEED2_FILES, SERVE: "from crewhub_loops import test_policy\n"}
    text = NEED2_SET + "!services/api/src/crewhub_loops/test_policy.py   # kind: tests\n"
    assert CHECK.line_problems(text, sorted(files))[0] == []  # type: ignore[attr-defined]
    install_sh = '#!/bin/sh\nHELPER=\'\nREQUIRED = ("install.sh",)\nALLOWED_ROOTS = ("install.sh", "services")\nMAX_MEMBERS, MAX_BYTES = 10, 10\n\'\n'
    assert CHECK.judge(text, sorted(files), files.get, install_sh)  # type: ignore[attr-defined]


def test_a_commit_that_is_not_a_full_commit_id_is_refused_before_git(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sonar's command-argument finding: --commit takes only a full 40-hex commit id (the maker passes the tag's); a value that starts with
    a dash would be read by git as an option. It is refused with a fixed sentence and git is NEVER called."""

    def no_git(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("git was called")

    monkeypatch.setattr(CHECK.subprocess, "run", no_git)  # type: ignore[attr-defined]
    monkeypatch.setattr(
        sys, "argv", ["check_release_members.py", "--pathspecs", "-", "--commit=--output=x"]
    )
    assert CHECK.main() == 1  # type: ignore[attr-defined]
    assert capsys.readouterr().err.strip() == CHECK.BAD_COMMIT  # type: ignore[attr-defined]


# CL-491 road 1 (round 4): every FOLLOWED form of the check's header that had no row of its own (the header lists each with its row)
FORM_FILES = {
    "install.sh": "",
    "clients/__init__.py": "",
    "clients/crewhub.py": "X = 1\n",
    "clients/test_worker.py": "X = 2\n",
    "clients/fixtures/data.json": "{}\n",
    "scripts/wrappers/crewhub": "#!/bin/sh\n",
    "skills/a/SKILL.md": "a\n",
}
FORM_SET = "install.sh\nclients/\n!clients/test_worker.py   # kind: tests\n!clients/fixtures/   # kind: fixtures\nscripts/wrappers/\nskills/\n"
FORM_ROOTS = ("install.sh", "clients", "scripts", "skills")


@pytest.mark.parametrize(
    ("change", "text", "required", "named"),
    [
        # F3 a relative import: `from . import x`
        ({"clients/crewhub.py": "from . import test_worker\n"}, FORM_SET, ("install.sh",), {}),
        # F6 import_module with the constant as a KEYWORD argument
        (
            {
                "clients/crewhub.py": 'import importlib\nimportlib.import_module(name="test_worker")\n'
            },
            FORM_SET,
            ("install.sh",),
            {},
        ),
        # F10 one string constant that names an excluded file
        (
            {"clients/crewhub.py": 'P = "clients/fixtures/data.json"\n'},
            FORM_SET,
            ("install.sh",),
            {},
        ),
        # F12 a wrapper whose path-shaped token names an excluded folder
        (
            {
                "scripts/wrappers/crewhub": '#!/bin/sh\ncat "$XD/current/clients/fixtures/data.json"\n'
            },
            FORM_SET,
            ("install.sh",),
            {},
        ),
        # F14 a release-root chain of clients/*.py that the set does not ship
        (
            {},
            FORM_SET.replace("skills/\n", ""),
            ("install.sh",),
            {"skills": "clients/crewhub.py:1"},
        ),
        # F16 a REQUIRED member that the set does not ship
        ({}, FORM_SET, ("install.sh", "clients/missing.py"), {}),
        # F18 a shipped Python file that cannot be parsed: refused by name, not skipped and not a crash
        ({"clients/crewhub.py": "def (\n"}, FORM_SET, ("install.sh",), {}),
    ],
)
def test_each_followed_form_without_a_row_elsewhere_is_red(
    change: dict[str, str], text: str, required: tuple[str, ...], named: dict[str, str]
) -> None:
    files = {**FORM_FILES, **change}
    assert CHECK.set_problems(text, sorted(files), required, FORM_ROOTS, named, files.get)  # type: ignore[attr-defined]
    # and the same tree without the change is green (the row is about its one form)
    assert not CHECK.set_problems(
        FORM_SET, sorted(FORM_FILES), ("install.sh",), FORM_ROOTS, {}, FORM_FILES.get
    )  # type: ignore[attr-defined]


TEXT_FILES = {
    "install.sh": "",
    "clients/crewhub.py": "X = 1\n",
    "clients/test_worker.py": "X = 2\n",
    "clients/fixtures/data.json": "{}\n",
    "scripts/wrappers/crewhub": "#!/bin/sh\n",
    "infra/service/u.service": "[Service]\n",
    "scripts/watch": "#!/usr/bin/env python3\nX = 1\n",
}
TEXT_SET = "install.sh\nclients/\n!clients/test_worker.py   # kind: tests\n!clients/fixtures/   # kind: fixtures\nscripts/wrappers/\ninfra/service/\nscripts/watch\n"


@pytest.mark.parametrize(
    "change",
    [
        # F13 through a WRAPPER: a `$XD/current/...` path that the set does not ship
        {
            "scripts/wrappers/crewhub": '#!/bin/sh\nexec python3 "$XD/current/scripts/other.py"\n',
            "scripts/other.py": "X = 3\n",
        },
        # F12 in a UNIT template: a path-shaped token naming an excluded folder
        {
            "infra/service/u.service": "[Service]\nExecStart=/bin/cat @XD@/current/clients/fixtures/data.json\n"
        },
        # F18 a shipped file WITHOUT .py whose first line is a python shebang, importing an excluded module
        {"scripts/watch": "#!/usr/bin/env python3\nimport test_worker\n"},
    ],
)
def test_the_unit_and_wrapper_text_rules(change: dict[str, str]) -> None:
    roots = ("install.sh", "clients", "scripts", "infra")
    files = {**TEXT_FILES, **change}
    assert not CHECK.set_problems(
        TEXT_SET, sorted(TEXT_FILES), ("install.sh",), roots, {}, TEXT_FILES.get
    )  # type: ignore[attr-defined]
    assert CHECK.set_problems(TEXT_SET, sorted(files), ("install.sh",), roots, {}, files.get)  # type: ignore[attr-defined]
