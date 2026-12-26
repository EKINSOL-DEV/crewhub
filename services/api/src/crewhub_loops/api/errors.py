"""Error body `{"error": {"code", "message", "detail"}}` and the error code table (PLAN §2)."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from crewhub_loops import fault_record

logger = logging.getLogger(__name__)

# code -> HTTP status. Codes from the §2 headline list first, then those named in the tables.
STATUS_BY_CODE: dict[str, int] = {
    "unauthenticated": 401,
    "setup_token_invalid": 401,
    "setup_token_expired": 401,
    "setup_done": 409,
    "tutorial_locked": 409,
    "subtasks_open": 409,
    "parent_closed": 409,
    "too_many_subtasks": 409,
    "too_many_open_subtasks": 409,
    "subtask_rate_limited": 429,
    "step_not_ready": 409,
    "invalid_api_key": 401,
    "bad_credentials": 401,
    "forbidden": 403,
    "access_changed": 403,  # still signed in, but may do other things than when it was sent
    "host_not_allowed": 403,
    "host_not_local": 403,  # CL-768: a key of a host that is not this install's computer
    "host_disabled": 403,
    "report_clock": 400,
    "report_stale": 409,
    "report_rate": 429,
    "origin_forbidden": 403,
    "user_disabled": 403,
    "agent_disabled": 403,
    "not_found": 404,
    "method_not_allowed": 405,
    "validation_error": 400,
    "text_key_like": 422,  # CL-624 step 3: a typed comment, body or title holds a key-shaped text
    "ambiguous_auth": 400,
    "body_conflict": 400,
    "richtext_invalid": 400,
    "bad_anchor": 400,
    "no_link_type": 400,
    "attachment_foreign": 400,
    "version_conflict": 409,
    "answer_changed": 409,  # another answer stands under the question than the one it began from
    "exists": 409,
    "conflict": 409,
    "dispatch_gated": 409,
    "last_admin": 409,
    "stale_attempt": 409,
    "length_required": 411,
    "payload_too_large": 413,
    "unsupported_media_type": 415,
    # CL-297: this system cannot bound the image decoder's memory (macOS refuses RLIMIT_AS)
    "image_check_unavailable": 501,
    "ticket_archived": 409,
    "snapshot_stale": 409,
    "human_only_done": 403,
    "waiting_on_done": 400,
    "nothing_to_release": 409,
    "draft_exists": 409,
    "not_eligible": 400,
    "no_release_lead": 409,
    "feature_off": 409,
    "overrides_people_only": 403,
    "owner_unavailable": 409,
    "feature_in_use": 409,
    "milestone_open": 409,
    "milestone_closed": 409,
    "milestone_archived": 409,
    "milestone_has_history": 409,
    "carrier_ticket": 409,
    "ticket_held": 409,
    "no_handoff_recipient": 409,
    "request_conflict": 409,
    "handoff_final": 409,
    "key_reserved": 400,
    "key_in_use": 409,
    "project_archived": 409,
    "relation_exists": 409,
    "relation_cycle": 409,
    "project_protected": 409,
    "project_busy": 409,
    "project_open_tickets": 409,
    "project_lead_live": 409,
    "label_in_use": 409,
    "label_reserved": 409,
    "release_target_locked": 409,
    "release_frozen": 409,
    "release_published": 409,
    "notes_required": 409,
    "version_required": 409,
    "bad_tag_url": 400,
    "bad_app_note": 400,
    "publish_not_requested": 403,
    "cursor_expired": 410,
    "too_many_attempts": 429,
    "upload_busy": 429,
    "upload_rate": 429,
    "upload_full": 413,
    "progress_rate": 429,
    "link_fetch_failed": 502,
    "disk_low": 507,
    # Agents Management (CL-41, PLAN-crewhub-loops-agents §5.4)
    "owner_only": 403,
    "owner_protected": 409,
    "convert_first": 409,  # CL-853 S3: a restricted person is converted before any promotion
    "authority_files": 409,
    "export_mismatch": 409,
    "skill_version_mismatch": 409,
    # CL-246 + CL-269: the owner's terminal login
    "pairing_not_allowed": 403,
    "login_ended": 401,
    "code_invalid": 401,
    "too_many_codes": 429,
    "origin_required": 403,
    "request_stale": 409,
    "request_used": 409,
    "request_ended": 409,
    "not_approved": 409,
    "too_many_requests": 429,
    "operation_unsupported": 400,
    "internal_error": 500,
    # a fault nobody caught, on a request that can change something (`fault_record.py`)
    "fault_nothing_saved": 500,
    "fault_maybe_saved": 500,
    "disk_full": 507,  # CL-963: the same faults, when the reason is that the disk is full
    "disk_full_maybe_saved": 507,
    "disk_full_sign_in": 507,
    # CL-592.8: every code the domain raises with an explicit `status=` at ALL its sites, listed so
    # that this table holds every code on the wire. The status is the sites' own: nothing changes at
    # run time (an explicit status still wins). A new code in the source missing here fails
    # tests/test_error_codes_listed.py.
    "action_in_flight": 409,
    "admin_scope_required": 403,
    "agent_limit": 409,
    "agent_renamed": 409,
    "ambiguous_root": 409,
    "bad_values": 422,
    "builtin_type": 409,
    "channel_off": 503,
    "choice_missing": 422,
    "client_too_old": 409,  # CL-856: an agent's program that does not show the mark of outside text
    "confirmation_required": 409,
    "control_off": 409,
    "credential_changed": 409,
    "delegation_expired": 403,
    "delegation_invalid": 403,
    "delegation_used": 409,
    "delegation_not_consumed": 500,  # CL-643: a decorated function skipped its guard (our bug)
    "deploy_cancelling": 409,
    "deploy_closed": 409,
    "deploy_in_flight": 409,
    "effort_not_offered": 400,  # CL-676: not an effort the model's list offers
    "empty": 409,
    "external_agent": 403,
    "file_damaged": 400,
    "file_too_new": 400,
    "folder_invalid": 409,
    "folder_link": 409,
    "folder_missing": 409,
    "folder_not_dir": 409,
    "folder_outside_home": 409,
    "folder_unsafe": 409,
    "host_mismatch": 403,
    "human_only": 403,
    "human_only_tick": 403,
    "identity_frozen": 409,
    "lease_alive": 409,
    "no_dialog": 409,
    "no_host": 409,
    "no_lead": 409,
    "no_repo": 409,
    "no_trust_needed": 409,
    "not_a_crewhub_file": 400,
    "not_cancelling": 409,
    "not_claimer": 409,
    "not_desktop": 404,
    "not_held": 409,
    "not_in_progress": 409,
    "not_a_member": 404,  # CL-315: the write boundary, to an agent that can read the thing
    "not_mac": 409,
    "not_ready": 409,
    "not_requested": 409,
    "not_untrusted": 409,
    "not_your_team": 403,
    "open_elsewhere": 409,
    "open_failed": 502,
    "outside_limit": 429,  # CL-314: an external bot wrote its number for this hour
    "park_by_assignee": 403,
    "pending_create": 409,
    "plugin_off": 409,
    "plugin_secrets_unavailable": 409,
    "policy_violation": 409,
    "rate_limited": 429,
    "replace_failed": 502,
    "revision_required": 428,
    "running": 409,
    "self_change": 403,
    "send_busy": 409,
    "request_outdated": 409,  # CL-947: the card of a request does not say what is there now
    "head_moved": 409,  # CL-947: the branch has another commit than the one the owner saw
    "page_outdated": 409,  # CL-947: the page is older than the server and does not say what it saw
    "rules_unreadable": 503,  # CL-853: an answer that asks a rule of the project; nothing is saved
    "sha_mismatch": 409,
    "sha_unavailable": 503,
    "slow_down": 429,
    "stale": 409,
    "starters_unreadable": 409,
    "target_changed": 409,
    "tickets_changed": 409,  # CL-947: other tickets go out than the owner saw
    "template_archived": 409,
    "template_assigned": 409,
    "ticket_required": 403,
    "too_many_streams": 429,
    "unavailable": 503,
    "roles_unreadable": 503,  # CL-853: the roles are on and cannot be read; nothing was saved
    "roles_switch_unreadable": 503,  # CL-853: whether the project roles are on cannot be read
    "use_trust": 409,
    "view_closed": 410,
    "wake_not_allowed": 403,  # CL-314: an external bot wakes only who is on its list
}

_STATUS_TO_CODE = {
    400: "validation_error",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    411: "length_required",
    413: "payload_too_large",
    415: "unsupported_media_type",
    429: "too_many_attempts",
}


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str | None = None,
        detail: Any = None,
        *,
        status: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        if status is None:
            status = STATUS_BY_CODE[code]
        self.status = status
        self.code = code
        self.message = message or code.replace("_", " ")
        self.detail = detail
        self.headers = headers
        super().__init__(f"{code}: {self.message}")


def error_body(code: str, message: str, detail: Any = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "detail": detail}}


def revision_conflict(noun: str, current: int) -> ApiError:
    """409 `version_conflict` of a thing that has a `revision` (a project, release, milestone,
    label or repo): "The <noun> was changed by someone else", with the revision it has now."""
    return ApiError(
        "version_conflict",
        f"The {noun} was changed by someone else",
        {"currentRevision": current},
    )


def version_conflict(current_version: int) -> ApiError:
    return ApiError(
        "version_conflict",
        "The ticket was changed by someone else",
        {"currentVersion": current_version},
    )


def _response(exc: ApiError) -> JSONResponse:
    return JSONResponse(
        error_body(exc.code, exc.message, exc.detail), status_code=exc.status, headers=exc.headers
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        if any(err["type"] == "body_conflict" for err in exc.errors()):
            return JSONResponse(
                error_body("body_conflict", "Send either body or bodyMarkdown, not both"),
                status_code=400,
            )
        # Locations can contain arbitrary dict keys. Only declared schema fields and
        # request parameter names may cross this boundary; validator messages can also
        # embed input, so use a fixed message and omit input/context entirely.
        schema = app.openapi()
        declared = {"body", "query", "path", "header", "cookie", "files", "checksums"}
        for model in schema.get("components", {}).get("schemas", {}).values():
            declared.update(model.get("properties", {}))
        for path in schema.get("paths", {}).values():
            for operation in path.values():
                if isinstance(operation, dict):
                    declared.update(p["name"] for p in operation.get("parameters", []))
        problems = [
            {
                "loc": [p if isinstance(p, str) and p in declared else "<key>" for p in err["loc"]],
                "msg": "Invalid value",
                "type": err["type"],
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            error_body("validation_error", "Invalid request", problems), status_code=400
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_TO_CODE.get(exc.status_code, "internal_error")
        return JSONResponse(
            error_body(code, str(exc.detail), None),
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled error", exc_info=exc)
        state = request.scope.get("state") or {}
        code, message = fault_record.answer(request.method, state, exc, request.url.path)
        detail = None
        if fault_record.access_stays(state, exc):
            message, detail = message + fault_record.ACCESS_STAYS, {"reason": "access_stays"}
        return JSONResponse(error_body(code, message, detail), status_code=STATUS_BY_CODE[code])
