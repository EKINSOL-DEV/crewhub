"""CL-536 slice 6: the messages between the install command (`clients/service_cmd.py`) and the
running service, over the API's UNIX SOCKET.

`POST /api/service/setup-code` answers `SetupCodeOut`: the one-time setup code and when it
ends. The code travels in this one answer, to the terminal of the person who ran the install
command, and nowhere else: it is not in a log, a file, an audit row or an event. The
contract test feeds this model's JSON, as the route sends it, into the command's own parser.
"""

from typing import Annotated, Literal

from pydantic import Field

from crewhub_loops.contracts.common import Response

SETUP_CODE_PATTERN = r"^chs_[A-Za-z0-9_-]{43}$"


class SetupCodeOut(Response):
    v: Literal[1] = 1
    code: Annotated[str, Field(pattern=SETUP_CODE_PATTERN)]
    expires_at: Annotated[str, Field(min_length=20, max_length=40)]
