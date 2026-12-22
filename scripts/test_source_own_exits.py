"""The steps of check-macos-install.sh, and the download and digest check of
install-service.sh, stop the script by themselves (CL-918).

The guard looks for two forms, one line at a time, also in install-source.sh:
- a `[[ ... ]]` or `(( ... ))` that is the whole line: under `set -e` it does not stop
  every version of Bash;
- `( check; use ) || exit`, on one line or closed by a line `) || exit`: the `||` switches
  `set -e` off inside the block, so `use` runs after a failed `check`.
It is not a shell parser. Not covered: the same block after `if` or another command, or
closed on the line of its last step; `{ ...; } ||`; `x=$(check; use) ||`; a function
with several steps before `||`; and a bare test over two lines or behind other code.
A plain `( ... )` block is allowed; install-source.sh has them and relies on `set -e` there.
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


UNSAFE = re.compile(
    r"""^\s*(?:
        (?:\[\[\s.*\]\]|\(\(.*\)\))\s*(?:\#.*)?$   # a test that is the whole line
        | \((?!\().*;.*\)[^()|;]*\|\|              # ( check; use ) || ...
        | \)[^()|;]*\|\|                           # the last line of a block: ) || ...
    )""",
    re.VERBOSE,
)


def unsafe_lines(text):
    return [n for n, line in enumerate(text.splitlines(), 1) if UNSAFE.search(line)]


class GuardTests(unittest.TestCase):
    def test_the_install_scripts_hold_no_unsafe_form(self):
        for name in NAMES:
            with self.subTest(name=name):
                self.assertEqual(unsafe_lines((SCRIPTS / name).read_text()), [])

    def test_the_guard_sees_both_forms_and_leaves_safe_lines_alone(self):
        for line in (
            '    [[ $(clean git -C "$root/source" rev-parse HEAD) == "$sha" ]]',
            "[[ $a == b && -d $c ]]  # why",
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
            ")",
            "((count)) || exit 1",
            "x=$((1 + 2))",
        ):
            with self.subTest(line=line):
                self.assertEqual(unsafe_lines(line), [])


class ServiceDownloadTests(unittest.TestCase):
    def test_the_download_runs_only_after_its_digest_matches(self):
        text = (SCRIPTS / "install-service.sh").read_text()
        # Without set -e only the step's own exit can stop the script.
        bare, count = re.subn(r"(?m)^(\s*set -)e(u)$", r"\1\2", text)
        self.assertEqual(count, 1)
        cases = ("right", "wrong", "empty", "failed", "no tool", "tool fails", "silent tool")
        for case in cases:
            for script in (text, bare):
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

    def check(self, commits_back, smoke_status):
        temp = tempfile.TemporaryDirectory(prefix="mc-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        repo, tools = root / "repo", root / "bin"
        (repo / "scripts").mkdir(parents=True)
        tools.mkdir()
        for name, says in (("uname", "Darwin"), ("sw_vers", "test")):
            (tools / name).write_text(f"#!/bin/sh\necho {says}\n")
            (tools / name).chmod(0o700)
        text = (SCRIPTS / "check-macos-install.sh").read_text()
        # A container may run the tests as root; the refusal of root is not under test.
        self.assertEqual(text.count("$EUID -eq 0"), 1)
        script = repo / "scripts/check-macos-install.sh"
        script.write_text(text.replace("$EUID -eq 0", "1 -eq 0"))
        (repo / "scripts/install-source.sh").write_text(
            f"""set -e
git clone --quiet "{repo}" "$4/source"
git -C "$4/source" checkout --quiet HEAD~{commits_back}
mkdir -p "$4/source/services/api/.venv/bin"
printf '#!/bin/sh\\nexit {smoke_status}\\n' > "$4/source/services/api/.venv/bin/python"
chmod 700 "$4/source/services/api/.venv/bin/python"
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
        bash = os.environ.get("CREWHUB_TEST_BASH", "/bin/bash")
        result = run(bash, str(script), head)
        # A failed check keeps its folder for a person to look at.
        kept = re.search(r"locally: (/tmp/chl-ci\.\w{8})$", result.stderr, re.M)
        if kept:
            self.addCleanup(shutil.rmtree, kept[1])
        return result

    def test_pass_needs_the_right_commit_and_a_good_smoke_test(self):
        good = self.check(0, 0)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("PASS: launcher", good.stdout)
        for commits_back, smoke_status in ((1, 0), (0, 1)):
            with self.subTest(commits_back=commits_back, smoke_status=smoke_status):
                failed = self.check(commits_back, smoke_status)
                self.assertNotEqual(failed.returncode, 0)
                self.assertNotIn("PASS", failed.stdout)
                self.assertIn("Check incomplete", failed.stderr)


if __name__ == "__main__":
    unittest.main()
