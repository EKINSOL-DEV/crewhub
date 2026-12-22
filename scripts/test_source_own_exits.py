"""The steps of check-macos-install.sh, and the download and digest check of
install-service.sh, stop the script by themselves (CL-918).

The guard reads the three install scripts line by line, without comments. It sees only:
- a line that begins with `[[` and ends with `]]`, or begins with `((` and ends with `))`,
  with or without a `;` after it: under `set -e` that does not stop every version of Bash;
- a line that begins with `(`, holds a `;` before a `)`, and has `||` after that `)`, with
  at most a redirect between them: `( check; use ) || exit`;
- a line that begins with `)` and has `||` after it in the same way.
The `||` switches `set -e` off inside the block, so `use` runs after a failed `check`.
Every other spelling of these forms passes unseen. A plain `( ... )` block is allowed:
install-source.sh has them and relies on `set -e` there.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_source_entry as entry

SCRIPTS = Path(__file__).resolve().parent
NAMES = ("install-service.sh", "install-source.sh", "check-macos-install.sh")


# A quoted text is kept, a comment outside quotes is dropped.
COMMENT = re.compile(r"""('[^']*'|"(?:\\.|[^"\\])*")|(?:^|(?<=\s))\#.*""")
UNSAFE = re.compile(
    r"""^\s*(?:
        (?:\[\[\s.*\]\]|\(\(.*\)\))\s*;?\s*$
        | \((?!\().*;.*\)[^()|;]*\|\|
        | \)[^()|;]*\|\|
    )""",
    re.VERBOSE,
)


def without_set_e(text):
    """A copy in which only a step's own exit can stop the script."""
    bare, count = re.subn(r"(?m)^(\s*set -)e(u)", r"\1\2", text)
    assert count == 1, count
    return bare


def unsafe_lines(text):
    lines = [COMMENT.sub(lambda m: m[1] or "", line) for line in text.splitlines()]
    return [n for n, line in enumerate(lines, 1) if UNSAFE.search(line)]


class GuardTests(unittest.TestCase):
    def test_the_install_scripts_hold_no_unsafe_form(self):
        for name in NAMES:
            with self.subTest(name=name):
                self.assertEqual(unsafe_lines((SCRIPTS / name).read_text()), [])

    def test_the_guard_sees_both_forms_and_leaves_safe_lines_alone(self):
        for line in (
            '    [[ $(clean git -C "$root/source" rev-parse HEAD) == "$sha" ]]',
            "[[ $a == b && -d $c ]]  # why",
            "[[ -d $dir ]];",
            '[[ $a == "x # y" ]]',
            "((count))",
            "( check; use ) || exit 1",
            "  ( check; use ) >log 2>&1 || exit 1",
            ") || exit 1",
            ") >log || fail 'x'",
        ):
            with self.subTest(line=line):
                self.assertEqual(unsafe_lines("cat <<< word\n" + line), [2])
        for line in (
            "[[ $a == b ]] || exit 1",
            "[[ $a == b ]] || {",
            "[[ -n $a ]] && echo hi",
            "   [[ $# -eq 2 && $2 != --service ]]; then",
            "is_b() { [[ $1 == b ]]; }",
            "( cd a && check ) || exit 1",
            "( check; use )",
            "( check; use )  # why || exit",
            "( check )  # one; two) || three",
            "# ( check; use ) || exit 1",
            "[[ $a == b ]] || exit 1  # not a bare [[ ]]",
            ")",
            "((count)) || exit 1",
            "x=$((1 + 2))",
        ):
            with self.subTest(line=line):
                self.assertEqual(unsafe_lines(line), [])


class ServiceDownloadTests(unittest.TestCase):
    def test_the_download_runs_only_after_its_digest_matches(self):
        text = (SCRIPTS / "install-service.sh").read_text()
        cases = ("right", "wrong", "empty", "failed", "no tool", "tool fails", "silent tool")
        for case in cases:
            for script in (text, without_set_e(text)):
                with self.subTest(case=case, set_e=script is text):
                    self.check(case, script)

    def check(self, case, script):
        world = entry.ServiceEntryTests("run_entry")
        self.addCleanup(world.doCleanups)
        world.setUp()
        digest = world.env["CREWHUB_INSTALLER_SHA256"]
        tool = {"tool fails": f"echo '{digest}  -'; exit 1", "silent tool": "exit 0"}
        if case == "wrong":
            world.payload.write_text(world.payload.read_text() + "# changed\n")
        elif case == "empty":
            world.payload.write_text("")
        elif case == "failed":
            with (world.bin / "curl").open("a") as curl:
                curl.write("sys.exit(22)\n")
        elif case == "no tool":
            for name in ("mktemp", "rm"):
                (world.bin / name).symlink_to(shutil.which(name))
            world.env["PATH"] = str(world.bin)
        elif case in tool:
            for name in ("sha256sum", "shasum"):
                (world.bin / name).write_text(f"#!/bin/sh\n{tool[case]}\n")
                (world.bin / name).chmod(0o700)
        result = world.run_entry(script=script)
        self.assertEqual(result.returncode == 0, case == "right", result.stderr)
        self.assertEqual(world.executed.exists(), case == "right")


class MacCheckTests(unittest.TestCase):
    """check-macos-install.sh with a stand-in installer in a throwaway repository."""

    def check(self, case, set_e):
        temp = tempfile.TemporaryDirectory(prefix="mc-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        repo, tools = root / "repo", root / "bin"
        (repo / "scripts").mkdir(parents=True)
        tools.mkdir()
        # A failed check keeps its folder, so this test makes it and removes only that one.
        parent = tempfile.mkdtemp(prefix="chl-ci.", dir="/tmp")  # noqa: S108 - the script's own place
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        programs = {
            "uname": "echo Darwin",
            "sw_vers": "echo test",
            "mktemp": f"mkdir -p '{parent}' && echo '{parent}'",
        }
        if case == "mktemp":
            programs["mktemp"] = f"echo '{parent}'; exit 1"
        text = (SCRIPTS / "check-macos-install.sh").read_text()
        # A container may run the tests as root; the refusal of root is not under test.
        for old, new in (
            ("$EUID -eq 0", "1 -eq 0"),
            ("PATH=/usr/bin:/bin:", f"PATH={tools}:/usr/bin:/bin:"),
        ):
            self.assertEqual(text.count(old), 1)
            text = text.replace(old, new)
        script = repo / "scripts/check-macos-install.sh"
        script.write_text(text if set_e else without_set_e(text))
        (repo / "scripts/install-source.sh").write_text(
            f"""set -e
git clone --quiet "{repo}" "$4/source"
git -C "$4/source" checkout --quiet HEAD~{int(case == "commit")}
mkdir -p "$4/source/services/api/.venv/bin"
printf '#!/bin/sh\\nexit {int(case == "smoke")}\\n' > "$4/source/services/api/.venv/bin/python"
chmod 700 "$4/source/services/api/.venv/bin/python"
exit {int(case == "install")}
"""
        )
        env = {
            "HOME": str(root),
            "PATH": f"{tools}:/usr/bin:/bin",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
        for role in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{role}_NAME"] = "test"
            env[f"GIT_{role}_EMAIL"] = "test@example.invalid"

        def run(*command):
            return subprocess.run(
                command, cwd=repo, env=env, capture_output=True, text=True, timeout=20, check=False
            )

        run("git", "init", "--quiet")
        run("git", "commit", "--quiet", "--allow-empty", "-m", "first")
        run("git", "add", ".")
        run("git", "commit", "--quiet", "-m", "second")
        head = run("git", "rev-parse", "HEAD").stdout.strip()
        if case == "rev-parse":  # prints the right commit and then fails
            real = shutil.which("git", path="/usr/bin:/bin")
            programs["git"] = f"""case " $* " in *" rev-parse HEAD "*) echo {head}; exit 1 ;; esac
exec {real} "$@\""""
        for name, body in programs.items():
            (tools / name).write_text(f"#!/bin/sh\n{body}\n")
            (tools / name).chmod(0o700)
        bash = os.environ.get("CREWHUB_TEST_BASH", "/bin/bash")
        return run(bash, str(script), head, "--service")

    def test_a_failed_step_ends_the_check_without_a_pass(self):
        for case in ("good", "mktemp", "install", "rev-parse", "commit", "smoke"):
            for set_e in (True, False):
                with self.subTest(case=case, set_e=set_e):
                    result = self.check(case, set_e)
                    passed = re.findall(r"^PASS: (\w+)", result.stdout, re.M)
                    if case == "good":
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(passed, ["launcher", "service"])
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(passed, [])
                        # Only the launcher check began; before mktemp there is nothing to report.
                        started = result.stderr.count("Check incomplete.")
                        self.assertEqual(started, int(case != "mktemp"))


if __name__ == "__main__":
    unittest.main()
