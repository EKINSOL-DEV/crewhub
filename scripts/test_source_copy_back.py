"""The guides' commands that put a copy of the database back, run as they stand there.

They set the database of today aside and lose nothing of it. The sentence of the server holds the
same command; services/api/tests/test_migration_copy.py keeps the two equal.
Run with: python3 -m unittest discover -s scripts -p test_source_copy_back.py
"""

import contextlib
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"
COPY = "before-1-migration-1-to-2-20261220T101000Z.db"
HOMES = ("~/.local/share/crewhub-source/data", "YOUR_CHL_STATE_HOME")


class CopyBackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cb-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "data"
        self.state = self.home / "state"
        (self.state / "backup").mkdir(parents=True)
        for folder in (self.state / "backup", self.home):  # after `--after-backup` it stands there
            with contextlib.closing(sqlite3.connect(folder / COPY)) as db, db:
                db.execute("CREATE TABLE work (what)")
        (self.home / "crewhub-before-20261220-101000.db").touch()
        # After a crash: the last work stands only in the -wal.
        live = self.home / "live.db"
        with contextlib.closing(sqlite3.connect(live)) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("CREATE TABLE work (what)")
            db.execute("INSERT INTO work VALUES ('of today')")
            db.commit()
            ends = ("", "-wal", "-shm")
            self.today = {f"crewhub.db{e}": Path(f"{live}{e}").read_bytes() for e in ends}
        for name, content in self.today.items():
            (self.state / name).write_bytes(content)

    def commands(self):
        for name in ("install-source.md", "compose.md"):
            text = (DOCS / name).read_text(encoding="utf-8")
            for block in re.findall(r"```sh\n(.*?)```", text, re.DOTALL):
                if "COPY.db" in block:
                    for home in HOMES:
                        block = block.replace(home, str(self.home))
                    yield name, block.replace("COPY.db", COPY)

    def run_in_shell(self, command, path="/usr/bin:/bin"):
        ask = ["/bin/bash", "-c", command]
        return subprocess.run(ask, env={"PATH": path}, capture_output=True, check=False).returncode

    def test_the_database_of_today_is_set_aside_whole(self):
        guides = [name for name, _ in self.commands()]
        self.assertEqual(guides, ["install-source.md"] * 2 + ["compose.md"])
        for which, name in enumerate(guides):
            with self.subTest(guide=name, which=which):
                self.setUp()  # a new home
                _, command = list(self.commands())[which]
                self.assertEqual(self.run_in_shell(command), 0)
                (aside,) = self.state.glob("set-aside-*")
                self.assertEqual(aside.stat().st_mode & 0o777, 0o700)
                self.assertEqual({p.name: p.read_bytes() for p in aside.iterdir()}, self.today)
                self.assertEqual([p.name for p in self.state.glob("crewhub.db*")], ["crewhub.db"])
                for place, rows in ((self.state, 0), (aside, 1)):
                    with contextlib.closing(sqlite3.connect(place / "crewhub.db")) as db:
                        count = db.execute("SELECT count(*) FROM work").fetchone()[0]
                    self.assertEqual(count, rows)

    def test_without_a_folder_to_set_it_aside_nothing_moves(self):
        refuses = self.home / "bin"
        refuses.mkdir()
        (refuses / "mkdir").write_text("#!/bin/sh\nexit 1\n")
        (refuses / "mkdir").chmod(0o700)
        for name, command in self.commands():
            with self.subTest(guide=name):
                self.assertNotEqual(self.run_in_shell(command, f"{refuses}:/usr/bin:/bin"), 0)
                self.assertEqual({n: (self.state / n).read_bytes() for n in self.today}, self.today)

    def test_stopped_halfway_the_guides_say_how_nothing_is_lost(self):
        """Killed after each file. The last work stands in the -wal, which is then not beside it."""
        real = "/usr/bin/mv" if Path("/usr/bin/mv").exists() else "/bin/mv"
        for which in range(3):
            for moved in (1, 2, 3):
                with self.subTest(guide=which, moved=moved):
                    self.setUp()
                    fake = self.home / "bin"
                    fake.mkdir()
                    count = f'echo >> "{fake}/n"; [ $(wc -l < "{fake}/n") -lt {moved} ] || kill -9 $PPID'
                    (fake / "mv").write_text(f'#!/bin/sh\n{real} "$@"\n{count}\n')
                    (fake / "mv").chmod(0o700)
                    name, command = list(self.commands())[which]
                    self.assertNotEqual(self.run_in_shell(command, f"{fake}:/usr/bin:/bin"), 0)
                    said = " ".join((DOCS / name).read_text(encoding="utf-8").split())
                    advice = "do not give these commands again: move the files in `set-aside-<time>` back"
                    self.assertEqual(said.count(advice), 2 if name == "install-source.md" else 1)
                    (aside,) = self.state.glob("set-aside-*")
                    self.assertEqual(len(list(aside.iterdir())), moved)
                    for file in list(aside.iterdir()):
                        file.rename(self.state / file.name)
                    self.assertEqual({n: (self.state / n).read_bytes() for n in self.today}, self.today)
                    with contextlib.closing(sqlite3.connect(self.state / "crewhub.db")) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM work").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()
