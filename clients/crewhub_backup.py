#!/usr/bin/env python3
"""The daily backup of the crewhub SERVICE (CL-536 slice 4). Installed as `XD/bin/crewhub-backup`; run by crewhub-backup.service (timer, 02:30).

No argument. It reads the manifest `XC/service.json` (the uploads flag), makes ONE daily snapshot folder (`service_backup.make_daily`: the online
SQLite backup, integrity-checked, a SHA256SUMS, the uploads archive only when the flag is on), prunes to the newest 7 `-daily` folders, and records
the outcome in `XS/backup/last-daily.json` for `crewhub service status`. It never touches the API: the SQLite online backup reads a running
database, and it takes no lock. A failure is recorded (status goes red), is one sentence without a path, and ends with exit 1 (the unit fails);
it never stops the service. Standard library only; the siblings `service_backup.py` sit beside it.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # CL-491: the siblings below are imported from XD/bin; no __pycache__ there, which the uninstall does not know (it would keep XD)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_backup  # noqa: E402


def run(home: str | None = None, *, free_bytes: int | None = None) -> int:
    home = home or os.environ.get("HOME", "")
    if not home.startswith("/"):
        print("crewhub-backup: HOME is not an absolute folder", file=sys.stderr)
        return 6
    xc, xs = Path(home) / ".config" / "crewhub-loops", Path(home) / ".local" / "state" / "crewhub-loops"
    backup = xs / "backup"
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:  # the run is marked FAILED first and replaced by its outcome: a run that dies half way (a full disk, a kill) leaves the status red
        backup.mkdir(mode=0o700, exist_ok=True)
        service_backup.write_last(backup, {"ok": False, "at": at, "error": "the last run did not finish"})
    except OSError:
        pass
    folder = None
    try:
        uploads = json.loads((xc / "service.json").read_text()).get("uploads_backup") is True
        folder, schema = service_backup.make_daily(xs)
        removed = service_backup.prune_daily(backup)
        archive = service_backup.make_uploads(xs, free_bytes=free_bytes) if uploads else None
        note = "uploads off" if not uploads else (f"uploads {archive.name}" if archive else "uploads unchanged since the last copy")
        service_backup.write_last(backup, {"ok": True, "at": at, "name": folder.name, "schema": schema, "uploads": uploads, "pruned": len(removed)})
        print(f"crewhub-backup: ok ({folder.name}, schema {schema}, {note}, {len(removed)} old removed)")
        return 0
    except Exception as exc:  # noqa: BLE001 - whatever happened is recorded, in one sentence without a path
        why = str(exc) if isinstance(exc, service_backup.BackupFailed) else f"an error stopped the backup ({type(exc).__name__})"
        made = {"name": folder.name} if folder is not None else {}  # CL-662: a refusal after the database snapshot was made says which snapshot it is
        try:
            service_backup.write_last(backup, {"ok": False, "at": at, "error": why, **made})
        except OSError:
            pass
        print(f"crewhub-backup: FAILED: {why}" + (f" (the database snapshot {folder.name} was made)" if folder is not None else ""), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
