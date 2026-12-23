"""APScheduler wiring: one cron trigger per enabled, scheduled job.

A bad cron expression on one job is logged and skipped; it never prevents the scheduler from
starting or other jobs from being scheduled.

A start that didn't happen is never lost silently (0.17.1): one APScheduler got to too late
(``_on_missed``) or that fell due while ReportFlow wasn't running (``catch_up``) is recorded as a
failed run, which also sends the job's failure alert.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from loguru import logger

from reportflow.core import cron as cron_rules
from reportflow.core import explain
from reportflow.core.config.models import AppConfig
from reportflow.core.state import RunTrigger
from reportflow.service.launcher import JobBusyError, Launcher, ServiceClosingError
from reportflow.service.missed_starts import (
    BEAT,
    GRACE,
    LATE,
    SOON,
    AliveMark,
    EveryMinute,
    last_due,
)

# Nightly disk housekeeping (delete logs/runs past retention) — quiet hours.
_MAINTENANCE_JOB_ID = "_reportflow_maintenance"
_MAINTENANCE_CRON = "30 3 * * *"
_MAINTENANCE_THREAD = "maintenance"
_HEARTBEAT_JOB_ID = "_reportflow_alive"
# Ours, not a report: kept out of every list, count and "missed" message.
_INTERNAL_JOB_IDS = frozenset({_MAINTENANCE_JOB_ID, _HEARTBEAT_JOB_ID})


def trigger_for(cron: str) -> CronTrigger:
    """The trigger of one schedule rule; ValueError when it can't run. The only way to build one:
    ``CronTrigger.from_crontab`` counts weekdays from 0 = Monday, a day late (core/cron.py)."""
    return CronTrigger(**cron_rules.parse(cron)._asdict())


class SchedulerService:
    def __init__(self, launcher: Launcher, maintenance: Callable[[], None] | None = None) -> None:
        self.launcher = launcher
        # One thread makes the starts, so those due at the same minute come in the same order every
        # day (APScheduler sorts them by id). With ten it was a race, and of two jobs that write to
        # the same file name now one kept it, now the other: the file people open from the shared
        # folder changed its contents from day to day. The nightly clean-up can take long: it gets
        # a thread of its own, and never holds up a report.
        self.scheduler = BackgroundScheduler(
            executors={"default": ThreadPoolExecutor(1), _MAINTENANCE_THREAD: ThreadPoolExecutor(1)}
        )
        self._maintenance = maintenance
        # Job name -> the minute its schedule last started it (see _fire).
        self._last_fired: dict[str, str] = {}
        self._fire_lock = threading.Lock()
        self.scheduler.add_listener(self._on_missed, EVENT_JOB_MISSED)
        self._alive = AliveMark()
        self._started_at = datetime.now(UTC)
        # Set while the look-back of ``catch_up`` is still to come: are the settings there?
        self._settings_ok: Callable[[], bool] | None = None
        self.looking_back: threading.Thread | None = None  # ``catch_up`` at work (tests join it)

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.start()

    def shutdown(self) -> None:
        if self.scheduler.running:
            self._mark_alive()
            self.scheduler.shutdown(wait=False)

    def _user_jobs(self) -> list[Any]:
        return [j for j in self.scheduler.get_jobs() if j.id not in _INTERNAL_JOB_IDS]

    def scheduled_job_names(self) -> list[str]:
        return [j.id for j in self._user_jobs()]

    def next_run_times(self) -> dict[str, str]:
        """Earliest upcoming fire time per job name (ISO), across its cron triggers."""
        result: dict[str, str] = {}
        for aps_job in self._user_jobs():
            if aps_job.next_run_time is None:
                continue
            name = aps_job.id.rsplit("#", 1)[0]  # trigger ids are "{job.name}#{index}"
            iso = aps_job.next_run_time.isoformat(timespec="seconds")
            if name not in result or iso < result[name]:
                result[name] = iso
        return result

    def rebuild(self, config: AppConfig) -> None:
        """Replace all scheduled jobs from the current config.

        A job may have several cron entries (e.g. multiple run-times per day); one trigger is
        registered per entry, with the id ``{job.name}#{index}``.
        """
        # Saving a job must not lose a start: one the scheduler hasn't got to yet (the computer just
        # woke up), or one that falls due while the schedule is set up again here — a new trigger
        # only looks forward from now.
        waiting = self._due_by(datetime.now(UTC) + BEAT)
        self.scheduler.remove_all_jobs()
        self._register_maintenance()
        self._register_heartbeat()
        for job in config.jobs:
            if not job.enabled or not job.schedule_crons:
                continue
            for i, cron in enumerate(job.schedule_crons):
                try:
                    trigger = trigger_for(cron)
                except Exception as e:  # noqa: BLE001 — one bad cron must not break scheduling
                    logger.error("Skipping job {!r} cron {!r}: {}", job.name, cron, e)
                    continue
                if days := cron_rules.numbered_days(cron):
                    # The numbers moved a day in 0.17.1; on a server nobody reads What's new.
                    logger.info(
                        "Job {!r}: {!r} runs on {} (0 or 7 = Sunday, 1 = Monday; up to version "
                        "0.17.0, 0 was Monday)",
                        job.name,
                        cron,
                        days,
                    )
                self.scheduler.add_job(
                    self._fire,
                    trigger=trigger,
                    args=[job.name],
                    id=f"{job.name}#{i}",
                    name=job.name,
                    coalesce=True,
                    misfire_grace_time=int((GRACE + BEAT).total_seconds()),
                    max_instances=1,
                    replace_existing=True,
                    **waiting.get((job.name, str(trigger)), {}),
                )
                logger.info("Scheduled job {!r}: {}", job.name, cron)
        self._start_look_back()

    def _due_by(self, moment: datetime) -> dict[tuple[str, str], dict[str, datetime]]:
        """The starts due by then that the scheduler hasn't made yet: when, by job and rule."""
        return {
            (j.name, str(j.trigger)): {"next_run_time": j.next_run_time}
            for j in self._user_jobs()
            if getattr(j, "next_run_time", None) is not None and j.next_run_time <= moment
        }

    def _register_maintenance(self) -> None:
        """(Re-)add the nightly purge — rebuild() wipes all jobs, so it re-registers here."""
        if self._maintenance is None:
            return
        self.scheduler.add_job(
            self._maintenance,
            trigger=CronTrigger.from_crontab(_MAINTENANCE_CRON),
            id=_MAINTENANCE_JOB_ID,
            executor=_MAINTENANCE_THREAD,
            name="log maintenance",
            coalesce=True,
            misfire_grace_time=3600,
            max_instances=1,
            replace_existing=True,
        )

    def _register_heartbeat(self) -> None:
        """Note once a minute that the scheduler is at work. This also wakes it up in time:
        Windows doesn't count the hours asleep, so after a night's sleep APScheduler's one long
        wait for the next start ended hours after it."""
        self.scheduler.add_job(
            self._mark_alive,
            trigger=EveryMinute(),
            id=_HEARTBEAT_JOB_ID,
            name="scheduler alive",
            coalesce=True,
            misfire_grace_time=None,
            max_instances=1,
            replace_existing=True,
        )

    # -- starts that didn't happen ------------------------------------------------------
    def _mark_alive(self) -> None:
        """Every start due until now was made or reported. Not while one still waits: the next
        start of the service has to find it if this one ends first."""
        looking_back = self.looking_back is not None and self.looking_back.is_alive()
        waiting = self._due_by(datetime.now(UTC))
        if self._settings_ok is None and not looking_back and not waiting:
            self._alive.touch()

    def _on_missed(self, event: JobExecutionEvent) -> None:
        """APScheduler dropped a start because it got to it too late (``misfire_grace_time``)."""
        if event.job_id in _INTERNAL_JOB_IDS:
            return
        why = (
            f"the scheduler only got to it at {datetime.now():%Y-%m-%d %H:%M} — the computer was "
            "asleep, or too busy"
        )
        # On a thread of its own: this can be the scheduler's, and every other start waits for it.
        threading.Thread(
            target=self._report_missed,
            args=(event.job_id.rsplit("#", 1)[0], event.scheduled_run_time, why),
            name="missed-start",
            daemon=True,
        ).start()

    def _report_missed(self, name: str, due: datetime, why: str, *, failed: bool = False) -> None:
        """``failed``: ReportFlow was there and couldn't start it, so the next one may fail too."""
        try:
            coming = [t for j in self._triggers_of(name) if (t := j.next_run_time) is not None]
            # Every 15 minutes, on a computer that is off at night: "failed" and "working again"
            # every morning would teach people to ignore the alerts. Its history says it.
            soon = bool(coming) and min(coming) - due <= SOON
            self.launcher.record_missed_start(name, due, why, alert=failed or not soon)
        except Exception as e:  # noqa: BLE001
            logger.error("Could not record that {!r} didn't start at {}: {}", name, due, e)

    def catch_up(self, settings_ok: Callable[[], bool] = lambda: True) -> None:
        """Once, right after the first ``rebuild``: the starts that fell due while ReportFlow
        wasn't running. While the settings file can't be read no job is known, so this waits for
        the ``rebuild`` with the repaired one: looking now would find nothing and forget them."""
        self._settings_ok = settings_ok
        self._start_look_back()

    def _start_look_back(self) -> None:
        if self._settings_ok is None or not self._settings_ok():
            return
        # On a thread, because nothing in it may hold up the service (or stop it from starting).
        self.looking_back = threading.Thread(
            target=self._look_back,
            args=(self._alive.read(), datetime.now(UTC)),
            name="look-back",
            daemon=True,
        )
        self.looking_back.start()
        self._settings_ok = None

    def _look_back(self, last_alive: datetime | None, now: datetime) -> None:
        """Each job's latest start since then: make it if it is no later than usual, else report
        it. The older ones don't matter any more."""
        try:
            if last_alive is None:
                return  # no mark yet: the first start of a version that keeps one
            # A minute more: a start can fall due just as the service ends. Its run tells.
            for name, due in self._latest_starts(last_alive - timedelta(minutes=1), now):
                at = due.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
                if self.launcher.run_store.scheduled_since(name, at):
                    continue
                if now - due <= GRACE:
                    logger.info("Job {!r} was due at {} — starting it now", name, at)
                    self._fire(name)
                    continue
                if due <= self._started_at:
                    why = (
                        "ReportFlow wasn't running: it was last seen running at "
                        f"{last_alive.astimezone():%Y-%m-%d %H:%M} and started again at "
                        f"{self._started_at.astimezone():%Y-%m-%d %H:%M}"
                    )
                else:
                    until = f"{now.astimezone():%Y-%m-%d %H:%M}"
                    why = f"ReportFlow couldn't read its settings file until {until}"
                self._report_missed(name, due, why)
        except Exception as e:  # noqa: BLE001 — the reports to come matter more
            logger.error("Could not look for starts missed while ReportFlow was off: {}", e)
        finally:
            if self.scheduler.running:  # (else it is stopping again: the next start looks again)
                self._alive.touch()

    def _latest_starts(self, since: datetime, now: datetime) -> list[tuple[str, datetime]]:
        """In the order the scheduler would have made them (see ``__init__``)."""
        latest: dict[str, tuple[datetime, str]] = {}
        for aps_job in self._user_jobs():
            if aps_job.next_run_time is None:
                continue  # a rule that never comes true: searching for it takes ages
            due = last_due(aps_job.trigger, since, now)
            if due is None or due >= aps_job.next_run_time:
                continue  # (the latter: due this second, and the scheduler has it)
            name = aps_job.id.rsplit("#", 1)[0]
            if name not in latest or due > latest[name][0]:
                latest[name] = (due, aps_job.id)
        return [(name, due) for name, (due, _) in sorted(latest.items(), key=lambda x: x[1])]

    def _triggers_of(self, name: str) -> list[Any]:
        return [j for j in self._user_jobs() if j.id.rsplit("#", 1)[0] == name]

    def _made_before(self, name: str) -> bool:
        """Did the start that is due now happen already? Asked only when it comes late: a clock
        that was hours behind after a boot and is set right brings the same minute twice."""
        now = datetime.now(UTC)
        try:
            dues = [
                last_due(j.trigger, now - GRACE - 2 * BEAT, now) for j in self._triggers_of(name)
            ]
            due = max((d for d in dues if d is not None), default=None)
            if due is None or now - due < LATE:
                return False
            at = due.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
            return bool(self.launcher.run_store.scheduled_since(name, at))
        except Exception as e:  # noqa: BLE001 — rather twice than not at all
            logger.error("Could not tell whether {!r} was started before: {}", name, e)
            return False

    def _fire(self, name: str) -> None:
        # Two of a job's triggers can meet — e.g. weekly Monday 06:00 and monthly day 1 at
        # 06:00 on a Monday the 1st, or two custom crons. The editor refuses the clashes it
        # can see; this catches the rest: one scheduled start per job per minute.
        minute = datetime.now().strftime("%Y-%m-%d %H:%M")
        with self._fire_lock:
            if self._last_fired.get(name) == minute:
                logger.info(
                    "Job {!r} was already started by its schedule at {} — skipping the second "
                    "trigger for the same moment.",
                    name,
                    minute,
                )
                return
            self._last_fired[name] = minute
        if self._made_before(name):
            logger.info("Job {!r} was already started for this moment — not again", name)
            return
        # Recipients resolve from the job's CURRENT stage at fire time (testing -> test
        # recipients, live -> production), so promoting a job needs no re-scheduling.
        try:
            self.launcher.submit_job_by_name(name, RunTrigger.SCHEDULED)
        except JobBusyError as e:
            # One run per job: a run that is still going (or stuck) is not doubled up.
            logger.warning("Skipped the scheduled start of {!r}: {}", name, e)
        except ServiceClosingError as e:
            logger.info("Scheduled start of {!r} left to the next start: {}", name, e)
        except Exception as e:  # noqa: BLE001
            logger.error("Failed to launch scheduled job {!r}: {}", name, e)
            due = datetime.now(UTC).replace(second=0, microsecond=0)
            self._report_missed(name, due, f"it {explain.NOT_STARTED}: {e}", failed=True)
