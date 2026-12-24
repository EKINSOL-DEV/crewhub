"""`crewhub-users`: manage accounts without the API (first password, lockout repair).

    docker compose exec api crewhub-users set-password owner          # prompts (or stdin)
    docker compose exec -T api crewhub-users set-password owner --password-file /run/x

Passwords come from a tty prompt, stdin or `--password-file`, never from argv (`ps` shows argv).

This is a trusted host tool (a shell on the host is the owner's): it is not subject to the API's
owner-only rules (CL-91) and is the recovery path when an account needs repair (`set-role`,
`enable`, `set-password`). Every change is audited as the `system` principal with `via: host`.
"""

import argparse
import sqlite3
import sys
from collections.abc import Sequence

from crewhub_loops import has_run
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.cli_common import close_db, full_disk, open_db, read_secret
from crewhub_loops.auth.service import HOST, AuthService
from crewhub_loops.settings import Settings


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crewhub-users", description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", allow_abbrev=False, help="list the accounts")
    set_pw = sub.add_parser(
        "set-password", allow_abbrev=False, help="set or replace a password (revokes sessions)"
    )
    set_pw.add_argument("id")
    set_pw.add_argument("--password-file", help="read the password from this file")
    role = sub.add_parser("set-role", allow_abbrev=False, help="make an account admin or member")
    role.add_argument("id")
    role.add_argument("role", choices=["admin", "member"])
    for name, text in (
        ("enable", "enable an account"),
        ("disable", "disable an account (revokes sessions)"),
    ):
        sub.add_parser(name, allow_abbrev=False, help=text).add_argument("id")
    create = sub.add_parser("create", allow_abbrev=False, help="create an account")
    create.add_argument("id")
    create.add_argument("--name")
    create.add_argument("--role", default="member", choices=["admin", "member"])
    create.add_argument("--password-file", help="read the password from this file")
    return parser


def _run(argv: Sequence[str] | None) -> int:
    args = _parser().parse_args(argv)
    db = open_db()
    service = AuthService(db)
    try:
        if args.command == "list":
            for user in service.store.list_users():
                flags = ["disabled"] if user.disabled else []
                flags.append("password" if user.has_password else "no-password")
                print(f"{user.id:<20} {user.role:<8} {','.join(flags)}")
        elif args.command == "set-password":
            service.set_password(args.id, read_secret(args.password_file, prompt="password: "))
            print(f"password set for {args.id}")
        elif args.command == "set-role":
            service.update_user(args.id, role=args.role, acting=HOST)
            print(f"{args.id} is now {args.role}")
        elif args.command in ("enable", "disable"):
            service.update_user(args.id, disabled=args.command == "disable", acting=HOST)
            print(f"{args.id} {args.command}d")
        elif args.command == "create":
            password = (
                read_secret(args.password_file, prompt="password: ") if args.password_file else None
            )
            user = service.create_user(
                args.id, args.name or args.id, args.role, password, acting=HOST
            )
            has_run.remember(Settings(), db)  # CL-962
            print(f"created {user.id} ({user.role})")
    except ApiError as exc:
        print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc.strerror or exc}", file=sys.stderr)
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
