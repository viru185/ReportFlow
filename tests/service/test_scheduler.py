"""The scheduler starts a job on the days its rules say, and at most once per minute, whichever
of its triggers fire."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from types import SimpleNamespace

from reportflow.service.scheduler import SchedulerService

from .test_stop_and_queue import _wait


def _rebuilt(**schedules: list[str]) -> SchedulerService:
    """The real scheduler with one job per keyword, paused: only its triggers matter here."""
    from reportflow.core.config.models import AppConfig, JobConfig

    book = {"input_excel_path": "C:/t.xlsx", "sheets": [{"name": "Summary"}]}
    to = {"to": ["dev@corp.example.com"]}
    jobs = [
        JobConfig(name=name, workbooks=[book], schedule_crons=crons, prod=to, test=to)
        for name, crons in schedules.items()
    ]
    service = SchedulerService(SimpleNamespace(), maintenance=lambda: None)  # type: ignore[arg-type]
    service.scheduler.start(paused=True)
    service.rebuild(AppConfig(job=jobs))
    return service


def _one_week(service: SchedulerService, trigger_id: str) -> str:
    """The weekdays a trigger starts its job on, over the week from Monday 4 January 2027."""
    from datetime import datetime, timedelta

    trigger = service.scheduler.get_job(trigger_id).trigger
    start = datetime(2027, 1, 4).astimezone()
    days, moment = [], start
    while True:
        moment = trigger.get_next_fire_time(None, moment)
        if moment is None or moment >= start + timedelta(days=7):
            return " ".join(days)
        days.append(f"{moment:%a}")
        moment += timedelta(minutes=1)


def test_weekday_numbers_start_the_job_on_the_standard_days():
    """0.17.0 took 0 for Monday: these numbers ran a day late (7 never), MON-FRI/2 every day."""
    rules = {
        "0 6 * * 1": "Mon",
        "0 6 * * 1-5": "Mon Tue Wed Thu Fri",
        "0 6 * * 0": "Sun",
        "0 6 * * 7": "Sun",
        "0 6 * * MON-FRI": "Mon Tue Wed Thu Fri",
        "0 6 * * SUN-THU": "Mon Tue Wed Thu Sun",
        "0 6 * * MON-FRI/2": "Mon Wed Fri",
        "0 6 1-7 * MON": "Mon",  # day and weekday both match: the first Monday
        "0 6 1 * MON": "",
    }
    service = _rebuilt(job=list(rules))
    try:
        found = {rule: _one_week(service, f"job#{i}") for i, rule in enumerate(rules)}
        assert found == rules
    finally:
        service.shutdown()


def test_the_log_names_the_days_of_weekday_numbers():
    """They moved a day with 0.17.1. A job whose numbers had been set to fit 0.17.0 changes its
    days, and on a server nobody opens the app: its log has to say so."""
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lines.append, format="{level} {message}")
    try:
        service = _rebuilt(weekday=["0 6 * * 0-4", "0 7 * * MON-FRI"], other=["0 6 1-5 * *"])
        service.shutdown()
    finally:
        logger.remove(sink)
    [line] = [line for line in lines if "runs on" in line]
    assert line.startswith("INFO Job 'weekday': '0 6 * * 0-4' runs on Mon, Tue, Wed, Thu, Sun (")
    assert "up to version 0.17.0, 0 was Monday" in line


def test_a_rule_that_cant_run_is_logged_and_skipped_while_the_others_run():
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lines.append, format="{level} {message}")
    try:
        service = _rebuilt(
            mixed=["0 25 * * *", "0 6 * * MON"], never=["0 6 31 2 *"], good=["0 7 * * *"]
        )
        try:
            assert sorted(service.scheduled_job_names()) == ["good#0", "mixed#1"]
            assert set(service.next_run_times()) == {"good", "mixed"}
        finally:
            service.shutdown()
    finally:
        logger.remove(sink)
    errors = [line for line in lines if line.startswith("ERROR")]
    assert len(errors) == 2
    assert "Skipping job 'mixed' cron '0 25 * * *'" in errors[0]
    assert "the hour (2nd part) must be 0-23" in errors[0]
    assert "Skipping job 'never'" in errors[1] and "no day 31 in month 2" in errors[1]


def test_two_triggers_meeting_start_the_job_once(monkeypatch):
    started: list[str] = []
    launcher = SimpleNamespace(submit_job_by_name=lambda name, trigger: started.append(name))
    service = SchedulerService(launcher)  # type: ignore[arg-type]
    service._fire("daily")
    service._fire("daily")  # e.g. weekly Monday 06:00 and monthly day 1 at 06:00
    service._fire("weekly")  # another job at the same minute is its own run
    assert started == ["daily", "weekly"]
    service._last_fired["daily"] = "2000-01-01 00:00"  # a later minute starts it again
    service._fire("daily")
    assert started == ["daily", "weekly", "daily"]


def test_the_nightly_clean_up_never_holds_up_a_report():
    """The starts share one thread (see test_output_clash.py), and it can take long."""
    at_work, let_go, started = threading.Event(), threading.Event(), []

    def maintenance():
        at_work.set()
        let_go.wait(20)

    launcher = SimpleNamespace(submit_job_by_name=lambda name, trigger: started.append(name))
    service = SchedulerService(launcher, maintenance)  # type: ignore[arg-type]
    job = SimpleNamespace(name="daily", enabled=True, schedule_crons=["0 0 1 1 *"])
    service.start()
    try:
        service.rebuild(SimpleNamespace(jobs=[job]))  # type: ignore[arg-type]
        now = datetime.now(UTC)
        service.scheduler.get_job("_reportflow_maintenance").modify(next_run_time=now)
        assert at_work.wait(10)
        service.scheduler.get_job("daily#0").modify(next_run_time=datetime.now(UTC))
        _wait(lambda: started == ["daily"], timeout=10)
    finally:
        let_go.set()
        service.shutdown()
