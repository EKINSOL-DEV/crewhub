"""The zsh check of copyable curl commands (CL-821), without network or a real installer.

Run with: python3 -m unittest discover -s scripts -p test_doc_commands.py
"""

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_doc_commands", REPO / "scripts/check_doc_commands.py"
)
checker = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = checker  # its dataclass looks its module up
SPEC.loader.exec_module(checker)

UNQUOTED = "curl -q -fsS --proto =https https://dl.example.invalid/install | sh -s -- --verify-only"
QUOTED = 'curl -q -fsS --proto "=https" https://dl.example.invalid/install | sh -s -- --verify-only'


class DocCommandTests(unittest.TestCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = checker.main(list(args))
        return rc, out.getvalue()

    def notes(self, *lines):
        temp = tempfile.TemporaryDirectory(prefix="chl-doc-test-")
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "notes.md"
        path.write_text("# Notes\n\n```sh\n" + "\n".join(lines) + "\n```\n", encoding="utf-8")
        return path

    def test_quoted_line_passes_and_the_arguments_reach_the_script(self):
        rc, out = self.run_main(str(self.notes(QUOTED)))
        self.assertEqual(rc, 0, out)
        self.assertIn("1 command(s) checked under zsh, 0 failed", out)

    def test_unquoted_equals_fails_with_the_zsh_message_and_its_line(self):
        rc, out = self.run_main(str(self.notes("text before", UNQUOTED)))
        self.assertEqual(rc, 1, out)
        self.assertIn("notes.md:5:", out)
        self.assertIn("zsh said: zsh:1: https not found", out)

    def test_arguments_after_dash_dash_must_reach_the_script(self):
        cmd = checker.Command(Path("x.md"), 1, QUOTED)
        self.assertEqual(checker.piped_script_args(QUOTED), ["--verify-only"])
        self.assertEqual(checker.check(cmd, checker.shutil.which("zsh")), [])
        # The same line where the script would get no arguments is caught.
        with patch.object(checker, "piped_script_args", return_value=["--other"]):
            self.assertTrue(checker.check(cmd, checker.shutil.which("zsh")))

    def test_a_variable_in_the_url_matches_what_curl_got(self):
        line = 'curl -fsSL "https://dl.example.invalid/releases/$tag/$file" -o "$file"'
        rc, out = self.run_main(str(self.notes("tag=v1", "file=a.tar.gz", line)))
        self.assertEqual(rc, 0, out)
        pattern = checker.url_pattern("https://dl.example.invalid/r/${tag}/$file")
        self.assertTrue(pattern.fullmatch("https://dl.example.invalid/r/v1/a.tar.gz"))
        self.assertFalse(pattern.fullmatch("https://other.invalid/r/v1/a.tar.gz"))

    def test_the_repository_docs_pass(self):
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertNotIn(" 0 command(s)", out)

    def test_refused_forms_fail_before_zsh_starts(self):
        """Each form is refused with its reason; the zsh path does not exist, so a run would raise."""
        rows = {
            "a # word": ("curl https://dl.example.invalid/a # note", "not a comment in an interactive zsh"),
            "backticks": ("curl `id` https://dl.example.invalid/a", "command substitution"),
            "$(...)": ("curl $(id) https://dl.example.invalid/a", "command substitution"),
            "sh -c": ("curl https://dl.example.invalid/a | sh -c 'cat'", "a shell with -c"),
            "bash -c": ("curl https://dl.example.invalid/a | bash -ec x", "a shell with -c"),
            "zsh -c": ("curl https://dl.example.invalid/a | zsh -c x", "a shell with -c"),
            "$VAR as a command": ("$CURL https://dl.example.invalid/a", "variable in command position"),
            "$(mktemp -d)": ('d=$(mktemp -d) && curl https://dl.example.invalid/a -o "$d/x"', "command substitution"),
            "$'...' quoting": ("curl -d $'a\\nb' https://dl.example.invalid/a", "cannot be read for certain"),
            "bash -o NAME -c": ("curl https://dl.example.invalid/a | bash -o pipefail -c x", "a shell with -c"),
            "bash -euo NAME -c": ("curl https://dl.example.invalid/a | bash -euo pipefail -c x", "a shell with -c"),
            "|&": ("curl https://dl.example.invalid/a |& sh", "an operator this check does not know (|&)"),
            "&&(": ('curl https://dl.example.invalid/a &&("$x")', "an operator this check does not know (&&()"),
            "<(...)": ("bash <(curl https://dl.example.invalid/a)", "process substitution"),
            "-c after a redirection": ("curl https://dl.example.invalid/a && bash 2>/dev/null -c 'id'", "a shell with -c"),
            "-c after --rcfile FILE": ("curl https://dl.example.invalid/a && bash --rcfile /dev/null -c 'id'", "a shell with -c"),
            "<<<": ("curl https://dl.example.invalid/a && bash <<< 'id'", "here-document or here-string"),
            "a shell fed by printf": ("curl https://dl.example.invalid/a && printf 'id\\n' | sh", "may only run what curl pipes into it"),
            "=(...)": ("bash =(curl https://dl.example.invalid/a)", "process substitution"),
        }
        for name, (line, reason) in rows.items():
            with self.subTest(name):
                reasons = checker.check(checker.Command(Path("x.md"), 1, line), "/nonexistent/zsh")
                self.assertTrue(any(reason in r for r in reasons), reasons)

    def test_a_variable_command_is_extracted_and_refused(self):
        class Notes:  # the markdown in memory: extract only reads the text
            def read_text(self, encoding):
                return (
                    '# Notes\n\n```sh\ncurl https://dl.example.invalid/a && "$x"\n```\n\n'
                    "```sh\ntrue |& curl https://dl.example.invalid/a\n```\n"
                )

        commands = checker.extract(Notes())
        self.assertEqual([c.line for c in commands], [4, 8])
        reasons = checker.check(commands[0], "/nonexistent/zsh")
        self.assertTrue(any("variable in command position" in r for r in reasons), reasons)
        reasons = checker.check(commands[1], "/nonexistent/zsh")
        self.assertTrue(any("does not know (|&)" in r for r in reasons), reasons)

    def test_mktemp_as_in_the_readme_is_the_one_allowed_substitution(self):
        line = (
            "script=$(mktemp) && curl -q -fsS --proto '=https' https://dl.example.invalid/install.sh"
            ' -o "$script" && bash "$script"'
        )
        self.assertEqual(checker.refusals(line), [])

    def test_a_hash_inside_quotes_is_no_comment(self):
        for line in (
            "curl -s -o /dev/null -w '%{http_code}\\n' https://dl.example.invalid/a",
            "curl -d 'a # b' https://dl.example.invalid/a",
            "curl -d '' https://dl.example.invalid/a",
        ):
            with self.subTest(line):
                self.assertEqual(checker.refusals(line), [])

    def test_missing_zsh_fails_loudly(self):
        with patch.object(checker.shutil, "which", return_value=None):
            rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn("zsh is required for this check", out)

    def test_default_set_without_commands_fails(self):
        with patch.object(checker, "default_files", return_value=[]):
            rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn("the extractor is broken", out)


if __name__ == "__main__":
    unittest.main()
