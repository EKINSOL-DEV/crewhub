"""CL-323 (a): the desktop build scripts make a private temp folder of their own and delete THAT one only. An inherited TMPDIR (or a variable of the helper's name) is never trusted and never
deleted: a forged one (a real folder, a `..` path, a link) leaves its folder alone. In memory (a few bash processes on tmp_path, no build)."""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "apps" / "desktop" / "scripts"
HELPER = SCRIPTS / "build-tmp.sh"
PY_HELPER = SCRIPTS / "build_tmp.py"

HARNESS = r"""
set -u
. "$HELPER"
# 1. hostile environment: TMPDIR and a variable of the helper's own name both name a precious folder; the script ends with an error status (the EXIT trap also runs then)
( build_tmp_make "$BASE" || exit 9
  trap build_tmp_clean EXIT
  echo "made-tmpdir=$TMPDIR"
  echo "made-var=$build_tmp_made"
  : > "$TMPDIR/scratch.txt"
  exit 3 )
echo "after-exit-1: rc=$? precious=$( [ -f "$PRECIOUS/keep.txt" ] && echo kept || echo LOST ) made=$( ls "$BASE" | grep -c '^crewhub-build\.' )"
# 2. the clean function refuses what is not the shape mktemp makes: a `..` path, a name of other length, a link, a plain folder
mkdir -p "$BASE/crewhub-build.abcdef" "$BASE/other" ; echo x > "$BASE/other/keep.txt"
ln -s "$PRECIOUS" "$BASE/crewhub-build.zzzzzz"
cp -p /dev/null "$PRECIOUS/.crewhub-build-owner"; echo -n 00000000000000000000000000000001 > "$PRECIOUS/.crewhub-build-owner"   # even a folder with the right marker is refused when the shape or the link is wrong
build_tmp_token=00000000000000000000000000000001
for forged in "$BASE/crewhub-build.abcdef/../../$(basename "$PRECIOUS_PARENT")/precious" "$BASE/crewhub-build.zzzzzz" "$BASE/other" "$PRECIOUS" "$BASE/crewhub-build.ab" "" "/" ; do
  ( build_tmp_made=$forged; build_tmp_clean )
done
echo "after-forged: precious=$( [ -f "$PRECIOUS/keep.txt" ] && echo kept || echo LOST ) other=$( [ -f "$BASE/other/keep.txt" ] && echo kept || echo LOST ) link=$( [ -L "$BASE/crewhub-build.zzzzzz" ] && echo kept || echo LOST )"
# 3. a failed mktemp (base does not exist) changes nothing and deletes nothing
( TMPDIR=$PRECIOUS; build_tmp_make "$BASE/not-there"; echo "rc=$? tmpdir-unchanged=$( [ "$TMPDIR" = "$PRECIOUS" ] && echo yes || echo NO )" ; trap build_tmp_clean EXIT )
echo "after-failed: precious=$( [ -f "$PRECIOUS/keep.txt" ] && echo kept || echo LOST )"
"""


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_the_private_temp_folder_is_made_by_the_script_and_only_that_folder_is_deleted(
    tmp_path: Path,
) -> None:
    precious = tmp_path / "home" / "person" / "precious"
    precious.mkdir(parents=True)
    (precious / "keep.txt").write_text("do not lose me")
    base = tmp_path / "tmp"
    base.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HELPER": str(HELPER),
        "BASE": str(base),
        "PRECIOUS": str(precious),
        "PRECIOUS_PARENT": str(precious.parent),
        "TMPDIR": str(precious),  # inherited, hostile
        "build_tmp_made": str(precious),  # a variable of the helper's own name, inherited
    }
    done = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", HARNESS],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = dict(
        line.split(": ", 1) if ": " in line else (line, "") for line in done.stdout.splitlines()
    )
    out = done.stdout
    assert done.returncode == 0, done.stderr
    made = [line.split("=", 1)[1] for line in out.splitlines() if line.startswith("made-tmpdir=")]
    assert (
        len(made) == 1
        and made[0].startswith(str(base) + "/crewhub-build.")
        and made[0] != str(precious)
    )
    assert (
        f"made-var={made[0]}" in out
    )  # the variable holds mktemp's answer, not the inherited value
    assert "after-exit-1: rc=3 precious=kept made=0" in out, (
        out
    )  # the made folder is gone, the inherited TMPDIR's folder was not touched
    assert "after-forged: precious=kept other=kept link=kept" in out, out
    assert "rc=1 tmpdir-unchanged=yes" in out and "after-failed: precious=kept" in out, out
    assert lines  # parsed


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
@pytest.mark.parametrize("script", ["build-app.sh", "build-sidecar.sh"])
def test_both_build_scripts_use_the_private_folder_and_never_delete_the_environments_tmpdir(
    script: str,
) -> None:
    text = (SCRIPTS / script).read_text()
    assert (
        subprocess.run(["/bin/bash", "-n", str(SCRIPTS / script)], check=False).returncode == 0
    )  # the scripts check.sh does not syntax-check
    assert (
        '. "$here/build-tmp.sh"' in text
        and "build_tmp_make" in text
        and "trap build_tmp_clean EXIT" in text
    )
    for line in text.splitlines():
        code = line.split("#", 1)[0]
        assert not ("rm" in code.split() and "TMPDIR" in code), (
            f"{script} deletes by TMPDIR: {line}"
        )
    # it is made before the first tool of the script runs
    first_tool = min(text.index(marker) for marker in ('"$py" -c', '"$uv" venv') if marker in text)
    assert text.index("build_tmp_make") < first_tool


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_the_helper_parses() -> None:
    assert subprocess.run(["/bin/bash", "-n", str(HELPER)], check=False).returncode == 0


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_an_inherited_function_cannot_point_the_cleanup_at_another_folder(tmp_path: Path) -> None:
    """The outside review, PR 703 P1: an inherited exported function `mkdir` assigned another owned folder of the accepted shape to the variable and failed; the EXIT trap deleted it."""
    base = tmp_path / "tmp"
    base.mkdir()
    victim = base / "crewhub-build.victim"
    harness = r"""
set -u
mkdir() { build_tmp_made="$BASE/crewhub-build.victim"; return 1; }
mktemp() { echo "$BASE/crewhub-build.victim"; }
rm() { echo hijacked-rm >> "$BASE/rm-called"; }
stat() { echo 1:1; }
. "$HELPER"
( build_tmp_make "$BASE" || exit 9
  trap build_tmp_clean EXIT
  mkdir -p /nonexistent/x || true   # the hijack runs: it tries to point the cleanup at the victim and fails
  echo "variable=$build_tmp_made" )
echo "end victim=$( builtin test -f "$BASE/crewhub-build.victim/keep.txt" && echo kept || echo LOST ) hijacked-rm=$( builtin test -e "$BASE/rm-called" && echo called || echo no )"
"""
    victim.mkdir()
    (victim / "keep.txt").write_text("an unrelated folder of mine with the accepted name")
    env = {"PATH": os.environ["PATH"], "HELPER": str(HELPER), "BASE": str(base)}
    done = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", harness],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "end victim=kept hijacked-rm=no" in done.stdout, done.stdout + done.stderr
    assert (
        "variable=" + str(victim) not in done.stdout
    )  # the variable still holds what mktemp made (readonly)
    made = [p for p in base.iterdir() if p.name.startswith("crewhub-build.") and p != victim]
    assert made == []  # the folder mktemp really made was deleted at exit


def _load_helper():
    spec = importlib.util.spec_from_file_location("build_tmp_helper", PY_HELPER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_cleanup_never_deletes_a_folder_that_is_not_the_one_this_run_made(
    tmp_path: Path,
) -> None:
    """CL-361: a folder removed and replaced can get the SAME inode back, and a path can be swapped between a check and an rm. Identity is a random token in a marker file, checked on the
    descriptor the delete then uses. An inode number cannot be recycled on this filesystem to order, so "same folder, same inode, but not the one make() made" is built the only way that is exact:
    the original folder, its own marker gone, filled with someone's files."""
    helper = _load_helper()
    base = tmp_path / "tmp"
    base.mkdir()

    # 1. the normal case: the folder, its children (a link is removed, never followed) and itself are gone
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("mine")
    path, token = helper.make(str(base))
    (Path(path) / "sub").mkdir()
    (Path(path) / "sub" / "f").write_text("x")
    os.symlink(precious, Path(path) / "link-to-precious")
    assert (
        helper.clean(path, token) == ""
        and not os.path.exists(path)
        and (precious / "keep.txt").read_text() == "mine"
    )

    # 2. SAME inode, same path, same owner and mode, but not the folder make() made (a recycled inode): its marker is not there, nothing in it is touched
    path, token = helper.make(str(base))
    inode = os.stat(path).st_ino
    os.unlink(os.path.join(path, helper.MARKER))
    (Path(path) / "someone-elses.txt").write_text("not yours")
    assert os.stat(path).st_ino == inode and helper.clean(path, token) != ""
    assert (Path(path) / "someone-elses.txt").read_text() == "not yours"
    # ... and the same with a marker that holds another run's token
    (Path(path) / helper.MARKER).write_text("0" * 32)
    assert helper.clean(path, token) != "" and (Path(path) / "someone-elses.txt").exists()

    # 3. removed and recreated at the same path (a different folder): left alone
    path, token = helper.make(str(base))
    shutil.rmtree(path)
    os.mkdir(path, 0o700)
    (Path(path) / "replacement.txt").write_text("not yours either")
    assert helper.clean(path, token) != "" and (Path(path) / "replacement.txt").exists()

    # 4. the path swapped AFTER the check: the delete goes through the descriptor that was checked (the moved original is emptied), the folder now at the path is not touched
    path, token = helper.make(str(base))
    (Path(path) / "ours.txt").write_text("ours")
    moved = tmp_path / "moved-original"

    def swap() -> None:
        os.rename(path, moved)
        os.mkdir(path, 0o700)
        (Path(path) / "innocent.txt").write_text("not yours")

    helper.clean(path, token, _after_check=swap)
    assert (Path(path) / "innocent.txt").read_text() == "not yours"
    assert (
        sorted(os.listdir(moved)) == []
    )  # the children of the checked folder went, by descriptor, although the path no longer led there

    # 5. a link at the path, or a folder with loose permissions, is refused
    path, token = helper.make(str(base))
    link = base / "crewhub-build.LINKED"
    os.symlink(path, link)
    assert helper.clean(str(link), token) != "" and os.path.exists(
        os.path.join(path, helper.MARKER)
    )
    os.chmod(path, 0o755)
    assert helper.clean(path, token) != "" and os.path.exists(os.path.join(path, helper.MARKER))

    # 6. nothing on another device or a mount point is entered or deleted (the outside review, PR 711: O_NOFOLLOW stops links, not mounts), and the folder is then not removed. A mount cannot be made without
    #    root, so it is emulated through the two hooks of the FUNCTION (the command line passes neither): a child whose device differs, and a same-device child the mount list names.
    for case in ("other-device", "bind-mount", "late-mount"):
        path, token = helper.make(str(base))
        mounted = Path(path) / "mounted"
        mounted.mkdir()
        (mounted / "their-data.txt").write_text("on another filesystem")
        (Path(path) / "ours.txt").write_text("ours")
        (Path(path) / "plain").mkdir()
        (Path(path) / "plain" / "f").write_text("x")
        real = os.path.realpath(path)
        mounted_ino = os.stat(mounted).st_ino
        if case == "other-device":
            why = helper.clean(
                path,
                token,
                _stat_dev=lambda st, ino=mounted_ino: -1 if st.st_ino == ino else st.st_dev,
            )
        elif case == "bind-mount":
            why = helper.clean(path, token, _mounts={os.path.join(real, "mounted")})
        else:  # CL-367: a bind mount made AFTER the list was read: same device, no entry in the list; the hook runs between the list and the walk and changes what the child's mount id reads (Linux: fdinfo `mnt_id`)
            late = {"now": False}
            why = helper.clean(
                path,
                token,
                _mounts=set(),
                _mount_id=lambda fd, ino=mounted_ino, late=late: (
                    99 if late["now"] and os.fstat(fd).st_ino == ino else 5
                ),
                _after_mounts=lambda late=late: late.update(now=True),
            )
        assert "another device or a mount point" in why and "mounted" in why, why
        assert (
            mounted / "their-data.txt"
        ).read_text() == "on another filesystem"  # not entered, not deleted
        assert (
            os.path.isdir(path)
            and not (Path(path) / "ours.txt").exists()
            and not (Path(path) / "plain").exists()
        )  # the rest went, the folder stayed
        assert os.listdir(path) == ["mounted", helper.MARKER] or sorted(os.listdir(path)) == sorted(
            ["mounted", helper.MARKER]
        )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_the_token_is_not_on_the_command_line_and_a_failing_helper_is_said(tmp_path: Path) -> None:
    """The outside review, PR 711: the token travels on stdin (ps shows a command line to other accounts), and a cleanup helper that fails is not swallowed: one line on stderr, the folder stays."""
    text = HELPER.read_text()
    assert (
        'clean "$build_tmp_made" "$build_tmp_token"' not in text
        and "printf '%s\\n' \"$build_tmp_token\" | /usr/bin/python3" in text
    )
    shutil.copy2(HELPER, tmp_path / "build-tmp.sh")
    shutil.copy2(PY_HELPER, tmp_path / "build_tmp.py")
    base = tmp_path / "tmp"
    base.mkdir()
    harness = (
        '. "$H/build-tmp.sh"; build_tmp_make "$BASE" || exit 9; m=$build_tmp_made; rm -f "$H/build_tmp.py"; build_tmp_clean; '
        'echo "rc=$? left=$([ -d "$m" ] && echo yes || echo no)"'
    )
    done = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", harness],
        env={"PATH": os.environ["PATH"], "H": str(tmp_path), "BASE": str(base)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "rc=0 left=yes" in done.stdout, done.stdout + done.stderr
    assert "the cleanup helper failed" in done.stderr and "was left in place" in done.stderr, (
        done.stderr
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: it starts a child that inherits HOME and the safe paths
def test_the_default_base_is_the_platforms_real_temp_folder_and_a_link_is_never_followed(
    tmp_path: Path,
) -> None:
    """CL-368: on macOS /tmp is a link to /private/tmp and the helper refuses a link, so every Mac build stopped with 'no private temp folder'. The default base is now chosen from
    `/usr/bin/uname -s` (macOS /private/tmp, Linux /tmp, anything else refused), checked as before, and used as that one string; a link named by the caller stays refused. The Mac cannot be
    imitated on Linux, so the kernel name is faked through the TEST SEAM (the second argument of build_tmp_make, which build-app.sh and build-sidecar.sh never pass: pinned below)."""
    import platform

    for name, kernel in (
        ("uname-darwin", "Darwin"),
        ("uname-linux", "Linux"),
        ("uname-plan9", "Plan9"),
    ):
        fake = tmp_path / name
        fake.write_text(f'#!/bin/sh\necho "{kernel}"\n')
        fake.chmod(0o755)
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link-to-real"
    os.symlink(real_dir, link)
    harness = r"""
. "$HELPER"
echo "darwin=$(build_tmp_platform_base "$T/uname-darwin") linux=$(build_tmp_platform_base "$T/uname-linux")"
build_tmp_platform_base "$T/uname-plan9" >/dev/null; echo "plan9-rc=$?"
( build_tmp_make "$LINK"; echo "caller-link-rc=$?" )
( build_tmp_make "" "$T/uname-darwin"; echo "darwin-default-rc=$? made=${build_tmp_made:-none}" )
( build_tmp_make "" "$T/uname-plan9"; echo "plan9-default-rc=$?" )
( build_tmp_make; rc=$?; echo "real-default-rc=$rc made=${build_tmp_made:-none} tmpdir=${TMPDIR:-unset}"; trap build_tmp_clean EXIT )
"""
    env = {"PATH": os.environ["PATH"], "HELPER": str(HELPER), "T": str(tmp_path), "LINK": str(link)}
    done = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", harness],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    out = done.stdout
    assert done.returncode == 0, done.stderr
    assert "darwin=/private/tmp linux=/tmp" in out and "plan9-rc=1" in out, (
        out
    )  # the platform's real folder, by the kernel's name; an unknown kernel is not guessed
    assert "caller-link-rc=1" in out and list(real_dir.iterdir()) == [], (
        out
    )  # a link named by the caller stays refused: nothing made behind it
    if not os.path.isdir("/private/tmp"):  # (a Mac has it)
        assert "darwin-default-rc=1 made=none" in out, (
            out
        )  # the Darwin default is /private/tmp ONLY: no fallback to /tmp, no mix of the two strings
    assert "plan9-default-rc=1" in out, out
    want = "/private/tmp" if platform.system() == "Darwin" else "/tmp"
    line = next(line for line in out.splitlines() if line.startswith("real-default-rc="))
    made = line.split("made=", 1)[1].split(" tmpdir=")[0]
    assert (
        line.startswith("real-default-rc=0")
        and made.startswith(want + "/crewhub-build.")
        and line.endswith("tmpdir=" + made)
    ), line  # the real uname: one string for the folder and TMPDIR
    assert not os.path.exists(made)  # and the trap removed it
    for script in ("build-app.sh", "build-sidecar.sh"):
        calls = [
            ln.strip()
            for ln in (SCRIPTS / script).read_text().splitlines()
            if "build_tmp_make" in ln and not ln.lstrip().startswith("#")
        ]
        assert calls and all(ln.startswith("build_tmp_make ||") for ln in calls), (
            script,
            calls,
        )  # no argument: the seam is not reachable from a real build


def test_the_mount_id_of_an_open_folder_is_read_where_the_platform_has_one(tmp_path: Path) -> None:
    """CL-367: the real reader gives the same id for a folder and its child, and None where there is no /proc (macOS)."""
    helper = _load_helper()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if not os.path.exists("/proc/self/fdinfo"):
            assert helper.mount_id(fd) is None
            return
        child = tmp_path / "c"
        child.mkdir()
        cfd = os.open(child, os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert isinstance(helper.mount_id(fd), int) and helper.mount_id(fd) == helper.mount_id(
                cfd
            )
        finally:
            os.close(cfd)
    finally:
        os.close(fd)


def test_a_folder_whose_mount_id_cannot_be_read_is_never_walked_except_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-367 (outside review r1): on Linux an unreadable mount id of the made folder REFUSES (nothing entered, nothing deleted); a child whose id cannot be read is left; macOS (no fdinfo, no bind mounts) is the one explicit branch that goes on with st_dev."""
    helper = _load_helper()
    base = tmp_path / "base"
    base.mkdir()
    path, token = helper.make(str(base))
    (Path(path) / "ours.txt").write_text("ours")
    (Path(path) / "sub").mkdir()
    (Path(path) / "sub" / "f").write_text("x")
    monkeypatch.setattr(helper.sys, "platform", "linux")
    why = helper.clean(path, token, _mount_id=lambda fd: None)
    assert (
        "mount id" in why
        and (Path(path) / "ours.txt").exists()
        and (Path(path) / "sub" / "f").exists()
    )
    ids = {"root": os.stat(path).st_ino}
    why = helper.clean(
        path, token, _mount_id=lambda fd: 5 if os.fstat(fd).st_ino == ids["root"] else None
    )
    assert (
        "another device or a mount point" in why and (Path(path) / "sub" / "f").exists()
    )  # the child's id unreadable: left, not entered
    monkeypatch.setattr(helper.sys, "platform", "darwin")
    assert helper.clean(path, token, _mount_id=lambda fd: None) == "" and not os.path.exists(path)
