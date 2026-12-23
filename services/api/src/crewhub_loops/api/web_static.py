"""CL-297 S1: the API serves its own web build (read only), for the Mac app that has no nginx.

Enabled ONLY when `CHL_WEB_DIR` names a folder; unset, nothing here runs and the app is byte for
byte what it was (the Docker installs keep nginx). Two ASGI middlewares, installed by
`install_web`:

* `WebStatic` (innermost): answers GET and HEAD for every NON-`/api` path from the build folder,
  and refuses any other verb there (405). `/api` in any case or with leading slashes always goes
  on to the routes (`is_api_path`), so an API route, a plugin route and every guard win. Routes
  are not used for this (a catch-all route added at start would shadow the plugin routes the
  lifespan mounts later). What `nginx.conf` does is taken over: a file that exists is served; a
  missing `/assets/...`, icon, `favicon.ico` or `site.webmanifest` is a 404, never the SPA shell;
  anything else is `index.html` (the SPA fallback). The cache words are nginx's only for the
  icons, favicon.ico and the manifest (a day). Beyond nginx, the API sends: the hashed `/assets/`
  for a year and immutable, `index.html` and other files `no-cache` (revalidate), and
  `X-Content-Type-Options: nosniff` on every file it serves; `infra/nginx.conf` sends none of
  these three. Every HTML answer carries the framing allowance `FRAME_ANCESTORS` (L1: the page may
  be framed by itself and by a page on this computer, by nobody else).

* `BodyLimit` (outermost of the three guards): the request body caps nginx has today:
  `client_max_body_size` 1m for `/api/`, 21m for `/api/attachments` and `/api/attachments/...`,
  11m for `/api/intake/<project>/files`, 8k
  for `/api/setup/` and `/api/auth/`: 413 `payload_too_large`.

Confinement: the path is split into plain segments (no empty, `.`, `..`, NUL or backslash
segment), then WALKED from the resolved build folder with `lstat`: a symbolic link anywhere on the
way, a directory where a file is expected, or anything that is not a regular file answers as a
missing file. The final file is opened with `O_NOFOLLOW` and checked with `fstat`; the resolved
path must still lie under the build folder. No directory listing exists (a directory is not a
file: it falls to the SPA shell). A file over 32 MiB is not served.

NOT taken over from nginx: TLS, gzip (the conf sets none), range requests, the access log, and the
proxy timeouts of the event stream (uvicorn serves it directly).
"""

import email.utils
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple

import anyio
from fastapi import FastAPI, HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from crewhub_loops.api.errors import error_body
from crewhub_loops.api.security import is_api_path

MAX_FILE_BYTES = 32 * 1024 * 1024
# L1 (CrewHub World, chat): the web app may be framed by itself and by a page on this computer
# (the world's Chat panel frames loops' own chat), by nobody else. Said on every HTML answer, so
# a stricter policy later cannot close the frame by accident: it has to change this line (and the
# same line in `infra/nginx.conf`, which `tests/test_web_static.py` keeps in step). Only the HTML
# carries it: the policy of a page is the page's; the attachments keep their own CSP.
FRAME_ANCESTORS = "frame-ancestors 'self' http://127.0.0.1:* http://localhost:*"
ONE_YEAR = "public, max-age=31536000, immutable"
ONE_DAY = "public, max-age=86400"
REVALIDATE = "no-cache"
ICON_NAMES = frozenset(
    {
        "favicon.svg", "favicon-32.png", "apple-touch-icon.png", "icon-192.png",
        "icon-512.png", "icon-512-maskable.png", "favicon.ico", "site.webmanifest",
    }
)  # fmt: skip
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
    ".wasm": "application/wasm",
}


def _segments(path: str) -> list[str] | None:
    """The plain segments of a decoded path; None when anything in it could leave the folder."""
    if "\x00" in path or "\\" in path or not path.startswith("/"):
        return None
    parts = path.split("/")[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]  # one trailing slash: a directory, which is never listed
    if any(p in ("", ".", "..") for p in parts):
        return None
    return parts


# Never served, whatever the fallback: an escape, a symbolic link, a file too big.
REFUSED = "refused"


def _classify(parent: int, name: str) -> str | None:
    """Why an `open` of `name` under `parent` failed: a link is REFUSED, else it is not there."""
    try:
        return (
            REFUSED
            if stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
            else None
        )
    except OSError:
        return None


def find_file(root_fd: int, path: str) -> tuple[int, os.stat_result] | str | None:
    """(open descriptor, its stat) of the regular file `path` names under the web root.

    The walk is by DIRECTORY DESCRIPTORS: every segment is opened relative to the descriptor of
    the one before it (`dir_fd`): a directory with `O_NOFOLLOW | O_DIRECTORY`, the file with
    `O_NOFOLLOW | O_NONBLOCK`, then `fstat`-checked. A directory swapped for a link during the
    walk cannot be followed, a FIFO cannot block the open, nothing is resolved by name twice.
    Every descriptor opened here is closed on every road (`root_fd` is the caller's).
    None = there is none (the fallback rules decide); REFUSED = never serve it.
    """
    parts = _segments(path)
    if parts is None:
        return REFUSED
    if not parts:
        return None  # the root itself
    cloexec = getattr(os, "O_CLOEXEC", 0)
    parent = root_fd
    try:
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            flags = (
                os.O_RDONLY | os.O_NOFOLLOW | cloexec | (os.O_NONBLOCK if last else os.O_DIRECTORY)
            )
            try:
                fd = os.open(part, flags, dir_fd=parent)
            except OSError:
                return _classify(parent, part)
            if parent != root_fd:
                os.close(parent)
            parent = fd
        info = os.fstat(parent)
        if stat.S_ISDIR(info.st_mode):
            return None  # a directory is never listed
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            return REFUSED
        fd, parent = parent, root_fd  # handed over: the `finally` must not close it
        return fd, info
    finally:
        if parent != root_fd:
            os.close(parent)


class Loaded(NamedTuple):
    served: str  # the path whose bytes these are (`/index.html` for the SPA fallback)
    data: bytes
    mtime: float


def _read(root_fd: int, path: str) -> tuple[bytes, float] | str | None:
    """The bytes and mtime of the file, read and CLOSED here; None = none, REFUSED = never serve."""
    found = find_file(root_fd, path)
    if not isinstance(found, tuple):
        return found
    fd, info = found
    try:
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read(info.st_size), info.st_mtime
    finally:
        os.close(fd)


def load(root_fd: int, path: str) -> Loaded | None:
    """What to answer for `path`, in ONE call: lookup, read and close (no descriptor leaves it).

    None = a 404. A path that names no file falls back to `index.html` unless nginx's rules say
    404 (a missing `/assets/...`, icon, `favicon.ico` or `site.webmanifest`).
    """
    found = _read(root_fd, path)
    if isinstance(found, tuple):
        return Loaded(path, *found)
    if found == REFUSED:
        return None
    if path.startswith("/assets/") or path.rsplit("/", 1)[-1] in ICON_NAMES:
        return None
    shell = _read(root_fd, "/index.html")
    return Loaded("/index.html", *shell) if isinstance(shell, tuple) else None


def _cache_control(path: str, name: str) -> str:
    if path.startswith("/assets/"):
        return ONE_YEAR
    return ONE_DAY if name in ICON_NAMES else REVALIDATE


async def _respond(
    send: Send, status: int, headers: list[tuple[bytes, bytes]], body: bytes
) -> None:
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class WebStatic:
    def __init__(self, app: ASGIApp, root_fd: int) -> None:
        self.app = app
        self.root_fd = (
            root_fd  # the web folder, opened once at install (never a link), the base of every walk
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or is_api_path(path):
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        if method not in ("GET", "HEAD"):
            body = b"Method not allowed"
            await _respond(
                send,
                405,
                [
                    (b"allow", b"GET, HEAD"),
                    (b"content-type", b"text/plain"),
                    (b"content-length", str(len(body)).encode()),
                ],
                body,
            )
            return
        loaded = await anyio.to_thread.run_sync(load, self.root_fd, path)
        if loaded is None:
            await _respond(
                send,
                404,
                [(b"content-type", b"text/plain"), (b"content-length", b"9")],
                b"Not found",
            )
            return
        served, data = loaded.served, loaded.data
        suffix = os.path.splitext(served)[1].lower()
        etag = '"' + hashlib.sha256(data).hexdigest()[:24] + '"'
        headers = [
            (b"content-type", TYPES.get(suffix, "application/octet-stream").encode()),
            (b"cache-control", _cache_control(served, served.rsplit("/", 1)[-1]).encode()),
            (b"etag", etag.encode()),
            (b"last-modified", email.utils.formatdate(loaded.mtime, usegmt=True).encode()),
            (b"x-content-type-options", b"nosniff"),
        ]
        if suffix == ".html":
            headers.append((b"content-security-policy", FRAME_ANCESTORS.encode()))
        sent = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        if sent.get("if-none-match") == etag:
            await _respond(send, 304, headers, b"")
            return
        headers.append((b"content-length", str(len(data)).encode()))
        await _respond(send, 200, headers, b"" if method == "HEAD" else data)


def body_cap(path: str) -> int:
    """The `client_max_body_size` nginx applies to this path (`infra/nginx.conf`)."""
    normal = "/" + path.lstrip("/").lower()
    if normal == "/api/attachments" or normal.startswith("/api/attachments/"):
        return 21 * 1024 * 1024
    if re.fullmatch(r"/api/intake/[^/]+/files", normal):
        return 11 * 1024 * 1024
    if normal.startswith(("/api/setup/", "/api/auth/")):
        return 8 * 1024
    return 1024 * 1024


class BodyLimit:
    """413 `payload_too_large` over the cap. A declared length is refused at once.

    A body that streams past the cap (chunked, or a lying length) raises a FastAPI
    `HTTPException(413)` from the body read: FastAPI keeps that status (any other exception there
    becomes a 400) and the app's own handler writes the usual error envelope.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cap = body_cap(scope.get("path", ""))
        declared = next((v for k, v in scope["headers"] if k == b"content-length"), None)
        try:
            too_big = declared is not None and int(declared) > cap
        except ValueError:
            too_big = False  # a bad length is the handler's 400, as before
        if too_big:
            body = json.dumps(
                error_body("payload_too_large", f"The request body is limited to {cap} bytes")
            ).encode()
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"private, no-store"),
            ]
            await _respond(send, 413, headers, body)
            return
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > cap:
                    raise HTTPException(413, f"The request body is limited to {cap} bytes")
            return message

        await self.app(scope, counted, send)


def _open_root(web_dir: Path) -> int:
    """The web folder as a directory descriptor, opened ONCE, the base of every later walk.

    A symbolic link as its LAST component is refused; a link in an ancestor is fine (macOS has
    /var -> /private/var).
    """
    try:
        return os.open(
            web_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        )
    except OSError as exc:
        raise ValueError(
            f"CHL_WEB_DIR {str(web_dir)!r} is not a real folder"
            f" (a link or a missing path is refused): {exc.strerror}"
        ) from None


def install_web(app: FastAPI, web_dir: Path | None) -> None:
    """Mount the web build and the body caps when `web_dir` is set; nothing otherwise.

    The folder must hold an `index.html`, else the start is refused.
    """
    from starlette.middleware import Middleware

    if web_dir is None or web_dir == Path():
        return
    root_fd = _open_root(web_dir)
    found = find_file(root_fd, "/index.html")
    if not isinstance(found, tuple):
        os.close(root_fd)
        raise ValueError(f"CHL_WEB_DIR {str(web_dir)!r} has no index.html (a regular file)")
    os.close(found[0])
    app.user_middleware.append(
        Middleware(WebStatic, root_fd=root_fd)
    )  # innermost: after every guard
    app.add_middleware(
        BodyLimit
    )  # outside the guards: an oversized body is refused before anything reads it
