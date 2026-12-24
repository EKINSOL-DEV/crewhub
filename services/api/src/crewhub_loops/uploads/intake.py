"""Streaming multipart intake: exactly one `file` part goes to a new temp file, counted as it
arrives; a few small fields are kept. No Starlette form parsing, so nothing spools elsewhere."""

import hashlib
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import anyio
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from crewhub_loops.api.errors import ApiError
from crewhub_loops.fault_record import outside
from crewhub_loops.uploads import limits, store
from crewhub_loops.uploads.gate import BodyOverLimitError

FILE_FIELD = "file"


@dataclass
class Received:
    tmp: Path
    size: int
    sha256: str
    filename: str
    fields: dict[str, str] = field(default_factory=dict)


class _Sink:
    """Callback state of one parse. Raises `ApiError` straight out of `parser.write`."""

    def __init__(self, root: Path, max_file_bytes: int = limits.MAX_FILE_BYTES) -> None:
        self.root = root
        self.max_file_bytes = max_file_bytes
        self.fd: int | None = None
        self.tmp: Path | None = None
        self.size = 0
        self.digest = hashlib.sha256()
        self.filename = ""
        self.files = 0
        self.fields: dict[str, str] = {}
        self.field_count = 0
        self._headers: dict[bytes, bytes] = {}
        self._name = b""
        self._value = b""
        self._field_name: str | None = None  # the current part is a field with this name
        self._field_buf = bytearray()
        self._in_file = False
        self.ended = False  # the closing boundary was seen

    # -- callbacks -----------------------------------------------------------------------------
    def on_part_begin(self) -> None:
        self._headers = {}
        self._name = self._value = b""

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._name += data[start:end]

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]

    def on_header_end(self) -> None:
        self._headers[self._name.lower()] = self._value
        self._name = self._value = b""

    def on_headers_finished(self) -> None:
        disposition = self._headers.get(b"content-disposition")
        if disposition is None:
            raise ApiError("validation_error", "A part has no Content-Disposition")
        kind, params = parse_options_header(disposition)
        name = params.get(b"name")
        if kind != b"form-data" or name is None:
            raise ApiError("validation_error", "A part has no field name")
        if params.get(b"filename") is not None:
            self._begin_file(name.decode("utf-8", "replace"), params[b"filename"])
        else:
            self.field_count += 1
            if self.field_count > limits.MAX_FIELDS:
                raise ApiError("validation_error", f"More than {limits.MAX_FIELDS} fields")
            self._field_name = name.decode("utf-8", "replace")[:64]
            self._field_buf = bytearray()

    def _begin_file(self, name: str, filename: bytes) -> None:
        if name != FILE_FIELD:
            raise ApiError("validation_error", "The file part must be named 'file'")
        self.files += 1
        if self.files > 1:
            raise ApiError("validation_error", "Exactly one file part is allowed")
        self.filename = filename.decode("utf-8", "replace")
        self.fd, self.tmp = store.open_tmp(self.root)
        self._in_file = True

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        chunk = data[start:end]
        if self._in_file:
            assert self.fd is not None
            self.size += len(chunk)
            if self.size > self.max_file_bytes:
                raise ApiError(
                    "payload_too_large",
                    "File over 20 MiB"
                    if self.max_file_bytes == limits.MAX_FILE_BYTES
                    else "File over 10 MiB"
                    if self.max_file_bytes == limits.INTAKE_MAX_FILE_BYTES
                    else "The image is over 1 MB",
                )
            self.digest.update(chunk)
            outside()
            view = memoryview(chunk)
            while view:
                view = view[os.write(self.fd, view) :]
        elif self._field_name is not None:
            self._field_buf += chunk
            if len(self._field_buf) > limits.MAX_FIELD_BYTES:
                raise ApiError("validation_error", "A field is over 1 KiB")

    def on_part_end(self) -> None:
        if self._in_file:
            self._in_file = False
        elif self._field_name is not None:
            try:
                self.fields[self._field_name] = self._field_buf.decode("utf-8")
            except UnicodeDecodeError:
                raise ApiError("validation_error", "A field is not UTF-8") from None
            self._field_name = None

    def on_end(self) -> None:
        self.ended = True

    # -- lifecycle -----------------------------------------------------------------------------
    def close_fd(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def abort(self) -> None:
        self.close_fd()
        if self.tmp is not None:
            store.discard(self.tmp)


async def receive_upload(
    stream: AsyncIterator[bytes],
    boundary: bytes,
    root: Path,
    max_file_bytes: int = limits.MAX_FILE_BYTES,
) -> Received:
    """Parse the body into a temp file. On ANY failure (overflow, malformed, cancel, client
    gone) the temp file is closed and removed before the exception leaves."""
    sink = _Sink(root, max_file_bytes)
    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": sink.on_part_begin,
            "on_header_field": sink.on_header_field,
            "on_header_value": sink.on_header_value,
            "on_header_end": sink.on_header_end,
            "on_headers_finished": sink.on_headers_finished,
            "on_part_data": sink.on_part_data,
            "on_part_end": sink.on_part_end,
            "on_end": sink.on_end,
        },
    )
    try:
        try:
            async for chunk in stream:
                parser.write(chunk)
            parser.finalize()
        except MultipartParseError:
            raise ApiError("validation_error", "Malformed multipart body") from None
        except BodyOverLimitError:
            raise ApiError("payload_too_large", "Request body over 21 MiB") from None
        if not sink.ended:
            raise ApiError("validation_error", "Malformed multipart body")
        if sink.files != 1 or sink.tmp is None:
            raise ApiError("validation_error", "Exactly one file part is required")
        if sink.fd is not None:
            await anyio.to_thread.run_sync(os.fsync, sink.fd)
        sink.close_fd()
    except BaseException:  # includes cancellation: nothing is left in `.tmp`
        sink.abort()
        raise
    return Received(sink.tmp, sink.size, sink.digest.hexdigest(), sink.filename, sink.fields)
