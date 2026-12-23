"""0.17.1: a mail server that takes a report for some addresses and refuses others. The
report went out, but the run has to say who didn't get it (it used to claim everybody did)."""

from __future__ import annotations

import pytest
from aiosmtpd.controller import Controller

from reportflow.core import explain
from reportflow.core.config.models import Recipients
from reportflow.core.email import alerts
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunTrigger

from .test_launcher import _Capture, _config, _free_port, _job, _launcher

GOOD, GONE = "boss@corp.example.com", "gone@corp.example.com"


class _Picky(_Capture):
    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        if address == GONE:
            return "550 5.1.1 user unknown"
        envelope.rcpt_tos.append(address)
        return "250 OK"


@pytest.fixture
def smtp():
    handler, port = _Picky(), _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        yield handler, port
    finally:
        controller.stop()


def test_the_run_names_the_people_the_mail_server_refused(tmp_path, monkeypatch, smtp):
    handler, port = smtp
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    job = _job(
        tmp_path, stage="live", prod=Recipients(to=[GOOD, GONE], cc=["ops@corp.example.com"])
    )
    launcher = _launcher(tmp_path, _config(job, smtp_port=port))
    rec = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)

    assert handler.envelopes == [[GOOD, "ops@corp.example.com"]]
    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None
    # It was sent, so the run is still a success — with something to check.
    assert stored.status is RunStatus.SUCCESS and stored.email_sent is True
    assert stored.email_note == (
        f"sent to 2 of 3 production recipient(s) — refused: {GONE} (550 5.1.1 user unknown)"
    )
    step = stored.steps[-1]
    assert (step.text, step.state) == ("Emailing 2 of 3 people", "warning")
    (check,) = explain.warnings(stored.warnings)
    assert check.headline == (
        f"The mail server refused {GONE}, so only 2 of 3 people got the email."
    )
    assert explain.run(stored).headline == (
        "Built and emailed to 2 of 3 people, with 1 thing to check."
    )


def test_a_failure_alert_that_reached_someone_counts_as_sent(tmp_path, monkeypatch, smtp):
    handler, port = smtp
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    job = _job(tmp_path, test=Recipients(to=["dev@corp.example.com", GONE]))
    launcher = _launcher(tmp_path, _config(job, smtp_port=port))
    first = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    step = first.steps[-1]
    assert step.text == "Emailing a failure alert to 1 of 2 test people"
    assert step.state == "warning" and GONE in (step.note or "")
    assert alerts.alerted(first)
    launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)  # the same problem again: quiet
    assert len(handler.messages) == 1
