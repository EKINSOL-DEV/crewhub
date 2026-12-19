"""CL-859 W3d: the bundled `watchdog-nudge` package (the four decision hooks, dormant until a later
slice calls them). In memory; the package is loaded the way the loader loads it (source only, no
bytecode written into the repository's plugins folder)."""

import ast
import hashlib
import importlib.util
import itertools
import json
import logging
import shutil
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import nudge_policy, nudge_text
from crewhub_loops.domain.watchdog import Facts, Verdict, WatchdogConfig, decide
from crewhub_loops.hooks import nudge_views as v
from crewhub_loops.plugins import bundled, hook_load
from crewhub_loops.plugins.loader import setup_plugins
from crewhub_loops.settings import Settings
from world_db import migrated

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "plugins" / "watchdog-nudge"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
LOGGER = "crewhub_loops.plugins.bundled"


def iso(minutes_ago: int | None) -> str | None:
    if minutes_ago is None:
        return None
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@pytest.fixture(scope="module")
def pkg() -> Iterator[SimpleNamespace]:
    """`plugins/watchdog-nudge` as a package, from source, with NO bytecode written (the loader's
    own way: the folder is never on `sys.path`)."""
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    name = "chl_test_watchdog_nudge"
    top = ModuleType(name)
    top.__path__ = [str(PACKAGE)]
    sys.modules[name] = top
    try:
        yield SimpleNamespace(
            register=importlib.import_module(f"{name}.plugin").register,
            decide=importlib.import_module(f"{name}.decide"),
        )
    finally:
        sys.dont_write_bytecode = old
        for key in [k for k in sys.modules if k == name or k.startswith(f"{name}.")]:
            del sys.modules[key]


# ---- the package itself ------------------------------------------------------------------------


def test_the_two_pure_modules_are_byte_copies_of_cores_until_the_slice_that_removes_core_s():
    domain = ROOT / "services" / "api" / "src" / "crewhub_loops" / "domain"
    assert (PACKAGE / "policy.py").read_bytes() == (domain / "nudge_policy.py").read_bytes()
    assert (PACKAGE / "text.py").read_bytes() == (domain / "nudge_text.py").read_bytes()


def test_the_inventory_entry_is_the_hash_of_the_package_as_it_is_in_git(tmp_path: Path):
    clean = tmp_path / "watchdog-nudge"
    shutil.copytree(
        PACKAGE, clean, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".*_cache")
    )
    entries = bundled.inventory(ROOT / "plugins")
    manifest = json.loads((PACKAGE / "plugin.json").read_text())
    assert set(entries) == {"watchdog-nudge"}
    assert entries["watchdog-nudge"] == {
        "id": "watchdog-nudge",
        "version": manifest["version"],
        "sdk": 2,
        "package_sha256": bundled.package_sha256(clean),
    }, "the package changed: run scripts/bundled_inventory.py --write after the review"


ALLOWED_IMPORTS = {
    "plugin.py": {"typing", "crewhub_loops.hooks", "crewhub_loops.hooks.nudge_views", "."},
    "decide.py": {
        "collections.abc",
        "datetime",
        "typing",
        "crewhub_loops.hooks.nudge_views",
        ".",
    },
    "policy.py": {"collections.abc", "datetime", "typing"},
    "text.py": {"collections.abc"},
}
FORBIDDEN_NAMES = {
    "router",  # a route, or a route dependency (`Depends`)
    "Depends",
    "APIRouter",
    "every",  # a timer, wrapped or not
    "partial",
    "on_unload",  # an SDK 1 callback
    "sys",
    "importlib",
    "__import__",
    "open",
    "eval",
    "exec",
}


def test_the_package_imports_only_what_it_may_and_names_no_route_timer_or_sdk1_callback():
    seen = {p.name for p in PACKAGE.iterdir() if not p.name.endswith("_cache")}
    assert seen == {"plugin.json", "plugin.py", "policy.py", "text.py", "decide.py"} | (
        seen & {"__pycache__"}
    )
    for name, allowed in ALLOWED_IMPORTS.items():
        tree = ast.parse((PACKAGE / name).read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add("." * node.level + (node.module or ""))
            elif isinstance(node, ast.Name | ast.Attribute):
                used = node.id if isinstance(node, ast.Name) else node.attr
                assert used not in FORBIDDEN_NAMES, (name, used)
        assert {i.rstrip(".") or "." for i in imported} <= allowed | {"."}, (name, imported)
    for name in (
        "plugin.py",
        "decide.py",
    ):  # which names of the hooks package, not only which module
        for node in ast.walk(ast.parse((PACKAGE / name).read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "crewhub_loops.hooks":
                assert {a.name for a in node.names} == {"hookimpl"}, name
    manifest = json.loads((PACKAGE / "plugin.json").read_text())
    assert (manifest["sdk"], manifest["commands"], manifest["contributes"]) == (2, [], {})
    assert not manifest["secrets"] and not manifest["hosts"]
    assert not {"routes", "migrations", "web", "hostTasks"} & set(manifest)


class FakeHooks:
    def __init__(self) -> None:
        self.registered: list[Any] = []

    def register(self, fn: Any) -> None:
        self.registered.append(fn)


class FakeCtx:
    """Only `hooks`: any other use of the context raises, so the package cannot add a route, a
    timer or a command without this test failing."""

    def __init__(self) -> None:
        self.hooks = FakeHooks()


def test_register_adds_exactly_the_four_decision_hooks_and_touches_nothing_else(
    pkg: SimpleNamespace,
):
    ctx = FakeCtx()
    pkg.register(ctx)
    marks = sorted(
        getattr(fn, "__chl_hookimpl__", None) and fn.__chl_hookimpl__.spec
        for fn in ctx.hooks.registered
    )
    assert marks == sorted(v.DECISION_HOOKS)


# ---- the real start: genuine, loaded, said once ------------------------------------------------


def started(plugins_dir: Path, tmp_path: Path) -> AppState:
    db = Database(":memory:")
    migrated(db)
    state = AppState(
        settings=Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "uploads",
            config_dir=ROOT / "config",
            plugins_dir=plugins_dir,
            watchdog_mode="off",
        ),
        db=db,
        bus=Bus(),
    )
    setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    return state


def test_the_shipped_package_is_genuine_loads_and_says_ok_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        state = started(bundled.program_plugins_dir(), tmp_path)
    lines = [(r.name, r.levelname, r.getMessage()) for r in caplog.records if r.name == LOGGER]
    assert lines == [(LOGGER, "INFO", "built-in plugin watchdog-nudge: ok (genuine)")]
    registry = state.services["plugins"]
    assert [(b.id, b.state) for b in registry.builtins] == [("watchdog-nudge", "ok")]
    table = state.services[hook_load.HOOKS_SERVICE_KEY].registry.table
    for hook in v.DECISION_HOOKS:
        assert [i.feature_id for i in table.impls[hook]] == ["watchdog-nudge"], hook
    assert not list(PACKAGE.rglob("*.pyc")), "the loader wrote bytecode into the package"


def test_an_override_folder_says_nothing_about_the_shipped_built_ins(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        started(tmp_path / "no-such-folder", tmp_path)
    assert [r for r in caplog.records if r.name == LOGGER] == []


# The texts the operator's smoke reads (logger, level, message): pinned, a change is a decision.
@pytest.mark.parametrize(
    ("genuine", "removed", "unavailable", "level", "message"),
    [
        (("watchdog-nudge",), (), (), "INFO", "built-in plugin watchdog-nudge: ok (genuine)"),
        ((), (), (), "ERROR", "built-in plugin watchdog-nudge: missing (kind=bundled_missing)"),
        (
            (),
            (),
            ("watchdog-nudge",),
            "ERROR",
            "built-in plugin watchdog-nudge: unavailable (kind=discarded)",
        ),
        (
            (),
            ("watchdog-nudge",),
            (),
            "INFO",
            "built-in plugin watchdog-nudge: removed (kind=removed)",
        ),
    ],
)
def test_the_start_lines_the_smoke_reads_are_pinned(
    genuine: tuple[str, ...],
    removed: tuple[str, ...],
    unavailable: tuple[str, ...],
    level: str,
    message: str,
    caplog: pytest.LogCaptureFixture,
):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        bundled.report_shipped(bundled.program_plugins_dir(), genuine, removed, unavailable)
    assert [(r.name, r.levelname, r.getMessage()) for r in caplog.records] == [
        (LOGGER, level, message)
    ]


def test_every_shipping_road_carries_the_plugins_folder_whole_and_writes_no_bytecode_into_it():
    """CL-859 W3c/W3d: the image copies `plugins` to /app/plugins and, after its compile steps,
    never writes bytecode at run time (a cached file in a package would change its hash); the
    desktop bundle maps `plugins` to `resources/plugins`; neither image build takes a cache."""
    docker = (ROOT / "infra" / "api.Dockerfile").read_text()
    lines = [line.strip() for line in docker.splitlines() if not line.lstrip().startswith("#")]
    compile_at = next(n for n, line in enumerate(lines) if "compileall" in line)
    assert lines.index("ENV PYTHONDONTWRITEBYTECODE=1") > compile_at
    assert any(line.endswith("plugins /app/plugins") and line.startswith("COPY") for line in lines)
    spec = (ROOT / "apps" / "desktop" / "sidecar" / "crewhub-sidecar.spec").read_text()
    assert '(str(root / "plugins"), "resources/plugins"),' in spec
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert {"**/__pycache__", "**/*.pyc", "**/.ruff_cache"} <= set(ignored)


def test_no_path_in_src_calls_run_targeted_yet():
    """Dormant (CL-859 W3d): the watchdog keeps using core's own rules until the shadow slice. A
    CALL of `run_targeted` (or a reference to it as a value) anywhere in src; its definition and
    words in comments do not count."""
    src = ROOT / "services" / "api" / "src" / "crewhub_loops"
    used = []
    for path in src.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
            if name == "run_targeted":
                used.append(path.relative_to(src).as_posix())
    assert used == []


# ---- parity with core ---------------------------------------------------------------------------


def gate(blocked: bool) -> v.SendGate:
    return v.SendGate(
        open_delivery=blocked,
        last_stall_nudge_at=None,
        agent_nudges_last_hour=0,
        tick_nudges=0,
        agent_cap_per_hour=3,
        tick_cap=5,
        joins_group=False,
        group_full=False,
    )


def test_the_observation_agrees_with_core_s_decision_over_a_grid(pkg: SimpleNamespace):
    cfg = WatchdogConfig(mode="nudge")
    rows = 0
    axes = itertools.product(
        (None, "stalled"),  # state
        ("attended", "attention", "unattended"),  # verdict
        (None, 40),  # unattended since (only an onset reads it)
        (0, 1, 2),  # nudges
        (None, 10, 45),  # last nudge
        (False, True),  # send blocked
        (None, "forwarded", "queued"),  # delivery state
        (False, True),  # escalated
    )
    for state, kind, un, n, last, blocked, dstate, esc in axes:
        if state is None and (n or last or dstate or esc):
            continue
        if state is not None and un is not None:
            continue
        core = decide(
            Facts(
                now=NOW,
                cfg=cfg,
                verdict=Verdict(kind),
                last_activity=NOW - timedelta(minutes=30),
                state=state,
                unattended_since=None if un is None else NOW - timedelta(minutes=un),
                detected_at=None if state is None else NOW - timedelta(minutes=60),
                nudges=n,
                last_nudge_at=None if last is None else NOW - timedelta(minutes=last),
                nudge_delivery_state=dstate,
                nudge_delivery_updated_at=NOW - timedelta(minutes=20) if dstate else None,
                escalated=esc,
                send_blocked=blocked,
            )
        )
        if core.action in ("onset_stalled", "nudge", "escalate"):
            observed = core.action
        else:
            observed = "none"
        facts = v.ObservationFacts(
            ticket_key="CL-1",
            now=iso(0) or "",
            observed=observed,  # type: ignore[arg-type]
            mode="nudge",
            state=state,
            verdict=kind,  # type: ignore[arg-type]
            last_activity=iso(30) or "",
            unattended_since=iso(un),
            detected_at=iso(60) if state else None,
            nudges=n,
            last_nudge_at=iso(last),
            nudge_delivery_state=dstate,
            nudge_delivery_updated_at=iso(20) if dstate else None,
            escalated=esc,
            gate=gate(blocked),
            max_nudges=cfg.max_nudges,
            renudge_min=cfg.renudge_min,
            escalate_after_nudge_min=cfg.escalate_after_nudge_min,
        )
        got = pkg.decide.observe(facts)
        if core.action == "onset_stalled":
            want: Any = v.Intervene(kind="nudge") if core.nudge else None
        elif core.action in ("nudge", "escalate"):
            want = v.Intervene(kind=core.action)
        else:
            want = None
        if want is None:
            assert isinstance(got, v.Decline), (core, got, facts)
        else:
            assert got == want, (core, got, facts)
        rows += 1
    assert rows > 60  # the grid is not empty


def test_an_observation_that_core_claims_but_the_rules_refuse_is_declined(pkg: SimpleNamespace):
    facts = v.ObservationFacts(
        ticket_key="CL-1",
        now=iso(0) or "",
        observed="nudge",
        mode="nudge",
        state="stalled",
        verdict="unattended",
        last_activity=iso(30) or "",
        unattended_since=None,
        detected_at=iso(60),
        nudges=2,  # the budget is spent
        last_nudge_at=iso(45),
        nudge_delivery_state=None,
        nudge_delivery_updated_at=None,
        escalated=False,
        gate=gate(False),
        max_nudges=2,
        renudge_min=30,
        escalate_after_nudge_min=15,
    )
    assert isinstance(pkg.decide.observe(facts), v.Decline)
    off = pkg.decide.observe(
        v.ObservationFacts(**{**facts.__dict__, "mode": "observe", "nudges": 0})
    )
    assert isinstance(off, v.Decline) and off.reason == "mode"


def test_the_planned_scan_follows_the_window_rule_of_the_planned_pass(pkg: SimpleNamespace):
    """Core's `_planned_recent`: a recipient whose last notice is younger than the window waits; a
    stamp from the future counts as old. Fixed table, from core's own rule and defaults."""
    cfg = WatchdogConfig()
    table = [  # (waiting_min, last notice minutes ago, due)
        (30, None, True),
        (29, None, False),
        (31, 29, False),
        (31, 30, True),
        (31, 120, True),
        (31, -5, True),  # the future: old
    ]
    for waiting, last, due in table:
        batch = v.PlannedBatch(
            now=iso(0) or "",
            candidates=(
                v.PlannedCandidate(
                    ticket_key="CL-1",
                    level="agent",
                    recipient="lead",
                    waiting_min=waiting,
                    threshold_min=cfg.planned_agent_min,
                    window_min=cfg.planned_window_min,
                    last_notice_at=iso(last),
                ),
            ),
        )
        got = pkg.decide.planned(batch)
        assert bool(got.items) is due, (waiting, last)
        if due:
            assert got.items == (v.EligibleItem(ticket_key="CL-1", level="agent"),)


def test_the_delivery_check_allows_only_in_mode_nudge(pkg: SimpleNamespace):
    for mode, allowed in (("nudge", True), ("observe", False), ("off", False)):
        got = pkg.decide.delivery(
            v.DeliveryFacts(
                reason="stalled", ticket_key="CL-1", now=iso(0) or "", mode=mode, gate=None
            )  # type: ignore[arg-type]
        )
        assert isinstance(got, v.Allow if allowed else v.Deny)


def members(
    *keys: str, recipient: str | None = None, reminder: int = 1
) -> tuple[v.NoticeMember, ...]:
    return tuple(
        v.NoticeMember(
            ticket_key=k,
            reminder=reminder,
            quiet_since=iso(47),
            subtasks=".1 .2" if k == "CL-3" else None,
            recipient=recipient,
        )
        for k in keys
    )


def compose_input(kind: str, keys: tuple[str, ...], **over: Any) -> v.ComposeInput:
    base: dict[str, Any] = {
        "kind": kind,
        "now": iso(0) or "",
        "prefix": "postman: [ev 7]",
        "link": "https://x.test/p/CL-21",
        "recipient": "lead",
        "members": members(*keys),
        "who": "lane-a",
        "delivery_id": "d_1",
        "code": "uncertain",
        "detail": "no pane",
        "minutes": 47,
        "threshold_min": 30,
        "holders": ("a", "b", "c", "d"),
        "max_keys_chars": 220,
    }
    base.update(over)
    return v.ComposeInput(**base)


def test_the_words_are_the_words_of_core_s_text_functions(pkg: SimpleNamespace):
    since = (NOW - timedelta(minutes=47)).strftime("%H:%M")
    one = pkg.decide.compose(compose_input("stall", ("CL-21",))).groups
    assert [g.text for g in one] == [
        nudge_text.single_line(
            prefix="postman: [ev 7]",
            key="CL-21",
            minutes=47,
            since=since,
            subtasks=None,
            reminder=1,
            link="https://x.test/p/CL-21",
        )
    ]
    many = pkg.decide.compose(compose_input("stall", ("CL-41", "CL-3", "CL-3.1"))).groups
    assert [(g.recipient, g.ticket_keys) for g in many] == [("lead", ("CL-41", "CL-3", "CL-3.1"))]
    assert many[0].text == nudge_text.group_line(
        prefix="postman: [ev 7]",
        shown="CL-41,CL-3,.1",
        many=True,
        minutes=47,
        since=since,
        subtasks=[("CL-3", ".1 .2")],
        reminder=1,
        link="https://x.test/p/CL-41",
    )
    only = lambda kind, **kw: pkg.decide.compose(compose_input(kind, ("CL-1", "CL-2"), **kw)).groups  # noqa: E731
    assert only("attention")[0].text == nudge_text.attention_line(
        tickets="CL-1,CL-2", who="lane-a", minutes=47
    )
    assert only("unanswered")[0].text == nudge_text.unanswered_line(
        tickets="CL-1,CL-2", lead="lane-a", minutes=47, since=since, count=1, delivery="d_1"
    )
    assert only("alert")[0].text == nudge_text.alert_line(
        tickets="CL-1,CL-2",
        code="uncertain",
        lead="lane-a",
        minutes=47,
        since=since,
        count=1,
        delivery="d_1",
        detail="no pane",
    )
    assert only("planned_agent")[0].text == nudge_text.planned_agent_line(
        n=2, minutes=30, keys="CL-1,CL-2", more=""
    )
    seven = tuple(f"CL-{n}" for n in range(1, 8))
    got = pkg.decide.compose(compose_input("planned_coordinator", seven)).groups[0].text
    assert got == nudge_text.planned_coordinator_line(
        n=7, minutes=30, keys="CL-1,CL-2,CL-3,CL-4,CL-5", more=" (+2 more)", holders="a,b,c,+1"
    )


def test_a_stall_is_grouped_by_the_recipient_each_ticket_names_and_cut_to_the_budget(
    pkg: SimpleNamespace,
):
    two = (*members("CL-1", recipient="lead-a"), *members("CL-2", recipient="lead-b"))
    got = pkg.decide.compose(compose_input("stall", ("CL-1", "CL-2"), members=two)).groups
    assert [(g.recipient, g.ticket_keys) for g in got] == [
        ("lead-a", ("CL-1",)),
        ("lead-b", ("CL-2",)),
    ]
    cut = pkg.decide.compose(compose_input("stall", ("CL-10", "CL-11", "CL-12"), max_keys_chars=11))
    assert [g.ticket_keys for g in cut.groups] == [("CL-10",), ("CL-11",), ("CL-12",)]


def test_the_policy_copy_is_core_s_policy(pkg: SimpleNamespace):
    assert (
        importlib.import_module("chl_test_watchdog_nudge.policy").TICKET_COOLDOWN
        == nudge_policy.TICKET_COOLDOWN
    )
    assert (
        hashlib.sha256((PACKAGE / "policy.py").read_bytes()).digest()
        == hashlib.sha256(Path(nudge_policy.__file__).read_bytes()).digest()
    )
