"""The LAB bundle's extra options of `serve` (CL-401). THIS FILE IS NOT IN A RELEASE: only
`build-sidecar.sh --kind lab` freezes it into the sidecar (crewhub-sidecar.spec); entry.py imports it by
name when it is there and otherwise does not know any option of it, so a release answers
`serve --trust-program ...` with argparse's exit 2. apps/desktop/scripts/release-needles.txt makes the
release search require the option's name and its old environment spelling ABSENT from a release.

`--claude-release-base / --claude-release-key / --claude-release-team-id / --claude-release-codesign`
(CL-248 Q2, the coordinator): the lab hands over a STUB release server of "Install Claude Code": a loopback base URL,
the lab's own (throwaway) public key, a Team ID and a stub of `codesign`, all four or none. They are put
where `domain/claude_install` reads its release (`configure`), in this process only: no setting, no
environment value. A release holds none of these names (release-needles.txt) and the real constants
(`downloads.claude.ai`, the vendor's key, the pinned Team ID) stay in the code a release runs.

`--trust-program claude=<absolute plain path>`: the lab shell (its `lab` build) hands over a STUB so the
trust step's Terminal file runs the stub instead of the person's real `claude`. It is read in this process
only, put where the API's trust step reads it, and nowhere else: no setting, no environment value."""

import argparse
import os
import re
import stat

PATTERN = re.compile(r"claude=(/[A-Za-z0-9._/@+-]{1,199})")
PLAIN_PATH = re.compile(r"/[A-Za-z0-9._/@+-]{1,199}")
RELEASE_BASE = re.compile(r"http://(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}(?:/[A-Za-z0-9._/@+-]{0,100})?")
TEAM_ID = re.compile(r"[A-Z0-9]{10}")
KEY_MAX = 16 * 1024


def trust_program(text: str) -> str:
    if text == "":  # argparse runs a string default through the type: absent stays empty
        return ""
    found = PATTERN.fullmatch(text)
    if found is None or ".." in found.group(1).split("/"):
        raise argparse.ArgumentTypeError("--trust-program is claude=<absolute plain path>")
    return found.group(1)


def release_base(text: str) -> str:
    """A loopback http base only (the lab's own stub server): never another host."""
    if text == "":
        return ""
    if RELEASE_BASE.fullmatch(text) is None or ".." in text.split("/"):
        raise argparse.ArgumentTypeError("--claude-release-base is http://127.0.0.1:<port>[/path] or http://[::1]:<port>[/path]")
    return text.rstrip("/")


def plain_path(text: str) -> str:
    if text == "":
        return ""
    if PLAIN_PATH.fullmatch(text) is None or ".." in text.split("/"):
        raise argparse.ArgumentTypeError("a lab stub path is an absolute plain path")
    return text


def team_id(text: str) -> str:
    if text != "" and TEAM_ID.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(
            "--claude-release-team-id is ten capital letters or digits"
        )
    return text


def add_serve_options(serve: argparse.ArgumentParser) -> None:
    serve.add_argument("--trust-program", type=trust_program, default="")
    serve.add_argument("--claude-release-base", type=release_base, default="")
    serve.add_argument("--claude-release-key", type=plain_path, default="")
    serve.add_argument("--claude-release-team-id", type=team_id, default="")
    serve.add_argument("--claude-release-codesign", type=plain_path, default="")


LAB_FILE_REFUSAL = "a --claude-release-* file is not a plain file of this user inside the lab home"


def lab_file(path: str, *, executable: bool, limit: int | None = None) -> int:
    """Open a lab file: it must lie INSIDE the lab home (HOME: the lab's guard made it a throwaway
    folder), and EVERY component below the home must be a plain folder or the plain file itself, never
    a link (lstat on each, the last one opened with O_NOFOLLOW); the file is a regular file of this
    user, executable when it is to be run, and not bigger than `limit`. Anything else is a fixed
    refusal that names no value. Returns an open descriptor (the caller closes it)."""
    home = os.environ.get("HOME", "")
    if not home.startswith("/") or not path.startswith(home.rstrip("/") + "/"):
        raise SystemExit(LAB_FILE_REFUSAL)
    current = home.rstrip("/")
    parts = path[len(current) + 1 :].split("/")
    for part in parts[:-1]:
        current += "/" + part
        try:
            info = os.lstat(current)
        except OSError:
            raise SystemExit(LAB_FILE_REFUSAL) from None
        if not stat.S_ISDIR(info.st_mode):  # a link or a file where a folder must be
            raise SystemExit(LAB_FILE_REFUSAL)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise SystemExit(LAB_FILE_REFUSAL) from None
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or (executable and not info.st_mode & stat.S_IXUSR)
        or (limit is not None and info.st_size > limit)
    ):
        os.close(fd)
        raise SystemExit(LAB_FILE_REFUSAL)
    return fd


def read_key(path: str) -> str:
    """The lab's public key file, judged by `lab_file`."""
    fd = lab_file(path, executable=False, limit=KEY_MAX)
    try:
        return os.read(fd, KEY_MAX + 1).decode("ascii")
    finally:
        os.close(fd)


def apply_serve(args: argparse.Namespace) -> None:
    if args.trust_program:
        from crewhub_loops.domain import desktop_trust

        desktop_trust.WORD_OVERRIDES["claude"] = args.trust_program
    given = [
        getattr(args, name, "")
        for name in (
            "claude_release_base",
            "claude_release_key",
            "claude_release_team_id",
            "claude_release_codesign",
        )
    ]
    if any(given):
        if not all(given):  # all four or none: a half stub release is refused, never run
            raise SystemExit("the --claude-release-* options are given together, all four")
        from crewhub_loops.domain import claude_install, openpgp_verify

        os.close(lab_file(given[3], executable=True))  # the codesign stub: a plain executable of the lab, no link
        key = read_key(given[1])
        claude_install.configure(
            claude_install.Release(
                base=given[0],
                key_asc=key,
                fingerprint=openpgp_verify.key_fingerprint(key),
                team_id=given[2],
                codesign=given[3],
            )
        )
