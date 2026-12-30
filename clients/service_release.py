"""CL-536 slice 3: a staged release of the crewhub SERVICE: its venv, its identity, its tree hash.

A release sits in `XD/releases/<tag>/` (unpacked from the verified tarball of slice 2). Staging adds, inside it:

- `.venv/`: made by two `uv sync --locked` calls from the release's own `services/api/uv.lock`, non-editable, with the build backend
  taken from that same lock (`--group build`, `--no-build-isolation`: no unlocked build tooling is downloaded). The dependency step takes
  WHEELS ONLY (`--no-build`: no source distribution of a dependency is ever built); only the project itself is built, with the locked backend. A failed sync, an
  out-of-date lock, a missing uv, or an import that does not work REFUSES the release;
- `.venv-ok`: JSON `{"uv_lock_sha256", "release_id", "tree_sha256", "venv_sha256", "python"}`, written only after the import check
  passed: the lock the venv was made from, the release it belongs to, the hash of the release's files and the hash of the venv's
  files. The launcher refuses a release whose note does not match what is in the folder now, and whose installed `crewhub_loops`
  is not file for file the release's own source (a venv copied from another release fails);
- `.tree-sha256`: the hash of the release's files (`tree_hash`), recorded when the release was verified and staged, so the candidate
  launch (the updater's migrate step) can prove the folder is still what was verified;
- the whole release is then made READ-ONLY (`freeze`: folders 0555, files 0444 or 0555) under a 0700 `XD/releases`.

THREAT MODEL, plainly. A process of the same user that can write under `XD` is OUTSIDE this boundary: it can replace `crewhub-launch`
itself, so nothing here is a defence against it. What the checks, the read-only folders and the repeated proof guard against is an
accident or a half-done job: an updater that crashed in the middle, a half-staged folder, a folder swapped or restored from another
release. They are best-effort hygiene, not a security claim.

`RELEASE` (version, commit, date) gives the release id `<version>+<commit>`; the folder name must equal the version.
Standard library only: this file is copied beside the launcher.
"""

from __future__ import annotations


import hashlib
import json
import os
import re
import stat
import subprocess
from collections.abc import Iterable
from pathlib import Path

VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
UV_LOCK = ("services", "api", "uv.lock")
SKIP_TOP = frozenset({".venv", ".venv-ok", ".tree-sha256"})  # the staging additions at the top of a release: the one list (the uninstall uses it too)


class ReleaseRefused(RuntimeError):
    """The release cannot be used; the message is one sentence."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def parse_release(text: str) -> tuple[str, str]:
    """(version, commit) from the text of a `RELEASE` file, strictly: a line that is not `version|commit|date=<value>`, a repeated key, or a
    version or commit of the wrong shape refuses. The one parser of that file (the staged release's and the tarball's)."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        m = re.fullmatch(r"(version|commit|date)=([A-Za-z0-9._:+-]{1,64})", line)
        if not m or m.group(1) in values:
            raise ReleaseRefused("RELEASE is malformed")
        values[m.group(1)] = m.group(2)
    version, commit = values.get("version", ""), values.get("commit", "")
    if not VERSION_RE.fullmatch(version) or not COMMIT_RE.fullmatch(commit):
        raise ReleaseRefused("RELEASE is malformed")
    return version, commit


def read_release_file(release: Path) -> tuple[str, str]:
    """(version, commit) from `RELEASE`, strictly; a malformed file refuses."""
    try:
        text = (release / "RELEASE").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ReleaseRefused("the release has no readable RELEASE file") from None
    return parse_release(text)


def release_id(release: Path) -> str:
    version, commit = read_release_file(release)
    if release.name != version:
        raise ReleaseRefused("the release folder's name is not the version in RELEASE")
    return f"{version}+{commit}"


def file_row(rel: str, mode: int, digest: str) -> str:
    """One row of a release hash for a plain file: path, executable bit (of the st_mode), content sha256."""
    return f"{rel}\0{mode & 0o111 != 0}\0{digest}\n"


def link_row(rel: str, target: str) -> str:
    """One row of the venv hash for a link: path and target."""
    return f"{rel}\0link\0{target}\n"


def rows_digest(rows: Iterable[tuple[str, str]]) -> str:
    """sha256 over the rows `(rel, row)` in sorted order. `tree_hash`, `venv_hash` and the uninstall's `release_digests` all end here."""
    digest = hashlib.sha256()
    for _, row in sorted(rows):
        digest.update(row.encode())
    return digest.hexdigest()


def tree_hash(release: Path) -> str:
    """sha256 over every file of the release except the staging additions: path, executable bit, content. A link or any
    other kind of file refuses (a release holds none)."""
    entries: list[tuple[str, Path]] = []
    for here, dirs, files in os.walk(release, followlinks=False):
        rel = Path(here).relative_to(release)
        if rel == Path("."):
            dirs[:] = [d for d in dirs if d not in SKIP_TOP]
            files = [f for f in files if f not in SKIP_TOP]
        for name in dirs:
            if (Path(here) / name).is_symlink():
                raise ReleaseRefused("the release holds a link")
        for name in files:
            entries.append(((rel / name).as_posix(), Path(here) / name))
    rows: list[tuple[str, str]] = []
    for rel_name, path in sorted(entries):
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise ReleaseRefused("the release holds something that is not a plain file")
        rows.append((rel_name, file_row(rel_name, info.st_mode, sha256_file(path))))
    return rows_digest(rows)


def venv_hash(venv: Path) -> str:
    """sha256 over the venv's files (content and executable bit) and its links (their targets), in sorted order."""
    found: list[tuple[str, Path]] = []
    for here, dirs, files in os.walk(venv, followlinks=False):
        for name in dirs + files:
            path = Path(here) / name
            if path.is_symlink() or name in files:
                found.append((path.relative_to(venv).as_posix(), path))
    rows: list[tuple[str, str]] = []
    for rel_name, path in sorted(found):
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            rows.append((rel_name, link_row(rel_name, os.readlink(path))))
        elif stat.S_ISREG(info.st_mode):
            rows.append((rel_name, file_row(rel_name, info.st_mode, sha256_file(path))))
        else:
            raise ReleaseRefused("the release's environment holds something that is not a file or a link")
    return rows_digest(rows)


def build_venv(release: Path, *, uv: str, run=subprocess.run, env: dict[str, str] | None = None) -> None:  # noqa: ANN001
    """The release's venv (see the module docstring), then the import check, then `.venv-ok`. `env` is the environment uv runs in
    (default: PATH, HOME and the cache of this process); a proof passes a throwaway HOME and cache."""
    lock = release.joinpath(*UV_LOCK)
    if not lock.is_file() or lock.is_symlink():
        raise ReleaseRefused("the release has no services/api/uv.lock: it cannot be installed")
    rid = release_id(release)
    venv = release / ".venv"
    base = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "UV_PROJECT_ENVIRONMENT": str(venv),
        "UV_NO_CONFIG": "1",
        "LANG": "C.UTF-8",
    }
    if env:
        base.update(env)
    base["UV_PROJECT_ENVIRONMENT"] = str(venv)
    project = ["--project", str(release / "services" / "api"), "--python", "3.13", "--locked", "--no-dev", "--group", "build"]
    steps = [
        [uv, "sync", *project, "--no-install-project", "--no-build"],  # the dependencies (wheels only: no sdist is built) and the locked build backend
        [uv, "sync", *project, "--no-editable", "--no-build-isolation"],  # the project, built with THAT backend
    ]
    for cmd in steps:
        try:
            done = run(cmd, env=base, capture_output=True, text=True, timeout=1800, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise ReleaseRefused("uv could not be run to make the release's environment") from None
        if done.returncode != 0:
            raise ReleaseRefused(
                "uv sync --locked failed: the release's uv.lock is out of date or its packages could not be installed"
                f" (uv said, last line: {(done.stderr or done.stdout or '').strip().splitlines()[-1:] or ['nothing']})"
            )
    python = venv / "bin" / "python"
    probe = (
        "import json, sys, crewhub_loops.serve as s;"
        "print(json.dumps({'file': s.__file__, 'python': sys.version.split()[0]}))"
    )
    try:
        shown = run([str(python), "-I", "-c", probe], cwd="/", capture_output=True, text=True, timeout=120, check=False)
        facts = json.loads(shown.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise ReleaseRefused("the release's environment cannot import the program") from None
    if shown.returncode != 0 or not str(facts.get("file", "")).startswith(str(venv.resolve())):
        raise ReleaseRefused("the release's program is not the one installed in its own environment")
    check_package_matches_source(release)
    note = json.dumps(
        {
            "uv_lock_sha256": sha256_file(lock),
            "release_id": rid,
            "tree_sha256": tree_hash(release),
            "venv_sha256": venv_hash(venv),
            "python": facts["python"],
        }
    )
    tmp = release / ".venv-ok.tmp"
    tmp.write_text(note)
    os.replace(tmp, release / ".venv-ok")


def check_package_matches_source(release: Path) -> None:
    """The `crewhub_loops` installed in the venv is, file for file, the release's own `services/api/src/crewhub_loops`."""
    source = release / "services" / "api" / "src" / "crewhub_loops"
    found = sorted((release / ".venv" / "lib").glob("python3*/site-packages/crewhub_loops"))
    if len(found) != 1 or not source.is_dir():
        raise ReleaseRefused("the release's environment does not hold the program exactly once")

    def files(root: Path) -> dict[str, str]:
        out = {}
        for here, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in names:
                path = Path(here) / name
                if path.is_symlink():
                    raise ReleaseRefused("the program holds a link")
                out[path.relative_to(root).as_posix()] = sha256_file(path)
        return out

    if files(source) != files(found[0]):
        raise ReleaseRefused("the program installed in the release's environment is not this release's source")


def venv_ok(release: Path, *, deep: bool = False) -> Path:
    """The venv's python, once its note matches this folder: the lock, the release id, the tree hash, and the installed program
    equals the source. `deep` (the updater's candidate) also re-hashes the whole venv."""
    try:
        note = json.loads((release / ".venv-ok").read_text())
        want_lock, want_id, want_tree, want_venv = note["uv_lock_sha256"], note["release_id"], note["tree_sha256"], note["venv_sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ReleaseRefused("the release has no environment made for it (.venv-ok)") from None
    lock = release.joinpath(*UV_LOCK)
    if not lock.is_file() or sha256_file(lock) != want_lock:
        raise ReleaseRefused("the release's environment was made for another uv.lock")
    if want_id != release_id(release):
        raise ReleaseRefused("the release's environment was made for another release")
    if tree_hash(release) != want_tree:
        raise ReleaseRefused("the release's files are not what its environment was made for")
    python = release / ".venv" / "bin" / "python"
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ReleaseRefused("the release's environment has no runnable python")
    check_package_matches_source(release)
    if deep and venv_hash(release / ".venv") != want_venv:
        raise ReleaseRefused("the release's environment is not what was made for it")
    return python


# ---------------------------------------------------------------------------------------------------- CL-962: whether crewhub ran here before
HAS_RUN = "has-run.json"  # the note in XC, beside the manifest: outside the data, written by the server as soon as there is an account
NOT_THERE = 7  # the server's own code for "it ran here before and its database is not there" (`crewhub_loops/has_run.py`): tried again, never an empty one
QUESTION = ("services", "api", "src", "crewhub_loops", "has_run.py")


def question_env(home: str, xc: Path, xs: Path, release: Path) -> dict[str, str]:
    """What the question and `begin_anew` need, and nothing the caller exported."""
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8", "CHL_SERVICE_PROFILE": "1", "CHL_HAS_RUN_FILE": str(xc / HAS_RUN),
        "CHL_STATE_DIR": str(xs / "state"), "CHL_UPLOADS_DIR": str(xs / "uploads"), "CHL_CONFIG_DIR": str(release / "config" / "generic"),
    }  # fmt: skip


def ask_whether_it_ran(home: str, xc: Path, xs: Path, release: Path, *words: str, run=subprocess.run) -> tuple[int, str]:  # noqa: ANN001
    """The release's OWN question, so there is one judgement: (its exit code, what it said). It writes nothing in the data folder. A release from before CL-962
    has no such question: 0, as it always was."""
    python = release / ".venv" / "bin" / "python"
    if not release.joinpath(*QUESTION).is_file() or not python.exists():
        return 0, ""
    done = run(
        [str(python), "-I", "-m", "crewhub_loops.has_run", *words], env=question_env(home, xc, xs, release), cwd="/", stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    return done.returncode, (done.stdout + done.stderr).strip()


def database_away(fs, xc: Path, xs: Path) -> str | None:  # noqa: ANN001
    """CL-962: why a removal of the data stops: the note says that crewhub ran here, and its database is not there or is empty. Going on would remove the
    note, the one thing that points to that database, and leave the person thinking that the data is gone. None: go on."""
    database = xs / "state" / "crewhub.db"
    if fs.lstat(xc / HAS_RUN) is None:
        return None
    st = fs.lstat(database)
    if st is not None and (st.kind != "file" or st.size):
        return None  # there; what is not a plain file is left and named by the plan itself
    return (
        f"crewhub ran here, but its database is not there: {database}. It may still stand somewhere else, with your data in it, and a removal does not reach it"
        " there. So nothing was removed. Put it back and run this again. Is it lost, or do you want to keep it where it is? Then first run"
        " `crewhub service stop` and `crewhub service begin-anew`, and after that this command again"
    )


def freeze(release: Path) -> None:
    """Make the staged release read-only (folders 0555, files 0444 or 0555). Links are left as they are."""
    for here, dirs, files in os.walk(release, topdown=False, followlinks=False):
        for name in files:
            path = Path(here) / name
            if not path.is_symlink():
                os.chmod(path, 0o555 if os.lstat(path).st_mode & 0o111 else 0o444)
        for name in dirs:
            path = Path(here) / name
            if not path.is_symlink():
                os.chmod(path, 0o555)
    os.chmod(release, 0o555)


def is_frozen(release: Path) -> bool:
    info = os.lstat(release)
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o222


def record_tree_hash(release: Path) -> str:
    """At staging, after the release was verified: write `.tree-sha256`."""
    value = tree_hash(release)
    tmp = release / ".tree-sha256.tmp"
    tmp.write_text(value + "\n")
    os.replace(tmp, release / ".tree-sha256")
    return value


def recorded_tree_hash(release: Path) -> str:
    try:
        value = (release / ".tree-sha256").read_text().strip()
    except OSError:
        raise ReleaseRefused("the release has no recorded tree hash") from None
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ReleaseRefused("the release's recorded tree hash is malformed")
    return value
