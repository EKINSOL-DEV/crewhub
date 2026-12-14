"""The error body every non-2xx JSON response carries."""

from typing import Any

from crewhub_loops.contracts.common import Response


class ErrorDetail(Response):
    code: str
    message: str
    detail: Any = None


class ErrorBody(Response):
    error: ErrorDetail
