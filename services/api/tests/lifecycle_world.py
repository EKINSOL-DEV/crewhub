"""CL-862: what the tests of the built-in lifecycle packages share: the real package behind a real dispatcher, a
start in which one package fails or is missing. In memory."""

import importlib.util
import sys
from collections.abc import Callable, Collection
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import feature_catalogue, lifecycle
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.plugins import bundled, hook_load, lifecycle_setup, loader
from test_decision_owner import OWNERS, Unit, marked, module_calling, prepare_with
from test_hooks_loading import bare

HOOKS = {owner: hook for hook, owner in OWNERS.items() if owner in bundled.LIFECYCLES}


DISPATCHERS: dict[str, Dispatcher] = {}


def dispatcher_of(feature: str) -> Dispatcher:
    """The package that ships, through the loader's own steps; read once per test process."""
    if feature in DISPATCHERS:
        return DISPATCHERS[feature]
    folder = bundled.program_plugins_dir() / feature
    manifest = loader.read_manifest(folder)
    assert bundled.is_bundled(folder, manifest)

    def load(manifest: Any, folder: Path) -> Any:
        name = f"_checked_{manifest.id}"
        source = loader._SourceOnly(name, str(folder / "plugin.py"))
        entry = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, source))  # type: ignore[arg-type]
        source.exec_module(entry)
        return entry

    prepared = hook_load.prepare(
        manifests=[manifest],
        sdk2=[(folder, manifest)],
        make_context=bare,
        load_module=load,
        isolated={feature},
        decisions_open=True,
    )
    made = DISPATCHERS[feature] = Dispatcher(prepared.registry)
    made.enablement_graph = prepared.graph
    return made


def asker(feature: str) -> Callable[[object], object]:
    """Ask the package that ships, without a database."""

    def ask(facts: object) -> object:
        with dispatcher_of(feature).session(Unit({"p": {feature}})) as session:
            answer = session.run_targeted(HOOKS[feature], feature, project_id="p", facts=facts)
        assert answer.status == "ok"
        return answer.value

    return ask


def decide_with(db: Database, feature: str, mode: str = "plugin", ask: Any = None) -> Any:
    """This server lets the package judge (or `ask`, a made-up answer). Returns the judge."""
    if ask is not None:
        judge = lifecycle.Decider(  # type: ignore[arg-type]
            feature, lambda *question: lambda: ask(*question), decides=mode == "plugin"
        )
        lifecycle.use(db, {feature: judge})  # type: ignore[dict-item]
        return judge
    modes = {feature: mode}
    lifecycle_setup.install(db, dispatcher_of(feature), FeatureStateStore(), modes, ())  # type: ignore[arg-type]
    return lifecycle._deciders[db][feature]  # type: ignore[index]


def compared(judge: Any) -> tuple[int, int, int]:
    """Asked, different and fallen away, once every question that waits beside the writes is asked."""
    assert judge.beside.settle(5)
    return judge.beside.asked, judge.beside.differed, judge.beside.lost


def failed(feature: str) -> dict[str, object]:
    """The services of a server on which this one package failed in its own `register`."""

    def register(ctx: Any) -> None:
        ctx.hooks.register(marked(HOOKS[feature]))
        raise RuntimeError("unpublished")

    prepared = prepare_with(feature, {feature}, module=module_calling(register))
    assert prepared.unavailable == {feature: "register_failed"}
    assert HOOKS[feature] not in prepared.registry.table.impls
    states = bundled.builtin_states({feature}, {}, prepared.unavailable)
    return {
        "plugins": loader.PluginRegistry(builtins=states, deciding_lifecycles=frozenset({feature}))
    }


def check_failure_is_local(feature: str) -> None:
    services = failed(feature)
    for other in bundled.LIFECYCLES - {feature}:
        lifecycle.require_new(services, other)  # type: ignore[arg-type]
    lifecycle.require_new({"plugins": loader.PluginRegistry()}, feature)  # type: ignore[arg-type]
    with pytest.raises(ApiError) as refused:
        lifecycle.require_new(services, feature)  # type: ignore[arg-type]
    assert (refused.value.status, refused.value.detail) == (503, {"feature": feature})
    assert "History" in refused.value.message and "unpublished" not in refused.value.message


def start_without(
    feature: str, db: Database, monkeypatch: pytest.MonkeyPatch
) -> tuple[loader.PluginRegistry, list[Any]]:
    """The real start on the program's own folder from which one lifecycle package is gone, on a server where the
    three decide already."""
    hand_over_row(db)
    packages = (bundled.LIFECYCLES - {feature}) | {"release-report"}
    monkeypatch.setattr(loader, "_load_module", lambda *_: module_calling(lambda ctx: None))
    registry = start(packages, "plugin", db, monkeypatch)
    assert registry.missing_lifecycles == {feature}
    assert {row.id for row in registry.builtins} == packages
    assert lifecycle.unavailable({"plugins": registry}, feature)  # type: ignore[arg-type]
    return registry, feature_catalogue.project_catalogue(db, registry, "pr_1")


def hand_over_row(db: Database) -> None:
    """An earlier start handed the three over."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, '2026-12-01T00:00:00.000Z', '')",
            (lifecycle_setup.SINCE,),
        )


def start(
    packages: Collection[str],
    decider: str,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    own_folder: Path | None = None,
) -> loader.PluginRegistry:
    """The real start on the program's own folder, with only these packages in it, or on `own_folder` as it is."""
    state = started(packages, db, monkeypatch, own_folder, lifecycle_decider=decider)
    return state.services["plugins"]  # type: ignore[no-any-return]


def started(
    packages: Collection[str],
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    own_folder: Path | None = None,
    **switches: str,
) -> AppState:
    """The same start, with these switches: what the server holds afterwards."""
    shipped = bundled.program_plugins_dir()
    assert not bundled.missing_lifecycles(shipped / "override", set())  # an operator's own folder
    iterdir = Path.iterdir
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda p: iter(p / name for name in packages) if p == shipped else iterdir(p),
    )
    monkeypatch.setattr(sys, "meta_path", sys.meta_path.copy())
    monkeypatch.setattr(loader, "_FINDER", loader._PackageSourceOnly())
    store = SimpleNamespace(reader_for=lambda *_: lambda _: pytest.fail("a secret was read"))
    monkeypatch.setattr(loader, "SecretStore", lambda *_: store)
    off = {"automations_plugin": "off", "builtin_nudges_decide": "off"}
    off |= {"builtin_report_decides": "off", "lifecycle_decider": "core"}
    off |= {f"{f}_decider": "core" for f in bundled.LIFECYCLES}
    settings = SimpleNamespace(
        plugins_dir=own_folder or shipped, plugin_secrets_key_file=None, **(off | switches)
    )
    state = AppState(settings, db, Bus())  # type: ignore[arg-type]
    loader.setup_plugins(FastAPI(docs_url=None, redoc_url=None, openapi_url=None), state)
    return state


def watch_answers(state: AppState, feature: str, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What the package of this started server answers from now on."""
    judge = lifecycle._deciders[state.db][feature]  # type: ignore[index]
    ask, seen = judge._ask, []

    def asked(reader: Any, project_id: str, facts: Any) -> Any:
        question = ask(reader, project_id, facts)  # type: ignore[misc]

        def answered() -> object:
            seen.append(answer := question())
            return answer

        return answered

    assert judge.decides and ask is not None
    monkeypatch.setattr(judge, "_ask", asked)
    return seen


def package_gone(state: AppState, feature: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same server as after a start without this package (that start: `start_without`)."""
    monkeypatch.setattr(state.services["plugins"], "missing_lifecycles", frozenset({feature}))
    judge = lifecycle.Decider(feature, None, decides=True)  # type: ignore[arg-type]
    monkeypatch.setitem(lifecycle._deciders[state.db], feature, judge)  # type: ignore[arg-type]
