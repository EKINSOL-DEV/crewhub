"""CL-583 / CL-584: the picture of a project (its icon) and of an agent (instead of the letter):
ONE road.

Only the OWNER's own signed-in session writes it (`require_owner`, the same gate as the permission
mode: an agent key, an admin agent, another admin and a delegation are refused). The upload is a
PNG, a JPEG or a WebP of at most 1 MB,
recognised by its first bytes (never by its name or declared type: an SVG, which can carry script,
and everything else is refused with one sentence). The picture itself is never trusted: the decode
worker (Pillow, in its own
limited process, every frame) checks it and writes the stored picture: the first frame, turned
upright, cropped to a centred square, 128 x 128 pixels, a PNG made from the pixels alone (no EXIF,
no text, no profile).

It is stored like any upload (an `attachments` row, bound at once so the janitor keeps it, the
file in the uploads store under a server-made key) and the owning row points at it
(`projects.image_id`, `agents.image_id`). A change or a
removal soft-deletes the old row and removes its file, by its own id, in the same step; ONE audit
row (`projects.image` / `agents.image`: the operation and the image id) is written in the write's
own transaction."""

import os
from pathlib import Path
from typing import Any

import anyio

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.contracts.images import image_url
from crewhub_loops.domain import audit, delegations, role_asks
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row
from crewhub_loops.ids import PREFIXES, PRINCIPAL_ID_RE, PROJECT_SLUG_RE, new_id
from crewhub_loops.timeutil import now_iso, utcnow
from crewhub_loops.uploads import limits, store
from crewhub_loops.uploads.decode_worker import DecodeRefusedError
from crewhub_loops.uploads.intake import Received
from crewhub_loops.uploads.service import AttachmentRow, UploadService
from crewhub_loops.uploads.sniff import sniff_magic

ACCEPTED = frozenset({"image/png", "image/jpeg", "image/webp"})
REFUSED_SENTENCE = "Send a PNG, JPEG or WebP image of at most 1 MB (no SVG)"
_PNG_HEAD = b"\x89PNG\r\n\x1a\n"
KINDS = ("project", "agent")


def check_name(kind: str, name: str) -> None:
    # CL-646: an agent's name is the one rule of `ids` (a digit may come first), as everywhere
    pattern = PROJECT_SLUG_RE if kind == "project" else PRINCIPAL_ID_RE
    if kind not in KINDS or not pattern.fullmatch(name):
        raise ApiError("not_found", "Project not found" if kind == "project" else "Agent not found")


def _entity(reader: Reader, kind: str, name: str) -> tuple[str, str | None, bool]:
    """(the owning row's id, its current image id, archived) or 404."""
    check_name(kind, name)
    if kind == "project":
        row = reader.query_one(
            "SELECT id, image_id, archived_at FROM projects WHERE slug = ?", (name,)
        )
        if row is None:
            raise ApiError("not_found", "Project not found")
        return str(row["id"]), row["image_id"], row["archived_at"] is not None
    row = reader.query_one(
        "SELECT principal_id, image_id FROM agents WHERE principal_id = ?", (name,)
    )
    if row is None:
        raise ApiError("not_found", "Agent not found")
    return str(row["principal_id"]), row["image_id"], False


def current(service: UploadService, kind: str, name: str) -> AttachmentRow | None:
    """The stored picture of the project or agent, or None: nothing set, or its row gone."""
    _, image_id, _ = _entity(service.db, kind, name)
    if image_id is None:
        return None
    return service.get(str(image_id), images=True)


def precheck(
    service: UploadService, principal: Principal, owner_user_id: str, kind: str, name: str
) -> None:
    """Before a byte of the body is read: who and which. The write checks both again inside its
    transaction."""
    require_owner(service.db, principal.id, owner_user_id)
    _, _, archived = _entity(service.db, kind, name)
    if archived:
        raise ApiError("project_archived", "This project is archived")


def _png_ok(path: Path) -> tuple[int, str] | None:
    """(size, sha256) of the worker's output when it is a PNG of exactly IMAGE_SIZE x IMAGE_SIZE
    and small; else None."""
    import hashlib

    try:
        data = path.read_bytes()
    except OSError:
        return None
    n = limits.IMAGE_SIZE
    if len(data) > 256 * 1024 or not data.startswith(_PNG_HEAD) or data[12:16] != b"IHDR":
        return None
    if int.from_bytes(data[16:20], "big") != n or int.from_bytes(data[20:24], "big") != n:
        return None
    return len(data), hashlib.sha256(data).hexdigest()


async def set_image(
    service: UploadService,
    principal: Principal,
    owner_user_id: str,
    kind: str,
    name: str,
    received: Received,
) -> str:
    """Make and store the picture from the upload in `received`, point the project or agent at it,
    remove the old one. Always consumes `received.tmp`. Returns the new URL."""
    out: Path | None = None
    try:
        if received.size == 0:
            raise ApiError("validation_error", "The file is empty")
        if received.size > limits.MAX_IMAGE_BYTES:
            raise ApiError("payload_too_large", "The image is over 1 MB")
        mime = sniff_magic(await anyio.to_thread.run_sync(_head, received.tmp))
        if mime not in ACCEPTED:
            raise ApiError("unsupported_media_type", REFUSED_SENTENCE)
        fd, out = store.open_tmp(service.root)
        os.close(fd)
        try:
            await anyio.to_thread.run_sync(
                lambda: service.worker.decode(
                    received.tmp, mime, thumb=out, thumb_size=limits.IMAGE_SIZE
                )
            )
        except DecodeRefusedError as exc:
            if exc.reason == "cannot_bound":
                raise ApiError(
                    "image_check_unavailable",
                    "Images cannot be checked on this system, so they cannot be uploaded here",
                ) from None
            if exc.reason == "worker_unavailable":
                raise ApiError("internal_error", "Image decoding is unavailable") from None
            raise ApiError(
                "unsupported_media_type", "The image was refused", {"reason": exc.reason}
            ) from None
        made = await anyio.to_thread.run_sync(_png_ok, out)
        if made is None:
            raise ApiError(
                "unsupported_media_type", "The image was refused", {"reason": "undecodable"}
            )
        size, digest = made
        at_id = new_id(PREFIXES["attachment"])
        now = utcnow()
        key = store.storage_key(at_id, now)
        final = out

        def replace() -> None:
            old_key = _swap(
                service, principal, owner_user_id, kind, name, at_id, key, final, size, digest
            )
            if old_key is not None:
                store.remove(service.root, old_key)

        with anyio.CancelScope(shield=True):
            out = None  # commit_file now owns the temporary file, even after cancellation
            await service.commit_file(final, replace)
        return image_url(kind, name, at_id) or ""
    finally:
        store.discard(received.tmp)
        if out is not None:
            store.discard(out)


def _head(path: Path) -> bytes:
    with path.open("rb") as fh:
        return fh.read(16)


def _point_at(tx: Tx, kind: str, ident: str, image_id: str | None) -> None:
    if kind == "project":
        tx.execute("UPDATE projects SET image_id = ? WHERE id = ?", (image_id, ident))
        return
    with authorize(tx, IDENTITY, one_row("agents", UPDATE, ident, "image_id")):
        tx.execute("UPDATE agents SET image_id = ? WHERE principal_id = ?", (image_id, ident))


def _swap(
    service: UploadService,
    principal: Principal,
    owner_user_id: str,
    kind: str,
    name: str,
    at_id: str,
    key: str,
    tmp: Path,
    size: int,
    digest: str,
) -> str | None:
    final = store.commit(service.root, tmp, key)
    try:
        with write_tx(service.db, None) as tx:
            require_owner(tx, principal.id, owner_user_id)  # again, in the transaction that writes
            ident, old_id, archived = _entity(tx, kind, name)
            if archived:
                raise ApiError("project_archived", "This project is archived")
            if kind == "project":
                role_asks.ask(tx, principal.id, "project.image", ident)
            now = now_iso()
            tx.execute(
                "INSERT INTO attachments (id, uploader_id, filename, mime, size, sha256,"
                " width, height, storage_key, created_at, bound_at, purpose)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,'entity-image')",
                (
                    at_id,
                    principal.id,
                    "image.png",
                    "image/png",
                    size,
                    digest,
                    limits.IMAGE_SIZE,
                    limits.IMAGE_SIZE,
                    key,
                    now,
                    now,
                ),
            )
            _point_at(tx, kind, ident, at_id)
            old_key = _retire(tx, old_id, now)
            _record(tx, principal, kind, ident, "set", at_id)
            return old_key
    except BaseException:
        store.discard(final)
        raise


def _retire(tx: Any, image_id: Any, now: str) -> str | None:
    """Soft-delete the old picture's row; its storage key (the file is removed after the commit),
    or None."""
    if image_id is None:
        return None
    row = tx.query_one(
        "SELECT storage_key FROM attachments WHERE id = ? AND deleted_at IS NULL", (image_id,)
    )
    tx.execute(
        "UPDATE attachments SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL", (now, image_id)
    )
    return None if row is None else str(row["storage_key"])


def _record(tx: Any, principal: Principal, kind: str, ident: str, op: str, image_id: str) -> None:
    audit.record(
        tx,
        actor_id=principal.id,
        action="projects.image" if kind == "project" else "agents.image",
        target_id=ident,
        evidence={"op": op, "imageId": image_id},
        outcome="set" if op == "set" else "removed",
    )
    if kind == "agent":
        delegations.emit(tx, "agent.updated", actor_id=principal.id, payload={"agentId": ident})


def remove_image(
    service: UploadService, principal: Principal, owner_user_id: str, kind: str, name: str
) -> bool:
    """Clear the pointer, soft-delete the row and remove the stored file by its own id, with one
    audit row. False when there was none (nothing written)."""
    with write_tx(service.db, None) as tx:
        require_owner(tx, principal.id, owner_user_id)
        ident, old_id, archived = _entity(tx, kind, name)
        if archived:
            raise ApiError("project_archived", "This project is archived")
        if old_id is None:
            return False
        if kind == "project":
            role_asks.ask(tx, principal.id, "project.image", ident)
        _point_at(tx, kind, ident, None)
        old_key = _retire(tx, old_id, now_iso())
        _record(tx, principal, kind, ident, "remove", str(old_id))
    if old_key is not None:
        store.remove(service.root, old_key)
    return True
