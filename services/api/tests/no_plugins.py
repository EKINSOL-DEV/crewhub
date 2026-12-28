"""CL-635 (C): a test app loads NO plugins unless its module uses one. Every app that `create_app` builds loads, imports and migrates the repository's plugins (about 9 ms each,
2.8 s over the ~300 apps of the non-door modules). A module that does not use a plugin points `CHL_PLUGINS_DIR` at a folder that does not exist: `discover_plugins` answers "none",
the clean "not set up here" (CL-639). It is set for the whole test, BEFORE any fixture (a module-scoped app included), by `conftest.py`'s `pytest_runtest_setup`, and put back at the
teardown; a test that passes `plugins_dir=` to `Settings` itself, or sets `CHL_PLUGINS_DIR`, overrides it. NOTHING is shared between apps (no cache of loaded plugin modules): each
app still builds its own state, only without a plugin; so one test cannot see another's.

A module on `NEEDS_PLUGINS` keeps the real plugins (it asserts on what a plugin adds, or walks every route of the app: a plugin's too). The door modules (`test_real_door_*`) are not touched here."""

import os
import tempfile
from pathlib import Path

# A module that WALKS the routes (or the schema) of an app it builds asserts on every route, a plugin's too: without plugins the plugin routes silently drop out of its walk and it
# checks less. So each such module keeps the real plugins. `test_no_plugins.py` fails when a module that reads like a walk (`WALK`) is on neither list.
NEEDS_PLUGINS: frozenset[str] = frozenset(
    {
        "test_release_report_candidate",  # check the SDK package and the router left after registration is refused
        "test_every_get_route",  # every GET route of the app
        "test_permission_parity_roles_on",  # the same rows as the next one, with the project roles on
        "test_permission_parity_roles_on_others",  # as the one before
        "test_permission_parity",  # CL-850: the statuses are proved against every route of the built app, a plugin's too
        "test_remotes_removed",  # CL-737: every mounted route of the app, a plugin's too: none is a remote one
        "test_panel_prefs",  # the git plugin's panel
        "test_cli_logins",  # `_closed_pairs`: every mounted route answers 403 `pairing_not_allowed` to a terminal login
        "test_dependant_cache",  # the dependency tree of every route of the app
        "test_service_profile_routes",  # `iter_api_routes(app)`: the desktop-style routes of a service install, by route
        "test_probe_reads",  # `assert_plain_inclusions(app)` on today's app, plugin routers included
        "test_route_kinds",  # CL-615: today's app in its three settings through the lifespan, its 3 plugins loaded, every router's route lists frozen
        "test_write_boundary",  # CL-315: every way to name a target is a mounted GET route of the app
    }
)
# Modules that read like a walk but do not walk an app that loads plugins (why each is exempt):
WALK_EXEMPT: dict[str, str] = {
    "test_git_search_flow": "walks the routes of its own `Sdk2Context` router, not an app's",
    "test_hooks_loading": "its one walk is of an app it builds itself with `plugins_dir=` the real plugins (CL-858 S4): this switch's default never touches it",
    "test_watchdog_nudge_package": "its start tests build their own state with `plugins_dir=` the program folder or a missing one, and read the ROUTES of the built-in's own context only (CL-859 W3d): this switch's default never touches it",
    "test_bundled_builtins": "its one walk is of an app it builds itself with `plugins_dir=` a temporary program folder (CL-859 R1a): this switch's default never touches it",
    "test_intake_api": "walks the router of Intake itself, not an app's",
    "test_intake_asks": "walks the router of Intake itself, not an app's",
    "test_intake_desk": "walks the router of Intake itself, not an app's",
    "test_intake_host_endpoints": "walks the router of Intake itself, not an app's",
    "test_intake_host_workflow": "walks the router of Intake itself, not an app's",
    "test_intake_navigation": "walks the router of Intake itself, not an app's",
    "test_intake_owner_notices": "walks the router of Intake itself, not an app's",
    "test_lane_routes_origin": "walks one module's own `router`, not an app's",
    "test_route_pattern_overlap": "extends one module's own `router.routes` for a start that must be refused (CL-606); walks no app's routes",
}
# What reads like a walk of routes or the schema (a text scan: a walk made through a helper in ANOTHER file is not seen; every module below is a place where the walk is written out).
WALK = r"iter_api_routes|\.routes\b|\.openapi\(|openapi\.json|get_openapi|assert_routes_guarded|assert_plain_inclusions"
NO_PLUGINS_DIR = str(
    Path(tempfile.gettempdir()) / f"chl-test-no-plugins-{os.getpid()}"
)  # never created
_saved: list[str | None] = []


def wanted(module: str | None) -> bool:
    return (
        module is not None
        and not module.startswith("test_real_door")
        and module not in NEEDS_PLUGINS
    )


def arm(module: str | None) -> None:
    _saved.clear()
    if wanted(module) and "CHL_PLUGINS_DIR" not in os.environ:
        _saved.append(None)
        os.environ["CHL_PLUGINS_DIR"] = NO_PLUGINS_DIR


def disarm() -> None:
    if _saved:
        os.environ.pop("CHL_PLUGINS_DIR", None)
    _saved.clear()
