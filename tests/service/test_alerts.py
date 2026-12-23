"""0.17 failure alerts: a scheduled run that fails emails the job's TEST recipients — never
production — and a later scheduled run that works says so once."""

from __future__ import annotations

from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser

import pytest
from aiosmtpd.controller import Controller

from reportflow.core import paths
from reportflow.core.config.models import Recipients
from reportflow.core.email import alerts
from reportflow.core.ipc import RunStep
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunRecord, RunTrigger

from .test_launcher import _Capture, _config, _free_port, _job, _launcher

PROD = "boss@corp.example.com"
TEST_TO = "dev@corp.example.com"
TEST_CC = "lead@corp.example.com"


@pytest.fixture
def smtp():
    handler = _Capture()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        yield handler, port
    finally:
        controller.stop()


def _messages(handler):
    return [BytesParser(policy=policy.default).parsebytes(m) for m in handler.messages]


def _live_job(tmp_path):
    # In Production: the report itself goes to PROD — the alert must still go to the testers.
    return _job(
        tmp_path,
        stage="live",
        prod=Recipients(to=[PROD]),
        test=Recipients(to=[TEST_TO], cc=[TEST_CC]),
    )


def test_a_scheduled_failure_alerts_the_test_recipients_only(tmp_path, monkeypatch, smtp):
    handler, port = smtp
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    launcher = _launcher(tmp_path, _config(_live_job(tmp_path), smtp_port=port))
    rec = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)

    assert rec.status is RunStatus.FAILED
    assert handler.envelopes == [[TEST_TO, TEST_CC]]  # never PROD
    message = _messages(handler)[0]
    assert message["Subject"].startswith("[REPORT FAILED] daily — ")
    body = message.get_body(("plain",)).get_content()
    assert "did not work" in body and "Where it stopped: Refreshing data" in body
    assert rec.run_id in body and "Test recipients" in body
    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None
    assert stored.steps[-1].text == "Emailing a failure alert to 2 test people"
    assert stored.steps[-1].state == "ok"
    from reportflow.core import explain

    assert explain.last_step(stored) == "Refreshing data"  # the alert is not "where it stopped"


def test_the_same_problem_is_not_repeated_and_working_again_is_said_once(
    tmp_path, monkeypatch, smtp
):
    handler, port = smtp
    launcher = _launcher(tmp_path, _config(_live_job(tmp_path), smtp_port=port))
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)  # same problem: quiet
    assert len(handler.messages) == 1

    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    ok = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    subjects = [m["Subject"] for m in _messages(handler)]
    assert subjects[1:] == ["Daily", "[WORKING AGAIN] daily"]  # the report, then the news
    assert handler.envelopes[1] == [PROD] and handler.envelopes[2] == [TEST_TO, TEST_CC]
    body = _messages(handler)[2].get_body(("plain",)).get_content()
    assert "worked, and the report was emailed as usual" in body
    assert "(2 scheduled runs)" in body
    stored = launcher.run_store.get(ok.run_id)
    assert stored is not None and stored.steps[-1].text.startswith("Emailing “working again”")

    launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    assert len(handler.messages) == 4  # just the report: "working again" is said once


def test_runs_started_by_hand_and_the_switch_off_send_nothing(tmp_path, monkeypatch, smtp):
    handler, port = smtp
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    config = _config(_live_job(tmp_path), smtp_port=port)
    launcher = _launcher(tmp_path, config)
    launcher.run_job_by_name("daily", RunTrigger.MANUAL)
    launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)
    assert handler.messages == []

    config.app.failure_alerts = False
    launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    assert handler.messages == []


def test_an_alert_that_cannot_be_sent_is_a_failed_step_not_a_failed_service(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    port = _free_port()  # nobody listening
    launcher = _launcher(tmp_path, _config(_live_job(tmp_path), smtp_port=port))
    rec = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None and stored.status is RunStatus.FAILED
    assert stored.steps[-1].state == "failed" and stored.steps[-1].note


def test_a_scheduled_run_cut_off_by_a_restart_is_alerted_after_the_restart(tmp_path, smtp):
    handler, port = smtp
    launcher = _launcher(tmp_path, _config(_live_job(tmp_path), smtp_port=port))
    run_dir = paths.run_dir("cutoff1")
    run_dir.mkdir(parents=True, exist_ok=True)
    launcher.run_store.upsert(
        RunRecord(
            run_id="cutoff1",
            job_name="daily",
            trigger=RunTrigger.SCHEDULED,
            status=RunStatus.RUNNING,
            started_at=datetime.now().isoformat(timespec="seconds"),
            worker_log_path=str(run_dir / "worker.log"),
        )
    )
    assert launcher.recover_interrupted() == 1
    assert launcher.recovery_alerts is not None
    launcher.recovery_alerts.join(30)
    assert handler.envelopes == [[TEST_TO, TEST_CC]]
    body = _messages(handler)[0].get_body(("plain",)).get_content()
    assert "stopped or restarted" in body


# -- the rules on their own --------------------------------------------------------------


def _run(n: int, status: RunStatus, *, hours_ago: float, error: str = "boom", alerted=False):
    at = (datetime(2026, 12, 16, 12) - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    steps = [RunStep(text="Refreshing data", started=at, state="failed")]
    if alerted:
        steps.append(RunStep(text=f"{alerts.ALERT_STEP} to 1 test person", started=at, state="ok"))
    return RunRecord(
        run_id=f"r{n}",
        job_name="daily",
        trigger=RunTrigger.SCHEDULED,
        status=status,
        started_at=at,
        error_summary=error if status is not RunStatus.SUCCESS else None,
        steps=steps if status is not RunStatus.SUCCESS else [],
    )


def test_the_streak_skips_runs_started_by_hand_and_stops_at_a_success():
    now = _run(0, RunStatus.FAILED, hours_ago=0)
    by_hand = _run(1, RunStatus.SUCCESS, hours_ago=1).model_copy(
        update={"trigger": RunTrigger.MANUAL}
    )
    stopped = _run(2, RunStatus.STOPPED, hours_ago=2)
    failed = _run(3, RunStatus.FAILED, hours_ago=3, alerted=True)
    ok = _run(4, RunStatus.SUCCESS, hours_ago=4)
    older = _run(5, RunStatus.FAILED, hours_ago=5)
    streak = alerts.failures_before([now, by_hand, stopped, failed, ok, older], now)
    assert [r.run_id for r in streak] == ["r3"]
    assert not alerts.should_alert(now, streak)  # same problem, alerted 3 h ago


def test_a_new_problem_or_a_day_later_alerts_again():
    earlier = _run(1, RunStatus.FAILED, hours_ago=3, alerted=True)
    other = _run(0, RunStatus.FAILED, hours_ago=0, error="Paste method of Worksheet failed")
    assert alerts.should_alert(other, [earlier])  # unknown errors: told apart by their text
    known = _run(0, RunStatus.FAILED, hours_ago=0, error="could not start Excel after 3 attempts")
    assert alerts.should_alert(known, [earlier])
    old = _run(1, RunStatus.FAILED, hours_ago=25, alerted=True)
    again = _run(0, RunStatus.FAILED, hours_ago=0)
    assert alerts.should_alert(again, [old])


def test_a_sheet_name_with_braces_does_not_stop_the_alert(tmp_path):
    braces = {"warnings": ["sheet 'Unit {A}': 3 error cell(s) (#REF!) — delivered anyway"]}
    now = _run(0, RunStatus.FAILED, hours_ago=0).model_copy(update=braces)
    earlier = _run(1, RunStatus.FAILED, hours_ago=30, alerted=True).model_copy(update=braces)
    assert alerts.should_alert(now, [earlier])
    job = _live_job(tmp_path)
    message, envelope = alerts.build_failure_alert(_config(job), job, now)
    assert envelope == [TEST_TO, TEST_CC]
    assert "What happened: ReportFlow stopped" in message.get_body(("plain",)).get_content()


def test_a_run_nobody_can_put_into_words_is_still_alerted(tmp_path, monkeypatch):
    from reportflow.core import explain

    def trip(_record):
        raise ValueError("odd")

    monkeypatch.setattr(explain, "run", trip)
    now = _run(0, RunStatus.FAILED, hours_ago=0, error="Excel said no\nTraceback")
    assert alerts.should_alert(now, [_run(1, RunStatus.FAILED, hours_ago=1, alerted=True)])
    job = _live_job(tmp_path)
    message, _ = alerts.build_failure_alert(_config(job), job, now)
    assert "What happened: Excel said no" in message.get_body(("plain",)).get_content()


def test_working_again_needs_an_alerted_failure():
    ok = _run(0, RunStatus.SUCCESS, hours_ago=0)
    assert not alerts.should_say_working_again(ok, [_run(1, RunStatus.FAILED, hours_ago=1)])
    assert alerts.should_say_working_again(
        ok, [_run(1, RunStatus.FAILED, hours_ago=1, alerted=True)]
    )


def test_runs_started_in_the_same_second_keep_the_history_order():
    earlier = _run(1, RunStatus.FAILED, hours_ago=0, alerted=True)
    now = _run(0, RunStatus.FAILED, hours_ago=0)
    assert earlier.started_at == now.started_at
    assert alerts.failures_before([now, earlier], now) == [earlier]
    assert alerts.failures_before([earlier, now], now) == []  # newest first: nothing before
