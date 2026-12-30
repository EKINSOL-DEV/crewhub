"""Admission gate for `POST /api/attachments`.

Pure ASGI middleware, the same on TCP and the Unix socket. It answers BEFORE a single body byte
is read or parsed:

- no `Content-Length` and no chunked encoding → 411 `length_required`
- declared length over 21 MiB                 → 413 `payload_too_large`
- free space below 1 GiB                       → 507 `disk_low`
- 2 uploads or 42 MiB already in flight        → 429 `upload_busy`

An error response closes the connection (the rest of the body is dropped, not drained).
A chunked body reserves the full 21 MiB. Whatever the declaration, the bytes are COUNTED as they
arrive; the moment a body passes its reservation the next `receive` raises `BodyOverLimitError`
(the upload handler turns it into 413, this gate is the fallback), so the multipart parser
never sees more. The reservation is released when the app has finished with the request.

`install_upload_gate` puts it INSIDE the auth middleware (an anonymous caller must not be able
to use up the upload slots) whatever the order of the other `add_middleware` calls.
"""

import json
import re
import threading
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.middleware import Middleware

from crewhub_loops.ids import PRINCIPAL_ID_RE, PROJECT_SLUG_RE
from crewhub_loops.settings import Settings
from crewhub_loops.uploads import limits, store

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_DIGITS = re.compile(r"[0-9]{1,15}")
GATE_MARK = "upload_gate"  # set in `scope["state"]`: the handler refuses to run without it
CHARGED_MARK = "upload_charged"  # set when the gate already charged this attempt


class BodyOverLimitError(Exception):
    """The request body went past the bytes reserved for it."""


class Budget:
    """Concurrent uploads and reserved bytes, shared by everything behind one gate."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.bytes = 0
        self.count = 0

    def try_reserve(self, n: int) -> bool:
        with self._lock:
            if self.count >= limits.MAX_CONCURRENT or self.bytes + n > limits.MAX_IN_FLIGHT_BYTES:
                return False
            self.bytes += n
            self.count += 1
            return True

    def release(self, n: int) -> None:
        with self._lock:
            self.bytes -= n
            self.count -= 1


_IMAGE_ROUTE = re.compile(
    rf"/api/(projects/{PROJECT_SLUG_RE.pattern.strip('^$')}|agents/{PRINCIPAL_ID_RE.pattern.strip('^$')})/image"
)


def is_image_request(scope: Scope) -> bool:
    """CL-583/584: `PUT /api/projects/<slug>/image` and `PUT /api/agents/<name>/image`: the same
    gate, a body of at most 1 MB."""
    if scope.get("method") != "PUT":
        return False
    normal = "/" + str(scope.get("path", "")).lstrip("/").lower().rstrip("/")
    return _IMAGE_ROUTE.fullmatch(normal) is not None


_INTAKE_ROUTE = re.compile(r"/api/intake/[^/]+/files")


def is_intake_upload(scope: Scope) -> bool:
    """CL-856: `POST /api/intake/<project>/files`: the same gate, with the limits of Intake."""
    if scope.get("method") != "POST":
        return False
    normal = "/" + str(scope.get("path", "")).lstrip("/").lower().rstrip("/")
    return _INTAKE_ROUTE.fullmatch(normal) is not None


def is_upload_request(scope: Scope) -> bool:
    if is_image_request(scope) or is_intake_upload(scope):
        return True
    if scope.get("method") != "POST":
        return False
    normal = "/" + str(scope.get("path", "")).lstrip("/").lower().rstrip("/")
    return normal == "/api/attachments"


async def _refuse(send: Send, status: int, code: str, message: str, *, retry: bool = False) -> None:
    body = json.dumps({"error": {"code": code, "message": message, "detail": None}}).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"private, no-store"),
        (b"connection", b"close"),
    ]
    if retry:
        headers.append((b"retry-after", str(limits.RETRY_AFTER_SECONDS).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class UploadGate:
    def __init__(self, app: ASGIApp, uploads_dir: Path, budget: Budget | None = None) -> None:
        self.app = app
        self.uploads_dir = uploads_dir
        self.budget = budget or Budget()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_upload_request(scope):
            await self.app(scope, receive, send)
            return
        if not await self._charge(scope, send):
            return
        lengths = [v for k, v in scope["headers"] if k.lower() == b"content-length"]
        chunked = any(k.lower() == b"transfer-encoding" for k, _ in scope["headers"])
        image = is_image_request(scope)
        cap = limits.MAX_IMAGE_REQUEST_BYTES if image else limits.MAX_REQUEST_BYTES
        if is_intake_upload(scope):
            cap = limits.INTAKE_MAX_REQUEST_BYTES
        if chunked:  # a length next to it is ignored (RFC 9112 §6.3)
            reserve = cap
        elif not lengths:
            await _refuse(send, 411, "length_required", "Content-Length is required")
            return
        elif len(lengths) > 1 or not _DIGITS.fullmatch(lengths[0].decode("latin-1").strip()):
            await _refuse(send, 400, "validation_error", "Invalid Content-Length")
            return
        else:
            reserve = int(lengths[0])
            if reserve > cap:
                await _refuse(
                    send,
                    413,
                    "payload_too_large",
                    "The image is over 1 MB"
                    if image
                    else f"Request body over {cap // limits.MIB} MiB",
                )
                return
        if store.free_bytes(self.uploads_dir) < limits.MIN_FREE_BYTES:
            await _refuse(send, 507, "disk_low", "Not enough free disk space")
            return
        if not self.budget.try_reserve(reserve):
            await _refuse(
                send, 429, "upload_busy", "Too many uploads at once, retry shortly", retry=True
            )
            return
        try:
            await self._run(scope, receive, send, reserve)
        finally:
            self.budget.release(reserve)

    async def _charge(self, scope: Scope, send: Send) -> bool:
        """Charge the attempt to the authenticated principal BEFORE any other refusal, so 411,
        413, 507 and `upload_busy` count against the hourly quota too. Returns False after
        answering 429 `upload_rate`. Without a resolved principal or a service (test seams) the
        handler charges instead; it skips the charge when this one happened."""
        state = scope.setdefault("state", {})
        principal = state.get("principal")
        chl = getattr(getattr(scope.get("app"), "state", None), "chl", None)
        service = None if chl is None else chl.services.get("uploads")
        if principal is None or service is None:
            return True
        if not service.count_attempt(principal, intake=is_intake_upload(scope)):
            await _refuse(send, 429, "upload_rate", "Too many uploads this hour", retry=True)
            return False
        state[CHARGED_MARK] = True
        return True

    async def _run(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        received = 0
        started = False
        scope.setdefault("state", {})[GATE_MARK] = True

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    raise BodyOverLimitError
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                if message["status"] >= 400:
                    # Whatever is left of the request body is not worth reading: closing the
                    # connection makes the server drop it instead of draining it to the end.
                    headers = [(k, v) for k, v in message["headers"] if k.lower() != b"connection"]
                    message = {**message, "headers": [*headers, (b"connection", b"close")]}
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except BodyOverLimitError:
            if not started:
                await _refuse(send, 413, "payload_too_large", "Request body over 21 MiB")


def install_upload_gate(app: FastAPI, settings: Settings) -> Budget:
    """Add the gate as the innermost middleware; call once, before the app starts serving."""
    if app.middleware_stack is not None:
        raise RuntimeError("install_upload_gate must run before the app has started")
    budget = Budget()
    app.user_middleware.append(
        Middleware(UploadGate, uploads_dir=settings.uploads_dir, budget=budget)
    )
    return budget
