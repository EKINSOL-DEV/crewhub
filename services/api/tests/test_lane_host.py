"""CL-532 slice A, the ONE test (in memory, no process): a lane gets its host only from the authenticated host key that answered its start; every other write of its session or pane clears it; the check refuses
a missing, other, disabled or folders-only host; a recovered host keeps its id and so its lanes."""

import re
import secrets
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agents, inventory, lane_host
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import lead_starts as ls
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.timeutil import now_iso
from other_host import record_other_host
from owner_id import OWNER_ID
from repo_files import files_in
from world_db import migrated

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
HOME = rules.agent_home()


def host(db: Database, label: str) -> tuple[str, str]:
    """A host enrolled with a generated key (never a real one); returns (key, id of the AUTHENTICATED identity)."""
    key = "chh_" + secrets.token_urlsafe(32)
    # CL-768 (one device): the first host is THE local host (this install's computer); a later one another recorded host
    first = db.query_one("SELECT 1 FROM hosts WHERE is_local = 1") is None
    if first:
        HostKeys(db).enroll(label, host_key_digest(key), local=True)
    elif db.query_one("SELECT 1 FROM hosts WHERE label = ?", (label,)) is None:
        record_other_host(db, label, host_key_digest(key))  # CL-768 3b: recorded before
    else:
        HostKeys(db).enroll(label, host_key_digest(key))  # a recorded host's recovery (a new key)
    identity = HostKeys(db).lookup(key)
    assert identity is not None
    return key, identity.id


def lane_host_of(db: Database) -> str | None:
    return db.query_one("SELECT host_id FROM agent_lanes WHERE agent_id = 'boing'")["host_id"]


def refused(db: Database, polling: str) -> bool:
    try:
        lane_host.require_lane_host(db, "boing", polling)
    except ApiError as err:
        return err.code == "no_host"
    return False


def test_cl532_a_the_lane_host_is_set_only_by_the_hosts_own_key_and_cleared_by_every_other_write() -> (
    None
):
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in ((OWNER_ID, "user"), ("boing", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, desired_model, desired_effort, lifecycle, sort)"
            " VALUES ('la_boing', 'boing', 's', 'boing', 'claude', 'w1:p1', 'w1', ?, 'm', 'medium', 'fixed', 1)",
            (HOME,),
        )
    key_a, a = host(db, "mac-a")
    _, b = host(db, "mac-b")
    assert refused(db, a)  # a lane nobody registered
    request = ls.request_start(db, "boing", OWNER_ID)
    ls.open_for_host(db, a)
    with pytest.raises(ApiError):
        ls.answer(
            db, None, b, request["id"], "ok", "w2:p1"
        )  # another host's key cannot answer, so cannot set it
    assert lane_host_of(db) is None
    ls.answer(db, None, a, request["id"], "ok", "w2:p1")  # the claiming host's own authenticated id
    assert lane_host.require_lane_host(db, "boing", a)["pane"] == "w2:p1"
    assert (
        refused(db, b) and refused(db, "") and refused(db, "boing")
    )  # another host, none, an agent name

    def bind() -> None:
        with db.write() as conn:
            conn.execute("UPDATE agent_lanes SET host_id = ? WHERE agent_id = 'boing'", (a,))

    bind()  # a disabled host and the folders-only key are refused although the id matches
    with db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 1 WHERE id = ?", (a,))
    assert refused(db, a)
    with db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 0 WHERE id = ?", (a,))
    assert not refused(db, a)
    _, folders = host(db, FOLDERS_ONLY_LABEL)
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET host_id = ? WHERE agent_id = 'boing'", (folders,))
    assert refused(db, folders)

    bind()  # a host whose key was lost and recovered keeps its id, so its lane stays its own
    HostKeys(db).revoke(a, HostKeys(db).lookup(key_a).fingerprint, actor_id=OWNER_ID)  # type: ignore[union-attr]
    _, again = host(db, "mac-a")
    assert again == a and not refused(db, again)

    agent_admin.patch_agent(  # reset path 1: the owner changes the agent's session
        db, None, actor_id=OWNER_ID, owner_user_id=OWNER_ID, name="boing",
        revision=db.query_one("SELECT revision FROM agents WHERE principal_id = 'boing'")["revision"],
        changes={"herdr_session": "s2"}, authorization=OWNER,
    )  # fmt: skip
    assert lane_host_of(db) is None
    bind()
    agents.upsert_lane(  # reset path 2: write_lane_in_tx (an owner lane.set)
        db, None, actor=OWNER, name="boing", session="s2", pane="w3:p1", kind="claude", model="m",
        effort="medium", cwd=HOME, account_dir=None, account_id=1,
    )  # fmt: skip
    assert lane_host_of(db) is None

    def edit(session: str, pane: str, model: str) -> None:
        agents.upsert_lane(
            db, None, actor=OWNER, name="boing", session=session, pane=pane, kind="claude",
            model=model, effort="medium", cwd=HOME, account_dir=None, account_id=1,
        )  # fmt: skip

    edit("s2", "w3:p1", "m")  # CL-711: a lane without a computer stays without one
    assert lane_host_of(db) is None
    bind()
    edit("s2", "w3:p1", "m2")  # CL-711: an edit of only the model keeps the computer
    assert lane_host_of(db) == a
    edit("s2", "w4:p1", "m2")  # CL-711: an edit of the pane clears it
    assert lane_host_of(db) is None
    bind()
    with db.write() as conn:  # the agent's session moves, so a lane write may name it
        conn.execute("UPDATE agents SET herdr_session = 's3' WHERE principal_id = 'boing'")
    edit("s3", "w4:p1", "m2")  # CL-711: an edit of the session clears it
    assert lane_host_of(db) is None
    with db.write() as conn:
        conn.execute("UPDATE agents SET herdr_session = 's2' WHERE principal_id = 'boing'")
    edit("s2", "w4:p1", "m2")
    bind()
    with db.write() as conn:  # the owner rolled the authority back to the files: an import may run
        conn.execute("UPDATE meta SET value = 'files' WHERE key = 'lanes_authority'")
    head = "# session\tname\tkind\tpane\tcwd\tresume-session-id\textra-args\tenv\n"
    row = f"s2\tboing\tclaude\t{{}}\t{HOME}/proj\t-\t--model opus\t\n"
    texts = {"agents.tsv": head + row.format("p9"), "MODELS.md": "", "nameplates.toml": ""}
    inventory.import_inventory(db, texts)  # reset path 3: the inventory import moves the pane
    assert lane_host_of(db) is None
    bind()
    inventory.import_inventory(db, texts)  # the same pane again changes nothing: the binding stays
    assert lane_host_of(db) == a

    # reset path 4 (record_pane, the owner's pane continuation) and any future writer: no statement
    # that sets a lane's session or pane may leave `host_id` out, except the host's own write
    src = Path(agents.__file__).parent
    for path in files_in(src, "*.py"):
        text = path.read_text()
        for at in (m.start() for m in re.finditer(r'"UPDATE agent_lanes SET', text)):
            stmt = re.sub(r'"\s*"', "", text[at : at + 600]).split("WHERE")[
                0
            ]  # the joined literals
            if re.search(r"\b(session|pane) = \?", stmt) and path.name != "lead_starts.py":
                assert "host_id" in stmt, (path.name, stmt)
