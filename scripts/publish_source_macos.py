"""Publish the staged macOS checkout only if its destination is still absent."""

import errno
import os
import sys

RENAME_EXCL = 0x00000004  # macOS SDK, sys/stdio.h


def refuse(reason):
    print(f"CrewHub could not publish the source checkout. {reason}", file=sys.stderr)
    return 1


def main(argv):
    if len(argv) != 2:
        return refuse("Expected a source and a destination.")
    try:
        import ctypes

        lib = ctypes.CDLL(None, use_errno=True)
        rename = getattr(lib, "renamex_np", None)
    except (ImportError, OSError, AttributeError):
        rename = None
    if rename is None:
        return refuse("This system cannot load the exclusive rename function (renamex_np).")

    # A separate existence check followed by a plain rename could replace a new directory.
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    try:
        result = rename(os.fsencode(argv[0]), os.fsencode(argv[1]), RENAME_EXCL)
    except (ctypes.ArgumentError, OSError, ValueError):
        return refuse("The exclusive rename call failed.")
    if result == 0:
        return 0
    error = ctypes.get_errno()
    if error == errno.EEXIST:
        return refuse(
            "The source directory appeared during download. Nothing was replaced (EEXIST)."
        )
    if error in (errno.ENOTSUP, errno.EOPNOTSUPP):
        code = "ENOTSUP" if error == errno.ENOTSUP else "EOPNOTSUPP"
        return refuse(f"This file system does not support exclusive rename ({code}).")
    if error in errno.errorcode:
        return refuse(f"Exclusive rename failed ({errno.errorcode[error]}). {os.strerror(error)}.")
    return refuse(f"Exclusive rename failed (errno {error}).")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
