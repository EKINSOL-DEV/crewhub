"""CL-936: the settings a plugin declares in `plugin.json`: an admin prepares a draft, and it counts
only once it is published.

- Two tables: `plugin_setting_drafts` (one row per section, changed in place, its `draft_rev` only
  goes up) and `plugin_setting_revisions` (what was published; never changed and never removed, by
  trigger). Going back to an earlier version publishes its values again as a NEW revision.
- Every operation, reading a draft too, needs an admin who is signed in here: never a key, never an
  agent. Save, discard, publish and going back name the `draft_rev` and the revision their page
  showed; anything newer refuses them.
- The fields come from the reviewed manifest, never from the caller. The plugin reads through
  `ctx.settings`, and gets only what is published, or the declared defaults.
- The settings are for the whole installation. They hold no secret: a value that looks like a key
  is refused."""

import json
from typing import TYPE_CHECKING, Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.plugins import (
    PluginSettingDraftOut,
    PluginSettingRevisionOut,
    PluginSettingSectionOut,
    SettingField,
    SettingsSection,
    SettingValue,
)
from crewhub_loops.domain import audit, plugin_permissions
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.agent_validation import key_like
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.textsafe import BAD_CHARS
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.plugins.reviewed import ReviewedManifest

EVERYWHERE = "*"  # the whole installation
BODY_MAX = 65_536  # as the tables hold it
HISTORY = 20  # how many published versions a page gets
_KEY = "plugin_id = ? AND section = ? AND project_id = ?"
Values = dict[str, SettingValue]


def problem(field: SettingField, value: object) -> str | None:
    if (why := field.problem(value)) is not None or not isinstance(value, str):
        return why
    if BAD_CHARS.search(value):
        return "holds a character that cannot be saved"
    return "looks like a key: settings hold no secrets" if key_like(value) else None


def _checked(section: SettingsSection, given: Values) -> Values:
    fields = {f.name: f for f in section.fields}
    if unknown := sorted(given.keys() - fields.keys()):
        raise ApiError("validation_error", "The plugin has no such setting", {"field": unknown[0]})
    values = _defaults(section) | given
    for name, value in values.items():
        if why := problem(fields[name], value):
            raise ApiError("validation_error", f"{fields[name].title} {why}", {"field": name})
    if len(dumps(values)) > BODY_MAX:
        raise ApiError("validation_error", "These settings are too long together")
    return values


def _still_fits(section: SettingsSection, body_json: str) -> Values:
    """Stored values on their way to being published. The plugin may have changed since they were
    saved: a value that no longer fits is refused by name. Its default would be published without
    anybody having seen it."""
    stored: Values = json.loads(body_json)
    for field in section.fields:
        if field.name in stored and (why := problem(field, stored[field.name])):
            raise ApiError(
                "conflict",
                f"The plugin has changed: {field.title} {why}. Save a new draft first.",
                {"field": field.name},
            )
    return _checked(section, _fitting(section, stored))


def _defaults(section: SettingsSection) -> Values:
    return {f.name: f.default for f in section.fields}


def _fitting(section: SettingsSection, stored: Values) -> Values:
    """Stored values as THIS version of the plugin declares its fields: one that no longer fits
    reads as its default."""
    return {
        f.name: stored[f.name]
        if f.name in stored and problem(f, stored[f.name]) is None
        else f.default
        for f in section.fields
    }


def _published(reader: Reader, plugin_id: str, section: str) -> Any:
    return reader.query_one(
        f"SELECT * FROM plugin_setting_revisions WHERE {_KEY} ORDER BY revision DESC LIMIT 1",  # noqa: S608
        (plugin_id, section, EVERYWHERE),
    )


def read(reader: Reader, reviewed: "ReviewedManifest", section_id: str) -> Values:
    """What the plugin gets: the newest published values, else the defaults. Never a draft."""
    section = _section(reviewed, section_id)
    row = _published(reader, reviewed.id, section.id)
    return _defaults(section) if row is None else _fitting(section, json.loads(row["body_json"]))


def _section(reviewed: "ReviewedManifest", section_id: str) -> SettingsSection:
    found = next((s for s in reviewed.settings if s.id == section_id), None)
    if found is None:
        raise ApiError("not_found", "The plugin has no such settings")
    return found


def _reviewed(app: AppState, plugin_id: str) -> "ReviewedManifest":
    reviewed = plugin_permissions._installed(app, plugin_id).current_review()
    if reviewed is None or not reviewed.settings:
        raise ApiError("not_found", "The plugin has no settings")
    return reviewed


def _admin(reader: Reader, principal: Principal) -> None:
    plugin_permissions.require_session(reader, principal)
    require_human_admin(reader, principal.id)


def _look(reader: Reader, plugin_id: str, section: SettingsSection) -> PluginSettingSectionOut:
    draft = reader.query_one(
        f"SELECT * FROM plugin_setting_drafts WHERE {_KEY}",  # noqa: S608
        (plugin_id, section.id, EVERYWHERE),
    )
    rows = reader.query(
        f"SELECT * FROM plugin_setting_revisions WHERE {_KEY} ORDER BY revision DESC LIMIT ?",  # noqa: S608
        (plugin_id, section.id, EVERYWHERE, HISTORY),
    )
    history = [
        PluginSettingRevisionOut(
            revision=r["revision"],
            values=json.loads(r["body_json"]),
            plugin_version=r["plugin_version"],
            back_to=r["back_to"],
            reason=r["reason"],
            published_by=r["published_by"],
            published_at=r["published_at"],
        )
        for r in rows
    ]
    return PluginSettingSectionOut(
        id=section.id,
        title=section.title,
        fields=list(section.fields),
        revision=history[0].revision if history else 0,
        values=_fitting(section, history[0].values) if history else _defaults(section),
        draft_rev=0 if draft is None else draft["draft_rev"],
        draft=None
        if draft is None or draft["body_json"] is None
        else PluginSettingDraftOut(
            values=_fitting(section, json.loads(draft["body_json"])),
            based_on=draft["based_on"],
            saved_by=draft["saved_by"],
            saved_at=draft["saved_at"],
        ),
        history=history,
    )


def sections(app: AppState, principal: Principal, plugin_id: str) -> list[PluginSettingSectionOut]:
    with app.db.reading() as reader:
        _admin(reader, principal)
        reviewed = _reviewed(app, plugin_id)
        return [_look(reader, reviewed.id, s) for s in reviewed.settings]


class _Change:
    """One write of one section: who may, and whether the page saw the newest state."""

    def __init__(
        self,
        app: AppState,
        tx: Tx,
        principal: Principal,
        plugin_id: str,
        section_id: str,
        *,
        draft_rev: int,
        revision: int,
    ) -> None:
        _admin(tx, principal)
        self.tx, self.actor = tx, principal.id
        self.reviewed = _reviewed(app, plugin_id)
        self.section = _section(self.reviewed, section_id)
        self.key = (self.reviewed.id, self.section.id, EVERYWHERE)
        self.now = _look(tx, self.reviewed.id, self.section)
        if (draft_rev, revision) != (self.now.draft_rev, self.now.revision):
            raise ApiError(
                "version_conflict",
                "Somebody changed these settings since you opened them. Open them again.",
                {"currentDraftRev": self.now.draft_rev, "currentRevision": self.now.revision},
            )

    def draft(self, values: Values | None) -> None:
        body = None if values is None else dumps(values)
        if self.now.draft_rev == 0:
            self.tx.execute(
                "INSERT INTO plugin_setting_drafts (plugin_id, section, project_id, draft_rev,"
                " body_json, based_on, saved_by, saved_at) VALUES (?, ?, ?, 1, ?, ?, ?, ?)",
                (*self.key, body, self.now.revision, self.actor, now_iso()),
            )
            return
        self.tx.execute(
            "UPDATE plugin_setting_drafts SET draft_rev = draft_rev + 1, body_json = ?,"  # noqa: S608
            f" based_on = ?, saved_by = ?, saved_at = ? WHERE {_KEY}",
            (body, self.now.revision, self.actor, now_iso(), *self.key),
        )

    def publish(self, body_json: str, reason: str, *, back_to: int | None = None) -> None:
        if BAD_CHARS.search(reason) or key_like(reason):  # it stays in the history for good
            raise ApiError(
                "validation_error", "The reason is plain text without a key", {"field": "reason"}
            )
        values = _still_fits(self.section, body_json)
        revision = self.now.revision + 1
        self.tx.execute(
            "INSERT INTO plugin_setting_revisions (plugin_id, section, project_id, revision,"
            " body_json, plugin_version, back_to, reason, published_by, published_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*self.key, revision, dumps(values), self.reviewed.version, back_to, reason)
            + (self.actor, now_iso()),
        )
        evidence: dict[str, Any] = {"section": self.section.id, "revision": revision}
        self.record("publish", evidence if back_to is None else {**evidence, "backTo": back_to})

    def record(self, what: str, evidence: dict[str, Any]) -> None:
        audit.record(
            self.tx,
            actor_id=self.actor,
            action=f"plugins.settings.{what}",
            target_id=self.reviewed.id,
            outcome=what,
            evidence={"plugin": self.reviewed.id, **evidence},
        )


def save_draft(
    app: AppState,
    principal: Principal,
    plugin_id: str,
    section_id: str,
    values: Values,
    *,
    draft_rev: int,
    revision: int,
) -> PluginSettingSectionOut:
    """Nothing counts yet: the plugin goes on with what is published."""
    with write_tx(app.db, app.bus) as tx:
        change = _Change(
            app, tx, principal, plugin_id, section_id, draft_rev=draft_rev, revision=revision
        )
        change.draft(_checked(change.section, values))
        return _look(tx, change.reviewed.id, change.section)


def discard(
    app: AppState,
    principal: Principal,
    plugin_id: str,
    section_id: str,
    *,
    draft_rev: int,
    revision: int,
) -> PluginSettingSectionOut:
    with write_tx(app.db, app.bus) as tx:
        change = _Change(
            app, tx, principal, plugin_id, section_id, draft_rev=draft_rev, revision=revision
        )
        if change.now.draft is None:
            raise ApiError("conflict", "There is no draft")
        change.draft(None)
        change.record("discard", {"section": change.section.id})
        return _look(tx, change.reviewed.id, change.section)


def publish(
    app: AppState,
    principal: Principal,
    plugin_id: str,
    section_id: str,
    reason: str,
    *,
    draft_rev: int,
    revision: int,
) -> PluginSettingSectionOut:
    """The draft becomes what counts, and is gone as a draft: one transaction."""
    with write_tx(app.db, app.bus) as tx:
        change = _Change(
            app, tx, principal, plugin_id, section_id, draft_rev=draft_rev, revision=revision
        )
        row = tx.query_one(
            f"SELECT body_json FROM plugin_setting_drafts WHERE {_KEY}",  # noqa: S608
            change.key,
        )
        if row is None or row["body_json"] is None:
            raise ApiError("conflict", "There is no draft to publish")
        change.publish(row["body_json"], reason)
        change.draft(None)
        return _look(tx, change.reviewed.id, change.section)


def go_back(
    app: AppState,
    principal: Principal,
    plugin_id: str,
    section_id: str,
    to: int,
    reason: str,
    *,
    draft_rev: int,
    revision: int,
) -> PluginSettingSectionOut:
    """The values of an earlier version count again, as a new version. A draft stays a draft."""
    with write_tx(app.db, app.bus) as tx:
        change = _Change(
            app, tx, principal, plugin_id, section_id, draft_rev=draft_rev, revision=revision
        )
        row = tx.query_one(
            f"SELECT body_json FROM plugin_setting_revisions WHERE {_KEY} AND revision = ?",  # noqa: S608
            (*change.key, to),
        )
        if row is None or to >= revision:
            raise ApiError("not_found", "There is no such earlier version")
        change.publish(row["body_json"], reason, back_to=to)
        return _look(tx, change.reviewed.id, change.section)
