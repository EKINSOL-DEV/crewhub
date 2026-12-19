"""CL-620 (a), the coordinator's requirement for scripts/shots/seed.py: it refuses to run when its configuration
holds a production port, path or the live data, and it signals only the server it spawned itself
(Outside review r1 found a stale-pid kill of production in an earlier shape). In memory: nothing is started; the only files are a symlink and a folder in tmp_path."""

import ast
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest

SEED = Path(__file__).resolve().parents[3] / "scripts/shots/seed.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("shots_seed", SEED)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_guard_refuses_what_production_owns_and_accepts_the_throwaway_environment(
    tmp_path: Path,
) -> None:
    seed = _load()
    env, _ = seed.plan(Path("/nowhere-seed-test/run1"), 47401)  # the guard has already run on it
    seed.refuse_forbidden(env, seed.SERVE_ARGV, seed.SETUP_ARGV)
    forbidden = {
        "CHL_PORT": "8091",
        "CHL_PUBLIC_URL": "https://host.example:9443/x",
        "CHL_SOCKET_PATH": "/run/crewhub-loops/api.sock",
        "CHL_DB_PATH": "/home/someone/Work/crewhub-loops-data/state/crewhub.db",
        "CHL_STATE_DIR": "/state",
        "CHL_UPLOADS_DIR": "/data/uploads/x",
        "CHL_LINKS_SECRETS_DIR": "/run/secrets",
        "CHL_INVENTORY_DIRS": "/inv",
        "CHL_ALLOWED_ORIGINS": "http://127.0.0.1:47401,http://127.0.0.1:8091",
    }
    for key, value in forbidden.items():
        with pytest.raises(seed.Stop):
            seed.refuse_forbidden({**env, key: value}, seed.SERVE_ARGV, seed.SETUP_ARGV)
    with pytest.raises(seed.Stop):  # a command line is checked too
        seed.refuse_forbidden(env, [*seed.SERVE_ARGV, "--port", "8091"])
    with pytest.raises(seed.Stop):  # a spelling that is not the plain path
        seed.refuse_forbidden({**env, "CHL_SOCKET_PATH": "/run/./crewhub-loops/x"}, seed.SERVE_ARGV)
    live = (
        tmp_path / "crewhub-loops-data"
    )  # a symlink to the live data folder's NAME is the live folder
    live.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(live)
    with pytest.raises(seed.Stop):
        seed.plan(alias / "run2", 47401)
    with pytest.raises(seed.Stop):  # and the folder the run itself is given
        seed.plan(Path("/run/crewhub-loops/seed"), 47401)
    with pytest.raises(seed.Stop):
        seed.plan(Path("/home/someone/Work/crewhub-loops-data/seed"), 47401)


def test_seed_signals_nothing_it_did_not_spawn() -> None:
    source = SEED.read_text()
    tree = ast.parse(source)
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "down" not in names
    assert "api.pid" not in source  # no pid file that anything could read back and signal
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert node.value not in {"down", "pkill", "killall"}
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
        assert not (owner == "os" and node.func.attr in {"kill", "killpg"})
        if node.func.attr == "pidfd_open":  # only the pid of the Popen this script made
            arg = node.args[0]
            assert isinstance(arg, ast.Attribute) and arg.attr == "pid"
            assert isinstance(arg.value, ast.Name) and arg.value.id == "proc"
        if node.func.attr in {"kill", "terminate", "send_signal"}:
            assert owner == "proc"  # the Popen object of the script's own server


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_a_folder_too_deep_for_a_socket_is_refused_when_there_is_no_runtime_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _load()
    deep = Path("/nowhere-seed-test") / ("d" * 90)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    with pytest.raises(seed.Stop, match="choose a shorter --dir"):
        seed.plan(deep, 47401)  # never a fall-back to /tmp
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/nowhere-runtime")
    _, sock_dir = seed.plan(deep, 47401)
    assert sock_dir is not None and sock_dir.parent == Path("/nowhere-runtime")


def test_the_world_is_a_list_of_public_owner_calls_whose_references_exist_before_they_are_used() -> (
    None
):
    seed = _load()
    public = [
        ("POST", r"/api/projects"),
        ("POST", r"/api/tickets"),
        ("POST", r"/api/tickets/@\w+\.key/(comments|links|archive)"),
        ("POST", r"/api/projects/acme-cards/(milestones|releases|reports)"),
        ("PUT", r"/api/projects/acme-cards/features"),
        ("POST", r"/api/dm/threads/cards-lead/messages"),
        # the admin world (CL-620 (d))
        ("POST", r"/api/agents"),
        ("POST", r"/api/labels"),
        ("POST", r"/api/projects/acme-cards/(labels|repos|automations|scheduled-tasks)"),
        (
            "PUT",
            r"/api/projects/acme-cards/(rules|features|automations/settings|scheduled-tasks-settings)",
        ),
        (
            "PUT",
            r"/api/features/global/(lane_wakes|agent_limit_total|agent_limit_builders|dm_per_hour)",
        ),
    ]
    known = {f"t{i}" for i in range(len(seed.TICKETS))} | {"today"}
    for what, method, path, body, save in [
        *seed.WORLD_STEPS,
        *seed.ADMIN_STEPS,
        *seed.ONBOARDING_STEPS,
    ]:
        assert any(method == m and re.fullmatch(pattern, path) for m, pattern in public), what
        assert body is None or isinstance(body, dict), what
        for _, name, _field in re.findall(r"(^|\W)@(\w+)\.(\w+)", path + json.dumps(body)):
            assert name in known, f"{what}: @{name} is used before a step makes it"
        if save:
            known.add(save)


def test_the_inventory_the_help_names_is_what_the_steps_make() -> None:
    seed = _load()
    worlds = (
        ("board", seed.WORLD_STEPS),
        ("admin", seed.ADMIN_STEPS),
        ("onboarding", seed.ONBOARDING_STEPS),
    )
    for world, steps in worlds:
        line = next(
            x for x in (seed.__doc__ or "").splitlines() if x.startswith(f"INVENTORY {world}: ")
        )
        named = {word: int(n) for word, n in re.findall(r"(\w+) (\d+)", line)}
        assert named == seed.inventory(steps), world
    assert set(seed.WORLDS) == {"board", "admin", "onboarding"}


def test_no_step_of_any_world_touches_a_key_a_password_or_keeps_an_agent_answer() -> None:
    seed = _load()
    for what, method, path, body, save in [
        *seed.WORLD_STEPS,
        *seed.ADMIN_STEPS,
        *seed.ONBOARDING_STEPS,
    ]:
        text = (path + json.dumps(body)).lower()
        assert "/keys" not in path and not any(
            w in text for w in ("password", "secret", "token")
        ), what
        if path.startswith("/api/agents"):
            assert method == "POST" and path == "/api/agents" and save is None, what
