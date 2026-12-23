"""`crewhub-hosts`: enrol a machine's report key (CL-43 O3a, PLAN-crewhub-loops-onboarding §3.1).

    docker compose … exec -T api crewhub-hosts enroll --label my-laptop --digest-stdin [--local]

The machine makes its own key (`chh_` + 43 characters, a 0400 file) and sends only the sha256
DIGEST of it on stdin; the key never reaches the server. The command prints the host id the
machine reports as (`PUT /api/hosts/{id}/report`). It opens the database like `crewhub-agents`
does, so it refuses while a migration is pending and an agent action is in flight (the drain
rule, `docs/deploy.md`). Builders never run it against production: the operator does, on the host.
"""

import argparse
import sqlite3
import sys
from collections.abc import Sequence

from crewhub_loops.auth.cli_common import close_db, full_disk, open_db
from crewhub_loops.auth.hosts import HostKeyError, HostKeys


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crewhub-hosts", description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    enroll = sub.add_parser(
        "enroll", allow_abbrev=False, help="store the digest of a host key (read from stdin)"
    )
    enroll.add_argument("--label", required=True)
    enroll.add_argument("--digest-stdin", action="store_true", required=True)
    enroll.add_argument("--local", action="store_true", help="the machine this install runs on")
    return parser


def _run(argv: Sequence[str] | None) -> int:
    args = _parser().parse_args(argv)
    digest = sys.stdin.read(256).strip()  # never from argv; a digest is 64 characters
    db = open_db()
    try:
        host_id, fingerprint, created = HostKeys(db).enroll(args.label, digest, local=args.local)
    except HostKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        close_db(db)
    state = "enrolled" if created else "already enrolled"
    print(f"{state} host {host_id} (key {fingerprint})")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _run(argv)
    except (sqlite3.Error, OSError) as exc:
        return full_disk(exc)


if __name__ == "__main__":
    raise SystemExit(main())
