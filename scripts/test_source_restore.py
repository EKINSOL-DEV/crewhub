"""CL-926: the installed version back in `source/` after a `git pull`, with the real Git.

Run with: python3 -m unittest discover -s scripts -p test_source_restore.py
"""

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients"))

import source_restore as sr
import source_versions as sv
from source_errors import LAUNCHER_END, Refused

QUIET = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    **{f"GIT_{who}_{what}": "test@example.invalid" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")},
}
A = {
    ".gitignore": ".venv/\n",
    "README.md": "one",
    "clients/start.py": "a",
    "clients/gone.py": "only in the first",
    "scripts/run.sh": "#!/bin/sh",
    "plugins/ours/plugin.py": "a",
    "was/a/folder.txt": "x",
    f"{sr.PACKAGE}/main.py": "a",
    f"{sr.PACKAGE}/db/001.sql": "a",
}
B = A | {
    "clients/start.py": "b",
    "clients/new.py": "only in the second",
    "plugins/later/plugin.py": "b",
    "was": "now a file",
    f"{sr.PACKAGE}/main.py": "b",
}
del B["clients/gone.py"], B["was/a/folder.txt"]


class Cut(BaseException):
    """Stands for a kill."""


class PutBackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One upstream for all: three commits."""
        cls.environment = patch.dict(os.environ, QUIET)
        cls.environment.start()
        cls.addClassCleanup(cls.environment.stop)
        temp = tempfile.TemporaryDirectory(prefix="sr-")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name).resolve()
        cls.upstream = cls.base / "upstream"
        cls.upstream.mkdir()
        cls.run_git(cls.upstream, "init", "-q", "-b", "develop")
        cls.first, cls.second = cls.commit(A), cls.commit(B)
        cls.third = cls.commit(B | {"README.md": "three", f"{sr.PACKAGE}/main.py": "c"})

    @staticmethod
    def run_git(folder, *args):
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    @classmethod
    def commit(cls, files):
        for entry in cls.upstream.iterdir():
            if entry.name != ".git":
                shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
        for path, text in files.items():
            (cls.upstream / path).parent.mkdir(parents=True, exist_ok=True)
            (cls.upstream / path).write_text(text)
        (cls.upstream / "scripts/run.sh").chmod(0o755)
        cls.run_git(cls.upstream, "add", "-A")
        cls.run_git(cls.upstream, "commit", "-q", "-m", "x")
        return cls.run_git(cls.upstream, "rev-parse", "HEAD")

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=self.base)) / "an installation"
        self.source = self.root / "source"
        self.source.mkdir(parents=True)
        self.run_git(self.source, "clone", "-q", str(self.upstream), ".")
        self.run_git(self.source, "reset", "-q", "--hard", self.first)
        self.run_git(self.source, "reflog", "expire", "--expire=all", "--all")
        self.run_git(self.source, "checkout", "-q", "--detach", self.first)
        self.run_git(self.source, "checkout", "-q", "develop")
        self.package(self.first)
        self.launcher(f"# installed: {self.first}\n")
        self.own = self.source / "plugins/mine/plugin.py"
        self.own.parent.mkdir()
        self.own.write_text("of a person")

    def package(self, commit):
        site = self.source / "services/api/.venv/lib/python3.13/site-packages/crewhub_loops"
        shutil.rmtree(site, ignore_errors=True)
        for path in sr.tree(self.source, commit, sr.PACKAGE):
            target = site / path.removeprefix(sr.PACKAGE + "/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(sr.git(self.source, "cat-file", "blob", f"{commit}:{path}"))
        (site / "__pycache__").mkdir()
        (site / "__pycache__/main.pyc").write_text("made by a start")

    def launcher(self, line):
        (self.root / "crewhub").write_text(f"#!/bin/sh\n{line}{LAUNCHER_END}\n")

    def pull(self, commit=None):
        self.run_git(self.source, "merge", "-q", "--ff-only", commit or self.second)

    def files(self):
        """What Git knows of in `source/`, as it stands there."""
        found = {}
        for folder, folders, names in os.walk(self.source):
            folders[:] = [f for f in folders if f not in (".git", ".venv")]
            for name in names:
                path = Path(folder, name)
                found[path.relative_to(self.source).as_posix()] = path.read_text()
        return found

    def assert_first(self, extra=None):
        self.assertEqual(self.files(), A | {"plugins/mine/plugin.py": "of a person"} | (extra or {}))
        self.assertEqual(self.run_git(self.source, "rev-parse", "HEAD"), self.first)
        self.assertEqual(self.run_git(self.source, "status", "--porcelain"), "?? plugins/mine/")
        self.assertTrue(os.access(self.source / "scripts/run.sh", os.X_OK))
        self.assertFalse((self.source / "plugins/later").exists())  # no empty plugin stays

    def test_after_one_pull_and_after_two(self):
        for pulls in ((self.second,), (self.second, self.third)):
            with self.subTest(pulls=len(pulls)):
                for commit in pulls:
                    self.pull(commit)
                self.assertEqual(sr.installed(self.root), (self.first, ""))
                self.assertEqual([], sr.put_back(self.root, self.first))
                self.assert_first()
                self.assertEqual(sr.waiting(self.root), pulls[-1])
        self.pull()  # the next pull of a person still works; now that one gets installed
        self.assertEqual([], sr.put_back(self.root, self.second))  # as after that update

    def test_each_path_inside_git_is_what_really_stands_in_the_clone(self):
        """`.git`, `.git/crewhub-fresh` and `.git-before`. The check of the release set does not see these three,
        so this holds them to what Git itself says, and to what the real switch makes of it."""

        def of_git():
            """Every folder in the clone that is a repository to Git itself: found by looking, not by name."""
            names = [p for p in self.source.iterdir() if p.is_dir()]
            ask = ["git", "rev-parse", "--resolve-git-dir"]
            return [p for p in names if subprocess.run([*ask, str(p)], capture_output=True).returncode == 0]

        self.assertEqual(self.run_git(self.source, "rev-parse", "--absolute-git-dir"), str(self.source / ".git"))
        self.assertEqual(of_git(), [sr.git_folder(self.source)])
        self.pull()
        made, replace = [], Path.replace

        def watch(path, target):
            made.append((path.parent, path.name, path.is_file()))
            return replace(path, target)

        with patch.object(Path, "replace", watch):
            sr.put_back(self.root, self.first)
        self.assertEqual(set(made), {(*of_git(), "crewhub-fresh", True)})
        self.assertFalse((self.source / ".git/crewhub-fresh").exists())

        (self.root / "versions").mkdir()
        (self.root / "versions" / sv.NOTE).write_text("")
        sv._done(self.root, self.source, None)  # the real end of a switch: the version that moved
        self.assertEqual(of_git(), [self.source / ".git-before"])
        self.assertEqual(of_git(), [sr.git_folder(self.source)])
        self.assertEqual(sr.git(self.source, "rev-parse", "HEAD").decode().strip(), self.first)

    def test_a_pinned_installation(self):
        self.run_git(self.source, "checkout", "-q", "--detach", self.second)
        sr.put_back(self.root, self.first)
        self.assert_first()
        self.assertEqual(self.run_git(self.source, "rev-parse", "develop"), self.first)

    def test_cut_off_before_every_step_the_next_run_goes_on(self):
        real, step = {}, 0
        done = False
        while not done:
            step += 1
            self.run_git(self.source, "reset", "-q", "--hard", self.second)
            count = 0

            def counted(name, count_from=step):
                def call(*args, **kwargs):
                    nonlocal count
                    count += 1
                    if count == count_from:
                        raise Cut
                    return real[name](*args, **kwargs)

                return call

            with contextlib.ExitStack() as stack:
                for owner, name in ((os, "unlink"), (os, "replace"), (os, "rmdir"), (os, "mkdir"), (sr, "git")):
                    real[name] = getattr(owner, name)
                    stack.enter_context(patch.object(owner, name, counted(name)))
                try:
                    sr.put_back(self.root, self.first)
                    done = True
                except Cut:
                    pass
            for path, text in self.files().items():  # never a half file
                if path in A or path in B:
                    self.assertIn(text, (A.get(path), B.get(path)))
            sr.put_back(self.root, self.first)
            self.assert_first()
        self.assertGreater(step, 20)

    def test_a_change_of_a_person_stops_it_and_is_named(self):
        self.pull()
        (self.source / "README.md").write_text("my own words")  # the same in both versions
        (self.source / "clients/start.py").write_text("mine")  # differs from both
        (self.source / "plugins/ours/plugin.py").unlink()  # removed by the person
        before = self.files()
        with self.assertRaises(Refused) as caught:
            sr.put_back(self.root, self.first)
        said = str(caught.exception)
        for line in ("README.md\n", "clients/start.py\n", "plugins/ours/plugin.py (removed)"):
            self.assertIn(line, said)
        self.assertNotIn("mine", said)  # their own plugin is no change of ours
        self.assertEqual(self.files(), before)
        self.assertIsNone(sr.waiting(self.root))
        (kept,) = sr.put_back(self.root, self.first, aside=True)
        self.assert_first()
        self.assertEqual((kept / "README.md").read_text(), "my own words")
        self.assertEqual((kept / "clients/start.py").read_text(), "mine")
        self.assertEqual((kept / "REMOVED.txt").read_text(), "plugins/ours/plugin.py\n")

    def own_commit(self):
        """What somebody does who keeps an own plugin in Git."""
        self.run_git(self.source, "add", "-A")
        self.run_git(self.source, "commit", "-q", "-m", "my plugin")
        return self.run_git(self.source, "rev-parse", "HEAD")

    def test_a_commit_of_a_person_is_a_change_of_a_person(self):
        """Without a pull, after a merge with the pulled version, and on a checkout without a branch."""
        for road in ("alone", "merged", "no branch"):
            with self.subTest(road=road):
                self.setUp()
                if road == "no branch":
                    self.run_git(self.source, "checkout", "-q", "--detach")
                (self.source / "README.md").write_text("my own words")
                (self.source / "clients/gone.py").unlink()
                mine = self.own_commit()
                if road == "merged":
                    self.run_git(self.source, "fetch", "-q")
                    self.run_git(self.source, "merge", "-q", "--no-edit", self.second)
                before = self.files()
                with self.assertRaises(Refused) as caught:
                    sr.put_back(self.root, self.first)
                for line in ("README.md\n", "plugins/mine/plugin.py", mine[:12]):
                    self.assertIn(line, str(caught.exception))
                self.assertNotIn("clients/start.py", str(caught.exception))  # only the pull
                self.assertEqual(self.files(), before)
                (kept,) = sr.put_back(self.root, self.first, aside=True)
                self.assertEqual((kept / "plugins/mine/plugin.py").read_text(), "of a person")
                self.assertEqual((kept / "README.md").read_text(), "my own words")
                self.assertEqual(self.files(), A)
                self.assertIn(mine, self.run_git(self.source, "rev-list", sr.PULLED))

    def test_what_was_pulled_before_keeps_a_name_in_git(self):
        mine = self.own_commit()
        sr.put_back(self.root, self.first, aside=True)
        for commit in (self.second, self.third):
            self.pull(commit)
            sr.put_back(self.root, self.first)
        named = self.run_git(self.source, "for-each-ref", "--format=%(objectname)").split()
        self.assertIn(mine, named)
        self.assertNotIn(self.second, named)  # the third holds it: no name for each pull
        self.run_git(self.source, "reflog", "expire", "--expire=now", "--all")
        self.run_git(self.source, "gc", "-q", "--prune=now")
        self.run_git(self.source, "cat-file", "-e", mine)

    def test_a_pinned_download_is_no_commit_of_a_person(self):
        """As the guide says it: only the one commit is fetched, and no branch of the origin knows it."""
        self.run_git(self.upstream, "config", "uploadpack.allowAnySHA1InWant", "true")
        for name in self.run_git(self.source, "for-each-ref", "--format=%(refname)", "refs/remotes").split():
            self.run_git(self.source, "update-ref", "-d", name)
        self.run_git(self.source, "fetch", "-q", "--depth", "1", "origin", self.second)
        self.run_git(self.source, "checkout", "-q", "--detach", "FETCH_HEAD")
        self.assertEqual(sr.put_back(self.root, self.first), [])
        self.assert_first()

    def test_a_download_of_one_commit_that_somebody_amended(self):
        """Then their commit has nothing before it either."""
        self.run_git(self.upstream, "config", "uploadpack.allowAnySHA1InWant", "true")
        shutil.rmtree(self.source / ".git")
        self.run_git(self.source, "init", "-q")
        self.run_git(self.source, "remote", "add", "origin", str(self.upstream))
        self.run_git(self.source, "fetch", "-q", "--depth", "1", "origin", self.first)
        self.run_git(self.source, "checkout", "-q", "-f", "--detach", "FETCH_HEAD")
        self.assertEqual(sr.own_commits(self.source, None, "HEAD"), ([], set()))
        (self.source / "README.md").write_text("my own words")
        self.run_git(self.source, "add", "-A")
        self.run_git(self.source, "commit", "-q", "--amend", "-m", "mine")
        mine = self.run_git(self.source, "rev-parse", "HEAD")
        files = {"README.md", "plugins/mine/plugin.py"}
        self.assertEqual(sr.own_commits(self.source, None, "HEAD"), ([mine], files))
        before = self.files()
        with self.assertRaises(Refused) as caught:
            sr.put_back(self.root, self.first)
        for line in ("README.md\n", "plugins/mine/plugin.py", mine[:12]):
            self.assertIn(line, str(caught.exception))
        self.assertEqual(self.files(), before)
        (kept,) = sr.put_back(self.root, self.first, aside=True)
        self.assertEqual((kept / "plugins/mine/plugin.py").read_text(), "of a person")

    def test_a_change_that_is_only_staged_is_kept_too(self):
        self.pull()
        (self.source / "README.md").write_text("staged")
        self.run_git(self.source, "add", "README.md")
        (self.source / "README.md").write_text("one")  # and put back in the folder
        with self.assertRaisesRegex(Refused, "README.md"):
            sr.put_back(self.root, self.first)
        (kept,) = sr.put_back(self.root, self.first, aside=True)
        self.assertEqual((kept / "STAGED/README.md").read_text(), "staged")
        self.assert_first()

    def test_cut_off_with_changes_set_aside_the_next_run_says_where_they_are(self):
        self.pull()
        (self.source / "README.md").write_text("my own words")
        seen = [sr.present(self.source, sorted({*A, *B})), {}, Cut]  # the third look is the last one
        with patch.object(sr, "present", side_effect=seen), contextlib.suppress(Cut):
            sr.put_back(self.root, self.first, aside=True)
        (kept,) = sr.put_back(self.root, self.first)
        self.assertEqual((kept / "README.md").read_text(), "my own words")
        self.assert_first()
        self.assertEqual(sr.put_back(self.root, self.first), [kept])  # as long as it stands there

    def test_git_moves_only_after_every_file_was_looked_at(self):
        self.pull()
        nothing = patch.object(sr.Path, "replace")  # a disk that says yes and does nothing
        with nothing, self.assertRaisesRegex(Refused, "not whole"):
            sr.put_back(self.root, self.first)
        self.assertEqual(self.run_git(self.source, "rev-parse", "HEAD"), self.second)
        self.assertEqual(sr.put_back(self.root, self.first), [])
        self.assert_first()

    def test_what_only_the_pull_changed_or_removed_is_no_change_of_a_person(self):
        self.pull()
        (self.source / "clients/start.py").write_text("a")  # they put the installed one back
        (self.source / "clients/new.py").unlink()  # not there in the installed one either
        sr.put_back(self.root, self.first)
        self.assert_first()

    def test_nothing_is_written_through_a_link_or_over_a_folder(self):
        outside = self.root / "elsewhere"
        shutil.copytree(self.source / "clients", outside)
        self.pull()
        shutil.rmtree(self.source / "clients")
        (self.source / "clients").symlink_to(outside)
        with self.assertRaisesRegex(Refused, "clients/start.py"):
            sr.put_back(self.root, self.first, aside=True)
        self.assertEqual((outside / "start.py").read_text(), "a")

    def test_a_file_of_a_person_in_a_folder_that_becomes_a_file_stops_it(self):
        self.pull()
        (self.source / "was").unlink()
        (self.source / "was/a").mkdir(parents=True)
        (self.source / "was/a/notes.txt").write_text("mine")
        with self.assertRaisesRegex(Refused, "    was"):
            sr.put_back(self.root, self.first, aside=True)
        self.assertEqual((self.source / "was/a/notes.txt").read_text(), "mine")

    def test_an_unfinished_merge_is_finished_by_its_owner(self):
        self.pull()
        (self.source / ".git/MERGE_HEAD").write_text(self.first)
        with self.assertRaisesRegex(Refused, "finish that first"):
            sr.put_back(self.root, self.first)

    def test_line_ends_that_git_changes_are_no_change(self):
        self.run_git(self.source, "config", "core.autocrlf", "true")
        self.run_git(self.source, "config", "core.safecrlf", "false")
        self.pull()
        (self.source / "README.md").write_bytes(b"one")
        sr.put_back(self.root, self.first)
        self.assert_first()

    def test_an_installation_from_before_the_line_is_known_by_its_program(self):
        self.launcher("")
        self.pull()
        self.assertEqual(sr.installed(self.root), (self.first, ""))
        site = self.source / "services/api/.venv/lib/python3.13/site-packages/crewhub_loops"
        (site / "more.py").write_text("x")  # half another version
        self.assertEqual(sr.installed(self.root), (None, "no version fits the installed program"))
        (site / "more.py").unlink()
        self.run_git(self.source, "checkout", "-q", "-B", "side", self.first)
        self.run_git(self.source, "commit", "-q", "--allow-empty", "-m", "the same program")
        found, why = sr.installed(self.root)
        self.assertIsNone(found)
        self.assertIn("more than one version", why)

    def test_no_guess_after_a_cut_off_update_or_a_damaged_start_command(self):
        for line, why in (("unfinished", "cut off"), ("f" * 40, "does not have")):
            self.launcher(f"# installed: {line}\n")
            self.assertIn(why, sr.installed(self.root)[1])
        note = self.source / "services/api/.venv/crewhub-commit"
        note.write_text(self.second)
        self.launcher(f"# installed: {self.first}\n")
        self.assertIn("different versions", sr.installed(self.root)[1])
        (self.root / "crewhub").write_text("")
        self.assertEqual(sr.installed(self.root)[0], None)


if __name__ == "__main__":
    unittest.main()
