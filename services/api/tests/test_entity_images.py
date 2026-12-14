"""CL-583 / CL-584 (in memory, no app and no HTTP; a guard of what is served to everyone): only the owner's own session sets the picture of a project or an agent; an SVG and a file over 1 MB are refused; a good file
becomes the 128 x 128 PNG the worker made and is served with the safe headers (the route's own handler, called with a stub request); a stranger and an agent key are refused. The real decoding stays in the worker: here it is a
fake that writes a hand-made PNG."""

import asyncio
import hashlib
import struct
import tempfile
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import images as router
from crewhub_loops.api.serializers import Lookup, project_out
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import projects as project_service
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.agents import remove_agent
from crewhub_loops.domain.tx import Tx
from crewhub_loops.richtext.sanitize import AttachmentRef, RichTextError
from crewhub_loops.timeutil import now_iso
from crewhub_loops.uploads import attachment_hook, bind, gate, limits
from crewhub_loops.uploads.entity_images import current, precheck, remove_image, set_image
from crewhub_loops.uploads.intake import Received
from crewhub_loops.uploads.service import UploadService
from owner_id import OWNER_ID

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
OTHER_ADMIN = Principal(id="other", kind="user", display_name="o", via="session", role="admin")
AGENT = Principal(id="boing", kind="agent", display_name="boing", via="key", agent_role="lead")


def png(size: int) -> bytes:
    """A real PNG of `size` x `size` (what the fake worker makes)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + b"\x40\x80\xc0" * size for _ in range(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


class FakeWorker:
    """The decode worker's contract for a picture: it checks the upload and writes a 128 x 128 PNG to `thumb`."""

    def __init__(self) -> None:
        self.calls = 0

    def decode(self, path: Any, mime: str, thumb: Any = None, thumb_size: int = 128) -> None:
        self.calls += 1
        Path(thumb).write_bytes(png(thumb_size))

    def close(self) -> None:
        pass


def test_only_the_owner_sets_a_picture_and_what_is_served_is_a_safe_128_px_png() -> None:
    db = Database(":memory:")
    migrate(db.conn)
    tmp = Path(tempfile.mkdtemp())
    worker = FakeWorker()
    service = UploadService(db, tmp, worker=worker, janitor=False)  # type: ignore[arg-type]
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}','user','n',?),('other','user','o',?)",
            (now, now),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}','admin',?),('other','admin',?)",
            (now, now),
        )
        create_agent_rows(
            Tx(conn), actor_id=OWNER_ID, name="boing", display_name="boing", herdr_session="s"
        )
    project_service.create_project(
        db, slug="acme-map", key="AM", name="Acme Map", lead_id="boing", actor_id=OWNER_ID
    )

    def upload(data: bytes) -> Received:
        path = tmp / f"in-{hashlib.sha256(data).hexdigest()[:8]}"
        path.write_bytes(data)
        return Received(path, len(data), hashlib.sha256(data).hexdigest(), "a.png")

    def refused(
        who: Principal, data: bytes, kind: str = "project", name: str = "acme-map"
    ) -> ApiError:
        with pytest.raises(ApiError) as caught:
            precheck(service, who, OWNER_ID, kind, name)
            asyncio.run(set_image(service, who, OWNER_ID, kind, name, upload(data)))
        return caught.value

    def live() -> int:
        gone = db.query_one("SELECT COUNT(*) AS n FROM attachments WHERE deleted_at IS NULL")
        assert gone is not None
        return int(gone["n"])

    good = (
        b"\x89PNG\r\n\x1a\n" + b"x" * 100
    )  # the sniff reads only the magic bytes: the (fake) worker does the rest
    for kind, name in (("project", "acme-map"), ("agent", "boing")):
        # nobody but the owner: another admin, an agent key
        for who in (OTHER_ADMIN, AGENT):
            assert refused(who, good, kind, name).status == 403, (kind, who.id)
    # an SVG (script), a GIF and an empty file under a .png name, and a file over 1 MB: refused, nothing decoded or stored
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    assert refused(OWNER, svg).status == 415
    assert refused(OWNER, b"GIF89a" + b"x" * 50).status == 415
    assert refused(OWNER, b"").status == 400
    assert refused(OWNER, good + b"y" * limits.MAX_IMAGE_BYTES).status == 413
    assert worker.calls == 0 and live() == 0
    # a good file: set, and served to anyone signed in by the route's own handler with the safe headers
    served = {}
    for kind, name in (("project", "acme-map"), ("agent", "boing")):
        url = asyncio.run(set_image(service, OWNER, OWNER_ID, kind, name, upload(good)))
        assert url.startswith(f"/api/{kind}s/{name}/image?v=at_")
        row = current(service, kind, name)
        assert row is not None and row.mime == "image/png" and (row.width, row.height) == (128, 128)
        stranger = SimpleNamespace(headers={}, query_params={"v": row.id})
        reply = router._get(kind, name, stranger, AGENT, service)  # type: ignore[arg-type]
        body = b"".join(asyncio.run(_collect(reply)))
        served[kind] = reply
        assert reply.status_code == 200 and body == png(128)
        assert reply.headers["content-type"] == "image/png"
        assert reply.headers["content-disposition"].startswith("inline")
        assert reply.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in reply.headers["content-security-policy"]
        assert (
            reply.headers["etag"] == f'"{row.id}"'
        )  # the picture's id: it changes with the picture
        again = router._get(
            kind,
            name,
            SimpleNamespace(headers={"if-none-match": f'"{row.id}"'}, query_params={}),  # type: ignore[arg-type]
            AGENT,
            service,
        )
        assert again.status_code == 304
    # a replacement is a new URL and the old one is gone; the project JSON carries the URL
    second = asyncio.run(
        set_image(service, OWNER, OWNER_ID, "project", "acme-map", upload(good + b"z"))
    )
    assert second != url and live() == 2
    shown = project_out(db, Lookup(db), project_service.get_project(db, "acme-map"))
    assert shown.image_url == second
    # a picture is not an attachment: the ticket, chat and report binders and the attachment routes refuse its row (so no content can ever hold its file)
    row = current(service, "project", "acme-map")
    assert row is not None
    with pytest.raises(RichTextError):
        attachment_hook(db, OWNER_ID, None)(AttachmentRef("image", row.id, {}))
    with pytest.raises(ApiError) as caught:
        service.get_visible(row.id, OWNER)
    assert caught.value.status == 404
    with db.write() as conn:
        with pytest.raises(ApiError):
            bind(Tx(conn), "tk_000000000000", None, [row.id], OWNER)
    # an agent cannot remove it; the owner can; the file goes with the row (one audit row per set and per removal, by the owner)
    with pytest.raises(ApiError) as caught:
        remove_image(service, AGENT, OWNER_ID, "project", "acme-map")
    assert caught.value.status == 403
    # removing an AGENT takes its picture with it, in the same transaction
    with db.write() as conn:
        create_agent_rows(
            Tx(conn), actor_id=OWNER_ID, name="solo", display_name="solo", herdr_session="s"
        )
    asyncio.run(set_image(service, OWNER, OWNER_ID, "agent", "solo", upload(good + b"s")))
    solo = current(service, "agent", "solo")
    assert solo is not None
    remove_agent(db, None, actor=OWNER, name="solo")
    solo_row = db.query_one("SELECT deleted_at FROM attachments WHERE id = ?", (solo.id,))
    assert solo_row is not None and solo_row["deleted_at"] is not None
    assert remove_image(service, OWNER, OWNER_ID, "project", "acme-map") and remove_image(
        service, OWNER, OWNER_ID, "agent", "boing"
    )
    assert (
        live() == 0
        and current(service, "project", "acme-map") is None
        and not remove_image(service, OWNER, OWNER_ID, "agent", "boing")
    )
    # only the removed AGENT's file is left (its row is deleted; the janitor's orphan sweep takes the file)
    left = [f.name for f in tmp.rglob("at_*") if f.is_file()]
    assert left == [solo.storage_key.rsplit("/", 1)[-1]]
    audits = [
        dict(r)
        for r in db.query(
            "SELECT action, actor_id FROM audit_entries WHERE action IN ('projects.image','agents.image') ORDER BY id"
        )
    ]
    assert [a["action"] for a in audits] == [
        "projects.image",
        "agents.image",
        "projects.image",
        "agents.image",
        "projects.image",
        "agents.image",
    ]  # set, set, replace, solo set, remove, remove
    assert {a["actor_id"] for a in audits} == {OWNER_ID}


def test_an_agent_whose_name_starts_with_a_digit_has_its_picture_routes(tmp_path: Path) -> None:
    """CL-646: the picture routes had their own rule for an agent's name (a LETTER first, up to 64 characters, underscores) while the real rule is `[a-z0-9][a-z0-9-]{1,31}`: PUT, GET and
    DELETE of the picture of an agent named `7up-lead` answered 404 "Agent not found". The name check of the picture service and the upload gate's route match both take the real rule."""
    db = Database(":memory:")
    migrate(db.conn)
    tmp = tmp_path  # pytest's own temp folder: nothing is left behind
    service = UploadService(db, tmp, worker=FakeWorker(), janitor=False)  # type: ignore[arg-type]
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}','user','n',?)",
            (now,),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}','admin',?)",
            (now,),
        )
        for name in ("7up-lead", "x9"):
            create_agent_rows(
                Tx(conn), actor_id=OWNER_ID, name=name, display_name=name, herdr_session="s"
            )
    for name in ("7up-lead", "x9"):  # a digit first, and the shortest name the rule allows besides
        data = tmp / f"in-{name}.png"
        data.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 100)
        received = Received(
            data, data.stat().st_size, hashlib.sha256(data.read_bytes()).hexdigest(), "a.png"
        )
        precheck(
            service, OWNER, OWNER_ID, "agent", name
        )  # PUT: who and which, before a byte is read
        url = asyncio.run(set_image(service, OWNER, OWNER_ID, "agent", name, received))
        assert url.startswith(f"/api/agents/{name}/image?v=at_")  # PUT
        row = current(service, "agent", name)
        assert row is not None
        reply = router._get(
            "agent", name, SimpleNamespace(headers={}, query_params={"v": row.id}), AGENT, service
        )  # type: ignore[arg-type]
        assert reply.status_code == 200  # GET
        assert remove_image(service, OWNER, OWNER_ID, "agent", name)  # DELETE
        assert gate.is_image_request(
            {"method": "PUT", "path": f"/api/agents/{name}/image"}
        )  # the gate decides BEFORE a body byte is read
    # What the rule still refuses: a dash first, one character, 33 characters, an underscore. NO agent can have such a name (the real rule never lets one be made), so the picture SERVICE
    # answers 404 for a name that does not exist either way, old rule or new: that assertion does not tell old from new. The GATE's route match is the one that does: the old pattern
    # matched `a`, `a` * 33 and `snake_case` (and now refuses them), so the gate assertion below is the regression check; the service one pins the 404 an unknown name gets.
    for bad in ("-lead", "a", "a" * 33, "snake_case"):
        with pytest.raises(ApiError) as caught:
            precheck(service, OWNER, OWNER_ID, "agent", bad)
        assert caught.value.status == 404, bad
        assert not gate.is_image_request({"method": "PUT", "path": f"/api/agents/{bad}/image"}), bad


async def _collect(response: Any) -> list[bytes]:
    return [chunk async for chunk in response.body_iterator]
