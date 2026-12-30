"""Safety regressions for the explicit, destructive disposable smoke harness."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import smoke_source_install as smoke

INSTALL = ["service", "install", "--require-claim"]


class SmokeClaimTests(unittest.TestCase):
    def test_legacy_launcher_refuses_install_without_setup_retry_or_cleanup(self):
        # A legacy launcher would ignore the environment and adopt an existing
        # service on plain `install`. Its parser rejects the new option instead.
        def legacy(args, **kwargs):
            self.assertEqual(args[1:], INSTALL)
            self.assertEqual(kwargs["env"]["CREWHUB_SERVICE_CLAIM"], server.claim)
            return subprocess.CompletedProcess(args, 2, "", "unrecognized arguments")

        with (
            patch.object(smoke.os, "environ", {}),
            patch.object(
                smoke, "service_lock", side_effect=lambda *_: contextlib.nullcontext()
            ),
            patch.object(smoke, "require_fresh"),
            patch.object(smoke.secrets, "token_hex", return_value="smoke-claim"),
            patch.object(smoke.ServiceServer, "owns_service", return_value=False),
            patch.object(smoke.subprocess, "run", side_effect=legacy) as run,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            server = smoke.ServiceServer(Path("install"))
            with self.assertRaisesRegex(
                smoke.SmokeFailure, r"service install failed \(exit 2\)"
            ):
                server.start()
            server.cleanup()
            server.release()
            run.assert_called_once()


class ServiceLockTests(unittest.TestCase):
    """Model the two kernel locks and commands in memory, including the competing install."""

    command = ".service-command.lock"
    claim = ".service-claim.lock"

    def setUp(self):
        self.root = Path("/tmp/chl-ci.sample/install")
        self.events = []
        self.held = set()
        self.busy = None
        self.info = SimpleNamespace(st_mode=0o100600, st_uid=os.getuid(), st_nlink=1)
        patches = contextlib.ExitStack()
        self.addCleanup(patches.close)
        for module, name, fake in (
            (smoke.os, "open", self.open_lock),
            (smoke.os, "fstat", lambda fd: self.info),
            (smoke.os, "close", self.close_lock),
            (smoke.os, "environ", {}),
            (smoke.fcntl, "flock", self.flock),
            (smoke.secrets, "token_hex", lambda _: "fake-claim"),
        ):
            patches.enter_context(patch.object(module, name, fake))
        self.run = patches.enter_context(patch.object(smoke.subprocess, "run"))

    def open_lock(self, path, flags, mode):
        self.assertIn(path.name, (self.command, self.claim))
        self.assertEqual(flags, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        self.assertEqual(mode, 0o600)
        self.events.append(("open", path.name))
        return path.name

    def flock(self, fd, operation):
        self.assertEqual(operation, smoke.fcntl.LOCK_EX | smoke.fcntl.LOCK_NB)
        if self.busy == fd or fd in self.held:
            raise BlockingIOError
        self.held.add(fd)
        self.events.append(("lock", fd))

    def close_lock(self, fd):
        self.held.discard(fd)
        self.events.append(("close", fd))

    def test_claim_is_acquired_under_the_command_lock_then_the_cli_can_take_it(self):
        def recheck(root, *, service):
            self.assertTrue(service)
            if self.events:  # the first check is read-only, before any lock
                self.assertEqual(self.held, {self.command, self.claim})
                self.events.append("fresh")

        def launcher(args, **kwargs):
            self.assertEqual(self.held, {self.claim})
            if args[1:] == INSTALL:
                # The real CLI needs the command lock during its own install.
                with smoke.service_lock(self.root / self.command, "busy"):
                    self.assertEqual(
                        kwargs["env"]["CREWHUB_SERVICE_CLAIM"], "fake-claim"
                    )
            if args[1:] == ["service", "status"]:
                return subprocess.CompletedProcess(
                    args, 1, "Service not installed.", ""
                )
            return subprocess.CompletedProcess(args, 0, "", "")

        self.run.side_effect = launcher
        with (
            patch.object(smoke, "require_fresh", recheck),
            patch.object(Path, "resolve", lambda path: path),
            patch.object(Path, "mkdir"),
            patch.object(Path, "rmdir"),
            patch.object(Path, "read_bytes", return_value=b"same config"),
            patch.object(Path, "is_file", return_value=True),
            patch.object(smoke.ServiceServer, "owns_service", return_value=True),
            patch.object(
                smoke,
                "exercise_fresh",
                side_effect=lambda root, service_server: service_server.start(),
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            smoke.exercise(self.root, service=True)
        self.assertEqual(
            self.events[:6],
            [
                ("open", self.command),
                ("lock", self.command),
                ("open", self.claim),
                ("lock", self.claim),
                "fresh",
                ("close", self.command),
            ],
        )
        self.assertEqual(
            [call.args[0][1:] for call in self.run.call_args_list],
            [INSTALL, ["setup-code"], ["service", "uninstall"], ["service", "status"]],
        )
        self.assertEqual(self.events[-1], ("close", self.claim))
        self.assertFalse(self.held)

    def test_a_busy_command_or_claim_never_reaches_a_service_action(self):
        for busy in (self.command, self.claim):
            self.busy = busy
            with (
                self.subTest(busy=busy),
                self.assertRaisesRegex(smoke.SmokeFailure, "wait for"),
            ):
                smoke.ServiceServer(self.root)
            self.assertFalse(self.held)
            self.assertIn(("close", busy), self.events)
            if busy == self.command:
                self.assertNotIn(("open", self.claim), self.events)
        self.run.assert_not_called()

    def test_a_stale_claim_explains_how_to_retry_without_touching_the_service(self):
        folder = SimpleNamespace(st_mode=0o40700, st_uid=os.getuid())
        with (
            patch.object(Path, "resolve", lambda path: path),
            patch.object(Path, "lstat", return_value=folder),
            patch.object(Path, "is_file", return_value=True),
            patch.object(Path, "is_symlink", return_value=False),
            patch.object(Path, "exists", lambda path: path.name == ".service-claim"),
            self.assertRaises(smoke.SmokeFailure) as failure,
        ):
            smoke.require_fresh(self.root, service=True)
        self.assertIn("retry with a fresh disposable installation", str(failure.exception))
        self.assertNotIn("/", str(failure.exception))
        self.run.assert_not_called()

    def test_a_service_that_appears_before_the_locks_are_taken_blocks_the_smoke(self):
        # The first preflight already passed. Now the ordinary install has left an
        # orphan record, a plist, or a service log, even if its job isn't loaded.
        for name in (".service-orphan.plist", "logs", "LaunchAgents"):

            def appeared(path, name=name):
                self.assertEqual(self.held, {self.command, self.claim})
                if name == "LaunchAgents":
                    return path.parent.name == name and path.suffix == ".plist"
                return path.name == name

            folder = SimpleNamespace(st_mode=0o40700, st_uid=os.getuid())
            with (
                self.subTest(name=name),
                patch.object(smoke.sys, "platform", "darwin"),
                patch.object(Path, "resolve", lambda path: path),
                patch.object(Path, "home", return_value=Path("home")),
                patch.object(Path, "lstat", return_value=folder),
                patch.object(Path, "is_file", return_value=True),
                patch.object(Path, "is_symlink", return_value=False),
                patch.object(Path, "exists", appeared),
                patch.object(Path, "is_dir", return_value=True),
                patch.object(Path, "iterdir", return_value=iter(["service.log"])),
                self.assertRaises(smoke.SmokeFailure),
            ):
                smoke.ServiceServer(self.root)
            self.assertFalse(self.held)
        self.run.assert_not_called()

    def test_unsafe_or_unopenable_lock_is_refused_without_a_path(self):
        for key, value in (
            ("st_mode", 0o010600),
            ("st_mode", 0o100622),
            ("st_uid", -1),
            ("st_nlink", 2),
        ):
            with (
                self.subTest(key=key, value=value),
                patch.object(self.info, key, value),
                self.assertRaisesRegex(smoke.SmokeFailure, "safe service locks"),
            ):
                smoke.ServiceServer(self.root)
            self.assertFalse(self.held)
        with (
            patch.object(smoke.os, "open", side_effect=OSError("internal path")),
            self.assertRaisesRegex(smoke.SmokeFailure, "fresh disposable") as failure,
        ):
            smoke.ServiceServer(self.root)
        self.assertNotIn("internal path", str(failure.exception))
        self.run.assert_not_called()


class SmokeSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="chl-ci.", dir="/tmp")
        self.addCleanup(self.temporary.cleanup)
        self.parent = Path(self.temporary.name).resolve()
        self.root = self.parent / "install"
        self.root.mkdir(mode=0o700)
        (self.root / ".crewhub-source-install").touch(mode=0o600)
        (self.root / "config.json").write_text(
            json.dumps({"owner": "smoke-admin", "port": 18765})
        )
        self.home = self.parent / "home"
        self.home.mkdir(mode=0o700)
        self.addCleanup(patch.stopall)
        patch.object(smoke.sys, "platform", "darwin").start()
        patch.object(smoke.Path, "home", return_value=self.home).start()
        self.run = patch.object(
            smoke.subprocess, "run", side_effect=self.fake_run
        ).start()
        self.popen = patch.object(smoke.subprocess, "Popen").start()
        self.browser = patch.object(smoke, "Browser").start()

    def write_claim(self, kwargs):
        # What the CLI does first under its lock for a claimed install.
        claim = kwargs["env"]["CREWHUB_SERVICE_CLAIM"]
        (self.root / ".service-claim").write_text(claim + "\n")

    def fake_run(self, args, **kwargs):
        if args[:2] == ["/bin/launchctl", "print"]:
            return subprocess.CompletedProcess(args, 113, "", "")
        if args[1:] == INSTALL:
            self.write_claim(kwargs)
        if args[-2:] == ["service", "uninstall"]:
            (self.root / ".service-claim").unlink()
        if args[-1] == "setup-code":
            return subprocess.CompletedProcess(args, 0, "chs_" + "a" * 43, "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def commands(self):
        return [call.args[0] for call in self.run.call_args_list]

    def launcher_commands(self):
        return [args[1:] for args in self.commands() if args[0] != "/bin/launchctl"]

    def assert_no_mutations(self):
        self.popen.assert_not_called()
        self.browser.assert_not_called()
        self.assertTrue(
            all(args[:2] == ["/bin/launchctl", "print"] for args in self.commands())
        )
        self.assertFalse((self.root / ".smoke-lock").exists())

    def test_normal_installation_is_never_a_target_even_without_database(self):
        ordinary = self.parent / "my-crewhub"
        ordinary.mkdir(mode=0o700)
        (ordinary / ".crewhub-source-install").touch()
        for service in (False, True):
            with (
                self.subTest(service=service),
                self.assertRaisesRegex(smoke.SmokeFailure, "disposable"),
            ):
                smoke.exercise(ordinary, service=service)
        self.assert_no_mutations()

    def test_existing_database_setup_upload_socket_or_logs_refused_in_both_modes(self):
        for name in (
            "data/state/crewhub.db",
            "data/state/setup-token",
            "data/state/crewhub.db-wal",
            "data/uploads/file",
            "run/api",
            "logs/service.log",
        ):
            target = self.root / name
            target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            target.write_bytes(b"existing user data")
            for service in (False, True):
                with (
                    self.subTest(name=name, service=service),
                    self.assertRaisesRegex(smoke.SmokeFailure, "fresh disposable"),
                ):
                    smoke.exercise(self.root, service=service)
                self.assertEqual(target.read_bytes(), b"existing user data")
            shutil.rmtree(self.root / name.split("/", 1)[0])
        self.assert_no_mutations()

    def test_existing_plist_refused_before_any_launchctl_command(self):
        label = (
            "dev.crewhub.source."
            + hashlib.sha256(os.fsencode(self.root)).hexdigest()[:16]
        )
        plist = self.home / "Library/LaunchAgents" / f"{label}.plist"
        plist.parent.mkdir(parents=True)
        plist.write_bytes(b"existing plist")
        for service in (False, True):
            with (
                self.subTest(service=service),
                self.assertRaisesRegex(smoke.SmokeFailure, "existing service plist"),
            ):
                smoke.exercise(self.root, service=service)
        self.run.assert_not_called()
        self.assertEqual(plist.read_bytes(), b"existing plist")
        self.assert_no_mutations()

    def test_loaded_or_unknown_service_state_refused_in_both_modes(self):
        for code in (0, 1, 3):
            self.run.side_effect = lambda args, code=code, **kwargs: (
                subprocess.CompletedProcess(args, code, "", "")
            )
            for service in (False, True):
                with (
                    self.subTest(code=code, service=service),
                    self.assertRaisesRegex(smoke.SmokeFailure, "service state"),
                ):
                    smoke.exercise(self.root, service=service)
        self.assert_no_mutations()

    def test_shared_parent_is_not_disposable(self):
        self.parent.chmod(0o755)
        try:
            with self.assertRaisesRegex(smoke.SmokeFailure, "private directories"):
                smoke.exercise(self.root, service=True)
        finally:
            self.parent.chmod(0o700)
        self.assert_no_mutations()

    def test_existing_test_lock_is_not_removed(self):
        lock = self.root / ".smoke-lock"
        lock.mkdir(mode=0o700)
        with self.assertRaises(FileExistsError):
            smoke.exercise(self.root, service=True)
        self.assertTrue(lock.is_dir())
        self.assertTrue(
            all(args[:2] == ["/bin/launchctl", "print"] for args in self.commands())
        )
        self.popen.assert_not_called()
        self.browser.assert_not_called()

    def test_install_failure_still_uninstalls_test_service(self):
        def fake(args, **kwargs):
            if args[1:] == INSTALL:
                self.write_claim(kwargs)
                return subprocess.CompletedProcess(
                    args, 1, "", "startup failed after plist"
                )
            return self.fake_run(args, **kwargs)

        self.run.side_effect = fake
        with (
            patch.object(
                smoke,
                "exercise_fresh",
                side_effect=lambda root, service_server: service_server.start(),
            ),
            self.assertRaisesRegex(smoke.SmokeFailure, "service install failed"),
        ):
            smoke.exercise(self.root, service=True)
        self.assertEqual(self.launcher_commands(), [INSTALL, ["service", "uninstall"]])
        self.assertFalse((self.root / ".smoke-lock").exists())

    def test_install_refused_for_another_service_never_uninstalls_it(self):
        # Another install created this folder's service after the preflight:
        # the CLI refuses the claimed install, so the smoke must not clean up.
        def fake(args, **kwargs):
            if args[1:] == INSTALL:
                return subprocess.CompletedProcess(args, 1, "", "already has one")
            return self.fake_run(args, **kwargs)

        self.run.side_effect = fake
        with (
            patch.object(
                smoke,
                "exercise_fresh",
                side_effect=lambda root, service_server: service_server.start(),
            ),
            self.assertRaisesRegex(smoke.SmokeFailure, "service install failed"),
        ):
            smoke.exercise(self.root, service=True)
        self.assertEqual(self.launcher_commands(), [INSTALL])

    def test_install_without_its_claim_stops_before_setup_and_never_uninstalls(self):
        # A broken launcher reports success without recording the claim.
        def fake(args, **kwargs):
            if args[1:] == INSTALL:
                return subprocess.CompletedProcess(args, 0, "", "")
            return self.fake_run(args, **kwargs)

        self.run.side_effect = fake
        with (
            patch.object(
                smoke,
                "exercise_fresh",
                side_effect=lambda root, service_server: service_server.start(),
            ),
            self.assertRaisesRegex(smoke.SmokeFailure, "did not record"),
        ):
            smoke.exercise(self.root, service=True)
        self.assertEqual(self.launcher_commands(), [INSTALL])

    def test_failed_install_without_claim_says_a_job_may_remain_and_how_to_remove_it(
        self,
    ):
        # The install failed and its ownership is unknown: no claim of this run.
        def fake(args, **kwargs):
            if args[1:] == INSTALL:
                return subprocess.CompletedProcess(args, 1, "", "bootstrap timed out")
            return self.fake_run(args, **kwargs)

        self.run.side_effect = fake
        said = io.StringIO()
        with (
            patch.object(
                smoke,
                "exercise_fresh",
                side_effect=lambda root, service_server: service_server.start(),
            ),
            contextlib.redirect_stderr(said),
            self.assertRaisesRegex(smoke.SmokeFailure, "service install failed"),
        ):
            smoke.exercise(self.root, service=True)
        self.assertIn("A service job may still be running", said.getvalue())
        self.assertIn("./crewhub service uninstall", said.getvalue())
        self.assertNotIn(str(self.root), said.getvalue())
        self.assertEqual(self.launcher_commands(), [INSTALL])

    def test_final_check_needs_an_explicit_not_installed_answer(self):
        def fake(args, **kwargs):
            if args[-2:] == ["service", "status"]:
                answer = "Service stopped (installed; starts at login).\n"
                return subprocess.CompletedProcess(args, 1, answer, "")
            return self.fake_run(args, **kwargs)

        self.run.side_effect = fake
        with (
            patch.object(smoke, "exercise_fresh"),
            self.assertRaisesRegex(smoke.SmokeFailure, "still installed"),
        ):
            smoke.exercise(self.root, service=True)

    def test_setup_failure_still_uninstalls_test_service(self):
        def fake(args, **kwargs):
            if args[-1] == "setup-code":
                return subprocess.CompletedProcess(args, 1, "", "failure")
            return self.fake_run(args, **kwargs)

        self.run.side_effect = fake
        with (
            patch.object(
                smoke,
                "exercise_fresh",
                side_effect=lambda root, service_server: service_server.start(),
            ),
            self.assertRaisesRegex(smoke.SmokeFailure, "setup-code failed"),
        ):
            smoke.exercise(self.root, service=True)
        self.assertEqual(
            self.launcher_commands(),
            [INSTALL, ["setup-code"], ["service", "uninstall"]],
        )

    def test_later_exception_or_keyboard_interrupt_uninstalls(self):
        for failure in (smoke.SmokeFailure("HTTP failed"), KeyboardInterrupt()):

            def failing(root, service_server, failure=failure):
                service_server.start()
                raise failure

            self.run.reset_mock()
            with (
                patch.object(smoke, "exercise_fresh", side_effect=failing),
                self.assertRaises(type(failure)),
            ):
                smoke.exercise(self.root, service=True)
            self.assertEqual(self.commands()[-1][-2:], ["service", "uninstall"])
            self.assertFalse((self.root / ".smoke-lock").exists())

    def test_failure_before_install_never_uninstalls(self):
        with (
            patch.object(smoke, "exercise_fresh", side_effect=ValueError("bad config")),
            self.assertRaises(ValueError),
        ):
            smoke.exercise(self.root, service=True)
        self.assert_no_mutations()


if __name__ == "__main__":
    unittest.main()
