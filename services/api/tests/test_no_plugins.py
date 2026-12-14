"""CL-635 (C): a module that walks the routes of an app must keep the real plugins (tests/no_plugins.py), or its walk silently covers less. A text scan of the test modules: one that reads
like a walk and is on neither list fails here, naming itself. (A walk made through a helper in another file is not seen; the walks below are all written out in their module.)"""

import re
from pathlib import Path

import no_plugins

HERE = Path(__file__).parent


def test_every_module_that_walks_the_routes_of_an_app_is_on_a_list() -> None:
    walk = re.compile(no_plugins.WALK)
    walkers = {
        path.stem
        for path in HERE.glob("test_*.py")
        if not path.stem.startswith("test_real_door")
        and path.stem != "test_no_plugins"
        and walk.search(path.read_text())
    }
    listed = no_plugins.NEEDS_PLUGINS | set(no_plugins.WALK_EXEMPT)
    assert walkers - listed == set(), (
        f"walks routes, so it must be in NEEDS_PLUGINS (or WALK_EXEMPT, with a reason): {sorted(walkers - listed)}"
    )
    assert listed - walkers - {"test_panel_prefs"} == set(), (
        "on a list but no longer a walk (a stale entry)"
    )
    assert not no_plugins.NEEDS_PLUGINS & set(no_plugins.WALK_EXEMPT)
