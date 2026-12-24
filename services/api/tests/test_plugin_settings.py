"""CL-936: an admin prepares a change of a plugin's settings, and it counts only once it is
published."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import plugin_settings
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from sdk2_context import opened_sdk2_context
from test_plugin_permissions import ADMIN, MEMBER, OWNER
from test_plugin_permissions import app as app

FIELDS: list[dict[str, Any]] = [
    {"name": "greeting", "title": "Greeting", "type": "text", "default": "Hello", "maxLength": 40},
    {"name": "days", "title": "Days", "type": "number", "default": 7, "min": 1, "max": 30},
    {"name": "loud", "title": "Loud", "type": "switch", "default": False},
    {
        "name": "tone",
        "title": "Tone",
        "type": "choice",
        "default": "warm",
        "choices": ["warm", "dry"],
    },
]
DEFAULTS = {"greeting": "Hello", "days": 7, "loud": False, "tone": "warm"}


def manifest(fields: list[dict[str, Any]] = FIELDS, version: str = "1.0.0") -> PluginManifest:
    return PluginManifest.model_validate(
        {
            "id": "demo",
            "title": "Demo",
            "sdk": 2,
            "version": version,
            "requires": {"hooks": ">=2.0.0"},
            "settings": [{"id": "texts", "title": "Texts", "fields": fields}],
        }
    )


def install(app: AppState, plugin: PluginManifest | None = None) -> Sdk2Context:
    plugin = plugin or manifest()
    ctx = opened_sdk2_context(plugin, app.db, app.bus)
    app.services["plugins"] = PluginRegistry({"demo": Installed(plugin, Path(), context=ctx)})
    return ctx


def save(app: AppState, draft_rev: int, revision: int, who: Any = ADMIN, **values: Any) -> Any:
    return plugin_settings.save_draft(
        app, who, "demo", "texts", values, draft_rev=draft_rev, revision=revision
    )


def publish(app: AppState, draft_rev: int, revision: int, who: Any = ADMIN) -> Any:
    return plugin_settings.publish(
        app, who, "demo", "texts", "why", draft_rev=draft_rev, revision=revision
    )


def back(app: AppState, to: int, draft_rev: int, revision: int, who: Any = ADMIN) -> Any:
    return plugin_settings.go_back(
        app, who, "demo", "texts", to, "back", draft_rev=draft_rev, revision=revision
    )


def test_a_change_counts_only_after_publishing(app: AppState) -> None:
    ctx = install(app)
    assert ctx.settings("texts") == DEFAULTS
    seen = save(app, 0, 0, greeting="Good day", days=3)
    assert seen.draft.values == DEFAULTS | {"greeting": "Good day", "days": 3}
    assert (seen.draft_rev, seen.revision, seen.values) == (1, 0, DEFAULTS)
    assert ctx.settings("texts") == DEFAULTS  # nothing counts yet
    seen = publish(app, 1, 0)
    assert (seen.draft, seen.draft_rev, seen.revision) == (None, 2, 1)
    assert ctx.settings("texts") == DEFAULTS | {"greeting": "Good day", "days": 3}
    with pytest.raises(ApiError, match="no draft to publish"):
        publish(app, 2, 1)
    rows = app.db.query("SELECT action, target_id, actor_id FROM audit_entries")
    assert [tuple(r) for r in rows] == [("plugins.settings.publish", "demo", ADMIN.id)]


def test_a_thrown_away_draft_never_counted_and_its_page_is_old(app: AppState) -> None:
    ctx = install(app)
    save(app, 0, 0, loud=True)
    seen = plugin_settings.discard(app, ADMIN, "demo", "texts", draft_rev=1, revision=0)
    assert (seen.draft, seen.draft_rev) == (None, 2)
    save(app, 2, 0, tone="dry")
    with pytest.raises(ApiError, match="since you opened them") as old:
        publish(app, 1, 0)  # the page that still shows the first draft
    assert old.value.code == "version_conflict"
    assert ctx.settings("texts") == DEFAULTS


def test_two_pages_do_not_overwrite_each_other(app: AppState) -> None:
    install(app)
    save(app, 0, 0, days=2)
    for stale in ((0, 0), (1, 1), (2, 0)):
        with pytest.raises(ApiError, match="since you opened them"):
            save(app, *stale, who=OWNER, days=9)
        with pytest.raises(ApiError, match="since you opened them"):
            publish(app, *stale, who=OWNER)
    assert plugin_settings.sections(app, ADMIN, "demo")[0].draft.values["days"] == 2  # type: ignore[union-attr]


def test_going_back_is_a_new_version_and_history_never_changes(app: AppState) -> None:
    ctx = install(app)
    save(app, 0, 0, days=1)
    publish(app, 1, 0)
    save(app, 2, 1, days=2)
    publish(app, 3, 1)
    save(app, 4, 2, days=30)
    seen = back(app, 1, 5, 2)
    assert ctx.settings("texts")["days"] == 1
    assert [(h.revision, h.values["days"], h.back_to) for h in seen.history] == [
        (3, 1, 1),
        (2, 2, None),
        (1, 1, None),
    ]
    assert seen.draft.values["days"] == 30  # it stays, on what it was made on
    assert seen.draft.based_on == 2
    for to in (3, 9):
        with pytest.raises(ApiError, match="no such earlier version"):
            back(app, to, 5, 3)
    copy = "INSERT OR REPLACE INTO {0} SELECT * FROM {0}"
    for sql, word in (
        ("UPDATE plugin_setting_revisions SET reason = 'x'", "fixed"),
        ("DELETE FROM plugin_setting_revisions", "fixed"),
        (copy.format("plugin_setting_revisions"), "not_next"),
        (copy.format("plugin_setting_drafts"), "draft_exists"),
        ("DELETE FROM plugin_setting_drafts", "draft_stays"),
        ("UPDATE plugin_setting_drafts SET draft_rev = 1", "not_next"),
    ):
        with pytest.raises(sqlite3.IntegrityError, match=word), app.db.write() as conn:
            conn.execute(sql)


def test_only_an_admin_who_is_signed_in_here(app: AppState) -> None:
    install(app)
    save(app, 0, 0, days=2)
    for who in (
        MEMBER,
        replace(ADMIN, via="key"),
        replace(ADMIN, kind="agent", via="key", key_scope="admin"),
        replace(ADMIN, restricted=True),
        replace(ADMIN, bound_user="ada"),
    ):
        for call in (
            lambda: plugin_settings.sections(app, who, "demo"),  # noqa: B023
            lambda: save(app, 1, 0, who=who, days=9),  # noqa: B023
            lambda: publish(app, 1, 0, who=who),  # noqa: B023
            lambda: back(app, 1, 1, 0, who=who),  # noqa: B023
            lambda: plugin_settings.discard(app, who, "demo", "texts", draft_rev=1, revision=0),  # noqa: B023
        ):
            with pytest.raises(ApiError) as refused:
                call()
            assert refused.value.code == "forbidden"
    assert plugin_settings.sections(app, ADMIN, "demo")[0].draft_rev == 1


@pytest.mark.parametrize(
    ("values", "said"),
    [
        ({"nope": 1}, "no such setting"),
        ({"greeting": "x" * 41}, "Greeting has at most 40 characters"),
        ({"greeting": 1}, "Greeting is text"),
        ({"greeting": "crewhub_" + "a1" * 16}, "settings hold no secrets"),
        ({"days": 31}, "Days is between 1 and 30"),
        ({"days": True}, "Days is a whole number"),
        ({"loud": 1}, "Loud is on or off"),
        ({"tone": "angry"}, "Tone is one of its choices"),
    ],
)
def test_a_value_that_does_not_fit_is_not_saved(
    app: AppState, values: dict[str, Any], said: str
) -> None:
    install(app)
    with pytest.raises(ApiError, match=said):
        save(app, 0, 0, **values)
    assert plugin_settings.sections(app, ADMIN, "demo")[0].draft_rev == 0


def test_a_new_version_of_the_plugin_reads_only_what_still_fits(app: AppState) -> None:
    install(app)
    save(app, 0, 0, days=20, tone="dry")
    publish(app, 1, 0)
    smaller = [{**FIELDS[1], "max": 10}, FIELDS[3], {**FIELDS[2], "name": "quiet"}]
    ctx = install(app, manifest(smaller, "2.0.0"))
    assert ctx.settings("texts") == {"days": 7, "tone": "dry", "quiet": False}


def test_a_page_from_before_an_update_publishes_nothing_its_admin_did_not_see(
    app: AppState,
) -> None:
    install(app)
    save(app, 0, 0, days=20)
    publish(app, 1, 0)
    save(app, 2, 1, days=9)
    publish(app, 3, 1)
    save(app, 4, 2, days=20)
    ctx = install(app, manifest([{**FIELDS[1], "max": 10}], "2.0.0"))
    for old in (lambda: publish(app, 5, 2), lambda: back(app, 1, 5, 2)):
        with pytest.raises(ApiError, match="Days is between 1 and 10. Save a new draft"):
            old()
    assert ctx.settings("texts") == {"days": 9}
    save(app, 5, 2, days=8)
    publish(app, 6, 2)
    assert ctx.settings("texts") == {"days": 8}


def test_too_much_text_and_a_key_in_the_reason_are_refused_with_a_sentence(app: AppState) -> None:
    many = [
        {"name": f"t{n}", "title": "T", "type": "text", "default": "", "maxLength": 2000}
        for n in range(20)
    ]
    install(app, manifest(many))
    with pytest.raises(ApiError, match="too long together"):
        save(app, 0, 0, **{f"t{n}": '"' * 2000 for n in range(20)})
    save(app, 0, 0, t1="x")
    with pytest.raises(ApiError, match="without a key"):
        plugin_settings.publish(
            app,
            ADMIN,
            "demo",
            "texts",
            "for crewhub_" + "a1" * 16,
            draft_rev=1,
            revision=0,
        )
    assert plugin_settings.sections(app, ADMIN, "demo")[0].revision == 0


def test_the_plugin_reads_its_own_section_and_no_draft(app: AppState) -> None:
    ctx = install(app)
    save(app, 0, 0, greeting="Not yet")
    with pytest.raises(ApiError, match="no such settings"):
        ctx.settings("other")
    with pytest.raises(PluginError):
        ctx.read.query("SELECT body_json FROM plugin_setting_drafts")


@pytest.mark.parametrize(
    "field",
    [
        {**FIELDS[1], "default": 31},
        {**FIELDS[3], "choices": []},
        {**FIELDS[0], "choices": ["a"]},
        {**FIELDS[2], "default": "yes"},
        FIELDS[0],  # twice
    ],
)
def test_a_declaration_that_does_not_fit_is_refused(field: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="does not fit|names its choices|declared once"):
        manifest([FIELDS[0], field] if field is FIELDS[0] else [field])
