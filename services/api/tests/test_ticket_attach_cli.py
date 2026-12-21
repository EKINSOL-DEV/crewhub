"""CL-311: `crewhub ticket attach` and `--attach` on `ticket comment` / `ticket new`. No network and no server: the multipart bytes the command
builds are parsed by the server's OWN intake; a fake API records what is sent (the upload, then the write that names the files)."""

import argparse
import asyncio
import contextlib
import hashlib
import io
import sys
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.domain.routing import comment_mention_handles
from crewhub_loops.richtext.markdown_in import markdown_to_doc
from crewhub_loops.richtext.sanitize import doc_text
from crewhub_loops.uploads.intake import receive_upload

ROOT = Path(__file__).resolve().parents[3]


def cli() -> Any:
    sys.path.insert(0, str(ROOT / "clients"))
    try:
        import crewhub
    except SystemExit:
        pytest.skip("the CLI refuses to load from this checkout")
    return crewhub


class FakeApi:
    def __init__(self, mimes: list[str], fail_write: bool = False, fail_drop: bool = False) -> None:
        self.mimes = list(mimes)
        self.fail_write = fail_write
        self.fail_drop = fail_drop
        self.calls: list[tuple[str, str, Any, str | None]] = []
        self.count = 0

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        timeout: float = 30.0,
        content_type: str | None = None,
    ) -> Any:
        crewhub = cli()
        self.calls.append((method, path, body, content_type))
        if method == "POST" and path == "/api/attachments":
            self.count += 1
            return {
                "attachment": {
                    "id": f"at_00000000000{self.count}",
                    "filename": f"file{self.count}",
                    "mime": self.mimes.pop(0),
                    "size": 3,
                }
            }
        if method == "DELETE":
            if self.fail_drop:
                raise crewhub.CliError("forbidden: no")
            return None
        if self.fail_write:
            raise crewhub.CliError("forbidden: not a member", 1, None, 403)
        return {"comment": {"id": "cm_1"}, "ticket": {"key": "CL-1", "id": "tk_1"}}


def run(command: Any, api: FakeApi, **given: Any) -> str:
    fields: dict[str, Any] = {
        "ref": "CL-9",
        "json": False,
        "parent": None,
        "body": None,
        "body_file": None,
        "attach": None,
    }
    args = argparse.Namespace(**{**fields, **given})
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        command(api, args)
    return out.getvalue()


def test_the_multipart_the_command_builds_is_what_the_servers_intake_accepts(
    tmp_path: Path,
) -> None:
    crewhub = cli()
    data = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    content_type, payload = crewhub.multipart_file('we"ird\r\nname.png', data)
    boundary = content_type.split("boundary=")[1].encode()

    async def stream() -> Any:
        for start in range(0, len(payload), 37):  # in small chunks, as a socket delivers it
            yield payload[start : start + 37]

    received = asyncio.run(receive_upload(stream(), boundary, tmp_path))
    assert received.size == len(data) and received.sha256 == hashlib.sha256(data).hexdigest()
    assert "\r" not in received.filename and '"' not in received.filename and received.fields == {}


def test_a_file_that_is_too_big_or_not_a_regular_file_is_refused_before_anything_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crewhub = cli()
    monkeypatch.setattr(crewhub, "MAX_ATTACHMENT", 10)
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * 11)
    ok = tmp_path / "ok.txt"
    ok.write_bytes(b"x" * 10)
    api = FakeApi(["text/plain"])
    with pytest.raises(crewhub.CliError, match="at most 20 MiB"):
        run(crewhub.cmd_ticket_comment, api, body="see", attach=[str(ok), str(big)])
    with pytest.raises(crewhub.CliError, match="not a regular file"):
        run(crewhub.cmd_ticket_comment, api, body="see", attach=[str(tmp_path)])
    with pytest.raises(crewhub.CliError, match="at most 5 files"):
        run(crewhub.cmd_ticket_comment, api, body="see", attach=[str(ok)] * 6)
    assert api.calls == []  # judged first: not even the good file went up


def test_an_attached_image_is_written_as_an_image_and_a_file_as_a_file_in_one_comment(
    tmp_path: Path,
) -> None:
    crewhub = cli()
    one, two = tmp_path / "shot.png", tmp_path / "notes.zip"
    one.write_bytes(b"123")
    two.write_bytes(b"456")
    api = FakeApi(["image/png", "application/zip"])
    said = run(
        crewhub.cmd_ticket_attach, api, files=[str(one), str(two)], message="Screens attached"
    )
    assert [(c[0], c[1]) for c in api.calls] == [
        ("POST", "/api/attachments"),
        ("POST", "/api/attachments"),
        ("POST", "/api/tickets/CL-9/comments"),
    ]
    assert api.calls[0][3].startswith(
        "multipart/form-data; boundary="
    )  # the upload, with the caller's key only on the socket
    write = api.calls[2][2]
    assert write["attachmentIds"] == ["at_000000000001", "at_000000000002"]
    assert "Screens attached" in write["bodyMarkdown"]
    assert (
        "![file1](/api/attachments/at_000000000001/raw)" in write["bodyMarkdown"]
    )  # an image: shown
    assert (
        "\n[file2](/api/attachments/at_000000000002/raw)" in write["bodyMarkdown"]
    )  # a file: a chip
    assert "commented cm_1" in said


@pytest.fixture(scope="module")
def attach_cli() -> Any:
    return cli()


@pytest.mark.parametrize("message", [None, "Please check @member-a"])
def test_an_attached_filename_cannot_address_someone(
    attach_cli: Any, monkeypatch: pytest.MonkeyPatch, message: str | None
) -> None:
    name = "draft `v1` @member-a.txt"
    monkeypatch.setattr(attach_cli, "read_attachment_file", lambda path: (name, b"abc"))
    api = FakeApi(["text/plain"])
    run(attach_cli.cmd_ticket_attach, api, files=[name], message=message)
    doc = markdown_to_doc(api.calls[-1][2]["bodyMarkdown"])
    assert doc["content"][-1]["type"] == "fileAttachment"
    assert comment_mention_handles("", {"doc": doc}) == (["member-a"] if message else [])
    if not message:
        assert doc_text(doc) == f"attached: {name}"


def test_a_failed_bind_takes_the_drafts_away_again_and_says_so(tmp_path: Path) -> None:
    crewhub = cli()
    f = tmp_path / "a.txt"
    f.write_bytes(b"abc")
    api = FakeApi(["text/plain"], fail_write=True)
    with pytest.raises(crewhub.CliError) as raised:
        run(crewhub.cmd_ticket_comment, api, body="see", attach=[str(f)])
    assert "nothing was attached" in str(raised.value) and "removed again" in str(raised.value)
    assert ("DELETE", "/api/attachments/at_000000000001", None, None) in api.calls
    stuck = FakeApi(["text/plain"], fail_write=True, fail_drop=True)
    with pytest.raises(crewhub.CliError) as kept:
        run(crewhub.cmd_ticket_comment, stuck, body="see", attach=[str(f)])
    assert "24 hours" in str(kept.value)
