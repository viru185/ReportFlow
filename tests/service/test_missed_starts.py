"""0.17.1: a scheduled start that doesn't happen is recorded and alerted, never lost silently —
whether the computer slept through it or ReportFlow wasn't running when it was due."""

from __future__ import annotations

import os
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.triggers.cron import CronTrigger
from fastapi.testclient import TestClient
from loguru import logger

from reportflow.core import explain, paths
from reportflow.core.config.loader import save_config
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunRecord, RunTrigger
from reportflow.service.launcher import ServiceClosingError
from reportflow.service.missed_starts import EveryMinute, last_due
from reportflow.service.scheduler import SchedulerService

from .test_alerts import _live_job, _messages, smtp  # noqa: F401 — the fixture
from .test_launcher import FAKE, _config, _job, _launcher
from .test_stop_and_queue import _wait

FAR = "0 0 1 1 *"  # not during this test (New Year's night aside)


def _ago(**ago) -> datetime:
    """A whole minute that long ago, local time."""
    return (datetime.now() - timedelta(**ago)).replace(second=0, microsecond=0)


def _daily(at: datetime) -> str:
    return f"{at.minute} {at.hour} * * *"


def _last_alive(**ago) -> None:
    """ReportFlow last ran that long ago."""
    mark = paths.state_dir() / "scheduler.alive"
    mark.touch()
    at = (datetime.now() - timedelta(**ago)).timestamp()
    os.utime(mark, (at, at))


@pytest.fixture
def started():
    """Builds the real scheduler for a launcher and shuts it down after the test."""
    services = []

    def start(launcher, config, *, look_back: bool = False) -> SchedulerService:
        service = SchedulerService(launcher)
        services.append(service)
        service.start()
        service.rebuild(config)
        if look_back:
            service.catch_up()
            assert service.looking_back is not None
            service.looking_back.join(20)
            assert not service.looking_back.is_alive()
        return service

    yield start
    for service in services:
        service.shutdown()


def _runs(launcher) -> list[RunRecord]:
    return launcher.run_store.list("daily")


def _dealt_with(monkeypatch, launcher) -> list[str]:
    """Fills up with the jobs whose missed starts the launcher has seen to."""
    names, record = [], launcher.record_missed_start

    def watched(name, *args, **kw):
        record(name, *args, **kw)
        names.append(name)

    monkeypatch.setattr(launcher, "record_missed_start", watched)
    return names


# -- the search for the latest start -----------------------------------------------------------


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "Europe/Berlin", "America/New_York"])
@pytest.mark.parametrize(
    "rule",
    ["0 6 * * *", "30 2 * * *", "*/15 * * * *", "59 23 * * mon-fri", "0 6 1,15 * *", "5 1-3 * * *"],
)
def test_the_latest_start_is_the_one_apscheduler_would_come_to(rule, zone):
    trigger = CronTrigger.from_crontab(rule, timezone=zone)
    spans = [  # among them both changes of the clocks in Berlin and in New York
        (datetime(2026, 3, 27, 5, 10, tzinfo=UTC), timedelta(days=4)),
        (datetime(2026, 3, 29, 0, 20, tzinfo=UTC), timedelta(hours=3)),
        (datetime(2026, 10, 24, 22, 0, tzinfo=UTC), timedelta(hours=6, minutes=7)),
        (datetime(2026, 11, 1, 3, 3, tzinfo=UTC), timedelta(hours=9)),
        (datetime(2026, 6, 10, 9, 0, 30, tzinfo=UTC), timedelta(minutes=3)),
        (datetime(2026, 2, 1, 0, 0, tzinfo=UTC), timedelta(days=40)),
    ]
    for since, length in spans:
        now = since + length
        latest, due = None, trigger.get_next_fire_time(None, since)
        while due is not None and due <= now:
            latest, due = due.astimezone(UTC), trigger.get_next_fire_time(due, now)
        assert last_due(trigger, since, now) == latest, (since, now)


@pytest.mark.parametrize("off", [timedelta(days=30), timedelta(days=365 * 17)])
def test_an_every_minute_rule_after_a_long_time_off_is_quick(off):
    """A month off, or a clock that stood in 2009 until the network set it."""
    rule, asked = CronTrigger.from_crontab("* * * * *"), []

    class Counting:
        def get_next_fire_time(self, previous, now):
            asked.append(now)
            return rule.get_next_fire_time(previous, now)

    now = datetime(2026, 12, 23, 6, 0, 40, tzinfo=UTC)
    assert last_due(Counting(), now - off, now) == now.replace(second=0)
    assert len(asked) < 40


def test_nothing_was_due():
    rule = CronTrigger.from_crontab("0 6 * * *", timezone="UTC")
    now = datetime(2026, 12, 23, 5, 59, tzinfo=UTC)
    assert last_due(rule, now - timedelta(hours=20), now) is None
    assert last_due(rule, now + timedelta(days=3), now) is None  # the clock went back


# -- while ReportFlow was running: APScheduler drops a start it gets to too late ----------------


def test_a_start_the_computer_slept_through_is_recorded_and_alerted(
    tmp_path,
    started,
    smtp,  # noqa: F811
):
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    config.jobs[0].schedule_crons = [FAR]
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)
    log: list[str] = []
    sink = logger.add(lambda message: log.append(str(message)), level="WARNING")
    due = _ago(minutes=10)
    service.scheduler.get_job("daily#0").modify(next_run_time=due.astimezone())
    (run,) = _wait(lambda: _runs(launcher))
    _wait(lambda: launcher.recovery_alerts is not None)
    launcher.recovery_alerts.join(20)
    logger.remove(sink)

    assert (run.trigger, run.status) == (RunTrigger.SCHEDULED, RunStatus.FAILED)
    assert run.started_at == due.isoformat(timespec="seconds")
    assert run.finished_at is None and run.worker_log_path is None and not run.is_test
    assert run.error_summary.startswith(f"missed start — due {due:%Y-%m-%d %H:%M}, but")
    assert any("'daily'" in line and "missed start" in line for line in log)  # service.log

    assert handler.envelopes == [["dev@corp.example.com", "lead@corp.example.com"]]
    (message,) = _messages(handler)
    assert message["Subject"].startswith("[REPORT FAILED] daily — ")
    assert f"{due:%H:%M}" in message["Subject"]
    body = message.get_body(("plain",)).get_content()
    assert "did not start." in body and "asleep" in body and "click Run on the job's card" in body
    assert "Where it stopped" not in body
    (step,) = _runs(launcher)[0].steps
    assert (step.text, step.state) == ("Emailing a failure alert to 2 test people", "ok")


def test_a_computer_back_within_five_minutes_still_makes_the_report(tmp_path, started):
    """It woke up 4:59 after the report was due, and the scheduler can take a minute more to
    notice: that must not turn it into a missed one."""
    starts: list[str] = []
    launcher = SimpleNamespace(
        record_missed_start=lambda *args: starts.append("missed"),
        submit_job_by_name=lambda name, trigger: starts.append(name),
    )
    service = started(launcher, _config(_job(tmp_path, schedule_crons=[FAR])))
    noticed_after = timedelta(minutes=5, seconds=55)
    service.scheduler.get_job("daily#0").modify(next_run_time=datetime.now(UTC) - noticed_after)
    _wait(lambda: starts)
    assert starts == ["daily"]


def test_two_rules_that_meet_miss_one_start(tmp_path, started):
    config = _config(_job(tmp_path, schedule_crons=[FAR, "0 0 1 1 mon", "0 0 2 1 *"]))
    config.app.failure_alerts = False
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)
    due, earlier = _ago(minutes=20), _ago(minutes=50)
    for index, at in enumerate([due, due, earlier]):
        service.scheduler.get_job(f"daily#{index}").modify(next_run_time=at.astimezone())
    _wait(lambda: len(_runs(launcher)) == 2)
    _wait(lambda: not [t for t in threading.enumerate() if t.name == "missed-start"])
    launcher.record_missed_start("daily", due.astimezone(), "again")
    assert [r.started_at for r in _runs(launcher)] == [due.isoformat(), earlier.isoformat()]
    assert all(r.steps == [] for r in _runs(launcher))  # alerts are off


def test_other_reports_start_on_time_while_a_missed_one_is_being_recorded(started, tmp_path):
    release, starts = threading.Event(), []
    launcher = SimpleNamespace(
        record_missed_start=lambda *args, **kw: release.wait(20),
        submit_job_by_name=lambda name, trigger: starts.append(name),
    )
    config = _config(_job(tmp_path, schedule_crons=[FAR]))
    config.jobs.append(_job(tmp_path, name="second", schedule_crons=[FAR]))
    service = started(launcher, config)
    try:
        service.scheduler.get_job("daily#0").modify(next_run_time=_ago(minutes=10).astimezone())
        _wait(lambda: [t for t in threading.enumerate() if t.name == "missed-start"])
        service.scheduler.get_job("second#0").modify(next_run_time=datetime.now(UTC))
        _wait(lambda: starts == ["second"], timeout=10)
    finally:
        release.set()


def test_only_reports_are_reported(tmp_path, monkeypatch, started):
    """Not ReportFlow's own nightly clean-up, and not a job that was deleted meanwhile."""
    config = _config(_job(tmp_path))
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)
    reported = _dealt_with(monkeypatch, launcher)
    due = _ago(hours=3).astimezone()
    for job_id in ("_reportflow_maintenance", "_reportflow_alive", "deleted job#0"):
        service._on_missed(JobExecutionEvent(EVENT_JOB_MISSED, job_id, "default", due))
    _wait(lambda: not [t for t in threading.enumerate() if t.name == "missed-start"])
    assert reported == ["deleted job"] and launcher.run_store.list() == []


def test_a_clock_set_right_after_the_boot_is_no_false_alarm(tmp_path, monkeypatch, started):
    """It was far behind: now every start since then is long overdue, today's too — but that one
    was made before the computer restarted."""
    due = _ago(hours=1)
    config = _config(_job(tmp_path, schedule_crons=[_daily(due)]))
    launcher = _launcher(tmp_path, config)
    made = RunRecord(
        run_id="r1",
        job_name="daily",
        trigger=RunTrigger.SCHEDULED,
        status=RunStatus.SUCCESS,
        started_at=(due + timedelta(seconds=1)).isoformat(),
    )
    launcher.run_store.upsert(made)
    reported = _dealt_with(monkeypatch, launcher)
    service = started(launcher, config)
    then = (due - timedelta(days=400)).astimezone()
    service.scheduler.get_job("daily#0").modify(next_run_time=then)
    _wait(lambda: reported == ["daily"])
    assert [r.run_id for r in _runs(launcher)] == ["r1"]


@pytest.mark.parametrize(("made_before", "starts_now"), [(timedelta(0), 0), (timedelta(1), 1)])
def test_a_clock_set_right_after_the_boot_does_not_start_the_report_again(
    tmp_path, started, made_before, starts_now
):
    """It was hours behind, and is set right minutes after a start that was made just before the
    computer restarted: that start is due again, and in time. (Yesterday's run says nothing about
    today's.)"""
    due = _ago(minutes=2)
    config = _config(_job(tmp_path, schedule_crons=[_daily(due)]))
    launcher = _launcher(tmp_path, config)
    starts: list[str] = []
    launcher.submit_job_by_name = lambda name, trigger: starts.append(name)
    made = RunRecord(
        run_id="r1",
        job_name="daily",
        trigger=RunTrigger.SCHEDULED,
        status=RunStatus.SUCCESS,
        started_at=(due - made_before + timedelta(seconds=1)).isoformat(),
    )
    launcher.run_store.upsert(made)
    service = started(launcher, config)
    service.scheduler.get_job("daily#0").modify(next_run_time=due.astimezone())
    _wait(lambda: service._last_fired)
    time.sleep(0.3)
    assert starts == ["daily"] * starts_now


def test_a_start_that_fails_at_once_is_in_the_history_and_alerted(
    tmp_path,
    monkeypatch,
    started,
    smtp,  # noqa: F811
):
    """Also when the next one comes soon: that one will fail as well."""
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    config.jobs[0].schedule_crons = ["*/15 * * * *"]
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(launcher, "submit_job_by_name", full)
    service._fire("daily")
    (run,) = _runs(launcher)
    assert run.status is RunStatus.FAILED and "No space left on device" in run.error_summary
    said = explain.run(run)
    assert said.headline == "ReportFlow couldn't start this report." and "Click Run" in said.todo
    launcher.recovery_alerts.join(20)
    assert len(handler.messages) == 1

    def closing(*args):
        raise ServiceClosingError("the ReportFlow service is stopping")

    monkeypatch.setattr(launcher, "submit_job_by_name", closing)
    service._last_fired.clear()
    service._fire("daily")  # the next start of the service looks for this one
    assert len(_runs(launcher)) == 1


@pytest.mark.parametrize(("rule", "told"), [("*/15 * * * *", False), ("daily", True)])
def test_no_email_about_a_missed_start_when_the_next_one_comes_soon(
    tmp_path,
    started,
    smtp,  # noqa: F811
    rule,
    told,
):
    """Every 15 minutes, on a computer that is off at night: "failed" and "working again" every
    morning. The history has it either way."""
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    due = _ago(hours=2)
    config.jobs[0].schedule_crons = [_daily(due) if rule == "daily" else rule]
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)
    service._report_missed("daily", due.astimezone() if told else _ago(minutes=9).astimezone(), "x")
    launcher.recovery_alerts.join(20)
    (run,) = _runs(launcher)
    assert run.status is RunStatus.FAILED and len(handler.messages) == int(told)
    assert bool(run.steps) is told


def test_a_start_that_waits_survives_saving_a_job(tmp_path, started):
    """The computer woke up, and somebody saves before the scheduler has looked round."""
    config = _config(_job(tmp_path, schedule_crons=[FAR]))
    config.jobs.append(_job(tmp_path, name="moved", schedule_crons=[FAR]))
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)
    service.scheduler.pause()  # stands for: it hasn't looked round yet
    due = _ago(minutes=30)
    for name in ("daily", "moved"):
        service.scheduler.get_job(f"{name}#0").modify(next_run_time=due.astimezone())
    config.jobs[1].schedule_crons = ["0 0 2 1 *"]  # this one was given another time
    service.rebuild(config)
    service.scheduler.resume()
    (run,) = _wait(lambda: launcher.run_store.list())
    assert (run.job_name, run.started_at) == ("daily", due.isoformat())


def test_a_start_that_falls_due_while_a_job_is_being_saved_is_made(tmp_path, monkeypatch, started):
    """A new trigger looks for the next time from now on: a start due a moment ago is behind it."""
    starts: list[str] = []
    launcher = SimpleNamespace(submit_job_by_name=lambda name, trigger: starts.append(name))
    config = _config(_job(tmp_path, schedule_crons=[FAR]))
    service = started(launcher, config)
    due = datetime.now(UTC) + timedelta(seconds=0.5)
    service.scheduler.get_job("daily#0").modify(next_run_time=due)

    def takes_its_time():
        while datetime.now(UTC) <= due:
            time.sleep(0.02)

    monkeypatch.setattr(service, "_register_maintenance", takes_its_time)
    config.jobs[0].schedule_crons = ["0 0 2 1 *", FAR]  # and its rule is the second one now
    service.rebuild(config)
    _wait(lambda: starts)
    assert starts == ["daily"]


# -- while ReportFlow wasn't running: nobody saw the start ---------------------------------------


def test_a_start_due_while_reportflow_was_off_is_recorded_and_alerted(
    tmp_path,
    started,
    smtp,  # noqa: F811
):
    handler, port = smtp
    due = _ago(hours=1)
    config = _config(_live_job(tmp_path), smtp_port=port)
    config.jobs[0].schedule_crons = [_daily(_ago(hours=3)), _daily(due)]
    _last_alive(hours=4)
    launcher = _launcher(tmp_path, config)
    started(launcher, config, look_back=True)
    (run,) = _runs(launcher)  # the latest one only: the older report would be out of date anyway
    assert run.status is RunStatus.FAILED and run.started_at == due.isoformat()
    assert "ReportFlow wasn't running" in run.error_summary
    launcher.recovery_alerts.join(20)
    assert len(handler.messages) == 1
    started(launcher, config, look_back=True)  # the next start knows about it
    assert len(_runs(launcher)) == 1


def test_a_start_no_later_than_five_minutes_is_made(tmp_path, monkeypatch, started):
    """An update takes a minute or two: the report due in it still comes."""
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")  # (no email needed for this)
    config = _config(
        _job(tmp_path, schedule_crons=[_daily(_ago(minutes=2)), _daily(_ago(hours=1))])
    )
    config.app.failure_alerts = False
    _last_alive(hours=2)
    launcher = _launcher(tmp_path, config)
    started(launcher, config, look_back=True)
    (run,) = _runs(launcher)
    assert run.trigger is RunTrigger.SCHEDULED and run.worker_log_path  # a real run
    _wait(lambda: not launcher.inflight_run_ids())
    assert _runs(launcher)[0].error_summary == "boom"


def test_starts_made_up_for_come_in_their_usual_order(tmp_path, started):
    """The first of two jobs that share a file name keeps it: the same one as every day."""
    starts: list[str] = []
    launcher = SimpleNamespace(
        run_store=SimpleNamespace(scheduled_since=lambda *args: []),
        submit_job_by_name=lambda name, trigger: starts.append(name),
    )
    due = _daily(_ago(minutes=2))
    config = _config(_job(tmp_path, name="Ashton", schedule_crons=[due]))
    soon = _daily(datetime.now() + timedelta(minutes=30))  # what the scheduler does next
    config.jobs.insert(0, _job(tmp_path, name="Upton", schedule_crons=[due, soon]))
    _last_alive(hours=30)
    started(launcher, config, look_back=True)
    assert starts == ["Ashton", "Upton"]


@pytest.mark.parametrize("minutes", [2, 30])
def test_a_report_that_was_started_is_neither_missed_nor_made_twice(tmp_path, started, minutes):
    """ReportFlow ended (an update, a power cut) a moment after it had started the report."""
    due = _ago(minutes=minutes)
    config = _config(_job(tmp_path, schedule_crons=[_daily(due)]))
    _last_alive(minutes=minutes, seconds=20)
    launcher = _launcher(tmp_path, config)
    run = RunRecord(
        run_id="r1",
        job_name="daily",
        trigger=RunTrigger.SCHEDULED,
        status=RunStatus.SUCCESS,
        started_at=(due + timedelta(seconds=1)).isoformat(),
    )
    launcher.run_store.upsert(run)
    started(launcher, config, look_back=True)
    assert [r.run_id for r in _runs(launcher)] == ["r1"]


def test_a_run_someone_started_is_not_the_scheduled_report(tmp_path, started):
    due = _ago(minutes=30)
    config = _config(_job(tmp_path, schedule_crons=[_daily(due)]))
    _last_alive(hours=1)
    launcher = _launcher(tmp_path, config)
    run = RunRecord(
        run_id="r1",
        job_name="daily",
        trigger=RunTrigger.MANUAL,
        status=RunStatus.SUCCESS,
        started_at=due.isoformat(),
    )
    launcher.run_store.upsert(run)
    started(launcher, config, look_back=True)
    assert len(_runs(launcher)) == 2


@pytest.mark.parametrize("seconds", [None, -3600])
def test_without_a_usable_mark_nothing_is_reported(tmp_path, started, seconds):
    """The first start after the update has no mark; a clock set back leaves one in the future."""
    if seconds is not None:
        _last_alive(seconds=seconds)
    config = _config(_job(tmp_path, schedule_crons=[_daily(_ago(hours=1))]))
    launcher = _launcher(tmp_path, config)
    started(launcher, config, look_back=True)
    assert _runs(launcher) == []
    mark = (paths.state_dir() / "scheduler.alive").stat().st_mtime  # from now on there is one
    assert abs(time.time() - mark) < 20


def test_a_paused_job_misses_nothing(tmp_path, started):
    config = _config(_job(tmp_path, schedule_crons=[_daily(_ago(hours=1))], enabled=False))
    _last_alive(hours=2)
    launcher = _launcher(tmp_path, config)
    started(launcher, config, look_back=True)
    assert _runs(launcher) == []


def test_trouble_while_looking_back_never_stops_the_service(tmp_path, started):
    config = _config(_job(tmp_path, schedule_crons=[_daily(_ago(hours=1))]))
    _last_alive(hours=2)

    def broken(*args):
        raise OSError("disk I/O error")

    launcher = SimpleNamespace(
        run_store=SimpleNamespace(scheduled_since=broken), submit_job_by_name=broken
    )
    service = started(launcher, config, look_back=True)
    assert service.scheduler.running and service.scheduled_job_names() == ["daily#0"]


def test_the_real_service_tells_after_a_restart(tmp_path, monkeypatch):
    from reportflow.service.api import ServiceState, create_app

    from .test_api import _make_wb

    _make_wb(tmp_path / "t.xlsx")
    due = _ago(hours=1)
    config = _config(_job(tmp_path, schedule_crons=[_daily(due)]))
    config.smtp.host = ""
    save_config(config)

    def start() -> ServiceState:
        return ServiceState(worker_command=[sys.executable, FAKE])

    first = start()
    with TestClient(create_app(first)) as c:  # the first start: nothing to look back on
        first.scheduler.looking_back.join(20)
        assert c.get("/runs").json() == []
        assert c.get("/system/status").json()["scheduled_jobs"] == ["daily#0"]
    _last_alive(hours=2)  # it was off for two hours
    second = start()
    with TestClient(create_app(second)) as c:
        second.scheduler.looking_back.join(20)
        (run,) = c.get("/runs").json()
        assert run["started_at"] == due.isoformat() and run["status"] == "failed"
        assert c.get(f"/runs/{run['run_id']}/log").status_code == 404
        (job,) = c.get("/jobs").json()
        assert job["last_status"] == "failed" and job["last_run_at"] == due.isoformat()
        assert job["last_headline"].startswith("This report didn't start: ")
        assert job["next_run_at"]


@pytest.mark.parametrize(
    ("service_up", "why"),
    [
        (timedelta(0), "ReportFlow wasn't running"),
        (timedelta(minutes=90), "ReportFlow couldn't read its settings file until"),
    ],
)
def test_starts_are_not_forgotten_while_the_settings_cannot_be_read(tmp_path, service_up, why):
    """A damaged file, or one something holds right after the boot: no job is known then."""
    from reportflow.service.api import ServiceState, create_app

    from .test_api import _make_wb

    _make_wb(tmp_path / "t.xlsx")
    due = _ago(hours=1)
    config = _config(_job(tmp_path, schedule_crons=[_daily(due)]))
    config.smtp.host = ""
    save_config(config)
    good = paths.config_file().read_bytes()
    paths.config_file().write_bytes(b"[app\nhalf a file")
    _last_alive(hours=2)
    state = ServiceState(worker_command=[sys.executable, FAKE])
    with TestClient(create_app(state)) as c:
        assert state.config_error and state.scheduler.looking_back is None
        state.scheduler._started_at -= service_up
        paths.config_file().write_bytes(good)
        c.post("/config/reload").raise_for_status()
        state.scheduler.looking_back.join(20)
        (run,) = c.get("/runs").json()
        assert run["started_at"] == due.isoformat() and why in run["error_summary"]


def test_the_mark_waits_for_the_settings(tmp_path, started):
    """Else the next start would think that everything until then was done."""
    _last_alive(hours=2)
    service = started(SimpleNamespace(), _config(_job(tmp_path)))
    service.catch_up(lambda: False)
    service._mark_alive()  # a minute later
    service.shutdown()
    assert time.time() - (paths.state_dir() / "scheduler.alive").stat().st_mtime > 7000


# -- the once-a-minute mark ----------------------------------------------------------------------


def test_the_mark_is_kept_and_stays_out_of_sight(tmp_path, started):
    config = _config(_job(tmp_path, schedule_crons=[FAR]))
    service = started(SimpleNamespace(), config)
    assert service.scheduled_job_names() == ["daily#0"]
    assert list(service.next_run_times()) == ["daily"]
    heartbeat = service.scheduler.get_job("_reportflow_alive")
    # The scheduler never waits longer than a minute: Windows doesn't count the hours asleep, so
    # one long wait for the next start would end that much after it.
    assert 0 < service.scheduler._process_jobs() <= 60
    mark = paths.state_dir() / "scheduler.alive"
    assert not mark.exists()
    heartbeat.modify(next_run_time=datetime.now(UTC))
    _wait(mark.exists)
    _last_alive(hours=1)
    service.shutdown()  # and once more at the end
    assert time.time() - mark.stat().st_mtime < 20


def test_a_long_sleep_is_one_beat_not_thousands():
    now = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
    trigger = EveryMinute()
    assert trigger.get_next_fire_time(None, now) == now + timedelta(minutes=1)
    long_ago = now - timedelta(days=365 * 17)
    assert trigger.get_next_fire_time(long_ago, now) == now + timedelta(minutes=1)


def test_the_mark_waits_for_a_start_that_waits(tmp_path, started):
    """The service ends right after the computer woke up: the next start must still find what
    was slept through."""
    config = _config(_job(tmp_path, schedule_crons=[FAR]))
    config.app.failure_alerts = False
    launcher = _launcher(tmp_path, config)
    service = started(launcher, config)
    service.scheduler.pause()  # stands for: it hasn't looked round yet
    service.scheduler.get_job("daily#0").modify(next_run_time=_ago(minutes=30).astimezone())
    _last_alive(hours=1)
    service._mark_alive()
    assert time.time() - (paths.state_dir() / "scheduler.alive").stat().st_mtime > 3000
    service.scheduler.resume()
    _wait(lambda: _runs(launcher))
    service._mark_alive()
    assert time.time() - (paths.state_dir() / "scheduler.alive").stat().st_mtime < 20


# -- in plain words ------------------------------------------------------------------------------


def test_a_missed_start_reads_the_same_whenever_it_was():
    """The alerts' "same problem within a day" compares the headlines, so no time in them."""
    texts = [
        "missed start — due 2026-12-23 06:00, but the scheduler only got to it at 2026-12-23 08:12"
        " — the computer was asleep, or too busy",
        "missed start — due 2026-12-24 07:15, but ReportFlow wasn't running: it was last seen "
        "running at 2026-12-23 18:03 and started again at 2026-12-24 08:12",
    ]
    plain = [explain.run({"status": "failed", "error_summary": t}) for t in texts]
    assert plain[0] == plain[1] and not any(c.isdigit() for c in plain[0].headline)
    assert plain[0].help == "schedule" and "click Run" in plain[0].todo and not plain[0].detail
    unread = "missed start — due 2026-12-24 07:15, but ReportFlow couldn't read its settings file "
    other = explain.failure(unread + "until 2026-12-24 08:12")
    assert "settings file" in other.headline and not any(c.isdigit() for c in other.headline)
    assert explain.never_started({"error_summary": texts[0]})
    assert not explain.never_started({"error_summary": "boom"})
    assert not explain.never_started({"error_summary": None})
