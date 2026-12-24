"""`crewhub service uninstall [--purge-data]` (CL-548): the ONLY code that removes an install. Standard library only. Everything it touches goes through `deps.fs`
(`service_fs.RealFs`: directory descriptors, O_NOFOLLOW on every component) and `deps.run` (systemctl); a test brings an in-memory filesystem.

THE RULES (the three outside review verdicts on #1057 are the reason for each):

1. PLAN, THEN DELETE EXACTLY THE PLAN. The plan is built first, from the inventory, and printed. Nothing is deleted unless the same run is at a terminal (stdin AND
   stdout) and the person types the FULL install id. Right before EACH entry is deleted it is looked at again (`fs.remove_if`: kind, inode and, for a file, its sha256;
   for a link its target) in the same open folder descriptor as the delete. A file that appeared or changed since the plan is not in the plan: it is left, and named.
2. NO PATTERNS, NO PARENT OWNERSHIP. Only entries the inventory names are deleted: files by path and sha256 (units, launcher files, the wrapper, the key), the
   release the install staged (the release's own folder is walked; it is accepted only when its tree hash AND its environment hash are the ones the inventory
   recorded, and then every file, link and folder of it is an entry of the plan), the few data files the install named (the database), the manifest and the inventory.
   One addition, by fixed name: where the install recorded that it made the state folder and named the database, a purge also takes the other files of DATABASES and INTAKE_MARK in it
   (an older inventory does not name them).
   A folder goes only when it is EMPTY after its listed contents went (rmdir, never a tree). Uploads, backups, logs and everything else in the data folder are not
   in the inventory: they are left and named.
3. THE SHUTDOWN PROOF CANNOT BE FAKED BY A LINK. The units this install wrote (marked) are disabled and stopped, that must succeed, and then the owner lock is TAKEN
   (flock) through the descriptor chain from HOME, no link on any component. A missing lock file is not a proof: it refuses. Uninstall without purge proves it the same way.
   THREAT MODEL (the same as the install's, slice 3): a process of the same user that renames or replaces files WHILE this command runs is outside the boundary; the
   delete narrows that window as hygiene only (open O_NOFOLLOW, fstat, hash, look at the name again, unlinkat on the parent descriptor, then verify nothing of that name
   remains with another inode), it does not claim to close it.
4. The inventory is trusted only as a private file of ours, whose sha256 is the one the manifest recorded, with the same install id. `host.toml`, `lane.toml`,
   `claude/permissions.json` and keys the install did not make are never named by it, so they are never touched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import service_fs
import service_release

HEX = re.compile(r"[0-9a-f]{64}")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
MAX_ENTRIES = 400_000
MAX_DEPTH = 64
SHOWN = 12
DATABASES = ("crewhub.db", "write-boundary.db", "permission-observer.db", "role-counts.db")  # every database file the server makes in `XS/state` (a test holds it to that)
INTAKE_MARK = "intake-closed"  # the empty file the server keeps beside its database (`domain/intake_mark.py`)
REMOVED = "removed-on-purpose"  # the empty file a removal of the database leaves beside it (CL-962): the uploaded files that stay do not stop the next installation
NOT_GONE = "your data is NOT gone:"  # the exact heading (the coordinator 26/10): what a purge leaves in the data folder is listed under it, one path per line


class PlanRefused(RuntimeError):
    """The plan cannot be made; the message is the one sentence printed (nothing was removed)."""


@dataclass
class Item:
    """One entry of the plan: what is to be deleted and what it must still be, right before, for the delete to happen."""

    kind: str  # file | link | dir
    path: Path
    want: service_fs.Stat
    digest: str | None = (
        None  # a file's sha256 (None: a file that changes, e.g. the database: kind and inode only)
    )
    target: str | None = None  # a link's target
    label: str = ""  # the group it is shown under
    single: bool = True  # must have ONE hard link, at the plan and right before the delete (a release's files are exempt: uv hard-links its venv)


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)  # what is shown under "would delete"
    stays: list[str] = field(default_factory=list)  # what stays, and why
    data_left: list[str] = field(default_factory=list)  # CL-548 (the coordinator): the data a purge does NOT delete, one path each, printed under NOT_GONE
    units: list[str] = field(
        default_factory=list
    )  # the marked units of this install that exist (stopped and disabled before the delete)
    lock: Path | None = None
    lock_stat: service_fs.Stat | None = None  # what the lock file was at the plan: the lock TAKEN must be this very file (device and inode)
    lock_name: str = ""
    key_db: Path | None = None  # CL-762: the database whose record of the service's own key files is read once the service is stopped and the lock held


# ------------------------------------------------------------------------------------------------------------------------------ the inventory
def _under(path: str, roots: list[Path], what: str) -> Path:
    """A path of the inventory: absolute, clean (no `..`, no `.`), and below one of the install's own roots."""
    pure = PurePosixPath(path)
    if (
        not isinstance(path, str)
        or not pure.is_absolute()
        or any(part in ("", ".", "..") for part in pure.parts[1:])
        or str(pure) != path
    ):
        raise PlanRefused(
            f"the inventory names {what} that is not a clean absolute path: nothing was removed"
        )
    real = Path(path)
    if not any(real == root or root in real.parents for root in roots):
        raise PlanRefused(
            f"the inventory names {what} outside this install's own folders: nothing was removed"
        )
    return real


def load(cmd, deps, lay) -> tuple[dict, dict, str]:  # noqa: ANN001
    """(manifest, inventory, the inventory's sha256), both read as private files of ours through the descriptor chain, the same install id, the inventory's hash is
    the manifest's. Anything else refuses: no identity, no destruction."""

    def read(path: Path, what: str) -> tuple[dict, str]:
        try:
            raw = deps.fs.read_private(path, deps.uid())
        except service_fs.UnsafePath:
            raise PlanRefused(
                f"{what} is a link, or not a private plain file of this user: nothing was removed"
            ) from None
        if raw is None:
            raise PlanRefused(
                f"{what} is missing: no identity, no destruction; nothing was removed"
            )
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise PlanRefused(f"{what} is not valid: nothing was removed")
        return data, hashlib.sha256(raw).hexdigest()

    manifest, _ = read(lay.xc / "service.json", "the install's manifest")
    inv, inv_sha = read(lay.xc / cmd.INVENTORY, "the install's inventory")
    iid = manifest.get("install_id")
    if not isinstance(iid, str) or not iid or inv.get("install_id") != iid:
        raise PlanRefused(
            "the manifest and the inventory do not agree on the install id: nothing was removed"
        )
    if manifest.get("inventory_sha256") != inv_sha:
        raise PlanRefused(
            "the inventory is not the one the manifest recorded (changed or replaced): nothing was removed"
        )
    shape = (
        isinstance(inv.get("dirs"), list) and all(isinstance(d, str) for d in inv["dirs"])
        and isinstance(inv.get("releases"), dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in inv["releases"].items())
        and isinstance(inv.get("files"), list) and all(isinstance(f, dict) and isinstance(f.get("path"), str) and isinstance(f.get("sha256"), str) and HEX.fullmatch(f["sha256"]) for f in inv["files"])
        and isinstance(inv.get("venvs", {}), dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in inv.get("venvs", {}).items())
        and isinstance(inv.get("data", []), list) and all(isinstance(d, str) for d in inv.get("data", []))
        and isinstance(inv.get("marker", ""), str)
    )  # fmt: skip
    if not shape:
        raise PlanRefused("the inventory is incomplete or malformed: nothing was removed")
    return manifest, inv, inv_sha


# ------------------------------------------------------------------------------------------------------------------------------ walking a release
@dataclass
class Node:
    rel: str
    kind: str
    st: service_fs.Stat
    digest: str | None = None
    target: str | None = None


def walk_release(fs, root: Path) -> list[Node]:  # noqa: ANN001
    """Every entry under `root`, children before their folder (the order of the delete). Nothing is followed. A file is hashed, a link read. Anything that is not
    a file, a link or a folder refuses the whole release."""
    out: list[Node] = []

    def visit(path: Path, rel: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise PlanRefused("a release folder is nested too deeply")
        for name in fs.names(path):
            child, child_rel = path / name, f"{rel}/{name}" if rel else name
            st = fs.lstat(child)
            if st is None:
                raise PlanRefused(f"{child_rel} vanished while the plan was made: run it again")
            if len(out) >= MAX_ENTRIES:
                raise PlanRefused("a release folder holds too many entries")
            if st.kind == "dir":
                visit(child, child_rel, depth + 1)
                out.append(Node(child_rel, "dir", st))
            elif st.kind == "file":
                digest = fs.digest(child)
                if digest is None:
                    raise PlanRefused(f"{child_rel} cannot be read as a plain file")
                out.append(Node(child_rel, "file", st, digest=digest))
            elif st.kind == "link":
                out.append(Node(child_rel, "link", st, target=fs.target(child)))
            else:
                raise PlanRefused(f"{child_rel} is neither a file, a link nor a folder")

    visit(root, "", 0)
    return out


def release_digests(nodes: list[Node]) -> tuple[str | None, str | None]:
    """(the tree hash, the environment hash) of the walked release, computed exactly as `service_release.tree_hash` and `venv_hash` do (which the install recorded).
    None for a hash when the release holds something those hashes would refuse (a link in the tree)."""
    tree_rows: list[tuple[str, str]] = []
    venv_rows: list[tuple[str, str]] = []
    tree_ok = True
    for node in nodes:
        top, _, rest = node.rel.partition("/")
        if top == ".venv":
            if not rest:
                continue
            if node.kind == "link":
                venv_rows.append((rest, service_release.link_row(rest, str(node.target))))
            elif node.kind == "file":
                venv_rows.append((rest, service_release.file_row(rest, node.st.mode, str(node.digest))))
            continue
        if top in service_release.SKIP_TOP:
            continue
        if node.kind == "link":
            tree_ok = False
        elif node.kind == "file":
            tree_rows.append((node.rel, service_release.file_row(node.rel, node.st.mode, str(node.digest))))
    tree = service_release.rows_digest(tree_rows)
    return (tree if tree_ok else None), service_release.rows_digest(venv_rows)


# ------------------------------------------------------------------------------------------------------------------------------ the plan
def build_plan(cmd, deps, lay, manifest: dict, inv: dict, purge: bool) -> Plan:  # noqa: ANN001
    fs = deps.fs
    plan = Plan()
    roots = [lay.xd, lay.xc, lay.xs, lay.units, lay.home / ".local" / "bin"]
    unit_paths = {lay.units / u for u in lay.names.units}
    secrets_dir = lay.xc / "secrets"

    def stat_of(path: Path) -> service_fs.Stat | None:
        try:
            return fs.lstat(path)
        except service_fs.UnsafePath:
            raise PlanRefused(
                f"a symbolic link stands in the way of {path}: nothing was removed"
            ) from None

    def linked(st: service_fs.Stat) -> bool:
        return st.kind == "file" and st.nlink != 1

    def plain(path: Path):  # noqa: ANN202
        st = stat_of(path)
        return st if st is not None and st.kind == "file" else None

    # -- CL-785: a temporary unit name an interrupted update left: in the plan BEFORE the units (a unit's second link goes first, then the unit has one)
    try:
        temps, temps_left = service_fs.leftover_temps(fs, lay.units, lay.names.units) if stat_of(lay.units) is not None else ([], [])
    except OSError:
        temps, temps_left = [], [f"{lay.units}: its temporary unit names could not be looked at"]
    plan.stays += temps_left
    other_links: dict[tuple[int, int], int] = {}
    for path, st in temps:
        other_links[(st.dev, st.inode)] = other_links.get((st.dev, st.inode), 0) + 1
        plan.items.append(Item("file", path, st, label="unit", single=False))
        plan.summary.append(f"unit {path} (a temporary name an interrupted update left)")

    # -- the files the install made (units, launcher files, the wrapper, the key): path and sha256, nothing else
    for entry in inv["files"]:
        path = _under(entry["path"], roots, "a file")
        in_secrets = path.parent == secrets_dir
        if in_secrets and not purge:
            plan.stays.append(f"{path} (the key the install made stays unless --purge-data)")
            continue
        st = stat_of(path)
        if st is None:
            continue
        label = "unit" if path in unit_paths else "file"
        if linked(st) and not (label == "unit" and st.nlink == 1 + other_links.get((st.dev, st.inode), 0)):  # CL-785: its only other links are leftover temporary names, removed first
            plan.stays.append(f"{label} {path} (it has more than one hard link: not the file this install made)")
            continue
        if st.kind != "file" or fs.digest(path) != entry["sha256"]:
            plan.stays.append(f"{label} {path} (not the file this install made: it changed)")
            continue
        if label == "unit" and lay.names.ours((fs.peek(path, 4096) or b"").decode("utf-8", "replace")):
            plan.units.append(path.name)
        plan.items.append(Item("file", path, st, digest=entry["sha256"], label=label))
        plan.summary.append(f"{label} {path}")
    recorded = {Path(e["path"]) for e in inv["files"]}
    for name in lay.names.units:
        path = lay.units / name
        if path not in recorded and stat_of(path) is not None:
            plan.stays.append(f"unit {path} (not recorded in the inventory)")

    # -- the releases the install staged: accepted whole or not at all, then every entry of them is in the plan
    pointer = lay.xd / "current"
    st = stat_of(pointer)
    if st is not None:
        target = fs.target(pointer)
        if (
            st.kind == "link"
            and target is not None
            and target.startswith("releases/")
            and target[len("releases/") :] in inv["releases"]
        ):
            plan.items.append(Item("link", pointer, st, target=target, label="pointer"))
            plan.summary.append(f"pointer {pointer} -> {target}")
        else:
            plan.stays.append(f"{pointer} (not the pointer this install made)")
    for tag, tree in sorted(inv["releases"].items()):
        if not TAG.fullmatch(tag) or not HEX.fullmatch(tree):
            raise PlanRefused(
                "the inventory names a release in a form that is not a release: nothing was removed"
            )
        release = lay.xd / "releases" / tag
        rst = stat_of(release)
        if rst is None:
            continue
        if rst.kind != "dir":
            plan.stays.append(f"release {release} (not a folder)")
            continue
        nodes = walk_release(fs, release)
        got_tree, got_venv = release_digests(nodes)
        venv_want = inv.get("venvs", {}).get(tag)
        note = _release_note(fs, release, tree, venv_want)
        if got_tree != tree:
            plan.stays.append(f"release {release} (its files are not what was staged)")
        elif venv_want is None or not HEX.fullmatch(venv_want):
            plan.stays.append(
                f"release {release} (the inventory records no hash of its environment)"
            )
        elif got_venv != venv_want:
            plan.stays.append(f"release {release} (its environment is not what was made for it)")
        elif note is not None:
            plan.stays.append(f"release {release} ({note})")
        else:
            for node in nodes:
                path = release / node.rel
                plan.items.append(
                    Item(
                        node.kind,
                        path,
                        node.st,
                        digest=node.digest,
                        target=node.target,
                        label="release",
                        single=False,
                    )
                )
            plan.items.append(Item("dir", release, rst, label="release", single=False))
            files = sum(1 for n in nodes if n.kind == "file")
            plan.summary.append(
                f"release {release}: {files} files, {sum(1 for n in nodes if n.kind == 'link')} links, {sum(1 for n in nodes if n.kind == 'dir') + 1} folders (all staged by this install, hashes checked)"
            )

    # -- purge: the data the inventory names, the identity, and the folders
    state = lay.xs / "state"
    plan.lock = state / cmd.LOCK_NAME
    plan.lock_name = cmd.LOCK_NAME
    lock_st = stat_of(plan.lock)
    plan.lock_stat = lock_st  # the plan records the lock file in EVERY mode: the lock taken must be this one
    if purge:
        away = service_release.database_away(fs, lay.xc, lay.xs)
        if away is not None:
            raise PlanRefused(away)
        # CL-962: the note that crewhub ran here goes BEFORE the database: cut off in between, the next start writes it again; the other way round nothing would start
        path = lay.xc / service_release.HAS_RUN
        st = stat_of(path)
        if st is not None:
            if st.kind == "file" and not linked(st):
                plan.items.append(Item("file", path, st, digest=fs.digest(path), label="note"))
                plan.summary.append(f"file {path} (the note that crewhub ran here: without it an empty database may be made)")
            else:
                plan.stays.append(f"{path} (not a plain file with one link)")
        names = list(inv.get("data", []))
        if str(state) in inv["dirs"] and f"state/{DATABASES[0]}" in names:  # only in a state folder THIS install made; never a pattern
            more = [f"state/{base}{tail}" for base in DATABASES[1:] for tail in ("-journal", "-wal", "-shm", "")] + [f"state/{DATABASES[0]}-journal"] + [f"state/{INTAKE_MARK}"]
            names += [name for name in more if name not in names]
        for rel in names:
            path = _under(
                str(lay.xs / rel) if not rel.startswith("/") else rel, [state], "a data file"
            )
            st = stat_of(path)
            if st is None:
                continue
            if st.kind != "file" or linked(st):
                plan.stays.append(f"{path} (not a plain file with one link)")
                continue
            plan.items.append(Item("file", path, st, digest=fs.digest(path), label="data"))
            plan.summary.append(
                f"data {path} (the running service writes it: its sha256 is taken again once the service is stopped, and checked right before it is deleted)"
            )
        marker = inv.get("marker")
        takes_it = any(item.label == "data" and item.path == state / DATABASES[0] for item in plan.items)
        if marker and (takes_it or not database_there(fs, lay)):  # CL-962: without the marker no server opens the database that stays
            path = _under(marker, [state], "the owner-lock marker")
            st = stat_of(path)
            if st is not None:
                if (
                    st.kind == "file"
                    and not linked(st)
                    and fs.digest(path) == hashlib.sha256(b"1\n").hexdigest()
                ):
                    plan.items.append(
                        Item(
                            "file",
                            path,
                            st,
                            digest=hashlib.sha256(b"1\n").hexdigest(),
                            label="file",
                        )
                    )
                    plan.summary.append(f"file {path}")
                else:
                    plan.stays.append(f"{path} (not the marker this install wrote)")
        plan.key_db = next((item.path for item in plan.items if item.label == "data" and item.path.name == "crewhub.db"), None)
        if plan.key_db is not None:  # CL-762: the keys the running service made, from ITS record; read only after the stop (outside review round 1 on #1669)
            plan.summary.append(
                f"the key files the running service made in {secrets_dir}, as its own record in this database names them for THIS install: read once the service is"
                " stopped and the lock is held, and each one is listed below as removed or left in place"
            )
        if lock_st is not None and lock_st.kind == "file" and not linked(lock_st):
            plan.items.append(
                Item("file", plan.lock, lock_st, label="lock")
            )  # deleted last in its folder, and only while we hold it (its inode is the lock's)
            plan.summary.append(f"file {plan.lock} (the owner lock, deleted while it is held)")
        for name, what in (
            ("service.json", "the manifest (the install's identity)"),
            (cmd.INVENTORY, "the inventory"),
        ):
            path = lay.xc / name
            st = plain(path)
            if st is not None and not linked(st):
                plan.items.append(Item("file", path, st, digest=fs.digest(path), label="identity"))
                plan.summary.append(f"file {path} ({what})")

    # -- the folders this install made: removed when empty, deepest first; what is still in them is named
    wanted = [_under(d, roots, "a folder") for d in inv["dirs"]]
    chosen = [d for d in wanted if purge or lay.xd == d or lay.xd in d.parents]
    for folder in sorted(set(chosen), key=lambda p: (-len(p.parts), str(p))):
        st = stat_of(folder)
        if st is None:
            continue
        if st.kind != "dir":
            plan.stays.append(f"{folder} (not a folder)")
            continue
        plan.items.append(Item("dir", folder, st, label="folder"))
    plan.summary.append("the folders this install made, once they are empty")
    planned = {item.path for item in plan.items}
    for folder in sorted(set(chosen)):
        if folder not in planned:
            continue
        try:
            names = fs.names(folder)
        except (FileNotFoundError, service_fs.UnsafePath):
            continue
        left = [n for n in names if folder / n not in planned]
        if left and (folder == lay.xs or lay.xs in folder.parents):
            pass  # listed below by a listing of the whole data folder
        elif left:
            shown = ", ".join(left[:SHOWN]) + (", ..." if len(left) > SHOWN else "")
            if folder == secrets_dir and plan.key_db is not None:  # CL-762: the service's own keys are judged once it is stopped (its record)
                plan.stays.append(
                    f"{folder}: {len(left)} entries not recorded in the inventory ({shown}): the ones the service's own record names for this install are"
                    " removed once the service is stopped, the others are left"
                )
            else:
                plan.stays.append(
                    f"{folder}: {len(left)} entries not recorded in the inventory, left ({shown})"
                )
    if purge:
        plan.data_left = unlisted_under(fs, lay.xs, planned)
        xc_names = []
        try:
            xc_names = [n for n in fs.names(lay.xc) if lay.xc / n not in planned]
        except (FileNotFoundError, service_fs.UnsafePath):
            pass
        if xc_names:
            plan.stays.append(
                f"{lay.xc}: {', '.join(xc_names[:SHOWN])} (not made by this install: never touched)"
            )
    return plan


SERVICE_KEY_NAME = re.compile(r"(?:host|agent|admin)-[a-z0-9][a-z0-9-]{0,63}\.key|host\.id")  # the files the running service makes in XC/secrets (service_keys.py)
SERVICE_KEY_ROWS_MAX = 64  # the service makes seven files at most (the host key, host.id, three agents' keys, the lead's two): a record with more rows is not trusted at all
KEYS_LEFT_START = "the keys the running service made stay in "  # the start of `keys_left_line` (the owner proof reads it: EXPECT_KEYS_LEFT)


def service_key_items(fs, rows: list[tuple[str, str, str]] | None, secrets: Path, install_id: str, plan: Plan, planned: set[Path]) -> None:  # noqa: ANN001
    """CL-762 (second half): the files the running service made in its key folder, as entries of the purge's plan, taken ONLY from the service's own record
    (`service_key_files` in the database this purge removes, read read-only by `deps.db.service_key_files` once the service is stopped and the owner lock is
    held: nothing can be made meanwhile), never from a pattern over the folder. Each row is judged before anything is planned:

    - the record must be readable and small (at most SERVICE_KEY_ROWS_MAX rows); otherwise nothing of it is planned, and that is said;
    - the key folder ITSELF is looked at with lstat first: it must be a real folder (a symbolic link there, or anything else, plans nothing);
    - `file_name` must be a BARE name of the key files' own shape (SERVICE_KEY_NAME: no slash, no `..`, no absolute path, nothing else) and is joined to
      that folder only: a row that names anything else is named and never followed;
    - `install_id` must be THIS install's (the manifest's): a row of a database restored from another install names that install, and its key is never
      removed here (outside review round 1 on #1669), even when the same file lies in this folder;
    - `sha256` must be 64 lowercase hex characters;
    - the file must be there as a plain file (not a link) with ONE hard link, and its sha256 must be the recorded one.

    A row that passes is an ordinary file entry with the RECORDED sha256, so `fs.remove_if` looks at it again right before the delete (kind, inode, one link,
    sha256), as for the install's own key. Everything else stays and is named. A key file the record does not name (a person's, another install's, one made
    before the record existed) is never planned: `keys_left_line` names it after the purge."""
    if rows is None:
        plan.stays.append(f"the keys the service made in {secrets}: its record in the database could not be read, so none of them is removed")
        return
    if not rows:
        return
    if len(rows) > SERVICE_KEY_ROWS_MAX:
        plan.stays.append(f"the keys the service made in {secrets}: its record names more than {SERVICE_KEY_ROWS_MAX} files, so none of them is removed")
        return
    try:
        folder = fs.lstat(secrets)
    except service_fs.UnsafePath:
        plan.stays.append(f"the keys the service made: a symbolic link stands in the way of {secrets}, so none of them is removed")
        return
    if folder is None:
        return
    if folder.kind != "dir":
        plan.stays.append(f"the keys the service made: {secrets} is not a folder (a {folder.kind}), so none of them is removed and nothing is followed")
        return
    for name, digest, owner in rows:
        shown = ascii(name)[:90]
        if not isinstance(name, str) or not SERVICE_KEY_NAME.fullmatch(name):
            plan.stays.append(f"the service's key record names {shown}, which is not a key file of {secrets}: never followed")
            continue
        path = secrets / name
        if path.parent != secrets or path in planned:
            continue
        if owner != install_id:
            plan.stays.append(f"service key {path} (its record names another install, {ascii(owner)[:70]}, not this one: never removed here)")
            continue
        if not isinstance(digest, str) or not HEX.fullmatch(digest):
            plan.stays.append(f"service key {path} (its record holds no sha256: not removed)")
            continue
        try:
            st = fs.lstat(path)
        except service_fs.UnsafePath:
            plan.stays.append(f"service key {path} (a symbolic link stands in its way: not removed)")
            continue
        if st is None:
            continue
        if st.kind != "file":
            plan.stays.append(f"service key {path} (not a plain file: a {st.kind}, never followed)")
            continue
        if st.nlink != 1:
            plan.stays.append(f"service key {path} (it has more than one hard link: not the file the service made)")
            continue
        if fs.digest(path) != digest:
            plan.stays.append(f"service key {path} (not the file the service made: it changed)")
            continue
        # before the first folder of the plan: the folders go deepest first once they are EMPTY, so the key folder's own entry must come after its keys
        at = next((i for i, item in enumerate(plan.items) if item.kind == "dir"), len(plan.items))
        plan.items.insert(at, Item("file", path, st, digest=digest, label="service key"))
        planned.add(path)


def keys_left_line(fs, secrets: Path, planned: set[Path]) -> str | None:  # noqa: ANN001
    """CL-762: the one sentence of a purge's result, printed only when this run removed the database, about the entries of the secrets folder the plan did not
    name AND that have the shape of the files the running service makes (its keys, `host.id`; no inventory records them): they belong to the database that was
    just removed, and a new install here would not accept them. Anything else in that folder stays under the `left in place` lines only. Names only, never a key.
    None when the folder is gone, cannot be listed, or holds no such entry."""
    try:
        names = sorted(n for n in fs.names(secrets) if secrets / n not in planned and SERVICE_KEY_NAME.fullmatch(n))
    except (OSError, service_fs.UnsafePath):
        return None
    if not names:
        return None
    shown = ", ".join(names[:SHOWN]) + (", ..." if len(names) > SHOWN else "")
    return (
        f"{KEYS_LEFT_START}{secrets} ({shown}): they belong to the database that was just removed. "
        "Move them away before you install crewhub here again."
    )


def leave_mark(fs, lay) -> bool:  # noqa: ANN001
    """CL-962: written only after the typed install id, with the lock held, before the first delete: cut off anywhere, it says that the database went on purpose. It excuses
    uploaded files alone (`has_run.py`), so it is written only when there are any. Not written (a full disk): the next start stops, as without it."""
    path = lay.xs / "state" / REMOVED
    try:
        if not fs.names(lay.xs / "uploads"):
            return False
        if fs.lstat(path) is None:
            service_fs.d_create(fs, path, b"")
        return True
    except (OSError, service_fs.UnsafePath):
        return False


def drop_mark(fs, lay) -> bool:  # noqa: ANN001
    """After the deletes: it goes when the database stayed after all, or when no uploaded file did. True: it is still there."""
    path = lay.xs / "state" / REMOVED
    try:
        st = fs.lstat(path)
        if st is None:
            return False
        try:
            uploads = fs.names(lay.xs / "uploads")
        except FileNotFoundError:
            uploads = []
        if fs.lstat(lay.xs / "state" / DATABASES[0]) is None and uploads:
            return True
        return fs.remove_if(path, st, fs.digest(path), None, True) != "deleted"
    except (OSError, service_fs.UnsafePath):
        return True


def database_there(fs, lay) -> bool:  # noqa: ANN001
    """CL-962: whether the database stands there. What cannot be seen counts as there: nobody is told that it is gone on a guess."""
    try:
        return fs.lstat(lay.xs / "state" / DATABASES[0]) is not None
    except (OSError, service_fs.UnsafePath):
        return True


def purge_takes_it(fs, lay) -> bool:  # noqa: ANN001
    """Whether `purge-my-data` would remove the database: it leaves a link and a file with a second name too, so for those the command is not named."""
    try:
        st = fs.lstat(lay.xs / "state" / DATABASES[0])
    except (OSError, service_fs.UnsafePath):
        return False
    return st is not None and st.kind == "file" and st.nlink == 1


def unlisted_under(fs, root: Path, planned: set[Path]) -> list[str]:  # noqa: ANN001
    """CL-548: what a purge does NOT delete under the data folder, found by LISTING it (not by the folders the install recorded): every entry that is not in the plan, a folder
    as its own path with the number of entries in it, a file by its path. A folder the plan removes is looked into."""
    out: list[str] = []
    try:
        names = fs.names(root)
    except (FileNotFoundError, service_fs.UnsafePath):
        return out
    for name in names:
        path = root / name
        if path in planned:
            try:
                if fs.lstat(path).kind == "dir":  # type: ignore[union-attr]
                    out += unlisted_under(fs, path, planned)
            except (OSError, service_fs.UnsafePath, AttributeError):
                pass
            continue
        try:
            st = fs.lstat(path)
            count = len(fs.names(path)) if st is not None and st.kind == "dir" else None
        except (OSError, service_fs.UnsafePath):
            count = None
        out.append(f"{path} ({count} entries)" if count is not None else str(path))
    return out


def _release_note(fs, release: Path, tree: str, venv: str | None) -> str | None:  # noqa: ANN001
    """The two small files at the top of a release that the hashes leave out must say what the inventory says: None when they do."""
    try:
        if (fs.peek(release / ".tree-sha256", 200) or b"").decode(
            "utf-8", "replace"
        ).strip() != tree:
            return "its recorded tree hash is not the inventory's"
        note = json.loads(fs.peek(release / ".venv-ok", 1 << 16) or b"")
        if note.get("tree_sha256") != tree or note.get("venv_sha256") != venv:
            return "its environment note is not the inventory's"
    except (OSError, ValueError, service_fs.UnsafePath, AttributeError, TypeError):
        return "its recorded hashes cannot be read"
    return None


# ------------------------------------------------------------------------------------------------------------------------------ the command
def cmd_uninstall(cmd, deps, args: argparse.Namespace) -> int:  # noqa: ANN001
    refused = cmd.Refused
    if not (deps.platform.startswith("linux") or deps.platform == "darwin"):
        raise refused("the service commands are for Linux (and WSL with systemd) and macOS in this release")
    if deps.uid() == 0:
        raise refused(
            "uninstall is for the person at a terminal, as the install's own user: never as root"
        )
    lay = cmd.layout(deps)
    fs = deps.fs
    try:
        manifest_st, inv_st, xd_st = (
            fs.lstat(lay.xc / "service.json"),
            fs.lstat(lay.xc / cmd.INVENTORY),
            fs.lstat(lay.xd),
        )
    except service_fs.UnsafePath:
        raise refused(
            "a symbolic link stands in the way of this install's folders: nothing was removed"
        ) from None
    if manifest_st is None and inv_st is None and xd_st is None:
        deps.out("nothing to remove")
        return cmd.EXIT_OK
    purge = bool(args.purge_data)
    try:
        manifest, inv, _ = load(cmd, deps, lay)
        plan = build_plan(cmd, deps, lay, manifest, inv, purge)
    except PlanRefused as exc:
        raise refused(str(exc)) from None
    except service_fs.UnsafePath as exc:
        raise refused(f"a symbolic link stands in the way ({exc}): nothing was removed") from None
    deps.out(("PURGE" if purge else "UNINSTALL") + " plan. This would delete (and only this):")
    for line in plan.summary:
        deps.out(f"  {line}")
    if not plan.items:
        deps.out("  (nothing)")
    for line in plan.stays:
        deps.out(f"  stays: {line}")
    if purge and plan.data_left:
        deps.out(NOT_GONE)
        for line in plan.data_left:
            deps.out(f"  {line}")
    if purge and plan.key_db is None and database_there(fs, lay):
        deps.out(f"The database is NOT in this list, it stays: {lay.xs / 'state' / DATABASES[0]}")
        if purge_takes_it(fs, lay):
            deps.out("crewhub service purge-my-data removes it, and also ALL your uploads and backups. To do that, stop here and run it first.")
    if not deps.isatty():
        deps.out(
            "DRY RUN: nothing was deleted. To delete, run the same command at a terminal and type the full install id when asked."
        )
        return cmd.EXIT_OK
    iid = manifest["install_id"]
    typed = deps.typed(
        f"type the full install id ({iid}) to delete exactly the list above: "
    ).strip()
    if typed != iid:
        raise refused("the install id typed does not match; nothing was removed")
    # the shutdown proof: our marked units disabled and stopped (that must succeed), then the owner lock TAKEN through the descriptor chain
    ours = [u for u in lay.names.enable if u in plan.units]
    if ours:
        done = cmd.systemctl(deps, "disable", "--now", *ours)
        if done.returncode != 0:
            raise refused("systemd could not stop and disable the service: nothing was removed")
    try:
        lock = fs.take_lock(
            lay.xs / "state" / cmd.LOCK_NAME,
            deps.uid(),
            None if plan.lock_stat is None else (plan.lock_stat.dev, plan.lock_stat.inode),
        )
    except service_fs.LockRefused as exc:
        raise refused(
            f"{exc}: nothing was removed"
            + (" (the units were stopped and disabled)" if ours else "")
        ) from None
    except service_fs.UnsafePath as exc:
        raise refused(
            f"a symbolic link stands in the way of the owner lock ({exc}): nothing was removed"
        ) from None
    deleted: dict[str, list[Path]] = {}
    left: list[str] = []
    try:
        if purge:  # CL-962: again, with the lock held: the database may have been moved while the question waited
            try:
                away = service_release.database_away(fs, lay.xc, lay.xs)
            except (OSError, service_fs.UnsafePath):
                away = "it cannot be told whether the database is still there: nothing was removed"
            if away is not None:
                raise refused(away + (" (the units were stopped and disabled)" if ours else ""))
        if plan.key_db is not None:
            # CL-762: the service is stopped and the lock is held, so its record can no longer change: the keys it names join the plan HERE, before any
            # delete and before the database's own sha256 is taken again (the read opens it immutable: nothing is written next to it)
            try:
                rows = deps.db.service_key_files(plan.key_db)
                service_key_items(fs, rows, lay.xc / "secrets", manifest["install_id"], plan, {item.path for item in plan.items})
            except (OSError, service_fs.UnsafePath):
                plan.stays.append("the keys the service made: they could not be looked at, so none of them is removed")
        planned = {item.path for item in plan.items}
        # the database is quiet now (stopped, lock held): its sha256 is taken again HERE, for the same file (same device and inode), and that is what is checked right before it goes
        for item in plan.items:
            if item.label in ("data", "note"):
                now = fs.lstat(item.path)
                if now is not None and now.kind == "file" and (now.dev, now.inode) == (item.want.dev, item.want.inode):
                    item.want, item.digest = now, fs.digest(item.path)
        marked = plan.key_db is not None and leave_mark(fs, lay)
        for item in plan.items:
            if marked and item.path == lay.xs / "state":
                continue  # it holds the mark
            if item.path.name == ".owner-lock-v1" and database_there(fs, lay):
                continue  # the database was left after all, so its marker stays with it
            try:
                result = fs.remove_if(item.path, item.want, item.digest, item.target, item.single)
            except (OSError, service_fs.UnsafePath):
                result = "changed"
            if result == "deleted":
                deleted.setdefault(item.label, []).append(item.path)
            elif result == "changed":
                left.append(f"{item.path} (it changed since the plan, or has more than one hard link)")
            elif result == "not empty":
                try:
                    extra = [n for n in fs.names(item.path) if item.path / n not in planned]
                except (OSError, service_fs.UnsafePath):
                    extra = []
                if extra:
                    left += [
                        f"{item.path / n} (not in the plan: it appeared or was never recorded)"
                        for n in extra[:SHOWN]
                    ]
                    if len(extra) > SHOWN:
                        left.append(f"{item.path}: {len(extra) - SHOWN} more entries not in the plan")
                else:
                    left.append(f"{item.path} (a folder that still holds entries of the plan that were left)")
        if marked and drop_mark(fs, lay):
            planned.add(lay.xs / "state" / REMOVED)  # not data
            plan.stays.append(str(lay.xs / "state" / REMOVED))
    finally:
        lock.close()  # held until the last delete
    cmd.systemctl(deps, "daemon-reload")
    count = sum(len(v) for v in deleted.values())
    stayed = purge and database_there(fs, lay)
    partly = bool(left) or stayed
    deps.out(
        f"crewhub is {'only PARTLY removed' if partly else 'removed'}: {count} entries deleted."
        + (" Anything the plan did not delete is listed below." if purge else f" The data is kept in {lay.xs}.")
    )
    deps.out("removed:")
    for label, paths in deleted.items():
        if label == "release":
            tops = sorted({str(p) for p in paths if p.parent == lay.xd / "releases"})
            deps.out(f"  {len(paths)} entries of the release folders {', '.join(tops)}")
        else:
            for path in paths:
                deps.out(f"  {path}")
    for line in [*left, *plan.stays]:
        deps.out(f"left in place: {line}")
    if purge:
        line = keys_left_line(fs, lay.xc / "secrets", planned)
        if line and any(path.name == "crewhub.db" for path in deleted.get("data", [])):  # only when THIS run removed the database
            deps.out(line)
        remaining = unlisted_under(fs, lay.xs, planned)
        for item in plan.items:  # planned entries of the data folder that are still there (changed, hard-linked, ...)
            try:
                if lay.xs in item.path.parents and item.kind != "dir" and fs.lstat(item.path) is not None:
                    remaining.append(str(item.path))
            except (OSError, service_fs.UnsafePath):
                remaining.append(str(item.path))
        if remaining:
            deps.out(NOT_GONE)
            for line in remaining:
                deps.out(f"  {line}")
    if stayed:
        deps.out(f"The database is still there: {lay.xs / 'state' / DATABASES[0]}")
        if purge_takes_it(fs, lay):
            deps.out("To remove it, install crewhub again and then run: crewhub service purge-my-data. That also removes ALL your uploads and backups.")
    if not lay.names.darwin:
        deps.out("Lingering for your account was left on (`loginctl disable-linger` turns it off).")
    return cmd.EXIT_OK
