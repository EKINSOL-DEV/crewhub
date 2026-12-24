"""LaunchAgent safety/lifecycle regressions; no real service manager is mutated."""

import contextlib
import fcntl
import io
import json
import os
import plistlib
import shlex
import signal
import subprocess
import sys
import tempfile
import unittest
import urllib.request
import urllib.response
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients"))
import source_runtime as runtime
import source_service as service
from source_errors import LAUNCHER_END


class OwnershipTests(unittest.TestCase):
    """Run the real command dispatch and ownership checks against in-memory state."""

    def setUp(self):
        self.root = MagicMock()
        (self.root / ".install-lock").exists.return_value = False
        self.root.__truediv__.return_value.read_text.return_value = LAUNCHER_END  # whole
        self.s = service.Service.__new__(service.Service)
        self.make = Mock(return_value=self.s)
        self.events = []
        self.lock = Mock(side_effect=self.command_lock)
        self.released = True
        self.s.claim_released = self.probe_claim
        self.s.claim = Mock()
        self.s.read_claim = Mock(return_value=None)
        self.s.publish_claim = Mock()
        self.s.log = Mock()
        self.s.log.lstat.return_value = SimpleNamespace(st_mode=0o100600, st_nlink=1)
        self.s.validate_plist = Mock(return_value=False)
        self.s.orphaned = Mock(return_value=False)
        self.s.loaded = Mock(return_value=None)
        self.s.install, self.s.start, self.s.stop = Mock(), Mock(), Mock()

    @contextlib.contextmanager
    def command_lock(self, root):
        self.events.append("command")
        try:
            yield
        finally:
            self.events.append("unlock")

    def probe_claim(self):
        self.assertEqual(self.events[-1:], ["command"])
        self.events.append("claim")
        return contextlib.nullcontext(self.released)

    def run_cli(self, action, *options, token=None):
        env = {} if token is None else {service.CLAIM_ENV: token}
        self.output = io.StringIO()
        with (
            patch.object(runtime, "os", SimpleNamespace(umask=Mock())),
            patch.object(runtime.Path, "resolve", return_value=self.root),
            patch.object(service, "os", SimpleNamespace(environ=env)),
            patch.object(service, "Service", self.make),
            patch.object(service, "command_lock", self.lock),
            patch.object(runtime, "in_use", return_value=contextlib.nullcontext()),
            contextlib.redirect_stdout(self.output),
        ):
            return runtime.main(["--root", ".", "service", action, *options])

    def test_live_lock_alone_blocks_ordinary_commands_under_the_command_lock(self):
        self.released = False
        for action in ("install", "start", "restart", "stop", "uninstall", "check-stopped"):
            self.events.clear()
            with self.subTest(action=action), self.assertRaisesRegex(runtime.Refused, "running smoke"):
                self.run_cli(action)
            self.assertEqual(self.events, ["command", "claim", "unlock"])
        self.s.stop.assert_not_called()

    def test_plain_stopped_check_permits_an_upgrade_only_after_stop(self):
        self.s.plist = Path("job.plist")
        self.s.validate_plist.return_value = True
        self.s.loaded = service.Service.loaded.__get__(self.s)
        self.s.target = "test-job"
        result = subprocess.CompletedProcess([], 0, "path = job.plist\n", "")
        self.s.call = Mock(return_value=result)
        with self.assertRaisesRegex(runtime.Refused, "stop this service"):
            self.run_cli("check-stopped")
        self.assertEqual(self.output.getvalue(), "")
        result.returncode = 5
        with self.assertRaisesRegex(runtime.Refused, "cannot determine service state"):
            self.run_cli("check-stopped")
        result.returncode = 113
        self.assertEqual(self.run_cli("check-stopped"), 0)
        self.assertEqual(self.output.getvalue(), "")
        self.s.stop.assert_not_called()

    def test_plain_stopped_check_rejects_an_invalid_plist_before_asking_launchd(self):
        self.s.validate_plist = service.Service.validate_plist.__get__(self.s)
        self.s.home = Path("home")
        self.s.plist = MagicMock()
        self.s.plist.exists.return_value = True
        self.s.plist.read_bytes.return_value = b"invalid"
        with patch.object(service, "checked"), self.assertRaisesRegex(runtime.Refused, "invalid service plist"):
            self.run_cli("check-stopped")
        self.s.loaded.assert_not_called()

    def test_only_a_successful_ownership_check_emits_the_proof(self):
        with self.assertRaises(SystemExit) as help_exit:
            self.run_cli("check-stopped", "--help")
        self.assertEqual(help_exit.exception.code, 0)
        self.assertIn("--check-ownership", self.output.getvalue())
        self.assertNotIn("crewhub-ownership-ok", self.output.getvalue())
        self.make.assert_not_called()
        self.assertEqual(self.run_cli("check-stopped"), 0)
        self.assertEqual(self.output.getvalue(), "")
        self.assertEqual(self.run_cli("check-stopped", "--check-ownership"), 0)
        self.assertEqual(self.output.getvalue(), "crewhub-ownership-ok\n")
        with self.assertRaisesRegex(runtime.Refused, "check-stopped"):
            self.run_cli("install", "--check-ownership")
        self.assertEqual(self.output.getvalue(), "")
        self.s.install.assert_not_called()
        self.s.loaded.side_effect = PermissionError("local detail")
        with self.assertRaisesRegex(runtime.Refused, "retry") as failure:
            self.run_cli("check-stopped", "--check-ownership")
        self.assertNotIn("local detail", str(failure.exception))
        self.assertEqual(self.output.getvalue(), "")

    def test_loaded_service_can_be_stopped_from_the_install_directory_without_the_venv(self):
        self.s.python = Mock()
        self.s.python.is_file.return_value = False
        self.s.loaded.return_value = "loaded"
        with self.assertRaisesRegex(runtime.Refused, "stop this service") as refused:
            self.run_cli("check-stopped", "--check-ownership")
        self.assertEqual(self.output.getvalue(), "")
        command = shlex.split(str(refused.exception).split(" by running ")[1])
        self.assertEqual(
            command,
            [
                "/usr/bin/python3", "-E", "-s", "-B", "source/clients/source_runtime.py",
                "--root", ".", "service", "stop",
            ],
        )
        self.s.stop = service.Service.stop.__get__(self.s)
        self.s.loaded.side_effect = ["loaded", None]
        self.s.target = "test-job"
        self.s.require_success = Mock()
        self.s.clear_orphan_record = Mock()
        self.assertEqual(self.run_cli(*command[8:]), 0)
        self.make.assert_called_with(self.root, config_required=False)
        self.s.require_success.assert_called_once_with("bootout", "test-job")

    def test_preflight_refuses_live_or_foreign_claim_and_hard_link_before_launchctl(self):
        self.released = False
        with self.assertRaisesRegex(runtime.Refused, "running smoke"):
            self.run_cli("check-stopped", "--check-ownership")
        self.make.assert_called_with(self.root, config_required=False)
        self.lock.assert_called_with(self.root)
        self.assertEqual(self.output.getvalue(), "")
        self.released = True
        self.s.read_claim.return_value = b"a" * 32
        with self.assertRaisesRegex(runtime.Refused, "not created by this smoke"):
            self.run_cli("check-stopped", "--check-ownership", token="b" * 32)
        self.s.read_claim.return_value = None
        self.s.log.lstat.return_value.st_nlink = 2
        with self.assertRaisesRegex(runtime.Refused, "hard links") as linked:
            self.run_cli("check-stopped", "--check-ownership")
        self.assertNotIn(str(self.s.log), str(linked.exception))
        self.assertEqual(self.output.getvalue(), "")
        self.s.loaded.assert_not_called()
        self.s.claim.unlink.assert_not_called()

    def test_preflight_leaves_a_stale_claim_for_the_next_lifecycle_command(self):
        self.s.read_claim.return_value = b"old"
        self.assertEqual(self.run_cli("check-stopped", "--check-ownership"), 0)
        self.s.claim.unlink.assert_not_called()
        self.assertEqual(self.run_cli("stop"), 0)
        self.s.claim.unlink.assert_called_once_with()
        self.s.stop.assert_called_once_with()

    def test_smoke_install_requires_both_the_claim_environment_and_the_held_lock(self):
        mine = "a" * 32
        for token in (None, "", "bad", "g" * 32):
            with self.assertRaisesRegex(runtime.Refused, service.CLAIM_ENV):
                self.run_cli("install", "--require-claim", token=token)
        self.lock.assert_not_called()
        with self.assertRaisesRegex(runtime.Refused, "live smoke"):
            self.run_cli("install", "--require-claim", token=mine)
        self.assertEqual(self.events, ["command", "claim", "unlock"])
        self.s.publish_claim.assert_not_called()
        self.s.install.assert_not_called()
        self.released = False
        self.assertEqual(self.run_cli("install", "--require-claim", token=mine), 0)
        self.s.publish_claim.assert_called_once_with(mine)
        self.s.install.assert_called_once_with(exclusive=True)

    def test_a_missing_command_lock_must_be_created_and_locked_or_preflight_fails(self):
        info = SimpleNamespace(st_mode=0o100600, st_uid=os.getuid(), st_nlink=1)
        with (
            patch.object(service, "checked"),
            patch.object(service.os, "open", return_value=7) as opened,
            patch.object(service.os, "fstat", return_value=info),
            patch.object(service.os, "close") as closed,
            patch.object(service.fcntl, "flock") as flock,
        ):
            with service.command_lock(self.root):
                self.assertEqual(
                    opened.call_args.args[1], os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                )
                flock.assert_called_once_with(7, fcntl.LOCK_EX | fcntl.LOCK_NB)
                closed.assert_not_called()
            closed.assert_called_once_with(7)
            flock.side_effect = BlockingIOError
            with (
                self.assertRaisesRegex(runtime.Refused, "another service command"),
                service.command_lock(self.root),
            ):
                self.fail("continued without the command lock")
            info.st_nlink = 2
            self.s.claim_lock = self.root / ".service-claim.lock"
            for lock in (service.command_lock(self.root), service.Service.claim_released(self.s)):
                with self.assertRaisesRegex(runtime.Refused, "links"), lock:
                    self.fail("accepted a hard-linked lock")
            opened.side_effect = FileNotFoundError("local detail")
            with (
                self.assertRaisesRegex(runtime.Refused, "lock permissions") as failure,
                service.command_lock(self.root),
            ):
                self.fail("continued without creating the command lock")
            self.assertNotIn("local detail", str(failure.exception))
            with service.Service.claim_released(self.s) as released:
                self.assertTrue(released)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        # check.sh sets TMPDIR inside the checkout. The real macOS socket path
        # must still fit in 104 bytes when the checkout has a long name.
        self.temp = tempfile.TemporaryDirectory(prefix="ch-svc-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.root = self.home / "install"
        self.root.mkdir(mode=0o700)
        for path, data in {
            ".crewhub-source-install": "",
            "config.json": json.dumps({"owner": "test-owner", "port": 18765}),
            "source/services/api/.venv/bin/python": "",
            "source/apps/web/dist/index.html": "<html>",
        }.items():
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(data)
            file.chmod(0o600)
        for p in (
            patch.object(service.sys, "platform", "darwin"),
            patch.object(service.Path, "home", return_value=self.home),
            patch.object(service, "login_uid", return_value=os.getuid()),
            patch.object(service.socket, "socket"),
            patch.object(
                service, "migrate_first", side_effect=lambda env, damaged: self.migrated(damaged)
            ),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.migrated = lambda damaged: self.calls.append(("migrate", damaged))
        self.s = service.Service(self.root)
        self.active = False
        self.calls = []
        self.launch = patch.object(service.Service, "call", side_effect=self.call)
        self.launch.start()
        self.addCleanup(self.launch.stop)
        self.health = patch.object(service.Service, "healthy", return_value=True)
        self.health.start()
        self.addCleanup(self.health.stop)
        p = patch.object(service, "process_running", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def call(self, *args):
        self.calls.append(args)
        code, out = 0, ""
        if args == ("print", self.s.target):
            if self.active:
                out = f"path = {self.s.plist}\nstate = running\npid = 123\n"
            else:
                code = 113
        elif args[0] == "bootstrap":
            self.active = True
        elif args[0] == "bootout":
            self.active = False
        return subprocess.CompletedProcess(args, code, out, "")

    def test_the_database_is_migrated_before_launchd_starts_the_server(self):
        """CL-926: a large database takes longer than the 60 seconds a loaded service has."""
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
            self.s.migrate_damaged = True
            self.s.stop()
            self.s.start()
        steps = [c for c in self.calls if c[0] in ("migrate", "bootstrap", "bootout")]
        self.assertEqual(
            [s if s[0] == "migrate" else s[0] for s in steps],
            [("migrate", False), "bootstrap", "bootout", ("migrate", True), "bootstrap"],
        )

        def refuses(_damaged):
            raise service.Refused("the reason is above")

        self.s.stop()
        self.s.plist.unlink()
        self.migrated = refuses
        with self.assertRaises(service.Refused):
            self.s.install()
        self.assertFalse(self.s.plist.exists())

    def test_install_stop_restart_and_remove_keep_data(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
            config = (self.root / "config.json").read_bytes()
            plist = plistlib.loads(self.s.plist.read_bytes())
            self.assertTrue(plist["RunAtLoad"])
            self.assertTrue(plist["KeepAlive"])
            self.assertEqual(plist["ProgramArguments"][-1], "serve")
            self.assertEqual(self.s.log.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.s.plist.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.s.status(), 0)
            self.s.stop()
            self.assertEqual(self.s.status(), 1)
            self.s.start()
            service.main(self.root, ["uninstall"])
        self.assertFalse(self.active)
        self.assertFalse(self.s.plist.exists())
        self.assertEqual((self.root / "config.json").read_bytes(), config)
        self.assertTrue(self.s.python.is_file())

    def test_stop_waits_for_process_exit_after_launchd_unloads(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
        path = self.root / "run/api"
        path.parent.mkdir()
        path.touch()
        with (
            patch.object(
                service, "process_running", side_effect=[True, False]
            ) as alive,
            patch.object(service.time, "sleep") as wait,
        ):
            self.s.stop()
        wait.assert_called_once()
        self.assertEqual(alive.call_args.args, (123,))
        self.assertTrue(path.exists())  # never delete a file to fake process exit

    def test_repeated_install_is_idempotent_and_does_not_restart(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
            before = self.s.plist.read_bytes()
            self.s.install()
        self.assertEqual(before, self.s.plist.read_bytes())
        self.assertEqual(sum(c[0] == "bootstrap" for c in self.calls), 1)

    def test_refuses_planted_symlinks_without_touching_target(self):
        target = self.home / "unrelated"
        target.write_text("keep")
        self.s.logs.mkdir()
        self.s.log.symlink_to(target)
        with self.assertRaisesRegex(runtime.Refused, "unsafe service path"):
            self.s.install()
        self.assertEqual(target.read_text(), "keep")
        self.assertFalse(any(c[0] == "bootstrap" for c in self.calls))

    def test_refuses_launchagents_symlink_and_foreign_plist(self):
        library = self.home / "Library"
        library.mkdir()
        self.s.plist.parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(runtime.Refused):
            self.s.install()
        self.s.plist.parent.unlink()
        self.s.plist.parent.mkdir()
        self.s.plist.write_bytes(plistlib.dumps({"Label": self.s.label}))
        before = self.s.plist.read_bytes()
        with self.assertRaisesRegex(runtime.Refused, "another installation"):
            self.s.install()
        self.assertEqual(self.s.plist.read_bytes(), before)

    def test_foreign_loaded_agent_cannot_be_stopped(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
        self.calls.clear()
        result = subprocess.CompletedProcess(
            [], 0, "path = /another/agent.plist\npid = 123", ""
        )
        with (
            patch.object(self.s, "call", return_value=result) as call,
            self.assertRaisesRegex(runtime.Refused, "another plist"),
        ):
            self.s.stop()
        self.assertTrue(all(c.args[0] == "print" for c in call.call_args_list))

    def test_unknown_manager_state_is_not_treated_as_stopped(self):
        with (
            patch.object(
                self.s, "call", return_value=subprocess.CompletedProcess([], 5, "", "")
            ),
            self.assertRaisesRegex(runtime.Refused, "cannot determine"),
        ):
            self.s.check_stopped()

    def test_failed_first_start_removes_autostart_plist(self):
        with (
            patch.object(
                self.s, "wait_ready", side_effect=runtime.Refused("not ready")
            ),
            self.assertRaisesRegex(runtime.Refused, "not ready"),
        ):
            self.s.install()
        self.assertFalse(self.active)
        self.assertFalse(self.s.plist.exists())

    def test_missing_config_allows_state_check_but_loaded_service_is_refused(self):
        config = self.root / "config.json"
        config.unlink()
        self.assertEqual(
            runtime.main(["--root", str(self.root), "service", "check-stopped"]), 0
        )
        config.write_text(json.dumps({"owner": "test-owner", "port": 18765}))
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
        config.unlink()
        with self.assertRaisesRegex(runtime.Refused, "stop this service"):
            runtime.main(["--root", str(self.root), "service", "check-stopped"])
        self.assertTrue(self.active)

    def test_launcher_refusal_has_no_traceback(self):
        # Execute source_runtime as __main__, unlike imported-module unit tests.
        # A planted marker guarantees refusal before any real launchctl call.
        marker = self.root / ".crewhub-source-install"
        marker.unlink()
        marker.symlink_to(self.root / "config.json")
        launcher = self.root / "crewhub"
        launcher.write_text(
            "#!/bin/sh\nexec "
            + shlex.quote(sys.executable)
            + " "
            + shlex.quote(runtime.__file__)
            + " --root "
            + shlex.quote(str(self.root))
            + ' "$@"\n'
        )
        launcher.chmod(0o700)
        result = subprocess.run(
            [str(launcher), "service", "check-stopped"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("crewhub:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_failed_rollback_still_removes_new_autostart(self):
        with (
            patch.object(
                self.s, "start", side_effect=runtime.Refused("startup failed")
            ),
            patch.object(self.s, "stop", side_effect=runtime.Refused("bootout failed")),
            contextlib.redirect_stderr(io.StringIO()) as errors,
            self.assertRaisesRegex(runtime.Refused, "startup failed"),
        ):
            self.s.install()
        self.assertFalse(self.s.plist.exists())
        self.assertIn("bootout failed", errors.getvalue())

    def test_job_left_loaded_by_failed_rollback_stays_manageable(self):
        fake = self.call

        def bootout_fails(*args):
            if args[0] == "bootout":
                self.calls.append(args)
                return subprocess.CompletedProcess(args, 5, "", "boot-out failed")
            return fake(*args)

        with (
            patch.object(self.s, "call", side_effect=bootout_fails),
            patch.object(
                self.s, "wait_ready", side_effect=runtime.Refused("not ready")
            ),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(runtime.Refused, "not ready"),
        ):
            self.s.install()
        self.assertTrue(self.active)
        self.assertFalse(self.s.plist.exists())  # no autostart at the next login
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.s.status(), 1)
        self.assertIn("autostart plist was removed", output.getvalue())
        with self.assertRaisesRegex(runtime.Refused, "uninstall first"):
            self.s.start()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(service.main(self.root, ["uninstall"]), 0)
            self.assertFalse(self.active)
            self.assertEqual(self.s.status(), 1)
        self.assertIn("not installed", output.getvalue())
        self.assertFalse(self.s.orphan.exists())

    def run_cli(self, action, token=None):
        with (
            patch.dict(os.environ, {service.CLAIM_ENV: token or ""}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return service.main(self.root, [action])

    def hold_claim_lock(self):
        # What a running smoke check does: flock(2) held for its whole run.
        # LOCK_NB: a holder left open by a failed step fails the test, never hangs it.
        fd = os.open(self.s.claim_lock, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def test_smoke_claim_is_exclusive_and_shared_with_ordinary_commands(self):
        mine, other = "a" * 32, "b" * 32
        holder = self.hold_claim_lock()
        self.run_cli("install", mine)
        self.assertTrue(self.active)
        # A running smoke check's service: no other caller may act on it.
        with self.assertRaisesRegex(runtime.Refused, "running smoke check owns"):
            self.run_cli("stop")
        with self.assertRaisesRegex(runtime.Refused, "not created by this smoke"):
            self.run_cli("uninstall", other)
        self.assertTrue(self.active)
        # Its owner exited without clean-up: an ordinary command clears the claim.
        os.close(holder)
        self.run_cli("uninstall")
        self.assertFalse(self.active)
        self.assertFalse(self.s.claim.exists())
        # A claimed install never adopts or replaces a service that exists.
        self.run_cli("install")
        before = self.s.plist.read_bytes()
        with self.assertRaisesRegex(runtime.Refused, "only creates a new service"):
            self.run_cli("install", mine)
        self.assertEqual(self.s.plist.read_bytes(), before)
        self.assertFalse(self.s.claim.exists())
        with self.assertRaisesRegex(runtime.Refused, "not created by this smoke"):
            self.run_cli("uninstall", mine)
        self.assertTrue(self.active)

    def test_stale_empty_or_malformed_claim_never_blocks_an_ordinary_install(self):
        self.s.claim_lock.touch(mode=0o600)
        for content in (b"", b"half-writ", b"\xff\xfe not UTF-8", b"c" * 32 + b"\n"):
            with self.subTest(content=content):
                self.s.claim.write_bytes(content)
                self.s.claim.chmod(0o600)
                holder = self.hold_claim_lock()
                try:
                    with self.assertRaisesRegex(runtime.Refused, "running smoke check"):
                        self.run_cli("install")
                finally:
                    os.close(holder)
                self.run_cli("install")
                self.assertTrue(self.active)
                self.assertFalse(self.s.claim.exists())
                self.run_cli("uninstall")

    def test_exclusive_install_never_adopts_or_stops_what_appears_later(self):
        mkstemp = service.tempfile.mkstemp
        foreign = plistlib.dumps(
            {
                "Label": self.s.label,
                "CrewHubSourceRoot": str(self.root),
                "ProgramArguments": self.s.argv,
                "Note": "written by another command",
            }
        )

        def plist_appears(*args, **kwargs):
            self.s.plist.write_bytes(foreign)
            return mkstemp(*args, **kwargs)

        with (
            patch.object(service.tempfile, "mkstemp", side_effect=plist_appears),
            self.assertRaises(FileExistsError),
        ):
            self.s.install(exclusive=True)
        self.assertEqual(self.s.plist.read_bytes(), foreign)
        self.s.plist.unlink()
        # A job with this label is loaded by somebody else after our publish.
        fake = self.call

        def job_appears(*args):
            if args[0] == "print" and self.s.plist.exists():
                self.active = True
            return fake(*args)

        with (
            patch.object(self.s, "call", side_effect=job_appears),
            self.assertRaisesRegex(runtime.Refused, "a job appeared"),
        ):
            self.s.install(exclusive=True)
        self.assertTrue(self.active)  # not stopped
        self.assertTrue(self.s.plist.exists())  # never removed under a running job
        self.assertFalse(any(c[0] in ("bootout", "bootstrap") for c in self.calls))

    def test_exclusive_rollback_never_stops_a_job_its_failed_bootstrap_found(self):
        # Another actor loads the label just before our bootstrap, which fails.
        fake = self.call

        def bootstrap_loses(*args):
            if args[0] == "bootstrap":
                self.calls.append(args)
                self.active = True
                return subprocess.CompletedProcess(args, 5, "", "already loaded")
            return fake(*args)

        with (
            patch.object(self.s, "call", side_effect=bootstrap_loses),
            self.assertRaisesRegex(runtime.Refused, "bootstrap failed"),
        ):
            self.s.install(exclusive=True)
        self.assertTrue(self.active)
        self.assertFalse(any(c[0] == "bootout" for c in self.calls))
        self.assertTrue(self.s.plist.exists())  # the running job keeps its plist

    def test_claimed_install_whose_bootstrap_lost_leaves_no_claim_to_uninstall_with(
        self,
    ):
        # A job appears from elsewhere just before the claimed bootstrap.
        mine = "d" * 32
        fake = self.call

        def bootstrap_loses(*args):
            if args[0] == "bootstrap":
                self.calls.append(args)
                self.active = True
                return subprocess.CompletedProcess(args, 5, "", "already loaded")
            return fake(*args)

        holder = self.hold_claim_lock()
        try:
            with (
                patch.object(service.Service, "call", side_effect=bootstrap_loses),
                self.assertRaisesRegex(runtime.Refused, "bootstrap failed"),
            ):
                self.run_cli("install", mine)
            self.assertFalse(self.s.claim.exists())
            # The smoke's cleanup cannot reach the competing job.
            with self.assertRaisesRegex(runtime.Refused, "not created by this smoke"):
                self.run_cli("uninstall", mine)
        finally:
            os.close(holder)
        self.assertTrue(self.active)
        self.assertFalse(any(c[0] == "bootout" for c in self.calls))

    def test_claimed_install_keeps_its_claim_when_launchd_loaded_its_job_but_bootstrap_timed_out(
        self,
    ):
        mine = "e" * 32
        fake = self.call
        loaded_env = {}

        def bootstrap_times_out(*args):
            if args[0] == "bootstrap":
                self.calls.append(args)
                # launchd loads the plist this install published, then the call times out.
                loaded_env.update(
                    plistlib.loads(self.s.plist.read_bytes())["EnvironmentVariables"]
                )
                self.active = True
                raise subprocess.TimeoutExpired(args, 30)
            result = fake(*args)
            if args[0] == "print" and self.active:
                shown = "".join(f"\t\t{k} => {v}\n" for k, v in loaded_env.items())
                result.stdout += "\tenvironment = {\n" + shown + "\t}\n"
            return result

        holder = self.hold_claim_lock()
        try:
            with (
                patch.object(service.Service, "call", side_effect=bootstrap_times_out),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                self.run_cli("install", mine)
            # Ours: the rollback stopped it, and the claim stays for the smoke's cleanup.
            self.assertTrue(self.s.claim.exists())
            self.assertIn(service.INSTANCE_ENV, loaded_env)
            self.assertTrue(any(c[0] == "bootout" for c in self.calls))
            self.assertFalse(self.active)
            self.assertEqual(self.run_cli("uninstall", mine), 0)
        finally:
            os.close(holder)
        self.assertFalse(self.s.claim.exists())

    def test_job_stays_manageable_when_its_orphan_record_cannot_be_written(self):
        fake = self.call

        def bootout_fails(*args):
            if args[0] == "bootout":
                return subprocess.CompletedProcess(args, 5, "", "boot-out failed")
            return fake(*args)

        with (
            patch.object(self.s, "call", side_effect=bootout_fails),
            patch.object(
                self.s, "wait_ready", side_effect=runtime.Refused("not ready")
            ),
            patch.object(self.s, "keep_orphan_record", return_value=False),
            contextlib.redirect_stderr(io.StringIO()) as errors,
            self.assertRaisesRegex(runtime.Refused, "not ready"),
        ):
            self.s.install()
        self.assertIn("kept the service plist", errors.getvalue())
        self.assertTrue(self.s.plist.exists())
        self.assertEqual(self.run_cli("uninstall"), 0)
        self.assertFalse(self.active)
        self.assertFalse(self.s.plist.exists())

    def test_keyboard_interrupt_rolls_back_first_install(self):
        with (
            patch.object(self.s, "start", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.s.install()
        self.assertFalse(self.s.plist.exists())

    def test_termination_signal_rolls_back_and_restores_handler(self):
        previous = signal.getsignal(signal.SIGTERM)

        def terminate():
            os.kill(os.getpid(), signal.SIGTERM)

        with (
            patch.object(self.s, "start", side_effect=terminate),
            self.assertRaisesRegex(runtime.Refused, "interrupted.*SIGTERM"),
        ):
            self.s.install()
        self.assertFalse(self.s.plist.exists())
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_failed_reinstall_keeps_existing_plist(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
        self.s.stop()
        before = self.s.plist.read_bytes()
        with (
            patch.object(self.s, "start", side_effect=runtime.Refused("not ready")),
            self.assertRaises(runtime.Refused),
        ):
            self.s.install()
        self.assertEqual(self.s.plist.read_bytes(), before)

    def test_rollback_does_not_remove_replaced_foreign_plist(self):
        def replaced():
            self.s.plist.write_bytes(plistlib.dumps({"Label": "foreign"}))
            raise runtime.Refused("startup failed")

        with (
            patch.object(self.s, "start", side_effect=replaced),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(runtime.Refused, "another installation"),
        ):
            self.s.install()
        self.assertEqual(
            plistlib.loads(self.s.plist.read_bytes()), {"Label": "foreign"}
        )

    def test_existing_log_permissions_are_tightened(self):
        self.s.logs.mkdir(mode=0o755)
        self.s.logs.chmod(0o755)
        self.s.log.write_text("retained")
        self.s.log.chmod(0o644)
        self.s.prepare_logs()
        self.assertEqual(self.s.logs.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.s.log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.s.log.read_text(), "retained")

    def test_hard_linked_log_is_refused_before_launchctl_or_mode_changes(self):
        other = self.home / "other-file"
        other.write_text("keep")
        other.chmod(0o644)
        self.s.logs.mkdir()
        self.s.logs.chmod(0o755)
        os.link(other, self.s.log)
        with self.assertRaisesRegex(runtime.Refused, "hard links"):
            self.run_cli("install")
        self.assertEqual(self.calls, [])
        self.s.log.unlink()
        self.run_cli("install")
        # A running service is not stopped by a restart that would refuse.
        self.s.log.unlink()
        os.link(other, self.s.log)
        self.s.logs.chmod(0o755)
        self.calls.clear()
        for action in ("restart", "start"):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(runtime.Refused, "hard links"),
            ):
                self.run_cli(action)
        self.assertEqual(self.calls, [])
        self.assertTrue(self.active)
        self.assertEqual(self.s.logs.stat().st_mode & 0o777, 0o755)
        self.assertEqual(other.stat().st_mode & 0o777, 0o644)
        self.assertEqual(other.read_text(), "keep")

    def test_loaded_install_and_start_tighten_existing_logs_without_restart(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
            for command in (self.s.install, self.s.start):
                with self.subTest(command=command.__name__):
                    self.s.logs.chmod(0o755)
                    self.s.log.chmod(0o644)
                    command()
                    self.assertTrue(self.active)
                    self.assertEqual(self.s.logs.stat().st_mode & 0o777, 0o700)
                    self.assertEqual(self.s.log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sum(call[0] == "bootstrap" for call in self.calls), 1)

    def test_health_never_follows_redirects(self):
        self.health.stop()
        requests = []

        class RedirectServer(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
            def http_open(self, request):
                requests.append(request.full_url)
                headers = Message()
                if request.full_url.startswith("http://127.0.0.1:"):
                    headers["Location"] = "https://outside.example/health"
                    data, code = b"", redirect_code
                else:
                    data, code = b'{"ok": true}', 200
                reply = urllib.response.addinfourl(
                    io.BytesIO(data), headers, request.full_url, code
                )
                reply.msg = "Test response"
                return reply

            https_open = http_open

        build = urllib.request.build_opener
        for redirect_code in (301, 302, 303, 307, 308):
            requests.clear()
            with (
                self.subTest(code=redirect_code),
                patch.object(
                    service.urllib.request,
                    "build_opener",
                    side_effect=lambda *handlers: build(*handlers, RedirectServer()),
                ),
            ):
                self.assertFalse(self.s.healthy())
                self.assertEqual(requests, ["http://127.0.0.1:18765/api/health"])

    def test_spaced_home_and_install_paths_remain_single_arguments(self):
        home = self.home / "spaced home"
        home.mkdir()
        root = self.root.with_name("spaced install")
        self.root.rename(root)
        with patch.object(service.Path, "home", return_value=home):
            self.s = service.Service(root)
            with contextlib.redirect_stdout(io.StringIO()):
                self.s.install()
        plist = plistlib.loads(self.s.plist.read_bytes())
        self.assertEqual(plist["WorkingDirectory"], str(root))
        self.assertEqual(plist["EnvironmentVariables"]["HOME"], str(home))
        self.assertEqual(plist["ProgramArguments"][3], str(root))
        self.assertIn(("bootstrap", self.s.domain, str(self.s.plist)), self.calls)

    def test_loaded_service_and_concurrent_build_refused(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
        with self.assertRaisesRegex(runtime.Refused, "stop this service"):
            self.s.check_stopped()
        (self.root / ".install-lock").mkdir()
        with self.assertRaisesRegex(runtime.Refused, "being rebuilt"):
            runtime.main(["--root", str(self.root), "service", "restart"])

    def test_start_by_hand_ends_the_wait_of_a_server_that_kept_stopping(self):
        """CL-920"""
        note = self.root / service.QUICK_STARTS
        note.parent.mkdir(exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.s.install()
            note.write_text("7")
            self.s.start()  # it is loaded: the process that waits sees that the note is gone
        self.assertFalse(note.exists())

    def test_no_installer_begins_while_the_service_starts_but_stopping_never_waits(self):
        """CL-926. The installer itself asks for `check-stopped` while it holds the lock."""
        installer = os.open(self.root, os.O_RDONLY)
        self.addCleanup(os.close, installer)

        def starting(_service):
            with self.assertRaises(BlockingIOError):
                fcntl.flock(installer, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def cli(action):
            return runtime.main(["--root", str(self.root), "service", action])

        with patch.object(service.Service, "start", starting):
            self.assertEqual(cli("start"), 0)
            fcntl.flock(installer, fcntl.LOCK_EX | fcntl.LOCK_NB)  # it let go
            with self.assertRaisesRegex(runtime.Refused, "being rebuilt"):
                cli("start")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli("check-stopped"), 0)
            self.assertEqual(cli("stop"), 0)

    def test_command_lock_of_a_dead_command_never_blocks_the_next(self):
        path = self.root / ".service-command.lock"
        holder = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(holder, fcntl.LOCK_EX)  # a command that is still running
        with self.assertRaisesRegex(runtime.Refused, "another service command"):
            self.run_cli("install")
        self.assertEqual(self.calls, [])
        os.close(holder)  # it died: the kernel releases its lock, the file stays
        self.assertTrue(path.exists())
        self.run_cli("install")
        self.assertTrue(self.active)

    def test_background_serve_never_issues_or_prints_setup_code(self):
        with (
            patch.object(runtime.subprocess, "run") as token,
            patch.object(runtime.os, "execve") as execute,
            patch.object(runtime, "ran_before", return_value=0),  # CL-962: a program of its own
            patch.object(runtime.socket, "socket"),
            patch.object(runtime, "OWN", self.root / "source"),  # not this repository
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            runtime.main(["--root", str(self.root), "serve"])
        token.assert_not_called()
        self.assertEqual(execute.call_args.args[1][-1], "crewhub_loops.serve")
        self.assertEqual(output.getvalue(), "")

    def test_install_never_issues_code_to_redirected_stdout(self):
        with (
            patch.object(service.sys.stdout, "isatty", return_value=False),
            patch.object(service.subprocess, "run") as token,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            service.main(self.root, ["install"])
        token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
