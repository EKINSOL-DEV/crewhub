"""The watchdog thread (PLAN §2.1), in the pattern of the uploads `Janitor`.

`start()` launches one daemon thread that runs a tick at once and then every
`CHL_WATCHDOG_INTERVAL_S`, scheduled on the monotonic clock so a slow tick does not drift the rest.
The first tick after a start is a `clock_reset` (continuity restarts), unless the last committed
run is at most `CHL_WATCHDOG_RESTART_GRACE_S` old (W9, a deploy): then continuity is kept, and
nothing opens or is sent for `RESTART_GRACE_TICKS` intervals nor before a snapshot received after
the restart. That grace lives in the database (`domain.note_start`), not here: a process that is
restarted again and again cannot renew it. `close()` stops and joins it.
A closed database (`ProgrammingError`) stops it; any other exception is logged and recorded as an
`error` run. It never calls herdr and it does not start at all in mode `off`.
"""

import logging
import sqlite3
import threading
import time
from contextlib import suppress
from datetime import datetime
from typing import Any, Protocol

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database, commit_guard
from crewhub_loops.domain import (
    automation_quiet,
    automation_recovery,
    consistency,
    reader_log,
    report_archive,
    reports,
    scheduled_tasks,
)
from crewhub_loops.domain import watchdog as domain
from crewhub_loops.domain.report_input import ReportInput
from crewhub_loops.domain.watchdog_shadow import Shadow
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import utcnow
from crewhub_loops.watchdog.shadow_setup import items_of

log = logging.getLogger(__name__)


class ReportRound(Protocol):
    """What the watchdog's round needs of the report comparison (CL-859)."""

    report_input: ReportInput | None

    def tick(self) -> None: ...

    def close(self, *, stopped: bool, deadline: float) -> None: ...


class Watchdog:
    def __init__(
        self,
        db: Database,
        bus: Bus,
        settings: Settings,
        shadow: Shadow | None = None,
        decider: scheduled_tasks.Decider | None = None,
        builtins: ReportRound | None = None,
    ) -> None:
        self._db = db
        self._builtins = builtins  # CL-859: None (the default) = no report is compared
        self._shadow = (
            shadow  # CL-859 W3e-2: None (the default and the switch off) = nothing is collected
        )
        self._bus = bus
        self._decider = decider  # CL-861: None = core judges the scheduled tasks alone
        self.cfg = domain.WatchdogConfig.from_settings(settings)
        self._settings = settings  # the owner id is read per call, never copied (CL-327)
        self.started_at: datetime = utcnow()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="watchdog", daemon=True)
        # CL-497: the fast loop for scheduled tasks under 2 minutes; it BLOCKS (no polling) while
        # no such task is on, and the 120 s tick or a save wakes it (`scheduled_tasks.FAST_WANTED`)
        self._fast_thread = threading.Thread(
            target=self._run_fast, name="scheduled-fast", daemon=True
        )
        self._tasks_pruned = float("-inf")  # the last prune of old scheduled-task runs (monotonic)
        self._first = True
        self._intent = False  # a detected reset that no committed tick has applied yet
        self._pruned = float("-inf")  # the last retention of the reader read log (monotonic)
        self._reports_swept = float("-inf")  # the last ask of the reports' sweep (monotonic)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        if self.cfg.mode == "off":
            return
        self.started_at = utcnow()
        self._thread.start()
        self._fast_thread.start()

    def close(self, deadline: float | None = None) -> bool:
        """Stop both threads. `deadline` (a `time.monotonic()` value): wait no longer than that in
        all, instead of 5 s for each; True when both have ended (the shadow's shutdown needs it)."""
        self._stop.set()
        scheduled_tasks.FAST_WANTED.set()  # release the fast loop so it can see the stop
        for thread in (self._thread, self._fast_thread):
            if thread.is_alive():
                left = 5.0 if deadline is None else max(0.0, deadline - time.monotonic())
                thread.join(timeout=left)
        ended = not (self._thread.is_alive() or self._fast_thread.is_alive())
        builtins = getattr(self, "_builtins", None)
        if builtins is not None:
            until = time.monotonic() + 1.0 if deadline is None else deadline
            builtins.close(stopped=ended, deadline=until)
        return ended

    def run_once(self, *, now: datetime | None = None) -> None:
        """One tick; the first after a start is a `clock_reset` or a short restart. Never raises."""
        moment = now or utcnow()
        # A detected reset is the runner's to keep until a tick that applied it COMMITS: the marker
        # in `watchdog_reset_pending` is written by the tick's first step, and that write can fail
        # too ("database is locked"). Then nothing on disk says "reset", and once the clock has
        # caught up nothing else would. Not knowing counts as a reset: a spurious one is harmless.
        try:
            self._intent = self._intent or domain.reset_detected(
                self._db, moment, self.cfg, self._first
            )
        except sqlite3.ProgrammingError:
            self._stop.set()
            return
        except Exception:
            self._intent = True
        sink: list[Any] | None = None if self._shadow is None else []
        try:
            result = domain.tick(
                self._db,
                self._bus,
                now=moment,
                cfg=self.cfg,
                first_tick=self._first,
                force_reset=self._intent,
                sink=sink,
            )
            if (
                self._shadow is not None and sink
            ):  # committed: now, and only now, the shadow may ask
                self._shadow.submit(items_of(sink, self.cfg, self._shadow.lost))
            if self._first and result.outcome != "clock_reset":
                log.info("watchdog: short restart, continuity kept")
            self._first = False  # only a committed tick has applied the reset (restart or not)
            self._intent = False
            self._consistency(moment)
            self._retention()
            self._report_retention(moment)
            reader_log.flush(self._db)  # F4: the viewer keys' counted minute, one transaction
            automation_quiet.tick(self._db, self._bus, now=moment)  # CL-312 7a: never raises
            self._waiting_automations()  # CL-860: never raises
            self._scheduled(moment)  # CL-497 S4: never raises
            # Finish the ordinary round even during shutdown. Recovery can wait
            # for another tick and must yield the daily quota to current work.
            self._retry_release_report(moment)
            if self._builtins is not None:
                self._builtins.tick()  # CL-859: never raises
        except sqlite3.ProgrammingError:  # the database closed under us: shutting down
            self._stop.set()
        except Exception as exc:
            log.exception("watchdog tick failed")
            try:
                domain.record_error(self._db, now=moment, exc=exc)
            except sqlite3.ProgrammingError:
                self._stop.set()
            except Exception:
                log.exception("watchdog could not record its error")

    def _waiting_automations(self) -> None:
        try:
            automation_recovery.tick(self._db, self._bus)
        except sqlite3.ProgrammingError:
            self._stop.set()
        except Exception:
            log.warning("automations: the waiting events were not looked at", exc_info=True)

    def _scheduled(self, moment: datetime) -> None:
        """CL-497 S4: the normal cadence of the scheduled tasks (every tick of 120 s): the sweep,
        the question whether the fast loop is needed (it is woken, never polled), and hourly the
        prune of old runs. A failure here never fails the tick."""
        try:
            scheduled_tasks.tick(self._db, self._bus, now=moment, decider=self._decider)
            if scheduled_tasks.fast_needed(self._db):
                scheduled_tasks.FAST_WANTED.set()
            now = time.monotonic()
            if now - self._tasks_pruned >= 3600.0:
                self._tasks_pruned = now
                scheduled_tasks.prune(self._db, moment)
        except sqlite3.ProgrammingError:
            self._stop.set()
        except Exception:
            log.warning("scheduled tasks: the watchdog's call failed", exc_info=True)

    def _run_fast(self) -> None:
        """CL-497 S4: the same sweep every `FAST_TICK_SECONDS` while a task under 2 minutes is on.
        Blocks on the event while there is none. The event is cleared BEFORE the question is asked
        and set again if the answer is yes, so a save that lands in between is not lost."""
        while not self._stop.is_set():
            scheduled_tasks.FAST_WANTED.wait()
            if self._stop.is_set():
                break
            scheduled_tasks.FAST_WANTED.clear()
            try:
                if not scheduled_tasks.fast_needed(self._db):
                    continue
                scheduled_tasks.FAST_WANTED.set()
                scheduled_tasks.tick(self._db, self._bus, now=utcnow(), decider=self._decider)
            except sqlite3.ProgrammingError:
                self._stop.set()
                break
            except Exception:
                log.warning("scheduled tasks: the fast tick failed", exc_info=True)
            self._stop.wait(scheduled_tasks.FAST_TICK_SECONDS)

    def _retention(self) -> None:
        """CL-313: the read log of the reader keys keeps 30 days, for every reader, whether
        or not a key is still used; hourly, a failure here never fails the tick."""
        now = time.monotonic()
        if now - self._pruned < 3600.0:
            return
        self._pruned = now
        try:
            reader_log.prune(self._db)
        except sqlite3.ProgrammingError:
            self._stop.set()
        except Exception:
            log.warning("reader read log retention failed", exc_info=True)

    def _retry_release_report(self, moment: datetime) -> None:
        """One due publication per ordinary tick, independent of the archive sweep and fast loop."""
        # A request guard may silently roll back a tick that returned normally.
        # Only the unguarded background loop should attempt recovery.
        if self.cfg.mode == "off" or self._stop.is_set() or commit_guard.get() is not None:
            return
        try:
            if reports.release_report_due(self._db, now=moment) and not self._stop.is_set():
                target = None if self._builtins is None else self._builtins.report_input
                reports.retry_due_release_report(
                    self._db,
                    self._bus,
                    stopping=self._stop.is_set,
                    automatic=True,
                    target=target,
                )
        except Exception as exc:
            if isinstance(exc, sqlite3.ProgrammingError):
                # A bad binding in recovery must not stop unrelated work on an open database.
                try:
                    self._db.query_one("SELECT 1")
                except Exception as probe:
                    if isinstance(probe, sqlite3.ProgrammingError):
                        self._stop.set()
                        with suppress(Exception):
                            log.warning("watchdog stopped after a failed database probe")
                        return
            # Keep report contents out of the log. Even a failed handler must stay local.
            with suppress(Exception):
                if isinstance(exc, sqlite3.Error):
                    log.warning("release report retry failed (database)")
                else:
                    log.warning("release report retry failed (processing)")

    def _report_retention(self, moment: datetime) -> None:
        """CL-498 S9: the daily sweep that ARCHIVES (never deletes) old reports. The day of each
        project is kept in the database (`report_archive.sweep_retention`), so a restart or a second
        process does nothing twice; this only asks every ten minutes. A failure here never fails the
        tick."""
        now = time.monotonic()
        if now - self._reports_swept < 600.0:
            return
        self._reports_swept = now
        try:
            report_archive.sweep_retention(self._db, self._bus, moment)
        except sqlite3.ProgrammingError:
            self._stop.set()
        except Exception:
            log.warning("report retention failed", exc_info=True)

    def _consistency(self, moment: datetime) -> None:
        """CL-344: the hourly ticket-against-lane check; a failure here never fails the tick."""
        try:
            consistency.run_if_due(
                self._db,
                self._bus,
                moment,
                owner_user_id=self._settings.owner_user_id,
                reset_times=self._settings.consistency_reset_times,
                reset_lead_min=self._settings.consistency_reset_lead_min,
            )
        except sqlite3.ProgrammingError:
            self._stop.set()
        except Exception:
            log.warning("consistency check failed", exc_info=True)

    def _run(self) -> None:
        deadline = time.monotonic()
        while not self._stop.is_set():
            self.run_once()
            deadline += self.cfg.interval_s
            if self._stop.wait(max(0.0, deadline - time.monotonic())):
                break
