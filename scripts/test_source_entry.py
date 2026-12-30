"""Exercise the POSIX piped entry point without network or installation."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENTRY = Path(__file__).resolve().with_name("install-service.sh")


class ServiceEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="entry-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls.json"
        self.executed = self.root / "executed"
        self.payload = self.root / "payload.sh"
        self.payload.write_text('printf "%s\\n" "$@" > "$TEST_EXEC"\n')
        self.commit = "1" * 40
        self.env = dict(os.environ)
        for name in ("CREWHUB_REF", "CREWHUB_COMMIT", "CREWHUB_INSTALLER_SHA256"):
            self.env.pop(name, None)
        self.env.update(
            {
                "PATH": str(self.bin) + ":/usr/bin:/bin",
                "TMPDIR": str(self.root),
                "CREWHUB_COMMIT": self.commit,
                "CREWHUB_INSTALLER_SHA256": hashlib.sha256(
                    self.payload.read_bytes()
                ).hexdigest(),
                "TEST_EXEC": str(self.executed),
                "TEST_CALLS": str(self.calls),
                "TEST_PAYLOAD": str(self.payload),
            }
        )
        uname = self.bin / "uname"
        uname.write_text("#!/bin/sh\nprintf 'Darwin\\n'\n")
        uname.chmod(0o700)
        curl = self.bin / "curl"
        curl.write_text(
            "#!"
            + sys.executable
            + "\n"
            + """
import json, os, pathlib, shutil, sys
args = sys.argv[1:]
pathlib.Path(os.environ["TEST_CALLS"]).write_text(json.dumps(args))
shutil.copyfile(os.environ["TEST_PAYLOAD"], args[args.index("-o") + 1])
if "--write-out" in args:
    print(os.environ.get("TEST_HTTP_CODE", "200"), end="")
"""
        )
        curl.chmod(0o700)

    def run_entry(self, *args, script=None):
        return subprocess.run(
            ["/bin/sh", "-s", "--", *args],
            input=ENTRY.read_text() if script is None else script,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_verified_commit_download_preserves_spaced_arguments(self):
        result = self.run_entry("--dir", "/tmp/a spaced install", "--port", "18765")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.executed.read_text().splitlines(),
            [
                "--commit",
                self.commit,
                "--service",
                "--dir",
                "/tmp/a spaced install",
                "--port",
                "18765",
            ],
        )
        args = json.loads(self.calls.read_text())
        self.assertIn(
            f"https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/{self.commit}/scripts/install-source.sh",
            args,
        )
        self.assertEqual(args[:4], ["-q", "-fsS", "--proto", "=https"])
        self.assertNotIn("--location", args)
        self.assertNotIn("-L", args)
        self.assertEqual(list(self.root.glob("crewhub-install.*")), [])

    def test_redirect_with_matching_body_is_not_executed(self):
        self.env["TEST_HTTP_CODE"] = "302"
        result = self.run_entry()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HTTP 200", result.stderr)
        self.assertFalse(self.executed.exists())
        self.assertEqual(list(self.root.glob("crewhub-install.*")), [])

    def test_checksum_mismatch_never_executes_download(self):
        self.env["CREWHUB_INSTALLER_SHA256"] = "0" * 64
        result = self.run_entry()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.executed.exists())
        self.assertEqual(list(self.root.glob("crewhub-install.*")), [])

    def test_moving_or_malformed_revisions_refuse_before_download(self):
        if sys.platform == "darwin":
            self.env["LC_ALL"] = "en_US.UTF-8"
        for value in ("develop", "1" * 39, "A" * 40, "1" * 41, "../develop"):
            with self.subTest(value=value):
                self.env["CREWHUB_COMMIT"] = value
                self.assertNotEqual(self.run_entry().returncode, 0)
                self.assertFalse(self.calls.exists())
        self.env["CREWHUB_COMMIT"] = self.commit
        self.env["CREWHUB_INSTALLER_SHA256"] = "B" * 64
        self.assertNotEqual(self.run_entry().returncode, 0)
        self.assertFalse(self.calls.exists())
        self.env["CREWHUB_INSTALLER_SHA256"] = "0" * 64
        self.env["CREWHUB_REF"] = "develop"
        self.assertNotEqual(self.run_entry().returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_one_override_without_the_other_refuses_before_download(self):
        digest = self.env["CREWHUB_INSTALLER_SHA256"]
        for kept, dropped, value in (
            ("CREWHUB_COMMIT", "CREWHUB_INSTALLER_SHA256", self.commit),
            ("CREWHUB_INSTALLER_SHA256", "CREWHUB_COMMIT", digest),
            ("CREWHUB_COMMIT", "CREWHUB_INSTALLER_SHA256", ""),
        ):
            with self.subTest(kept=kept, value=value):
                self.env.pop(dropped)
                self.env[kept] = value
                result = self.run_entry()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("or neither", result.stderr)
                self.assertFalse(self.calls.exists())
                self.env.update(
                    {"CREWHUB_COMMIT": self.commit, "CREWHUB_INSTALLER_SHA256": digest}
                )

    def test_arguments_cannot_override_revision_or_service_mode(self):
        for args in (
            ("--ref", "develop"),
            ("--commit", "2" * 40),
            ("--no-start",),
            ("--dir",),
        ):
            with self.subTest(args=args):
                self.assertNotEqual(self.run_entry(*args).returncode, 0)
                self.assertFalse(self.calls.exists())

    def test_truncated_script_never_downloads_or_executes(self):
        lines = ENTRY.read_text().splitlines(keepends=True)
        for cut in range(1, len(lines)):
            with self.subTest(cut=cut):
                self.run_entry(script="".join(lines[:cut]))
                self.assertFalse(self.calls.exists())
                self.assertFalse(self.executed.exists())
                self.assertEqual(list(self.root.glob("crewhub-install.*")), [])


if __name__ == "__main__":
    unittest.main()
