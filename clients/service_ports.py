"""CL-536 slice 3: the ports of the crewhub SERVICE, and the ONE guard that judges them.

The service listens on two loopback ports: the MAIN port (the API and the web) and the SHARING port (the listener behind
`tailscale serve`, plan section 6a). The sharing port is DERIVED: always main + 1, never chosen separately. `ports_ok(main)`
judges the POLICY for BOTH, in one place, for every caller (install, a port change, `service start`, and the owner enabling
sharing later):

- both inside 1024..65535;
- neither in FORBIDDEN: 8090 to 8099 (the deployed container stack, its range and the port BRIEFING.md calls taken), 9443 (its
  Tailscale entry), 8351 and 8551 (the smoke's). So `--port 8089` and `--port 8090` are refused (their sharing ports are 8090 and
  8091) and so is `9442`;
- neither is a port an existing `tailscale serve` mapping listens on or targets (read-only `tailscale serve status --json`); if
  Tailscale is installed but its mapping cannot be read, that is a refusal (fail closed), not a pass. A mapping that targets the
  SHARING port is the owner's own sharing set up by the person (plan 6a) and is allowed when `allow_sharing_target` is set (a start
  of an installed service); at install and at a port change it is not;
- nobody is listening: `bind="both"` (nothing runs yet: install, port change, start) judges both ports; `bind="sharing"` (the owner
  enables sharing while the API runs) judges ONLY the new port, because the main port is the API's own; `bind="none"` skips it.
  HOW it is judged (`in_use`): where the system can list listening sockets (Linux `/proc/net/tcp*`, macOS `netstat -an -p tcp`) that
  list is read, which sees a wildcard listener, an IPv6-only listener and another user's listener and does not mistake a TIME_WAIT
  connection (the previous run's) for a listener. Plus, always, a connect probe on 127.0.0.1 and ::1. Only where there is no list is
  a trial BIND used, WITHOUT SO_REUSEADDR (on BSD/macOS, with SO_REUSEADDR a bind of 127.0.0.1:p succeeds while 0.0.0.0:p listens),
  on 127.0.0.1, 0.0.0.0 and, where IPv6 exists, ::1 and ::.
  WHY not a bind trial everywhere (a deviation from the plain reading, for the outside review to judge): without SO_REUSEADDR a bind fails while the
  previous run's closed connections sit in TIME_WAIT, so every `service restart` would be refused for about a minute; with it, BSD/macOS
  accepts a bind next to a wildcard listener. The list of listening sockets has neither fault. FAIL CLOSED: when the system lists sockets
  but the list cannot be read or understood (an unknown format, a failing /proc read) the guard refuses. On macOS only,
  netstat can report success with zero bytes on both streams. Require successful strict binds then, allowing up to 75 s
  for the previous connections to expire across both ports. An empty answer never proves a port is free.

The default main port is 8420 (sharing 8421). Standard library only: this file is copied beside the launcher.
"""

from __future__ import annotations


import errno
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable

DEFAULT_MAIN = 8420
# A client that leaves its end open can keep the port in FIN_WAIT_2 for a full
# minute on macOS. Leave room for it to clear before launchd retries the job.
MAC_PORT_WAIT_S = 75
# Keep this list in step with the operator's smoke guard, if one exists.
FORBIDDEN = frozenset({*range(8090, 8100), 8351, 8551, 9443})
LOW, HIGH = 1024, 65535


class ServeUnreadable(RuntimeError):
    """Tailscale is installed but its Serve mapping could not be read."""


class ListenUnreadable(RuntimeError):
    """The system lists listening sockets but that list could not be read or understood: the guard refuses (fail closed)."""


def sharing_port(main: int) -> int:
    return main + 1


def policy_problems(main: int) -> list[str]:
    """The pure part: the policy for both ports, with no I/O."""
    if not isinstance(main, int) or isinstance(main, bool):
        return ["the port is not a number"]
    problems = []
    for name, port in (("main", main), ("sharing", sharing_port(main))):
        if not LOW <= port <= HIGH:
            problems.append(f"the {name} port {port} is outside {LOW}..{HIGH}")
        elif port in FORBIDDEN:
            problems.append(
                f"the {name} port {port} is reserved (the deployed stack's range or entry, or the smoke's)"
                + (f"; it is the sharing port of main port {main}" if name == "sharing" else "")
            )
    return problems


def _ports_in(text: str) -> set[int]:
    return {int(m) for m in re.findall(r":(\d{2,5})(?!\d)", text) if LOW <= int(m) <= HIGH}


def serve_mapping_ports(run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> set[int]:
    """Every port the existing Tailscale Serve mapping listens on or points at. Empty when Tailscale is not installed."""
    tailscale = shutil.which("tailscale")
    if tailscale is None:
        return set()
    try:
        done = run([tailscale, "serve", "status", "--json"], capture_output=True, text=True, timeout=10, check=False)
        data = json.loads(done.stdout or "null")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise ServeUnreadable("tailscale is installed but `tailscale serve status` could not be read") from None
    if done.returncode != 0 or not isinstance(data, dict):
        raise ServeUnreadable("tailscale is installed but `tailscale serve status` did not answer: start Tailscale, or remove it")
    ports: set[int] = set()
    for key, entry in (data.get("TCP") or {}).items():
        if str(key).isdigit():
            ports.add(int(key))
        if isinstance(entry, dict):
            ports |= _ports_in(str(entry.get("TCPForward", "")))
    for host, entry in (data.get("Web") or {}).items():
        ports |= _ports_in(str(host))
        for handler in ((entry or {}).get("Handlers") or {}).values():
            if isinstance(handler, dict):
                ports |= _ports_in(str(handler.get("Proxy", "")))
    return ports


def _listening_from_proc() -> set[int] | None:
    """Linux: `/proc/net/tcp` and `/proc/net/tcp6`. A missing file is no list (tcp6 may not exist); a file that is there but has no
    proper header, no rows it can parse, or cannot be read is ListenUnreadable: fail closed, never an empty set by mistake."""
    ports: set[int] = set()
    seen = False
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(name) as handle:
                lines = handle.read().splitlines()
        except FileNotFoundError:
            continue
        except OSError:
            raise ListenUnreadable(f"the list of listening sockets ({name}) could not be read") from None
        seen = True
        head = lines[0].split() if lines else []
        if head[:2] != ["sl", "local_address"] or "st" not in head:  # tcp says rem_address, tcp6 remote_address
            raise ListenUnreadable(f"the list of listening sockets ({name}) has no header: it cannot be trusted")
        for line in lines[1:]:
            cols = line.split()
            try:
                if len(cols) < 4 or ":" not in cols[1] or len(cols[3]) != 2:
                    raise ValueError
                port, state = int(cols[1].rsplit(":", 1)[1], 16), int(cols[3], 16)
            except ValueError:
                raise ListenUnreadable(f"a row of {name} could not be understood") from None
            if state == 0x0A:  # TCP_LISTEN
                ports.add(port)
    return ports if seen else None


def _listening_from_netstat(run: Callable[..., subprocess.CompletedProcess[str]] | None = None) -> set[int] | None:
    """A silent success on macOS means no list, never an empty set of listeners.
    Any failure, timeout or malformed response is a refusal."""
    # The LaunchAgent's PATH omits /usr/sbin. A bind trial would mistake this server's TIME_WAIT
    # connections for a live listener. Always use the system binary on macOS, failing closed.
    netstat = "/usr/sbin/netstat" if sys.platform == "darwin" else shutil.which("netstat")
    if netstat is None:
        return None
    try:
        done = (run or subprocess.run)([netstat, "-an", "-p", "tcp"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise ListenUnreadable("netstat could not be run to list the listening sockets") from None
    if sys.platform == "darwin" and done.returncode == 0 and done.stdout == done.stderr == "":
        return None
    lines = done.stdout.splitlines()
    if done.returncode != 0 or (sys.platform == "darwin" and done.stderr) or not any(line.startswith("Proto") and "Local Address" in line for line in lines):
        raise ListenUnreadable("netstat did not print a list of sockets that can be understood")
    ports: set[int] = set()
    for line in lines:
        if line.startswith("tcp"):
            cols = line.split()
            m = re.search(r"[.:](\d+)$", cols[3]) if len(cols) >= 6 else None
            if m is None:
                raise ListenUnreadable("a row of netstat could not be understood")
            if cols[-1] == "LISTEN":
                ports.add(int(m.group(1)))
    return ports


def listening_ports() -> set[int] | None:
    """Every TCP port something listens on, as the system lists them; None when this system gives no list."""
    if sys.platform.startswith("linux"):
        return _listening_from_proc()
    return _listening_from_netstat()


def _time_left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ListenUnreadable(f"netstat gave no output and the ports could not be confirmed free within {MAC_PORT_WAIT_S} seconds")
    return remaining


def _probe(port: int, *, deadline: float | None = None) -> bool:
    """True if something answers on the loopback (v4 or v6) at `port`."""
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            if deadline is not None:
                raise
            continue
        try:
            sock.settimeout(1 if deadline is None else min(1, _time_left(deadline)))
            result = sock.connect_ex((host, port))
            if result == 0:
                return True
            if deadline is not None and result != errno.ECONNREFUSED:
                raise OSError(result, "the loopback probe failed")
        except OSError:
            if deadline is not None:
                raise
        finally:
            sock.close()
    return False


def _bind_addresses(port: int) -> None:
    """Bind every address strictly. Preserve the error so only EADDRINUSE can be retried."""
    addresses = [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET, "0.0.0.0")]  # noqa: S104 - a trial bind, nothing is served
    if socket.has_ipv6:
        addresses += [(socket.AF_INET6, "::1"), (socket.AF_INET6, "::")]
    for family, host in addresses:
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((host, port))
        finally:
            sock.close()


def _bind_trial(port: int) -> bool:
    """True if every address can be bound (nothing owns the port). No SO_REUSEADDR: see the module docstring."""
    try:
        _bind_addresses(port)
    except OSError:
        return False
    return True


def _mac_without_list(wanted: tuple[int, ...]) -> list[int]:
    """A strict bind can fail for a connection in TIME_WAIT. Probe both ports on every
    pass before waiting, and only accept when every bind succeeds in the same pass."""
    deadline = time.monotonic() + MAC_PORT_WAIT_S
    while True:
        busy = []
        for port in wanted:
            try:
                if _probe(port, deadline=deadline):
                    return [port]
            except OSError:
                raise ListenUnreadable(f"the loopback probe for port {port} failed") from None
            try:
                _bind_addresses(port)
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise ListenUnreadable(f"the bind check for port {port} failed") from None
                busy.append(port)
        remaining = _time_left(deadline)
        if not busy:
            return []
        time.sleep(min(1, remaining))


def in_use(port: int, listening: Callable[[], set[int] | None] | None = None) -> bool:
    """True if something listens on `port` (see the module docstring for how it is judged)."""
    known = (listening or listening_ports)()
    if known is not None:
        return port in known or _probe(port)
    return _probe(port) or not _bind_trial(port)


def ports_ok(
    main: int,
    *,
    bind: str = "both",
    serve_ports: Callable[[], set[int]] = serve_mapping_ports,
    port_in_use: Callable[[int], bool] = in_use,
    allow_sharing_target: bool = False,
) -> list[str]:
    """The reasons `main` (and main + 1) cannot be used; an empty list means both are fine."""
    problems = policy_problems(main)
    if problems:
        return problems
    both = (main, sharing_port(main))
    try:
        mapped = serve_ports()
    except ServeUnreadable as exc:
        return [str(exc)]
    taken = mapped & ({both[0]} if allow_sharing_target else set(both))
    problems += [f"port {p} is used by an existing Tailscale Serve mapping" for p in sorted(taken)]
    if bind not in ("both", "sharing", "none"):
        raise ValueError("bind is both, sharing or none")
    wanted = both if bind == "both" else (both[1],) if bind == "sharing" else ()
    try:
        if sys.platform == "darwin" and wanted and port_in_use is in_use:
            known = listening_ports()
            taken_ports = _mac_without_list(wanted) if known is None else [p for p in wanted if p in known or _probe(p)]
        else:
            taken_ports = [p for p in wanted if port_in_use(p)]
        problems += [f"port {p} is already in use (something listens on it)" for p in taken_ports]
    except ListenUnreadable as exc:
        problems.append(str(exc))
    return problems
