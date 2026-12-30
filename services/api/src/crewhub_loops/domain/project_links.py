"""The links on a project's Overview (CL-546): a small list per project, a label and an http(s)
address.

Who changes them: the OWNER (a signed-in session; the route also demands the Origin) and the
project's OWN lead agent with its ordinary key. Nobody else: not another agent, not another lead,
not an admin-scope key, not a delegation, not a reader, not a host key. Every add, edit and remove
is ONE audit row (the actor, the project, the link and the address's host, never the whole
address)."""

import re
import sqlite3
from typing import Any
from urllib.parse import urlsplit

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, delegations, role_asks
from crewhub_loops.domain.agent_access import is_owner
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.textsafe import BAD_CHARS, has_key
from crewhub_loops.timeutil import now_iso

MAX_LINKS = 12
MAX_LABEL = 60
MAX_URL = 2000


def _invalid(field: str, message: str) -> ApiError:
    return ApiError("validation_error", message, {"field": field})


def clean_label(value: str) -> str:
    """Plain text, 1 to 60 characters, stored and shown as text: nothing renders it as markup."""
    label = " ".join(value.split())
    if not label or len(label) > MAX_LABEL:
        raise _invalid("label", f"The label is 1 to {MAX_LABEL} characters")
    if BAD_CHARS.search(label):
        raise _invalid("label", "The label holds a character that cannot be shown")
    if has_key(label):
        raise _invalid("label", "The label looks like a key; a link label is never a secret")
    return label


_SCHEME = re.compile(r"(https?)://", re.IGNORECASE)
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_IPV6 = re.compile(r"\[[0-9A-Fa-f:.]{2,45}\]")


def _reads_as_ipv4(host: str) -> bool:
    """A browser reads a host as an IPv4 number when its last label (a trailing dot is ignored)
    is all digits or a `0x` hex number: `2130706433`, `0x7f.1`, `0177.0.0.1`, `1.2.3.4.`."""
    last = host.removesuffix(".").split(".")[-1]
    return last.isdigit() or re.fullmatch(r"0[xX][0-9A-Fa-f]*", last) is not None


def _plain_ipv4(host: str) -> bool:
    """Exactly four decimal parts, each 0 to 255, no leading zero, no trailing dot: the only
    spelling a browser and a person read the same way."""
    parts = host.split(".")
    return len(parts) == 4 and all(
        p.isascii() and p.isdigit() and int(p) < 256 and (p == "0" or not p.startswith("0"))
        for p in parts
    )


def split_url(value: str) -> tuple[str, str]:
    """(the address as stored, its host as shown). http or https only, an absolute address with a
    host, at most 2000 characters, no login in it. A Tailscale name and a local address are
    allowed: that is the point.

    The host shown and audited must be the real destination, so the authority is read the way a
    browser reads it, strictly: a backslash (a browser takes it for a slash), a space, a tab, a
    line break or any control character anywhere is refused, the authority is what stands between
    `://` and the first `/`, `?` or `#`, and it must be a plain host name, an IPv4 address or an
    IPv6 address in brackets, with an optional numeric port. The scheme is stored in lower case."""
    if len(value) > MAX_URL or not value:
        raise _invalid("url", f"The address is 1 to {MAX_URL} characters")
    if "\\" in value or BAD_CHARS.search(value) or any(c.isspace() for c in value):
        raise _invalid(
            "url",
            "The address holds a backslash, a space or a character that cannot be in an address",
        )
    scheme = _SCHEME.match(value)
    if scheme is None:
        raise _invalid("url", "The address must start with http:// or https://")
    rest = value[scheme.end() :]
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if not authority:
        raise _invalid("url", "The address needs a host name")
    if "@" in authority:
        raise _invalid("url", "The address may not hold a login")
    bracketed = re.fullmatch(r"(\[[^\]]*\])(?::(.*))?", authority)
    if bracketed is not None:
        host, port = bracketed.group(1), bracketed.group(2)
    else:
        host, _, port = authority.partition(":")
        port = port if ":" in authority else None
    if not (_HOST.fullmatch(host) or _IPV6.fullmatch(host)):
        raise _invalid(
            "url", "The address has a host name that cannot be used (letters, digits, dots, dashes)"
        )
    if not host.startswith("[") and _reads_as_ipv4(host) and not _plain_ipv4(host):
        raise _invalid(
            "url",
            "The host is a number a browser reads differently; use four plain numbers",
        )
    if port is not None and not (port.isascii() and port.isdigit() and 0 < int(port) < 65536):
        raise _invalid("url", "The port in the address is not a number from 1 to 65535")
    if has_key(value):
        raise _invalid("url", "The address looks like it holds a key; a link is never a secret")
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - the standard parser must agree with the strict read above
    except ValueError:
        raise _invalid("url", "The address is not a valid web address") from None
    shown = host.lower() + ("" if port is None else f":{port}")
    if (
        parts.hostname is None
        or f"[{parts.hostname}]" != host.lower()
        and parts.hostname != host.lower()
    ):
        raise _invalid("url", "The address is not a valid web address")
    return value[: scheme.start(1)] + scheme.group(1).lower() + value[scheme.end(1) :], shown


def host_of(url: str) -> str:
    try:
        return split_url(url)[1]
    except ApiError:
        return ""


def link_out(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "label": row["label"],
        "url": row["url"],
        "host": host_of(row["url"]),
        "position": row["position"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }


def list_links(reader: Reader, slug: str) -> list[dict[str, Any]]:
    project = get_project(reader, slug)
    rows = reader.query(
        "SELECT * FROM project_links WHERE project_id = ? ORDER BY position, id", (project["id"],)
    )
    return [link_out(r) for r in rows]


def require_link_writer(
    reader: Reader, principal: Any, project: sqlite3.Row, owner_user_id: str
) -> None:
    """The owner's own session, or the key of the project's OWN lead. All else: the same refusal."""
    refused = ApiError(
        "forbidden", "Only the owner or the project's own lead may change its links", status=403
    )
    if getattr(principal, "kind", None) == "user":
        if principal.via == "session" and is_owner(reader, principal.id, owner_user_id):
            return
        raise refused
    if (
        getattr(principal, "kind", None) == "agent"
        and principal.via == "key"
        and principal.key_scope == "agent"  # an admin-scope key is never enough
        and principal.agent_role in (None, "lead")
        and principal.id == project["lead_id"]
    ):
        agent = reader.query_one(
            "SELECT disabled FROM agents WHERE principal_id = ?", (principal.id,)
        )
        if agent is not None and not agent["disabled"]:
            return
    raise refused


def _write(
    db: Database,
    bus: Bus | None,
    slug: str,
    principal: Any,
    owner_user_id: str,
    action: str,
    change: Any,
) -> dict[str, Any] | None:
    """The shared frame: the writer is checked in the transaction, the project must be active,
    `change(tx, project)` does the write and returns (link id, host, the link row or None, the
    count before, the count after); ONE audit row and ONE event follow."""
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        require_link_writer(tx, principal, project, owner_user_id)
        require_active_project(tx, str(project["id"]))
        link_id, host, row, before, after = change(tx, project)
        role_asks.ask(tx, principal.id, "project.links", str(project["id"]))
        audit.record(
            tx,
            actor_id=principal.id,
            action=action,
            target_id=str(project["id"]),
            outcome="ok",
            evidence={"project": slug, "linkId": link_id, "host": host},
        )
        delegations.emit(
            tx,
            "project.updated",
            actor_id=principal.id,
            project_id=str(project["id"]),
            payload={"changed": ["links"], "old": {"links": before}, "new": {"links": after}},
        )
        return None if row is None else link_out(row)


def add_link(
    db: Database,
    bus: Bus | None,
    slug: str,
    principal: Any,
    owner_user_id: str,
    label: str,
    url: str,
) -> dict[str, Any]:
    label = clean_label(label)
    address, host = split_url(url)

    def change(tx: Tx, project: sqlite3.Row) -> tuple[str, str, sqlite3.Row, int, int]:
        count = tx.query_one(
            "SELECT COUNT(*) AS n, COALESCE(MAX(position), 0) AS last FROM project_links"
            " WHERE project_id = ?",
            (project["id"],),
        )
        assert count is not None
        if count["n"] >= MAX_LINKS:
            raise ApiError(
                "conflict", f"A project can have {MAX_LINKS} links at most; remove one first"
            )
        link_id = new_id(PREFIXES["project_link"])
        tx.execute(
            "INSERT INTO project_links"
            " (id, project_id, label, url, position, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (link_id, project["id"], label, address, count["last"] + 1, principal.id, now_iso()),
        )
        row = tx.query_one("SELECT * FROM project_links WHERE id = ?", (link_id,))
        assert row is not None
        return link_id, host, row, count["n"], count["n"] + 1

    result = _write(db, bus, slug, principal, owner_user_id, "project.link.add", change)
    assert result is not None
    return result


def _find(tx: Tx, project: sqlite3.Row, link_id: str) -> sqlite3.Row:
    row = tx.query_one(
        "SELECT * FROM project_links WHERE id = ? AND project_id = ?", (link_id, project["id"])
    )
    if row is None:
        raise ApiError("not_found", "Link not found")
    return row


def edit_link(
    db: Database,
    bus: Bus | None,
    slug: str,
    link_id: str,
    principal: Any,
    owner_user_id: str,
    label: str | None,
    url: str | None,
) -> dict[str, Any]:
    new_label = None if label is None else clean_label(label)
    new_url = None if url is None else split_url(url)
    if new_label is None and new_url is None:
        raise _invalid("label", "Nothing to change")

    def change(tx: Tx, project: sqlite3.Row) -> tuple[str, str, sqlite3.Row, int, int]:
        old = _find(tx, project, link_id)
        address = old["url"] if new_url is None else new_url[0]
        tx.execute(
            "UPDATE project_links SET label = ?, url = ? WHERE id = ?",
            (old["label"] if new_label is None else new_label, address, link_id),
        )
        row = tx.query_one("SELECT * FROM project_links WHERE id = ?", (link_id,))
        assert row is not None
        n = tx.query_one(
            "SELECT COUNT(*) AS n FROM project_links WHERE project_id = ?", (project["id"],)
        )
        assert n is not None
        return link_id, host_of(address), row, n["n"], n["n"]

    result = _write(db, bus, slug, principal, owner_user_id, "project.link.edit", change)
    assert result is not None
    return result


def remove_link(
    db: Database, bus: Bus | None, slug: str, link_id: str, principal: Any, owner_user_id: str
) -> None:
    def change(tx: Tx, project: sqlite3.Row) -> tuple[str, str, None, int, int]:
        old = _find(tx, project, link_id)
        n = tx.query_one(
            "SELECT COUNT(*) AS n FROM project_links WHERE project_id = ?", (project["id"],)
        )
        assert n is not None
        tx.execute("DELETE FROM project_links WHERE id = ?", (link_id,))
        return link_id, host_of(old["url"]), None, n["n"], n["n"] - 1

    _write(db, bus, slug, principal, owner_user_id, "project.link.remove", change)
