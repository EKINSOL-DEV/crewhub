"""CL-926: a whole update with the real installer, Git and Python steps. Only uv, npm and Node are
stand-ins. Every test looks at what a person has afterwards.

Run with: python3 -m unittest discover -s scripts -p test_source_update.py
"""

import contextlib
import json
import os
import pty
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "clients"))

import source_remove
import source_versions
from source_errors import Refused, half_updated

URL = "https://github.com/EKINSOL-DEV/crewhub.git"
QUIET = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    **{f"GIT_{who}_{what}": "test@example.invalid" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")},
}
# Git itself, with the address of the origin led to a folder: `file://`, or it copies its whole store.
GIT = """#!/bin/bash
args=()
while [ $# -gt 0 ]; do
  case "$1 ${2:-}" in "-c protocol."*|"-c http."*) shift 2; continue ;; esac
  args+=("$1"); shift
done
case " ${args[*]} " in *" remote "*) exec "$REAL_GIT" "${args[@]}" ;; esac
exec "$REAL_GIT" -c "url.file://$UPSTREAM.insteadOf=URL" "${args[@]}"
""".replace("URL", URL)
FAKE = """#!PYTHON
import json, os, pathlib, shutil, sys
tool, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
if os.environ.get('TEST_FAIL') == tool:
    sys.exit(9)
if tool == 'uv':
    env = pathlib.Path(os.environ['UV_PROJECT_ENVIRONMENT'])
    if not (env / 'bin/python').exists():
        (env / 'bin').mkdir(parents=True)
        (env / 'bin/python').symlink_to(sys.executable)
        (env / 'pyvenv.cfg').write_text('home = ' + os.path.dirname(os.path.realpath(sys.executable)))
    if '--no-editable' in args:
        site = env / ('lib/python%d.%d/site-packages/crewhub_loops' % sys.version_info[:2])
        shutil.rmtree(site, ignore_errors=True)
        shutil.copytree('src/crewhub_loops', site)
elif tool == 'npm':
    pathlib.Path('node_modules/big').mkdir(parents=True, exist_ok=True)
    if args == ['run', 'build']:
        pathlib.Path('dist').mkdir(exist_ok=True)
        words = sorted(p.name for p in pathlib.Path('../../plugins').iterdir())
        pathlib.Path('dist/index.html').write_text(pathlib.Path('name').read_text() + ' ' + ' '.join(words))
""".replace("PYTHON", sys.executable)
CHECK = """import os, sys  # knows --before-build
if 'TEST_SEEN' in os.environ:
    open(os.environ['TEST_SEEN'], 'w').write('\\n'.join(sys.argv[1:]))
sys.exit(int(os.environ.get('TEST_CHECK', '0')))
"""


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.environment = patch.dict(os.environ, QUIET)
        cls.environment.start()
        cls.addClassCleanup(cls.environment.stop)
        temp = tempfile.TemporaryDirectory(prefix="su-")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name).resolve()
        cls.bin = cls.base / "bin"
        cls.bin.mkdir()
        for name, text in {"git": GIT, "uv": FAKE, "npm": FAKE, "node": "#!/bin/sh\n", "sync": "#!/bin/sh\n"}.items():
            (cls.bin / name).write_text(text)
            (cls.bin / name).chmod(0o755)
        cls.upstream = cls.base / "upstream"
        cls.upstream.mkdir()
        cls.git(cls.upstream, "init", "-q", "-b", "develop")
        cls.git(cls.upstream, "config", "uploadpack.allowAnySHA1InWant", "true")
        cls.one = cls.release("one", {})
        cls.two = cls.release("two", {"plugins/later/plugin.py": "ours", "clients/extra.py": "two"})
        cls.three = cls.release("three", {"plugins/later/plugin.py": "ours, changed"})

    @staticmethod
    def git(folder, *args):
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    @classmethod
    def release(cls, name, more):
        for entry in cls.upstream.iterdir():
            if entry.name != ".git":
                shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
        package = "services/api/src/crewhub_loops"
        files = {
            ".gitignore": ".venv/\nnode_modules/\napps/web/dist/\n__pycache__/\n",
            "README.md": "the same",
            "apps/web/name": name,
            f"{package}/__init__.py": f"NAME = '{name}'",
            f"{package}/plugins/__init__.py": "",
            f"{package}/plugins/check.py": CHECK,
            f"{package}/db/migrations/001_x.sql": "",
            "plugins/git/plugin.py": name,
            "plugins/bundled.json": "{}",
            **more,
        }
        for path, text in files.items():
            (cls.upstream / path).parent.mkdir(parents=True, exist_ok=True)
            (cls.upstream / path).write_text(text)
        for path in [*REPO.glob("clients/source_*.py"), REPO / "scripts/install-source.sh"]:
            target = cls.upstream / path.relative_to(REPO)
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(path, target)
        cls.git(cls.upstream, "add", "-A")
        cls.git(cls.upstream, "commit", "-q", "-m", name)
        return cls.git(cls.upstream, "rev-parse", "HEAD")

    def setUp(self):
        """An installation of the first version, with a plugin of a person. Made once and copied."""
        self.at(self.one)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CHL_")} | {
            "HOME": str(self.base),
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "REAL_GIT": shutil.which("git"),
            "UPSTREAM": str(self.upstream),
        }
        made = self.base / "made"
        if not made.exists():
            self.root, self.source = made, made / "source"
            self.good(self.install("--owner", "anna", "--port", "18765", script=REPO / "scripts/install-source.sh"))
            self.assertFalse(self.source.is_symlink())
            (made / "source/plugins/mine").mkdir()
            (made / "source/plugins/mine/plugin.py").write_text("of a person")
            (made / "data/state").mkdir(parents=True)
            (made / "data/state/crewhub.db").write_text("the data")
        self.root = Path(tempfile.mkdtemp(dir=self.base)) / "an installation"
        shutil.copytree(made, self.root, symlinks=True)
        self.source = self.root / "source"
        self.own = self.source / "plugins/mine/plugin.py"

    def at(self, commit):
        """What somebody who downloads or pulls gets now."""
        self.git(self.upstream, "reset", "-q", "--hard", commit)

    def install(self, *args, script=None, **env):
        script = script or self.source / "scripts/install-source.sh"
        ask = ["/bin/bash", str(script), "--dir", str(self.root), "--no-start", *args]
        return subprocess.run(ask, env=self.env | env, capture_output=True, text=True, timeout=30, check=False)

    def good(self, done):
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("not finished", done.stderr)
        return done.stdout

    def pull(self, commit):
        self.at(commit)
        subprocess.run([str(self.bin / "git"), "-C", str(self.source), "pull", "-q", "--ff-only"], env=self.env, check=True)

    def runs(self):
        """What a start would use: the program, its web app and the plugins, all of one version."""
        program = next(self.source.glob("services/api/.venv/lib/*/site-packages/crewhub_loops/__init__.py"))
        name = program.read_text().split("'")[1]
        page = (self.source / "apps/web/dist/index.html").read_text().split()
        self.assertEqual(page[0], name)
        self.assertEqual((self.source / "plugins/git/plugin.py").read_text(), name)
        self.assertEqual((self.source / "plugins/mine/plugin.py").read_text(), "of a person")
        self.assertFalse(half_updated(self.root))
        self.assertEqual((self.root / "data/state/crewhub.db").read_text(), "the data")
        self.assertEqual(json.loads((self.root / "config.json").read_text()), {"owner": "anna", "port": 18765})
        return name

    def versions(self):
        return sorted(p.name for p in (self.root / "versions").iterdir())

    def test_a_pull_then_an_update_then_back_and_over_again(self):
        self.pull(self.two)
        said = self.good(self.install())
        self.assertEqual(self.runs(), "two")
        self.assertIn("mine", (self.source / "apps/web/dist/index.html").read_text())  # its screens too
        self.assertTrue(self.source.is_symlink())
        old, new = self.versions() if self.one[:8] in self.versions()[0] else self.versions()[::-1]
        self.assertTrue(old.endswith(self.one[:8]) and new.endswith(self.two[:8]))
        self.assertIn("1 other version stays", said)
        self.assertIn(f"crewhub' remove-version {old}\n", said)
        self.assertNotIn("only there, of yours", said)  # the own plugin came along
        for folder in (self.source, self.root / "versions" / old):
            pulled = subprocess.run(["git", "-C", str(folder), "pull"], capture_output=True, text=True, check=False)
            self.assertNotEqual(pulled.returncode, 0)
        self.assertFalse(list((self.root / "versions" / new).rglob("node_modules")))
        self.at(self.three)
        said = self.good(self.install("--update"))
        self.assertEqual(self.runs(), "three")
        self.assertIn("2 other versions stay", said)
        self.assertEqual(self.good(self.install("--update")).count("installed already"), 1)
        self.assertEqual(len(self.versions()), 3)
        go = [str(self.root / "crewhub"), "go-back"]
        listed = subprocess.run(go, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        for name in (old, new):
            self.assertIn(f"go-back {name}\n", listed.stdout)
        database = self.root / "data/state/crewhub.db"
        database.unlink()  # it is no real one
        with contextlib.closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE something (id)")
        looked = subprocess.run([*go, old], env=self.env, capture_output=True, text=True, check=False)
        self.assertIn("Nothing was changed yet", looked.stdout)
        self.assertNotIn("plugins/", looked.stdout)  # `git` is ours, and theirs is there too

    def test_the_newest_installer_updates_without_a_pull(self):
        """Also a pinned installation, and with the full commit, as the service asks for it."""
        for args in ((), ("--commit", self.two)):
            with self.subTest(args=args):
                self.setUp()
                self.at(self.two)
                self.good(self.install("--update", *args, script=REPO / "scripts/install-source.sh"))
                self.assertEqual(self.runs(), "two")
                self.assertIn("another version is installed", self.install("--commit", self.one).stderr)

    def test_whatever_fails_the_present_version_stays_whole(self):
        for how in ({"TEST_FAIL": "uv"}, {"TEST_FAIL": "npm"}, {"TEST_CHECK": "5"}):
            for pulled in (True, False):
                with self.subTest(how=how, pulled=pulled):
                    self.setUp()
                    self.pull(self.two) if pulled else self.at(self.two)
                    script = REPO / "scripts/install-source.sh"
                    done = self.install(*([] if pulled else ["--update"]), script=script, **how)
                    self.assertEqual(done.returncode, 1)
                    self.assertIn("The installed version was not replaced", done.stderr)
                    self.assertNotIn("CrewHub refuses to start", done.stderr)
                    self.assertEqual(self.runs(), "one")
                    self.assertFalse(self.source.is_symlink())
                    again = done.stderr.split("To try again:\n")[1].strip()  # as it is printed
                    done = subprocess.run(["/bin/bash", "-c", f"{again} --no-start"], env=self.env, capture_output=True, text=True, check=False)
                    self.assertIn("cannot be used to go back", self.good(done))  # the unfinished one
                    self.assertEqual(self.runs(), "two")

    def test_the_line_to_try_again_asks_for_the_same(self):
        """Taken over as it is printed. Without --ref it is another version, without --no-start it starts."""
        self.at(self.three)
        self.git(self.upstream, "branch", "-f", "next", self.two)
        (self.source / "README.md").write_text("mine")
        given = ["--replace-my-changes", "--migrate-damaged", "--leave-out", "my plugin"]
        done = self.install("--update", "--ref", "next", *given, TEST_FAIL="npm")
        self.assertEqual(done.returncode, 1)
        again = done.stderr.split("To try again:\n")[1].strip()
        seen = self.root.parent / "seen"
        ask = ["/bin/bash", "-c", again]
        done = subprocess.run(ask, env=self.env | {"TEST_SEEN": str(seen)}, capture_output=True, text=True, timeout=30, check=False)
        self.good(done)  # a start of this made-up version would fail
        self.assertEqual(self.runs(), "two")
        for option in ("--leave-out=my plugin", "--migrate-damaged"):
            self.assertIn(option, seen.read_text().splitlines())

    def test_the_installed_version_is_not_built_from_another_one_or_from_changes(self):
        """`source` was pulled or edited, and then the installed version is asked for. The commands are
        taken over as they are printed; then it works, and nothing of a person is gone."""
        ask, script = ("--update", "--commit", self.one), REPO / "scripts/install-source.sh"
        words = "The downloaded version is not the one in the source folder, or that folder has changes of your own. Nothing was changed."
        changed, unknown = self.source / "README.md", self.source / "a new file.txt"

        def commands(done):
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn(words, done.stderr)
            lines = [line for line in done.stderr.splitlines() if line.startswith("    git -C ")]
            return [subprocess.run(["/bin/bash", "-c", line], env=self.env, capture_output=True, text=True, check=False) for line in lines]

        for pulled in (False, True):
            for mine in ((), (changed,), (unknown,), (changed, unknown)):  # the own plugin is always there
                with self.subTest(pulled=pulled, mine=[p.name for p in mine]):
                    self.setUp()
                    changed, unknown = (self.source / p.name for p in (changed, unknown))
                    mine = [self.source / p.name for p in mine]
                    if pulled:
                        self.pull(self.two)
                    for file in mine:
                        file.write_text("mine")
                    done = self.install(*ask, script=script)
                    if pulled or changed in mine:
                        self.assertEqual("stash pop" in done.stderr, changed in mine)
                        self.assertEqual("    README.md\n" in done.stderr, changed in mine)
                        self.assertNotIn(unknown.name, done.stderr)
                        self.assertNotIn("plugins/mine", done.stderr)
                        for file in mine:
                            self.assertEqual(file.read_text(), "mine")
                        for step in commands(done):
                            self.assertEqual(step.returncode, 0, step.stderr)
                        done = self.install(*ask, script=script)
                    self.good(done)
                    self.assertEqual(self.runs(), "one")
                    if changed in mine:
                        self.assertEqual(changed.read_text(), "the same")
                        self.git(self.source, "stash", "pop")
                    for file in mine:
                        self.assertEqual(file.read_text(), "mine")

    def test_a_file_in_the_way_of_the_way_back_is_never_overwritten(self):
        """Theirs has the name of one that only the installed version has. A plain checkout would take
        one that .gitignore names, without a word."""
        script = REPO / "scripts/install-source.sh"
        for ignored in (False, True):
            with self.subTest(ignored=ignored):
                self.at(self.one)
                commits = []
                for change in ("with", "without"):
                    file = self.upstream / "later.txt"
                    file.write_text("ours") if change == "with" else file.unlink()
                    if ignored and change == "without":
                        (self.upstream / ".gitignore").write_text(".venv/\nnode_modules/\napps/web/dist/\nlater.txt\n")
                    self.git(self.upstream, "add", "-A")
                    self.git(self.upstream, "commit", "-q", "-m", change)
                    commits.append(self.git(self.upstream, "rev-parse", "HEAD"))
                self.at(commits[0])
                self.root = Path(tempfile.mkdtemp(dir=self.base)) / "an installation"
                self.source = self.root / "source"
                self.good(self.install(script=script))
                self.pull(commits[1])
                file = self.source / "later.txt"
                file.write_text("mine")
                back = self.install("--update", "--commit", commits[0], script=script).stderr.splitlines()[-1]
                go = {"env": self.env, "capture_output": True, "text": True, "check": False}
                refused = subprocess.run(["/bin/bash", "-c", back], **go)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("later.txt", refused.stderr)
                self.assertEqual(file.read_text(), "mine")
                file.rename(self.root / "later.txt")  # as Git says, and then it goes on
                self.assertEqual(subprocess.run(["/bin/bash", "-c", back], **go).returncode, 0)
                self.good(self.install("--update", "--commit", commits[0], script=script))
                self.assertEqual(file.read_text(), "ours")

    def test_a_change_of_a_person_stops_the_first_update(self):
        for pulled in (True, False):
            with self.subTest(pulled=pulled):
                self.setUp()
                self.pull(self.two) if pulled else self.at(self.two)
                (self.source / "README.md").write_text("mine")
                (self.source / "notes.txt").write_text("mine too")
                ask = ([] if pulled else ["--update"], {"script": REPO / "scripts/install-source.sh"})
                refused = self.install(*ask[0], **ask[1])
                self.assertEqual(refused.returncode, 1)
                self.assertIn("README.md", refused.stderr)
                self.assertIn("--replace-my-changes", refused.stderr)
                self.assertEqual((self.source / "README.md").read_text(), "mine")
                said = self.good(self.install(*ask[0], "--replace-my-changes", **ask[1]))
                self.assertEqual(self.runs(), "two")
                kept = [p for p in self.root.rglob("*") if p.is_file() and p.read_bytes() in (b"mine", b"mine too")]
                self.assertEqual(sorted({p.name for p in kept}), ["README.md", "notes.txt"])
                self.assertIn("only there, of yours: notes.txt", said)
                self.assertNotIn("the oldest without work", said)

    def test_a_plugin_with_the_name_of_a_new_one_of_ours_stops_it(self):
        self.own.parent.rename(self.source / "plugins/later")
        self.at(self.two)
        refused = self.install("--update")
        self.assertIn("same name as one of yours: later", refused.stderr)
        self.assertFalse(self.source.is_symlink())
        self.assertEqual(self.versions(), [])

    def test_a_plugin_that_somebody_committed_comes_along(self):
        self.git(self.source, "add", "-A")
        self.git(self.source, "commit", "-q", "-m", "mine")
        self.assertIn("plugins/mine/plugin.py", self.install().stderr)  # named, and nothing changed
        self.good(self.install("--replace-my-changes"))  # their commit is what comes
        self.assertEqual(self.runs(), "one")
        self.at(self.two)
        said = self.good(self.install("--update"))
        self.assertEqual(self.runs(), "two")
        self.assertIn("commits of yours in Git", said)

    def test_an_installation_that_was_cut_off_before_goes_on_without_a_way_back(self):
        launcher = self.root / "crewhub"
        launcher.write_text(launcher.read_text().replace(self.one, "unfinished"))
        self.at(self.two)
        done = self.install("--update")
        self.good(done)
        self.assertIn("no way back", done.stderr)
        self.assertEqual(self.runs(), "two")
        self.assertIn("has no mark of this installer", done.stdout)  # so it is never offered

    def remove(self, name, answer="yes"):
        """As somebody does it, on a terminal."""
        ours, theirs = pty.openpty()
        try:
            os.write(ours, f"{answer}\n".encode())
            ask = [str(self.root / "crewhub"), "remove-version", name]
            done = subprocess.run(ask, env=self.env, stdin=theirs, stdout=theirs, stderr=subprocess.PIPE, text=True, timeout=30, check=False)
            done.stdout = os.read(ours, 9999).decode()
            return done
        finally:
            os.close(ours)
            os.close(theirs)

    def crewhub(self, *args):
        ask = [str(self.root / "crewhub"), *args]
        return subprocess.run(ask, env=self.env, capture_output=True, text=True, timeout=30, check=False)

    def tell(self):
        step = [sys.executable, "-B", str(self.source / "clients/source_update.py"), "tell", str(self.root)]
        return subprocess.run(step, capture_output=True, text=True, check=True).stdout

    def three_versions(self):
        """The one that runs is the third. Their names, the oldest first."""
        for commit in (self.two, self.three):
            self.at(commit)
            self.good(self.install("--update"))
        names = [next(n for n in self.versions() if c[:8] in n) for c in (self.one, self.two, self.three)]
        os.utime(self.root / "versions" / names[0] / "services", (0, 0))
        return names

    def assert_kept(self, name, why):
        path = self.root / "versions" / name
        def files():
            return sorted(p for p in path.rglob("*") if "__pycache__" not in p.parts)

        before = files()
        refused = self.remove(name)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn(why, refused.stderr)
        self.assertIn("Nothing was", refused.stderr)
        self.assertEqual(files(), before)

    def test_the_command_that_removes_a_version_looks_again(self):
        one, two, three = self.three_versions()
        line = f"crewhub' remove-version {one}\n"
        self.assertIn(line, self.tell())
        self.assertNotIn("rm -rf", self.tell())
        self.assert_kept(three, "the version that runs")
        source_versions.switch(self.root, one)  # `go-back`, months later the old line
        self.assert_kept(one, "the version that runs")
        source_versions.switch(self.root, three)
        path = self.root / "versions" / one
        for refused in (self.remove(one, "no"), self.remove(one, ""), self.crewhub("remove-version", one)):
            self.assertEqual(refused.returncode, 1)
            self.assertIn("Nothing was removed", refused.stderr)
            self.assertTrue((path / "clients/source_back.py").exists())
        self.assertIn("needs a terminal", refused.stderr)
        gone = self.remove(one)
        self.assertEqual(gone.returncode, 0, gone.stderr)
        before, question, _ = gone.stdout.partition("Type yes to remove it: ")
        self.assertTrue(question)
        self.assertIn(str(path), before)  # what goes, and right before the question what nobody looked for
        built = " It also does not look at files you put yourself into the built web app, its packages or the Python environment. They are removed with the version."
        self.assertTrue(" ".join(before.split()).endswith("the text of a tag that you deleted, and your own hooks and settings inside .git." + built), before)
        self.assertEqual(self.versions(), sorted([two, three]))
        self.assertEqual(self.runs(), "three")
        # A run that was cut off: half of it is gone, and nothing uses it.
        (self.root / "versions" / two).rename(self.root / "versions" / f".removing-{two}")
        shutil.rmtree(self.root / "versions" / f".removing-{two}/clients")
        self.assertIn(f"{two} is half removed", self.tell())
        (self.root / "versions/.DS_Store").write_text("of the Finder")  # a file is no version
        go = self.crewhub("go-back")
        self.assertIn("no other version", go.stderr)  # half of one is none
        # Built once more under the same name: what is asked and said is about the rest only.
        shutil.copytree(self.root / "versions" / three, self.root / "versions" / two, symlinks=True)
        self.assertEqual(self.remove(two, "no").returncode, 1)
        done = self.remove(two)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("You cannot go back", done.stdout)
        self.assertNotIn("inside .git", done.stdout)  # a later version has no Git folder
        self.assertIn(built, " ".join(done.stdout.split()))
        self.assertIn(f"What was left of {two} is removed", done.stdout)
        self.assertEqual(self.versions(), sorted([".DS_Store", two, three]))
        done = self.remove(two)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.versions(), [".DS_Store", three])

    def test_a_version_is_looked_at_again_after_the_question(self):
        """The question can stand on the screen for an hour, and somebody works on."""
        one, _, _ = self.three_versions()
        file = self.root / "versions" / one / "plugins/mine-too/plugin.py"

        def answer(*_):
            file.parent.mkdir()
            file.write_text("work")
            return True

        with patch.object(source_remove, "agreed", answer), self.assertRaisesRegex(Refused, "mine-too"):
            source_remove.main(self.root, [one])
        self.assertEqual(file.read_text(), "work")

    def test_a_version_with_work_of_a_person_is_named_and_stays(self):
        one, two, _ = self.three_versions()
        works = {
            one: ["plugins/git/mine.py", ".env", "docs/dist/page.html", "README.md"],
            two: ["plugins/git/mine.py", "plugins/mine/plugin.py", "clients/dist/x.py", "README.md"],
        }
        (self.root / "versions" / one / ".git-before/info/exclude").write_text(".env\n")
        for name, paths in works.items():
            for path in paths:
                with self.subTest(name=name, path=path):
                    file = self.root / "versions" / name / path
                    before = file.read_bytes() if file.exists() else None
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("work")
                    if path == "README.md" and name == one:
                        git = ["git", "--git-dir", str(file.parent / ".git-before"), "--work-tree", str(file.parent)]
                        subprocess.run([*git, "update-index", "--skip-worktree", path], check=True)
                    top = path if path == "README.md" else path.split("/")[0]
                    self.assertIn(f"only there, of yours: {top}", self.tell())
                    self.assertNotIn(f"remove-version {name}\n", self.tell())
                    self.assert_kept(name, top)
                    file.unlink() if before is None else file.write_bytes(before)
                    for folder in (file.parent, file.parent.parent):
                        if folder.name in ("dist", "docs"):
                            folder.rmdir()
        self.assertEqual(self.remove(two).returncode, 0)

    def test_work_that_only_a_note_of_git_or_nothing_names_keeps_a_version(self):
        """A commit that no branch holds: on no branch, on one that is gone, or in no list at all."""
        one, _, _ = self.three_versions()
        path = self.root / "versions" / one
        folder = path / ".git-before"

        def git(*args):
            return self.git(path, "--git-dir", str(folder), "--work-tree", str(path), *args)

        def commit(*way):
            start = git("symbolic-ref", "--short", "HEAD")
            git("checkout", "-q", *way)
            git("commit", "-q", "--allow-empty", "-m", "of a person")
            git("checkout", "-q", start)

        def deleted():
            commit("-b", "short")
            git("branch", "-q", "-D", "short")

        def forgotten():
            deleted()
            git("reflog", "expire", "--expire=all", "--all")

        def written():
            git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "of a person")

        def closed():
            (folder / "logs/HEAD").chmod(0)

        def odd():
            (folder / "logs/HEAD").write_text("no line of Git")

        ways = {
            "on no branch": (lambda: commit("--detach"), "commits that no branch"),
            "a branch that is gone": (deleted, "commits that no branch"),
            "without its note": (forgotten, "commits that no branch"),
            "never on a branch": (written, "commits that no branch"),
            "switched off": (lambda: git("config", "core.logAllRefUpdates", "off"), "reflog"),
            "taken away": ((folder / "logs/HEAD").unlink, "reflog"),
            "of the branch": ((folder / "logs/refs/heads/develop").unlink, "reflog"),
            "nobody can read it": (closed, "reflog"),
            "not of Git": (odd, "reflog"),
            "a second folder": (lambda: git("worktree", "add", "-q", str(path.parent.parent / "second")), "second"),
        }
        aside = self.root.parent / "aside"
        shutil.copytree(path, aside, symlinks=True)
        for name, (change, why) in ways.items():
            with self.subTest(name):
                change()
                self.assert_kept(one, why)
                if why.startswith("commits"):  # what it says to type shows them
                    self.assertIn("--git-dir=.git-before fsck --no-reflogs --unreachable)", self.tell())
                    self.assertIn("unreachable commit", git("fsck", "--no-reflogs", "--unreachable"))
                self.assertNotIn(f"remove-version {one}\n", self.tell())
            if path.exists():
                shutil.rmtree(path)
            shutil.copytree(aside, path, symlinks=True)
        # What came from the origin, one commit at a time, is of nobody here.
        for number in (self.two, self.three):
            ask = [str(self.bin / "git"), "-C", str(path), "--git-dir", str(folder), "fetch", "-q", "--depth", "1"]
            subprocess.run([*ask, "origin", number], env=self.env, check=True)
            git("checkout", "-q", "--detach", number)
            git("checkout", "-q", "develop")
        done = self.remove(one)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_version_that_another_one_points_into_stays(self):
        """An own plugin of a version that stays can be a link, or hold one, to the only real one."""
        one, two, three = self.three_versions()
        folder = self.root / "versions"
        for name in (three, two):  # the one that runs, and one that only stays
            for inside in (False, True):
                with self.subTest(name=name, inside=inside):
                    link = folder / name / "plugins/linked"
                    if inside:
                        link.mkdir()
                        link /= "data"
                    link.symlink_to(folder / one / "plugins/mine")
                    self.assert_kept(one, f"{link} points into it")
                    link.unlink()
                    if inside:
                        link.parent.rmdir()
        for mode in (0o500, 0o300):
            closed = folder / one / "plugins/mine"
            closed.chmod(mode)
            refused = self.remove(one)
            closed.chmod(0o700)
            self.assertRegex(refused.stderr, f"({closed} cannot be removed|cannot look into {closed})")
            self.assertTrue((closed / "plugin.py").exists())
        # The whole folder of plugins, a link to a link, and one beside the versions.
        plugins = folder / two / "plugins"
        plugins.rename(folder / two / "plugins-before")
        plugins.symlink_to(f"../{one}/plugins")
        self.assert_kept(one, f"{plugins} points into it")
        plugins.unlink()
        (folder / two / "plugins-before").rename(plugins)
        outside = self.root.parent / "outside"
        outside.mkdir()
        (folder / one / "plugins/mine/hop").symlink_to(outside)
        shutil.copytree(folder / one / "plugins/mine", self.root.parent / "copy", symlinks=True)
        shutil.rmtree(self.own.parent)
        shutil.copytree(self.root.parent / "copy", self.own.parent, symlinks=True)  # so nothing is only in there
        deep = self.root / "data/of a person/deep/work"
        deep.parent.mkdir(parents=True)
        for link in (self.source / "plugins/hop", self.root / "work", deep):
            link.symlink_to(folder / one / "plugins/mine/hop")
            name = folder / three / "plugins/hop" if "source" in link.parts else link
            self.assert_kept(one, f"{name} points into it")
            link.unlink()
        self.assertEqual(self.remove(one).returncode, 0)

    def test_an_update_names_the_files_that_do_not_come_along(self):
        self.at(self.two)
        self.good(self.install("--update"))
        (self.source / "plugins/git/mine.py").write_text("work")
        self.at(self.three)
        done = self.install("--update")
        self.good(done)
        self.assertIn("plugins/git/mine.py", done.stderr)

    def test_a_folder_that_the_installer_did_not_make_is_never_offered(self):
        self.three_versions()
        folder = self.root / "versions"
        names = {"my-project": "not a name that the installer", "20200101-abcdef12": "was not made by the"}
        for name, why in names.items():  # also with a name like ours
            self.git(self.base, "clone", "-q", str(self.upstream), str(folder / name))
            (folder / name / ".git/info/exclude").write_text(".env\n")
            (folder / name / ".env").write_text("work")
            said = self.tell()
            self.assertIn(f"{folder / name} has no mark", said)
            self.assertNotIn(f"remove-version {name}", said)
            self.assert_kept(name, why)
        self.assertIn("2 other versions stay", said)

    def test_a_plugin_that_is_a_link_into_the_installation_comes_along(self):
        self.own.parent.rename(self.source / "my-work")
        self.own.parent.symlink_to("../my-work")
        self.at(self.two)
        self.good(self.install("--update", "--replace-my-changes"))
        self.assertEqual(self.runs(), "two")

    def test_a_link_of_somebody_else_is_refused(self):
        self.source.rename(self.root / "elsewhere")
        for to in ("elsewhere", "versions/../elsewhere"):
            (self.root / "versions").mkdir(exist_ok=True)
            self.source.unlink(missing_ok=True)
            self.source.symlink_to(to)
            self.assertIn("refusing symbolic link", self.install(script=REPO / "scripts/install-source.sh").stderr)

    def test_the_older_installer_refuses_the_new_way(self):
        """v2026.12.16.1 and the release before this one: they look for a link first."""
        self.at(self.two)
        self.good(self.install("--update"))
        before = sorted(p for p in self.root.rglob("*"))
        text = subprocess.run(["git", "-C", str(REPO), "show", "v2026.12.16.1:scripts/install-source.sh"], capture_output=True, text=True, check=False)
        if text.returncode:
            self.skipTest("this checkout does not have that release")
        script = self.root.parent / "older.sh"
        script.write_text(text.stdout)
        self.assertIn("refusing symbolic link", self.install(script=script).stderr)
        self.assertEqual(sorted(p for p in self.root.rglob("*")), before)


if __name__ == "__main__":
    unittest.main()
