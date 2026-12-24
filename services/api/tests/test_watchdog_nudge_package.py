"""CL-859 W3d: the bundled `watchdog-nudge` package (the four decision hooks, dormant until a later
slice calls them). In memory; the package is loaded the way the loader loads it (source only, no
bytecode written into the repository's plugins folder), and every parity table runs through the
four functions the package REGISTERED, not through its helpers."""

import ast
import dataclasses
import importlib
import importlib.util
import itertools
import json
import logging
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

import test_nudge_golden as w2
import test_nudge_notice_golden as w2n
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delivery_kinds, nudge_text, watchdog
from crewhub_loops.domain import notification_lines as nl
from crewhub_loops.domain.subtasks import compress_keys
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.watchdog import Facts, Verdict, WatchdogConfig, decide
from crewhub_loops.domain.watchdog_shadow import compare, freeze_item
from crewhub_loops.hooks import nudge_views as v
from crewhub_loops.hooks.spec import MARK
from crewhub_loops.plugins import bundled, hook_load
from crewhub_loops.plugins.loader import discover_plugins, leave_out, setup_plugins
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import to_iso
from crewhub_loops.watchdog import shadow_setup
from world_db import migrated

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "plugins" / "watchdog-nudge"
REPORT_PACKAGE = ROOT / "plugins" / "release-report"
AUTOMATION_PACKAGE = ROOT / "plugins" / "automations"
SCHEDULED_PACKAGE = ROOT / "plugins" / "scheduled-tasks"
SHIPPED = (
    "automations",
    "deploy",
    "milestones",
    "release-report",
    "releases",
    "scheduled-tasks",
    "watchdog-nudge",
)
LIFECYCLES = {  # CL-862: the package, and the one decision it answers
    "deploy": "plan_deploy",
    "milestones": "plan_milestone",
    "releases": "plan_release",
}
WATCHDOG_HOOKS = frozenset({"on_observation", "on_planned_scan", "delivery_check", "compose_nudge"})
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
LOGGER = "crewhub_loops.plugins.bundled"
FILES = {"plugin.json", "plugin.py", "policy.py", "text.py", "decide.py"}


def iso(minutes_ago: int | None) -> str | None:
    if minutes_ago is None:
        return None
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Hooks:
    def __init__(self) -> None:
        self.registered: list[Any] = []

    def register(self, fn: Any) -> None:
        self.registered.append(fn)


class FakeCtx:
    """Only `hooks`: __slots__ gives it no other attribute, so a read of `ctx.read` or `ctx.now`
    and an assignment such as `ctx.timers = [...]` raise AttributeError."""

    __slots__ = ("hooks",)

    def __init__(self) -> None:
        self.hooks = Hooks()


@pytest.fixture(scope="module")
def pkg() -> Iterator[SimpleNamespace]:
    """`plugins/watchdog-nudge` as a package, from source, with NO bytecode written (the loader's
    own way: the folder is never on `sys.path`). `hooks` are the four functions its `register`
    handed over, by hook name: what the parity tables call."""
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    name = "chl_test_watchdog_nudge"
    top = ModuleType(name)
    top.__path__ = [str(PACKAGE)]
    sys.modules[name] = top
    try:
        ctx = FakeCtx()
        importlib.import_module(f"{name}.plugin").register(ctx)
        hooks = {getattr(fn, MARK).spec: fn for fn in ctx.hooks.registered}
        yield SimpleNamespace(hooks=hooks)
    finally:
        sys.dont_write_bytecode = old
        for key in [k for k in sys.modules if k == name or k.startswith(f"{name}.")]:
            del sys.modules[key]


# ---- the package itself ------------------------------------------------------------------------


def test_the_two_pure_modules_are_byte_copies_of_cores_until_the_slice_that_removes_core_s():
    domain = ROOT / "services" / "api" / "src" / "crewhub_loops" / "domain"
    assert (PACKAGE / "policy.py").read_bytes() == (domain / "nudge_policy.py").read_bytes()
    assert (PACKAGE / "text.py").read_bytes() == (domain / "nudge_text.py").read_bytes()


GIT = ROOT / "plugins" / "git"


def test_the_inventory_entries_are_the_hashes_of_the_complete_packages():
    """No folder is copied: each folder must hold exactly its committed files (a cache or an editor
    file fails here, as it would fail the loader; a `.DS_Store` counts nowhere) and hash to the
    entry. `scripts/bundled_inventory.py --write` refuses a folder git calls not clean."""
    finder = {bundled.FINDER_FILE}
    assert {p.name for p in PACKAGE.iterdir()} - finder == FILES
    manifest = json.loads((PACKAGE / "plugin.json").read_text())
    report = {p.name for p in REPORT_PACKAGE.iterdir()} - finder
    assert report == {"plugin.json", "plugin.py", "compose.py"}
    assert bundled.SHIPPED_BUNDLED == frozenset(SHIPPED)
    entries = bundled.inventory(ROOT / "plugins")
    for feature, entry in entries.items():  # what a refusal can name is what is not in this list
        folder = ROOT / "plugins" / feature
        on_disk = {p for p in folder.rglob("*") if p.is_file() and p.name not in finder}
        if feature in bundled.TIMER_TASKS:  # Python's cache does not count there (CL-854)
            on_disk -= {folder / name for name in bundled.python_cache(folder)}
        assert set(entry.pop("files")) == {p.relative_to(folder).as_posix() for p in on_disk}
    assert entries == {
        "automations": {
            "id": "automations",
            "version": "0.1.0",
            "sdk": 2,
            "package_sha256": bundled.package_sha256(AUTOMATION_PACKAGE),
        },
        "release-report": {
            "id": "release-report",
            "version": "0.1.0",
            "sdk": 2,
            "package_sha256": bundled.package_sha256(REPORT_PACKAGE),
        },
        "scheduled-tasks": {
            "id": "scheduled-tasks",
            "version": "0.1.0",
            "sdk": 2,
            "package_sha256": bundled.package_sha256(SCHEDULED_PACKAGE),
        },
        "watchdog-nudge": {
            "id": "watchdog-nudge",
            "version": manifest["version"],
            "sdk": 2,
            "package_sha256": bundled.package_sha256(PACKAGE),
        },
        **{
            feature: {
                "id": feature,
                "version": "0.1.0",
                "sdk": 2,
                "package_sha256": bundled.package_sha256(ROOT / "plugins" / feature),
            }
            for feature in LIFECYCLES
        },
        "git": {
            "id": "git",
            "version": "0.1.0",
            "sdk": 2,
            "package_sha256": bundled.package_sha256(GIT, but=bundled.python_cache(GIT)),
        },
    }, "the package changed: commit it, then run scripts/bundled_inventory.py --write"


NUDGE_VIEWS = "crewhub_loops.hooks.nudge_views"
# The import statements of each file, EXACTLY: (level, module, sorted names). A plain `import`, an
# alias, an attribute road into the hooks package, a parent-relative import or a new name fails.
IMPORTS: dict[str, set[tuple[int, str | None, tuple[str, ...]]]] = {
    "plugin.py": {
        (0, "typing", ("Any",)),
        (0, "crewhub_loops.hooks", ("hookimpl",)),
        (
            0,
            NUDGE_VIEWS,
            (
                "Allow",
                "ComposeInput",
                "Composition",
                "Decline",
                "DeliveryFacts",
                "Deny",
                "Eligibility",
                "Intervene",
                "ObservationFacts",
                "PlannedBatch",
            ),
        ),
        (1, None, ("decide",)),
    },
    "decide.py": {
        (0, "collections.abc", ("Sequence",)),
        (0, "datetime", ("UTC", "datetime")),
        (0, "typing", ("Any",)),
        (
            0,
            NUDGE_VIEWS,
            (
                "Allow",
                "ComposeInput",
                "ComposedGroup",
                "Composition",
                "Decline",
                "DeliveryFacts",
                "Deny",
                "EligibleItem",
                "Eligibility",
                "Intervene",
                "NoticeMember",
                "ObservationFacts",
                "PlannedBatch",
                "SendGate",
            ),
        ),
        (1, None, ("policy", "text")),
    },
    "policy.py": {
        (0, "collections.abc", ("Callable",)),
        (0, "datetime", ("datetime", "timedelta")),
        (0, "typing", ("Literal",)),
    },
    "text.py": {(0, "collections.abc", ("Sequence",))},
}
PLAIN_IMPORTS = {
    "plugin.py": set(),
    "decide.py": {"re", "unicodedata"},
    "policy.py": set(),
    "text.py": set(),
}
FORBIDDEN_NAMES = {
    "router",  # a route, or a route dependency (`Depends`)
    "Depends",
    "APIRouter",
    "every",  # a timer, wrapped or not
    "timers",  # a timer assigned or appended to
    "partial",
    "on_unload",  # a direct unload callback
    "sys",
    "importlib",
    "__import__",
    "open",
    "eval",
    "exec",
    "globals",
    "setattr",
}


def test_each_file_has_exactly_the_imports_it_may_and_names_no_route_timer_or_direct_callback():
    for name, expected in IMPORTS.items():
        froms: set[tuple[int, str | None, tuple[str, ...]]] = set()
        plain: set[str] = set()
        tree = ast.parse((PACKAGE / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(a.asname is None for a in node.names), name
                plain |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                assert all(a.asname is None for a in node.names), name
                froms.add((node.level, node.module, tuple(sorted(a.name for a in node.names))))
            elif isinstance(node, ast.Name | ast.Attribute):
                used = node.id if isinstance(node, ast.Name) else node.attr
                assert used not in FORBIDDEN_NAMES, (name, used)
        assert froms == {(lv, mod, tuple(sorted(n))) for lv, mod, n in expected}, name
        assert plain == PLAIN_IMPORTS[name], name
    manifest = json.loads((PACKAGE / "plugin.json").read_text())
    assert (manifest["sdk"], manifest["commands"], manifest["contributes"]) == (2, [], {})
    assert not {"secrets", "hosts", "routes", "migrations", "web", "hostTasks"} & set(manifest)


def test_the_context_is_used_for_one_thing_only_ctx_hooks_register():
    """No `ctx.read`, `ctx.now`, `ctx.timers = ...`, `ctx.every`, `ctx.router`: every use of `ctx`
    in `plugin.py` is `ctx.hooks.register(...)`; the other files never name it."""
    tree = ast.parse((PACKAGE / "plugin.py").read_text())
    bases = {
        id(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "ctx":
                assert node.attr == "hooks", node.attr
        if isinstance(node, ast.Name) and node.id == "ctx" and id(node) not in bases:
            pytest.fail("ctx is passed or stored as a value")
    registers = [
        n.func.attr  # type: ignore[attr-defined]
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Attribute)
        and n.func.value.attr == "hooks"
    ]
    assert registers == ["register"]
    for name in ("decide.py", "policy.py", "text.py"):
        names = {
            n.id
            for n in ast.walk(ast.parse((PACKAGE / name).read_text()))
            if isinstance(n, ast.Name)
        }
        assert "ctx" not in names, name


def test_register_hands_over_exactly_the_four_decision_hooks_and_a_stray_use_of_ctx_raises(
    pkg: SimpleNamespace,
):
    assert sorted(pkg.hooks) == sorted(WATCHDOG_HOOKS)
    ctx = FakeCtx()
    with pytest.raises(AttributeError):
        ctx.timers = []  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        _ = ctx.read  # type: ignore[attr-defined]


# ---- the real start: genuine, loaded, said once, nothing but the four hooks ---------------------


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


def test_the_shipped_package_is_genuine_loads_says_ok_once_and_registers_nothing_but_the_hooks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        state = started(bundled.program_plugins_dir(), tmp_path)
    lines = [(r.name, r.levelname, r.getMessage()) for r in caplog.records if r.name == LOGGER]
    assert lines == [
        (LOGGER, "INFO", f"built-in plugin {feature}: ok (genuine)") for feature in SHIPPED
    ]
    registry = state.services["plugins"]
    assert [(b.id, b.state) for b in registry.builtins] == [(name, "ok") for name in SHIPPED]
    table = state.services[hook_load.HOOKS_SERVICE_KEY].registry.table
    (scheduled,) = table.impls["plan_scheduled_slot"]
    assert scheduled.feature_id == "scheduled-tasks" and scheduled.params == {"facts"}
    assert "scheduled-tasks" not in table.capabilities
    assert all(item.feature_id != "scheduled-tasks" for item in table.jobs)
    assert not [r for feature, r in table.routes if feature == "scheduled-tasks"]
    assert registry.installed["scheduled-tasks"].version_applied == 0
    (automation,) = table.impls["plan_automations"]
    assert automation.feature_id == "automations" and automation.params == {"facts"}
    assert "automations" not in table.capabilities
    assert all(item.feature_id != "automations" for item in table.jobs)
    assert not [r for feature, r in table.routes if feature == "automations"]
    assert registry.installed["automations"].version_applied == 0
    for feature, hook in LIFECYCLES.items():
        (decision,) = table.impls[hook]
        assert decision.feature_id == feature and decision.params == {"facts"}
        assert not (decision.core or decision.wrapper)
        assert feature not in table.capabilities
        assert all(item.feature_id != feature for item in table.jobs)
        assert not [r for source, r in table.routes if source == feature]
        assert registry.installed[feature].version_applied == 0
    (report,) = table.impls["compose_release_report"]
    assert report.feature_id == "release-report" and report.params == {"facts"}
    assert not (report.core or report.wrapper)
    assert [
        hook
        for hook, impls in table.impls.items()
        for i in impls
        if i.feature_id == "release-report"
    ] == ["compose_release_report"]
    assert "release-report" not in table.capabilities
    assert all(item.feature_id != "release-report" for item in table.jobs)
    assert not [r for feature, r in table.routes if feature == "release-report"]
    installed = registry.installed["release-report"]
    assert installed.version_applied == 0
    assert (
        state.db.query_one("SELECT 1 FROM plugin_schema WHERE plugin_id = 'release-report'") is None
    )
    ctx = installed.context
    assert ctx.timers == [] and list(ctx.router.routes) == []
    assert ctx.router.on_startup == [] and ctx.router.on_shutdown == []
    assert type(ctx.router.lifespan_context).__name__ == "_DefaultLifespan"
    assert not list(REPORT_PACKAGE.rglob("*.pyc"))
    for hook in WATCHDOG_HOOKS:
        assert [i.feature_id for i in table.impls[hook]] == ["watchdog-nudge"], hook
    # the REAL collected owner: no timer, no route, nothing it keeps for later
    owner = registry.installed["watchdog-nudge"].context
    assert owner.timers == [] and list(owner.router.routes) == []
    # no lifecycle callback either: the default lifespan, no startup or shutdown handler
    assert owner.router.on_startup == [] and owner.router.on_shutdown == []
    assert type(owner.router.lifespan_context).__name__ == "_DefaultLifespan"
    # exactly the four decision hooks in the real registry: no on_unload, no event hook
    assert sorted(
        hook
        for hook, impls in table.impls.items()
        if any(i.feature_id == "watchdog-nudge" for i in impls)
    ) == sorted(WATCHDOG_HOOKS)
    described = state.services[hook_load.HOOKS_SERVICE_KEY].registry.describe_installed()
    assert not [r for r in described["routes"] if r["feature"] == "watchdog-nudge"]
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
        (SHIPPED, (), (), "INFO", "ok (genuine)"),
        ((), (), (), "ERROR", "missing (kind=bundled_missing)"),
        ((), (), SHIPPED, "ERROR", "unavailable (kind=discarded)"),
        ((), SHIPPED, (), "INFO", "removed (kind=removed)"),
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
        (LOGGER, level, f"built-in plugin {feature}: {message}") for feature in SHIPPED
    ]


@pytest.mark.parametrize(
    ("removed", "level", "message"),
    [
        ((), "ERROR", "missing (kind=bundled_missing)"),
        (("release-report",), "INFO", "removed (kind=removed)"),
    ],
)
def test_absent_report_does_not_change_the_watchdog_start_line(
    removed: tuple[str, ...], level: str, message: str, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        bundled.report_shipped(
            bundled.program_plugins_dir(), set(SHIPPED) - {"release-report"}, removed, ()
        )
    assert [(r.name, r.levelname, r.getMessage()) for r in caplog.records] == [
        (LOGGER, level, f"built-in plugin release-report: {message}")
        if feature == "release-report"
        else (LOGGER, "INFO", f"built-in plugin {feature}: ok (genuine)")
        for feature in SHIPPED
    ]


# ---- MUST 1: the program's plugins folder in every installed layout -----------------------------

MODULE = "crewhub_loops/plugins/bundled.py"


@pytest.mark.parametrize(
    ("file", "plugins"),
    [
        (f"/app/services/api/src/{MODULE}", "/app/plugins"),  # the image
        (f"/work/crewhub/services/api/src/{MODULE}", "/work/crewhub/plugins"),  # a checkout
        (  # a service release (clients/service_release.py: <release>/.venv, wheel, non-editable)
            f"/srv/rel/r1/.venv/lib/python3.13/site-packages/{MODULE}",
            "/srv/rel/r1/plugins",
        ),
        (  # a source install (scripts/install-source.sh: <source>/services/api/.venv)
            f"/home/u/crewhub/source/services/api/.venv/lib/python3.13/site-packages/{MODULE}",
            "/home/u/crewhub/source/plugins",
        ),
    ],
)
def test_the_program_plugins_folder_is_derived_for_every_layout(file: str, plugins: str):
    assert bundled.plugins_dir_for(PurePosixPath(file)) == PurePosixPath(plugins)  # type: ignore[arg-type]


def _program(tmp_path: Path, layout: str) -> tuple[Path, Path]:
    """A program folder of `layout` holding a copy of the real package and inventory, and the
    `__file__` of a `bundled.py` that would sit in that layout."""
    if layout == "release":
        base = tmp_path / "real" / "release"
        site = base / ".venv" / "lib" / "python3.13" / "site-packages"
    else:
        base = tmp_path / "real" / "source"
        site = base / "services" / "api" / ".venv" / "lib" / "python3.13" / "site-packages"
    plugins = base / "plugins"
    shutil.copytree(AUTOMATION_PACKAGE, plugins / "automations")
    shutil.copytree(SCHEDULED_PACKAGE, plugins / "scheduled-tasks")
    shutil.copytree(PACKAGE, plugins / "watchdog-nudge")
    shutil.copytree(REPORT_PACKAGE, plugins / "release-report")
    for feature in LIFECYCLES:
        shutil.copytree(ROOT / "plugins" / feature, plugins / feature)
    shutil.copy(ROOT / "plugins" / "bundled.json", plugins / "bundled.json")
    return plugins, site / MODULE


@pytest.mark.parametrize("layout", ["release", "source"])
def test_an_installed_layout_finds_the_package_genuine_and_an_override_stays_untrusted(
    layout: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    plugins, fake_file = _program(tmp_path, layout)
    monkeypatch.setattr(bundled, "__file__", str(fake_file))
    assert bundled.program_plugins_dir() == plugins.resolve()
    assert discover_plugins(plugins).genuine == frozenset(SHIPPED)
    other = tmp_path / "other" / "plugins"  # an operator's folder holding the same package
    shutil.copytree(plugins, other)
    found = discover_plugins(other)
    assert not found.genuine
    assert {(p.id, p.reason) for p in leave_out(found, ())} == {(i, "reserved_id") for i in SHIPPED}


def test_the_start_line_is_said_for_the_same_folder_however_it_is_spelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    plugins, fake_file = _program(tmp_path, "release")
    monkeypatch.setattr(bundled, "__file__", str(fake_file))
    link = tmp_path / "home"
    link.symlink_to(tmp_path / "real")  # a home behind a symlink
    for spelled in (link / "release" / "plugins", plugins / ".." / "plugins", plugins):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=LOGGER):
            bundled.report_shipped(spelled, SHIPPED, {}, {})
        assert [r.getMessage() for r in caplog.records] == [
            f"built-in plugin {feature}: ok (genuine)" for feature in SHIPPED
        ], spelled
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        bundled.report_shipped(tmp_path / "other", set(), {}, {})  # another folder: quiet
    assert caplog.records == []


# ---- the hook functions the package registered, against core -----------------------------------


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
    on_observation = pkg.hooks["on_observation"]
    cfg = WatchdogConfig(mode="nudge")
    rows = 0
    stalls = set()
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
                last_activity=NOW - timedelta(minutes=90),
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
        # A stall with activity after detection would always resume before reaching the policy.
        if state == "stalled":
            stalls.add(core.action)
        observed = "none" if core.action in ("nudge", "escalate") else core.action
        facts = v.ObservationFacts(
            ticket_key="CL-1",
            now=iso(0) or "",
            observed=observed,  # type: ignore[arg-type]
            mode="nudge",
            state=state,
            verdict=kind,  # type: ignore[arg-type]
            last_activity=iso(90) or "",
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
        got = on_observation(facts)
        want: Any
        if core.action == "onset_stalled":
            want = v.Intervene(kind="nudge") if core.nudge else None
        elif core.action in ("nudge", "escalate"):
            want = v.Intervene(kind=core.action)
        else:
            want = None
        if want is None:
            assert isinstance(got, v.Decline), (core, got, facts)
        else:
            assert got == want, (core, got, facts)
        rows += 1
    assert rows > 60
    assert stalls == {"resume", "none", "nudge", "escalate"}


def open_stall(*, gate_values: dict[str, Any] | None = None, **episode: Any):
    """The actual producer and raw gate for one open stall. The project has custom caps."""
    cfg = WatchdogConfig(mode="nudge", agent_cap_per_hour=4, tick_cap=6)
    inputs = {
        "open_delivery": False,
        "last_stall_nudge_at": None,
        "agent_nudges_last_hour": 0,
        "tick_nudges": 0,
        "joins_group": False,
        "group_full": False,
        **(gate_values or {}),
    }
    facts = dataclasses.replace(
        Facts(
            now=NOW,
            cfg=cfg,
            state="stalled",
            verdict=Verdict("unattended"),
            detected_at=NOW - timedelta(hours=1),
            last_activity=NOW - timedelta(hours=1),
            send_blocked=bool(watchdog.send_block_reasons(now=NOW, cfg=cfg, **inputs)),
        ),
        **episode,
    )
    sink: list[Any] = []
    watchdog._shadow_observation(
        sink, {"key": "CL-1", "project_id": "project"}, facts, decide(facts), inputs
    )
    (raw,) = sink
    return raw


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        ({"open_delivery": True}, "stalled_held"),
        ({"agent_nudges_last_hour": 3, "tick_nudges": 5}, "nudge"),
        ({"agent_nudges_last_hour": 4}, "stalled_held"),
        ({"tick_nudges": 6}, "stalled_held"),
        ({"agent_nudges_last_hour": 4, "tick_nudges": 6, "joins_group": True}, "nudge"),
        ({"joins_group": True, "group_full": True}, "stalled_held"),
    ],
)
def test_stall_gate_uses_the_original_counts_and_caps(pkg, inputs, expected):
    raw = open_stall(gate_values=inputs)
    item = freeze_item(shadow_setup.to_item(raw, WatchdogConfig()))
    assert item.kind == expected
    view = item.facts["facts"]
    assert (view.gate.agent_cap_per_hour, view.gate.tick_cap) == (4, 6)
    answer = pkg.hooks[item.hook](view)
    assert compare(item.core, SimpleNamespace(status="ok", value=answer), item.norm)[0] == "equal"


@pytest.mark.parametrize("rule", ["cooldown", "renudge", "escalate"])
@pytest.mark.parametrize("early_ms", [1, 0])
def test_holds_compare_independently_on_both_sides_of_the_time_boundary(pkg, rule, early_ms):
    age = timedelta(minutes=15 if rule == "escalate" else 30)
    stamp = NOW - age + timedelta(milliseconds=early_ms)
    due = "escalate" if rule == "escalate" else "nudge"
    if rule == "cooldown":
        raw = open_stall(gate_values={"last_stall_nudge_at": stamp})
    elif rule == "renudge":
        raw = open_stall(nudges=1, last_nudge_at=stamp)
    else:
        raw = open_stall(
            nudges=2, nudge_delivery_state="forwarded", nudge_delivery_updated_at=stamp
        )
    item = freeze_item(shadow_setup.to_item(raw, WatchdogConfig()))
    assert item.kind == ("stalled_held" if early_ms else due)
    assert item.facts["facts"].observed == "none"
    answer = pkg.hooks[item.hook](**item.facts)
    got = SimpleNamespace(status="ok", value=answer)
    assert compare(item.core, got, item.norm)[0] == "equal"
    # Change only core's answer. The hook must still see exactly the same question and
    # discover either a missed intervention or an intervention that ought to have waited.
    wrong = watchdog.Decision(due) if early_ms else watchdog.NONE
    changed = shadow_setup.to_item(dataclasses.replace(raw, decision=wrong), WatchdogConfig())
    assert changed.facts == item.facts
    assert pkg.hooks[changed.hook](**changed.facts) == answer
    assert compare(changed.core, got, changed.norm)[0] == "differ"


@pytest.mark.parametrize(
    ("episode", "kind"),
    [
        ({"verdict": Verdict("attention")}, "stalled_held"),
        ({"nudges": 2, "nudge_delivery_state": "queued"}, "stalled_held"),
        (
            {
                "nudges": 2,
                "nudge_delivery_state": "forwarded",
                "escalated": True,
                "nudge_delivery_updated_at": NOW - timedelta(hours=1),
            },
            "stalled_held",
        ),
        (
            {
                "verdict": Verdict("unavailable"),
                "nudges": 2,
                "nudge_delivery_state": "forwarded",
                "nudge_delivery_updated_at": NOW - timedelta(hours=1),
            },
            "none",
        ),
        ({"cfg": WatchdogConfig(mode="observe")}, "none"),
        ({"state": "attention", "verdict": Verdict("attention")}, "none"),
        ({"reassigned": True}, "resume"),
        ({"last_activity": NOW}, "resume"),
    ],
)
def test_only_open_stalls_that_reach_the_rule_count_as_held(pkg, episode, kind):
    item = shadow_setup.to_item(open_stall(**episode), WatchdogConfig())
    assert item.kind == kind
    assert isinstance(item.core, v.Decline)
    assert isinstance(pkg.hooks[item.hook](**item.facts), v.Decline)


def test_an_observation_that_core_claims_but_the_rules_refuse_is_declined(pkg: SimpleNamespace):
    on_observation = pkg.hooks["on_observation"]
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
    assert isinstance(on_observation(facts), v.Decline)
    off = on_observation(v.ObservationFacts(**{**facts.__dict__, "mode": "observe", "nudges": 0}))
    assert isinstance(off, v.Decline) and off.reason == "mode"


def test_the_delivery_check_allows_only_in_mode_nudge(pkg: SimpleNamespace):
    delivery_check = pkg.hooks["delivery_check"]
    for mode, allowed in (("nudge", True), ("observe", False), ("off", False)):
        facts = v.DeliveryFacts(
            reason="stalled",
            ticket_key="CL-1",
            now=iso(0) or "",
            mode=mode,  # type: ignore[arg-type]
            gate=None,
        )
        assert isinstance(delivery_check(facts), v.Allow if allowed else v.Deny)


# ---- MUST 2: the Planned pass --------------------------------------------------------------------


def cand(
    key: str,
    level: str = "agent",
    recipient: str = "lead",
    waiting: int = 40,
    last: int | None = None,
    waiting_notice: bool = False,
) -> v.PlannedCandidate:
    cfg = WatchdogConfig()
    return v.PlannedCandidate(
        ticket_key=key,
        level=level,  # type: ignore[arg-type]
        recipient=recipient,
        waiting_min=waiting,
        threshold_min=cfg.planned_agent_min if level == "agent" else cfg.planned_coordinator_min,
        window_min=cfg.planned_window_min,
        last_notice_at=iso(last),
        notice_waiting=waiting_notice,
    )


def scan(pkg: SimpleNamespace, *candidates: v.PlannedCandidate) -> list[tuple[str, str]]:
    got = pkg.hooks["on_planned_scan"](v.PlannedBatch(now=iso(0) or "", candidates=candidates))
    return [(i.ticket_key, i.level) for i in got.items]


def test_the_planned_scan_follows_the_pass_of_core(pkg: SimpleNamespace):
    late = {"level": "coordinator", "waiting": 130}
    table: list[tuple[str, tuple[v.PlannedCandidate, ...], list[tuple[str, str]]]] = [
        ("due", (cand("A"),), [("A", "agent")]),
        ("not yet", (cand("A", waiting=29),), []),
        ("window open", (cand("A", last=29),), []),
        ("window closed", (cand("A", last=30),), [("A", "agent")]),
        ("a stamp from the future is old", (cand("A", last=-5),), [("A", "agent")]),
        # the one window is per recipient, whatever the level
        ("agent notice 10 min ago holds the coordinator", (cand("A", last=10, **late),), []),
        # a notice still waiting blocks however old it is (60 min)
        ("a waiting notice 60 min old", (cand("A", last=60, waiting_notice=True),), []),
        ("a waiting notice with no stamp", (cand("A", waiting_notice=True),), []),
        # both levels for one recipient in ONE batch: the agent notice first, the recipient reserved
        (
            "both levels, one recipient",
            (cand("A", recipient="coord", **late), cand("B", recipient="coord")),
            [("B", "agent")],
        ),
        (
            "both levels, two recipients",
            (cand("A", recipient="coord", **late), cand("B", recipient="lead")),
            [("B", "agent"), ("A", "coordinator")],
        ),
        (
            "several tickets of one recipient are all eligible",
            (cand("A"), cand("B")),
            [("A", "agent"), ("B", "agent")],
        ),
        (
            "the agent level not due: the coordinator is not held",
            (cand("A", recipient="coord", **late), cand("B", recipient="coord", waiting=5)),
            [("A", "coordinator")],
        ),
    ]
    for label, candidates, want in table:
        assert scan(pkg, *candidates) == want, label


# ---- MUST 3, 4, 5: the words and the grouping -------------------------------------------------------

BASE = "https://h.example/p/acme/tickets"


def compose_input(
    kind: str,
    members: tuple[v.NoticeMember, ...],
    **over: Any,
) -> v.ComposeInput:
    base: dict[str, Any] = {
        "kind": kind,
        "now": "2026-12-19T12:00:00.000Z",
        "prefix": "postman: [ev 7]",
        "link": f"{BASE}/CL-21",
        "recipient": "lead",
        "members": members,
        "who": "lane-a",
        "delivery_id": None,
        "code": None,
        "detail": None,
        "minutes": 47,
        "threshold_min": 0,
        "holders": (),
        "max_keys_chars": 220,
    }
    base.update(over)
    return v.ComposeInput(**base)


def mem(
    key: str,
    quiet: str | None,
    reminder: int = 1,
    subtasks: str | None = None,
    recipient: str | None = None,
    project: str | None = None,
) -> v.NoticeMember:
    return v.NoticeMember(
        ticket_key=key,
        reminder=reminder,
        quiet_since=quiet,
        subtasks=subtasks,
        recipient=recipient,
        project=project,
    )


def groups(pkg: SimpleNamespace, i: v.ComposeInput) -> tuple[v.ComposedGroup, ...]:
    return pkg.hooks["compose_nudge"](i).groups


def texts(pkg: SimpleNamespace, i: v.ComposeInput) -> list[str]:
    return [g.text for g in groups(pkg, i)]


def test_every_stall_line_of_the_w2_golden_is_replayed_through_the_plugin(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """The very cases of `test_nudge_golden.py`, core's own text as the expectation. (The two
    cases with no ticket at all are the wiring's: it always passes the delivery's own ticket.)"""
    payload = {
        "ticket": "CL-21",
        "quietMinutes": 47,
        "quietSince": "2026-12-19T10:29:00Z",
        "nudge": 1,
    }
    q1, q2 = "2026-12-19T10:29:00Z", "2026-12-19T11:13:00Z"
    cases: list[tuple[Any, ...]] = [
        ([w2.member("t1", "CL-21", q1, 1)], {}, payload, (mem("CL-21", q1, 1),)),
        (
            [],
            {"t1": "2 of 5"},
            {**payload, "nudge": 2},
            (mem("CL-21", q1, 2, subtasks="2 of 5"),),
        ),
        (
            [w2.member("t1", "CL-21", q2, 1), w2.member("t2", "CL-41", q1, 3)],
            {"t2": "1 open"},
            payload,
            (mem("CL-21", q2, 1), mem("CL-41", q1, 3, subtasks="1 open")),
        ),
        (
            [w2.member("t1", "CL-21", q2, 2), w2.member("t2", "CL-41", q1, 1)],
            {},
            payload,
            (mem("CL-21", q2, 2), mem("CL-41", q1, 1)),
        ),
        (
            [w2.member("t1", "CL-21", q2, 1), w2.member("t2", "CL-41", q1, 1)],
            {},
            payload,
            (mem("CL-21", q2, 1), mem("CL-41", q1, 1)),
        ),
        (  # the ticket the delivery sits on has resumed: one ticket, ANOTHER one
            [w2.member("t9", "CL-9", "2026-12-19T11:00:00Z", 1)],
            {},
            payload,
            (mem("CL-9", "2026-12-19T11:00:00Z", 1),),
        ),
    ]
    for core_members, kids, core_payload, members in cases:
        want = w2._text(monkeypatch, core_members, kids, core_payload)
        assert texts(pkg, compose_input("stall", members)) == [want]


def test_each_split_group_of_a_stall_has_its_own_link_minutes_and_since(pkg: SimpleNamespace):
    q1, q2 = "2026-12-19T10:29:00Z", "2026-12-19T11:13:00Z"
    members = (
        mem("CL-10", q1, recipient="lead-a", project="p1"),
        mem("CL-11", q2, recipient="lead-b", project="p1"),
        mem("CL-12", q2, recipient="lead-b", project="p2"),
    )
    got = groups(pkg, compose_input("stall", members))
    assert [(g.recipient, g.ticket_keys) for g in got] == [
        ("lead-a", ("CL-10",)),
        ("lead-b", ("CL-11",)),
        ("lead-b", ("CL-12",)),
    ]  # never one message across a lead or a project
    assert [g.text for g in got] == [
        nudge_text.group_line(
            prefix="postman: [ev 7]",
            shown=key,
            many=False,
            minutes=minutes,
            since=since,
            subtasks=[],
            reminder=1,
            link=f"{BASE}/{key}",
        )
        for key, minutes, since in (
            ("CL-10", 91, "10:29"),
            ("CL-11", 47, "11:13"),
            ("CL-12", 47, "11:13"),
        )
    ]


def test_a_stall_is_never_cut_by_the_keys_budget_core_already_kept_it_within_it(
    pkg: SimpleNamespace,
):
    """Core defers the excess ticket (`group_full` in the send gate) and hands over only the
    members of ONE message: the plugin does not split it again."""
    q = "2026-12-19T10:29:00Z"
    members = tuple(mem(f"CL-{n}", q) for n in range(1000, 1030))
    got = groups(pkg, compose_input("stall", members, max_keys_chars=60))
    assert len(got) == 1 and len(got[0].ticket_keys) == 30


def test_attention_notices_are_packed_into_several_messages_as_core_packs_them(
    pkg: SimpleNamespace,
):
    keys = [f"CL-{n}" for n in range(1000, 1028)]  # 28 keys of 7 characters + a separator
    got = groups(
        pkg, compose_input("attention", tuple(mem(k, None) for k in keys), who="lane-a", minutes=30)
    )
    want = watchdog._pack(list(keys), lambda k: k)  # core: by key length + 1 against KEYS_BUDGET
    assert len(want) == 2
    assert [list(g.ticket_keys) for g in got] == want
    assert [g.text for g in got] == [
        nudge_text.attention_line(tickets=compress_keys(chunk), who="lane-a", minutes=30)
        for chunk in want
    ]


def core_text(
    monkeypatch: pytest.MonkeyPatch, fn: str, row: dict[str, Any], **fake: Any
) -> str | None:
    w2n._fake(monkeypatch, **fake)
    return getattr(nl, fn)(None, row, w2n.NOW)  # type: ignore[no-any-return]


def notice(kind: str, keys: tuple[str, ...], **over: Any) -> v.ComposeInput:
    quiet = over.pop("quiet", "2026-12-19T10:29:00Z")
    count = over.pop("count", 2)
    members = tuple(mem(k, quiet, reminder=count) for k in keys)
    return compose_input(
        kind,
        members,
        recipient="coord",
        who=over.pop("who", "lead-a"),
        delivery_id=over.pop("delivery", "d_1"),
        code=over.pop("code", "uncertain"),
        detail=over.pop("detail", None),
        minutes=30,
        **over,
    )


def test_every_notice_case_of_the_w2_golden_is_replayed_through_the_plugin(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    row = w2n._row
    named = {"members": [{"name": "lane-a", "status": "blocked"}, {"name": "b", "status": "idle"}]}
    assert texts(pkg, notice("attention", ("CL-1", "CL-2"), who="lane-a", quiet=None)) == [
        core_text(monkeypatch, "_attention", row(), payload=named)
    ]
    # an unanswered escalation: a count out of range prints 0, no lead falls back to "lane"
    assert texts(pkg, notice("unanswered", ("CL-1", "CL-2"))) == [
        core_text(monkeypatch, "_unanswered", row())
    ]
    assert texts(pkg, notice("unanswered", ("CL-1", "CL-2"), count=250, who="")) == [
        core_text(
            monkeypatch,
            "_unanswered",
            row(delivery_recipient_id=None),
            quiet=("2026-12-19T10:29:00Z", 250),
        )
    ]
    for quiet in (None, "not a time"):  # no usable quiet time: no notice
        assert groups(pkg, notice("unanswered", ("CL-1",), quiet=quiet)) == ()
        assert core_text(monkeypatch, "_unanswered", row(), quiet=(quiet, 1)) is None
    # the alert of the nudge's own delivery: with a detail, without one, a count out of range
    assert texts(pkg, notice("alert", ("CL-1", "CL-2"), detail="no_pane")) == [
        core_text(monkeypatch, "_nudge_alert", row(last_error="no_pane"))
    ]
    assert texts(pkg, notice("alert", ("CL-1", "CL-2"), code="unroutable")) == [
        core_text(monkeypatch, "_nudge_alert", row(code="unroutable"))
    ]
    assert texts(pkg, notice("alert", ("CL-1", "CL-2"), count=250, detail="no_pane")) == [
        core_text(
            monkeypatch,
            "_nudge_alert",
            row(last_error="no_pane"),
            quiet=("2026-12-19T10:29:00Z", 250),
        )
    ]


def planned_core(monkeypatch: pytest.MonkeyPatch, code: str, assignees: list[str]) -> str | None:
    members = [{"key": f"CL-{n}", "assignee_id": a} for n, a in enumerate(assignees, 1)]
    monkeypatch.setattr(watchdog, "planned_members", lambda reader, nid, rid: members)
    return nl._planned(None, w2n._row(code=code), w2n.NOW)  # type: ignore[arg-type]


def planned_plugin(pkg: SimpleNamespace, kind: str, assignees: list[str]) -> list[str]:
    keys = tuple(f"CL-{n}" for n in range(1, len(assignees) + 1))
    agent = kind == "planned_agent"
    minutes = watchdog.PLANNED_AGENT_MIN if agent else watchdog.PLANNED_COORDINATOR_MIN
    return texts(
        pkg,
        compose_input(
            kind,
            tuple(mem(k, None) for k in keys),
            threshold_min=minutes,
            holders=tuple(assignees),
        ),
    )


def test_both_planned_summaries_of_the_w2_golden_are_replayed_through_the_plugin(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    for n in (1, watchdog.PLANNED_SHOWN + 2):
        names = ["agent0"] * n
        assert planned_plugin(pkg, "planned_agent", names) == [
            planned_core(monkeypatch, "planned_stale", names)
        ]
    for holders in (
        ["agent0", "agent1", "agent2", "agent3"],
        ["agent1", "agent2", "agent3", "agent0"],  # sorted, and the first three
        ["agent1", "agent1", "agent2"],  # one name once
        ["a" * 40, "b"],  # clipped
        ["bad name", "ok"],  # an unusable name is `?`
    ):
        assert planned_plugin(pkg, "planned_coordinator", holders) == [
            planned_core(monkeypatch, "planned_stale_late", holders)
        ]
    assert planned_core(monkeypatch, "planned_stale", []) is None  # no ticket left: no notice
    assert groups(pkg, compose_input("planned_agent", ())) == ()


def test_a_stall_with_no_member_says_nothing(pkg: SimpleNamespace):
    """The wiring always passes the delivery's own ticket as a member (an Open note of the PR)."""
    assert groups(pkg, compose_input("stall", ())) == ()


# ---- the roads and the dormant state ------------------------------------------------------------


def test_every_shipping_road_carries_the_plugins_folder_whole_and_writes_no_bytecode_into_it():
    """CL-859 W3c/W3d: the image copies `plugins` to /app/plugins and, after its compile steps,
    never writes bytecode at run time (a cached file in a package would change its hash); the
    desktop bundle maps `plugins` to `resources/plugins`; neither image build takes a cache or a
    stray editor file."""
    docker = (ROOT / "infra" / "api.Dockerfile").read_text()
    lines = [line.strip() for line in docker.splitlines() if not line.lstrip().startswith("#")]
    compile_at = next(n for n, line in enumerate(lines) if "compileall" in line)
    assert lines.index("ENV PYTHONDONTWRITEBYTECODE=1") > compile_at
    assert any(line.endswith("plugins /app/plugins") and line.startswith("COPY") for line in lines)
    spec = (ROOT / "apps" / "desktop" / "sidecar" / "crewhub-sidecar.spec").read_text()
    assert '(str(root / "plugins"), "resources/plugins"),' in spec
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert {"**/__pycache__", "**/*.pyc", "**/.ruff_cache", "**/.DS_Store"} <= set(ignored)


def test_only_the_shadow_setup_calls_run_targeted():
    """CL-859 W3d, W3e-2a: the watchdog keeps using core's own rules; the ONE caller is the shadow's
    setup (a comparison, never a decision; the guard in `test_hooks_dispatcher.py` pins its use). A
    CALL of `run_targeted` (or a reference to it as a value) anywhere in src; its definition and
    words in comments do not count. Only a file whose text holds the name is parsed: a call or a
    reference needs the name in the text (a name composed at run time, e.g. by getattr, is a
    deliberate detour this test does not try to catch)."""
    src = ROOT / "services" / "api" / "src" / "crewhub_loops"
    used = []
    for path in src.rglob("*.py"):
        text = path.read_text()
        if "run_targeted" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
            if name == "run_targeted":
                used.append(path.relative_to(src).as_posix())
    assert sorted(used) == [
        "plugins/automation_host.py",
        "plugins/lifecycle_setup.py",
        "watchdog/scheduled_setup.py",
        "watchdog/scheduled_setup.py",
        "watchdog/shadow_setup.py",
    ]


# ---- round 2 (the six points of the second review, and the frozen folder) ---------------------------


def test_a_retried_stall_counts_its_minutes_to_the_deliverys_creation_not_to_now(
    pkg: SimpleNamespace,
):
    quiet, created = "2026-12-19T10:29:00Z", "2026-12-19T11:00:00.000Z"
    members = (mem("CL-9", quiet),)  # the delivery's own ticket (CL-21) has resumed: a group line
    retried = groups(pkg, compose_input("stall", members, created_at=created))
    fresh = groups(pkg, compose_input("stall", members))
    assert "31 min" in retried[0].text and "91 min" in fresh[0].text  # 11:00 vs 12:00, from 10:29
    assert retried[0].text.replace("31 min", "91 min") == fresh[0].text


def test_attention_members_are_never_packed_across_a_lead_or_a_project(pkg: SimpleNamespace):
    members = (
        mem("CL-1", None, recipient="lead-a", project="p1"),
        mem("CL-2", None, recipient="lead-a", project="p1"),
        mem("AC-1", None, recipient="lead-a", project="p2"),
        mem("CL-3", None, recipient="lead-b", project="p1"),
    )
    got = groups(pkg, compose_input("attention", members, recipient="coord", who="lane-a"))
    assert [g.ticket_keys for g in got] == [("CL-1", "CL-2"), ("AC-1",), ("CL-3",)]
    assert {g.recipient for g in got} == {"coord"}  # the coordinator is the recipient of each


def attention_core(monkeypatch: pytest.MonkeyPatch, row: dict[str, Any], **fake: Any) -> str | None:
    return core_text(monkeypatch, "_attention", row, **fake)


def test_the_attention_names_the_lanes_clipped_else_the_agent_else_lane_as_core_does(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    keys = ("CL-1", "CL-2")
    long = "x" * 24
    four = [{"name": n, "status": "blocked"} for n in ("a", "b", "c", long)]
    cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (
            {"members": [{"name": long, "status": "blocked"}]},
            {"blocked_names": (long,), "who": "z"},
        ),
        ({"members": four}, {"blocked_names": ("a", "b", "c", long), "who": "z"}),
        ({"agent": "lead-z"}, {"who": "lead-z"}),  # no blocked lane: the agent
        ({"agent": "y" * 25}, {"who": "y" * 25}),  # the agent is clipped too
        ({}, {"who": ""}),  # nothing: "lane"
    ]
    for payload, over in cases:
        want = attention_core(monkeypatch, w2n._row(), payload=payload)
        assert texts(pkg, notice("attention", keys, quiet=None, **over)) == [want], payload
    # a key that is not t:<ticket>:<episode>:attention: core says nothing, the caller says so
    assert attention_core(monkeypatch, w2n._row(dedupe_key="x")) is None
    assert groups(pkg, notice("attention", keys, quiet=None, episode_valid=False)) == ()


def test_an_alert_of_a_delivery_that_is_not_a_stalls_says_nothing_as_core_does(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    assert core_text(monkeypatch, "_nudge_alert", w2n._row(delivery_reason="lane")) is None
    assert groups(pkg, notice("alert", ("CL-1",), stalled_delivery=False)) == ()
    assert groups(pkg, notice("alert", ("CL-1",))) != ()


def test_the_longest_quiet_is_the_minimum_raw_stamp_as_cores_sql_takes_it(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """min() of the raw strings: an empty one wins, and then it cannot be read: no notice (the old
    plugin dropped it and used the other ticket's time)."""
    good = "2026-12-19T11:00:00.000Z"
    for kind, fn in (("unanswered", "_unanswered"), ("alert", "_nudge_alert")):
        members = (mem("CL-1", ""), mem("CL-2", good))
        i = compose_input(kind, members, recipient="coord", delivery_id="d_1", code="uncertain")
        assert groups(pkg, i) == ()
        assert core_text(monkeypatch, fn, w2n._row(), quiet=("", 1)) is None
        # with the stamps in the other order the minimum is the earlier REAL one, as in core
        ok = compose_input(
            kind,
            (mem("CL-1", good), mem("CL-2", "2026-12-19T10:29:00Z")),
            recipient="coord",
            delivery_id="d_1",
            code="uncertain",
            who="lead-a",
        )
        assert "(since 10:29 UTC)" in texts(pkg, ok)[0]


def test_a_frozen_folder_behind_a_symlink_is_resolved_like_the_other_roads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    real = tmp_path / "real"
    (real / "resources" / "plugins").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(sys, "_MEIPASS", str(link), raising=False)
    assert bundled.program_plugins_dir() == (real / "resources" / "plugins").resolve()
    assert bundled.same_folder(link / "resources" / "plugins", bundled.program_plugins_dir())


def load_inventory_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "chl_bundled_inventory", ROOT / "scripts" / "bundled_inventory.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_inventory_hashes_the_committed_blobs_and_refuses_what_differs_from_them(
    tmp_path: Path,
):
    inv = load_inventory_script()
    tracked = [
        inv.Tracked(PurePosixPath("plugin.json"), "100644", b'{"id": "x"}\n'),
        inv.Tracked(PurePosixPath("a.py"), "100644", b"x = 1\nprint(x)\n"),
    ]
    folder = tmp_path / "x"
    folder.mkdir()
    for t in tracked:
        (folder / t.path).write_bytes(t.data)
    assert inv.problems(tracked, folder, "") == []
    # the digest is the loader's own, over the blobs
    assert inv.digest_of(tracked) == bundled.package_sha256(folder)
    # git calls a CRLF copy clean (.gitattributes), the loader hashes its bytes: refused
    (folder / "a.py").write_bytes(b"x = 1\r\nprint(x)\r\n")
    assert any("differs" in p for p in inv.problems(tracked, folder, ""))
    (folder / "a.py").write_bytes(tracked[1].data)
    # an untracked or ignored file, a symlink, a mode that is not a plain file, git's own status
    (folder / ".DS_Store").write_bytes(b"")
    assert any("not the tracked" in p for p in inv.problems(tracked, folder, ""))
    (folder / ".DS_Store").unlink()
    (folder / "a.py").unlink()
    (folder / "a.py").symlink_to(folder / "plugin.json")
    assert any("not a plain file" in p for p in inv.problems(tracked, folder, ""))
    (folder / "a.py").unlink()
    (folder / "a.py").write_bytes(tracked[1].data)
    assert any(
        "mode 120000" in p
        for p in inv.problems([inv.Tracked(PurePosixPath("a.py"), "120000", b"")], folder, "")
    )
    assert inv.problems(tracked, folder, "!! plugins/x/__pycache__/\n")


def test_no_package_file_holds_a_carriage_return_so_the_working_tree_is_the_blob():
    """Independent of the script: the committed bytes of the package carry no CR, so the checkout
    on any platform (autocrlf or not) hashes as the inventory says."""
    for package in (PACKAGE, REPORT_PACKAGE):
        for path in package.iterdir():
            if path.name != bundled.FINDER_FILE:
                assert b"\r" not in path.read_bytes(), path.name


def test_each_lead_of_an_attention_notice_names_its_own_lanes_as_core_does(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    def lead(key: str, name: str) -> v.NoticeMember:
        return v.NoticeMember(
            ticket_key=key,
            reminder=1,
            quiet_since=None,
            subtasks=None,
            recipient=name,
            project="p1",
            blocked_names=(name,),
        )

    got = groups(
        pkg,
        compose_input(
            "attention",
            (lead("CL-1", "lead-a"), lead("CL-2", "lead-b")),
            recipient="coord",
            minutes=30,
        ),
    )
    want = [
        core_text(
            monkeypatch,
            "_attention",
            w2n._row(),
            payload={"members": [{"name": n, "status": "blocked"}]},
            tickets=k,
        )
        for k, n in (("CL-1", "lead-a"), ("CL-2", "lead-b"))
    ]
    assert [g.text for g in got] == want
    assert "lead-a blocked" in want[0] and "lead-b blocked" in want[1]
    # the agent fallback is per lead as well
    agent = [
        v.NoticeMember(
            ticket_key=k,
            reminder=1,
            quiet_since=None,
            subtasks=None,
            recipient=k,
            project="p1",
            who=w,
        )
        for k, w in (("CL-1", "ag-a"), ("CL-2", ""))
    ]
    got = groups(pkg, compose_input("attention", tuple(agent), recipient="coord", minutes=30))
    assert [g.text.split(": ")[2].split(" ")[0] for g in got] == ["ag-a", "lane"]


# ---- the parity grid: every kind of line over many leads, projects and tickets ---------------------
#
# Each cell builds the SAME situation twice: as the plugin's input, and as the rows and replaced reads of
# core's own functions (`_stalled_message`, `notification_lines`, `watchdog._pack`, the Planned summaries). The
# full text and the recipient of EVERY message must be equal. Leads 1-3 x projects 1-2 x one or many
# tickets per lead/project (one cell of the "many" shapes is long enough to split by the keys budget),
# the tickets of the leads interleaved, and the three ways an attention notice names its lanes.

GRID_NOW = "2026-12-19T12:00:00.000Z"
CORE_BUDGET = watchdog.KEYS_BUDGET


class Cell(SimpleNamespace):
    key: str
    lead: str
    project: str
    quiet: str
    nudges: int
    names: str  # attention: "names" | "agent" | "lane"


def shapes() -> list[tuple[int, int, str]]:
    return [(n_l, n_p, size) for n_l in (1, 2, 3) for n_p in (1, 2) for size in ("one", "many")]


def cells(n_leads: int, n_projects: int, size: str) -> list[Cell]:
    per = {"one": 1}.get(size, 3)
    out: list[Cell] = []
    for n in range(per):  # interleaved: ticket n of every lead/project before ticket n+1
        for lead_no in range(1, n_leads + 1):
            for proj_no in range(1, n_projects + 1):
                count = 70 if (size == "many" and (lead_no, proj_no, n) == (1, 1, 2)) else 1
                for extra in range(count):  # one cell long enough to split by the keys budget
                    number = 1000 + 100 * lead_no + 10 * proj_no + n * 40 + extra
                    out.append(
                        Cell(
                            key=f"CL-{number}",
                            lead=f"lead-{lead_no}",
                            project=f"p{proj_no}",
                            quiet=f"2026-12-19T{9 + n % 3:02d}:{(lead_no * 7 + proj_no * 11 + extra * 3) % 60:02d}:00Z",
                            nudges=1 + (n + extra) % 3,
                            names=("names", "agent", "lane")[(lead_no + proj_no + n + extra) % 3],
                        )
                    )
    return out


def partitions(items: list[Cell]) -> list[list[Cell]]:
    order: dict[tuple[str, str], list[Cell]] = {}
    for c in items:
        order.setdefault((c.lead, c.project), []).append(c)
    return list(order.values())


def minutes_to(now: str, quiet: str) -> int:
    done = datetime.fromisoformat(now.replace("Z", "+00:00")) - datetime.fromisoformat(
        quiet.replace("Z", "+00:00")
    )
    return int(done.total_seconds() // 60)


def core_stall(monkeypatch: pytest.MonkeyPatch, chunk: list[Cell], own: Cell) -> str:
    monkeypatch.setattr(
        delivery_kinds,
        "stall_live_members",
        lambda *a, **k: [w2.member(c.key, c.key, c.quiet, c.nudges) for c in chunk],
    )
    monkeypatch.setattr(delivery_kinds, "open_children_text", lambda reader, ids: {})
    payload = {
        "ticket": own.key,
        "quietMinutes": minutes_to(GRID_NOW, own.quiet),
        "quietSince": own.quiet,
        "nudge": own.nudges,
    }
    ticket_id = own.key if [c.key for c in chunk] == [own.key] else "no-such-ticket"
    row = {"ticket_id": ticket_id, "event_seq": 7, "created_at": "2026-12-19T12:00:00Z"}
    return delivery_kinds._stalled_message(  # type: ignore[arg-type]
        w2.FakeReader(payload), row, "postman: [ev 7]", f"{BASE}/{chunk[0].key}"
    )


def blocked(c: Cell) -> tuple[tuple[str, ...], str]:
    if c.names == "names":
        return (f"{c.key}-lane", "x" * 24, "b", "c"), ""
    return (), (c.key + "-agent" if c.names == "agent" else "")


def core_payload(c: Cell) -> dict[str, Any]:
    names, agent = blocked(c)
    if names:
        return {"members": [{"name": n, "status": "blocked"} for n in names], "agent": "ignored"}
    return {"agent": agent} if agent else {}


def as_member(c: Cell) -> v.NoticeMember:
    names, agent = blocked(c)
    return v.NoticeMember(
        ticket_key=c.key,
        reminder=c.nudges,
        quiet_since=c.quiet,
        subtasks=None,
        recipient=c.lead,
        project=c.project,
        blocked_names=names,
        who=agent,
    )


@pytest.mark.parametrize(("n_leads", "n_projects", "size"), shapes())
def test_compose_nudge_agrees_with_core_over_the_grid(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, n_leads: int, n_projects: int, size: str
):
    items = cells(n_leads, n_projects, size)
    members = tuple(as_member(c) for c in items)
    base = dict(members=members, max_keys_chars=CORE_BUDGET, recipient="coord")

    # stall: one message per lead/project, to that lead, with its own link and numbers. A stall group is
    # never longer than the keys budget: core defers the excess to the next tick (`group_full`), so
    # only the first pack of a long partition is a delivery
    sent = [part[: len(watchdog._pack(part, lambda c: c.key)[0])] for part in partitions(items)]
    stall_items = [c for part in sent for c in part]
    own = stall_items[0]
    want: list[tuple[str, str]] = [
        (
            part[0].lead,
            core_stall(monkeypatch, part, own if part[0] is own and len(part) == 1 else part[0]),
        )
        for part in sent
    ]
    stall = compose_input(
        "stall",
        members=tuple(as_member(c) for c in stall_items),
        max_keys_chars=CORE_BUDGET,
        recipient="coord",
        link=f"{BASE}/{own.key}",
        minutes=minutes_to(GRID_NOW, own.quiet),
        created_at=GRID_NOW,
    )
    assert [(g.recipient, g.text) for g in groups(pkg, stall)] == want

    # attention: one message per lead/project chunk to the coordinator, each naming ITS lead's lanes
    want = []
    for part in partitions(items):
        for chunk in watchdog._pack(part, lambda c: c.key):
            want.append(
                (
                    "coord",
                    core_text(
                        monkeypatch,
                        "_attention",
                        w2n._row(),
                        payload=core_payload(chunk[0]),
                        tickets=compress_keys([c.key for c in chunk]),
                    ),
                )
            )
    attention = compose_input("attention", **base | dict(minutes=30))
    assert [(g.recipient, g.text) for g in groups(pkg, attention)] == want

    # unanswered and the nudge's own alert: ONE message, the longest quiet and the highest count
    quiet = min(c.quiet for c in items)
    count = max(c.nudges for c in items)
    for kind, fn, row in (
        ("unanswered", "_unanswered", w2n._row()),
        ("alert", "_nudge_alert", w2n._row(last_error="no_pane")),
    ):
        lead = n_leads == 1  # one lead is named; several: none, which core calls "lane"
        row = {**row, "delivery_recipient_id": "lead-1" if lead else None}
        expect = core_text(
            monkeypatch,
            fn,
            row,
            quiet=(quiet, count),
            tickets=compress_keys([c.key for c in items]),
        )
        got = groups(
            pkg,
            compose_input(
                kind,
                **base
                | dict(
                    who="lead-1" if lead else "",
                    delivery_id="d_1",
                    code="uncertain",
                    detail="no_pane",
                ),
            ),
        )
        assert [(g.recipient, g.text) for g in got] == [("coord", expect)], kind

    # both Planned summaries over the tickets' holders: the text AND who gets it
    holders = [c.lead for c in items]
    for code, kind in (
        ("planned_stale", "planned_agent"),
        ("planned_stale_late", "planned_coordinator"),
    ):
        minutes = (
            watchdog.PLANNED_AGENT_MIN
            if kind == "planned_agent"
            else watchdog.PLANNED_COORDINATOR_MIN
        )
        got = groups(
            pkg,
            compose_input(
                kind,
                tuple(mem(f"CL-{n}", None) for n in range(1, len(holders) + 1)),
                recipient="r1",
                threshold_min=minutes,
                holders=tuple(holders),
            ),
        )
        assert [(g.recipient, g.text) for g in got] == [
            ("r1", planned_core(monkeypatch, code, holders))
        ], kind


def test_a_members_own_who_beats_the_inputs_names_and_each_chunk_names_its_own_first_ticket(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    def member(key: str, **own: Any) -> v.NoticeMember:
        return v.NoticeMember(
            ticket_key=key,
            reminder=1,
            quiet_since=None,
            subtasks=None,
            recipient="l",
            project="p",
            **own,
        )

    # the input's names stand in only for a ticket that carries neither names nor an agent
    got = groups(
        pkg,
        compose_input(
            "attention",
            (member("CL-1", who="agent-b"), member("CL-2")),
            recipient="coord",
            minutes=30,
            blocked_names=("lane-a",),
            max_keys_chars=6,  # one ticket per message
        ),
    )
    assert [g.text.split(": ")[2].split(" ")[0] for g in got] == ["agent-b", "lane-a"]
    # chunks of one partition: each is named by ITS first ticket, as core reads it
    keys = [f"CL-{n}" for n in range(1000, 1030)]
    members = tuple(member(k, who="x" if n < 14 else "y") for n, k in enumerate(keys))
    got = groups(
        pkg,
        compose_input(
            "attention", members, recipient="coord", minutes=30, max_keys_chars=CORE_BUDGET
        ),
    )
    assert len(got) == 2
    want = [
        core_text(
            monkeypatch,
            "_attention",
            w2n._row(),
            payload={"agent": a},
            tickets=compress_keys(list(c)),
        )
        for a, c in (("x", keys[:27]), ("y", keys[27:]))
    ]
    assert [g.text for g in got] == want
    assert (
        " x blocked" in got[0].text and " y blocked" in got[1].text
    )  # chunk 2 starts at ticket 27 (y)


RE_FLAGS = {f"re.{n}" for n in ("A", "ASCII", "I", "IGNORECASE", "M", "MULTILINE", "S", "DOTALL")}
MUTABLE_CALLS = {
    "list",
    "dict",
    "set",
    "bytearray",
    "defaultdict",
    "deque",
    "Counter",
    "OrderedDict",
}


def state_problems(source: str) -> list[str]:
    """What in a module's text would be state kept between calls (the shadow runs this package on
    every tick): a module-level list, dict, set or any call result (other than a compiled pattern,
    a frozenset or a timedelta of constants, a `Literal[...]`); an assignment target that is not a
    plain name (an attribute, an item, a starred name); a function default that is not a constant;
    `global` and `nonlocal`; a class; a decorator other than `hookimpl("name")`; an attribute or
    item store anywhere; a mutable local of a function that a function inside it reads (a closure
    that keeps state). Constants, tuples of constants, imports and plain defs only."""
    tree = ast.parse(source)
    problems: list[str] = []

    def fixed(node: ast.AST) -> bool:
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Attribute):
            return ast.unparse(node) in RE_FLAGS
        if isinstance(node, ast.Tuple):
            return all(fixed(e) for e in node.elts)
        if isinstance(node, ast.UnaryOp):
            return fixed(node.operand)
        if isinstance(node, ast.Subscript):  # Literal["a", "b"]
            return ast.unparse(node.value) == "Literal" and fixed(node.slice)
        if isinstance(node, ast.Call):
            callee = ast.unparse(node.func)
            return (
                callee in {"re.compile", "frozenset", "timedelta"}
                and all(fixed(a) for a in node.args)
                and all(fixed(k.value) for k in node.keywords)
            )
        return False

    def plain(target: ast.AST) -> bool:
        if isinstance(target, ast.Name):
            return True
        return isinstance(target, ast.Tuple | ast.List) and all(plain(e) for e in target.elts)

    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if not all(plain(t) for t in targets):
                problems.append("target " + ast.unparse(node)[:50])
            elif any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                if not (isinstance(value, ast.List) and all(fixed(e) for e in value.elts)):
                    problems.append("__all__")
            elif value is None or not fixed(value):
                problems.append(ast.unparse(node)[:60])
        elif isinstance(node, ast.ClassDef):
            problems.append(f"class {node.name}")
        elif isinstance(node, ast.Expr):  # only the docstring
            if not isinstance(node.value, ast.Constant):
                problems.append(ast.unparse(node)[:60])
        elif not isinstance(node, ast.Import | ast.ImportFrom | ast.FunctionDef):
            problems.append(type(node).__name__)

    def mutable(value: ast.AST | None) -> bool:
        if isinstance(value, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp):
            return True
        if isinstance(value, ast.SetComp):
            return True
        return isinstance(value, ast.Call) and ast.unparse(value.func) in MUTABLE_CALLS

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            defaults = [*node.args.defaults, *node.args.kw_defaults]
            if any(d is not None and not fixed(d) for d in defaults):
                problems.append(f"a default of {getattr(node, 'name', 'a lambda')}")
            if not isinstance(node, ast.Lambda):
                for deco in node.decorator_list:
                    ok_deco = (
                        isinstance(deco, ast.Call)
                        and ast.unparse(deco.func) == "hookimpl"
                        and all(isinstance(a, ast.Constant) for a in deco.args)
                        and not deco.keywords
                    )
                    if not ok_deco:
                        problems.append(f"a decorator on {node.name}")
                inner = [
                    n
                    for n in ast.walk(node)
                    if n is not node and isinstance(n, ast.FunctionDef | ast.Lambda)
                ]
                kept = {
                    t.id
                    for n in ast.walk(node)
                    if isinstance(n, ast.Assign | ast.AnnAssign) and mutable(n.value)
                    for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                    if isinstance(t, ast.Name)
                }
                for fn in inner:
                    read = {
                        n.id
                        for n in ast.walk(fn)
                        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                    }
                    for name in sorted(kept & read):
                        problems.append(f"{name}: a mutable local read by an inner function")
        elif isinstance(node, ast.Global | ast.Nonlocal):
            problems.append("global")
        elif isinstance(node, ast.Attribute | ast.Subscript) and isinstance(node.ctx, ast.Store):
            problems.append("a store into " + ast.unparse(node)[:40])
    return problems


def test_the_package_holds_no_state_between_calls():
    files = sorted(PACKAGE.glob("*.py"))
    assert [f.name for f in files] == ["decide.py", "plugin.py", "policy.py", "text.py"]
    for path in files:
        assert state_problems(path.read_text()) == [], path.name


def test_the_state_guard_refuses_the_forms_an_honest_mistake_writes():
    assert state_problems("X = (1, 2)\ndef f(a, b=None, *, c=3): return a\n") == []
    assert state_problems("import re\nP = re.compile('a', re.I)\n") == []
    for source in (
        "def f(x, seen=[]): seen.append(x)",
        "def f(x, *, cache={}): return x",
        "class Cache:\n    seen = []",
        "def f(x):\n    global last\n    last = x",
        "import functools\n@functools.cache\ndef f(x): return x",
        "SEEN = []",
        "g = lambda x, seen=[]: seen",
        "FIRST, *REST = (1, 2, 3)",
        "import re\nP = re.compile('a', flags=[])",
        "import re\nS = re.Scanner",
        "def f(x):\n    f.calls = 1",
        "def f(x):\n    D[x] = 1",
        "def register(ctx):\n    seen = {}\n    def hook(x):\n        return seen.get(x)\n    return hook",
        "def register(ctx):\n    seen = []\n    ctx.add(lambda x: seen)",
    ):
        assert state_problems(source), source


# -- W3e-2b: the Planned pass ---------------------------------------------------------------------


def planned_world(db: Database, *tickets: tuple[str, ...]) -> None:
    with write_tx(db, None) as tx:
        for pid in ("lead", "coord", "other"):
            tx.execute(
                "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at)"
                " VALUES (?, 'agent', ?, ?)",
                (pid, pid, PLANNED_STAMP),
            )
            tx.execute(
                "INSERT OR IGNORE INTO agents (principal_id, herdr_session, role, is_coordinator)"
                " VALUES (?, 's', 'lead', ?)",
                (pid, int(pid == "coord")),
            )
        tx.execute(
            "INSERT OR IGNORE INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_1', 'p', 'CL', 'P', 'lead', ?, ?)",
            (PLANNED_STAMP, PLANNED_STAMP),
        )
        for n, (key, since, *who) in enumerate(tickets, 1):
            tx.execute(
                "INSERT INTO tickets (id, key, project_id, number, title, kind, status,"
                " assignee_id, created_by, created_at, updated_at, status_changed_at)"
                " VALUES (?, ?, 'pr_1', ?, 'T', 'task', 'planned', ?, 'lead', ?, ?, ?)",
                (
                    f"t_{key}",
                    key,
                    n + int(key[-1]) * 10,
                    who[0] if who else "lead",
                    since,
                    since,
                    since,
                ),
            )


def test_identity_on_planned_scan_the_pass_writes_the_same_with_and_without_the_shadow():
    from crewhub_loops.domain import watchdog

    cfg = watchdog.WatchdogConfig(mode="nudge")
    results, notes = [], []
    for sink in ([], None):  # a shadow collecting, and none
        db = Database(":memory:")
        migrated(db)
        planned_world(db, ("CL-1", "2026-12-19T09:00:00.000Z"))
        with write_tx(db, None) as tx:
            results.append(watchdog.planned_pass(tx, now=NOW, cfg=cfg, nudging={"pr_1"}, sink=sink))
        if sink is not None:
            watchdog._look_up_early(db, sink)
        columns = "recipient_id, code, dedupe_key, ticket_id, created_at"
        sql = f"SELECT {columns} FROM notifications ORDER BY code"  # noqa: S608
        notes.append([tuple(r) for r in db.query(sql)])
    assert results[0] == results[1] == (1, 1)
    assert notes[0] == notes[1] != []


def test_the_planned_pass_and_the_built_in_make_the_same_notices(pkg: SimpleNamespace):
    from crewhub_loops.domain import watchdog

    planned = pkg.hooks["on_planned_scan"]
    cfg = watchdog.WatchdogConfig(mode="nudge")
    db = Database(":memory:")
    migrated(db)
    sink: list[Any] = []
    # CL-1 has waited 3 h (both notices), CL-2 only 40 min (the agent's, later)
    planned_world(db, ("CL-1", "2026-12-19T09:00:00.000Z"))
    with write_tx(db, None) as tx:
        made = watchdog.planned_pass(tx, now=NOW, cfg=cfg, nudging={"pr_1"}, sink=sink)
    watchdog._look_up_early(db, sink)
    assert made == (1, 1)
    (first,) = sink
    item = shadow_setup.planned_item(first)
    assert freeze_item(item).core == item.core  # what the shadow's submit would keep
    got = planned(item.facts["batch"])
    assert [(i.ticket_key, i.level) for i in item.core.items] == [
        ("CL-1", "agent"),
        ("CL-1", "coordinator"),
    ]
    assert got == item.core  # the built-in would have made the same two notices
    # a second ticket falls due while the first notices hold the window: core makes none, nor does it
    with write_tx(db, None) as tx:  # the drain claimed them: they hold the window from then on
        tx.execute("UPDATE notifications SET claimed_at = created_at, sent_at = created_at")
    planned_world(db, ("CL-2", "2026-12-19T11:00:00.000Z"))
    sink.clear()
    with write_tx(db, None) as tx:
        again = watchdog.planned_pass(
            tx, now=NOW + timedelta(minutes=10), cfg=cfg, nudging={"pr_1"}, sink=sink
        )
    watchdog._look_up_early(db, sink)
    assert again == (0, 0)
    item = shadow_setup.planned_item(sink[0])
    assert freeze_item(item).core == item.core  # what the shadow's submit would keep
    assert item.core.items == () and planned(item.facts["batch"]) == item.core
    # a third ticket, another agent's, falls due in the same window: core makes ITS notice only
    # (the first agent is still inside its window), and the built-in agrees on that answer
    planned_world(db, ("CL-3", "2026-12-19T11:00:00.000Z", "other"))
    sink.clear()
    with write_tx(db, None) as tx:
        some = watchdog.planned_pass(
            tx, now=NOW + timedelta(minutes=11), cfg=cfg, nudging={"pr_1"}, sink=sink
        )
    watchdog._look_up_early(db, sink)
    assert some == (1, 0)
    item = shadow_setup.planned_item(sink[0])
    assert freeze_item(item).core == item.core  # what the shadow's submit would keep
    assert [(i.ticket_key, i.level) for i in item.core.items] == [("CL-3", "agent")]
    assert planned(item.facts["batch"]) == item.core


def planned_pass_items(db: Database, minutes: dict[str, int], *, who: dict[str, str] | None = None):
    """Run the Planned pass over tickets that have waited `minutes` (key: minutes) and return what
    core made, the shadow's records and the built-in's answer to each."""
    planned_world(
        db,
        *(
            (k, to_iso(NOW - timedelta(minutes=m)), *([who[k]] if who else []))
            for k, m in minutes.items()
        ),
    )
    sink: list[Any] = []
    with write_tx(db, None) as tx:
        made = watchdog.planned_pass(
            tx, now=NOW, cfg=watchdog.WatchdogConfig(mode="nudge"), nudging={"pr_1"}, sink=sink
        )
    watchdog._look_up_early(db, sink)
    return made, sink


def answers(pkg: SimpleNamespace, sink: list[Any]) -> list[Any]:
    """(kind, did the built-in say what core did) for every record of the pass."""
    planned = pkg.hooks["on_planned_scan"]
    out = []
    for raw in sink:
        if isinstance(raw, watchdog.ShadowPlanned):
            item = shadow_setup.planned_item(raw)
            out.append((item.kind, planned(item.facts["batch"]) == item.core))
    return out


def assert_grouping(
    pkg: SimpleNamespace,
    sink: list[Any],
    kind: str,
    flat: tuple[str, ...],
    expected: list[tuple[str, tuple[str, ...]]],
) -> v.ComposeInput:
    items = shadow_setup.items_of(sink, WatchdogConfig(mode="nudge"))
    (item,) = [freeze_item(i) for i in items if i.kind == f"group_{kind}"]
    assert item.hook == "compose_nudge"
    view = item.facts["input"]
    assert view.kind == kind and view.grouping_only
    assert tuple(m.ticket_key for m in view.members) == flat  # before core grouped anything
    assert [(g.recipient, g.ticket_keys) for g in item.core.groups] == expected
    answer = pkg.hooks[item.hook](view)
    assert answer == item.core
    # A duplicate, a different recipient or changed order must reach the evidence as a difference.
    first, *rest = answer.groups
    for changed in (
        (*answer.groups, first),
        (dataclasses.replace(first, recipient="wrong"), *rest),
        (dataclasses.replace(first, ticket_keys=first.ticket_keys[::-1]), *rest),
    ):
        bad = SimpleNamespace(status="ok", value=v.Composition(groups=changed))
        assert compare(item.core, bad, item.norm)[0] == "differ"
    return view


def grouping_world(monkeypatch: pytest.MonkeyPatch) -> Database:
    db = Database(":memory:")
    migrated(db)
    planned_world(
        db,
        *(
            (key, PLANNED_STAMP, "other" if key == "CL-2" else "lead")
            for key in ("CL-1", "CL-2", "CL-3", "CL-4", "QQ-1")
        ),
    )
    with write_tx(db, None) as tx:
        tx.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_2', 'q', 'QQ', 'Q', 'lead', ?, ?)",
            (PLANNED_STAMP, PLANNED_STAMP),
        )
        tx.execute("UPDATE tickets SET project_id = 'pr_2' WHERE key = 'QQ-1'")
        tx.execute("UPDATE tickets SET status = 'in_progress'")
    monkeypatch.setattr(watchdog.nudge_switch, "intervening_projects", lambda tx: {"pr_1", "pr_2"})
    return db


def test_stalls_group_by_lead_and_project_then_unanswered_by_delivery_without_duplicates(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(watchdog, "KEYS_BUDGET", 10)
    monkeypatch.setattr(shadow_setup, "KEYS_BUDGET", 10)
    db = grouping_world(monkeypatch)
    cfg = WatchdogConfig(mode="nudge")
    flat = ("CL-1", "CL-2", "CL-3", "QQ-1")
    parts = [("CL-1", "CL-3"), ("CL-2",), ("QQ-1",)]
    sink: list[Any] = []
    monkeypatch.setattr(
        watchdog, "decide", lambda f: watchdog.Decision("onset_stalled", nudge=not f.send_blocked)
    )
    result = watchdog.tick(db, None, now=NOW, cfg=cfg, sink=sink)
    assert result.nudged == len(db.query("SELECT id FROM deliveries")) == 3
    assert_grouping(
        pkg, sink, "stall", flat, list(zip(("lead", "other", "lead"), parts, strict=True))
    )
    # CL-4 did not fit. It gets a second delivery to the same lead in the same project next
    # tick. Unanswered notices must keep the two deliveries separate.
    monkeypatch.setattr(
        watchdog,
        "decide",
        lambda f: watchdog.NONE if f.send_blocked else watchdog.Decision("nudge"),
    )
    later = watchdog.tick(db, None, now=NOW + timedelta(minutes=2), cfg=cfg)
    assert later.nudged == 1
    sink.clear()
    monkeypatch.setattr(watchdog, "decide", lambda f: watchdog.Decision("escalate"))
    monkeypatch.setattr(watchdog, "_escalation_due", lambda ctx, delivery: True)
    result = watchdog.tick(db, None, now=NOW + timedelta(minutes=4), cfg=cfg, sink=sink)
    assert result.escalated == len(db.query("SELECT id FROM notifications")) == 4
    view = assert_grouping(
        pkg, sink, "unanswered", (*flat, "CL-4"), [("coordinator", p) for p in (*parts, ("CL-4",))]
    )
    assert len({m.delivery_id for m in view.members}) == 4


def test_attention_splits_after_the_exact_budget_without_an_extra_notification(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    # Two four-character keys plus separators fit exactly. Only the next key starts a notice.
    monkeypatch.setattr(watchdog, "KEYS_BUDGET", 10)
    monkeypatch.setattr(shadow_setup, "KEYS_BUDGET", 10)
    monkeypatch.setattr(watchdog, "decide", lambda f: watchdog.Decision("onset_attention"))
    sink: list[Any] = []
    for into in (None, sink):
        db = grouping_world(monkeypatch)
        watchdog.tick(db, None, now=NOW, cfg=WatchdogConfig(mode="nudge"), sink=into)
        assert [
            tuple(r)
            for r in db.query(
                "SELECT recipient_id, ticket_id FROM notifications ORDER BY ticket_id"
            )
        ] == [("coord", f"t_{key}") for key in ("CL-1", "CL-2", "CL-4", "QQ-1")]
    assert_grouping(
        pkg,
        sink,
        "attention",
        ("CL-1", "CL-2", "CL-3", "CL-4", "QQ-1"),
        [("coordinator", p) for p in (("CL-1", "CL-3"), ("CL-4",), ("CL-2",), ("QQ-1",))],
    )


def test_planned_groups_in_recipient_order_but_keeps_age_order_inside_each_summary(
    pkg: SimpleNamespace,
):
    db = Database(":memory:")
    migrated(db)
    made, sink = planned_pass_items(
        db,
        {"CL-4": 180, "CL-3": 170, "CL-2": 160, "CL-1": 150},
        who={"CL-4": "other", "CL-3": "lead", "CL-2": "other", "CL-1": "lead"},
    )
    assert made == (2, 1)
    assert len(db.query("SELECT id FROM notifications")) == 3
    assert len([r for r in sink if isinstance(r, watchdog.ShadowPlanned)]) == 1
    flat = ("CL-4", "CL-3", "CL-2", "CL-1")
    assert_grouping(
        pkg, sink, "planned_agent", flat, [("lead", ("CL-3", "CL-1")), ("other", ("CL-4", "CL-2"))]
    )
    assert_grouping(pkg, sink, "planned_coordinator", flat, [("coord", flat)])


@pytest.mark.parametrize(
    ("candidates", "kind", "old_kinds"),
    [
        # The coordinator gets an agent notice first, blocking its early coordinator level.
        (
            (
                cand("CL-1", "agent", "coord", 60),
                cand("CL-2", "agent", "other", 20),
                cand("CL-2", "coordinator", "coord", 20),
            ),
            "planned_due_agent",
            ("planned", "planned_early_agent"),
        ),
        (
            (cand("CL-1", waiting=60), cand("CL-1", "coordinator", "coord", 60)),
            "planned_due_coord",
            ("planned", "planned_early_coord"),
        ),
        (
            (
                cand("CL-1", waiting=60),
                cand("CL-2", "agent", "other", 20),
                cand("CL-1", "coordinator", "coord", 60),
                cand("CL-2", "coordinator", "coord", 20),
            ),
            "planned_due_both",
            ("planned", "planned_early_agent", "planned_early_coord"),
        ),
        (
            (cand("CL-1", waiting=20), cand("CL-1", "coordinator", "coord", 20, last=10)),
            "planned_held_agent",
            ("planned_held", "planned_early_agent"),
        ),
        (
            (cand("CL-1", waiting=20, last=10), cand("CL-1", "coordinator", "coord", 20)),
            "planned_held_coord",
            ("planned_held", "planned_early_coord"),
        ),
        (
            (cand("CL-1", waiting=20), cand("CL-1", "coordinator", "coord", 20)),
            "planned_held_both",
            ("planned_held", "planned_early_agent", "planned_early_coord"),
        ),
        # No observable early level. A blocked recipient cannot grant coverage.
        (
            (cand("CL-1", waiting=20, last=10), cand("CL-1", "coordinator", "coord", 20, last=10)),
            "planned_held",
            ("planned_held",),
        ),
        (
            (cand("CL-1", waiting=60), cand("CL-1", "coordinator", "coord", 60, last=10)),
            "planned",
            ("planned",),
        ),
    ],
)
def test_one_planned_question_keeps_the_old_answers_and_exact_coverage(
    pkg: SimpleNamespace,
    candidates: tuple[v.PlannedCandidate, ...],
    kind: str,
    old_kinds: tuple[str, ...],
) -> None:
    from crewhub_loops.domain import shadow_evidence as ev
    from crewhub_loops.domain import watchdog_shadow as ws
    from test_watchdog_shadow import Clock, counts, finished, ok, tick_seen

    db = Database(":memory:")
    migrated(db)
    planned_world(db)
    with write_tx(db, None) as tx:
        for c in candidates:
            if c.last_notice_at:
                note = watchdog.notify(
                    tx,
                    recipient_id=c.recipient,
                    code=watchdog.PLANNED_AGENT_CODE,
                    dedupe_key=c.recipient,
                    subject="previous notice",
                )
                assert note
                tx.execute(
                    "UPDATE notifications SET created_at = ?, claimed_at = ?, sent_at = ? WHERE id = ?",
                    (c.last_notice_at, c.last_notice_at, c.last_notice_at, note),
                )
    tickets = [c for c in candidates if c.level == "agent"]
    _, sink = planned_pass_items(
        db,
        {c.ticket_key: c.waiting_min for c in tickets},
        who={c.ticket_key: c.recipient for c in tickets},
    )
    assert len(sink) == 1
    items = shadow_setup.items_of(sink, WatchdogConfig(mode="nudge"))
    assert [i.kind for i in items] == [kind]

    # The old producer repeated the same complete batch once per kind.
    # Build that batch independently of the current producer and coverage map.
    planned = pkg.hooks["on_planned_scan"]
    old = v.PlannedBatch(now=to_iso(NOW), candidates=candidates)
    previous = [planned(old) for _ in old_kinds]
    questions: list[tuple[str, v.PlannedBatch, v.Eligibility]] = []

    def ask(item: ws.Item) -> SimpleNamespace:
        answer = planned(item.facts["batch"])
        questions.append((item.hook, item.facts["batch"], answer))
        return ok(answer)

    boot = ev.start_boot(db)
    shadow = ws.Shadow(db, ask, clock=Clock())
    ev.record_batch(db, boot, shadow._ask(items))
    assert questions == [("on_planned_scan", old, items[0].core)]
    assert previous == [questions[0][2]] * len(old_kinds)
    assert counts(db) == {(kind, "equal"): 1}
    tick_seen(
        db,
        boot,
        [(h, kinds[0]) for h, kinds in ev.REQUIRED_COVERAGE.items() if h != "on_planned_scan"],
    )
    finished(db, boot)
    window = ev.window(db)
    assert window.start_boot == boot
    missing = {k for h, k in window.missing if h == "on_planned_scan"}
    assert missing == {
        "planned",
        "planned_idle",
        "planned_early_agent",
        "planned_early_coord",
    } - set(old_kinds)
    db.close()


def test_an_empty_pass_and_tickets_below_their_threshold_are_asked_of_the_built_in(
    pkg: SimpleNamespace,
):
    """W3g-2b: the threshold test is the built-in's, so it is asked about tickets BELOW it; each
    level that holds one has its own required kind; only a truly empty pass is `planned_idle`."""
    db = Database(":memory:")
    migrated(db)
    made, sink = planned_pass_items(db, {})  # active, nothing in Planned
    assert made == (0, 0) and answers(pkg, sink) == [("planned_idle", True)]
    assert shadow_setup.planned_item(sink[0]).facts["batch"].candidates == ()
    # CL-1: 20 min (below both thresholds), CL-2: 60 min (agent due, coordinator not yet)
    db = Database(":memory:")
    migrated(db)
    made, sink = planned_pass_items(db, {"CL-1": 20, "CL-2": 60})
    assert made == (1, 0)
    got = answers(pkg, sink)
    assert got == [("planned_due_both", True)]
    batch = shadow_setup.planned_item(sink[0]).facts["batch"]
    assert {(c.ticket_key, c.level, c.waiting_min, c.threshold_min) for c in batch.candidates} == {
        ("CL-1", "agent", 20, 30),
        ("CL-1", "coordinator", 20, 120),
        ("CL-2", "agent", 60, 30),
        ("CL-2", "coordinator", 60, 120),
    }
    # only tickets below their threshold: not a `planned` pass, and not an idle one either
    db = Database(":memory:")
    migrated(db)
    made, sink = planned_pass_items(db, {"CL-1": 20})
    assert made == (0, 0)
    assert answers(pkg, sink) == [("planned_held_both", True)]
    # a ticket whose agent notice was said does not come back at agent level, only at coordinator's
    db = Database(":memory:")
    migrated(db)
    planned_pass_items(db, {"CL-2": 60})
    with write_tx(db, None) as tx:
        tx.execute("UPDATE notifications SET claimed_at = created_at, sent_at = created_at")
    sink = []
    with write_tx(db, None) as tx:
        watchdog.planned_pass(
            tx, now=NOW, cfg=WatchdogConfig(mode="nudge"), nudging={"pr_1"}, sink=sink
        )
    watchdog._look_up_early(db, sink)
    assert sink[0].early_agent == () and [k for k, _, _ in sink[0].early_coordinator] == ["CL-2"]


def test_a_recipient_the_pass_already_tells_hides_the_coordinator_threshold_so_it_is_no_evidence(
    pkg: SimpleNamespace,
):
    """The coordinator was just given an agent notice (CL-1 is its own ticket, 60 min): its
    coordinator notice for CL-2 (20 min) waits for the next window whatever the threshold says, so
    the pass must not count as a comparison of the coordinator's threshold."""
    db = Database(":memory:")
    migrated(db)
    made, sink = planned_pass_items(
        db, {"CL-1": 60, "CL-2": 20}, who={"CL-1": "coord", "CL-2": "other"}
    )
    assert made == (1, 0)
    assert answers(pkg, sink) == [("planned_due_agent", True)]


def test_the_edges_29_30_and_119_120_minutes_are_real_comparisons(pkg: SimpleNamespace):
    """A `<` that became `<=` in the built-in (or a threshold off by one) is a difference here: core
    selects by its own SQL cut, the built-in by `waiting_min < threshold_min`."""
    for minutes, expect in ((29, (0, 0)), (30, (1, 0)), (119, (1, 0)), (120, (1, 1))):
        db = Database(":memory:")
        migrated(db)
        made, sink = planned_pass_items(db, {"CL-1": minutes})
        assert made == expect, minutes
        got = answers(pkg, sink)
        assert got and all(equal for _, equal in got), (minutes, got)


def test_planned_limits_keep_global_time_and_id_order_across_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project must not take all the slots just because its rows are read first."""
    monkeypatch.setattr(watchdog, "MAX_PLANNED", 2)
    monkeypatch.setattr(watchdog, "MAX_EARLY", 2)
    db = Database(":memory:")
    try:
        migrated(db)
        # The oldest due and early tickets come from different projects.
        # Insert each tie in reverse ID order. The second project wins both.
        ages = {"CL-1": 140, "AA-2": 150, "AA-3": 140, "CL-4": 10, "CL-5": 20, "AA-6": 10}
        # Older tickets from an archived project must never use a slot
        # or hide overflow in either early scan.
        ages.update({"BB-7": 28, "BB-8": 27, "BB-9": 26})
        planned_world(db, *((key, to_iso(NOW - timedelta(minutes=m))) for key, m in ages.items()))
        sink: list[Any] = []
        with write_tx(db) as tx:
            tx.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
                " VALUES ('pr_2', 'other', 'AA', 'Other', 'lead', ?, ?)",
                (PLANNED_STAMP, PLANNED_STAMP),
            )
            tx.execute("UPDATE tickets SET project_id = 'pr_2' WHERE key LIKE 'AA-%'")
            tx.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at,"
                " archived_at)"
                " VALUES ('pr_3', 'retired', 'BB', 'Retired', 'lead', ?, ?, ?)",
                (PLANNED_STAMP, PLANNED_STAMP, PLANNED_STAMP),
            )
            tx.execute("UPDATE tickets SET project_id = 'pr_3' WHERE key LIKE 'BB-%'")
            watchdog.planned_pass(
                tx,
                now=NOW,
                cfg=WatchdogConfig(mode="nudge"),
                nudging={"pr_1", "pr_2", "pr_3"},
                sink=sink,
            )
        watchdog._look_up_early(db, sink)
        assert [key for key, _, _ in sink[0].agent] == ["AA-2", "AA-3"]
        assert [key for key, _, _ in sink[0].early_agent] == ["CL-5", "AA-6"]
        assert [key for key, _, _ in sink[0].early_coordinator] == ["CL-5", "AA-6"]
        assert watchdog.ShadowLost("on_planned_scan", "planned_early_overflow") in sink
    finally:
        db.close()


@pytest.mark.parametrize("extra", [False, True])
def test_equal_age_planned_tickets_after_prior_notices_keep_independent_limits(
    monkeypatch: pytest.MonkeyPatch, extra: bool
) -> None:
    monkeypatch.setattr(watchdog, "MAX_EARLY", 2)
    db = Database(":memory:")
    try:
        migrated(db)
        since = to_iso(NOW - timedelta(minutes=10))
        planned_world(db, *((f"CL-{i}", since) for i in range(1, 10 if extra else 9)))
        sink: list[Any] = []
        with write_tx(db) as tx:
            # The first full page is parked. After it, each level has a
            # different set of prior notices, all at the same timestamp.
            tx.execute(
                "UPDATE tickets SET parked_until = ?, parked_by = 'other',"
                " parked_reason = 'waiting', parked_at = ? WHERE key IN ('CL-1','CL-2','CL-3')",
                (to_iso(NOW + timedelta(minutes=5)), since),
            )
            tx.execute(
                "INSERT INTO planned_notice (ticket_id, since, level, recipient_id,"
                " notification_id, created_at) VALUES ('t_CL-8', ?, 'agent', 'other', 'n', ?)",
                (since, since),
            )
            for level, recipient, keep in (("agent", "lead", 4), ("coordinator", "coord", 6)):
                for i in (4, 5, 6, 7):
                    if i != keep:
                        tx.execute(
                            "INSERT INTO planned_notice (ticket_id, since, level, recipient_id,"
                            " notification_id, created_at) VALUES (?, ?, ?, ?, 'n', ?)",
                            (f"t_CL-{i}", since, level, recipient, since),
                        )
            assert watchdog.planned_pass(
                tx, now=NOW, cfg=WatchdogConfig(mode="nudge"), nudging={"pr_1"}, sink=sink
            ) == (0, 0)
        watchdog._look_up_early(db, sink)
        assert [r[0] for r in sink[0].early_agent] == ["CL-4", "CL-8"]
        assert [r[0] for r in sink[0].early_coordinator] == ["CL-6", "CL-8"]
        lost = watchdog.ShadowLost("on_planned_scan", "planned_early_overflow")
        assert (lost in sink) is extra
    finally:
        db.close()


def test_the_tickets_that_are_not_due_yet_are_read_after_the_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-917: up to eight pages that no write may wait for; and only what the pass itself saw."""
    db = Database(":memory:")
    try:
        migrated(db)
        planned_world(db, ("CL-1", to_iso(NOW - timedelta(minutes=10))))
        read, in_a_write = watchdog._early_rows, []

        def early(reader: Any, params: dict[str, object], *, coordinator: bool) -> Any:
            with db.exclusive("test") as conn:
                in_a_write.append(conn.in_transaction)
                if not coordinator:  # another write comes in between
                    conn.execute(
                        "UPDATE tickets SET status_changed_at = ? WHERE key = 'CL-2'",
                        (to_iso(NOW + timedelta(seconds=1)),),
                    )
            return read(reader, params, coordinator=coordinator)

        planned_world(db, ("CL-2", to_iso(NOW - timedelta(minutes=5))))
        monkeypatch.setattr(watchdog, "_early_rows", early)
        monkeypatch.setattr(watchdog.nudge_switch, "intervening_projects", lambda tx: {"pr_1"})
        sink: list[Any] = []
        watchdog.tick(db, None, now=NOW, cfg=WatchdogConfig(mode="nudge"), sink=sink)
        (raw,) = [r for r in sink if isinstance(r, watchdog.ShadowPlanned)]
        assert in_a_write == [False, False]
        assert [r[0] for r in raw.early_agent] == ["CL-1"]
        assert [r[0] for r in raw.early_coordinator] == ["CL-1"]
    finally:
        db.close()


def test_a_band_of_told_tickets_cannot_starve_the_young_ones_and_an_overflow_is_a_loss(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """Fable's case, scaled to a cap of 3: four tickets between 30 and 120 min whose agent notice
    was already said fill the old single cap; the young ones
    below 30 min must all still be asked at agent level. The cap is per level; going over it is a
    counted loss (the boot is tainted)."""
    monkeypatch.setattr(watchdog, "MAX_EARLY", 3)
    db = Database(":memory:")
    migrated(db)
    band = {f"CL-{n}": 40 + n for n in range(1, 5)}
    young = {"CL-5": 10, "CL-6": 12}
    planned_world(
        db,
        *((k, to_iso(NOW - timedelta(minutes=m)), "other") for k, m in band.items()),
        *((k, to_iso(NOW - timedelta(minutes=m)), "lead") for k, m in young.items()),
    )
    with write_tx(db, None) as tx:
        for k, m in band.items():
            since = to_iso(NOW - timedelta(minutes=m))
            tx.execute(
                "INSERT INTO planned_notice (ticket_id, since, level, recipient_id, notification_id,"
                " created_at) VALUES (?, ?, 'agent', 'other', 'n', ?)",
                (f"t_{k}", since, since),
            )
    sink: list[Any] = []
    with write_tx(db, None) as tx:
        watchdog.planned_pass(
            tx, now=NOW, cfg=watchdog.WatchdogConfig(mode="nudge"), nudging={"pr_1"}, sink=sink
        )
    watchdog._look_up_early(db, sink)
    base = sink[0]
    assert {k for k, _, _ in base.early_agent} == {"CL-5", "CL-6"}  # every young one is asked
    assert len(base.early_coordinator) == 3  # the cap of the coordinator level
    assert watchdog.ShadowLost("on_planned_scan", "planned_early_overflow") in sink
    assert all(equal for _, equal in answers(pkg, sink))


PLANNED_STAMP = "2026-12-19T08:00:00Z"


# ---- W3e-2c: the lines core renders, handed to the shadow and asked of the built-in ------------------


def render_core_lines(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Core's 17 golden lines, through the real functions, in a fixed order: what a person is told."""
    payload = {
        "ticket": "CL-21",
        "quietMinutes": 47,
        "quietSince": "2026-12-19T10:29:00Z",
        "nudge": 1,
    }
    lone = [w2.member("t1", "CL-21", "2026-12-19T10:29:00Z", 1)]
    many = [
        w2.member("t1", "CL-21", "2026-12-19T11:13:00Z", 1),
        w2.member("t2", "CL-41", "2026-12-19T10:29:00Z", 3),
    ]
    other = [w2.member("t9", "CL-9", "2026-12-19T11:00:00Z", 1)]  # its own ticket resumed
    keyed = nl._Keys("CL-1,CL-2")
    keyed.keys = ("CL-1", "CL-2")
    named = {"members": [{"name": "lane-a", "status": "blocked"}, {"name": "b", "status": "idle"}]}
    row = w2n._row
    to = {"recipient_id": "lead-1"}
    out: list[str | None] = [
        w2._text(monkeypatch, lone, {}, payload, to),
        w2._text(monkeypatch, [], {"t1": "2 of 5"}, {**payload, "nudge": 2}, to),
        w2._text(monkeypatch, many, {"t2": "1 open"}, payload, to),
        w2._text(monkeypatch, other, {}, payload, to),
    ]
    for fake, kind in (
        (dict(payload=named, tickets=keyed), "_attention"),
        (dict(payload={"agent": "lead-z"}, tickets=keyed), "_attention"),
        (dict(tickets=keyed), "_attention"),
        (dict(tickets=keyed), "_unanswered"),
        (dict(tickets=keyed, quiet=("2026-12-19T10:29:00Z", 250)), "_unanswered"),
        (dict(tickets=keyed, quiet=(None, 1)), "_unanswered"),
        (dict(tickets=keyed), "_nudge_alert"),
    ):
        w2n._fake(monkeypatch, **fake)
        out.append(getattr(nl, kind)(None, row(last_error="no_pane"), w2n.NOW))
    out.append(nl._attention(None, row(dedupe_key="x"), w2n.NOW))  # not a stall's episode
    out.append(nl._nudge_alert(None, row(delivery_reason="lane"), w2n.NOW))  # not a stall's
    for code, n in (("planned_stale", 1), ("planned_stale", 7), ("planned_stale_late", 4)):
        out.append(planned_core(monkeypatch, code, [f"agent{i}" for i in range(n)]))
    out.append(planned_core(monkeypatch, "planned_stale", []))  # nothing qualifies
    return out


def test_identity_compose_nudge_the_lines_are_the_same_with_and_without_the_shadow(
    monkeypatch: pytest.MonkeyPatch,
):
    from crewhub_loops.domain import shadow_tap

    plain = render_core_lines(monkeypatch)  # no shadow armed: the lines as they are today
    assert len(plain) == 17
    shadow_tap.arm(lambda raw: None)
    try:
        armed = render_core_lines(monkeypatch)
    finally:
        shadow_tap.disarm()
    assert armed == plain  # byte for byte, all 17 (None included)
    assert all(x is None or type(x) is str for x in armed)  # a plain str, never the subclass


def test_every_line_core_renders_is_handed_to_the_shadow_and_the_built_in_says_the_same(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    from crewhub_loops.domain import shadow_tap

    compose = pkg.hooks["compose_nudge"]
    plain = render_core_lines(monkeypatch)
    raws: list[Any] = []
    shadow_tap.arm(raws.append)
    try:
        held = shadow_tap.hold()  # the stall lines are rendered inside a claim's transaction
        with held:
            render_core_lines(monkeypatch)
            assert held.after_commit is not None
            held.after_commit()  # the commit
    finally:
        shadow_tap.disarm()
    assert len(raws) == 17
    differing = []
    for raw in raws:
        item = shadow_setup.compose_item(raw)
        assert freeze_item(item).core == item.core  # what the shadow's submit would keep
        got = compose(item.facts["input"])
        if got != item.core:
            differing.append((raw.kind, raw.core_text, got))
    assert differing == []
    # what the shadow compared is what was said (the stall lines wait for the commit: any order)
    assert sorted(str(r.core_text) for r in raws) == sorted(str(x) for x in plain)
    # nothing is handed over while no shadow is armed
    shadow_tap.offer(lambda: pytest.fail("built with no shadow"), "compose_nudge", "stall")


@contextmanager
def held_tx(db: Database) -> Iterator[Any]:
    """A write transaction the way the three delivery entry points open one: the hold first."""
    from crewhub_loops.domain import shadow_tap

    held = shadow_tap.hold()
    with held, write_tx(db, None, after_commit=held.after_commit) as tx:
        yield tx


def delivery_world() -> tuple[Database, dict[str, str]]:
    db = Database(":memory:")
    migrated(db)
    planned_world(db, ("CL-1", "2026-12-19T09:00:00.000Z"))
    with write_tx(db, None) as tx:  # CL-1's project has switched the nudge on
        tx.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
            " VALUES ('pr_1', 'watchdog_nudge', 'true', 1, ?, 'lead')",
            (PLANNED_STAMP,),
        )
    return db, {"id": "n1", "recipient_id": "lead", "ticket_id": "t_CL-1", "code": "planned_stale"}


def test_identity_delivery_check_core_answers_the_same_with_and_without_the_shadow():
    from crewhub_loops.domain import deliveries, shadow_tap

    db, row = delivery_world()
    for mode, want in (("nudge", True), ("observe", False), ("off", False), (None, False)):
        cfg = None if mode is None else WatchdogConfig(mode=mode)  # type: ignore[arg-type]

        def answers(cfg: Any = cfg) -> list[bool]:
            with held_tx(db) as tx:
                return [
                    deliveries.nudging_allowed(tx, "t_CL-1", cfg),
                    deliveries.nudging_allowed(tx, "t_CL-1", cfg, "attention"),
                    deliveries._planned_still_due(tx, row, cfg),  # type: ignore[arg-type]
                ]

        plain = answers()
        shadow_tap.arm(lambda raw: None)
        try:
            armed = answers()
        finally:
            shadow_tap.disarm()
        assert armed == plain
        assert plain[0] is want and plain[1] is want


def test_the_mode_check_of_a_queued_nudge_is_asked_of_the_built_in(pkg: SimpleNamespace):
    from crewhub_loops.domain import deliveries, shadow_tap

    check = pkg.hooks["delivery_check"]
    db, row = delivery_world()

    def asked(mode: str | None) -> tuple[list[Any], list[bool]]:
        cfg = None if mode is None else WatchdogConfig(mode=mode)  # type: ignore[arg-type]
        raws: list[Any] = []
        shadow_tap.arm(raws.append)
        try:
            with held_tx(db) as tx:
                said = [
                    deliveries.nudging_allowed(tx, "t_CL-1", cfg),
                    deliveries._planned_still_due(tx, row, cfg),  # type: ignore[arg-type]
                ]
        finally:
            shadow_tap.disarm()
        return raws, said

    for mode, want in (("nudge", True), ("observe", False), ("off", False), (None, False)):
        raws, said = asked(mode)
        assert said[0] is want
        assert len(raws) == (0 if mode is None else 2)
        for raw in raws:
            item = shadow_setup.delivery_item(raw)
            assert freeze_item(item).core == item.core  # what the shadow's submit would keep
            got = shadow_setup.normalise(check(item.facts["facts"]))
            assert got == shadow_setup.normalise(item.core), (mode, raw)
            assert item.project_id == "pr_1" and raw.ticket_key == "CL-1"
    # a project that switched it off is core's own refusal: the built-in is not asked
    with write_tx(db, None) as tx:
        tx.execute("UPDATE project_features SET value = 'false'")
    raws, said = asked("nudge")
    assert said[0] is False and len(raws) == 1  # only the Planned notice's mode check


def test_the_planned_mode_check_asks_about_a_still_named_ticket_in_its_own_project(
    monkeypatch: pytest.MonkeyPatch,
):
    from crewhub_loops.domain import deliveries, shadow_tap, watchdog

    db, row = delivery_world()
    with write_tx(db, None) as tx:  # a second project holds the ticket the summary still names
        tx.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " VALUES ('pr_2', 'q', 'QQ', 'Q', 'lead', ?, ?)",
            (PLANNED_STAMP, PLANNED_STAMP),
        )
        tx.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, assignee_id,"
            " created_by, created_at, updated_at, status_changed_at)"
            " VALUES ('t_QQ-1', 'QQ-1', 'pr_2', 1, 'T', 'task', 'planned', 'lead', 'lead', ?, ?, ?)",
            (PLANNED_STAMP, PLANNED_STAMP, PLANNED_STAMP),
        )
    monkeypatch.setattr(watchdog, "prune_planned_members", lambda tx, n, r: [{"id": "t_QQ-1"}])
    raws: list[Any] = []
    shadow_tap.arm(raws.append)
    try:
        with held_tx(db) as tx:
            assert deliveries._planned_still_due(tx, row, WatchdogConfig(mode="nudge")) is True  # type: ignore[arg-type]
            assert deliveries._planned_still_due(tx, row, WatchdogConfig(mode="observe")) is False  # type: ignore[arg-type]
    finally:
        shadow_tap.disarm()
    asked, refused = raws
    assert (asked.ticket_key, asked.project_id, asked.core_allowed) == ("QQ-1", "pr_2", True)
    # core said no on the mode: the branch value and the shadow's copy are the same one
    assert (refused.ticket_key, refused.project_id, refused.core_allowed) == ("CL-1", "pr_1", False)


def test_the_required_delivery_kinds_are_every_reason_core_revalidates():
    from crewhub_loops.domain import deliveries
    from crewhub_loops.domain import shadow_evidence as ev

    core_reasons = (
        {"stalled"}
        | set(deliveries.WATCHDOG_ALERT_CODES)
        | set(deliveries.PLANNED_CODES)
        | {"uncertain", "unroutable"}  # a nudge's own delivery alerts (`_is_nudge_notification`)
    )
    assert set(ev.REQUIRED_COVERAGE["delivery_check"]) == core_reasons


class Unit:
    """The unit of work of a real dispatcher session in a test: the project's enabled features."""

    def __init__(self, on: dict[str, set[str]]) -> None:
        self.on = on

    def enabled(self, project_id: str) -> set[str]:
        return self.on[project_id]

    def isolated(self) -> Any:
        from contextlib import nullcontext

        return nullcontext()


@pytest.mark.parametrize("registered", [True, False])
def test_off_project_stalls_do_not_taint_the_enabled_projects_evidence(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, registered: bool
):
    from crewhub_loops.domain import watchdog_shadow as ws
    from crewhub_loops.domain.feature_enablement import Graph, ReaderContext
    from crewhub_loops.domain.feature_states import FeatureStateStore
    from crewhub_loops.hooks import Dispatcher, Registration, Registry
    from crewhub_loops.hooks.specs import SPECS
    from test_watchdog_shadow import Clock, reasons, seeded

    # Both projects have a stall and overdue Planned work. Only CL opted in.
    db = seeded()
    try:
        planned_world(db, *((key, PLANNED_STAMP) for key in ("CL-2", "CL-3", "QQ-1", "QQ-2")))
        with write_tx(db, None) as tx:
            tx.execute(
                "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
                " VALUES ('pr_2', 'q', 'QQ', 'Q', 'lead', ?, ?)",
                (PLANNED_STAMP, PLANNED_STAMP),
            )
            tx.execute("UPDATE tickets SET project_id = 'pr_2' WHERE key IN ('QQ-1', 'QQ-2')")
            tx.execute("UPDATE tickets SET status = 'in_progress' WHERE key = 'QQ-1'")
            tx.execute(
                "INSERT INTO ticket_watch (ticket_id, state, detected_at, updated_at)"
                " VALUES ('t_QQ-1', 'stalled', ?, ?)",
                (PLANNED_STAMP, PLANNED_STAMP),
            )
        monkeypatch.setattr(watchdog, "exclusions", lambda *args, **kwargs: {})
        monkeypatch.setattr(
            watchdog, "observe_groups", lambda *args, **kwargs: {"lead": watchdog.Group("lead")}
        )
        monkeypatch.setattr(watchdog, "open_delivery_tickets", lambda tx, ids: set(ids))
        sink: list[Any] = []
        cfg = WatchdogConfig(mode="nudge")
        tick = watchdog.tick(db, None, now=NOW, cfg=cfg, sink=sink)
        assert tick.stalled == 2 and tick.nudged == 0
        items = [freeze_item(i) for i in shadow_setup.items_of(sink, cfg)]

        registry = Registry(SPECS)
        hooks = tuple(f for name, f in pkg.hooks.items() if registered or name != "on_observation")
        registry.publish([Registration("watchdog-nudge", hooks, rank=0)])
        reader = ReaderContext(db, FeatureStateStore(), Graph({}))
        session = Dispatcher(registry).session(reader)
        shadow = ws.Shadow(db, shadow_setup.evaluator(lambda: session), clock=Clock())
        results = shadow._ask(items)
        assert [(r.kind, r.outcome) for r in results] == [
            ("stalled_held", "equal" if registered else "missing"),
            ("planned", "equal"),
            ("group_planned_agent", "equal"),
            ("group_planned_coordinator", "equal"),
        ]
        assert shadow._healthy is registered
        assert reasons(shadow) == (set() if registered else {"worker_failed"})
        observation, planned, *groups = items
        assert observation.project_id == "pr_1"
        assert {c.ticket_key for c in planned.facts["batch"].candidates} == {"CL-2", "CL-3"}
        for group in groups:
            assert [m.ticket_key for m in group.facts["input"].members] == ["CL-2", "CL-3"]
    finally:
        db.close()


def test_every_item_reaches_the_real_dispatcher_with_every_field_it_was_built_with(
    pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """The road the worker takes, whole: `to_item` / `planned_item` / `compose_item` /
    `delivery_item` -> `Shadow.submit` (the snapshot) -> the worker -> the evaluator -> a REAL
    dispatcher -> the shipped built-in. Every field of every item that arrives equals the field it
    was built with (all of `dataclasses.fields(Item)`), and all four hooks give an `equal` answer:
    none is `missing` (a project hook without its project) and none `differ` (an unnormalised reason)."""
    from crewhub_loops.domain import deliveries, shadow_tap, watchdog
    from crewhub_loops.domain import watchdog_shadow as ws
    from crewhub_loops.hooks import Dispatcher, Registration, Registry
    from crewhub_loops.hooks.specs import SPECS
    from test_watchdog_shadow import NOW as OBS_NOW
    from test_watchdog_shadow import seeded

    cfg = WatchdogConfig(mode="nudge")
    built: list[Any] = []
    obs: list[Any] = []  # 2a: a real tick's stalled episode
    watchdog.tick(seeded(), None, now=OBS_NOW, cfg=cfg, first_tick=False, sink=obs)
    built += shadow_setup.items_of(obs, cfg)
    pdb = Database(":memory:")  # 2b: a Planned pass
    migrated(pdb)
    planned_world(pdb, ("CL-1", "2026-12-19T09:00:00.000Z"))
    praws: list[Any] = []
    with write_tx(pdb, None) as tx:
        watchdog.planned_pass(tx, now=NOW, cfg=cfg, nudging={"pr_1"}, sink=praws)
    watchdog._look_up_early(pdb, praws)
    built.append(shadow_setup.planned_item(praws[0]))
    raws: list[Any] = []  # 2c: one rendered line
    shadow_tap.arm(raws.append)
    try:
        render_core_lines(monkeypatch)
    finally:
        shadow_tap.disarm()
    built.append(shadow_setup.compose_item(raws[0]))
    ddb, row = delivery_world()  # 2d: a mode revalidation
    draws: list[Any] = []
    shadow_tap.arm(draws.append)
    try:
        with held_tx(ddb) as tx:
            deliveries.nudging_allowed(tx, "t_CL-1", cfg)
    finally:
        shadow_tap.disarm()
    built.append(shadow_setup.delivery_item(draws[0]))
    assert {i.hook for i in built} == {
        "on_observation",
        "on_planned_scan",
        "compose_nudge",
        "delivery_check",
    }
    assert any(i.project_id for i in built) and any(i.norm for i in built)

    registry = Registry(SPECS)
    registry.publish([Registration("watchdog-nudge", tuple(pkg.hooks.values()), rank=0)])
    session = Dispatcher(registry).session(Unit({"pr_1": {"watchdog-nudge"}}))
    real = shadow_setup.evaluator(lambda: session)
    arrived: list[Any] = []

    def spy(item: Any) -> Any:
        arrived.append(item)
        return real(item)

    db = Database(":memory:")
    migrated(db)
    shadow = ws.Shadow(db, spy)
    shadow.start()
    assert all(shadow.submit([one]) for one in built)
    assert not shadow.stop(2.0).worker_alive
    assert len(arrived) == len(built)
    for sent, got in zip(built, arrived, strict=True):
        for f in dataclasses.fields(ws.Item):  # EVERY field, by value
            assert getattr(got, f.name) == getattr(sent, f.name), (sent.hook, f.name)
    got_outcomes = {tuple(r) for r in db.query("SELECT hook, outcome FROM builtin_shadow")}
    assert got_outcomes == {(i.hook, "equal") for i in built}


def test_with_no_shadow_the_render_sites_prepare_nothing_for_one(monkeypatch: pytest.MonkeyPatch):
    from crewhub_loops.domain import notification_lines as nl
    from crewhub_loops.domain import shadow_tap

    built: list[str] = []
    real_compose = nl._compose_of  # noqa: SLF001

    def compose(*a: Any, **k: Any) -> Any:
        built.append("compose")
        return real_compose(*a, **k)

    monkeypatch.setattr(nl, "_compose_of", compose)
    notes: list[Any] = []  # the capture dict each line function was handed
    for name in ("_attention_text", "_unanswered_text", "_nudge_alert_text", "_planned_text"):
        real = getattr(nl, name)

        def spy(*a: Any, _real: Any = real, **k: Any) -> Any:
            notes.append(a[-1])
            return _real(*a, **k)

        monkeypatch.setattr(nl, name, spy)
    off = render_core_lines(monkeypatch)
    assert built == []  # no tap: no record is built for a line
    assert notes and all(n is None for n in notes)  # and nothing is captured on the way
    notes.clear()
    shadow_tap.arm(lambda raw: None)
    try:
        on = render_core_lines(monkeypatch)
    finally:
        shadow_tap.disarm()
    assert notes and all(isinstance(n, dict) for n in notes)
    assert built and on == off  # the spy does see a shadow's preparation, and the lines agree
    monkeypatch.undo()  # the render helper's fakes off: the real `_tickets`
    # the key list: a plain string for core, the key-carrying subclass only when asked for
    reader = SimpleNamespace(query=lambda sql, args=(): [{"key": "CL-1"}, {"key": "CL-2"}])
    row = {"id": "n", "delivery_id": "d", "ticket_key": "CL-1"}
    assert type(nl._tickets(reader, row, "stalled")) is str  # type: ignore[arg-type]  # noqa: SLF001
    tracked = nl._tickets(reader, row, "stalled", track=True)  # type: ignore[arg-type]  # noqa: SLF001
    assert isinstance(tracked, nl._Keys) and tracked.keys == ("CL-1", "CL-2")  # noqa: SLF001


def test_a_long_parked_run_exhausts_the_comparison_budget_without_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(watchdog, "MAX_EARLY", 1)
    monkeypatch.setattr(watchdog, "_MAX_EARLY_PAGES", 2)
    db = Database(":memory:")
    try:
        migrated(db)
        since = to_iso(NOW - timedelta(minutes=10))
        planned_world(db, *((f"CL-{i}", since) for i in range(1, 6)))
        sink: list[Any] = []
        with write_tx(db) as tx:
            tx.execute(
                "UPDATE tickets SET parked_until = ?, parked_by = 'other',"
                " parked_reason = 'waiting', parked_at = ? WHERE key != 'CL-5'",
                (to_iso(NOW + timedelta(minutes=5)), since),
            )
            assert watchdog.planned_pass(
                tx, now=NOW, cfg=WatchdogConfig(mode="nudge"), nudging={"pr_1"}, sink=sink
            ) == (0, 0)
        watchdog._look_up_early(db, sink)
        assert sink == [watchdog.ShadowLost("on_planned_scan", "planned_early_overflow")]
    finally:
        db.close()
