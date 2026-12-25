"""Who may see an event: the one predicate every event read surface shares.

The stream, its replay and the activity feed all use `event_visibility_sql`. The text of the
function is the rule; it moved here unchanged from `api/stream.py` (CL-654 step 3), which
re-exports the name.
"""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from crewhub_loops.contracts.events import ADMIN_EVENT_TYPES, EVENT_TYPES
from crewhub_loops.domain.common import Reader

# The groups that the project history shows (`projects._HISTORY_TYPES`), and what their events say
# to a reader who may not open it: which fields changed, and ids. A new field stays out until
# somebody lists it here.
HISTORY_GROUPS = ("project.", "repo.", "label.")
SAID_TO_ALL = frozenset(
    {"changed", "slug", "slugs", "key", "repoId", "labelId", "onBehalfOf", "delegationId"}
    | {"viaRight", "via"}
)


def reads_history(reader: Reader, viewer_id: str | None) -> bool:
    """May this reader open the project history (`GET /api/projects/{slug}/history`,
    `require_admin`)? Read again for each page, so it follows the account as it is now."""
    return (
        viewer_id is not None
        and reader.query_one(
            "SELECT 1 FROM users WHERE principal_id = ? AND role = 'admin' AND disabled = 0",
            (viewer_id,),
        )
        is not None
    )


def sent_payload(row: sqlite3.Row, *, history: bool) -> dict[str, Any]:
    """The payload of an `events` row as its reader gets it: the one place every road uses (the
    list, the stream, the activity feed). `history`: `reads_history` of that reader.

    The names an edited comment newly mentions stay on the server (`notifications.relevance` reads
    them from the row): they can come from a person's answer, which a viewer key may not read. So do
    the agent that left a project (`left_asker`) and the people that are told that a ticket lies
    there (`takes_over`)."""
    payload: dict[str, Any] = json.loads(row["payload"])
    payload.pop("tells", None)
    if row["type"] == "comment.updated":
        payload.pop("newMentions", None)
    elif row["type"] == "comment.created":
        payload.pop("askerLeft", None)
    elif row["type"] == "link.updated":  # older rows hold the address, also of a link that is gone
        payload.pop("ref", None)
    if not history and str(row["type"]).startswith(HISTORY_GROUPS):
        return {name: value for name, value in payload.items() if name in SAID_TO_ALL}
    return payload


def event_visibility_sql(
    viewer_parameter: str = ":viewer",
    operator_parameter: str = "0",
    maker_parameter: str = ":maker",
    own_parameter: str = "0",
    *,
    feed: bool = False,
) -> str:
    """Shared participant predicate for every event read surface (events alias `e`).

    `operator_parameter` is the SQL for "the viewer is an operator" (the stream binds it; the
    activity feed has none: lane events are no activity). `maker_parameter` is the SQL for the id
    of the person who made a viewer key (the stream binds it; the activity feed passes `NULL`: a
    viewer reads no chat there). `own_parameter` is the SQL for "this request came through the
    world's own origin" (CL-494 step 4): then a human admin sees a `dm.*` event only when its
    message is one the signed-in person (bound as the maker) takes part in, never another's.
    `feed` (CL-654 step 4) says this is the activity feed, where lane events are hidden by type
    and five of the stream's rules are left out; it used to be read from the placeholder style
    (`viewer_parameter == "?"`). Callers do not build the parameters of this rule themselves:
    `stream_clause` and `feed_clause` below return the text WITH them."""
    # Resolve the thread from fixed id-only payloads, including older delivery envelopes.
    # Both replay and the stream use this query, before pagination and recipient collection.
    thread = (
        "COALESCE(json_extract(e.payload, '$.dmThreadId'),"
        " CASE WHEN e.type LIKE 'dm.%' THEN json_extract(e.payload, '$.threadId') END,"
        " (SELECT m.thread_id FROM deliveries d JOIN dm_messages m ON m.id = d.dm_message_id"
        " WHERE d.id = json_extract(e.payload, '$.deliveryId')),"
    )
    thread += (
        " (SELECT m.thread_id FROM notifications n JOIN deliveries d ON d.id = n.delivery_id"
        " JOIN dm_messages m ON m.id = d.dm_message_id"
        " WHERE n.id = json_extract(e.payload, '$.notificationId'))) "
    )
    chat = (
        "(e.type LIKE 'dm.%' OR json_extract(e.payload, '$.dmThreadId') IS NOT NULL"
        " OR EXISTS (SELECT 1 FROM deliveries d WHERE d.id = json_extract(e.payload,"
        " '$.deliveryId')"
        " AND d.dm_message_id IS NOT NULL)"
        " OR EXISTS (SELECT 1 FROM notifications n JOIN deliveries d ON d.id = n.delivery_id"
        " WHERE n.id = json_extract(e.payload, '$.notificationId')"
        " AND d.dm_message_id IS NOT NULL))"
    )
    # L1 (CrewHub World, chat, F1): a VIEWER key sees a `dm.*` event only when its message is one
    # the key's MAKER takes part in (the maker wrote it, or it answers one the maker wrote:
    # `dm.VISIBLE_TO_MAKER`), and only while the maker is an enabled admin; the chat's delivery
    # events stay the agent's. Both `dm.*` events carry the `messageId`.
    viewer_chat = (
        "(e.type LIKE 'dm.%' AND (EXISTS (SELECT 1 FROM agents ag"  # noqa: S608
        f" WHERE ag.principal_id = {viewer_parameter} AND ag.viewer = 1 AND ag.external = 1"
        f" AND ag.disabled = 0) OR {own_parameter} = 1)"
        f" AND EXISTS (SELECT 1 FROM users mu WHERE mu.principal_id = {maker_parameter}"
        " AND mu.role = 'admin' AND mu.disabled = 0)"
        " AND EXISTS (SELECT 1 FROM dm_messages vm WHERE vm.id = json_extract(e.payload,"
        f" '$.messageId') AND (vm.author_id = {maker_parameter} OR vm.reply_to IN"
        f" (SELECT w.id FROM dm_messages w WHERE w.author_id = {maker_parameter}))))"
    )
    chat_participant = (
        f"(NOT {chat} OR {viewer_chat} OR ({own_parameter} = 0 AND EXISTS (SELECT 1 FROM"  # noqa: S608
        f" dm_threads dt WHERE dt.id = {thread}"
        f" AND (dt.agent_id = {viewer_parameter} OR EXISTS (SELECT 1 FROM users u"
        f" WHERE u.principal_id = {viewer_parameter} AND u.role = 'admin' AND u.disabled = 0)))))"
    )
    admin = (
        f"EXISTS (SELECT 1 FROM users u WHERE u.principal_id = {viewer_parameter}"  # noqa: S608
        " AND u.role = 'admin' AND u.disabled = 0)"
    )
    # Lane events (CL-82): an alert to admins, operators and its lead; the refetch hint to admins,
    # operators and leads; a delivery of a lane wake to its recipient, admins and operators.
    lane_event = (
        "(e.type NOT IN ('lane.alert', 'lane-watch.updated', 'host.reported') OR "  # noqa: S608
        f"{admin} OR {operator_parameter} = 1"
        f" OR (e.type = 'lane.alert' AND json_extract(e.payload, '$.leadId') = {viewer_parameter})"
        " OR (e.type = 'lane-watch.updated' AND EXISTS (SELECT 1 FROM agents ag"
        f" WHERE ag.principal_id = {viewer_parameter} AND ag.role = 'lead' AND ag.disabled = 0"
        " AND ag.viewer = 0)))"  # L1: a viewer key (role lead on paper) is no working lead"
    )
    lane_delivery = (
        "(json_extract(e.payload, '$.laneAlertId') IS NULL"  # noqa: S608
        f" OR {admin} OR {operator_parameter} = 1"
        " OR EXISTS (SELECT 1 FROM deliveries d"
        " WHERE d.id = json_extract(e.payload, '$.deliveryId')"
        f" AND d.recipient_id = {viewer_parameter}))"
    )
    # The onboarding state (CL-43 O5a) is for human admins only: the operator flag does not
    # count and no agent receives it.
    onboarding_event = f"(e.type != 'onboarding.updated' OR {admin})"  # noqa: S608
    # A terminal login's request (CL-298): only the owner it waits for, a person: never an agent,
    # an operator or another admin.
    owner_request_event = (
        "(e.type != 'owner-request.updated' OR (json_extract(e.payload, '$.userId')"  # noqa: S608
        f" = {viewer_parameter} AND EXISTS (SELECT 1 FROM users u"
        f" WHERE u.principal_id = {viewer_parameter} AND u.disabled = 0)))"
    )
    # Intake (CL-856): only the person it is for: no agent, no operator and no other admin.
    intake_event = (
        "(e.type != 'intake.notice' OR (json_extract(e.payload, '$.recipientId')"  # noqa: S608
        f" = {viewer_parameter} AND EXISTS (SELECT 1 FROM users u"
        f" WHERE u.principal_id = {viewer_parameter} AND u.disabled = 0)))"
    )
    # Agent and rights administration (CL-124): human admins only (ids, never credentials).
    admin_types = ", ".join(f"'{t}'" for t in ADMIN_EVENT_TYPES)  # constants
    admin_event = f"(e.type NOT IN ({admin_types}) OR {admin})"  # noqa: S608
    # Fail safe (CL-124): a row whose type the contract does not know is served nowhere (not on
    # /api/events, the stream, or the feed), skipped here so paging and `limit` never see it.
    known_types = ", ".join(f"'{t}'" for t in EVENT_TYPES)  # constants
    known_event = f"e.type IN ({known_types})"  # noqa: S608
    # CL-233: nothing writes an agent action any more, but old events are still in the log.
    # They are served to human admins only (the old check also let the requester and the
    # confirmer see them; it read `agent_actions`, which the stream no longer does).
    action_event = (
        "e.type NOT IN ('agent_action.ambiguous', 'agent_action.expired', 'agent-action.updated')"
        f" OR {admin}"
    )
    # Threads (CL-969), as `threads.may_read` and its routes: people who are not restricted to
    # Intake; of the agents a member of the project, its lead and an operator, but no key that only
    # reads (a viewer, a reader, the builders' one). And for nobody while Threads is off there: its
    # events are kept, and are back when it is on again. By the first word of the type, so a new
    # kind of event of Threads falls under it too.
    thread_event = (
        "(e.type NOT LIKE 'thread.%' OR (EXISTS (SELECT 1 FROM project_plugins pp"  # noqa: S608
        " WHERE pp.project_id = e.project_id AND pp.plugin_id = 'threads' AND pp.enabled = 1)"
        " AND NOT EXISTS (SELECT 1 FROM agents ra"
        f" WHERE ra.principal_id = {viewer_parameter}"
        " AND (ra.viewer = 1 OR ra.reader = 1 OR ra.is_builder_reader = 1))"
        " AND (EXISTS (SELECT 1 FROM users u"
        f" WHERE u.principal_id = {viewer_parameter} AND u.disabled = 0"
        " AND COALESCE((SELECT re.event FROM restriction_events re"
        f" WHERE re.principal_id = {viewer_parameter} ORDER BY re.seq DESC LIMIT 1), '') != 'set')"
        f" OR {operator_parameter} = 1"
        " OR EXISTS (SELECT 1 FROM agent_projects ap WHERE ap.project_id = e.project_id"
        f" AND ap.agent_id = {viewer_parameter})"
        " OR EXISTS (SELECT 1 FROM projects tp WHERE tp.id = e.project_id"
        f" AND tp.lead_id = {viewer_parameter}))))"
    )
    base = f"({known_event}) AND ({action_event}) AND ({chat_participant}) AND {thread_event}"
    if feed:  # the activity feed: lane events are hidden there by type
        return base
    return (
        f"{base} AND ({lane_event}) AND ({lane_delivery}) AND ({onboarding_event})"
        f" AND ({owner_request_event}) AND ({admin_event}) AND ({intake_event})"
    )


@dataclass(frozen=True)
class Viewer:
    """Who reads the stream (CL-654 step 4)."""

    id: str | None  # mandatory at the HTTP boundary; absent means no chat
    maker: str | None = None  # a viewer key's maker: the one person whose chat it reads (F1)
    operator: bool = False  # `Principal.is_operator`: sees every lane event (CL-82)
    own_chat: bool = False  # through the world's own origin: the person's own conversation only


def stream_clause(viewer: Viewer) -> tuple[str, dict[str, Any]]:
    """The rule for the stream, its replay and its seed, WITH the parameters it binds (events alias
    `e`): the text is `event_visibility_sql` as the stream always called it, and the dict holds
    exactly the four names it uses. No caller binds a placeholder of the rule again."""
    sql = event_visibility_sql(operator_parameter=":operator", own_parameter=":own")
    params: dict[str, Any] = {
        "viewer": viewer.id,
        "maker": viewer.maker,
        "operator": int(viewer.operator),
        "own": int(viewer.own_chat),
    }
    return sql, params


def feed_clause(viewer_id: str | None) -> tuple[str, dict[str, Any]]:
    """The rule for the activity feed, WITH its one parameter, `:ev_viewer` (events alias `e`): no
    maker (a viewer reads no chat there), no operator, no world origin, and the stream's lane,
    onboarding, owner-request and admin rules left out (those types are not feed rows)."""
    sql = event_visibility_sql(":ev_viewer", maker_parameter="NULL", feed=True)
    return sql, {"ev_viewer": viewer_id}
