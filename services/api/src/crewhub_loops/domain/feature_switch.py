"""CL-851 (6d): the one write of a project's switch. A feature ID in, the existing service of its
system called as that system's own route calls it, so every check (a human admin, an active
project, the revision, the milestones guard), the audit row and the event stay the service's.

One adapter per system, so a later step that moves a feature to another system (a built-in becomes
a plugin) changes one entry here and not the route. The module holds no rule of its own."""

from collections.abc import Callable, Container
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import automations, scheduled_tasks
from crewhub_loops.domain import features as feature_service
from crewhub_loops.domain import plugins as plugin_service
from crewhub_loops.domain.feature_inventory import writer_for

# The old route of a system asks for a human admin BEFORE it reads the body (the feature,
# automations and scheduled-tasks routes); the plugin route asks only for a person at the door, and
# its service checks the admin inside the write. The new route keeps each one exactly.
ADMIN_AT_THE_DOOR = frozenset({"features", "automations", "scheduledTasks"})


def system_of(feature_id: str, installed: Container[str]) -> str | None:
    found = writer_for(feature_id, installed)
    return None if found is None else found[0]


def _features(app: AppState, slug: str, key: str, enabled: bool, revision: int, **w: Any) -> None:
    feature_service.switch_feature(
        app.db, app.bus, slug, key, enabled, revision=revision, principal=w["principal"]
    )


def _plugins(app: AppState, slug: str, key: str, enabled: bool, revision: int, **w: Any) -> None:
    plugin_service.set_enabled(
        app,
        slug,
        key,
        enabled,
        revision=revision,
        principal=w["principal"],
        switch=True,
        listens=w["listens"],
    )


def _settings_of(put: Callable[..., Any]) -> Callable[..., None]:
    def adapter(app: AppState, slug: str, key: str, enabled: bool, revision: int, **w: Any) -> None:
        put(
            app.db,
            app.bus,
            principal=w["principal"],
            slug=slug,
            enabled=enabled,
            version=revision,
            switch=True,
        )

    return adapter


ADAPTERS: dict[str, Callable[..., None]] = {
    "features": _features,
    "plugins": _plugins,
    "automations": _settings_of(automations.put_settings),
    "scheduledTasks": _settings_of(scheduled_tasks.put_settings),
}


def switch(
    app: AppState,
    *,
    slug: str,
    feature_id: str,
    enabled: bool,
    revision: int,
    principal: Principal,
    installed: Container[str],
    listens: bool = False,
) -> None:
    """Switch one feature of a project: compare-and-swap on `revision` in the owning service.
    An ID that is no switch of a project is a 404; a service's own refusal (403, 404, 409) stays."""
    found = writer_for(feature_id, installed)
    if found is None:
        raise ApiError("not_found", "No such feature")
    system, key = found
    ADAPTERS[system](app, slug, key, enabled, revision, principal=principal, listens=listens)
