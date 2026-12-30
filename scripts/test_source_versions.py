"""CL-926: the switch between two versions, cut off before every one of its steps.

Run with: python3 -m unittest discover -s scripts -p test_source_versions.py
"""

import contextlib
import errno
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients"))

import source_update
import source_versions as sv
from source_errors import Refused

A, B, C = "a" * 40, "b" * 40, "c" * 40


class Cut(BaseException):
    """Stands for a kill: no `except OSError` and no `except Exception` sees it."""


@contextlib.contextmanager
def cut_before(step):
    """The `step`-th call that changes a name or writes to the disk never happens."""
    count = 0

    def counted(real):
        def call(*args, **kwargs):
            nonlocal count
            count += 1
            if count == step:
                raise Cut
            return real(*args, **kwargs)

        return call

    names = ("rename", "replace", "unlink", "symlink")
    with contextlib.ExitStack() as stack:
        for name in names:
            stack.enter_context(patch.object(os, name, counted(getattr(os, name))))
        for name in ("exchange", "to_disk", "write_whole"):
            stack.enter_context(patch.object(sv, name, counted(getattr(sv, name))))
        yield lambda: count


def no_exchange(*_args):
    raise OSError(errno.EINVAL, "this disk cannot do that")


class SwitchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sv-")
        self.addCleanup(temp.cleanup)
        self.base, self.made = Path(temp.name).resolve(), 0
        self.root = self.layout()

    def layout(self):
        """As it is today: `source` is the version itself, with a file of a person in it."""
        self.made += 1
        root = self.base / str(self.made)
        (root / "source/plugins/own").mkdir(parents=True)
        (root / "source/name").write_text("a")
        self.version(root, "b", B)
        return root

    def version(self, root, name, commit):
        folder = sv.versions(root) / name
        folder.mkdir()
        (folder / "name").write_text(name)
        sv.finish(folder, commit)

    def runs(self, root):
        return (root / "source/name").read_text()

    def test_over_and_back_and_over_again(self):
        sv.switch(self.root, "b", "a")
        self.assertEqual((self.runs(self.root), sv.current(self.root)), ("b", "b"))
        self.assertTrue((self.root / "versions/a/plugins/own").is_dir())
        sv.finish(self.root / "versions/a", A)
        sv.switch(self.root, "a")
        self.assertEqual(self.runs(self.root), "a")
        self.version(self.root, "c", C)
        sv.switch(self.root, "c")
        self.assertEqual(self.runs(self.root), "c")
        self.assertEqual(sorted(os.listdir(self.root)), ["source", "versions"])
        self.assertEqual(sorted(os.listdir(self.root / "versions")), ["a", "b", "c"])

    def test_cut_off_before_every_step_it_is_the_old_or_the_new_version(self):
        for first, road in ((True, None), (True, no_exchange), (False, None)):
            step, nothing = 0, 0
            while True:
                step += 1
                root = self.layout()
                if not first:
                    sv.switch(root, "b", "a")
                    self.version(root, "c", C)
                old, new, name = ("a", "b", "a") if first else ("b", "c", None)
                with self.subTest(first=first, exchange=road is None, step=step):
                    refused = patch.object(sv, "exchange", road) if road else contextlib.nullcontext()
                    done = False
                    with refused, contextlib.suppress(Cut), cut_before(step):
                        sv.switch(root, new, name)
                        done = True
                    if (root / "source").exists():
                        self.assertIn(self.runs(root), (old, new))
                    else:
                        nothing += 1
                        self.assertIsNotNone(road)  # only the second road has such a moment
                    # a second cut, in what puts it right
                    again = 0
                    while True:
                        again += 1
                        with refused, contextlib.suppress(Cut), cut_before(again):
                            sv.settle(root)
                            break
                    self.assertIn(self.runs(root), (old, new))
                    if self.runs(root) != new:
                        with refused:
                            sv.switch(root, new, name)
                    self.assertEqual(self.runs(root), new)
                    self.assertEqual((root / "versions" / old / "name").read_text(), old)
                    self.assertTrue((root / "versions/a/plugins/own").is_dir())
                    self.assertFalse((root / "versions" / sv.NOTE).exists())
                if done:
                    break
            self.assertGreater(step, 3)
            self.assertEqual(nothing > 0, road is not None)

    def test_the_next_switch_itself_puts_a_cut_off_one_right(self):
        for road in (sv.exchange, no_exchange):
            for step in range(1, 12):
                root = self.layout()
                with patch.object(sv, "exchange", road):
                    with contextlib.suppress(Cut), cut_before(step):
                        sv.switch(root, "b", "a")
                    sv.switch(root, "b", "a")
                self.assertEqual((self.runs(root), sv.current(root)), ("b", "b"))
                self.assertEqual((root / "versions/a/name").read_text(), "a")

    def test_a_half_version_a_foreign_link_or_a_taken_name_changes_nothing(self):
        half = self.root / "versions/half"
        half.mkdir()
        (half / "name").write_text("half")
        (self.root / "versions/taken").mkdir()
        for new, old in (("half", "a"), ("gone", "a"), ("../b", "a"), ("b", "taken"), ("b", None)):
            with self.subTest(new=new, old=old), self.assertRaises(Refused):
                sv.switch(self.root, new, old)
            self.assertFalse((self.root / "source").is_symlink())
        (half / sv.MARK).write_text("b" * 39)  # cut off
        self.assertIsNone(sv.complete(half))
        denied = patch.object(sv, "exchange", side_effect=OSError(errno.EACCES, "no"))
        with denied, self.assertRaises(PermissionError):  # an error, not a disk that cannot
            sv.switch(self.root, "b", "a")
        self.assertEqual(self.runs(self.root), "a")
        self.assertFalse(os.path.lexists(self.root / "versions/a"))
        (self.root / "source").rename(self.root / "elsewhere")
        (self.root / "source").symlink_to("elsewhere")
        with self.assertRaisesRegex(Refused, "did not make"):
            sv.switch(self.root, "b", "a")

    def test_a_file_of_a_person_with_the_name_of_our_link_is_in_nobodys_way(self):
        for road in (sv.exchange, no_exchange):
            root = self.layout()
            (root / ".source.new").write_text("mine")
            (root / ".source.new1").symlink_to("my/own/link")
            with patch.object(sv, "exchange", road):
                sv.switch(root, "b", "a")
            self.version(root, "c", C)
            sv.switch(root, "c")
            self.assertEqual(self.runs(root), "c")
            self.assertEqual((root / ".source.new").read_text(), "mine")
            self.assertEqual(os.readlink(root / ".source.new1"), "my/own/link")
            self.assertEqual(len(os.listdir(root)), 4)  # and `source` and `versions`

    def test_a_source_that_is_a_disk_of_its_own_stays_where_it_is(self):
        """Two disks: the update then changes the installed version itself, as it always did."""
        real, source = Path.stat, self.root / "source"

        def stat(path, **how):
            found = real(path, **how)
            if path != source:
                return found
            return SimpleNamespace(st_dev=found.st_dev + 1, st_mode=found.st_mode)

        with patch.object(Path, "stat", stat), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(source_update.plan(self.root, None, aside=False), "here")
            self.assertIn("a disk of its own", said.getvalue())
            with self.assertRaisesRegex(Refused, "a disk of its own"):
                source_update.plan(self.root, C, aside=False)
            with self.assertRaisesRegex(Refused, "cannot be moved"):
                sv.switch(self.root, "b", "a", A)
        self.assertEqual((source / "name").read_text(), "a")
        self.assertEqual([p.name for p in (self.root / "versions").iterdir()], ["b"])

    def test_the_mark_is_written_when_the_files_are_on_the_disk(self):
        """A power cut must not leave the mark beside files that never got there."""
        steps = []
        with (
            patch.object(sv, "all_to_disk", lambda folder: steps.append("files")),
            patch.object(sv, "write_whole", lambda path, text: steps.append(path.name)),
        ):
            sv.finish(self.root / "versions/b", B)
        self.assertEqual(steps, ["files", sv.MARK])

    def test_the_mark_comes_after_everything_else(self):
        folder = self.root / "versions/c"
        folder.mkdir()
        for step in (1, 2):  # the files, then the mark itself
            with contextlib.suppress(Cut), cut_before(step):
                sv.finish(folder, C)
            self.assertIsNone(sv.complete(folder))
        with patch.object(sv.ctypes, "CDLL", return_value=object()):  # a system without syncfs
            (folder / "link").symlink_to("nowhere")
            sv.finish(folder, C)
        self.assertEqual(sv.complete(folder), C)


if __name__ == "__main__":
    unittest.main()
