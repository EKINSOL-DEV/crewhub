"""Upload limits (PLAN §0 Q12, §2a). Constants, so a test can monkeypatch one place."""

from crewhub_loops.uploads.decode_worker import (
    DECODE_RLIMIT_AS,
    DECODE_TIMEOUT,
    MAX_FRAMES,
    MAX_PIXELS,
)

MIB = 1 << 20
MAX_FILE_BYTES = 20 * MIB  # one file
MAX_REQUEST_BYTES = 21 * MIB  # the whole multipart body (file + boundaries + fields)
MAX_IMAGE_BYTES = (
    MIB  # CL-583/584: the picture an owner uploads as a project's icon or an agent's image
)
MAX_IMAGE_REQUEST_BYTES = MIB + 16 * 1024  # its whole multipart body
IMAGE_SIZE = 128  # the stored picture is a square of this many pixels
MAX_CONCURRENT = 2  # uploads in flight
MAX_IN_FLIGHT_BYTES = 42 * MIB  # reserved bytes of all uploads in flight
MAX_FIELDS = 4  # non-file parts
MAX_FIELD_BYTES = 1024
MIN_FREE_BYTES = 1 << 30  # below this: 507 disk_low
RATE_PER_HOUR = 200  # uploads per principal
# CL-856: the files of Intake requests, mostly from people outside the team
INTAKE_MAX_FILE_BYTES = 10 * MIB
INTAKE_MAX_REQUEST_BYTES = 11 * MIB  # its whole multipart body
INTAKE_RATE_PER_HOUR = 30  # uploads per person, counted apart from the ordinary ones
INTAKE_FILES_PER_MESSAGE = 10
INTAKE_BYTES_PER_PERSON = 500 * MIB  # loose and sent together
UNBOUND_TTL_SECONDS = 24 * 3600  # janitor: unbound drafts older than this are deleted
STALE_TMP_SECONDS = 3600  # janitor: `.tmp` files older than this are removed
JANITOR_INTERVAL_SECONDS = 3600
ASIDE_DAYS = 30  # CL-931: a file the database does not know is kept this long after it was moved
HELD_AGAIN_SECONDS = 7 * 24 * 3600  # CL-931: a stopped janitor says so again after this long
MAX_UNKNOWN_FILES = 10  # CL-931: more files without a row than this and the janitor stops
RETRY_AFTER_SECONDS = 5

__all__ = [
    "ASIDE_DAYS",
    "DECODE_RLIMIT_AS",
    "DECODE_TIMEOUT",
    "INTAKE_BYTES_PER_PERSON",
    "INTAKE_FILES_PER_MESSAGE",
    "INTAKE_MAX_FILE_BYTES",
    "INTAKE_MAX_REQUEST_BYTES",
    "INTAKE_RATE_PER_HOUR",
    "JANITOR_INTERVAL_SECONDS",
    "MAX_CONCURRENT",
    "HELD_AGAIN_SECONDS",
    "IMAGE_SIZE",
    "MAX_FIELDS",
    "MAX_FIELD_BYTES",
    "MAX_FILE_BYTES",
    "MAX_FRAMES",
    "MAX_IMAGE_BYTES",
    "MAX_IMAGE_REQUEST_BYTES",
    "MAX_IN_FLIGHT_BYTES",
    "MAX_PIXELS",
    "MAX_REQUEST_BYTES",
    "MAX_UNKNOWN_FILES",
    "MIB",
    "MIN_FREE_BYTES",
    "RATE_PER_HOUR",
    "RETRY_AFTER_SECONDS",
    "STALE_TMP_SECONDS",
    "UNBOUND_TTL_SECONDS",
]
