"""App factory and lifespan. Integration owner: routers and services are wired here."""

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from importlib import import_module
from pathlib import Path

import anyio.to_thread
import yaml
from fastapi import APIRouter, FastAPI
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from crewhub_loops import (
    __version__,
    backup_gate,
    desktop_proof,
    has_run,
    service_keys,
    service_provision,
)
from crewhub_loops.api import routers as routers_package
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.declare import router_modules
from crewhub_loops.api.errors import ApiError, error_body, install_error_handlers
from crewhub_loops.api.permission_observer_mw import PermissionObserver
from crewhub_loops.api.refusals import RefusedWriteLog
from crewhub_loops.api.routers import desktop_sharing as desktop_sharing_router
from crewhub_loops.api.routers import service_setup as service_setup_router
from crewhub_loops.api.security import (
    assert_builder_routes,
    assert_deploy_operator_routes,
    assert_gate_sync_routes,
    assert_host_routes,
    assert_lane_watch_write,
    assert_pairing_routes,
    assert_plain_inclusions,
    assert_probe_routes,
    assert_reader_routes,
    assert_route_kinds_known,
    assert_route_patterns_apart,
    assert_routes_guarded,
    assert_viewer_routes,
    freeze_routes,
    install_security,
    is_api_path,
    iter_api_routes,
)
from crewhub_loops.api.state import AppState
from crewhub_loops.api.web_static import install_web
from crewhub_loops.auth import role_counts, setup_token
from crewhub_loops.auth.permission_catalogue import assert_permission_catalogue
from crewhub_loops.auth.permission_observer import FILE_NAME as OBSERVER_FILE
from crewhub_loops.auth.permission_observer import Observer
from crewhub_loops.auth.permission_transitions import assert_transition_table
from crewhub_loops.auth.setup import setup as setup_auth
from crewhub_loops.auth.write_boundary import assert_write_boundary_routes
from crewhub_loops.auth.write_boundary_record import FILE_NAME as WRITE_BOUNDARY_FILE
from crewhub_loops.auth.write_boundary_record import Recorder
from crewhub_loops.database_file import LOOK_S, DatabaseFile
from crewhub_loops.db.connection import Database
from crewhub_loops.disk_room import DiskRoom
from crewhub_loops.domain import agents as agents_service
from crewhub_loops.domain import (
    audit,
    comment_erase,
    delivery_kinds,
    desktop_assistant,
    desktop_sharing,
    desktop_trust,
    held_roles,
    journal_days,
    owner_requests,
    pane_service,
    reader_log,
    role_count_days,
    ticket_template_store,
)
from crewhub_loops.domain import features as feature_service
from crewhub_loops.domain.agent_validation import check_agent_home
from crewhub_loops.domain.event_cleanup import EventCleanup
from crewhub_loops.domain.intake_standstill import Standstill
from crewhub_loops.fault_record import recording, telling
from crewhub_loops.links.service import setup as setup_links
from crewhub_loops.plugins.loader import PluginLifecycle, start_plugin_timers
from crewhub_loops.plugins.who_decides import last_lines, log_switches
from crewhub_loops.seed.features import DEFAULT_FILE, seed_features
from crewhub_loops.serve import close_sharing
from crewhub_loops.settings import Settings
from crewhub_loops.sharing_port import SharingPort
from crewhub_loops.shutdown import LAST_WRITE_S, ShutdownClock, run_daemon
from crewhub_loops.uploads import install_upload_gate, intake_janitor
from crewhub_loops.uploads import setup as setup_uploads
from crewhub_loops.watchdog import Watchdog
from crewhub_loops.watchdog.scheduled_setup import make_decider
from crewhub_loops.watchdog.shadow_setup import end_shadow, make_shadow, wire_builtins

logger = logging.getLogger(__name__)


def load_routers() -> list[APIRouter]:
    routers: list[APIRouter] = []
    for name in router_modules():
        router = import_module(f"{routers_package.__name__}.{name}").router
        assert isinstance(router, APIRouter)
        routers.append(router)
    return routers


def _home() -> list[Path]:
    """The last place for a copy when the disk of the data went away: often another disk. In a
    container it cannot be written, so nothing lands where it is lost with the container."""
    try:
        return [Path.home()]
    except RuntimeError:
        return []


def build_state(settings: Settings, found: journal_days.Found | None = None) -> AppState:
    """`found`: what the write journal found of the last stop, when this start migrated already
    (`migration_copy.run`)."""
    db = has_run.open_database(settings)
    file = DatabaseFile(db, Path(db.path).parent, settings.state_dir, *_home())
    # CL-444: a database that did not exist keeps no seeded account row; CL-536: the service
    # profile migrates only with a backup proof (the container road is unchanged)
    with db.exclusive("start-up: the gated migration, before the app serves") as conn:
        # before the migration: only what others wrote since the last stop can differ
        found = found or journal_days.look_back(db.path, conn)
        event = role_counts.last_event(conn)
        backup_gate.migrate(conn, settings)
        found = journal_days.look_again(conn, found)
    state = AppState(settings=settings, db=db, bus=Bus())
    state.services["database_file"] = file
    beside = None if db.path == ":memory:" else Path(db.path)
    state.services["disk_room"] = DiskRoom(beside, settings.uploads_dir)
    state.services["role_watch"] = held_roles.RoleWatch(db)
    days = journal_days.Watch(db, found)
    # at once: a start that ends before it serves must not leave the old stop behind
    days.begin(lambda: role_count_days.on_log_since(db))
    state.services["journal_days"] = days
    path = settings.state_dir / role_counts.FILE_NAME
    state.services["role_counts"] = role_counts.RoleCounts(path, db, event)
    return state


async def _provision(state: AppState, work: service_provision.ProvisionWork | None = None) -> None:
    """The key task of a service install (`service_provision.run`): it never stops the API, whatever
    happens to it."""
    secrets_dir = state.settings.service_config_dir / "secrets"
    if state.settings.service_config_dir == Path():
        logger.warning("provision: no configuration folder is named, so no keys are made")
        return
    label = service_provision.host_label()
    run_dir = state.settings.socket_path.parent  # XS/run: the file the job units wait for
    ready = False
    attention: list[str] | None = None  # CL-762: what `keys-attention` says now (None: no file)

    def on_tick(result: service_provision.Tick) -> None:
        nonlocal ready, attention
        attention = service_provision.say_attention(
            run_dir, service_provision.jobs_attention(result, label), attention
        )
        if service_provision.jobs_ready(result, label) and not ready:
            service_provision.write_ready(run_dir)
            ready = True
            logger.info("provision: the keys of this machine and its agents exist")

    try:
        await service_provision.run(
            state.db,
            lambda: service_keys.DirKeystore(secrets_dir),
            label,
            on_tick=on_tick,
            work=work,
            install_id=state.settings.install_id,  # CL-762: the record of the files it makes
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the API goes on; a person looks at the log
        logger.error("provision: stopped (%s)", type(exc).__name__)


def seed_on_startup(state: AppState) -> None:
    """Idempotent start-up seed of the board features (`setup_auth` seeded the projects)."""
    features = state.settings.config_dir / DEFAULT_FILE
    if not features.is_file():
        return
    try:
        # no bus: no stream is open yet, replay reads the DB
        report = seed_features(state.db, features)
    except (ValueError, ApiError, yaml.YAMLError, OSError) as exc:
        # a bad file never stops boot; the class only (YAML and OS errors quote a line or a path)
        logger.error("feature seed skipped: %s", type(exc).__name__)
        return
    logger.info("feature seed: %s", report.summary())
    for slug in report.unknown_projects:
        logger.warning("feature seed: unknown project %r skipped", slug)


def seed_ticket_templates(state: AppState) -> None:
    """CL-369 part 2: the starter file's templates and the project types' assignments, ONCE (a
    `meta` flag). A bad file never stops boot."""
    try:
        ran = ticket_template_store.seed(state.db, state.bus, state.settings.config_dir)
    except (ValueError, ApiError, OSError, sqlite3.Error) as exc:
        logger.error("ticket template seed skipped: %s", type(exc).__name__)
        return
    if ran:
        logger.info("ticket template seed: the starter set and the assignments were added")


def repair_lanes_without_account(state: AppState) -> None:
    """CL-397: an old claude lane with no account gets the standard account, with one line in
    the log (names only, and how many were skipped); a start with nothing to repair says nothing.
    Never stops boot; a failure logs the class of the error, never its text."""
    try:
        repaired, skipped = agents_service.repair_claude_lanes_without_account(state.db, state.bus)
    except (ApiError, sqlite3.Error) as exc:
        logger.error("lane repair skipped: %s", type(exc).__name__)
        return
    if repaired or skipped:
        logger.warning(
            "lane repair (CL-397): %d claude lane(s) had no account and now use the standard"
            " account: %s; %d more skipped, an action is in flight (repaired at a later start)",
            len(repaired),
            ", ".join(repaired) or "none",
            skipped,
        )


PANE_SWEEP_S = 3.0


async def _pane_sweeper(state: AppState) -> None:
    """CL-532 slice B: every few seconds the pane channel's own sweep (expiry, idle, a signed-out
    owner, a
    disabled or revoked computer), so a snapshot never outlives its view because nobody called.
    CL-856: on the same beat, whether Intake stands still (one word in memory; the admins hear), and
    whether its last closing is written down beside the database (`intake_mark`: one row).
    CL-963: and the sessions that were ended while the database could not write that, and the room
    on the disks.
    CL-965: and one small step of the clean-up of old lane-watch events."""
    standstill = Standstill(state)
    old_events = EventCleanup(state.db)
    while True:
        await asyncio.sleep(PANE_SWEEP_S)
        try:
            await state.db.workers.run_sync(pane_service.sweep, state)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the pane channel sweep failed", exc_info=True)
        try:
            await state.db.workers.run_sync(standstill.sweep)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the notice that Intake stands still failed", exc_info=True)
        try:
            if (mark := state.services.get("intake_mark")) is not None:
                await state.db.workers.run_sync(mark.sweep)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the file about the last closing of Intake failed", exc_info=True)
        try:
            if (auth := state.services.get("auth")) is not None:
                await state.db.workers.run_sync(auth.remove_ended_sessions)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the clean-up of ended sessions failed", exc_info=True)
        try:
            if (room := state.services.get("disk_room")) is not None:
                await state.db.workers.run_sync(room.tick)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the look at the room on the disk failed", exc_info=True)
        try:
            await state.db.workers.run_sync(old_events.tick)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the clean-up of old lane-watch events failed", exc_info=True)
        roles: held_roles.RoleWatch | None = state.services.get("role_watch")
        if roles is not None:
            await state.db.workers.run_sync(roles.tick)  # CL-853; a fault stays inside
        days: journal_days.Watch | None = state.services.get("journal_days")
        if days is not None:
            await state.db.workers.run_sync(days.tick)  # CL-853; a fault stays inside


async def _database_file_timer(state: AppState) -> None:
    """CL-964: a timer of its own, because a copy can take a while."""
    file: DatabaseFile = state.services["database_file"]
    while True:
        await asyncio.sleep(LOOK_S)
        try:
            await state.db.workers.run_sync(file.tick)
        except Exception:  # noqa: BLE001 - the timer never stops
            logger.warning("the look at the file of the database failed", exc_info=True)


def assert_route_checks(app: FastAPI) -> None:
    """CL-615: the start's WHOLE sequence of route checks, in this order, with their own sentences.
    ONE function, run by `create_app` and again by the lifespan on the final route lists, right
    before they are frozen (`freeze_routes`): no second list of checks that could drift."""
    assert_plain_inclusions(app)  # CL-610.19: first, the checks below read what it protects
    assert_routes_guarded(app)
    assert_host_routes(app)
    assert_pairing_routes(app)
    assert_deploy_operator_routes(app)
    assert_builder_routes(app)
    assert_reader_routes(app)
    assert_viewer_routes(app)
    assert_gate_sync_routes(app)
    assert_probe_routes(app)
    assert_lane_watch_write()  # CL-610.6: one entry, and the lane watch's own identity
    assert_write_boundary_routes(app)  # CL-315: a new write road must be classified to boot
    assert_permission_catalogue(app)  # CL-847: ... and name its permission action (or its reason)
    assert_route_patterns_apart()  # CL-606: last, so every refusal above keeps its place
    assert_route_kinds_known(app)  # CL-615: after every other check, so each keeps its refusal


class _RequestWorkers:
    """Cover the workers FastAPI dispatches on behalf of an API request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Before startup and in the route inventory there is no shared database.
        state = getattr(scope["app"].state, "chl", None) if scope["type"] == "http" else None
        db = getattr(state, "db", None)
        if db is None or not is_api_path(scope["path"]):
            await self.app(scope, receive, send)
            return
        with db.workers.request() as admitted:
            if not admitted:
                response = JSONResponse(
                    error_body("internal_error", "Server is stopping"), status_code=503
                )
                await response(scope, receive, send)
                return
            with recording(scope):  # inside the sign-in check: that a key was used is no change
                await self.app(scope, receive, telling(scope, send))


def _finish_database(db: Database, clock: ShutdownClock, *, safe: bool) -> None:
    _last_write(db, clock, safe=safe)
    clock.hold_database = partial(_hold_for_exit, db)  # last: its lines are out


def _hold_for_exit(db: Database, timeout: float) -> bool:
    """`Database.hold_for_exit`. A write that ended just too late for the stop's last write kept the
    read log out: with the database in hand it is written now, without SQLite's own wait."""
    if not db.hold_for_exit(timeout):
        return False
    if reader_log.waiting() and not db.closed:  # closed: the last write failed and said so
        db.pragma("busy_timeout = 0")
        reader_log.flush(db, force=True)
    return True


def _last_write(db: Database, clock: ShutdownClock, *, safe: bool) -> None:
    # A cancelled request can still own the lock, even on this thread (the lock reenters).
    # Another thread's short read is waited for, but only with the time the write can miss.
    if db.lock_held() or not db.lock.acquire(timeout=max(0.0, clock.remaining() - LAST_WRITE_S)):
        reader_log.warn_unflushed()
        db.close_if_idle(workers_stopped=False)
        return
    try:
        # Two decisions: a job that can still run keeps the database open, but the free lock is
        # enough to write the log now. That job finds the connection's busy wait as it was.
        idle = safe and bool(db.workers.seal_if_idle())
        # The flush can retry twice at 100 ms. Leave room for that and for the write, and
        # disable SQLite's own busy wait meanwhile.
        if clock.remaining() >= LAST_WRITE_S:
            busy_timeout = None if idle else db.pragma("busy_timeout")
            try:
                db.pragma("busy_timeout = 0")
                reader_log.flush(db, force=True)
            finally:
                if busy_timeout is not None:
                    db.pragma(f"busy_timeout = {busy_timeout}")
        reader_log.warn_unflushed()  # says nothing when everything is written
        if idle and clock.after_last_write is not None and clock.remaining() >= LAST_WRITE_S:
            db.pragma("busy_timeout = 0")  # a writer elsewhere costs the day, never the stop
            clock.after_last_write(clock.remaining)
        db.close_if_idle(workers_stopped=idle)
    finally:
        db.lock.release()


def create_app(
    settings: Settings | None = None,
    *,
    shutdown: ShutdownClock | None = None,
    found: journal_days.Found | None = None,
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        clock = shutdown or ShutdownClock()
        log_switches(settings)  # CL-862: before anything a switch could stop
        nonlocal found
        looked, found = found, None  # of this one start: the next one looks itself
        state = build_state(settings, looked)
        # CL-691: the three lists of owner-request operations are equal, or the start stops with
        # one sentence. HERE: the first point after the migrations (`build_state`), and before the
        # lifespan ends, so before uvicorn serves a request (the sockets `serve.py` bound earlier
        # only queue connections until then). As the plugin loader's refusal: logged, then raised.
        with state.db.exclusive("start-up: one read before the first request is served") as conn:
            problem, newer = owner_requests.operations_at_start(conn)
        if problem is not None:
            logger.error("%s", problem)  # our own sentence (code names and table rows)
            state.db.close()
            raise owner_requests.OperationsDiffer(problem)
        if newer:  # a rollback onto a newer database: what a newer version added is ignored
            logger.warning(
                "owner-request operations a newer version added are ignored (a rollback): %s",
                ", ".join(newer),
            )
        emptied = state.db.checkpoint_on_start()  # after schema checks, before any worker starts
        days: journal_days.Watch | None = state.services.get("journal_days")
        if days is not None:
            clock.after_last_write = days.stop
        counts: role_counts.RoleCounts | None = state.services.get("role_counts")
        if counts is not None:
            counts.start()  # CL-853: before the first write of this run that can ask the roles
        app.state.chl = state
        if feature_service.lane_wakes_forced_off():  # CL-467: a fixed sentence, no value
            logger.warning("lane wakes are forced off by the operator (the emergency brake is on)")
        if feature_service.scheduled_tasks_forced_off():  # CL-497: the same, a fixed sentence
            logger.warning(
                "scheduled tasks are forced off by the operator (the emergency brake is on)"
            )
        # CL-347: the sharing port (desktop app only): open only while sharing is in
        # force (a name is stored and setup is closed), never otherwise
        sharing = None
        if desktop_sharing.available(settings):
            port = desktop_sharing.port_for(settings.port)
            sharing = SharingPort(app, settings.host, port or 0, workers=state.db.workers)
            if port is not None:
                try:
                    await sharing.reconcile(partial(desktop_sharing.wanted, state.db))
                except OSError:
                    logger.warning("the sharing port %s is in use: sharing stays off", port)
        app.state.sharing = sharing
        if desktop_assistant.available(settings) and not settings.service_profile:
            # CL-401: files the trust step made and nobody needed (the app's macOS Terminal step;
            # a service has none)
            try:
                await anyio.to_thread.run_sync(desktop_trust.sweep, settings)
            except Exception as exc:  # noqa: BLE001 - never stops boot
                logger.warning("the trust-file sweep failed: %s", type(exc).__name__)
        setup_auth(state)  # projects, users, agents from config; the features need their projects
        provisioner = None
        provision_work = service_provision.ProvisionWork()
        if settings.service_profile:
            # CL-536 slice 6: a setup code shown earlier (a terminal, a scrollback) is worthless
            # from here on, before the first request is served; the install command asks for the
            # one code that is valid for THIS start. Then the API makes its own keys
            # (service_provision.py: the only writer is this process)
            await state.db.workers.run_sync(setup_token.revoke, state.db)
            # the readiness file belongs to THIS run: dropped here, synchronously, before the
            # lifespan ends (so before a request is served and before anything can see this API
            # as started); the launcher drops it before the process exists
            await run_daemon(service_provision.clear_ready, settings.socket_path.parent)
            # CL-762: the same for the keys on attention; a notice: a failure never stops the start
            await run_daemon(
                service_provision.clear_attention_at_start, settings.socket_path.parent
            )
            provisioner = asyncio.create_task(_provision(state, provision_work))
        setup_links(state)  # after the seeds: the registry reads the project keys
        # CL-259: the plugin folders: their own tables, their routes (one sentence stops the start)
        # CL-858 S7: the lifecycle port; its timer starter is THIS module's `start_plugin_timers`,
        # looked up at call time (the test worlds replace that name)
        lifecycle = PluginLifecycle(lambda registry: start_plugin_timers(registry))
        lifecycle.open(app, state)  # CL-501 S2: `ctx.every` timers start inside it
        seed_on_startup(state)
        try:  # CL-851: which projects the feature state table can be trusted for; never stops boot
            state.feature_states.verify_all(state.db)
        except Exception:  # noqa: BLE001
            logger.exception("the feature state check at start failed")
        try:
            reader_log.prune(state.db)  # CL-313: the read log keeps 30 days, for every reader
        except Exception:  # noqa: BLE001
            logger.warning("reader read log retention failed", exc_info=True)
        seed_ticket_templates(state)
        repair_lanes_without_account(state)
        uploads = setup_uploads(state)  # directory, janitor; the decode worker starts on demand
        # CL-856: an erase that an earlier run did not finish; after the plugins were verified
        intake_janitor.start(state.db, uploads.root)
        if not emptied:
            comment_erase.after_a_start(state.db)
        shadow = make_shadow(state, settings)  # CL-859 W3e-2: None while the switch is off
        state.services["watchdog_shadow"] = shadow
        decider = make_decider(state, settings)  # CL-861: None while core judges alone
        state.services["scheduled_decider"] = decider
        # CL-859: a plugin that decides, and the report comparison; None while all are off
        builtins = wire_builtins(state, settings)
        state.services["report_input"] = None if builtins is None else builtins.report_input
        # the stall watchdog (CL-27)
        watchdog = Watchdog(state.db, state.bus, settings, shadow, decider, builtins)
        state.services["watchdog"] = watchdog
        watchdog.start()
        # CL-315: the would-refuse record's own worker and file, owned by the lifespan
        recorder = Recorder(settings.state_dir / WRITE_BOUNDARY_FILE)
        state.services["write_boundary_recorder"] = recorder
        recorder.start()
        # CL-865: the roles shadow's own worker and file (shares nothing with the record above)
        observer = Observer(settings.state_dir / OBSERVER_FILE, settings.db_path, recorder.path)
        state.services["permission_observer"] = observer
        observer.start()
        sweeper = asyncio.create_task(
            _pane_sweeper(state)
        )  # CL-532 B: ended views are dropped on time
        file_timer = asyncio.create_task(_database_file_timer(state))
        try:
            # CL-615: the start's whole sequence of route checks on the final route lists, then both
            # routing collections of every router frozen, in one call; no `await` between them and
            # the `yield` (the included routers' lifespans run after this one and can add nothing).
            # Inside the `try`: a refusal still runs the cleanup below.
            freeze_routes(app, assert_route_checks)
            yield
        finally:
            deadline = clock.workers_deadline()  # begins the stop when no signal did
            safe = False
            try:
                sweeper.cancel()
                file_timer.cancel()
                # Cancelling the coroutine does not join a running provisioning tick.
                provision_work.stop()
                if provisioner is not None:
                    provisioner.cancel()
                if sharing is not None:
                    await close_sharing(clock, sharing.shutdown)
                recorder.stop(timeout=min(2.0, clock.for_workers()))
                observer.stop(timeout=min(2.0, clock.for_workers()))
                if shadow is not None:
                    # CL-859 W3e-2, ONLY with the shadow on: the producers of what it compares (the
                    # watchdog) stop first, then the shadow, inside ONE deadline, so that the line
                    # `lifecycle.close` prints carries its end state.
                    end_shadow(shadow, state, watchdog.close, cutoff=deadline)
                try:
                    await lifecycle.close(deadline=deadline)
                finally:
                    watchdog_stopped = watchdog.close(deadline)
                    uploads_stopped = uploads.close(deadline)
                    safe = (
                        watchdog_stopped
                        and (shadow is None or not shadow.worker_alive())
                        and provision_work.idle()
                        and uploads_stopped
                        and lifecycle.workers_stopped()
                        and not clock.sharing_timed_out
                        and all(t.done() for t in state.services.get("sharing_changes", ()))
                    )
            finally:  # also when a step above fails: its error then ends the server with code 1
                # after the workers: nothing asks the roles any more
                if counts is not None:
                    counts.stop(timeout=min(1.0, clock.for_workers()))
                _finish_database(state.db, clock, safe=safe)
                last_lines(state.services, state.db)  # CL-862: only the log, waits for nothing

    # No docs or schema routes: they sit outside `/api` guards' reach and list every route.
    app = FastAPI(
        title="crewhub-loops",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    install_error_handlers(app)
    app.add_middleware(_RequestWorkers)
    install_security(app, settings)
    install_upload_gate(app, settings)  # innermost: after auth, before the handler
    install_web(
        app, settings.web_dir
    )  # CL-297 S1: only when CHL_WEB_DIR is set; the API then serves its own web
    for router in load_routers():
        app.include_router(router)
    # CL-321: only the desktop sidecar gives a secret; a server answers 404
    if desktop_proof.configured():
        app.include_router(desktop_proof.router)
    # CL-347: the Tailscale name of the desktop app; a server has no such route
    if desktop_sharing.available(settings):
        app.include_router(desktop_sharing_router.router)
    # CL-536 slice 6: the service's one-time setup code, over the unix socket only (the handler
    # refuses any other way in)
    if settings.service_profile:
        app.include_router(service_setup_router.router)
    audit.EVIDENCE_KEYS.load()  # CL-592.1: the router files' audit declarations, checked at boot
    delivery_kinds.assert_every_reason_has_a_kind()  # CL-592.4: a reason without a kind: no boot
    assert_transition_table()  # CL-853 S1: an accepted move or creation without an action: no boot
    assert_route_checks(app)  # CL-615: the start's whole sequence of route checks, in its order
    # CL-192: outermost, so it sees the guards' refusals too. A refusal before routing logs only a
    # route family of this app (the 2nd segment of an /api route), never a segment the caller chose.
    families = frozenset(
        parts[2]
        for route in iter_api_routes(app)
        if len(parts := route.path.split("/")) > 2 and parts[2] and "{" not in parts[2]
    )
    app.add_middleware(PermissionObserver)  # CL-865: after the response, a lock-free deque append
    app.add_middleware(
        RefusedWriteLog, families=families | {"plugins"}
    )  # plugin routes are mounted in the lifespan
    # a bad or missing CHL_AGENT_HOME refuses the start with a clear message (CL-43 O6c, CL-446)
    check_agent_home()
    return app
