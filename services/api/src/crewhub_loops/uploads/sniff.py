"""Content sniffing by magic bytes and filename cleaning (PLAN §2a). The client's declared
content type is never used: the sniffed type wins."""

import json
import re
import unicodedata
from codecs import getincrementaldecoder
from pathlib import Path

IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
OCTET = "application/octet-stream"
# CL-856: what a request in Intake may carry: pictures, PDF and plain text. No archive, and nothing
# that could not be recognized (markup, programs).
INTAKE_MIMES = IMAGE_MIMES | {
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
}
_HEAD = 8192
_MARKUP = re.compile(rb"<\s*(!doctype|html|svg|script|\?xml|iframe|object|embed|body|head)", re.I)
_BAD_TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sniff_magic(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "application/zip"
    return None


def _utf8_text(path: Path) -> bool:
    """The whole file is UTF-8 text: no NUL or control characters other than tab/CR/LF."""
    decoder = getincrementaldecoder("utf-8")()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 16):
            try:
                text = decoder.decode(chunk)
            except UnicodeDecodeError:
                return False
            if _BAD_TEXT_CONTROL.search(text):
                return False
    try:
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def sniff_file(path: Path, filename: str) -> str:
    """The stored mime type of the file at `path`.

    png/jpeg/gif/webp/pdf/zip by signature; UTF-8 text as `text/plain`, `text/markdown`,
    `text/csv` or `application/json` (by extension, JSON only when it parses); everything else,
    including SVG, HTML and XML (markup that a browser would execute), `application/octet-stream`.
    """
    with path.open("rb") as fh:
        head = fh.read(_HEAD)
    magic = sniff_magic(head)
    if magic is not None:
        return magic
    if not head:
        return OCTET
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<") or _MARKUP.search(head):
        return OCTET
    if not _utf8_text(path):
        return OCTET
    ext = Path(filename).suffix.lower()
    if ext == ".md":
        return "text/markdown"
    if ext == ".csv":
        return "text/csv"
    if ext == ".json" or stripped.startswith((b"{", b"[")):
        try:
            json.loads(path.read_bytes().decode("utf-8-sig"))
        except ValueError:
            return "text/plain"
        return "application/json"
    return "text/plain"


def clean_filename(raw: str | None) -> str:
    """Basename, NFC, no control/format characters or `/\\`, at most 200 characters."""
    name = unicodedata.normalize("NFC", raw or "")
    name = re.split(r"[/\\]", name)[-1]
    name = "".join(c for c in name if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co"))
    name = name.strip()
    return "file" if name.strip(". ") == "" else name[:200]
