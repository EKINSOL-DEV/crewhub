"""Read a small JSON body with a hard cap, before it is parsed (413 `payload_too_large`).

A declared `Content-Length` over the cap is refused at once; a body without one (chunked) is counted
while it streams and refused as soon as it passes the cap: nothing large is buffered or parsed."""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

from crewhub_loops.api.errors import ApiError


async def read_capped_body(request: Request, cap: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            too_big = int(declared) > cap
        except ValueError:
            raise ApiError("validation_error", "Invalid Content-Length") from None
        if too_big:
            raise ApiError("payload_too_large", f"The request body is limited to {cap} bytes")
    buf = bytearray()
    async for chunk in request.stream():
        if len(chunk) > cap - len(buf):  # the room that is left, BEFORE the chunk is appended
            raise ApiError("payload_too_large", f"The request body is limited to {cap} bytes")
        buf += chunk
    return bytes(buf)


async def parse_capped[M: BaseModel](request: Request, model: type[M], cap: int) -> M:
    """The capped body as `model`; a body that is not valid is the usual 400 `validation_error`."""
    raw = await read_capped_body(request, cap)
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            {"loc": ("body", *err["loc"]), "msg": err["msg"], "type": err["type"]}
            for err in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        raise RequestValidationError(errors) from None
