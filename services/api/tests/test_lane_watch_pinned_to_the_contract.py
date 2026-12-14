"""CL-690: what the lane-watch watcher SENDS the server's contract accepts, and what the host files COPIED from the server equals the server's.

The host side (`clients/lane_sweep.py`, `lane_signals.py`, `lane_spool.py`, `crewhub_restore.py`, `scripts/lane-watch`, `scripts/team-probe.sh`) is standard
library only and cannot import the server, so it carries hand-copied limits and patterns. A copy that drifts makes the server refuse EVERY batch (once it did:
`lane-watch parserVersion made the server reject every batch`, #235). Two invariants, for honest mistakes (a copy edited on one side), not for a hostile caller:

1. each of the three bodies the watcher builds (a sweep's `Batch.body`, the spool's count-only batch, the full-spool heartbeat) is taken by
   `LaneObservations.model_validate`. The heartbeat is built by the WATCHER's own code: `scripts/lane-watch` is loaded as a module (its `main` does not run) and
   `Watcher.heartbeat` is called with a recording `put` and a fake spool and clock: nothing is started, nothing is sent.
2. every copied constant equals the server's own value, the pane id pattern's copies equal `ids.PANE_ID_PATTERN`, and team-probe.sh's
   `MODEL` equals `ids.OBSERVED_MODEL_PATTERN`.

In memory: no process, no file, no network, no database."""

import ast
import importlib.machinery
import importlib.util
import inspect
import re
import typing
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import crewhub_restore
import lane_jobs
import lane_signals
import lane_spool
import lane_sweep
import pytest
from pydantic import ValidationError

from crewhub_loops import ids
from crewhub_loops.contracts import lanes as server

ROOT = Path(__file__).resolve().parents[3]
LANE_WATCH = ROOT / "scripts" / "lane-watch"
TEAM_PROBE = ROOT / "scripts" / "team-probe.sh"


def load_lane_watch() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("lane_watch_under_test", str(LANE_WATCH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)  # defines the watcher; `main` runs only under `__main__`
    return module


def sweep_body() -> dict[str, Any]:
    """A sweep's body from the host's own `Obs` and `Batch`, written so that EVERY key the host can put in it appears at least once: a lane with a signal
    (`signal`), a lane with a job count (`jobs.count`), a lane the gate queue proves waiting, a session whose listing failed (`error`), a parser version and a gate status."""
    read_at = 1.8e9
    obs = (
        lane_sweep.Obs(
            session="main", name="dev-1", pane="w1:p1", agent_session="a1", status="idle",
            seq=5, seq_gap=2, context="a context line", signal=("dialog", "trust_dialog"), signal_read=True,
            jobs=("positive", 3, read_at), gate_match="pid",
        ),
        lane_sweep.Obs(
            session="main", name="dev-2", pane="w1:p2", agent_session="", status="done",
            seq=1, seq_gap=0, context="", jobs=("known_zero", 0, read_at),
        ),
        lane_sweep.Obs(
            session="main", name="dev-3", pane="w1:p3", agent_session="", status="working",
            seq=1, seq_gap=0, context="",
        ),
    )  # fmt: skip
    batch = lane_sweep.Batch(
        observed_at="2026-11-12T10:00:00.000Z",
        observations=obs,
        coverage=(("main", True, None, 3), ("other", False, "timeout", 0)),
        full=True,
        skipped_reads=2,
        invalid=0,
    )
    return batch.body("host-a", 5, "p1", 12, False, "ok")


def heartbeat_body() -> dict[str, Any]:
    """What `Watcher.heartbeat` of `scripts/lane-watch` puts: its own code, a recording `put`, a fake spool of 12 rows and a fake clock."""
    watch = load_lane_watch()
    sent: list[dict[str, Any]] = []
    watcher = watch.Watcher(
        sessions=["main"], host="host-a", herdr=None, put=sent.append,
        spool=SimpleNamespace(rows=12), rules=None, mono=lambda: 1000.0, wall=lambda: 1.8e9,
    )  # fmt: skip
    watcher.heartbeat()
    assert len(sent) == 1, "the heartbeat did not put exactly one body"
    return sent[0]


def test_the_three_bodies_the_watcher_builds_are_taken_by_the_contract() -> None:
    sweep = sweep_body()
    bodies = {
        "a sweep (Batch.body)": sweep,
        "the spool's count-only batch": lane_spool._count_only(sweep, 7, 1),
        "the heartbeat of a full spool": heartbeat_body(),
    }
    for what, body in bodies.items():
        taken = server.LaneObservations.model_validate(body)
        assert taken.host == "host-a", what
    assert bodies["the heartbeat of a full spool"]["overflow"] is True
    assert (
        server.LaneObservations.model_validate(
            bodies["the spool's count-only batch"]
        ).compacted_rows
        == 7
    )
    # the check bites: the contract refuses a key it does not know, so "taken" means every key of the body is one it has
    with pytest.raises(ValidationError):
        server.LaneObservations.model_validate({**sweep, "unknownKey": 1})


def _literal(annotation: Any) -> set[str]:
    return set(typing.get_args(annotation))


def _max_of(model: Any, field: str) -> int:
    """The `le` of a field, read from the model's own schema (the limit the route enforces)."""
    return int(model.model_json_schema(by_alias=True)["properties"][field]["maximum"])


def _unanchored(pattern: str) -> str:
    return pattern.removeprefix("^").removesuffix("$").removesuffix(r"\Z")


def test_every_copied_limit_and_pattern_equals_the_servers() -> None:
    watch = load_lane_watch()
    lane = server.ObservedLane
    schema = server.LaneObservations.model_json_schema(by_alias=True)
    lane_props = schema["$defs"]["ObservedLane"]["properties"]
    # (the host copy, the server's value), by the file and constant the host names it in; a pattern by its exact text
    same: dict[str, tuple[Any, Any]] = {
        "lane_sweep.STATUSES": (set(lane_sweep.STATUSES), _literal(server.LaneStatus)),
        "lane_sweep.MAX_LANES": (lane_sweep.MAX_LANES, schema["properties"]["lanes"]["maxItems"]),
        "lane_sweep.MAX_SESSIONS": (lane_sweep.MAX_SESSIONS, schema["properties"]["sessions"]["maxItems"]),
        "lane_sweep.MAX_SEQ": (lane_sweep.MAX_SEQ, _max_of(lane, "seq")),
        "lane_sweep.MAX_SWEEP_MS": (lane_sweep.MAX_SWEEP_MS, _max_of(server.LaneObservations, "sweepMs")),
        "lane_sweep.SIGNAL_KINDS": (set(lane_sweep.SIGNAL_KINDS), _literal(server.SignalKind)),
        "lane_sweep.SESSION_RE": (lane_sweep.SESSION_RE.pattern, server.SESSION_RE.pattern),
        "lane_sweep.NAME_RE": (lane_sweep.NAME_RE.pattern, ids.PRINCIPAL_ID_RE.pattern),
        "lane_sweep.PANE_RE": (lane_sweep.PANE_RE.pattern, ids.PANE_ID_PATTERN),
        "lane_sweep.AGENT_SESSION_RE": (lane_sweep.AGENT_SESSION_RE.pattern, server.AGENT_SESSION_RE.pattern),
        "lane_sweep.RULE_RE": (lane_sweep.RULE_RE.pattern, server.RULE_RE.pattern),
        "lane_sweep.PARSER_VERSION_RE": (lane_sweep.PARSER_VERSION_RE.pattern, server.TOKEN_RE.pattern),
        "lane_sweep.CONTEXT_MAX": (lane_sweep.CONTEXT_MAX, lane_props["contextLine"]["maxLength"]),
        "lane_signals.KINDS": (set(lane_signals.KINDS), _literal(server.SignalKind)),
        "lane_signals.STATUSES": (set(lane_signals.STATUSES), _literal(server.LaneStatus)),
        "lane_spool.MAX_COMPACTED": (lane_spool.MAX_COMPACTED, _max_of(server.LaneObservations, "compactedRows")),
        "lane-watch.MAX_SESSIONS": (watch.MAX_SESSIONS, server.MAX_SESSIONS),
        "lane-watch.HOST_RE": (watch.HOST_RE.pattern, server.HOST_RE.pattern),
        "lane-watch.UNWATCHED_MAX": (watch.UNWATCHED_MAX, server.UNWATCHED_MAX),  # CL-735
    }  # fmt: skip
    wrong = []
    for name, (copy, theirs) in same.items():
        if (
            copy != theirs
        ):  # a pattern is compared by its EXACT text, anchors included: a copy that lost its `$` or `^` would send what the server refuses
            wrong.append(f"{name}: host {copy!r}, server {theirs!r}")
    # EXCEPTION 1 of 2 (anchors off): `lane_signals.RULE_ID` is written without a caret and ends in `\Z`, the server's `^...$`. The host USES it as `RULE_ID.fullmatch(rule_id)`
    # (`clients/lane_signals.py:275`, and the server's `_match` also `fullmatch`es), and a `fullmatch` pins both ends whatever the anchors say, so the two accept the same strings
    # once the anchors are off: this is the one pattern compared by what it matches between them.
    if _unanchored(lane_signals.RULE_ID.pattern) != _unanchored(server.RULE_RE.pattern):
        wrong.append(
            f"lane_signals.RULE_ID: host {lane_signals.RULE_ID.pattern!r}, server {server.RULE_RE.pattern!r}"
        )
    assert not wrong, "a host copy differs from the server's: " + "; ".join(wrong)
    # the module-level caps the schema's field limits come from are the same numbers (a field edited on one side only)
    assert (
        server.MAX_LANES == lane_sweep.MAX_LANES and server.MAX_SESSIONS == lane_sweep.MAX_SESSIONS
    )
    assert len(same) + 1 == 20, "the list of copied constants changed: this test names 20"


def test_the_pane_id_pattern_copies_equal_the_servers() -> None:
    mine = ids.PANE_ID_PATTERN
    assert lane_sweep.PANE_RE.pattern == mine
    # EXCEPTION 2 of 2 (anchors off): `clients/crewhub_restore.py` carries it WITHOUT the anchors on purpose; its reader `fullmatch`es (`require`, `crewhub_restore.py:196`, and it is also built into a longer pattern at `:340`, where anchors would break it), which pins both ends
    assert crewhub_restore.PANE == _unanchored(mine)
    found = re.findall(
        r'^PANE = re\.compile\(r"([^"]+)"\)', TEAM_PROBE.read_text(), flags=re.MULTILINE
    )
    assert found == [mine], f"scripts/team-probe.sh holds {found}, the server's is {mine!r}"


def test_the_observed_model_pattern_copy_equals_the_servers() -> None:
    mine = ids.OBSERVED_MODEL_PATTERN
    found = re.findall(
        r'^MODEL = re\.compile\(r"([^"]+)"\)', TEAM_PROBE.read_text(), flags=re.MULTILINE
    )
    assert found == [mine], f"scripts/team-probe.sh holds {found}, the server's is {mine!r}"


# -- outside review round 1 (CL-690): the keys written only sometimes, every field's own limits, and the gate vocabulary ---------------------------------------------------


def _node(tree: ast.AST, name: str, owner: str | None = None) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if owner is not None and isinstance(node, ast.ClassDef) and node.name == owner:
            return next(f for f in node.body if isinstance(f, ast.FunctionDef) and f.name == name)
        if owner is None and isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{owner}.{name} is not where this test reads it")


def _keys_written(function: ast.FunctionDef) -> set[str]:
    """Every key name a body-building function can write: a string key of a dict literal (also inside a conditional) and a string subscript assigned to."""
    found: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Dict):
            found.update(
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            )
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                found.add(node.slice.value)
    return found


def _keys_seen(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys_seen(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys_seen(v)}
    return set()


def test_every_key_the_host_can_write_is_in_a_body_the_contract_took() -> None:
    """The host's body-building code, read as source: `Batch.body`, `Obs.json`, `Obs.jobs_json` (lane_sweep), `_count_only` (lane_spool) and `Watcher.heartbeat` (scripts/lane-watch).
    A key it writes that none of the test's bodies shows (a branch the bodies never take) fails here, so a rename in that branch cannot hide."""
    sweep_tree = ast.parse(inspect.getsource(lane_sweep))
    written = (
        _keys_written(_node(sweep_tree, "body", "Batch"))
        | _keys_written(_node(sweep_tree, "json", "Obs"))
        | _keys_written(_node(sweep_tree, "jobs_json", "Obs"))
        | _keys_written(_node(ast.parse(inspect.getsource(lane_spool)), "_count_only"))
        | _keys_written(_node(ast.parse(LANE_WATCH.read_text()), "heartbeat", "Watcher"))
    )
    sweep = sweep_body()
    bodies = [sweep, lane_spool._count_only(sweep, 7, 1), heartbeat_body()]
    for body in bodies:
        server.LaneObservations.model_validate(
            body
        )  # every one of them is taken, so every key they show is one the contract has
    seen = {k for body in bodies for k in _keys_seen(body)}
    assert {
        "signal",
        "count",
        "error",
        "parserVersion",
        "gateStatus",
        "compactedRows",
    } <= written, "this test no longer reads the code it names"
    assert not written - seen, (
        f"the host can write {sorted(written - seen)}, which no body of this test shows to the contract"
    )


def _prop(model: str | None, field: str) -> dict[str, Any]:
    schema = server.LaneObservations.model_json_schema(by_alias=True)
    prop = (schema["properties"] if model is None else schema["$defs"][model]["properties"])[field]
    return next(p for p in prop["anyOf"] if p.get("type") != "null") if "anyOf" in prop else prop


def _longest(pattern: re.Pattern[str]) -> int:
    """The length of the longest string a pattern admits (its own quantifiers), from the regex parser."""
    return int(re._parser.parse(pattern.pattern).getwidth()[1])  # type: ignore[attr-defined]  # noqa: SLF001


def _words(source: str, keyword: str) -> set[str]:
    """Every string constant given as `keyword=...` in a call, in a source file: the words the host writes for that field."""
    return {
        k.value.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        for k in node.keywords
        if k.arg == keyword and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)
    }


def _coverage_errors(source: str) -> set[str]:
    """The error words of a session's coverage tuple `(session, ok, error, lanes)`, written POSITIONALLY: every string constant inside the third element of a
    `coverage.append((...))` (a plain word, or one inside `listing.error or "failed"`)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        is_append = (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append"
        )
        if is_append and isinstance(node.func.value, ast.Name) and node.func.value.id == "coverage":  # type: ignore[attr-defined]
            arg = node.args[0]  # type: ignore[attr-defined]
            if isinstance(arg, ast.Tuple) and len(arg.elts) == 4:
                found.update(
                    n.value
                    for n in ast.walk(arg.elts[2])
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                )
    return found


def test_the_largest_value_the_host_can_send_in_each_field_is_one_the_server_takes() -> None:
    """Per field of the body: the server's constraint beside the host's bound. A pattern pins the SHAPE; a field has its own length or number limit besides, and the longest
    string the host's pattern admits (or the largest number the host computes or clamps to) must not be above it. Fields the host cannot exceed by construction are listed at the end."""
    watch = load_lane_watch()
    too_long: list[str] = []

    def length(what: str, host_longest: int, model: str | None, field: str) -> None:
        limit = _prop(model, field)["maxLength"]
        if host_longest > limit:
            too_long.append(
                f"{what}: the host can send {host_longest} characters, the server takes {limit}"
            )

    # strings: the longest the host's pattern admits against the field's own `maxLength`
    length("LaneObservations.host (lane-watch HOST_RE)", _longest(watch.HOST_RE), None, "host")
    length(
        "LaneObservations.parserVersion (PARSER_VERSION_RE)",
        _longest(lane_sweep.PARSER_VERSION_RE),
        None,
        "parserVersion",
    )
    length(
        "ObservedSession.session (SESSION_RE)",
        _longest(lane_sweep.SESSION_RE),
        "ObservedSession",
        "session",
    )
    length(
        "ObservedLane.session (SESSION_RE)",
        _longest(lane_sweep.SESSION_RE),
        "ObservedLane",
        "session",
    )
    length("ObservedLane.name (NAME_RE)", _longest(lane_sweep.NAME_RE), "ObservedLane", "name")
    length("ObservedLane.pane (PANE_RE)", _longest(lane_sweep.PANE_RE), "ObservedLane", "pane")
    length(
        "ObservedLane.agentSession (AGENT_SESSION_RE)",
        _longest(lane_sweep.AGENT_SESSION_RE),
        "ObservedLane",
        "agentSession",
    )
    length(
        "ObservedLane.contextLine (CONTEXT_MAX)",
        lane_sweep.CONTEXT_MAX,
        "ObservedLane",
        "contextLine",
    )
    length("ObservedSignal.rule (RULE_RE)", _longest(lane_sweep.RULE_RE), "ObservedSignal", "rule")
    # the words the host writes in `error` (every `error=...` of a listing in the host files): the server's shape and length
    sources = (inspect.getsource(lane_sweep), LANE_WATCH.read_text())
    errors = {w for source in sources for w in _words(source, "error") | _coverage_errors(source)}
    assert {"backoff", "failed", "timeout"} <= errors, (
        f"this test no longer finds the error words the host writes: {sorted(errors)}"
    )
    for word in sorted(errors):
        assert server.ERROR_RE.fullmatch(word), (
            f"ObservedSession.error: the host writes {word!r}, the server's shape refuses it"
        )
        length(f"ObservedSession.error {word!r}", len(word), "ObservedSession", "error")
    # a timestamp is written by `lane_sweep.iso`: its length inside the server's window
    stamp = len(lane_sweep.iso(1.8e9))
    window = _prop(None, "sweepAt")
    assert window["minLength"] <= stamp <= window["maxLength"], (
        f"lane_sweep.iso gives {stamp} characters, the server takes {window['minLength']} to {window['maxLength']}"
    )

    def number(what: str, host_largest: int, model: str | None, field: str) -> None:
        limit = _prop(model, field)["maximum"]
        if host_largest > limit:
            too_long.append(f"{what}: the host can send {host_largest}, the server takes {limit}")

    # numbers: the largest the host computes or clamps to against the field's own `maximum`
    number(
        "sweepMs (MAX_SWEEP_MS, clamped in Batch.body)", lane_sweep.MAX_SWEEP_MS, None, "sweepMs"
    )
    # a lane can be counted TWICE: once for a screen read not made (`lane_sweep.finish`: reads not tried) and once for a gate check not made (`Watcher._gates`' `skipped`), each at most one per lane
    number(
        "skippedReads (a read skipped AND a gate check skipped, each at most one per lane: 2 * MAX_LANES)",
        2 * lane_sweep.MAX_LANES,
        None,
        "skippedReads",
    )
    number("spoolRows (the spool's own MAX_ROWS)", lane_spool.MAX_ROWS, None, "spoolRows")
    number("compactedRows (MAX_COMPACTED)", lane_spool.MAX_COMPACTED, None, "compactedRows")
    number(
        "ObservedSession.lanes (at most MAX_LANES)",
        lane_sweep.MAX_LANES,
        "ObservedSession",
        "lanes",
    )
    number(
        "ObservedLane.seq (clamped to MAX_SEQ at lane_sweep.py:281)",
        lane_sweep.MAX_SEQ,
        "ObservedLane",
        "seq",
    )
    number(
        "ObservedLane.seqGap (seq - previous seq - 1, so below MAX_SEQ: lane_sweep.py:365)",
        lane_sweep.MAX_SEQ - 1,
        "ObservedLane",
        "seqGap",
    )
    number(
        "ObservedJobs.count (lane_jobs.MAX_COUNT, clamped in `parse`)",
        lane_jobs.MAX_COUNT,
        "ObservedJobs",
        "count",
    )
    assert not too_long, "; ".join(too_long)
    # the list lengths: at most MAX_LANES lanes and MAX_SESSIONS sessions (also pinned above by equality)
    assert (
        lane_sweep.MAX_LANES <= server.MAX_LANES and lane_sweep.MAX_SESSIONS <= server.MAX_SESSIONS
    )
    # Fields with no host bound to pin (the host cannot exceed the server's by construction): `full`, `overflow`, `signalRead`, `ok`, `waiting` are booleans; `sessions[].ok`;
    # `jobs.observedAt`, `signal.observedAt` and `lanes[].observedAt` are `lane_sweep.iso` (checked above); `gate.waiting` is `gate_match == "pid"`.


def test_the_words_the_host_writes_for_a_gate_a_job_and_a_status_are_ones_the_server_takes() -> (
    None
):
    """The host's vocabularies are subsets of the server's: every word the host can write is one the server takes. The host may leave a server word out (it says so here)."""
    # gate match: `lane_sweep.GATE_MATCHES` is deliberately NARROWER than the server's `GateMatch`: it leaves out `label` (a label is free text of other lanes, so the host never produces it).
    assert set(lane_sweep.GATE_MATCHES) <= _literal(server.GateMatch)
    assert _literal(server.GateMatch) - set(lane_sweep.GATE_MATCHES) == {"label"}
    # gate status: the words `Batch.body` writes, found by asking it (a word it does not write leaves the key out)
    sweep = lane_sweep.Batch(
        observed_at="2026-11-12T10:00:00.000Z",
        observations=(),
        coverage=(),
        full=False,
        skipped_reads=0,
        invalid=0,
    )
    candidates = {"ok", "missing", "degraded", "none", ""} | _literal(server.LaneStatus)
    written = {w for w in candidates if "gateStatus" in sweep.body("h", 0, None, 0, False, w)}
    assert written, "Batch.body writes no gate status: this test no longer reads the code it names"
    assert written <= set(
        typing.get_args(server.LaneObservations.model_fields["gate_status"].annotation)[0].__args__
    ), f"the host writes {sorted(written)}"
    # job states: the states `lane_jobs.parse` gives (a recognised line with jobs, one with none, and a line it does not know)
    mode = "⏵⏵ bypass permissions on (shift+tab to cycle)"
    lines = (
        f"{mode} · 2 shells · ← for agents",
        f"{mode} · ← for agents",
        "a line that is no mode line",
        None,
    )
    states = {lane_jobs.parse(line).state for line in lines}
    assert states == {"positive", "known_zero", "unknown"}, (
        f"lane_jobs gives {sorted(states)}: this test no longer reads all three"
    )
    assert states <= _literal(server.JobsState)
