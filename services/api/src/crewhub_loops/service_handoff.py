"""Wait for the outgoing Mac service when upgrading from a pre-fix updater.

The installed updater runs the incoming release's migration process under the
owner lock before switching releases. It may have observed only the launcher's
exit. A watcher can still be registered while launchd finishes its bootout.
This process only observes launchd. It never loads or unloads an agent.
"""

import json
import os
import plistlib
import re
import stat
import subprocess
import time
from pathlib import Path

from crewhub_loops.settings import Settings

_JOBS = ("service", "host-watch", "postman-watch", "lane-watch")
_UNLOADED = 113  # launchctl print: no such service


class HandoffError(RuntimeError):
    """The candidate cannot safely return control to the installed updater."""


def _read_private(path: Path, limit: int, *, plist: bool = False) -> bytes:
    # launchd plists are installed mode 0644. The manifest is private (0600).
    forbidden = 0o022 if plist else 0o077
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & forbidden
            or not 0 < info.st_size <= limit
        ):
            raise HandoffError("Unsafe service configuration file")
        data = os.read(fd, limit + 1)
        if len(data) != info.st_size:
            raise HandoffError("Service configuration changed during the update")
        return data
    finally:
        os.close(fd)


def _check_plist(settings: Settings, home: Path, suffix: str) -> None:
    label = "dev.crewhub.service" + suffix
    path = home / "Library" / "LaunchAgents" / (label + ".plist")
    try:
        raw = _read_private(path, 65536, plist=True)
        if not raw.lstrip().startswith(b"<?xml") or b"crewhub-service:" not in raw[:1500]:
            raise HandoffError("Unmarked service agent")
        agent = plistlib.loads(raw)
    except Exception:  # noqa: BLE001 - malformed plist input must refuse without logging its contents
        raise HandoffError("Cannot verify the installed service agent") from None
    env = agent.get("EnvironmentVariables") if isinstance(agent, dict) else None
    if (
        not isinstance(env, dict)
        or agent.get("Label") != label
        or agent.get("ProgramArguments") != [str(settings.service_dir / "bin/crewhub-launch")]
        or env.get("HOME") != str(home)
        or env.get("CREWHUB_LAB_SUFFIX") != suffix.removeprefix(".")
    ):
        raise HandoffError("The installed service agent does not match this update")


def _suffix(settings: Settings) -> str:
    # The old launcher strips the lab suffix from the environment. Both the
    # manifest and the service's marked plist must identify the same agents.
    config = settings.service_config_dir
    home = config.parent.parent
    if (
        not home.is_absolute()
        or config != home / ".config/crewhub-loops"
        or settings.service_dir != home / ".local/share/crewhub-loops"
    ):
        raise HandoffError("Unexpected service layout")
    try:
        manifest = json.loads(_read_private(config / "service.json", 65536))
    except (OSError, ValueError, RecursionError):
        raise HandoffError("Cannot read the service manifest for this update") from None
    if (
        not isinstance(manifest, dict)
        or manifest.get("v") != 1
        or not settings.install_id
        or manifest.get("install_id") != settings.install_id
        or not settings.release_id
        or manifest.get("next") != settings.release_id
    ):
        raise HandoffError("The service manifest does not match this update")
    if "label_suffix" not in manifest:
        return ""
    suffix = manifest["label_suffix"]
    if (
        not isinstance(suffix, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,23}", suffix)
        or "--" in suffix
    ):
        raise HandoffError("Invalid service label suffix")
    return "." + suffix


def wait_for_launchd(settings: Settings) -> None:
    suffix = _suffix(settings)
    _check_plist(settings, settings.service_config_dir.parent.parent, suffix)
    deadline = time.monotonic() + 30
    while True:
        for job in _JOBS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HandoffError("Timed out waiting for the old service agents to unload")
            target = f"gui/{os.getuid()}/dev.crewhub.{job}{suffix}"
            try:
                status = subprocess.run(  # noqa: S603 - fixed tool, verb and validated label
                    ["/bin/launchctl", "print", target],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=min(3.0, remaining),
                    shell=False,
                    check=False,
                ).returncode
            except (OSError, subprocess.SubprocessError):
                raise HandoffError(f"Cannot confirm that launchd unloaded {job}") from None
            if status == 0:
                break  # even a job that is no longer running is still registered
            if status != _UNLOADED:
                raise HandoffError(f"Cannot confirm that launchd unloaded {job} (exit {status})")
        else:
            # Even a successful last print may return after its timeout budget.
            if time.monotonic() >= deadline:
                raise HandoffError("Timed out confirming the old agents unloaded")
            return
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
