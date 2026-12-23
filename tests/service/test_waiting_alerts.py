"""0.17.1: a failure alert that can't be sent now is not lost. A scheduled run cut off by the
service stopping (an update, a Windows restart) keeps an open alert step; the next start sends
it — and keeps trying while the mail server can't be reached."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta

import pytest
from aiosmtpd.controller import Controller

from reportflow.core.config.models import Recipients
from reportflow.core.email import alerts
from reportflow.core.ipc import RunStep
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunRecord, RunStore, RunTrigger
from reportflow.service import launcher as launcher_module
from reportflow.service.launcher import Launcher

from .inflight import queued_run
from .test_alerts import _live_job, _messages, _run, smtp  # noqa: F401 — the fixture
from .test_launcher import _Capture, _config, _free_port, _job, _launcher
from .test_stop_and_queue import _wait

TESTERS = ["dev@corp.example.com", "lead@corp.example.com"]


def _iso(hours_ago: float = 0) -> str:
    return (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")


def _row(store: RunStore, run_id: str, *, hours_ago: float = 0.1, owed: bool = True, **over):
    """An interrupted scheduled run as a stopping service leaves it."""
    steps = [RunStep(text="Refreshing data", started=_iso(hours_ago), state="stopped", note="x")]
    if owed:
        steps.append(RunStep(text=f"{alerts.ALERT_STEP} to 2 test people", started=_iso(hours_ago)))
    base = dict(
        run_id=run_id,
        job_name="daily",
        trigger=RunTrigger.SCHEDULED,
        status=RunStatus.INTERRUPTED,
        started_at=_iso(hours_ago),
        finished_at=_iso(hours_ago),
        error_summary="Interrupted — the ReportFlow service was stopping. Nothing was emailed; "
        "run it again.",
        steps=steps,
    )
    record = RunRecord(**{**base, **over})
    store.upsert(record)
    return record


def _start(tmp_path, config, *, wait: bool = True) -> Launcher:
    """The next start of the service (the same history)."""
    launcher = _launcher(tmp_path, config)
    launcher.recover_interrupted()
    assert launcher.recovery_alerts is not None
    if wait:
        launcher.recovery_alerts.join(30)
        assert not launcher.recovery_alerts.is_alive()
    return launcher


def _alert(launcher: Launcher, run_id: str) -> RunStep:
    stored = launcher.run_store.get(run_id)
    assert stored is not None
    (step,) = [s for s in stored.steps if s.text.startswith(alerts.ALERT_STEP)]
    return step


# -- a normal stop -------------------------------------------------------------------------


def test_a_run_ended_by_a_stopping_service_is_alerted_after_the_next_start(
    tmp_path,
    monkeypatch,
    smtp,  # noqa: F811
):
    handler, port = smtp
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "hang")
    config = _config(_live_job(tmp_path), smtp_port=port)
    launcher = _launcher(tmp_path, config)
    run_id = launcher.submit_job_by_name("daily", RunTrigger.SCHEDULED)
    _wait(launcher.active_run_ids)
    launcher.shutdown(grace=20)

    stored = launcher.run_store.get(run_id)
    assert stored is not None and stored.status is RunStatus.INTERRUPTED
    assert handler.messages == []  # the service must stop fast: nothing is sent now…
    step = _alert(launcher, run_id)  # …but the run shows that it will be
    assert step.state == "running" and step.ended is None and "mail server" in step.note

    after = _start(tmp_path, config)
    assert handler.envelopes == [TESTERS]  # the testers, never production
    body = _messages(handler)[0].get_body(("plain",)).get_content()
    assert "stopped or restarted during this run" in body and run_id in body
    step = _alert(after, run_id)
    assert (step.text, step.state) == ("Emailing a failure alert to 2 test people", "ok")
    _start(tmp_path, config)  # and once is enough
    assert len(handler.messages) == 1


def test_a_run_still_waiting_at_the_stop_is_alerted_too(
    tmp_path,
    monkeypatch,
    smtp,  # noqa: F811
):
    handler, port = smtp
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "hang")
    second = _job(tmp_path, name="second", test=Recipients(to=["dev@corp.example.com"]))
    config = _config(_live_job(tmp_path), smtp_port=port)
    config.jobs = [config.jobs[0], second]  # one workbook: they take turns
    launcher = _launcher(tmp_path, config)
    by_hand = launcher.submit_job_by_name("daily", RunTrigger.MANUAL)
    _wait(launcher.active_run_ids)
    waiting = launcher.submit_job_by_name("second", RunTrigger.SCHEDULED)
    _wait(launcher.queued_run_ids)
    launcher.shutdown(grace=20)
    assert _alert(launcher, waiting).state == "running"
    manual = launcher.run_store.get(by_hand)
    assert manual is not None and alerts.owed(manual) is None  # someone was watching that one

    after = _start(tmp_path, config)
    (message,) = _messages(handler)
    assert message["Subject"].startswith("[REPORT FAILED] second")
    assert _alert(after, waiting).state == "ok"


def test_an_alert_cut_off_while_it_is_being_sent_is_sent_later(tmp_path, monkeypatch):
    """Windows shutting down: the network goes first, the failed run's email can't get out."""
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    launcher = _launcher(tmp_path, _config(_live_job(tmp_path)))

    def no_network(*args):
        launcher._closing = True
        raise OSError(10051, "a socket operation was attempted to an unreachable network")

    monkeypatch.setattr(alerts, "send", no_network)
    record = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    assert record.status is RunStatus.FAILED and _alert(launcher, record.run_id).state == "running"


def test_an_alert_sent_at_once_does_not_say_that_it_waits(tmp_path, monkeypatch):
    """Someone watching the run fail would think that the mail server can't be reached."""
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    launcher = _launcher(tmp_path, _config(_live_job(tmp_path)))
    shown = []

    def sending(*args):
        (run,) = launcher.run_store.list("daily")
        shown.append(_alert(launcher, run.run_id))
        return {}

    monkeypatch.setattr(alerts, "send", sending)
    launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    (step,) = shown
    assert (step.text, step.state, step.note) == (
        "Emailing a failure alert to 2 test people",
        "running",
        "",
    )


# -- the next start --------------------------------------------------------------------------


def test_it_keeps_trying_while_the_mail_server_cannot_be_reached(tmp_path, monkeypatch):
    """Right after a boot the network is often not up yet."""
    monkeypatch.setattr(launcher_module, "_ALERT_WAITS", (0.1,))
    port = _free_port()  # nobody there yet
    config = _config(_live_job(tmp_path), smtp_port=port)
    _row(_launcher(tmp_path, config).run_store, "cut1")
    launcher = _start(tmp_path, config, wait=False)
    time.sleep(0.5)
    assert launcher.recovery_alerts.is_alive() and _alert(launcher, "cut1").state == "running"

    handler = _Capture()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        launcher.recovery_alerts.join(30)
    finally:
        controller.stop()
    assert handler.envelopes == [TESTERS] and _alert(launcher, "cut1").state == "ok"


def test_a_stop_ends_the_trying_at_once_and_the_alert_stays_for_the_next_start(
    tmp_path, monkeypatch
):
    tries = []

    def nobody_there(*args):
        tries.append(1)
        raise ConnectionRefusedError("nobody listening")

    monkeypatch.setattr(alerts, "send", nobody_there)
    config = _config(_live_job(tmp_path))
    _row(_launcher(tmp_path, config).run_store, "cut1")
    launcher = _start(tmp_path, config, wait=False)
    _wait(lambda: tries)  # now it waits 10 s before it tries again
    began = time.monotonic()
    launcher.shutdown(grace=8)
    assert not launcher.recovery_alerts.is_alive() and time.monotonic() - began < 2
    assert tries == [1] and _alert(launcher, "cut1").state == "running"


def test_a_mail_server_that_hangs_does_not_hold_up_the_stop(tmp_path, monkeypatch):
    stuck, let_go = threading.Event(), threading.Event()

    def hangs(*args):
        stuck.set()
        let_go.wait(30)
        raise TimeoutError("timed out")

    monkeypatch.setattr(alerts, "send", hangs)
    config = _config(_live_job(tmp_path))
    _row(_launcher(tmp_path, config).run_store, "cut1")
    launcher = _start(tmp_path, config, wait=False)
    assert stuck.wait(10)
    began = time.monotonic()
    launcher.shutdown(grace=8)
    assert time.monotonic() - began < 5
    let_go.set()
    launcher.recovery_alerts.join(10)
    assert _alert(launcher, "cut1").state == "running"


def test_a_mail_server_that_may_have_the_alert_does_not_get_it_again(tmp_path, monkeypatch):
    """A slow one took the email and answered too late: it got the same alert for two days."""
    monkeypatch.setattr(launcher_module, "_ALERT_WAITS", (0.05,))

    class _Silent(_Capture):
        async def handle_DATA(self, server, session, envelope):
            await super().handle_DATA(server, session, envelope)
            server.transport.close()  # it has the message, and the answer never comes
            return "250 OK"

    handler, port = _Silent(), _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        config = _config(_live_job(tmp_path), smtp_port=port)
        _row(_launcher(tmp_path, config).run_store, "cut1")
        launcher = _start(tmp_path, config)
    finally:
        controller.stop()
    assert len(handler.messages) == 1
    step = _alert(launcher, "cut1")
    assert step.state == "failed" and "may have been sent" in step.note


def test_one_error_does_not_end_the_trying(
    tmp_path,
    monkeypatch,
    smtp,  # noqa: F811
):
    """The run history was locked for a moment, and every alert waited for the next restart."""
    monkeypatch.setattr(launcher_module, "_ALERT_WAITS", (0.05,))
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    _row(_launcher(tmp_path, config).run_store, "cut1")
    find, asked = RunStore.list_with_open_step, []

    def locked_once(self, step):
        asked.append(1)
        if len(asked) == 1:
            raise sqlite3.OperationalError("database is locked")
        return find(self, step)

    monkeypatch.setattr(RunStore, "list_with_open_step", locked_once)
    launcher = _start(tmp_path, config)
    assert len(handler.messages) == 1 and _alert(launcher, "cut1").state == "ok"


def test_a_clock_years_behind_at_the_boot_does_not_drop_the_alert(
    tmp_path,
    monkeypatch,
    smtp,  # noqa: F811
):
    """The step and the service's start both got 2009's date; then the network set the clock."""
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    launcher = _launcher(tmp_path, config)  # started a moment ago, whatever the clock said
    _row(launcher.run_store, "cut1", hours_ago=24 * 365 * 17)
    assert launcher._send_owed_once(first=True) is False
    assert len(handler.messages) == 1 and _alert(launcher, "cut1").state == "ok"


@pytest.mark.parametrize("why", ["the worker is gone", "Windows blocks it"])
def test_a_run_reportflow_itself_could_not_start_is_alerted(
    tmp_path,
    monkeypatch,
    smtp,  # noqa: F811
    why,
):
    """An antivirus took the worker away: every report failed, and nobody was told."""
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    launcher = Launcher(
        RunStore(tmp_path / "runs.db"),
        lambda: config,
        worker_command=[str(tmp_path / "gone.exe")],
    )
    if why == "Windows blocks it":

        def blocked(*args, **kwargs):
            raise PermissionError(13, "Access is denied")

        monkeypatch.setattr(launcher_module.subprocess, "Popen", blocked)
    record = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    assert record.status is RunStatus.CRASHED
    assert handler.envelopes == [TESTERS]  # the testers, never production
    assert _alert(launcher, record.run_id).state == "ok"
    launcher.run_job_by_name("daily", RunTrigger.MANUAL)
    assert len(handler.messages) == 1  # someone was watching that one


def test_a_mail_server_that_says_no_is_not_asked_again(tmp_path):
    class _NobodyHere(_Capture):
        async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
            self.envelopes.append(address)
            return "550 5.1.1 user unknown"

    handler, port = _NobodyHere(), _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        config = _config(_live_job(tmp_path), smtp_port=port)
        _row(_launcher(tmp_path, config).run_store, "cut1")
        launcher = _start(tmp_path, config)
    finally:
        controller.stop()
    step = _alert(launcher, "cut1")
    assert step.state == "failed" and "user unknown" in step.note
    assert handler.envelopes == TESTERS  # asked once


def test_a_run_from_before_the_update_is_never_alerted(
    tmp_path,
    smtp,  # noqa: F811
):
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    _row(_launcher(tmp_path, config).run_store, "old-version", owed=False)  # 0.17.0 ended it
    launcher = _start(tmp_path, config)
    assert handler.messages == []
    old = launcher.run_store.get("old-version")
    assert old is not None and alerts.owed(old) is None


@pytest.mark.parametrize("ended", ["power cut", "stopped"])
def test_a_run_cut_off_on_friday_evening_is_news_on_monday_morning(
    tmp_path,
    smtp,  # noqa: F811
    ended,
):
    """Like a start that was missed: the time nobody could be told doesn't count."""
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    store = _launcher(tmp_path, config).run_store
    left = dict(status=RunStatus.RUNNING, owed=False, steps=[]) if ended == "power cut" else {}
    _row(store, "cut1", hours_ago=62, **left)
    launcher = _start(tmp_path, config)
    stored = launcher.run_store.get("cut1")
    assert stored is not None and stored.status is RunStatus.INTERRUPTED
    assert handler.envelopes == [TESTERS] and _alert(launcher, "cut1").state == "ok"


def test_two_runs_with_the_same_problem_are_one_email(
    tmp_path,
    smtp,  # noqa: F811
):
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    store = _launcher(tmp_path, config).run_store
    _row(store, "cut1", hours_ago=0.5)
    _row(store, "cut2", hours_ago=0.2)
    launcher = _start(tmp_path, config)
    assert len(handler.messages) == 1 and _alert(launcher, "cut1").state == "ok"
    second = _alert(launcher, "cut2")
    assert (second.state, second.note) == (
        "stopped",
        "not sent — the same problem was already reported",
    )


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda c: setattr(c.app, "failure_alerts", False), "failure alerts are switched off"),
        (lambda c: setattr(c.smtp, "host", ""), "no mail server is set up"),
        (lambda c: setattr(c.jobs[0], "name", "another"), "the job was deleted"),
    ],
)
def test_an_alert_nobody_wants_any_more_is_closed_saying_why(
    tmp_path,
    smtp,  # noqa: F811
    change,
    why,
):
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    _row(_launcher(tmp_path, config).run_store, "cut1")
    change(config)
    launcher = _start(tmp_path, config)
    step = _alert(launcher, "cut1")
    assert (step.state, step.note) == ("stopped", f"not sent — {why}") and step.ended
    assert step.text == "Emailing a failure alert to 2 test people"
    assert handler.messages == []


def test_alerts_wait_for_settings_that_cannot_be_read(
    tmp_path,
    monkeypatch,
    smtp,  # noqa: F811
):
    """A damaged or locked settings file: the service then runs without any job, so every job
    looks deleted and nobody knows who is to be told — until the file can be read again."""
    monkeypatch.setattr(launcher_module, "_ALERT_WAITS", (0.1,))
    handler, port = smtp
    second = _job(tmp_path, name="second", test=Recipients(to=["dev@corp.example.com"]))
    config = _config(_live_job(tmp_path), smtp_port=port)
    config.jobs = [config.jobs[0], second]
    store = _launcher(tmp_path, config).run_store
    going = dict(status=RunStatus.RUNNING, finished_at=None, owed=False, steps=[])
    _row(store, "cut1")
    _row(store, "killed", job_name="second", **going)  # the power went off
    _row(store, "by-hand", trigger=RunTrigger.MANUAL, **going)
    jobs, config.jobs = config.jobs, []
    launcher = _start(tmp_path, config, wait=False)
    unknown = _alert(launcher, "killed")
    assert (unknown.text, unknown.state) == ("Emailing a failure alert", "running")
    by_hand = launcher.run_store.get("by-hand")
    assert by_hand is not None and by_hand.steps == []
    time.sleep(0.4)
    assert launcher.recovery_alerts.is_alive() and _alert(launcher, "cut1").state == "running"

    config.jobs = jobs  # repaired
    launcher.recovery_alerts.join(30)
    assert len(handler.messages) == 2
    for run_id, people in (("cut1", "2 test people"), ("killed", "1 test person")):
        step = _alert(launcher, run_id)
        assert (step.text, step.state) == (f"Emailing a failure alert to {people}", "ok")


def test_an_alert_does_not_wait_forever_for_the_settings(tmp_path):
    config = _config(_live_job(tmp_path))
    config.jobs = []
    launcher = _launcher(tmp_path, config)
    _row(launcher.run_store, "cut1", hours_ago=60)
    launcher._up_from = time.monotonic() - 47 * 3600
    assert launcher._send_owed_once(first=True) is True  # try again later
    assert _alert(launcher, "cut1").state == "running"
    launcher._up_from = time.monotonic() - 49 * 3600
    assert launcher._send_owed_once(first=True) is False
    step = _alert(launcher, "cut1")
    assert (step.state, step.note) == ("stopped", "not sent — it is more than two days old")


def test_a_run_that_is_just_finishing_sends_its_own(
    tmp_path,
    smtp,  # noqa: F811
):
    handler, port = smtp
    config = _config(_live_job(tmp_path), smtp_port=port)
    launcher = _launcher(tmp_path, config)
    _row(launcher.run_store, "r1")
    with queued_run(launcher, "daily", "r1"):
        assert launcher._send_owed_once(first=True) is False
    assert handler.messages == [] and _alert(launcher, "r1").state == "running"


def test_a_history_cleaned_up_meanwhile_stays_clean(tmp_path, monkeypatch):
    config = _config(_live_job(tmp_path))
    launcher = _launcher(tmp_path, config)
    _row(launcher.run_store, "cut1")

    def deleted_while_sending(*args):
        launcher.run_store.delete_all()
        return {}

    monkeypatch.setattr(alerts, "send", deleted_while_sending)
    assert launcher._send_owed_once(first=True) is False
    assert launcher.run_store.list() == []


# -- the rules on their own ------------------------------------------------------------------


def _owed(n: int, *, hours_ago: float, waiting_since: float | None = None) -> RunRecord:
    record = _run(n, RunStatus.INTERRUPTED, hours_ago=hours_ago)
    since = _iso(hours_ago if waiting_since is None else waiting_since)
    record.steps.append(RunStep(text=f"{alerts.ALERT_STEP} to 1 test person", started=since))
    return record


def test_an_alert_that_waited_is_dropped_only_when_it_has_no_point_any_more():
    record = _owed(5, hours_ago=6, waiting_since=6)
    assert alerts.not_needed(record, [record]) == ""
    worked = _run(4, RunStatus.SUCCESS, hours_ago=2)
    by_hand = worked.model_copy(update={"trigger": RunTrigger.MANUAL})
    assert "worked" in alerts.not_needed(record, [worked, record])
    assert alerts.not_needed(record, [by_hand, record]) == ""
    told = _run(3, RunStatus.INTERRUPTED, hours_ago=1, alerted=True)
    assert "already reported" in alerts.not_needed(record, [told, record])
    other = _run(3, RunStatus.FAILED, hours_ago=1, alerted=True)  # another problem
    assert alerts.not_needed(record, [other, record]) == ""
    before = _run(6, RunStatus.INTERRUPTED, hours_ago=9, alerted=True)
    assert "already reported" in alerts.not_needed(record, [record, before])
    # Two days count from when it was found out — a start missed long ago is news today.
    waited = _owed(5, hours_ago=60, waiting_since=60)
    assert "two days old" in alerts.not_needed(waited, [], up_since=_iso(49))
    assert alerts.not_needed(waited, [waited], up_since=_iso(1)) == ""  # it was switched off
    late = _owed(5, hours_ago=500, waiting_since=0)
    assert alerts.not_needed(late, [late]) == ""


def test_a_clean_up_leaves_a_run_whose_alert_is_still_to_be_sent(tmp_path):
    """A report missed longer ago than the history is kept: the start-up clean-up runs while its
    alert may still be waiting for the mail server."""
    from reportflow.core.maintenance import purge_logs

    store = RunStore(tmp_path / "runs.db")
    owed = _row(store, "missed", hours_ago=24 * 40)
    said = RunStep(text='Emailing "running"', started=_iso(), ended=_iso(), state="ok")
    _row(store, "old", hours_ago=24 * 40, owed=False, steps=[said])
    _row(store, "older-version", hours_ago=24 * 50, owed=False, steps=[])
    _row(store, "recent", hours_ago=24)
    assert purge_logs(30, run_store=store).db_rows == 2
    assert [r.run_id for r in store.list()] == ["recent", "missed"]
    owed.steps[-1].state = "ok"
    store.upsert(owed)
    assert purge_logs(30, run_store=store).db_rows == 1


def test_only_open_alert_steps_are_found_oldest_first(tmp_path):
    store = RunStore(tmp_path / "runs.db")
    _row(store, "newer", hours_ago=1)
    _row(store, "older", hours_ago=2)
    _row(store, "never", owed=False)
    sent = _row(store, "sent")
    sent.steps[-1].state = "ok"
    store.upsert(sent)
    going = [RunStep(text="Refreshing data", started=_iso())]
    _row(store, "going", owed=False, steps=going)
    assert [r.run_id for r in store.list_with_open_step(alerts.ALERT_STEP)] == ["older", "newer"]
    _row(store, "quotes", owed=False, steps=[RunStep(text="Emailing “x”", started=_iso())])
    assert [r.run_id for r in store.list_with_open_step("Emailing “")] == ["quotes"]
