"""CL-532 slice F, the server part: `AgentOut.terminal` is true only when the agent's lane names a computer that is enabled and keyed (the pane's view can open), false without a host, for a disabled computer, for a computer without a live key
and for the folders-only key; it is ONE boolean (never the computer's id or name); and the server's real serialized AgentOut meets the web's `AgentOut` type: every key the server sends is a field of the TypeScript interface and `terminal` is a boolean."""

import json
import re
from pathlib import Path

from crewhub_loops.api.routers.agents import agent_out
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.hosts import FOLDERS_ONLY_LABEL
from crewhub_loops.timeutil import now_iso
from other_host import record_other_host


def world() -> tuple[Database, dict[str, str]]:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    hosts = {}
    for label in ("mac-a", "mac-off", "mac-nokey", FOLDERS_ONLY_LABEL):
        key = "chh_" + label.replace("-", "x")[:8].ljust(43, "Z")
        if label == "mac-a":  # CL-768: THE local host; the others were recorded before
            host_id, _, _ = HostKeys(db).enroll(label, host_key_digest(key), local=True)
        else:
            host_id, _ = record_other_host(db, label, host_key_digest(key))
        hosts[label] = host_id
    with db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 1 WHERE id = ?", (hosts["mac-off"],))
        conn.execute(
            "UPDATE host_keys SET revoked_at = ? WHERE host_id = ?", (now, hosts["mac-nokey"])
        )
        for name, host in (
            ("a-ok", "mac-a"),
            ("a-none", None),
            ("a-off", "mac-off"),
            ("a-nokey", "mac-nokey"),
            ("a-folders", FOLDERS_ONLY_LABEL),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, desired_model, desired_effort, lifecycle, sort, host_id)"
                " VALUES (?, ?, 's', ?, 'claude', 'w1:p1', 'w1', '/home/x', 'm', 'medium', 'fixed', 1, ?)",
                (f"la_{name}", name, name, None if host is None else hosts[host]),
            )
    return db, hosts


def test_the_terminal_flag_is_true_only_for_an_enabled_keyed_computer_and_is_a_plain_boolean_the_web_type_has() -> (
    None
):
    db, hosts = world()
    agents = {a.id: a for a in AgentKeys(db).list_agents(with_keys=False)}
    assert {k: v.terminal for k, v in agents.items()} == {
        "a-ok": True,
        "a-none": False,
        "a-off": False,
        "a-nokey": False,
        "a-folders": False,
    }
    served = agent_out(agents["a-ok"], with_keys=False).dump()  # the route's own serializer
    assert served["terminal"] is True
    assert all(
        host not in json.dumps(served) for host in hosts.values()
    )  # never the computer's id or name (only the boolean)
    assert "mac-a" not in json.dumps(served)
    # the web's type: every key of the real answer is a field of `interface AgentOut`, and `terminal` is a boolean there
    api = Path(__file__).resolve().parents[3] / "apps" / "web" / "src" / "api"
    types = (api / "types.ts").read_text() + (
        api / "types.generated.ts"
    ).read_text()  # CL-592.2: a type may live in the generated file
    body = re.search(r"export interface AgentOut \{(.*?)\n\}", types, re.S)
    assert body is not None
    fields = dict(re.findall(r"^\s{2}(\w+)\??:\s*([^\n/]+)", body.group(1), re.M))
    assert set(served) - {"revision"} <= set(fields), set(served) - set(fields)
    assert fields["terminal"].strip() == "boolean"
