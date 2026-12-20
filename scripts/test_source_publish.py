"""Exercise the macOS source publication boundary with a fake C library on any host."""

import ctypes
import errno
import io
import os
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import Mock, patch

import publish_source_macos as publish


class PublishSourceTests(unittest.TestCase):
    def setUp(self):
        self.rename = Mock(return_value=0)
        library = SimpleNamespace(renamex_np=self.rename)
        loader = patch.object(ctypes, "CDLL", return_value=library)
        self.load = loader.start()
        self.addCleanup(loader.stop)
        for fallback in ("os.rename", "os.replace", "shutil.move"):
            substitute = patch(fallback)
            self.addCleanup(substitute.stop)
            self.addCleanup(substitute.start().assert_not_called)

    def call(self, *args):
        errors = io.StringIO()
        with redirect_stderr(errors):
            status = publish.main(args)
        message = errors.getvalue()
        for path in args:
            self.assertNotIn(path, message)
        return status, message

    def test_one_exclusive_rename_preserves_both_filesystem_names(self):
        names = (b"staged checkout-\xff", b"destination with spaces-\xc3\xa9")
        status, message = self.call(*(os.fsdecode(name) for name in names))
        self.assertEqual((status, message), (0, ""))
        self.load.assert_called_once_with(None, use_errno=True)
        self.assertEqual(self.rename.argtypes, [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint])
        self.assertIs(self.rename.restype, ctypes.c_int)
        self.rename.assert_called_once_with(*names, 0x00000004)

    def test_a_failed_rename_is_reported_once_and_never_retried(self):
        self.rename.return_value = -1
        for code, reason in (
            (errno.EEXIST, "Nothing was replaced"),
            (errno.ENOTSUP, "does not support exclusive rename"),
            (errno.EACCES, "EACCES"),
            (errno.EXDEV, "EXDEV"),
        ):
            get_errno = patch.object(ctypes, "get_errno", return_value=code)
            with self.subTest(code=code), get_errno as error:
                self.rename.reset_mock()
                status, message = self.call("staging-dir", "target-dir")
                self.assertNotEqual(status, 0)
                self.assertIn(reason, message)
                error.assert_called_once_with()
                self.rename.assert_called_once_with(b"staging-dir", b"target-dir", 0x00000004)

    def test_a_missing_symbol_or_library_stops_publication(self):
        self.load.side_effect = [object(), OSError("staging-dir")]
        for case in ("missing function", "loader error"):
            with self.subTest(case=case):
                status, message = self.call("staging-dir", "target-dir")
                self.assertNotEqual(status, 0)
                self.assertIn("renamex_np", message)
                self.rename.assert_not_called()

    def test_a_call_error_does_not_expose_a_path(self):
        self.rename.side_effect = OSError("target-dir")
        status, message = self.call("staging-dir", "target-dir")
        self.assertNotEqual(status, 0)
        self.assertIn("exclusive rename call failed", message)

    def test_wrong_argument_count_never_loads_the_library(self):
        for args in ((), ("staging-dir",), ("staging-dir", "target-dir", "extra-dir")):
            with self.subTest(args=args):
                status, message = self.call(*args)
                self.assertNotEqual(status, 0)
                self.assertIn("source and a destination", message)
                self.load.assert_not_called()
