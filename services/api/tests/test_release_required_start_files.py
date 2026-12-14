"""CL-739: a file is a REQUIRED release member when `crewhub`, `crewhub service install`, or the service's own start, update, restore and uninstall
cannot run without it. The set is DERIVED from the code, not retyped:
  * what `crewhub.py` loads at start;
  * the module-level import closure of `service_cmd.py` (the `crewhub service` commands);
  * every sibling `service_cmd.py` loads LAZILY inside a function (they serve start, update, restore and uninstall: `service_update`,
    `service_remove`, `service_restore`, `crewhub_launch`), with their own module-level closures;
  * the files the install copies out of the release (`BIN_FILES`).
Every road that checks a release reads that release's OWN lists (`check_release_members.py --tar` too, since CL-739, when no installer is named),
so an OLDER release (no `vocab.py`) is still accepted; a NEW release that lacks one of them is refused, with the sentence it prints.
In memory: tarballs built in memory for the bootstrap's check and the updater (a fake file system); the build checker (`--tar`) takes only a PATH,
so its rows write one small tarball into the test's temporary folder."""

import ast
import functools
import json
from pathlib import Path

import pytest

from public_copy import private_path
from test_bootstrap import ROOT, install_sh, release_tar
from test_release_members import GOOD, GOOD_BYTES, NAME, by_bootstrap, by_maker, by_updater
from test_service_commands import service_cmd

CLIENTS = ROOT / "clients"
LOCAL = {p.stem for p in CLIENTS.glob("*.py")}
# What `crewhub.py` loads at its start, each a module-level call that ends the program without the file (crewhub.py:5-8, the file's own list):
#   `hostpath = _load_hostpath()` (SystemExit "hostpath.py cannot be loaded ...") and `_vocab = _load_vocab()` (SystemExit "vocab.py is missing ...").
START_CALLS = {
    "clients/hostpath.py": "hostpath = _load_hostpath()",
    "clients/vocab.py": "_vocab = _load_vocab()",
}
LEGACY = {
    "clients/crewhub_host.py"
}  # REQUIRED before CL-739 (the retired container road); taking it out is not this ticket
# A sibling `service_cmd.py` loads lazily that is NOT required, each with its reason. Every other lazy load serves the service's own start,
# update, restore or uninstall. A new lazy load must be added to the lists or named here.
LAZY_EXCLUDED: dict[str, str] = {
    "service_purge": "CL-568: `purge-my-data` lists (and, from P2, removes) the person's data; no start, update, restore or uninstall needs it, and a release without it only lacks that command",
}
# The members CL-739 adds, in the order both lists hold them; everything else is the list of an OLDER release.
ADDED = (
    "clients/crewhub.py", "clients/vocab.py", "clients/service_cmd.py", "clients/release_members.py", "clients/service_backup.py",
    "clients/service_extract.py", "clients/service_fs.py", "clients/service_jobs.py", "clients/service_ports.py", "clients/service_release.py",
    "clients/crewhub_launch.py", "clients/crewhub_backup.py", "clients/crewhub_wait_ready.py", "clients/service_update.py",
    "clients/service_remove.py", "clients/service_restore.py",
)  # fmt: skip


@functools.cache
def _parsed(module: str) -> ast.Module:
    return ast.parse((CLIENTS / f"{module}.py").read_text())  # once per module


def _local_names(node: ast.AST) -> set[str]:
    """The sibling modules one import statement names: `import x`, `from x import y`, and the relative `from . import x` / `from .x import y`."""
    if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
    elif isinstance(node, ast.ImportFrom):
        names = (
            [node.module] if node.module else [a.name for a in node.names]
        )  # `from . import x`: the names are the modules
    else:
        return set()
    return {n.split(".")[0] for n in names if n.split(".")[0] in LOCAL}


def _module_level(module: str) -> set[str]:
    """The siblings a module imports when it is LOADED: its top level, and the bodies of a top-level `try` or `if`."""
    found: set[str] = set()
    for node in _parsed(module).body:
        for statement in [node, *(node.body if isinstance(node, (ast.Try, ast.If)) else [])]:
            found |= _local_names(statement)
    return found


def _lazy(module: str) -> set[str]:
    """The siblings a module imports inside a FUNCTION (loaded when that function runs)."""
    found: set[str] = set()
    for function in ast.walk(_parsed(module)):
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(function):
                found |= _local_names(node)
    return found


def _closure(roots: set[str]) -> set[str]:
    seen, todo = set(), sorted(roots)
    while todo:
        module = todo.pop()
        if module not in seen:
            seen.add(module)
            todo += sorted(_module_level(module))
    return seen


@functools.cache
def needed_from_the_code() -> frozenset[str]:
    """The set by the rule, from the code itself."""
    crewhub = (CLIENTS / "crewhub.py").read_text()
    start = {name for name, call in START_CALLS.items() if f"\n{call}\n" in crewhub}
    assert start == set(START_CALLS), "a start-up load of crewhub.py moved: read it again"
    assert (
        'service_cmd = sibling_module("service_cmd")' in crewhub
    )  # `crewhub service ...` hands over to service_cmd.py (crewhub.py main)
    lazy = _lazy("service_cmd") - set(LAZY_EXCLUDED)
    modules = _closure({"service_cmd", *lazy})
    bins = {
        source for source, _dest, _mode in service_cmd.BIN_FILES
    }  # read as bytes out of the release at install (cmd_install)
    return frozenset(
        {
            "clients/crewhub.py",
            *start,
            *(f"clients/{m}.py" for m in modules),
            *(f"clients/{b}" for b in bins),
        }
    )


def test_the_required_clients_are_exactly_what_the_code_cannot_run_without() -> None:
    required = {name for name in GOOD["REQUIRED"] if name.startswith("clients/")}
    wanted = needed_from_the_code() | LEGACY
    missing, extra = sorted(wanted - required), sorted(required - wanted)
    assert not missing, (
        f"needed by crewhub, the install or the service's own commands but NOT a REQUIRED member: {missing}: add each to"
        " scripts/release-members.json AND install.sh's helper (same order)"
    )
    assert not extra, (
        f"a REQUIRED member that nothing at start, at install or in the service's own commands needs: {extra}: take it out of"
        " scripts/release-members.json AND install.sh's helper, or say why the rule needs it"
    )
    assert all(
        (ROOT / name).is_file() for name in required
    )  # a listed file nobody ships would refuse every release
    tail = GOOD["REQUIRED"][GOOD["REQUIRED"].index("clients/hostpath.py") + 1 :][: len(ADDED)]
    assert tail == list(ADDED)


def test_every_lazy_load_of_the_service_commands_is_listed_or_named() -> None:
    """The lazy siblings of `service_cmd.py` (start, update, restore, uninstall; purge-my-data): each is a REQUIRED member or in LAZY_EXCLUDED with a reason."""
    lazy = _lazy("service_cmd")
    assert lazy == {
        "crewhub_launch",
        "service_update",
        "service_remove",
        "service_restore",
        "service_purge",
    }, sorted(lazy)
    for module in lazy:
        assert f"clients/{module}.py" in GOOD["REQUIRED"] or module in LAZY_EXCLUDED, module


def test_the_helpers_of_crewhub_py_stay_out() -> None:
    """Loaded only when their command is asked for; what their absence does is each caller's own decision (crewhub.py:7-8)."""
    for lazy in ("crewhub_input", "crewhub_skill", "crewhub_lane", "crewhub_mcp"):
        assert f"clients/{lazy}.py" not in GOOD["REQUIRED"], lazy


def test_a_relative_import_is_seen_too() -> None:
    assert _local_names(ast.parse("from . import service_fs").body[0]) == {"service_fs"}
    assert _local_names(ast.parse("from .service_fs import x").body[0]) == {"service_fs"}


def _older() -> bytes:
    """A release of BEFORE this change: its own list without the additions, its install.sh helper alike, and none of the added files but the ones
    every release had (only vocab.py and the closure files that are new in the list are left out)."""
    old_lists = dict(GOOD, REQUIRED=[n for n in GOOD["REQUIRED"] if n not in ADDED])
    current = install_sh()
    old_install = current.replace("".join(f'"{n}", ' for n in ADDED), "")
    assert old_install != current
    return release_tar(
        extra={NAME: json.dumps(old_lists, indent=2).encode(), "install.sh": old_install.encode()},
        drop=(
            "clients/vocab.py",
            "clients/service_fs.py",
            "clients/release_members.py",
            "clients/service_restore.py",
        ),
    )


def test_an_older_release_is_judged_by_its_own_lists_on_every_road(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A NEW installer, the bootstrap, and the build checker with no installer named, on an OLD tarball: each reads the tarball's own lists, which do
    not name vocab.py: accepted. `crewhub service install --release-dir` checks no list at all (cmd_install)."""
    old = _older()
    assert by_updater(None, tar=old)
    assert by_maker(
        None, tmp_path, monkeypatch, tar=old
    )  # --tar, no --install-sh: the tarball's own install.sh (CL-739)
    assert by_bootstrap(None, monkeypatch, capsys, tar=old)


def test_an_old_install_updating_to_the_new_release_reads_the_new_releases_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The updater is unchanged by this pull request (an old install runs the same `extract_release`); it reads the NEW tarball's list, and the
    new tarball carries every file it names: accepted, as it is by the bootstrap and the build checker."""
    new = release_tar(extra={NAME: GOOD_BYTES})
    assert by_updater(None, tar=new)
    assert by_maker(None, tmp_path, monkeypatch, tar=new)
    assert by_bootstrap(None, monkeypatch, capsys, tar=new)


@pytest.mark.parametrize("missing", sorted(needed_from_the_code()))
def test_a_new_release_without_one_of_them_is_refused(
    missing: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tar = release_tar(extra={NAME: GOOD_BYTES}, drop=(missing,))
    assert not by_maker(
        None, tmp_path, monkeypatch, tar=tar
    )  # the build checker, with the tarball's own lists
    printed = capsys.readouterr()
    assert f"check_release_members: missing member: {missing}" in printed.err.splitlines()
    assert not by_updater(None, tar=tar)  # and, should one still be signed, at install or update


def test_an_explicitly_named_installer_works_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--install-sh` given: its helper is the one compared (the release maker passes the target tag's own, scripts/make-release-assets.sh)."""
    import sys

    from test_release_members import CHECK

    path = tmp_path / "made.tar.gz"
    installer = private_path("install.sh")
    path.write_bytes(_older())
    monkeypatch.setattr(
        sys,
        "argv",
        ["check_release_members.py", "--tar", str(path), "--install-sh", str(installer)],
    )
    assert CHECK.main() == 1  # type: ignore[attr-defined]  # the checkout's NEW helper on an OLD tarball: refused, as before
    assert (
        "check_release_members: missing member: clients/vocab.py"
        in capsys.readouterr().err.splitlines()
    )


# -- CL-746: the DATA files the service install and update read out of the release ----------------------------------------------------------------
# The unit templates (`_units_text`, at install and at update, before anything is written or stopped) and the public key (`cmd_install` only: an
# update verifies with the key PINNED at install and never reads the new release's copy, so a release without it would update fine and fail only at
# the next fresh install). Derived from the install code's own names: a new template in UNITS or DARWIN_BASES without the lists fails here.
TEMPLATE_FOLDER = 'folder = source / "infra" / "service" / ("launchd" if n.darwin else "")'
KEY_READ = "pubkey = source.joinpath(*PUBKEY_MEMBER).read_text().strip()"
DATA = (
    "infra/",
    "signing/",
)  # the folders of the release's data members (the WSL keepalive file under infra/windows stays OPTIONAL: keepalive_xml)


@functools.cache
def data_needed_from_the_code() -> tuple[str, ...]:
    """The templates `_units_text` reads for Linux and for macOS (`Names.units` through `Names.template`), and the key `cmd_install` reads."""
    text = (CLIENTS / "service_cmd.py").read_text()
    assert TEMPLATE_FOLDER in text and KEY_READ in text, (
        "where the install reads its data files moved: read service_cmd.py again"
    )
    linux = service_cmd.Names(darwin=False)
    mac = service_cmd.Names(darwin=True)
    return (
        *(f"infra/service/{linux.template(unit)}" for unit in linux.units),
        *(f"infra/service/launchd/{mac.template(unit)}" for unit in mac.units),
        "/".join(service_cmd.PUBKEY_MEMBER),
    )


def test_the_data_files_the_install_reads_are_exactly_the_required_data_members() -> None:
    required = [name for name in GOOD["REQUIRED"] if name.startswith(DATA)]
    wanted = list(data_needed_from_the_code())
    assert len(wanted) == 15 and len(set(wanted)) == 15  # CL-776: the lane watch's unit and plist
    missing, extra = sorted(set(wanted) - set(required)), sorted(set(required) - set(wanted))
    assert not missing, (
        f"the service install or update reads {missing} out of the release (service_cmd._units_text / cmd_install) but it is NOT a REQUIRED"
        " member: add each to scripts/release-members.json AND install.sh's helper (same order), or stop reading it"
    )
    assert not extra, f"a REQUIRED data member nothing reads: {extra}: take it out of both lists"
    assert (
        required == wanted
    )  # the same order: Linux, macOS, the key (both lists are held equal by check_release_members.py)
    assert all((ROOT / name).is_file() for name in wanted)


def test_the_key_constant_opens_byte_for_byte_the_path_of_before() -> None:
    """The one line of product code CL-746 touches: the key is read through PUBKEY_MEMBER, and the path is the one cmd_install opened before."""
    release = Path("/r")
    assert release.joinpath(*service_cmd.PUBKEY_MEMBER) == release / "signing" / "minisign.pub"
    assert str(release.joinpath(*service_cmd.PUBKEY_MEMBER)) == "/r/signing/minisign.pub"


@pytest.mark.parametrize("missing", data_needed_from_the_code())
def test_a_new_release_without_one_of_its_data_files_is_refused_at_the_build(
    missing: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tar = release_tar(extra={NAME: GOOD_BYTES}, drop=(missing,))
    assert not by_maker(
        None, tmp_path, monkeypatch, tar=tar
    )  # the build checker, with the tarball's own lists: the existing sentence
    assert (
        f"check_release_members: missing member: {missing}" in capsys.readouterr().err.splitlines()
    )
    assert not by_updater(
        None, tar=tar
    )  # and, should one still be signed, at install or update (the existing member check)


def test_an_old_style_release_without_any_of_them_is_accepted_as_today(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A release of BEFORE the lists named these files, as every published release is (no scripts/release-members.json, its own install.sh helper,
    no templates): judged by its OWN helper, which does not name them: accepted by the updater's member check and by the bootstrap, as today."""
    data = data_needed_from_the_code()
    current = install_sh()
    old_install = current.replace(",\n    " + ", ".join(f'"{n}"' for n in data), "").replace(
        "".join(f'"{n}", ' for n in ADDED), ""
    )
    assert old_install != current and not any(n in old_install for n in data)
    old = release_tar(
        extra={"install.sh": old_install.encode()},
        drop=(
            *data,
            "clients/vocab.py",
            "clients/service_fs.py",
            "clients/release_members.py",
            "clients/service_restore.py",
        ),
    )
    import io
    import tarfile

    names = tarfile.open(fileobj=io.BytesIO(old)).getnames()
    assert NAME not in names and not any(
        n in names for n in data
    )  # old style: no lists file, none of the 13
    assert by_updater(None, tar=old)
    assert by_bootstrap(None, monkeypatch, capsys, tar=old)
