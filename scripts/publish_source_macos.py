"""Publish the staged macOS checkout only if its destination is still absent."""

import errno
import os
import sys

RENAME_EXCL = 0x00000004  # macOS SDK, sys/stdio.h


def refuse(reason):
    print(f"crewhub: {reason}", file=sys.stderr)
    return 1


def rename_failed(error):
    # Never print an exception or an OS message that could include either path.
    code = errno.errorcode.get(error, f"errno {error}") if isinstance(error, int) else "no errno"
    if error in (errno.EEXIST, errno.ENOTEMPTY):
        return refuse(
            f"Nothing was replaced ({code}), so inspect the checkout that appeared "
            "during download before retrying."
        )
    if error in (errno.ENOTSUP, errno.EOPNOTSUPP):
        return refuse(
            f"This filesystem rejected renamex_np ({code}), so choose --dir on a "
            "filesystem that supports exclusive rename."
        )
    if error == errno.EXDEV:
        return refuse(
            "The checkout cannot cross volumes (EXDEV), so choose --dir on a single volume."
        )
    return refuse(
        f"The exclusive rename call failed ({code}), so check the installation directory's "
        "permissions and free space before retrying."
    )


def main(argv):
    if len(argv) != 2:
        return refuse("Pass a source and a destination to publish the checkout.")
    try:
        import ctypes

        lib = ctypes.CDLL(None, use_errno=True)
        rename = getattr(lib, "renamex_np", None)
    except (ImportError, OSError, AttributeError):
        rename = None
    if rename is None:
        return refuse(
            "This system cannot load renamex_np, so update macOS and its Command Line Tools "
            "before retrying."
        )

    # A separate existence check followed by a plain rename could replace a new directory.
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    try:
        result = rename(os.fsencode(argv[0]), os.fsencode(argv[1]), RENAME_EXCL)
    except OSError as exc:
        return rename_failed(exc.errno)
    except (ctypes.ArgumentError, ValueError):
        return rename_failed(None)
    if result == 0:
        return 0
    return rename_failed(ctypes.get_errno())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
