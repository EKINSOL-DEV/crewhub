"""Source installer regressions, without network, dependency installs or a live API.

Run with: python3 -m unittest discover -s scripts -p test_source_install.py
"""

import contextlib
import errno
import fcntl
import hashlib
import importlib.abc
import importlib.util
import io
import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "clients"))
SPEC = importlib.util.spec_from_file_location(
    "source_runtime", REPO / "clients/source_runtime.py"
)
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)

import source_errors  # noqa: E402 - beside the runtime
import source_files  # noqa: E402 - beside the runtime
from source_errors import LAUNCHER_END, half_updated, refuse_half_update, service_plist  # noqa: E402 - beside the runtime


class ReplacedProcess(Exception):
    """Stop a test where the launcher would replace itself with the server."""


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        # The real AF_UNIX path limit applies even when the checkout has a long name.
        self.temp = tempfile.TemporaryDirectory(prefix="ch-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.migrate_first = runtime.migrate_first
        step = patch.object(runtime, "migrate_first")  # CL-926: a program of its own
        step.start()
        self.addCleanup(step.stop)
        self.ran_before = runtime.ran_before
        question = patch.object(runtime, "ran_before", return_value=0)  # CL-962: another one
        question.start()
        self.addCleanup(question.stop)
        own = patch.object(runtime, "OWN", self.root / "source")  # not this repository
        own.start()
        self.addCleanup(own.stop)
        self.call("init", "--owner", "test-owner", "--port", "18765")

    def call(self, *args):
        return runtime.main(["--root", str(self.root), *args])

    def built_web(self):
        index = self.root / "source/apps/web/dist/index.html"
        index.parent.mkdir(parents=True)
        index.write_text("<!doctype html>", encoding="utf-8")

    def test_environment_cannot_select_another_install(self):
        inherited = {
            "HOME": str(self.root),
            "PATH": "/usr/bin:/bin",
            "TERM": "xterm",
            "CHL_DB_PATH": "/another/database",
            "CHL_OWNER_USER_ID": "different-owner",
            "chl_db_path": "/another/lowercase-database",
            "CHL_SERVICE_PROFILE": "1",
            "CHL_HOST": "0.0.0.0",
            "CHL_COOKIE_SECURE": "true",
            "CHL_ALLOWED_ORIGINS": "https://elsewhere.test",
        }
        with patch.dict(os.environ, inherited, clear=True):
            env = runtime.environment(self.root, "test-owner", 18765)
        self.assertNotIn("CHL_DB_PATH", env)
        self.assertEqual(env["CHL_OWNER_USER_ID"], "test-owner")
        self.assertNotIn("chl_db_path", env)
        self.assertNotIn("CHL_SERVICE_PROFILE", env)
        self.assertEqual(env["CHL_STATE_DIR"], str(self.root / "data/state"))
        self.assertEqual(env["CHL_HOST"], "127.0.0.1")
        self.assertEqual(env["CHL_ALLOWED_ORIGINS"], "http://127.0.0.1:18765")
        self.assertEqual(env["CHL_PUBLIC_URL"], env["CHL_ALLOWED_ORIGINS"])
        self.assertEqual(env["CHL_COOKIE_SECURE"], "false")
        self.assertEqual(env["TERM"], "xterm")

    def test_a_version_keeps_its_own_folder_when_the_link_moves(self):
        """CL-919, CL-926: `source` is a link; our plugins never come from another version."""
        for name in ("a", "b"):
            clients = self.root / "versions" / name / "clients"
            clients.mkdir(parents=True)
            shutil.copy(REPO / "clients/source_runtime.py", clients)
            python = clients.parent / "services/api/.venv/bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
        (self.root / "source").symlink_to("versions/a")
        spec = importlib.util.spec_from_file_location(
            "linked_runtime", self.root / "source/clients/source_runtime.py"
        )
        linked = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(linked)
        (self.root / "source").unlink()
        (self.root / "source").symlink_to("versions/b")
        env, own = linked.environment(self.root, "test-owner", 18765), self.root / "versions/a"
        self.assertEqual(env["CHL_PLUGINS_DIR"], str(own / "plugins"))
        self.assertEqual(env["CHL_WEB_DIR"], str(own / "apps/web/dist"))
        self.assertEqual(linked.program_python(), str(own / "services/api/.venv/bin/python"))

    def test_macos_images_use_memory_watchdog(self):
        for platform_name, expected in (("darwin", "true"), ("linux", "false")):
            with (
                self.subTest(platform=platform_name),
                patch.object(runtime.sys, "platform", platform_name),
            ):
                self.assertEqual(
                    runtime.environment(self.root, "test-owner", 18765)[
                        "CHL_DECODE_WATCHDOG"
                    ],
                    expected,
                )

    def test_init_keeps_saved_choices_and_private_permissions(self):
        original = (self.root / "config.json").read_bytes()
        self.call("init", "--owner", "other-owner", "--port", "18766")
        self.assertEqual((self.root / "config.json").read_bytes(), original)
        self.assertEqual((self.root / "config.json").stat().st_mode & 0o777, 0o600)

    def test_invalid_saved_config_is_not_reported_as_installed_or_overwritten(self):
        for content in (
            "not json",
            '{"owner":"test-owner","port":true}',
            '{"owner":"postman","port":8091}',
        ):
            with self.subTest(content=content):
                (self.root / "config.json").write_text(content)
                with self.assertRaisesRegex(
                    runtime.Refused, "repair.*reinstalling preserves"
                ):
                    self.call("init", "--owner", "other-owner", "--port", "18766")
                self.assertEqual((self.root / "config.json").read_text(), content)

    def test_a_config_that_was_cut_off_is_written_again_but_never_beside_a_database(self):
        """CL-926. Older installers wrote it in place, so a full disk or a power cut left a part."""
        path = self.root / "config.json"
        whole = '{"owner": "anna", "port": 18765}\n'
        for end in [0, 1, 9, 10, 13, 15, 16, 25, 27, 31]:  # up to all but the closing bracket
            with self.subTest(cut=whole[:end]), contextlib.redirect_stdout(io.StringIO()) as said:
                path.write_text(whole[:end])
                self.call("init", "--owner", "admin", "--port", "18766")
                owner = "anna" if end > 15 else "admin"
                self.assertEqual(runtime.read_config(path), (owner, 18766))
                self.assertIn(f"owner {owner}", said.getvalue())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        (self.root / "data/state").mkdir(parents=True)
        (self.root / "data/state/crewhub.db").touch()
        path.write_text("")
        with self.assertRaisesRegex(runtime.Refused, "repair"):
            self.call("init", "--owner", "admin", "--port", "18766")
        self.assertEqual(path.read_text(), "")

    def test_a_config_is_there_whole_or_not_at_all(self):
        path = self.root / "config.json"
        before = path.read_text()
        with (
            patch.object(source_files, "to_disk", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            source_files.write_whole(path, "new")
        self.assertEqual(path.read_text(), before)
        source_files.write_whole(path, "new")  # what the failed one left is no obstacle
        self.assertEqual(path.read_text(), "new")

    def test_reserved_owner_and_invalid_port_refused_before_saving(self):
        for owner, port in (
            ("postman", 8091),
            ("A", 8091),
            ("test-owner", 80),
            ("test-owner", 65536),
        ):
            with (
                self.subTest(owner=owner, port=port),
                self.assertRaises(runtime.Refused),
            ):
                runtime.valid_config(owner, port)

    def test_port_conflict_does_not_rotate_setup_code(self):
        self.built_web()
        with patch.object(runtime.socket, "socket") as occupied:
            occupied.return_value.__enter__.return_value.bind.side_effect = OSError(
                errno.EADDRINUSE, "address in use"
            )
            with (
                patch.object(runtime.subprocess, "run") as run,
                self.assertRaisesRegex(runtime.Refused, "already in use"),
            ):
                self.call("start")
            run.assert_not_called()

    def test_listener_permission_error_is_not_reported_as_port_conflict(self):
        self.built_web()
        with patch.object(runtime.socket, "socket") as listener:
            listener.return_value.__enter__.return_value.bind.side_effect = OSError(
                errno.EPERM, "operation not permitted"
            )
            with (
                patch.object(runtime.subprocess, "run") as run,
                self.assertRaisesRegex(
                    runtime.Refused, "cannot listen.*operation not permitted"
                ),
            ):
                self.call("start")
            run.assert_not_called()

    def real_listener(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.settimeout(2)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
        except PermissionError:
            self.skipTest("this executor prohibits loopback listeners")
        port = listener.getsockname()[1]
        (self.root / "config.json").write_text(
            json.dumps({"owner": "test-owner", "port": port})
        )
        return listener, port

    def test_real_active_listener_still_prevents_setup_code_rotation(self):
        self.built_web()
        self.real_listener()
        with (
            patch.object(runtime.subprocess, "run") as run,
            self.assertRaisesRegex(runtime.Refused, "already in use"),
        ):
            self.call("start")
        run.assert_not_called()

    def test_immediate_restart_accepts_time_wait_connections(self):
        self.built_web()
        listener, port = self.real_listener()
        with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
            connection, _ = listener.accept()
            with connection:
                # The server closes first, leaving its accepted connection in TIME_WAIT.
                connection.shutdown(socket.SHUT_WR)
                self.assertEqual(client.recv(1), b"")
                client.shutdown(socket.SHUT_WR)
                self.assertEqual(connection.recv(1), b"")
        listener.close()
        done = subprocess.CompletedProcess([], 3, "", "")
        with (
            patch.object(runtime.subprocess, "run", return_value=done),
            patch.object(runtime.os, "execve", side_effect=ReplacedProcess),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(ReplacedProcess),
        ):
            self.call("start")

    def half_updated(self, line, head="ref: refs/heads/develop", branch=""):
        """The installation with this line in its launcher, and `source/` on this commit."""
        git = self.root / "source/.git"
        (git / "refs/heads").mkdir(parents=True, exist_ok=True)
        (git / "HEAD").write_text(head + "\n")
        (git / "refs/heads/develop").write_text(branch + "\n")
        launcher = self.root / "crewhub"
        launcher.write_text(f"#!/usr/bin/env bash\n{line}\nexec python {LAUNCHER_END}\n")
        return launcher

    def outcome(self, *args, git=""):
        """How a command ends: refused, or it got as far as running something. `git` answers when
        the files of `source/.git` do not say the commit."""
        answer = {"side_effect": git} if isinstance(git, Exception) else {}
        asked = Mock(return_value=SimpleNamespace(stdout=git), **answer)
        fake = SimpleNamespace(run=asked, SubprocessError=subprocess.SubprocessError)
        with (
            patch.object(source_errors, "subprocess", fake),
            patch.object(runtime.socket, "socket"),
            patch.object(runtime.subprocess, "run", side_effect=ReplacedProcess),
            patch.object(runtime.os, "execve", side_effect=ReplacedProcess),
        ):
            try:
                self.call(*args)
            except ReplacedProcess:
                return "ran"
            except runtime.Refused as exc:
                return str(exc)

    def test_a_half_update_never_starts_and_says_the_one_command_that_solves_it(self):
        """CL-915: it brought the database to the new version, with no copy and no way back."""
        self.built_web()
        old, new = "1" * 40, "2" * 40
        commands = (["start"], ["serve"], ["setup-code"], ["users", "list"])
        states = {
            "cut off": lambda: self.half_updated("# installed: unfinished"),
            "not begun": lambda: self.half_updated(f"# installed: {old}", new),
            "a branch": lambda: self.half_updated(f"# installed: {old}", branch=new),
            "after git gc": lambda: self.half_updated(f"# installed: {old}", "ref: refs/heads/gone"),
            "a newer store": lambda: self.half_updated(
                f"# installed: {old}", "ref: refs/heads/develop/.invalid"
            ),
            "empty launcher": lambda: self.half_updated("").write_text(""),
            "half a launcher": lambda: self.half_updated("").write_text("#!/usr/bin/env bash\nexec"),
            "cut off after the line": lambda: self.half_updated("", new).write_text(
                f"#!/usr/bin/env bash\n# installed: {new}\nexec"
            ),
        }
        home = self.root / "home"
        plist = home / "Library/LaunchAgents" / service_plist(self.root).name
        plist.parent.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {"HOME": str(home)}))
        self.enterContext(patch.object(sys, "platform", "linux"))  # also when a Mac runs this
        self.enterContext(patch.object(runtime, "slow_down"))  # CL-920: so many starts would wait
        for name, state in states.items():
            state()
            for command in commands:
                said = self.outcome(*command, git=new)
                self.assertIn("stopped halfway", said, name)
                self.assertIn(f"install-source.sh --dir {self.root}\n", said)
                self.assertNotIn("service stop", said)  # there is none on Linux
                self.assertNotIn("--service", said)
                self.assertNotIn("/crewhub\" start", said)  # that can be the broken part
        self.enterContext(patch.object(sys, "platform", "darwin"))
        for loaded in (None, self.root / ".service-orphan.plist", plist):
            if loaded:  # a Mac with the service: also when somebody types the command
                loaded.touch()
            for command in commands:
                said = self.outcome(*command)
                expected = bool(loaded) or command == ["serve"]
                self.assertEqual("service stop && bash " in said, expected)
                self.assertEqual(" --service\n" in said, expected)
            with self.assertRaisesRegex(runtime.Refused, "service stop && bash"):
                refuse_half_update(self.root, service=True)
            if loaded:
                loaded.unlink()

    def test_the_printed_commands_work_for_every_folder_name(self):
        root = Path("/srv/Crew Hub $HOME/it's")
        python = f"{root}/source/services/api/.venv/bin/python"  # not the one that runs this
        exists = self.enterContext(patch.object(Path, "exists", return_value=True))
        runner = [python, f"{root}/source/clients/source_runtime.py", "--root", str(root)]
        installer = ["bash", f"{root}/source/scripts/install-source.sh", "--dir", str(root)]
        with patch.object(sys, "platform", "linux"):
            again, after_backup = source_errors.way_out(root, service=True)
        self.assertEqual(shlex.split(again), installer)
        self.assertEqual(shlex.split(after_backup), [*runner, "start", "--after-backup"])
        with patch.object(sys, "platform", "darwin"):
            again, _ = source_errors.way_out(root, service=True)
        self.assertEqual(
            shlex.split(again), [*runner, "service", "stop", "&&", *installer, "--service"]
        )
        exists.return_value = False  # the environment is gone: `&&` must still get to the installer
        self.assertEqual(shlex.split(source_errors.way_out(root)[1])[0], sys.executable)

    def test_the_database_is_copied_and_migrated_before_anything_else_opens_it(self):
        """CL-926. `start --after-backup` makes its own copy, so there is no second one."""
        self.built_web()
        step = ["-m", "crewhub_loops.serve", "--migrate-only"]
        for command, more in (
            (["start"], []),
            (["start", "--migrate-damaged"], ["--migrate-damaged"]),
            (["setup-code"], []),
            (["users", "list"], []),
        ):
            ran = Mock(return_value=subprocess.CompletedProcess([], 6))
            with (
                patch.object(runtime.socket, "socket"),
                patch.object(runtime, "migrate_first", self.migrate_first),
                patch.object(runtime.subprocess, "run", ran),
                patch.object(runtime.os, "execve", side_effect=ReplacedProcess),
                self.assertRaisesRegex(runtime.Refused, "nothing was started"),
            ):
                self.call(*command)
            self.assertEqual([c.args[0][1:] for c in ran.call_args_list], [step + more])

    def test_a_whole_installation_is_never_blocked(self):
        self.built_web()
        old, new = "1" * 40, "2" * 40
        for state in (
            ["", new],  # an older installer finished: it writes no such line
            [f"# installed: {old}", old],
            [f"# installed: {old}", "ref: refs/heads/develop", old],
            [f"# installed: {old}", "ref: refs/heads/unknown"],
            ["# installed: odd", new],
        ):
            launcher = self.half_updated(*state)
            self.assertEqual(self.outcome("start"), "ran", state)
            whole = launcher.read_text()
            for changed in (whole[:-1], whole[:-1] + " # mine", whole + "\n", whole + "mine\n"):
                launcher.write_text(changed)
                self.assertEqual(self.outcome("start"), "ran", changed)
        self.half_updated(f"# installed: {old}", "ref: refs/heads/unknown")
        for no_answer in (OSError("no git"), subprocess.TimeoutExpired("git", 5)):
            self.assertEqual(self.outcome("start", git=no_answer), "ran")
        launcher.unlink()  # the macOS service does not need it: it starts, and says so once
        for command in ("start", "serve"):
            with contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(self.outcome(command), "ran")
            self.assertEqual(said.getvalue().count("\n"), 1)
            self.assertIn(f"{self.root}/crewhub is missing", said.getvalue())
            self.assertIn(f"install-source.sh --dir {self.root}", said.getvalue())

    def test_the_way_out_copies_the_database_before_anything_runs(self):
        self.built_web()
        self.half_updated("# installed: unfinished")
        folder = self.root / "data/state"
        folder.mkdir(parents=True)
        package = self.root / "source/services/api/src/crewhub_loops"
        package.mkdir(parents=True)
        shutil.copy(REPO / "services/api/src/crewhub_loops/checked_copy.py", package)
        (self.root / "data/.copy-in-progress.tmp").write_text("cut off in an earlier try")
        with contextlib.closing(sqlite3.connect(folder / "crewhub.db")) as db:
            db.execute("CREATE TABLE words (word)")
            db.execute("INSERT INTO words VALUES ('mine')")
            db.commit()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.outcome("start", "--after-backup"), "ran")
        (copy,) = (self.root / "data").glob("crewhub-before-*.db")
        self.assertIn(str(copy), output.getvalue())
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        with contextlib.closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute("SELECT word FROM words").fetchall(), [("mine",)])
        copy.unlink()
        (folder / "crewhub.db").write_text("not a database, and long enough to be read" * 30)
        self.assertIn("not a database. Nothing", self.outcome("start", "--after-backup"))
        self.assertEqual(list((self.root / "data").glob(".copy-in-progress*")), [])
        self.assertEqual(list((self.root / "data").glob("crewhub-before-*")), [])

    def test_an_old_program_never_runs_the_new_migration_of_a_plugin(self):
        """CL-919. Halfway an update `source/plugins` is new already, the program may be old."""
        self.built_web()
        old, new = "1" * 40, "2" * 40
        database = self.root / "data/state/crewhub.db"
        database.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE plugin_schema (plugin_id TEXT, version INTEGER)")
            db.execute("INSERT INTO plugin_schema VALUES ('git', 1)")
            db.commit()
        migrations = self.root / "source/plugins/git/migrations"
        migrations.mkdir(parents=True)
        (migrations / "001_first.sql").touch()
        note = self.root / "source/services/api/.venv/crewhub-commit"
        note.parent.mkdir(parents=True)
        copied = self.enterContext(patch.object(runtime, "copy_database"))
        start = ["start", "--after-backup"]
        self.half_updated(f"# installed: {old}", new)
        self.assertEqual(self.outcome(*start), "ran")  # nothing new for the plugin
        copied.reset_mock()
        (migrations / "002_more.sql").touch()
        for line, program in ((old, old), ("unfinished", old), ("unfinished", None)):
            self.half_updated(f"# installed: {line}", new)
            note.write_text(program) if program else note.unlink()
            said = self.outcome(*start)
            self.assertIn("for the newer one: git. Nothing was started", said)
            self.assertIn(f"install-source.sh --dir {self.root}\n", said)
            self.assertIn(f"checkout {old}" if line == old else "reflog", said)
        copied.assert_not_called()
        note.write_text(new)  # the program is the new one, only the web app was not built yet
        self.assertEqual(self.outcome(*start), "ran")
        note.unlink()
        (migrations / "002_more.sql").unlink()  # gone back with Git
        self.half_updated("# installed: unfinished", old)
        self.assertEqual(self.outcome(*start), "ran")

    def test_the_copy_does_not_wait_for_ever_for_a_locked_database(self):
        path = REPO / "services/api/src/crewhub_loops/checked_copy.py"
        spec = importlib.util.spec_from_file_location("checked_copy", path)
        checked_copy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checked_copy)
        busy, ok = sqlite3.SQLITE_BUSY, sqlite3.SQLITE_OK

        def copied(*steps):
            """SQLite's answers, each with the second it came at."""
            clock = Mock()

            def backup(_target, progress):
                for second, status in steps:
                    clock.monotonic.return_value = second
                    progress(status, 1, 1)
                raise EOFError  # it got through

            source = Mock(backup=backup)
            with (
                patch.object(checked_copy, "time", clock),
                patch.object(checked_copy, "read_only", return_value=source),
            ):
                checked_copy.copy(self.root / "a.db", self.root / "b.db")

        with self.assertRaisesRegex(TimeoutError, "another program keeps the database locked"):
            copied((0, busy), (20, busy), (31, busy))
        with self.assertRaises(EOFError):  # one that goes on is never cut off
            copied((0, busy), (20, ok), (500, ok), (501, busy), (530, busy))
        self.assertEqual(list(self.root.glob(".copy-in-progress*")), [])

    def test_missing_build_does_not_rotate_setup_code(self):
        with (
            patch.object(runtime.subprocess, "run") as run,
            self.assertRaisesRegex(runtime.Refused, "web build is missing"),
        ):
            self.call("start")
        run.assert_not_called()

    def test_closed_setup_code_returns_recovery_without_launching(self):
        done = subprocess.CompletedProcess([], 3, "", "")
        with (
            patch.object(runtime.subprocess, "run", return_value=done),
            patch.object(runtime.os, "execve") as execute,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(self.call("setup-code"), 3)
        execute.assert_not_called()
        self.assertIn("users set-password", output.getvalue())
        self.assertNotIn("Setup code:", output.getvalue())

    def test_setup_failure_does_not_launch_server(self):
        self.built_web()
        done = subprocess.CompletedProcess([], 1, "", "database unavailable\n")
        with (
            patch.object(runtime.socket, "socket"),
            patch.object(runtime.subprocess, "run", return_value=done),
            patch.object(runtime.os, "execve") as execute,
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(runtime.Refused, "no server was started"),
        ):
            self.call("start")
        execute.assert_not_called()

    def serve_again_and_again(self, times, *, after=0, during=lambda: None):
        """How long each start of the service waited; `after`: how long the server ran each time."""
        now, waits, note = [1000.0], [], self.root / runtime.QUICK_STARTS

        def sleep(seconds):
            now[0] += seconds
            during()

        with (
            patch.object(runtime, "launch"),
            patch.object(runtime.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(runtime.time, "sleep", side_effect=sleep),
            contextlib.redirect_stderr(io.StringIO()) as said,
        ):
            for _ in range(times):
                before = now[0]
                self.call("serve")
                waits.append(now[0] - before)
                ended = note.stat().st_mtime - after
                os.utime(note, (ended, ended))
        return waits, said.getvalue()

    def test_a_server_that_keeps_stopping_is_tried_less_often(self):
        """CL-920. And the installer that repairs it can take its lock during the wait."""
        folder = os.open(self.root, os.O_RDONLY)
        self.addCleanup(os.close, folder)

        def installer():
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(folder, fcntl.LOCK_UN)

        waits, said = self.serve_again_and_again(6, during=installer)
        self.assertEqual(waits, [0, 0, 0, 900, 900, 900])
        self.assertEqual(said.count("\n"), 3)
        self.assertRegex(said, r"The next try is at \d{4}-\d\d-\d\d \d\d:\d\d\.")
        self.assertIn("To try at once: crewhub service start", said)

    def test_a_server_that_ran_for_a_minute_comes_back_at_once(self):
        self.assertEqual(self.serve_again_and_again(6, after=61), ([0] * 6, ""))

    def test_a_start_by_hand_ends_the_wait_and_the_count(self):
        note = self.root / runtime.QUICK_STARTS
        waits, _ = self.serve_again_and_again(7, during=lambda: note.unlink(missing_ok=True))
        self.assertEqual(waits, [0, 0, 0, 1, 0, 0, 1])

    def test_restart_after_setup_runs_server_without_another_code(self):
        self.built_web()
        done = subprocess.CompletedProcess([], 3, "", "")
        with (
            patch.object(runtime.socket, "socket"),
            patch.object(runtime.subprocess, "run", return_value=done),
            patch.object(runtime.os, "execve", side_effect=ReplacedProcess) as execute,
            contextlib.redirect_stdout(io.StringIO()) as output,
            self.assertRaises(ReplacedProcess),
        ):
            self.call("start")
        self.assertEqual(execute.call_args.args[1][-1], "crewhub_loops.serve")
        self.assertNotIn("Setup code:", output.getvalue())

    def test_without_the_database_nothing_starts_and_no_folder_takes_its_place(self):
        """CL-962. A disk that comes later must not find a folder where it belongs."""
        self.built_web()
        for command, words in (("start", ["--say"]), ("serve", []), ("users", ["--say"])):
            done = subprocess.CompletedProcess([], 7)
            with (
                patch.object(runtime, "ran_before", self.ran_before),
                patch.object(runtime.subprocess, "run", return_value=done) as run,
                patch.object(runtime.os, "execve") as execute,
            ):
                self.assertEqual(self.call(command), 7)
            execute.assert_not_called()
            self.assertEqual(run.call_args.args[0][1:], ["-m", "crewhub_loops.has_run", *words])
            note = run.call_args.kwargs["env"]["CHL_HAS_RUN_FILE"]
            self.assertEqual(Path(note), self.root / "has-run.json")
            self.assertFalse((self.root / "data").exists())
        with (
            patch.object(runtime, "ran_before", self.ran_before),
            patch.object(runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)),
            self.assertRaisesRegex(runtime.Refused, "nothing was started"),
        ):
            self.call("start")

    def test_beginning_anew_is_the_programs_own_command(self):
        with (
            patch.object(runtime.os, "execve", side_effect=ReplacedProcess) as execute,
            self.assertRaises(ReplacedProcess),
        ):
            self.call("begin-anew")
        self.assertEqual(execute.call_args.args[1][-1], "crewhub_loops.begin_anew")
        self.assertFalse((self.root / "data").exists())

    def test_fresh_setup_prints_code_only_to_terminal(self):
        done = subprocess.CompletedProcess([], 0, "test-only-code\n", "")
        with (
            patch.object(runtime.subprocess, "run", return_value=done),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(self.call("setup-code"), 0)
        self.assertIn("User name: test-owner", output.getvalue())
        self.assertIn("test-only-code", output.getvalue())
        self.assertNotIn("test-only-code", (self.root / "config.json").read_text())
        self.assertNotIn("?token", output.getvalue())


class InstallerTests(unittest.TestCase):
    """Exercise the actual Bash flow with stand-in external programs."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ci-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.install = self.root / "install"
        self.installer = REPO / "scripts/install-source.sh"
        self.fixture_script = None
        self.log = self.root / "calls.jsonl"
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("CHL_")
        }
        self.env.update(
            {
                "HOME": str(self.root),
                "TMPDIR": str(self.root),
                "PATH": str(self.bin) + ":/usr/bin:/bin",
                "TEST_CALLS": str(self.log),
                "TEST_RUNTIME": str(REPO / "clients/source_runtime.py"),
                "TEST_FAKE_PROGRAM": str(self.bin / "fake"),
                "TEST_REAL_TAR": shutil.which("tar"),
            }
        )
        fake = self.bin / "fake"
        fake.write_text(
            "#!"
            + sys.executable
            + "\n"
            + """
import hashlib, io, json, os, pathlib, shutil, sys, tarfile
tool = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['TEST_CALLS'], 'a') as f:
    f.write(json.dumps([tool, *args]) + '\\n')
if tool == 'npm' and os.environ.get('TEST_NPM_ENV'):
    pathlib.Path(os.environ['TEST_NPM_ENV']).write_text(json.dumps({key: value for key, value in os.environ.items() if key.lower().startswith('npm_config_')}))
if tool == 'git':
    if args[0] in ('clone', 'init'):
        dest = pathlib.Path(args[-1])
        for path in ('.git', 'services/api', 'apps/web', 'clients'):
            (dest / path).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(os.environ['TEST_RUNTIME'], dest / 'clients/source_runtime.py')
        (dest / 'scripts').mkdir(exist_ok=True)
        helper = pathlib.Path(os.environ['TEST_RUNTIME']).parents[1] / 'scripts/publish_source_macos.py'
        shutil.copyfile(helper, dest / 'scripts/publish_source_macos.py')
        shared = pathlib.Path(os.environ['TEST_RUNTIME']).with_name('source_errors.py')
        for name in ('source_errors.py', 'source_files.py'):
            shutil.copyfile(shared.with_name(name), dest / 'clients' / name)
    elif args[0] == '-C':
        dest = pathlib.Path(args[1])
        if 'fetch' in args:
            (dest / '.git/fetched').write_text(args[-1])
        elif args[2:4] == ['rev-parse', 'HEAD']:
            fetched = dest / '.git/fetched'
            print(os.environ.get('TEST_GIT_HEAD') or (fetched.read_text() if fetched.exists() else '0' * 40))
        elif args[2] == 'cat-file':
            sys.exit(1)  # a version from before the updates of test_source_update.py
        elif args[2] == 'status':
            print(os.environ.get('TEST_GIT_DIRTY', ''), end='')
        elif args[2:] == ['remote', 'get-url', 'origin']:
            print('https://github.com/EKINSOL-DEV/crewhub.git')
    else:
        sys.exit(7)
elif tool == 'npm' and args == ['run', 'build']:
    if os.environ.get('TEST_FAIL_BUILD'):
        sys.exit(12)
    pathlib.Path('dist').mkdir(exist_ok=True)
    pathlib.Path('dist/index.html').write_text('<!doctype html>')
elif tool == 'uv':
    if os.environ.get('TEST_FAIL_UV_STEP') in args:
        sys.exit(15)
    env = pathlib.Path(os.environ['UV_PROJECT_ENVIRONMENT'])
    if not (env / 'bin/python').exists():
        (env / 'bin').mkdir(parents=True)
        (env / 'bin/python').symlink_to(sys.executable)
        (env / 'pyvenv.cfg').write_text('home = ' + os.path.dirname(os.path.realpath(sys.executable)))
        site = 'lib/python%d.%d/site-packages/crewhub_loops' % sys.version_info[:2]
        if os.path.isdir('src/crewhub_loops'):  # it answers for the plugins
            shutil.copytree('src/crewhub_loops', env / site)
    if os.environ.get('TEST_UV_ENV'):
        pathlib.Path(os.environ['TEST_UV_ENV']).write_text(json.dumps({key: value for key, value in os.environ.items() if key.startswith('UV_')}))
elif tool == 'node' and os.environ.get('TEST_NODE_VERSION') and '/tools/node/bin/' not in sys.argv[0]:
    version = json.dumps(os.environ['TEST_NODE_VERSION'])
    script = 'Object.defineProperty(process.versions,"node",{value:' + version + '});' + args[1]
    os.execv(os.environ['TEST_REAL_NODE'], [os.environ['TEST_REAL_NODE'], '-e', script])
elif tool == 'tar':
    os.execv(os.environ['TEST_REAL_TAR'], [os.environ['TEST_REAL_TAR'], *args])
elif tool == 'curl':
    if not os.environ.get('TEST_ALLOW_BOOTSTRAP'):
        sys.exit('unexpected network request')
    url, output = args[-3], pathlib.Path(args[-1])
    if '--dump-header' in args:
        header = pathlib.Path(args[args.index('--dump-header') + 1])
        redirect = os.environ.get('TEST_REDIRECT')
        if redirect:
            header.write_text('HTTP/2 302\\r\\nLocation: ' + redirect + '\\r\\n\\r\\n')
            output.write_text('redirect')
            print('302', end='')
            sys.exit(0)
        header.write_text('HTTP/2 200\\r\\n\\r\\n')
        print('200', end='')
    if output.name.startswith('uv-') and url.endswith('/' + output.name):
        shutil.copyfile(os.environ['TEST_UV_ARCHIVE'], output)
        if os.environ.get('TEST_BAD_UV_CHECKSUM'):
            with output.open('ab') as stream:
                stream.write(b'corrupt')
    elif url.endswith('.tar.gz'):
        shutil.copyfile(os.environ['TEST_NODE_ARCHIVE'], output)
        if os.environ.get('TEST_BAD_CHECKSUM'):
            with output.open('ab') as stream:
                stream.write(b'corrupt')
    else:
        sys.exit('unexpected download URL')
""",
            encoding="utf-8",
        )
        fake.chmod(0o700)
        for name in ("git", "curl", "uv", "node", "npm"):
            (self.bin / name).symlink_to(fake)
        # Not the real one: it would wait for every disk of this computer.
        self.sync = self.bin / "sync"
        self.sync.symlink_to(shutil.which("true"))

    def bootstrap_tools(self):
        # Restrict PATH so a host's installed Node/uv cannot hide the missing-tool path.
        self.env["PATH"] = str(self.bin)
        self.env["TEST_ALLOW_BOOTSTRAP"] = "1"
        # Pin the local fixture only in the script passed to Bash on stdin.
        cpu = "aarch64" if platform.machine() in ("arm64", "aarch64") else "x86_64"
        system = "apple-darwin" if sys.platform == "darwin" else "unknown-linux-gnu"
        archive = self.root / "uv.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(self.bin / "fake", arcname=f"uv-{cpu}-{system}/uv")
        self.env["TEST_UV_ARCHIVE"] = str(archive)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.fixture_script = re.sub(
            r"uv_sha256=\w+", f"uv_sha256={digest}", self.installer.read_text()
        )
        self.node_fixture()
        for name in (
            "grep",
            "uname",
            "tar",
            "gzip",
            "mktemp",
            "shasum",
            "sha256sum",
            "mkdir",
            "wc",
            "tr",
            "touch",
            "rmdir",
            "rm",
            "awk",
            "mv",
            "cat",
            "chmod",
            "dirname",
            "sh",
            "cp",
        ):
            found = shutil.which(name)
            if found:
                (self.bin / name).symlink_to(found)
        (self.bin / "tar").unlink()
        (self.bin / "tar").symlink_to(self.bin / "fake")
        for name in ("uv", "node", "npm"):
            (self.bin / name).unlink()

    def node_fixture(self):
        node_os = "darwin" if sys.platform == "darwin" else "linux"
        node_arch = "arm64" if platform.machine() in ("arm64", "aarch64") else "x64"
        node_archive = self.root / "node.tar.gz"
        with tarfile.open(node_archive, "w:gz") as bundle:
            for name in ("node", "npm"):
                bundle.add(
                    self.bin / "fake",
                    arcname=f"node-v24.21.0-{node_os}-{node_arch}/bin/{name}",
                )
        self.env["TEST_NODE_ARCHIVE"] = str(node_archive)
        node_digest = hashlib.sha256(node_archive.read_bytes()).hexdigest()
        self.fixture_script = re.sub(
            r"node_sha256=\w+",
            f"node_sha256={node_digest}",
            self.fixture_script or self.installer.read_text(),
        )

    def run_install(self, *args):
        script = ["-s", "--"] if self.fixture_script else [str(self.installer)]
        return subprocess.run(
            [
                "/bin/bash",
                *script,
                "--dir",
                str(self.install),
                "--no-start",
                *args,
            ],
            input=self.fixture_script,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_install_then_resume_preserves_data_and_choices(self):
        first = self.run_install(
            "--owner", "test-owner", "--port", "18765", "--ref", "main"
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        config = json.loads((self.install / "config.json").read_text())
        self.assertEqual(config, {"owner": "test-owner", "port": 18765})
        sentinel = self.install / "keep-my-data"
        sentinel.write_text("existing data")
        second = self.run_install("--owner", "other-owner", "--port", "18766")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads((self.install / "config.json").read_text()), config)
        self.assertEqual(sentinel.read_text(), "existing data")
        self.assertEqual(sum(call[:2] == ["git", "clone"] for call in self.calls()), 1)
        sync = [
            "uv",
            "sync",
            "--locked",
            "--python",
            "3.13",
            "--no-dev",
            "--group",
            "build",
        ]
        steps = [
            [*sync, "--no-install-project", "--no-build"],
            [
                *sync,
                "--no-editable",
                "--no-build-isolation",
                "--reinstall-package",
                "crewhub-loops-api",
            ],
        ]
        self.assertEqual([call for call in self.calls() if call[0] == "uv"], steps * 2)
        self.assertIn(
            ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], self.calls()
        )
        self.assertNotIn("curl", [call[0] for call in self.calls()])
        self.assertTrue(os.access(self.install / "crewhub", os.X_OK))
        self.assertFalse((self.install / ".install-lock").exists())

    def test_an_update_without_the_database_changes_nothing(self):
        """CL-962. Only what crewhub knows itself counts, not what its log wrote down."""
        self.assertEqual(self.run_install("--owner", "test-owner").returncode, 0)
        note, before = self.install / "has-run.json", len(self.calls())
        note.write_text('{"v": 1, "database": "x", "since": "2026-12-01T00:00:00.000Z"}')
        refused = self.run_install()
        self.assertEqual(refused.returncode, 1)
        self.assertIn("its database is not there", refused.stderr)
        self.assertFalse(any(c[0] in ("uv", "npm") for c in self.calls()[before:]))
        note.write_text('{"v": 1, "database": "x", "quiet": true}')
        self.assertEqual(self.run_install().returncode, 0)

    def test_commit_install_fetches_and_checks_exact_revision(self):
        commit = "1" * 40
        first = self.run_install("--commit", commit)
        self.assertEqual(first.returncode, 0, first.stderr)
        calls = self.calls()
        self.assertFalse(any(call[:2] == ["git", "clone"] for call in calls))
        self.assertTrue(any("fetch" in call and call[-1] == commit for call in calls))
        self.assertTrue(
            any(
                call[-4:] == ["checkout", "--detach", "--quiet", "FETCH_HEAD"]
                for call in calls
            )
        )
        self.log.unlink()
        resumed = self.run_install("--commit", commit)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertFalse(any("fetch" in call for call in self.calls()))

    def test_commit_mismatch_or_dirty_checkout_refuses_before_dependencies(self):
        commit = "1" * 40
        self.env["TEST_GIT_HEAD"] = "2" * 40
        result = self.run_install("--commit", commit)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stderr)
        self.assertFalse(any(call[0] in ("uv", "npm") for call in self.calls()))
        self.env.pop("TEST_GIT_HEAD")
        self.env["TEST_GIT_DIRTY"] = " M clients/source_runtime.py"
        self.log.unlink()
        result = self.run_install("--commit", commit)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local changes", result.stderr)
        self.assertFalse(any(call[0] in ("uv", "npm") for call in self.calls()))

    def test_invalid_commit_or_combined_ref_is_rejected_before_writes(self):
        for args in (
            ("--commit", "develop"),
            ("--commit", "1" * 39),
            ("--commit", "A" * 40),
            ("--commit", "1" * 40, "--ref", "develop"),
        ):
            with self.subTest(args=args):
                result = self.run_install(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.install.exists())

    def test_npm_registry_audit_and_notifications_cannot_be_overridden(self):
        captured = self.root / "npm-env.json"
        self.env.update(
            {
                "TEST_NPM_ENV": str(captured),
                "NPM_CONFIG_REGISTRY": "https://elsewhere.test",
                "npm_config_audit": "true",
                "npm_config_update_notifier": "true",
            }
        )
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        env = json.loads(captured.read_text())
        self.assertNotIn("NPM_CONFIG_REGISTRY", env)
        self.assertEqual(env["npm_config_registry"], "https://registry.npmjs.org")
        self.assertEqual(env["npm_config_audit"], "false")
        self.assertEqual(env["npm_config_update_notifier"], "false")
        self.assertTrue(env["npm_config_userconfig"].endswith("/npm-userconfig"))
        self.assertTrue(env["npm_config_globalconfig"].endswith("/npm-globalconfig"))
        self.assertNotEqual(
            env["npm_config_userconfig"], env["npm_config_globalconfig"]
        )

    def test_failed_uv_sync_stops_without_an_unlocked_fallback(self):
        steps = ("--no-install-project", "--no-build-isolation")
        for count, step in enumerate(steps, 1):
            with self.subTest(step=step):
                self.log.unlink(missing_ok=True)
                self.env["TEST_FAIL_UV_STEP"] = step
                result = self.run_install()
                self.assertEqual(result.returncode, 1, result.stderr)
                tools = [call[0] for call in self.calls()]
                self.assertEqual(tools.count("uv"), count)
                self.assertNotIn("npm", tools)
                self.assertFalse((self.install / ".install-lock").exists())
                self.assertFalse((self.install / "crewhub").exists())

    def test_inherited_uv_settings_cannot_redirect_installation(self):
        captured = self.root / "uv-env.json"
        self.env.update(
            {
                "UV_PROJECT_ENVIRONMENT": "/unrelated/venv",
                "UV_PROJECT": "/unrelated/project",
                "UV_WORKING_DIRECTORY": "/unrelated/cwd",
                "UV_CONFIG_FILE": "/unrelated/config.toml",
                "UV_NO_CONFIG": "0",
                "TEST_UV_ENV": str(captured),
            }
        )
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        env = json.loads(captured.read_text())
        self.assertEqual(
            env["UV_PROJECT_ENVIRONMENT"],
            str(self.install.resolve() / "source/services/api/.venv"),
        )
        self.assertEqual(env["UV_NO_CONFIG"], "1")
        self.assertNotIn("UV_PROJECT", env)
        self.assertNotIn("UV_WORKING_DIRECTORY", env)
        self.assertNotIn("UV_CONFIG_FILE", env)

    def test_live_or_uncheckable_socket_blocks_rebuild_but_stale_socket_allows_it(self):
        first = self.run_install()
        self.assertEqual(first.returncode, 0, first.stderr)
        python = self.install / "source/services/api/.venv/bin/python"
        python.unlink()
        python.write_text(
            "#!"
            + sys.executable
            + "\n"
            + """
import errno, os, socket, sys
from unittest.mock import patch
inline = sys.argv[1:3] == ['-I', '-c']
if inline or sys.argv[1:4] == ['-I', '-B', '-']:
    code = sys.argv[3] if inline else sys.stdin.read()
    sys.argv = ['-c' if inline else '-', *sys.argv[4:]]
    with patch('socket.socket') as probe:
        answer = os.environ['TEST_SOCKET_RESULT']
        if answer == 'stale':
            probe.return_value.__enter__.return_value.connect.side_effect = OSError(errno.ECONNREFUSED, 'refused')
        elif answer == 'denied':
            probe.return_value.__enter__.return_value.connect.side_effect = OSError(errno.EACCES, 'denied')
        exec(code, {'__name__': '__main__'})
else:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
"""
        )
        python.chmod(0o700)
        for answer in ("live", "denied", "stale"):
            with self.subTest(answer=answer):
                self.env["TEST_SOCKET_RESULT"] = answer
                self.log.unlink()
                result = self.run_install()
                if answer == "stale":
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(["npm", "run", "build"], self.calls())
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("stop", result.stderr)
                    self.assertNotIn("uv", [call[0] for call in self.calls()])
                    self.assertNotIn("npm", [call[0] for call in self.calls()])
                self.assertFalse((self.install / ".install-lock").exists())

    def test_symlinked_parent_is_supported(self):
        via = self.root / "via"
        with tempfile.TemporaryDirectory(prefix="ci-", dir="/tmp") as real:
            via.symlink_to(real, target_is_directory=True)
            self.install = via / "install"
            result = self.run_install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((Path(real) / "install/crewhub").is_file())

    def test_symlinked_install_directory_is_refused(self):
        target = self.root / "target"
        target.mkdir()
        self.install.symlink_to(target, target_is_directory=True)
        for suffix in ("", "///"):
            with self.subTest(suffix=suffix):
                result = self.run_install("--dir", str(self.install) + suffix)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refusing symbolic link", result.stderr)
                self.assertEqual(list(target.iterdir()), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_a_folder_that_cannot_be_opened_is_named(self):
        self.install.mkdir()
        (self.install / ".crewhub-source-install").touch()
        self.install.chmod(0o300)
        self.addCleanup(self.install.chmod, 0o700)
        result = self.run_install()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"crewhub: cannot open the folder {self.install}; solve what", result.stderr)

    def test_existing_unowned_directory_is_untouched(self):
        self.install.mkdir()
        sentinel = self.install / "keep"
        sentinel.write_text("do not replace")
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a source install", result.stderr)
        self.assertEqual(list(self.install.iterdir()), [sentinel])
        sentinel.rename(self.install / ".hidden")
        self.assertIn("not a source install", self.run_install().stderr)
        (self.install / ".hidden").unlink()  # empty: what a run leaves that was killed at once
        self.assertEqual(self.run_install().returncode, 0)

    def test_build_failure_can_be_resumed(self):
        self.env["TEST_FAIL_BUILD"] = "1"
        failed = self.run_install()
        self.assertNotEqual(failed.returncode, 0)
        self.assertFalse((self.install / ".install-lock").exists())
        self.assertFalse((self.install / "config.json").exists())
        self.env.pop("TEST_FAIL_BUILD")
        resumed = self.run_install()
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertTrue((self.install / "config.json").is_file())

    def everything(self):
        """Every file, link, mode, time and content of the installation, but not of `tools/`."""
        found = {}
        for path in sorted(self.install.rglob("*")):
            name = path.relative_to(self.install)
            if name.parts[0] == "tools":
                continue
            stat = path.lstat()
            content = path.readlink() if path.is_symlink() else path.is_file() and path.read_bytes()
            changed = None if path.is_dir() else stat.st_mtime_ns
            found[str(name)] = (stat.st_mode, stat.st_ino, changed, content)
        return found

    def test_a_refusal_over_a_plugin_leaves_the_installation_untouched(self):
        """CL-915. A stand-in answers for the check: 5 unless the plugin may be left out."""
        self.install = self.root / "Crew $HOME hub"
        self.env["TEST_GIT_HEAD"] = old = "1" * 40
        self.assertEqual(self.run_install().returncode, 0)
        source = self.install / "source"
        (source / "plugins/git").mkdir(parents=True)
        (self.install / "data/state").mkdir(parents=True)
        (self.install / "data/state/crewhub.db").write_text("the data")
        package = source / "services/api/src/crewhub_loops/plugins"
        package.mkdir(parents=True)
        (package / "check.py").write_text(
            "import pathlib, sys\n"
            "own = pathlib.Path(sys.prefix).parent\n"
            "assert sys.flags.isolated and (own / 'plugins/git').is_dir()\n"
            "assert sys.argv[1:4] == ['--plugins', str(own / 'plugins'), '--db'], sys.argv\n"
            "assert pathlib.Path(sys.argv[4]).read_text() == 'the data'\n"
            "sys.exit(0 if '--leave-out=-old' in sys.argv else 5)\n"
        )

        def commands(said):
            return [shlex.split(x) for x in said.splitlines() if x[:4] == "    "]

        def refused():
            before = self.everything()
            self.log.unlink()
            done = self.run_install()
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertEqual(self.everything(), before)
            self.assertIn("Nothing was changed", done.stderr)
            self.assertNotIn("npm", [call[0] for call in self.calls()])
            return done.stderr

        self.assertNotIn("does not start now", refused())  # the installed version itself: no way back
        self.env["TEST_GIT_HEAD"] = "2" * 40
        said = refused()
        self.assertIn("CrewHub does not start now", said)
        self.assertNotIn("usual", said)  # the program can be half changed by an older installer
        checkout, again, after_backup = commands(said)
        self.assertEqual(checkout, ["git", "-C", str(source), "checkout", old])
        script = str(source / "scripts/install-source.sh")
        self.assertEqual(again, ["bash", script, "--dir", str(self.install)])
        self.assertEqual(after_backup[2:], ["--root", str(self.install), "start", "--after-backup"])
        self.assertIn("After the checkout, do this instead", said)
        self.env["TEST_FAIL_UV_STEP"] = "--no-editable"  # it cannot even be asked: no network
        failed = self.run_install()
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn("nothing is changed yet", failed.stdout)
        self.assertIn("the update is not finished", failed.stderr)
        self.assertEqual(self.installed(), old)
        del self.env["TEST_FAIL_UV_STEP"]
        launcher = self.install / "crewhub"
        launcher.write_text(launcher.read_text().replace(f"# installed: {old}\n", ""))
        done = self.run_install()  # after an older installer: no commit to go by
        self.assertEqual(self.installed(), "unfinished")
        for said in (done.stderr, refused()):
            self.assertNotIn("usual", said)
            self.assertEqual(commands(said)[0], ["git", "-C", str(source), "reflog"])
            self.assertEqual(commands(said)[1], again)
            self.assertIn("instead of the two commands", said)
        self.assertEqual(self.run_install("--leave-out", "-old").returncode, 0)
        plugins_only = (package / "check.py").read_text()
        (package / "check.py").write_text(  # a version that knows the question about the database
            "import sys\nassert sys.argv[3] == '--before-build', sys.argv\n"
            "sys.exit(0 if '--migrate-damaged' in sys.argv else 6)\n"
        )
        self.assertIn("Go on: solve what is said above", refused())
        damaged = self.run_install("--migrate-damaged")
        self.assertEqual(damaged.returncode, 0, damaged.stderr)
        self.assertIn("Only the first time, for the damaged database", damaged.stdout)
        self.assertNotIn("start --migrate-damaged", damaged.stdout)  # nobody saves that line
        (package / "check.py").write_text(plugins_only)
        self.assertEqual(self.installed(), "2" * 40)
        self.env["TEST_FAIL_BUILD"] = "1"  # half replaced: no commit is the installed one
        self.assertNotEqual(self.run_install("--leave-out=-old").returncode, 0)
        self.assertEqual(self.installed(), "unfinished")

    def installed(self):
        """The line of the launcher, or None."""
        found = re.search("^# installed: (.*)$", (self.install / "crewhub").read_text(), re.M)
        return found and found[1]

    def test_the_mark_is_on_the_disk_before_the_first_change_also_without_a_launcher(self):
        """CL-915. The macOS service starts without the launcher, and a power cut keeps no order."""
        self.sync.unlink()
        self.sync.write_text(
            "#!/bin/sh\nline=$(sed -n 's/^# installed: //p' \"$TEST_INSTALL/crewhub\")\n"
            'echo "[\\"sync\\", \\"$line\\"]" >> "$TEST_CALLS"\n'
        )
        self.sync.chmod(0o700)
        self.env["TEST_INSTALL"] = str(self.install)
        self.env["TEST_GIT_HEAD"] = commit = "1" * 40
        self.assertEqual(self.run_install().returncode, 0)
        (self.install / "crewhub").unlink()
        self.log.unlink()
        self.env["TEST_FAIL_BUILD"] = "1"
        self.assertNotEqual(self.run_install().returncode, 0)
        self.assertEqual(self.installed(), "unfinished")
        note = self.install / "source/services/api/.venv/crewhub-commit"
        self.assertEqual(note.read_text(), commit + "\n")  # the program is whole, the web is not
        self.env["TEST_FAIL_UV_STEP"] = "--no-editable"
        self.assertNotEqual(self.run_install().returncode, 0)
        self.assertFalse(note.exists())
        del self.env["TEST_FAIL_UV_STEP"]
        self.assertFalse((self.install / ".install-lock").exists())
        del self.env["TEST_FAIL_BUILD"]
        self.log.unlink()
        self.assertEqual(self.run_install().returncode, 0)
        said = [c if c[0] == "sync" else c[0] for c in self.calls() if c[0] in ("sync", "uv", "npm")]
        first = next(i for i, call in enumerate(said) if call in ("uv", "npm"))
        self.assertEqual(said[first - 1], ["sync", "unfinished"])
        self.assertEqual(said[-2:], [["sync", "unfinished"], ["sync", commit]])

    def test_an_older_installer_after_a_new_one(self):
        """CL-915. It writes no line: what it finished starts, what it left halfway does not."""
        old, new = "1" * 40, "2" * 40
        git = self.install / "source/.git"
        older = self.root / "older.sh"
        text = self.installer.read_text()
        older.write_text(text.replace("\n# installed: '\"$1\"'\n", "\n").replace("write_launcher unfinished", ":"))

        def run(commit, script=None, **env):
            self.env["TEST_GIT_HEAD"] = commit
            newer, self.installer = self.installer, script or self.installer
            self.env.update(env)
            try:
                done = self.run_install()
            finally:
                self.installer = newer
                for name in env:
                    del self.env[name]
            (git / "HEAD").write_text(commit + "\n")
            return done.returncode, half_updated(self.install)

        self.assertEqual(run(old), (0, False))
        self.assertEqual(run(new, older), (0, False))
        self.assertEqual(run(old), (0, False))
        failed, refuses = run(new, older, TEST_FAIL_BUILD="1")
        self.assertTrue(failed and refuses)
        failed, refuses = run(new, TEST_FAIL_BUILD="1")
        self.assertTrue(failed and refuses)
        shutil.copytree(self.install, self.root / "copy", copy_function=shutil.copyfile)
        self.assertTrue(half_updated(self.root / "copy"))  # a copy without the times of the files
        self.assertEqual(run(new, older), (0, False))
        (self.install / "crewhub").chmod(0)  # not readable: replaced
        self.assertEqual(run(new), (0, False))
        self.assertEqual(self.installed(), new)

    def test_a_plugin_that_cannot_be_copied_or_removed_does_not_spoil_the_installation(self):
        """CL-915: a read-only folder left the lock behind, and CrewHub never started again."""
        self.assertEqual(self.run_install().returncode, 0)
        source = self.install / "source"
        package = source / "services/api/src/crewhub_loops/plugins"
        package.mkdir(parents=True)
        (package / "check.py").write_text("")
        plugin = source / "plugins/mine"
        plugin.mkdir(parents=True)
        (plugin / "plugin.py").write_text("")
        plugin.chmod(0o500)
        self.addCleanup(plugin.chmod, 0o700)
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        (plugin / "plugin.py").chmod(0)
        (source / "plugins/other").mkdir()
        done = self.run_install()  # `cp` stops before the end, and the cleanup still removes all
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot copy the plugins to check them", done.stderr)
        self.assertFalse((self.install / ".install-lock").exists())
        self.assertEqual(list(self.install.glob(".downloads.*")), [])

    def test_a_second_interrupt_still_cleans_up_and_the_server_hears_the_next_one(self):
        """CL-915. The slow `rm` stands for the cleanup of a large folder."""
        script = self.installer.read_text()
        body = script[script.index("cleanup() {") : script.index("trap cleanup EXIT")]
        lock = self.root / "i/.install-lock"
        lock.parent.mkdir()
        lock.touch()
        probe = (
            f"set -euo pipefail\nunfinished=\ninstall_dir='{lock.parent}'\n{body}\n"
            "locked=yes\nlauncher_tmp=x\n"  # what cannot be removed does not keep the lock
            'rm() { [ "$2" != x ] || return 1; kill -INT $$; kill -HUP $$; kill -TERM $$; command rm "$@"; }\n'
            "cleanup\n[ ! -e \"$install_dir/.install-lock\" ] && echo clean\n"
            "kill -INT $$\necho deaf\n"
        )
        done = subprocess.run(["bash", "-c", probe], capture_output=True, text=True)
        self.assertEqual((done.stdout, done.returncode), ("clean\n", -signal.SIGINT), done.stderr)

    def test_paths_with_spaces_are_supported(self):
        self.install = self.root / "my install"
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.install / "source/apps/web/dist/index.html").is_file())

    def test_install_lock_is_left_to_its_owner(self):
        self.install.mkdir()
        (self.install / ".crewhub-source-install").touch()
        lock = self.install / ".install-lock"
        lock.mkdir()
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another install is running", result.stderr)
        self.assertTrue(lock.is_dir())
        self.assertFalse((self.install / "source").exists())

    def test_what_a_killed_installer_leaves_is_taken_over_but_nothing_else(self):
        """CL-926. Only a file with our own text, or its beginning, and only under the held lock."""
        self.assertEqual(self.run_install().returncode, 0)
        lock = self.install / ".install-lock"
        for left in ("Made by install-source.sh while it runs.\n", "Made by ins", ""):
            with self.subTest(left=left):
                lock.write_text(left)
                self.assertEqual(self.run_install().returncode, 0)
                self.assertFalse(lock.exists())
        lock.write_text("notes of a person")
        self.assertIn("another install is running", self.run_install().stderr)
        self.assertEqual(lock.read_text(), "notes of a person")

    def test_the_downloads_of_a_killed_run_go_and_the_update_goes_on_whatever_happens(self):
        """CL-926. The mark a run makes is the one the next run accepts."""
        (self.bin / "npm").unlink()
        (self.bin / "npm").write_text("#!/bin/sh\nkill -9 $PPID\n")  # the step of the installer
        (self.bin / "npm").chmod(0o700)
        self.addCleanup(os.umask, os.umask(0))
        self.run_install()
        (left,) = self.install.glob(".downloads.*")
        self.assertIn("a copy of your data", (left / ".made-by").read_text())
        self.assertEqual(left.stat().st_mode & 0o777, 0o700)  # the shell that ran it had umask 0
        self.assertEqual((left / ".made-by").stat().st_mode & 0o777, 0o600)
        (self.bin / "npm").unlink()
        (self.bin / "npm").symlink_to(self.bin / "fake")
        kept = self.install / ".downloads.person"
        kept.mkdir()
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"Removed the downloads of a run that was cut off: {left}", done.stdout)
        self.assertIn(f"Left alone: {kept}", done.stdout)
        self.assertEqual(list(self.install.glob(".downloads.*")), [kept])

    def test_an_installer_and_a_use_of_the_installation_keep_each_other_out(self):
        """CL-926. The kernel holds the lock, so it also ends with a kill."""
        self.assertEqual(self.run_install().returncode, 0)
        self.log.unlink()
        for how, sentence in (
            (fcntl.LOCK_SH, "CrewHub is running or starting"),
            (fcntl.LOCK_EX, "another install is running"),
        ):
            with self.subTest(sentence=sentence):
                held = os.open(self.install, os.O_RDONLY)
                fcntl.flock(held, how)
                refused = self.run_install()
                os.close(held)
                self.assertEqual(refused.returncode, 1)
                self.assertIn(sentence, refused.stderr)
                self.assertFalse(self.log.exists())  # nothing ran
        with runtime.in_use(self.install):  # as a start does; a second start may come beside it
            with runtime.in_use(self.install):
                self.assertIn("running or starting", self.run_install().stderr)
        seen = self.root / "seen"  # what a start says in the middle of an installation
        (self.bin / "npm").unlink()
        (self.bin / "npm").write_text(
            f"#!/bin/sh\n'{sys.executable}' '{REPO}/clients/source_runtime.py' --root '{self.install}'"
            f" setup-code 2>> '{seen}'\nexec '{self.bin}/fake-npm/npm' \"$@\"\n"
        )
        (self.bin / "npm").chmod(0o700)
        (self.bin / "fake-npm").mkdir()
        (self.bin / "fake-npm/npm").symlink_to(self.bin / "fake")
        self.assertEqual(self.run_install().returncode, 0)
        self.assertEqual(seen.read_text().count("installation is being rebuilt"), 2)

    def test_bad_arguments_do_not_create_installation(self):
        for args in (
            ("--owner", "postman"),
            ("--port", "0"),
            ("--ref", "--invalid"),
            ("--unknown",),
        ):
            with self.subTest(args=args):
                result = self.run_install(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.install.exists())

    def test_install_path_refuses_only_whole_dotdot_components(self):
        result = self.run_install(
            "--dir", str(self.root / "missing" / ".." / "install")
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('".." component', result.stderr)
        self.assertFalse(self.install.exists())
        self.assertFalse((self.root / "missing").exists())

        self.install = self.root / "x..y"
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_uv_and_node_are_provisioned_locally(self):
        self.bootstrap_tools()
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.install / "tools/uv").is_file())
        self.assertTrue((self.install / "tools/node/bin/node").is_file())
        self.assertIn(
            ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], self.calls()
        )
        downloads = [call for call in self.calls() if call[0] == "curl"]
        self.assertEqual(len(downloads), 2)
        for call in downloads:
            self.assertEqual(call[1:5], ["-q", "-fsS", "--proto", "=https"])
            self.assertEqual(call[call.index("--proto-redir") + 1], "=https")
            self.assertNotIn("--location", call)
            self.assertNotIn("-L", call)

    def test_download_redirect_is_rejected_before_contacting_other_host(self):
        self.bootstrap_tools()
        for destination in (
            "http://release-assets.githubusercontent.com/asset",
            "https://elsewhere.test/asset",
            "https://github.com@elsewhere.test/asset",
            "https://nodejs.org/asset",
        ):
            with self.subTest(destination=destination):
                self.env["TEST_REDIRECT"] = destination
                self.log.unlink(missing_ok=True)
                result = self.run_install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("allowed HTTPS release hosts", result.stderr)
                requests = [call for call in self.calls() if call[0] == "curl"]
                self.assertEqual(len(requests), 1)
                self.assertFalse(any(destination in call for call in requests))
                self.assertFalse((self.install / "tools/uv").exists())

    def test_allowed_release_redirect_loops_are_bounded(self):
        self.bootstrap_tools()
        self.env["TEST_REDIRECT"] = "https://release-assets.githubusercontent.com/asset"
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("too many", result.stderr)
        self.assertEqual(sum(call[0] == "curl" for call in self.calls()), 6)

    def test_bad_uv_checksum_stops_before_extraction(self):
        self.bootstrap_tools()
        self.env["TEST_BAD_UV_CHECKSUM"] = "1"
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("curl", [call[0] for call in self.calls()])
        self.assertNotIn("tar", [call[0] for call in self.calls()])
        self.assertFalse((self.install / "tools/uv").exists())

    def test_bad_node_checksum_stops_before_extraction_or_build(self):
        self.bootstrap_tools()
        (self.bin / "uv").symlink_to(self.bin / "fake")
        self.env["TEST_BAD_CHECKSUM"] = "1"
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("tar", [call[0] for call in self.calls()])
        self.assertNotIn("npm", [call[0] for call in self.calls()])
        self.assertFalse((self.install / "config.json").exists())
        self.assertFalse((self.install / ".install-lock").exists())

    def test_actual_node_expression_rejects_versions_below_locked_dependencies(self):
        # Resolve PATH shims before the installer runs with an isolated HOME.
        try:
            node = subprocess.check_output(
                ["node", "-p", "process.execPath"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            ).rstrip("\n")
        except (OSError, subprocess.SubprocessError, UnicodeError):
            node = None
        if not node or not os.path.isfile(node) or not os.access(node, os.X_OK):
            self.skipTest("Node is optional for the installer version-gate proof")
        self.env["TEST_ALLOW_BOOTSTRAP"] = "1"
        self.env["TEST_REAL_NODE"] = node
        self.node_fixture()
        for version, accepted in (
            ("22.22.1", False),
            ("22.22.2", True),
            ("24.14.9", False),
            ("24.15.0", True),
            ("25.0.0", False),
            ("26.0.0", True),
        ):
            with self.subTest(version=version):
                self.install = self.root / version
                self.env["TEST_NODE_VERSION"] = version
                self.log.unlink(missing_ok=True)
                result = self.run_install()
                self.assertEqual(result.returncode, 0, result.stderr)
                downloaded = any(call[0] == "curl" for call in self.calls())
                self.assertEqual(downloaded, not accepted)


class ClearDownloadsTests(unittest.TestCase):
    """CL-926: a folder goes only when every condition holds. The embedded Python of the installer."""

    TEXT = "Downloads. "

    @classmethod
    def setUpClass(cls):
        script = (REPO / "scripts/install-source.sh").read_text()
        body = script.split("<<'CLEAR_DOWNLOADS' || :\n", 1)[1].split("\nCLEAR_DOWNLOADS\n", 1)[0]
        cls.module = {"__name__": "clear_downloads"}
        exec(compile(body, "clear_downloads", "exec"), cls.module)  # noqa: S102 - our own installer

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cd-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "install"
        self.root.mkdir()
        self.left = self.make(".downloads.aB3dE6gH")

    def make(self, name, root=None):
        folder = (root or self.root) / name
        (folder / "check/plugins/own").mkdir(parents=True)
        (folder / "check/plugins/own/plugin.py").write_text("x" * 5000)
        (folder / ".made-by").write_text(f"{self.TEXT}{name}\n")
        return folder

    def clear(self, lock="held"):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.module["clear"](str(self.root), lock, self.TEXT)
        return said.getvalue()

    def stays(self, folder, why, **how):
        said = self.clear(**how)
        self.assertIn(f"Left alone: {folder} (", said)
        self.assertIn(why, said)
        self.assertIn("It can hold a copy of your data", said)
        self.assertTrue(os.path.lexists(folder))

    def test_all_six_hold_and_it_says_what_went_and_how_big_it_was(self):
        outside = self.root.parent / "of-a-person"
        outside.mkdir()
        (outside / "file").write_text("mine")
        (self.left / "link").symlink_to(outside)
        (self.left / "check/plugins/own/link").symlink_to(outside / "file")
        (self.left / "check/plugins/own").chmod(0o500)  # an own plugin can be read-only
        said = self.clear()
        self.assertRegex(said, rf"Removed .*{re.escape(str(self.left))} \(\d+ MB\)")
        self.assertEqual(os.listdir(self.root), [])
        self.assertEqual((outside / "file").read_text(), "mine")

    def test_1_only_directly_in_the_installation(self):
        deeper = self.make(".downloads.aB3dE6gH", self.root / "data")
        self.clear()
        self.assertTrue((deeper / "check/plugins/own/plugin.py").exists())

    def test_2_only_exactly_our_name(self):
        for name in (".downloads.aB3dE6gHi", ".downloads.aB3dE6g", ".downloads.aB3d-6gH", ".downloads."):
            with self.subTest(name=name):
                self.stays(self.make(name), "name")

    def test_3_never_a_link(self):
        real = self.left.rename(self.root.parent / self.left.name)
        self.left.symlink_to(real)
        self.stays(self.left, "not a folder")
        self.assertTrue((real / "check/plugins/own/plugin.py").exists())

    def test_4_only_of_the_same_user(self):
        with patch("os.getuid", return_value=os.getuid() + 1):
            self.stays(self.left, "somebody else")

    def test_5_only_with_our_mark_and_its_right_content(self):
        mark = self.left / ".made-by"
        good = mark.read_text()
        for text in ("", good[:-3], good + "x", good.replace("aB3d", "xxxx")):
            with self.subTest(text=text):
                mark.write_text(text)
                self.stays(self.left, "no mark")
        mark.unlink()
        self.stays(self.left, "no mark")  # as every older installer leaves it
        (self.root.parent / "good").write_text(good)
        mark.symlink_to(self.root.parent / "good")
        self.stays(self.left, "no mark")

    def test_6_only_while_the_run_holds_the_lock(self):
        for lock in ("unknown", ""):
            self.stays(self.left, "cannot tell", lock=lock)

    def test_never_onto_another_disk(self):
        with patch.dict(self.module, {"mounted": lambda _path: True}):
            self.stays(self.left, "another disk")
        real = os.lstat
        inside = str(self.left / "check/plugins/own/plugin.py")

        def elsewhere(path, **how):
            found = real(path, **how)
            if str(path) != inside:
                return found
            return SimpleNamespace(st_dev=found.st_dev + 1, st_mode=found.st_mode, st_blocks=8)

        with patch.object(os, "lstat", elsewhere):
            self.stays(self.left, "another disk")
        self.assertTrue(Path(inside).exists())

    def test_an_error_is_said_and_the_next_run_goes_on_with_the_rest(self):
        other = self.make(".downloads.zzzzzzzz")
        real = shutil.rmtree
        refuse = lambda path: real(path) if str(other) in str(path) else self.denied()  # noqa: E731
        with patch("shutil.rmtree", refuse):
            self.stays(self.left, "Permission denied")
        self.assertFalse(other.exists())
        self.assertTrue((self.left / ".made-by").exists())
        self.assertIn("Removed", self.clear())

    def denied(self):
        raise PermissionError(errno.EACCES, "Permission denied")


class DarwinProbeTests(unittest.TestCase):
    """Run the installer's embedded Python against fake sockets and parsers."""

    @classmethod
    def setUpClass(cls):
        cls.script = (REPO / "scripts/install-source.sh").read_text()
        body = cls.script.split("<<'MAC_PROBE'\n", 1)[1].split("\nMAC_PROBE\n", 1)[0]

        class EmbeddedProbe(importlib.abc.SourceLoader):
            def get_filename(self, fullname):
                return "installer_probe.py"

            def get_data(self, path):
                return body.encode()

        spec = importlib.util.spec_from_loader("installer_probe", EmbeddedProbe())
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.probe = staticmethod(module.probe)

    def setUp(self):
        self.root = Path("install")
        def fake(target, **options):
            active = patch(target, **options)
            self.addCleanup(active.stop)
            return active.start()

        self.client = fake("socket.socket").return_value.__enter__.return_value
        self.client.connect.side_effect = ConnectionRefusedError(errno.ECONNREFUSED, "")
        self.help = fake("subprocess.run")
        self.help.return_value.returncode = 0
        self.help.return_value.stdout = b"check-stopped\n  --check-ownership   inspect"
        self.present = fake("pathlib.Path.is_file", return_value=True)
        self.markers = {".service-command.lock"}
        fake("os.path.lexists", side_effect=lambda path: str(path.relative_to(self.root)) in self.markers)

    def test_only_the_installed_parser_selects_the_option_even_after_a_reinstall(self):
        self.assertEqual(self.probe(self.root, False, False), "crewhub-socket-ok ownership")
        self.assertEqual(self.help.call_args.args[0][-3:], ["service", "check-stopped", "--help"])
        self.help.return_value.stdout = b"check-stopped"
        self.assertEqual(self.probe(self.root, False, True), "crewhub-socket-ok legacy")
        self.help.return_value.stdout = b""
        with self.assertRaisesRegex(SystemExit, "newer reviewed revision"):
            self.probe(self.root, False, True)

    def assert_legacy_upgrade(self, requested):
        try:
            result = self.probe(self.root, requested, True)
        except SystemExit as exc:
            self.fail(f"stopped upgrade refused: {exc}")
        self.assertEqual(result, "crewhub-socket-ok legacy")

    def test_upgrade_with_an_ordinary_log_uses_the_installed_stopped_check(self):
        self.help.return_value.stdout = b"check-stopped"
        self.markers.add("logs/service.log")
        self.assert_legacy_upgrade(requested=True)
        self.assertIn("'crewhub-socket-ok legacy'|'crewhub-socket-ok foreground') verify_service=no", self.script)
        legacy = self.script.split("# Retain the preflight", 1)[1].split("fi # Darwin ownership", 1)[0]
        self.assertIn('"$python_bin" "$install_dir/source/clients/source_runtime.py" '
                      '--root "$install_dir" service check-stopped || fail', legacy)
        self.client.connect.side_effect = None
        with self.assertRaisesRegex(SystemExit, "service stop"):
            self.probe(self.root, True, True)

    def test_legacy_parser_refuses_either_smoke_marker_even_without_a_service_request(self):
        self.help.return_value.stdout = b"check-stopped"
        for marker in (".service-claim", ".service-claim.lock"):
            self.markers = {marker}
            for requested in (False, True):
                with (
                    self.subTest(marker=marker, requested=requested),
                    self.assertRaisesRegex(SystemExit, "Let the smoke check finish.*before retrying"),
                ):
                    self.probe(self.root, requested, True)
        self.help.return_value.stdout = b"check-stopped --check-ownership"
        self.assertEqual(self.probe(self.root, True, True), "crewhub-socket-ok ownership")

    def test_orphan_is_a_service_trace_even_without_a_parser(self):
        self.markers.add(".service-orphan.plist")
        self.help.return_value.stdout = b"check-stopped"
        self.assert_legacy_upgrade(requested=False)
        self.present.return_value = False
        with self.assertRaisesRegex(SystemExit, "back up"):
            self.probe(self.root, False, True)
        self.assertIn('if [ -e "$install_dir/.service-orphan.plist" ] || '
                      '[ -L "$install_dir/.service-orphan.plist" ]; then\n    verify_service=yes', self.script)

    def test_socket_proof_is_positive_only_for_missing_or_refused_sockets(self):
        for number in (errno.ENOENT, errno.ECONNREFUSED):
            self.client.connect.side_effect = OSError(number, "")
            self.assertEqual(self.probe(self.root, True, True), "crewhub-socket-ok ownership")
        self.client.connect.assert_called_with(str(self.root / "run/api"))
        self.client.connect.side_effect = PermissionError(errno.EACCES, "detail")
        with self.assertRaisesRegex(SystemExit, "Check access"):
            self.probe(self.root, True, True)
        self.client.connect.side_effect = None
        with self.assertRaisesRegex(SystemExit, "/usr/bin/python3 .* --root . service stop"):
            self.probe(self.root, True, True)

    def test_an_empty_executable_cannot_pass_by_exiting_zero(self):
        proof = self.script.split('case "$mac_probe" in\n', 1)[1].split("  esac", 1)[0]
        self.assertEqual([row.strip().split(")")[0] for row in proof.splitlines()],
                         ["'crewhub-socket-ok ownership'",
                          "'crewhub-socket-ok legacy'|'crewhub-socket-ok foreground'", "*"])
        self.assertIn("*) fail 'Repair the installed Python", proof)
        self.assertIn('mac_probe=$("$python_bin" -I -B - "$install_dir"', self.script)
        self.assertIn('ownership_proof=$(\n  "$preflight" -E -s -B', self.script)
        self.assertIn('[ "$ownership_proof" = crewhub-ownership-ok ] || fail', self.script)
        self.assertLess(self.script.index("case \"$mac_probe\""), self.script.index("npm ci"))

    def test_both_missing_and_stub_interpreters_get_recovery_instructions(self):
        self.assertIn('proof=$(/usr/bin/python3 -I -B -c \'print("crewhub-python-ok")\' '
                      '2>/dev/null) || proof=', self.script)
        self.assertIn('[ "$proof" = crewhub-python-ok ] || fail \'Run xcode-select --install, '
                      'finish installing Command Line Tools and retry.', self.script)
        self.assertIn('if [ ! -x "$python_bin" ]; then\n    require_macos_python\n'
                      '    python_bin=/usr/bin/python3', self.script)
        self.assertIn('publisher=$staged/scripts/publish_source_macos.py\n    require_macos_python', self.script)
        self.assertIn("remedy='use a newer reviewed revision and retry'\n    [ -f \"$publisher\" ]", self.script)


class PublicationTests(unittest.TestCase):
    def test_only_darwin_selects_the_exclusive_helper_and_early_service_check(self):
        script = (REPO / "scripts/install-source.sh").read_bytes()
        before, publication = script.split(b"  # Darwin publication: ", 1)
        darwin, linux = publication.split(b"\n  else\n", 1)
        self.assertIn(b'if [ "$os" = darwin ]; then', darwin)
        self.assertIn(b'publish_source_macos.py', darwin)
        self.assertIn(b'"$publisher" "$staged" "$install_dir/source" || fail', darwin)
        self.assertNotIn(b"mv ", darwin)
        move, after = linux.split(b"  fi # Darwin publication\n", 1)
        common, ownership = after.split(b"# Darwin ownership: ", 1)
        checks, rest = ownership.split(b"\nelse\n# Retain the preflight", 1)
        self.assertIn(b'if [ "$os" = darwin ]', checks)
        self.assertIn(b"service check-stopped --check-ownership", checks)
        self.assertIn(b"preflight=/usr/bin/python3", checks)
        self.assertNotIn(b"npm ci", before + common)
        legacy, build = rest.split(b"fi # Darwin ownership\n", 1)
        self.assertIn(b"npm ci", build)
        # Strip only the Darwin-specific blocks, including the guard around
        # the unchanged Linux socket probe. Pin every byte on that path.
        start, tools = before.split(b"# Darwin tools: ", 1)
        helper, before_git = tools.split(b"# End Darwin tools\n", 1)
        self.assertIn(b'\nif [ "$os" = darwin ]; then\nrequire_macos_python()', helper)
        self.assertTrue(helper.endswith(b"}\nfi\n"))
        before = start + before_git
        guard = (b"# Darwin already probed this socket with the selected interpreter.\n"
                 b'if [ "$os" != darwin ]; then\n')
        self.assertTrue(build.startswith(guard))
        socket_check, rest = build[len(guard):].split(b"fi # End socket selection\n", 1)
        build = socket_check + rest
        original = before + move + common + legacy.split(b"\n", 1)[1] + build
        self.assertEqual(
            hashlib.sha256(original).hexdigest(),
            "78840bc3207794a1eff1f8f12d42c63fdec9bf093af9f1bb59a08572da4bc8fb",
        )


class SourceFetchTests(unittest.TestCase):
    """The checkout and --service choices, with shell stand-ins and no build."""

    commit = "1" * 40

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ci-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.install = self.root / "install"
        self.calls = self.root / "calls"
        programs = {
            # git init --quiet DIR; git -C DIR ... (fetch, checkout, rev-parse, status)
            "git": """
printf '%s\\n' "$*" >> "$TEST_CALLS"
case "$1" in
  init) exec mkdir -p "$3/.git" ;;
  -C) case " $* " in *" fetch "*) [ -z "${TEST_FETCH_FAIL:-}" ] || exit 128 ;; esac
      [ "$3" != rev-parse ] || printf '%s\\n' "$TEST_COMMIT"
      [ "$3" != status ] || { [ -z "${TEST_STATUS_FAIL:-}" ] || exit 128; printf '%s' "${TEST_STATUS:-}"; } ;;
  *) exit 7 ;;
esac
""",
            # No uv on PATH: its download is where these runs stop, before any build.
            "curl": "exit 22",
            "uname": 'case "$1" in -s) echo "${TEST_OS:-Linux}" ;; *) echo x86_64 ;; esac',
        }
        for name, body in programs.items():
            (self.bin / name).write_text("#!/bin/sh\n" + body)
            (self.bin / name).chmod(0o700)
        for name in (
            "tar",
            "sha256sum",
            "shasum",
            "mkdir",
            "mktemp",
            "wc",
            "tr",
            "rm",
            "rmdir",
            "mv",
        ):
            found = shutil.which(name)
            if found:
                (self.bin / name).symlink_to(found)
        self.env = {
            "HOME": str(self.root),
            "PATH": str(self.bin),
            "TEST_CALLS": str(self.calls),
            "TEST_COMMIT": self.commit,
        }

    def run_install(self, *args, **env):
        return subprocess.run(
            [
                "/bin/bash",
                str(REPO / "scripts/install-source.sh"),
                "--dir",
                str(self.install),
                *args,
            ],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_interrupted_commit_fetch_publishes_no_partial_checkout(self):
        # With no source/ left behind, a rerun takes the fresh-fetch path again
        # instead of refusing a checkout that never reached the commit.
        failed = self.run_install(
            "--commit", self.commit, "--no-start", TEST_FETCH_FAIL="1"
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(" fetch ", self.calls.read_text())
        self.assertFalse((self.install / "source").exists())
        self.assertEqual(list(self.install.glob(".downloads.*")), [])
        self.assertFalse((self.install / ".install-lock").exists())

    def assert_download_not_published(self, **env):
        result = self.run_install("--commit", self.commit, "--no-start", **env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("downloaded source", result.stderr)
        self.assertFalse((self.install / "source").exists())

    def test_dirty_download_is_never_published(self):
        self.assert_download_not_published(TEST_STATUS=" M clients/x.py")

    def test_failed_status_is_not_taken_for_a_clean_download(self):
        self.assert_download_not_published(TEST_STATUS_FAIL="1")

    def test_directory_appearing_at_the_target_is_never_taken_for_the_checkout(self):
        # A source/ made between the last check and mv: mv moves INTO it.
        (self.bin / "mv").unlink()
        (self.bin / "mv").write_text(
            "#!/bin/sh\n"
            '[ -e "$0.raced" ] || { : > "$0.raced"; mkdir "$2" && printf x > "$2/theirs"; }\n'
            "exec " + shutil.which("mv") + ' "$@"\n'
        )
        (self.bin / "mv").chmod(0o700)
        result = self.run_install("--commit", self.commit, "--no-start")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not published, nothing was replaced", result.stderr)
        # The competing directory holds only its own file afterwards.
        self.assertEqual(os.listdir(self.install / "source"), ["theirs"])
        self.assertEqual((self.install / "source/theirs").read_text(), "x")

    def test_service_never_builds_a_moving_branch(self):
        result = self.run_install("--service", TEST_OS="Darwin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "--service needs --commit with a full SHA for a new", result.stderr
        )
        self.assertFalse(self.install.exists())
        # An existing checkout is no way around the --ref refusal.
        (self.install / "source/.git").mkdir(parents=True)
        result = self.run_install("--service", "--ref", "develop", TEST_OS="Darwin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not --ref", result.stderr)
        self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
