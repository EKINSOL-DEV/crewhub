"""`crewhub-agents`: register, list and revoke agent keys (PLAN §7a), import the lanes.

    docker compose run --rm -v /etc/<org>/secrets/crewhub-loops:/keys:ro api \\
        crewhub-agents register loop-lead --key-file /keys/agent-loop-lead.key

Only the sha256 digest and its 12-character fingerprint are stored; the key is read from a file
(never argv) and is never printed. Revocation is persistent and survives reseeding; deleting
the key file does NOT revoke.

    docker compose run --rm -v ~/.config/ekinsol:/inv/cfg:ro -v <ops dir>:/inv/ops:ro api \\
        crewhub-agents import-lanes --tsv /inv/cfg/agents.tsv --models-md /inv/ops/MODELS.md \\
        --nameplates /inv/ops/nameplates.toml --dry-run

`import-lanes` (CL-41 AG1b) reads the three files and replaces the inventory in the database; the
files stay the source and are opened for reading only, from the approved directories
(`CHL_INVENTORY_DIRS`), never through a symbolic link. `--dry-run` works on a copy of the database
in memory: it writes nothing, migrates nothing, and prints the same report. A row that does not
parse is listed with its file and line; the others are imported. The session of an agent is never
changed.
"""

import argparse
import os
import sqlite3
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

from crewhub_loops.auth.agents import AgentKeyError, AgentKeys
from crewhub_loops.auth.cli_common import close_db, full_disk, open_db
from crewhub_loops.db.connection import Database
from crewhub_loops.db.drain import DrainRequired
from crewhub_loops.db.migrate import SchemaNewer, current_version, discover, exit_newer, migrate
from crewhub_loops.domain import inventory, journal_days
from crewhub_loops.settings import Settings


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crewhub-agents", description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", allow_abbrev=False, help="list agents and key fingerprints")
    register = sub.add_parser(
        "register", allow_abbrev=False, help="store the digest of a key file for an agent"
    )
    register.add_argument("name")
    which = register.add_mutually_exclusive_group(required=True)
    which.add_argument("--key-file")
    which.add_argument(
        "--digest-stdin",
        action="store_true",
        help="the sha256 digest of an AGENT key, from stdin (the key stays on its machine)",
    )
    register.add_argument("--scope", choices=("agent", "admin"), default="agent")
    revoke = sub.add_parser(
        "revoke", allow_abbrev=False, help="revoke one key (--fingerprint) or all keys of an agent"
    )
    revoke.add_argument("name")
    revoke.add_argument("--fingerprint")
    lanes = sub.add_parser(
        "import-lanes", allow_abbrev=False, help="replace the inventory by what the files hold"
    )
    lanes.add_argument("--tsv", required=True, help="agents.tsv")
    lanes.add_argument("--models-md", required=True, help="MODELS.md")
    lanes.add_argument("--nameplates", required=True, help="nameplates.toml")
    lanes.add_argument("--dry-run", action="store_true", help="write nothing, print the report")
    return parser


def _open_without_links(path: Path) -> int:
    """Open `path` for reading, one step at a time from `/`: every directory through its own
    descriptor, opened relative to the one before and without following a link, and the file
    relative to its verified directory. What is swapped on the way, a directory or the file, is
    either refused or no longer on the way: the descriptors hold what was checked."""
    parts = path.parts[1:]
    walk = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    read = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOCTTY
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            try:
                opened = os.open(part, read if last else walk, dir_fd=directory)
            except OSError as exc:
                try:
                    found = os.stat(part, dir_fd=directory, follow_symlinks=False)
                except OSError:
                    raise exc from None
                if stat.S_ISLNK(found.st_mode):
                    raise inventory.ImportRefused(
                        "symlink", "the path goes through a symbolic link"
                    ) from None
                raise
            if last:
                return opened
            os.close(directory)
            directory = opened
    finally:
        os.close(directory)
    raise inventory.ImportRefused("location", "the file is in no approved directory")


def read_agent_key_file(path: str) -> str:
    filename = Path(path)
    if not filename.is_absolute():
        filename = Path.cwd() / filename
    try:
        fd = _open_without_links(filename)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o400
            ):
                raise AgentKeyError("key file must be an owned regular 0400 file")
            raw = os.read(fd, 128)
        finally:
            os.close(fd)
        return raw.decode("ascii").rstrip("\r\n")
    except (OSError, UnicodeError, inventory.ImportRefused):
        raise AgentKeyError("key file is not usable") from None


def read_inventory_file(path: str, approved: Sequence[str]) -> str:
    """One file of the inventory, read and never written.

    The path lies, as it is written, under one of the approved directories
    (`CHL_INVENTORY_DIRS`), and no step of it is a symbolic link (`_open_without_links`), so where
    it is written is where it is. The file is opened without waiting (a FIFO does not block) and
    checked on its descriptor: a regular file of at most `MAX_BYTES`. A key file is never one of
    them."""
    given = Path(os.path.abspath(path))
    roots = [Path(os.path.normpath(root)).parts for root in approved if os.path.isabs(root)]
    if not any(len(given.parts) > len(root) and given.parts[: len(root)] == root for root in roots):
        raise inventory.ImportRefused("location", "the file is in no approved directory")
    if given.suffix in (".key", ".pem") or "secrets" in given.parts:
        raise inventory.ImportRefused("key_file", "this is a key file, not a file of the inventory")
    descriptor = _open_without_links(given)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise inventory.ImportRefused("not_a_file", "this is not a regular file")
        if opened.st_size > inventory.MAX_BYTES:
            raise inventory.ImportRefused("too_large", "the file is larger than the import reads")
        data = b""
        while len(data) <= inventory.MAX_BYTES:
            chunk = os.read(descriptor, inventory.MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(descriptor)
    if len(data) > inventory.MAX_BYTES:
        raise inventory.ImportRefused("too_large", "the file is larger than the import reads")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise inventory.ImportRefused("encoding", "the file is not UTF-8 text") from None


def open_for_import(settings: Settings, *, dry_run: bool) -> Database:
    """The database of an import. Neither run migrates or seeds the database of the API.

    A dry run works on a copy in memory, made with the SQLite backup API from the database opened
    read-only; the copy is brought to the schema of this code, the database is not touched. The
    real run opens the database as the API does and refuses one that is not at that schema."""
    if not settings.db_path.is_file():
        raise inventory.ImportRefused("no_database", "there is no database: start the API first")
    expected = len(discover())
    if dry_run:
        uri = f"file:{quote(str(settings.db_path))}?mode=ro"
        source = sqlite3.connect(uri, uri=True, timeout=settings.busy_timeout_ms / 1000)
        copy = Database(":memory:")
        try:
            with copy.exclusive("a private in-memory copy: the backup target") as copy_conn:
                source.backup(copy_conn)
        finally:
            source.close()
        try:
            with copy.exclusive("a private in-memory copy: its own migration") as copy_conn:
                migrate(copy_conn)
        except DrainRequired as exc:  # the drain rule holds for a copy too: say it plainly
            raise inventory.ImportRefused("drain", str(exc)) from None
        except SchemaNewer as exc:  # CL-292: the database is newer than this program
            exit_newer(exc)
        return copy
    try:
        db = Database(settings.db_path, busy_timeout_ms=settings.busy_timeout_ms)
    except SchemaNewer as exc:  # CL-292: refused before any write, exit 3
        exit_newer(exc)
    with db.exclusive("command line: one read of the schema version") as conn:
        version = current_version(conn)
    if version != expected:
        db.close()
        raise inventory.ImportRefused(
            "schema", "the database is not at the schema of this code: start the API first"
        )
    return db


def _import_lanes(args: argparse.Namespace) -> int:
    settings = Settings()
    # The files first: a file that cannot be read stops the run before the database is opened.
    texts = {
        inventory.TSV: read_inventory_file(args.tsv, settings.inventory_dirs),
        inventory.MODELS_MD: read_inventory_file(args.models_md, settings.inventory_dirs),
        inventory.NAMEPLATES: read_inventory_file(args.nameplates, settings.inventory_dirs),
    }
    db = open_for_import(settings, dry_run=args.dry_run)
    if not args.dry_run:
        journal_days.command_begins(db)
    try:
        report = inventory.import_inventory(
            db, texts, dry_run=args.dry_run, owner_user_id=settings.owner_user_id
        )
    finally:
        close_db(db)
    print(inventory.render(report))
    return 0


def _run(argv: Sequence[str] | None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "import-lanes":
        try:
            return _import_lanes(args)
        except inventory.ImportRefused as exc:
            print(f"error: {exc} [{exc.code}]", file=sys.stderr)
        except OSError as exc:
            print(f"error: {exc.strerror or exc}", file=sys.stderr)
        except sqlite3.Error as exc:
            print(f"error: the database: {exc}", file=sys.stderr)
        return 1
    db = open_db()
    keys = AgentKeys(db)
    try:
        if args.command == "list":
            for agent in keys.list_agents(with_keys=True):
                flag = " disabled" if agent.disabled else ""
                print(f"{agent.id:<14} {agent.role:<7}{flag}")
                for key in agent.keys:
                    state = f"revoked {key.revoked_at}" if key.revoked_at else "active"
                    print(f"    {key.fingerprint}  {state}")
        elif args.command == "register":
            if args.digest_stdin:
                if args.scope != "agent":
                    raise AgentKeyError("a digest registers an agent key only")
                fingerprint = keys.register_digest(
                    args.name, sys.stdin.read(129).strip(), scope="agent"
                )
            else:
                fingerprint = keys.register(
                    args.name, read_agent_key_file(args.key_file), scope=args.scope
                )
            print(f"registered key {fingerprint} for {args.name}")
        elif args.command == "revoke":
            revoked = keys.revoke(args.name, args.fingerprint)
            print(f"revoked {len(revoked)} key(s) of {args.name}")
    except AgentKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc.strerror or exc}", file=sys.stderr)  # never echoes the path's content
        return 1
    finally:
        close_db(db)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _run(argv)
    except (sqlite3.Error, OSError) as exc:
        return full_disk(exc)


if __name__ == "__main__":
    raise SystemExit(main())
