"""The owner's terminal login (CL-246 + CL-269): the code, the login and its management."""

from typing import Annotated

from pydantic import Field

from crewhub_loops.contracts.common import Request, Response


class CodeRequest(Request):
    password: Annotated[str, Field(min_length=1, max_length=256)]


class CodeResponse(Response):
    code_id: str
    code: str  # shown once, in the browser
    expires_at: str


class RedeemRequest(Request):
    code: Annotated[str, Field(min_length=1, max_length=32)]
    label: Annotated[str, Field(min_length=1, max_length=64)]  # the terminal's own name: unverified


class RedeemResponse(Response):
    login_id: str
    token: str  # shown once
    expires_at: str


class LoginOut(Response):
    id: str
    label: str
    fingerprint: str
    created_at: str
    expires_at: str
    revoked_at: str | None = None
    last_used_at: str | None = None


class LoginsResponse(Response):
    logins: list[LoginOut]


class RevokedResponse(Response):
    revoked: int


class LoginMeResponse(Response):
    login_id: str
    label: str
    expires_at: str
