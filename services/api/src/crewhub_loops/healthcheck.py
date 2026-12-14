"""Container healthcheck: `GET /api/health` over TCP *and* the Unix socket; exit 0 only when both
answer 200 with `ok: true` and every probe of `checks` true (db, uploads, socket, tcp). Object
entries of `checks` (`laneWatch`) are information: a silent watcher never restarts the API."""

import http.client
import json
import socket
import sys
from pathlib import Path

from crewhub_loops.settings import Settings

TIMEOUT = 3.0


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


# `http.client` follows no redirects and reads no proxy environment: only a direct 200 with
# `{"ok": true}` from the listener itself is healthy.
def _healthy(conn: http.client.HTTPConnection) -> bool:
    try:
        # `Host: localhost` is on the allowlist in every deployment.
        conn.request("GET", "/api/health", headers={"Host": "localhost"})
        response = conn.getresponse()
        body = json.loads(response.read(65536))
        if response.status != 200 or not isinstance(body, dict) or body.get("ok") is not True:
            return False
        checks = body.get("checks", {})
        # the probes are booleans and all must be true; an object or null is information
        if not isinstance(checks, dict):
            return False
        # every probe true; `laneWatch` (an object, or null) is information, not a probe
        return all(v is True for k, v in checks.items() if k != "laneWatch")
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def check_tcp(port: int, host: str = "127.0.0.1", timeout: float = TIMEOUT) -> bool:
    return _healthy(http.client.HTTPConnection(host, port, timeout=timeout))


def check_unix(path: Path | str, timeout: float = TIMEOUT) -> bool:
    return _healthy(_UnixConnection(str(path), timeout))


def check(settings: Settings, timeout: float = TIMEOUT) -> bool:
    return check_tcp(settings.port, timeout=timeout) and check_unix(
        settings.socket_path, timeout=timeout
    )


def main() -> int:
    return 0 if check(Settings()) else 1


if __name__ == "__main__":
    sys.exit(main())
