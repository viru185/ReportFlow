"""Failure alerts (0.17): when a SCHEDULED run fails, the job's Test recipients hear about it.

Nobody is watching when a scheduled report fails at 07:00, and until 0.17 nobody heard: the
report simply didn't arrive. Now the people who test the job — its Test To/Cc/Bcc, resolved
through :func:`~reportflow.core.email.sender.resolve_recipients`, the one guard that keeps
production recipients out — get one plain email: what happened, what to do, where it stopped.
When a later scheduled run works again, they get a short "working again" email.

Rules (all decided from the run history — there is no other state):

* Only scheduled runs; never a run someone started (they are watching it) or stopped.
* Failed, timed out, crashed, or interrupted by a server restart.
* The same problem again within a day is not repeated: a job that runs every 15 minutes
  sends one alert, not 96. A different problem, or a day later, alerts again.
* "Working again" only after a failure that was actually alerted.
* An alert that is due is first saved as an open step of its run (0.17.1). A service that is
  stopping sends nothing — it has to stop fast — and one that is killed can't: the next start
  finds the open step and sends it, trying again while the mail server can't be reached (right
  after a boot the network is often not up yet). If the alert has no point any more by then
  (:func:`not_needed`), the step is closed saying why. A run without one is never alerted later,
  so history from before 0.17.1 stays quiet.

The run itself records what was sent as a step ("Emailed a failure alert to 2 test people"),
so the run history shows it and the next run can tell.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import datetime, timedelta
from email.message import EmailMessage
from html import escape

from reportflow.core import explain
from reportflow.core.config.models import AppConfig, JobConfig
from reportflow.core.email.sender import resolve_recipients, send_message
from reportflow.core.ipc.contract import FAILURE_STATUSES, RunStatus, RunStep
from reportflow.core.state.models import RunRecord, RunTrigger

ALERT_STEP = explain.ALERT_STEP
RECOVERY_STEP = explain.RECOVERY_STEP
# The same problem is not alerted twice within this long.
REPEAT_AFTER = timedelta(hours=24)
# An alert that couldn't be sent for this long is old news.
TOO_LATE_AFTER = timedelta(hours=48)


def _started(record: RunRecord) -> datetime | None:
    try:
        return datetime.fromisoformat(record.started_at or "")
    except ValueError:
        return None


def _when(record: RunRecord) -> str:
    at = _started(record)
    return f"{at:%a} {at.day} {at:%b %Y, %H:%M}" if at else "an unknown time"


def alerted(record: RunRecord) -> bool:
    """Did this run's failure alert go out? ("warning": it reached some of the people.)"""
    return any(s.text.startswith(ALERT_STEP) and s.state in ("ok", "warning") for s in record.steps)


def owed_step(config: AppConfig, job: JobConfig | None, *, waits: bool = True) -> RunStep:
    """The open step of an alert that is due and not sent yet; ``waits``: it isn't sent right
    now, so say when. (Without a job: the settings can't be read, so nobody knows yet who gets
    it.)"""
    text = ALERT_STEP
    if job is not None:
        n = len(resolve_recipients(job, config, is_test=True).all_addresses())
        text = f"{ALERT_STEP} to {n} test {'person' if n == 1 else 'people'}"
    return RunStep(
        text=text,
        started=datetime.now().isoformat(timespec="seconds"),
        note="it goes out as soon as ReportFlow is running and can reach the mail server"
        if waits
        else "",
    )


def owed(record: RunRecord) -> RunStep | None:
    """This run's alert that is still to be sent."""
    return next(
        (s for s in record.steps if s.text.startswith(ALERT_STEP) and s.state == "running"), None
    )


def too_late(since: str | None) -> bool:
    """Is this moment so long ago that an alert about it helps nobody any more?"""
    try:
        return datetime.now() - datetime.fromisoformat(since or "") > TOO_LATE_AFTER
    except ValueError:
        return True


def not_needed(record: RunRecord, history: Iterable[RunRecord], *, up_since: str = "") -> str:
    """Why an alert that had to wait has no point any more; "" when it still has.
    ``history`` is the job's runs, newest first. ``up_since``: when this service started — the
    time before that doesn't count, nobody could be told then."""
    step = owed(record)
    if step is None or too_late(max(step.started, up_since)):
        return "it is more than two days old"
    runs = list(history)
    at = next((i for i, r in enumerate(runs) if r.run_id == record.run_id), len(runs))
    since = [r for r in runs[:at] if r.trigger is RunTrigger.SCHEDULED]
    if any(r.status is RunStatus.SUCCESS for r in since):
        return "a later scheduled run worked"
    if any(alerted(r) and _problem(r) == _problem(record) for r in since):
        return "a later run already reported the same problem"
    if not should_alert(record, failures_before(runs, record)):
        return "the same problem was already reported"
    return ""


def failures_before(history: Iterable[RunRecord], current: RunRecord) -> list[RunRecord]:
    """The scheduled runs that failed in a row just before ``current``, newest first.

    ``history`` is the job's runs, newest first. Runs someone started don't count either
    way, and a stopped run neither ends nor extends the streak."""
    runs = list(history)
    at = next((i for i, r in enumerate(runs) if r.run_id == current.run_id), None)
    if at is not None:
        # The history's own order: two runs started in the same second still come in order.
        earlier = runs[at + 1 :]
    else:
        earlier = [r for r in runs if (r.started_at or "") < (current.started_at or "")]
    streak: list[RunRecord] = []
    for record in earlier:
        if record.trigger is not RunTrigger.SCHEDULED:
            continue
        if record.status in FAILURE_STATUSES:
            streak.append(record)
        elif record.status in (RunStatus.RUNNING, RunStatus.STOPPED):
            continue
        else:
            break
    return streak


def _problem(record: RunRecord) -> tuple[str, str]:
    """What went wrong, for "the same problem again": the plain headline, and for an error
    the catalogue doesn't know (all read "ReportFlow stopped while …") its own first line."""
    plain = explain.run_or_raw(record)
    return plain.headline, plain.detail


def should_alert(current: RunRecord, streak: list[RunRecord]) -> bool:
    if current.trigger is not RunTrigger.SCHEDULED or current.status not in FAILURE_STATUSES:
        return False
    problem = _problem(current)
    now = _started(current) or datetime.now()
    for earlier in streak:
        at = _started(earlier)
        if (
            alerted(earlier)
            and _problem(earlier) == problem
            and at is not None
            and now - at < REPEAT_AFTER
        ):
            return False
    return True


def should_say_working_again(current: RunRecord, streak: list[RunRecord]) -> bool:
    return (
        current.trigger is RunTrigger.SCHEDULED
        and current.status is RunStatus.SUCCESS
        and any(alerted(r) for r in streak)
    )


def _message(
    config: AppConfig, job: JobConfig, subject: str, lines: list[tuple[str, str]], foot: str
) -> tuple[EmailMessage, list[str]]:
    """A short plain email: (label, text) lines, then a muted footer. Test recipients only."""
    recipients = resolve_recipients(job, config, is_test=True)
    msg = EmailMessage()
    msg["From"] = config.smtp.from_address or config.smtp.username or "reportflow@localhost"
    msg["Subject"] = subject
    if recipients.to:
        msg["To"] = ", ".join(recipients.to)
    if recipients.cc:
        msg["Cc"] = ", ".join(recipients.cc)
    text = "\n\n".join(f"{label}: {value}" if label else value for label, value in lines)
    msg.set_content(f"{text}\n\n-- \n{foot}\n")
    rows = "".join(
        '<p style="margin:0 0 12px 0;">'
        + (f'<span style="color:#555;">{escape(label)}:</span> ' if label else "")
        + escape(value)
        + "</p>"
        for label, value in lines
    )
    html = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#111;">'
        f'{rows}<p style="margin:18px 0 0 0;font-size:12px;color:#666;">{escape(foot)}</p></div>'
    )
    msg.add_alternative(html, subtype="html")
    return msg, recipients.all_addresses()


_FOOT = (
    "You get this because you are one of this job's Test recipients in ReportFlow. "
    "Production recipients never get these. They can be switched off in ReportFlow under "
    "File → Settings → Email."
)


def build_failure_alert(
    config: AppConfig, job: JobConfig, record: RunRecord
) -> tuple[EmailMessage, list[str]]:
    plain = explain.run_or_raw(record)
    host = os.environ.get("COMPUTERNAME", "the server")
    did = "start" if explain.never_started(record) else "work"
    lines = [
        ("", f"The scheduled run of “{job.name}” on {_when(record)} did not {did}."),
        ("What happened", plain.headline),
    ]
    if plain.todo:
        lines.append(("What to do", plain.todo))
    step = explain.last_step(record)
    if step:
        lines.append(("Where it stopped", step))
    lines.append(
        (
            "",
            "The report was not emailed to its recipients. ReportFlow → this job's card → "
            f"Logs has the whole story (run {record.run_id} on {host}).",
        )
    )
    subject = f"[REPORT FAILED] {job.name} — {_when(record)}"
    return _message(config, job, subject, lines, _FOOT)


def build_working_again(
    config: AppConfig, job: JobConfig, record: RunRecord, streak: list[RunRecord]
) -> tuple[EmailMessage, list[str]]:
    first = streak[-1]
    times = len(streak)
    lines = [
        (
            "",
            f"The scheduled run of “{job.name}” on {_when(record)} worked"
            + (", and the report was emailed as usual." if record.email_sent else "."),
        ),
        (
            "",
            f"It had not worked since {_when(first)} "
            f"({times} scheduled run{'' if times == 1 else 's'}).",
        ),
    ]
    subject = f"[WORKING AGAIN] {job.name}"
    return _message(config, job, subject, lines, _FOOT)


def send(config: AppConfig, message: EmailMessage, envelope: list[str]) -> dict[str, str]:
    """Send it; returns the addresses the mail server refused (see ``send_message``)."""
    return send_message(config.smtp, message, envelope)
