"""CL-610.12: the Tools page reads a stored herdr session name back WITHOUT the report's input rule.

A session name stored before the key-like rule widened must not make `GET /api/tools` fail: the response model
`HerdrSessionOut` takes any stored name (in memory, no app)."""

import pytest

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES
from crewhub_loops.contracts.hosts import HerdrOut, ReportSession


def test_a_stored_session_name_that_looks_like_a_token_is_read_back_and_a_report_still_refuses_it() -> (
    None
):
    for prefix in TOKEN_PREFIXES.values():
        stored = {"name": prefix + "abcdefgh", "running": True}
        out = HerdrOut.model_validate({"installed": True, "version": "1.0", "sessions": [stored]})
        assert out.sessions[0].name == stored["name"]  # the read never fails
        assert out.model_dump(by_alias=True)["sessions"] == [
            stored
        ]  # the same two fields on the wire
    with pytest.raises(ValueError):
        ReportSession.model_validate(
            {"name": "chp_abcdefgh", "running": True}
        )  # a NEW report is still refused
