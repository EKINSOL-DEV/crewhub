"""CL-532: the wire of the pane channel (docs/notes/cl532-agent-pane-in-the-
web.md §3, §5, §6).

The owner's page opens a view of ONE agent's pane (a lease), asks for the newest snapshot of its
VISIBLE screen
about every 2 s, renews the lease while it is visible, reports owner activity, and closes. The
host that holds the
pane polls for work and answers with the screen. Nothing here is stored: the channel lives in the
API process's
memory (a restart drops every view). The item kind is a closed set (`read`, `key`, `text`,
`trust`); an unknown kind
is refused on both ends. Unknown fields are refused (a body never names a pane, a session or a
host).
"""

import unicodedata
from typing import Annotated, Literal

from pydantic import Field, model_validator

from crewhub_loops.contracts.common import Request, Response

MAX_LINES = 60  # the visible screen, as the host reads it
MAX_LINE = 240  # characters a line, after the host stripped the ANSI codes
MAX_ANSWER_BYTES = 64 * 1024
TEXT_MAX = 200  # one text line, 1 to 200 characters (the owner's answer)
KeyWord = Literal["Up", "Down", "Enter", "Escape", "Tab", "y", "n"]  # the closed key set


def text_problem(text: str) -> str | None:
    """Why a text line is refused, or None. 1 to 200 characters; no control character (C0, DEL, C1),
    no newline, tab or escape, no format or separator character except the plain space, no
    surrogate, private-use or unassigned one; no leading `!` (claude's shell mode) and no leading
    `-` (herdr's own argument parser); only spaces is no line. A leading `/` is allowed."""
    if not 1 <= len(text) <= TEXT_MAX:
        return "length"
    if text[0] in "!-" or not text.strip(" "):
        return "start"
    for ch in text:
        if ch != " " and unicodedata.category(ch)[0] in ("C", "Z"):
            return "character"
    return None


Line = Annotated[str, Field(max_length=MAX_LINE)]


class LeaseOut(Response):
    """What opening a view returns: the token of the view session and its timings."""

    lease: str
    agent: str
    expires_in_s: int  # renewed by the heartbeat while the page is visible
    idle_close_s: int  # owner activity keeps it open
    refresh_s: int  # how often the page reads while it is open and visible


class SnapshotOut(Response):
    """The newest screen the host read, or none yet. `hint` is `trust` when the host saw the
    folder-trust question on the screen AND herdr said the agent is blocked (slice E)."""

    lines: list[Line]
    hint: Literal["none", "trust"] = "none"
    at: str
    seq: int


class ReadOut(Response):
    state: Literal["open"] = "open"
    input: bool = False  # the owner has tapped "Enable input" in THIS view
    snapshot: SnapshotOut | None = None


class OpenIn(Request):
    """The owner's click "Open here instead" (a view of this agent is open elsewhere): ends that
    one."""

    take_over: bool = False


class InstanceIn(Request):
    """The pane's foreground process as the HOST saw it: its pid and its start time (Linux: boot id
    and clock ticks since boot; macOS: `ps lstart`). Plain values only; the page never sends one."""

    pid: Annotated[int, Field(ge=2, le=2**31 - 1)]
    start: Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9:._ -]+$")]


class InstanceOut(Response):
    pid: int
    start: str


class KeyIn(Request):
    """ONE key word. Nothing else is a key."""

    key: KeyWord


class TextIn(Request):
    """ONE text line, checked by `text_problem` (the host checks it again)."""

    text: str

    @model_validator(mode="after")
    def _a_clean_line(self) -> "TextIn":
        if text_problem(self.text) is not None:
            raise ValueError("not an acceptable text line")
        return self


class PaneBinding(Request):
    """What the host echoes: the lease and what it was bound to (a late answer after a change is
    dropped)."""

    lease: str
    agent: str
    host: str
    session: str
    pane: str
    revision: int
    instance: InstanceIn | None = None  # None until the host's first proof binds it


class PaneWorkOut(Response):
    """ONE item for the host (the oldest, handed out once). `kind` is one of the closed set:
    `read`, `key`, `text`, `trust`."""

    id: str
    kind: Literal["read", "key", "text", "trust"]
    seq: int
    lease: str
    agent: str
    host: str
    session: str
    pane: str
    revision: int
    program: str  # the lane's program kind: the host proves THIS program runs in the pane
    instance: InstanceOut | None = None  # the process this view is bound to (None: not bound yet)
    key: KeyWord | None = None  # a `key` item: the word
    text: str | None = None  # a `text` item: the one line (memory only; in no log and no audit)
    age_ms: int  # how long the read has waited when it is handed out
    ttl_ms: (
        int  # an item older than this is dropped: never run, never answered (read 5 s, send 10 s)
    )


class PaneWorkResponse(Response):
    leases: int  # leases open on this host: the host polls every 2 s while there is one
    items: list[PaneWorkOut]


class PaneAnswerIn(Request):
    word: Literal[
        "ok",
        "binding_changed",
        "bad_values",
        "no_pane",
        "not_agent",
        "sent",
        "refused",
        "answered",  # a `trust` item: the dialog was answered (Enter on the verified line)
        "folder_untrusted",  # a `trust` item: not answered (Escape, or nothing pressed)
        "not_shown",  # a `trust` item: the dialog was not on the screen
        "use_trust",  # a plain key or text: the trust dialog is on the screen, use the trust answer
    ]
    binding: PaneBinding
    lines: Annotated[list[Line], Field(max_length=MAX_LINES)] = []
    hint: Literal["none", "trust"] = "none"

    @model_validator(mode="after")
    def _ok_names_its_instance(self) -> "PaneAnswerIn":
        """A screen is only said for a PROVEN process: an `ok` without the instance is refused."""
        if (
            self.word in ("ok", "sent", "answered", "folder_untrusted", "not_shown")
            and self.binding.instance is None
        ):
            raise ValueError("an ok, sent or trust answer carries the instance")
        if self.hint != "none" and self.word != "ok":
            raise ValueError("only a read says a hint")
        return self


class PollIn(Request):
    """The host's poll: the token of its running process (a new one = it restarted)."""

    boot: Annotated[str, Field(pattern=r"^[A-Za-z0-9]{8,64}$")]


class PaneCheckIn(Request):
    """The lease check before a dispatch names the item it is for."""

    work: Annotated[str | None, Field(pattern=r"^pw_[0-9a-f]{16}$")] = None


class PaneCheckOut(Response):
    word: Literal["ok", "ended"]
