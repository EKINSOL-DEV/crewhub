"""CL-536 slice 5: a release is accepted ONLY as a signed tarball, and only what this module extracts becomes code. Standard library only.

`verify_assets` takes three LOCAL files (`crewhub-loops-<tag>.tar.gz`, `SHA256SUMS`, `SHA256SUMS.minisig`; downloading them is the one-line install's job), COPIES them into a
private folder (hashing the tarball while it is copied), verifies `SHA256SUMS` with minisign against the key PINNED AT INSTALL (never a key from the download), and checks the
tarball copy's sha256 against the signed list. The copies are what is used from here on: the originals are never opened again.

`extract_release` runs slice 2's member check on the verified copy (the lists and limits are the tarball's own `scripts/release-members.json`, CL-672, read by the
strict `release_members.parse`; a tarball without that file, made before CL-672, is read through its `install.sh` helper, `REQUIRED`, `ALLOWED_ROOTS`,
`MAX_MEMBERS`, `MAX_BYTES`; the signature covers both): no absolute or `..` names, no link of any kind, only plain files and folders, no set-id bit, only the allowed top-level names, every
required member present, a sane size, and last every name already plain with no two names one path when case is ignored (`release_members.name_problems`); then it EXTRACTS into a fresh folder the caller made, file by file through `fs` (exclusive create, fsynced), so that the tree hash taken
afterwards is of what this code wrote. There is no other way in: no option takes a folder.
"""

from __future__ import annotations

import ast
import re
import tarfile
from pathlib import Path

import release_members
import service_fs
import service_release

MINISIGN = ("/usr/bin/minisign", "/usr/local/bin/minisign")
HOMEBREW_MINISIGN = "/opt/homebrew/bin/minisign"  # Apple-silicon Homebrew; the bootstrap has this folder AFTER the system ones on a Mac (the same trust line as /usr/local/bin)


def minisign_candidates(platform: str) -> tuple[str, ...]:
    """The places minisign is looked for, in order: the two system places everywhere, and on a Mac (only) Homebrew's folder after them. Linux and WSL are unchanged."""
    return (*MINISIGN, HOMEBREW_MINISIGN) if platform == "darwin" else MINISIGN
PUBKEY_RE = re.compile(r"[A-Za-z0-9+/=]{40,120}")
WATCHED = ("REQUIRED", "ALLOWED_ROOTS", "MAX_MEMBERS", "MAX_BYTES")


class AssetsRefused(RuntimeError):
    """The release files are not acceptable; the message is one sentence. Nothing was installed."""


def _number(node: ast.expr) -> int:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return _number(node.left) * _number(node.right)
    raise AssetsRefused("a limit in the release's install.sh is not a plain number")


def helper_lists(install_sh: str) -> tuple[tuple[str, ...], tuple[str, ...], int, int]:
    if install_sh.count("HELPER='") != 1:
        raise AssetsRefused("the release's install.sh does not hold exactly one helper")
    start = install_sh.index("HELPER='") + len("HELPER='")
    try:
        tree = ast.parse(install_sh[start : install_sh.index("\n'\n", start)])
    except (ValueError, SyntaxError):
        raise AssetsRefused("the release's install.sh helper cannot be read") from None
    seen: dict[str, ast.expr] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            pairs = list(zip(target.elts, node.value.elts, strict=True)) if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple) else [(target, node.value)]
            for name, value in pairs:
                if isinstance(name, ast.Name) and name.id in WATCHED:
                    if name.id in seen:
                        raise AssetsRefused(f"{name.id} is assigned twice in the release's install.sh")
                    seen[name.id] = value
    if set(seen) != set(WATCHED):
        raise AssetsRefused("the release's install.sh helper lacks its member lists")
    req, roots = ast.literal_eval(seen["REQUIRED"]), ast.literal_eval(seen["ALLOWED_ROOTS"])
    # CL-672: a name that is not a string is the same refusal (the maker's `installer_lists` refuses it too); before, it ended in a TypeError at
    # the "lacks" line, past the caller's except, which left the staged release folder behind
    if not (isinstance(req, tuple) and isinstance(roots, tuple) and all(isinstance(v, str) for v in (*req, *roots))):
        raise AssetsRefused("the release's member lists are not lists")
    return req, roots, _number(seen["MAX_MEMBERS"]), _number(seen["MAX_BYTES"])


def member_lists(lists_json: bytes | None, install_sh: str) -> tuple[tuple[str, ...], tuple[str, ...], int, int]:
    """CL-672: the lists of a VERIFIED tarball: its `scripts/release-members.json` (strict, `release_members.parse`; the file itself is then required too), or,
    ONLY when the tarball has no such file, its install.sh helper (`helper_lists`, every release made before CL-672; for two releases, see
    `release_members.INSTALL_SH_FALLBACK`)."""
    if lists_json is not None:
        try:
            required, roots, max_members, max_bytes = release_members.parse(lists_json)
        except release_members.MembersRefused as exc:
            raise AssetsRefused(str(exc)) from None
        return (*required, release_members.NAME), roots, max_members, max_bytes
    if not release_members.INSTALL_SH_FALLBACK:
        raise AssetsRefused(f"the release has no {release_members.NAME} to say what it may contain")
    return helper_lists(install_sh)


def parse_sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._-]{1,100})", line)
        if not m or m.group(2) in out:
            raise AssetsRefused("SHA256SUMS is malformed or lists a name twice")
        out[m.group(2)] = m.group(1)
    return out


def verify_assets(fs, run, tarball: Path, work: Path, pubkey: str, which_minisign) -> Path:  # noqa: ANN001
    """Copy the three files into `work` (a new folder), verify the signature and the digest on the COPIES; returns the verified tarball copy."""
    if not PUBKEY_RE.fullmatch(pubkey or ""):
        raise AssetsRefused("this install has no pinned release key: reinstall from a verified release")
    tag = tarball.name.removeprefix("crewhub-loops-").removesuffix(".tar.gz")
    if tarball.name != f"crewhub-loops-{tag}.tar.gz" or not re.fullmatch(r"v?[0-9][A-Za-z0-9._-]{0,40}", tag):
        raise AssetsRefused("the file is not a release tarball (crewhub-loops-<tag>.tar.gz)")
    sums_src, sig_src = tarball.parent / "SHA256SUMS", tarball.parent / "SHA256SUMS.minisig"
    try:
        digest = fs.copy(tarball, work / tarball.name)
        fs.copy(sums_src, work / "SHA256SUMS")
        fs.copy(sig_src, work / "SHA256SUMS.minisig")
    except (OSError, service_fs.UnsafePath):
        raise AssetsRefused("the tarball, SHA256SUMS or SHA256SUMS.minisig is missing, is a link, or cannot be read") from None
    for name in (tarball.name, "SHA256SUMS", "SHA256SUMS.minisig"):
        fs.fsync_file(work / name)
    tool = which_minisign()
    if tool is None:
        raise AssetsRefused("minisign was not found in its usual place (/usr/bin, /usr/local/bin; on a Mac also /opt/homebrew/bin): it is needed to verify the release")
    done = run([tool, "-V", "-m", str(work / "SHA256SUMS"), "-x", str(work / "SHA256SUMS.minisig"), "-P", pubkey], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0:
        raise AssetsRefused("the signature of SHA256SUMS does not verify with the key pinned at install: this is not a release of this project")
    sums = parse_sums(fs.read_bytes(work / "SHA256SUMS").decode("utf-8", "replace"))
    if sums.get(tarball.name) != digest:
        raise AssetsRefused("the tarball does not match the signed SHA256SUMS")
    return work / tarball.name


def extract_release(fs, tarball: Path, dest: Path, tag: str) -> tuple[str, str]:  # noqa: ANN001
    """Check the members of the verified tarball copy and extract them into the EMPTY folder `dest`; returns (version, commit) from its RELEASE file."""
    try:
        with fs.open_read(tarball) as handle, tarfile.open(fileobj=handle, mode="r:gz") as tar:
            install_sh = None
            lists_json = None
            members = []
            for m in tar:
                members.append(m)
                if m.name == "install.sh" and m.isfile() and m.size <= 4_000_000:
                    install_sh = tar.extractfile(m).read().decode("utf-8", "replace")  # type: ignore[union-attr]
                try:  # CL-672: the lists' neutral home, under any spelling; present and wrong is refused, never a fall-back
                    is_lists = release_members.check_spelling(m.name)
                except release_members.MembersRefused as exc:
                    raise AssetsRefused(str(exc)) from None
                if is_lists:
                    if lists_json is not None:
                        raise AssetsRefused(f"the release lists {release_members.NAME} twice")
                    if not m.isfile() or m.size > release_members.MAX_FILE_BYTES:
                        raise AssetsRefused(f"{release_members.NAME} in the release is not a small plain file")
                    lists_json = tar.extractfile(m).read()  # type: ignore[union-attr]
            if install_sh is None:
                raise AssetsRefused("the release has no install.sh to say what it may contain")
            required, roots, max_members, max_bytes = member_lists(lists_json, install_sh)
            names: set[str] = set()
            total = 0
            if len(members) > max_members:
                raise AssetsRefused("the release has more members than allowed")
            for m in members:
                parts = m.name.split("/")
                total += max(m.size, 0)
                if total > max_bytes:
                    raise AssetsRefused("the release is larger than allowed")
                if m.name.startswith("/") or ".." in parts or "\\" in m.name or any(ord(c) < 32 or ord(c) == 127 for c in m.name):
                    raise AssetsRefused("the release has an unsafe member name")
                if m.issym() or m.islnk() or not (m.isfile() or m.isdir()) or m.mode & 0o7000:
                    raise AssetsRefused("the release has a link, a special file or a set-id member")
                if parts[0] not in roots:
                    raise AssetsRefused(f"the release has an unexpected top-level member: {release_members.shown(parts[0])}")
                if m.name.rstrip("/") in names:
                    raise AssetsRefused("the release lists a member twice")
                names.add(m.name.rstrip("/"))
            missing = [r for r in required if r not in names]
            if missing:
                raise AssetsRefused("the release lacks " + ", ".join(release_members.shown(r) for r in missing))
            # CL-672: the member-name rule (plain names, no case clash) stands LAST: every tarball refused above keeps its answer
            odd = release_members.name_problems([(m.name, m.isdir()) for m in members])
            if odd:
                raise AssetsRefused(odd[0])
            made: list[Path] = [dest]
            for m in members:
                target = dest / m.name.rstrip("/")
                if m.isdir():
                    if not fs.exists(target):
                        fs.mkdir(target, 0o755)
                        made.append(target)
                    continue
                missing: list[Path] = []
                parent = target.parent
                while not fs.exists(parent):  # a member whose folder has no member of its own: made top-down
                    missing.append(parent)
                    parent = parent.parent
                for folder in reversed(missing):
                    fs.mkdir(folder, 0o755)
                    made.append(folder)
                with fs.create(target, 0o755 if m.mode & 0o111 else 0o644) as out:
                    source = tar.extractfile(m)
                    while chunk := source.read(1 << 20):  # type: ignore[union-attr]
                        out.write(chunk)
                made.append(target)
    except (tarfile.TarError, OSError, service_fs.UnsafePath, SyntaxError, ValueError):
        raise AssetsRefused("the release tarball cannot be read or extracted") from None
    for item in made:
        service_fs.d_sync(fs, item)
    try:
        version, commit = service_release.parse_release(fs.read_bytes(dest / "RELEASE").decode())  # the strict parser: a repeated key or a file that is not UTF-8 refuses
    except (OSError, UnicodeDecodeError, service_release.ReleaseRefused):
        raise AssetsRefused("RELEASE is malformed") from None
    if version != tag:
        raise AssetsRefused("RELEASE does not name the release asked for")
    return version, commit
