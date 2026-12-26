"""CL-926: `crewhub go-back`: one command, or the reason why not.

Run with: python3 -m unittest discover -s scripts -p test_source_back.py
"""

import contextlib
import fcntl
import hashlib
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients"))

import source_back
import source_runtime
import source_versions
from source_errors import Refused
from source_files import in_use
from source_own import list_files

FIRST = "CREATE TABLE p_notes_notes (id TEXT);"


class GoBackTests(unittest.TestCase):
    """The old version knows database 2 and one step of the plugin `notes`; the new one more."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sb-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "a folder"
        (self.root / "data/state/backup").mkdir(parents=True)
        self.old, self.new = self.version("old", 2, 1), self.version("new", 3, 2)
        (self.root / "source").symlink_to("versions/new")
        self.database = self.root / "data/state/crewhub.db"
        self.fill(self.database, 2, 1)
        self.write(self.root / "config.json", '{"owner": "me", "port": 8080}')

    def version(self, name, core, steps):
        folder = self.root / "versions" / name
        for i in range(core):
            self.write(folder / source_back.CORE / f"{i + 1:03d}_x.sql", "")
        for i in range(steps):
            text = FIRST if i == 0 else "ALTER TABLE p_notes_notes ADD COLUMN more;"
            self.write(folder / f"plugins/notes/migrations/{i + 1:03d}_x.sql", text)
        self.write(folder / "plugins/ours/plugin.py", name)  # ours: always different
        list_files(folder, set())
        self.write(folder / source_versions.MARK, ("a" if name == "old" else "b") * 40 + "\n")
        return folder

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def fill(self, path, core, steps, plugin="notes"):
        digest = hashlib.sha256()
        for number, file in source_back.files_of(self.new / "plugins/notes/migrations")[:steps]:
            digest.update(f"{number}:".encode() + file.read_bytes())
        path.unlink(missing_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA journal_mode = WAL")  # as the real one: a careless look leaves files
            db.execute(f"PRAGMA user_version = {core}")
            db.execute("CREATE TABLE plugin_schema (plugin_id, version, checksum)")
            row = (plugin, steps, digest.hexdigest())
            db.execute("INSERT INTO plugin_schema VALUES (?, ?, ?)", row)

    def go(self, *argv):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(source_back.main(self.root, list(argv)), 0)
        return said.getvalue()

    def refused(self, *argv):
        before = {p: p.read_bytes() for p in sorted(self.root.rglob("*")) if p.is_file()}
        with self.assertRaises(Refused) as caught:
            self.go(*argv)
        now = {p: p.read_bytes() for p in sorted(self.root.rglob("*")) if p.is_file()}
        self.assertEqual((now, os.readlink(self.root / "source")), (before, "versions/new"))
        return str(caught.exception)

    def test_one_command_after_it_said_what_it_costs(self):
        self.assertIn("go-back old", self.go())
        self.write(self.new / "plugins/mine/plugin.py", "x")
        said = self.go("old")
        self.assertIn("Nothing was changed yet", said)
        self.assertIn(f"They stay in {self.new}", said)
        self.assertIn("    plugins/mine\n", said)
        self.assertNotIn("plugins/ours", said)
        self.assertIn("data/uploads", said)
        self.assertEqual(os.readlink(self.root / "source"), "versions/new")
        self.assertIn(f"{self.new}/scripts/install-source.sh' --dir", self.go("old", "--yes"))
        self.assertEqual(os.readlink(self.root / "source"), "versions/old")
        self.assertTrue((self.new / "plugins/mine/plugin.py").is_file())
        self.go("new", "--yes")
        self.assertEqual(os.readlink(self.root / "source"), "versions/new")

    def test_a_newer_database_or_plugin_is_refused_with_the_copies_that_do_fit(self):
        backup = self.root / "data/state/backup"
        names = [f"before-1-migration-2-to-3-20261220T10{m}00Z.db" for m in ("30", "10")]
        for name in names:
            self.fill(backup / name, 2, 1)
        self.fill(backup / "kept-1-before-1-migration-3-to-4-20261221T100000Z.db", 3, 1)
        for core, steps, why in ((3, 1, "version 3, it knows 2"), (2, 2, "notes is at version 2, it knows 1")):
            with self.subTest(core=core, steps=steps):
                self.fill(self.database, core, steps)
                said = self.refused("old", "--yes")
                self.assertIn(why, said)
                self.assertLess(said.index(names[1]), said.index(names[0]))  # the oldest first
                self.assertIn("2026-12-20 10:10 UTC", said)
                self.assertNotIn("kept-1", said)
        for name in names:
            (backup / name).unlink()
        self.assertIn("no copy of the database left", self.refused("old", "--yes"))

    def test_the_printed_command_loses_nothing_of_today(self):
        copy = self.root / "data/state/backup/before-1-migration-2-to-3-20261220T101000Z.db"
        self.fill(copy, 2, 1)
        for beside in ((), ("-wal", "-shm")):  # after a crash the last work stands in there
            with self.subTest(beside=beside):
                self.fill(self.database, 3, 1)
                today = {"crewhub.db": self.database.read_bytes()}
                said = self.refused("old", "--yes")
                for end in beside:
                    today[f"crewhub.db{end}"] = f"last work{end}".encode()
                    self.database.with_name(f"crewhub.db{end}").write_bytes(today[f"crewhub.db{end}"])
                (line,) = [x for x in said.splitlines() if "/COPY" in x]
                self.assertNotIn("rm ", line)
                command = line.replace("/COPY", f"/{copy.name}")
                subprocess.run(["/bin/bash", "-c", command], check=True)
                (aside,) = [p for p in self.database.parent.glob("set-aside-*")]
                self.assertEqual(aside.stat().st_mode & 0o777, 0o700)
                self.assertIn(str(aside), said.replace(line, ""))  # the sentence names it too
                self.assertEqual({p.name: p.read_bytes() for p in aside.iterdir()}, today)
                self.assertEqual(self.database.read_bytes(), copy.read_bytes())
                self.assertEqual([p.name for p in self.database.parent.glob("crewhub.db*")], ["crewhub.db"])
                again = subprocess.run(["/bin/bash", "-c", command], capture_output=True, check=False)
                self.assertNotEqual(again.returncode, 0)  # twice by accident
                self.assertEqual({p.name: p.read_bytes() for p in aside.iterdir()}, today)
                aside.rename(self.root / f"seen{len(beside)}")

    def test_a_plugin_the_older_version_does_not_have_is_no_reason(self):
        self.fill(self.database, 2, 1, plugin="later")
        self.go("old", "--yes")

    def test_a_damaged_row_without_a_plugin_id_is_no_reason(self):
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            (known,) = db.execute("SELECT checksum FROM plugin_schema").fetchone()
            rows = [(None, 1, known), ("", 7, "x")]
            db.executemany("INSERT INTO plugin_schema VALUES (?, ?, ?)", rows)
        before = self.database.read_bytes()
        for said in (self.go("old"), self.go("old", "--yes")):  # it says so before it does it
            self.assertIn("2 rows do not say which plugin they are about. By", said)
            self.assertIn("some belong to: notes.", said)
            self.assertIn("old may stop at its start", said)
            (way_back,) = [x for x in said.splitlines() if x.endswith("go-back new --yes")]
            self.assertIn(f"{self.new}/clients/source_runtime.py' --root", way_back)
        self.assertEqual(os.readlink(self.root / "source"), "versions/old")
        self.assertEqual(self.database.read_bytes(), before)

    def test_without_a_damaged_row_nothing_is_said_about_one(self):
        self.assertNotIn("Look out", self.go("old"))

    def test_a_step_that_was_changed_afterwards_is_a_reason(self):
        self.write(self.old / "plugins/notes/migrations/001_x.sql", FIRST + " -- not the same")
        self.assertIn("other tables", self.refused("old", "--yes"))

    def test_it_asks_what_a_start_asks_when_the_database_is_not_there(self):
        self.write(self.root / "data/uploads/a file", "of a person")
        self.database.unlink()
        for code, words in ((7, "new is still your version"), (1, "cannot tell")):
            answer = subprocess.CompletedProcess([], code)
            with patch.object(source_runtime.subprocess, "run", return_value=answer) as asked:
                self.assertIn(words, self.refused("old", "--yes"))
                self.assertIn(words, self.refused("old"))
            self.assertEqual(asked.call_args.args[0][1:], ["-m", "crewhub_loops.has_run", "--say"])
            state = asked.call_args.kwargs["env"]["CHL_STATE_DIR"]
            self.assertEqual(state, str(self.root / "data/state"))
        answer = subprocess.CompletedProcess([], 0)  # nothing was ever here, or it was on purpose
        with patch.object(source_runtime.subprocess, "run", return_value=answer):
            self.assertIn("Now it is old", self.go("old", "--yes"))

    def test_nothing_happens_while_crewhub_runs_or_when_there_is_no_other_version(self):
        with in_use(self.root):
            self.assertIn("running", self.refused("old", "--yes"))
        lock = self.root / "data/state/.owner.lock"  # a server from before the lock on the folder
        with lock.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertIn("running", self.refused("old", "--yes"))
        self.database.write_text("no database at all" * 100)
        self.assertIn("cannot read", self.refused("old", "--yes"))
        self.assertIn("not one of", self.refused("../old", "--yes"))
        (self.old / source_versions.MARK).unlink()  # a build that was cut off
        self.assertIn("no other version", self.refused())
        today = self.root / "today"
        (today / "source").mkdir(parents=True)
        with self.assertRaisesRegex(Refused, "no other version"):
            source_back.main(today, [])
        self.assertEqual(os.listdir(today), ["source"])


if __name__ == "__main__":
    unittest.main()
