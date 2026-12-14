"""CL-768 slice 3b: `HostKeys.enroll` refuses a NEW non-local host, so a test that needs "another computer" records it
as an install made before CL-768 did: the host row and its key's digest, written as the old `enroll` wrote them
(never a real key; the digest comes from a key made in the test)."""

from crewhub_loops.auth.agents import fingerprint_of
from crewhub_loops.db.connection import Database
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso


def record_other_host(db: Database, label: str, digest: str) -> tuple[str, str]:
    """Another recorded host (`is_local` 0) with one live key; returns (host id, fingerprint)."""
    host_id, fingerprint, now = new_id(PREFIXES["host"]), fingerprint_of(digest), now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, ?, 0, ?)",
            (host_id, label, now),
        )
        conn.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES (?, ?, ?, ?)",
            (fingerprint, host_id, digest, now),
        )
    return host_id, fingerprint
