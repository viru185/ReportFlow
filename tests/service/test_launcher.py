"""Launcher orchestration tests using a fake worker (no Excel)."""

from __future__ import annotations

import socket
import sys
from pathlib import Path

from aiosmtpd.controller import Controller

from reportflow.core.config.models import (
    AppConfig,
    AppSettings,
    JobConfig,
    Recipients,
    SmtpConfig,
    TestSettings,
)
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunStore, RunTrigger
from reportflow.service.launcher import (
    Launcher,
    default_worker_command,
    resolve_output_paths,
)

FAKE = str(Path(__file__).parent / "fake_worker.py")


def _job(tmp_path: Path, **over) -> JobConfig:
    # Legacy single-workbook keys on purpose: they also exercise the config migration.
    base = dict(
        name="daily",
        input_excel_path=tmp_path / "t.xlsx",
        output_dir=tmp_path / "out",
        output_name="{run_id}",
        sheet_names=["Summary", "Detail"],
        subject="Daily",
        prod=Recipients(to=["boss@corp.example.com"]),
        test=Recipients(to=["dev@corp.example.com"]),
    )
    base.update(over)
    return JobConfig(**{k: v for k, v in base.items() if v is not None})


def _config(job: JobConfig, *, smtp_port: int = 25, timeout: int = 30) -> AppConfig:
    return AppConfig(
        app=AppSettings(max_global_concurrency=2, default_timeout_seconds=timeout),
        smtp=SmtpConfig(host="127.0.0.1", port=smtp_port, use_starttls=False, username=""),
        test=TestSettings(),
        jobs=[job],
    )


def _launcher(tmp_path, config) -> Launcher:
    store = RunStore(tmp_path / "runs.db")
    return Launcher(store, lambda: config, worker_command=[sys.executable, FAKE])


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Capture:
    def __init__(self):
        self.envelopes = []
        self.messages = []

    async def handle_DATA(self, server, session, envelope):
        self.envelopes.append(list(envelope.rcpt_tos))
        self.messages.append(envelope.content)
        return "250 OK"


def _freeze(monkeypatch, service_exe):
    """Simulate a frozen service exe at the given path."""
    import sys as _sys

    monkeypatch.setattr(_sys, "frozen", True, raising=False)
    monkeypatch.setattr(_sys, "executable", str(service_exe))
    monkeypatch.delenv("REPORTFLOW_WORKER_CMD", raising=False)


def test_frozen_worker_resolves_installer_layout(tmp_path, monkeypatch):
    # {app}\service\reportflow-service.exe + {app}\worker\reportflow-worker.exe (siblings)
    (tmp_path / "service").mkdir()
    (tmp_path / "worker").mkdir()
    service_exe = tmp_path / "service" / "reportflow-service.exe"
    service_exe.write_bytes(b"x")
    worker_exe = tmp_path / "worker" / "reportflow-worker.exe"
    worker_exe.write_bytes(b"x")

    _freeze(monkeypatch, service_exe)
    assert default_worker_command() == [str(worker_exe)]


def test_frozen_worker_resolves_beside_service(tmp_path, monkeypatch):
    service_exe = tmp_path / "reportflow-service.exe"
    service_exe.write_bytes(b"x")
    worker_exe = tmp_path / "reportflow-worker.exe"
    worker_exe.write_bytes(b"x")

    _freeze(monkeypatch, service_exe)
    assert default_worker_command() == [str(worker_exe)]


def test_frozen_worker_missing_raises_with_all_paths(tmp_path, monkeypatch):
    (tmp_path / "service").mkdir()
    service_exe = tmp_path / "service" / "reportflow-service.exe"
    service_exe.write_bytes(b"x")

    _freeze(monkeypatch, service_exe)
    import pytest as _pytest

    with _pytest.raises(FileNotFoundError) as exc:
        default_worker_command()
    message = str(exc.value)
    assert "worker executable not found" in message
    assert str(tmp_path / "worker" / "reportflow-worker.exe") in message
    assert "Reinstall" in message


def test_missing_worker_records_actionable_error(tmp_path, monkeypatch):
    launcher = Launcher(
        RunStore(tmp_path / "runs.db"),
        lambda: _config(_job(tmp_path)),
        worker_command=[str(tmp_path / "does-not-exist.exe")],
    )
    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.CRASHED
    assert "worker executable not found" in (rec.error_summary or "")
    assert "does-not-exist.exe" in (rec.error_summary or "")


def test_resolve_output_paths_with_folder_and_stem(tmp_path):
    from datetime import datetime

    job = _job(tmp_path, output_dir=tmp_path / "reports", output_name="{job}_{date}")
    now = datetime(2026, 7, 7, 6, 0, 0)
    [(xlsx, pdf)] = resolve_output_paths(job, run_id="abc", now=now)
    assert xlsx == tmp_path / "reports" / "daily_20260707.xlsx"
    assert pdf == tmp_path / "reports" / "daily_20260707_{sheet}.pdf"


def test_resolve_output_paths_defaults_next_to_input(tmp_path):
    from datetime import datetime

    job = _job(tmp_path, output_dir=None, output_name=None)
    now = datetime(2026, 7, 7, 6, 0, 0)
    [(xlsx, pdf)] = resolve_output_paths(job, run_id="abc", now=now)
    # input is tmp_path/t.xlsx -> outputs land next to it with the default stem, which
    # carries the time so a second run on the same day doesn't overwrite the first
    assert xlsx == tmp_path / "daily_20260707_060000.xlsx"
    assert pdf == tmp_path / "daily_20260707_060000_{sheet}.pdf"


def test_output_name_tokens():
    from datetime import datetime

    from reportflow.core.output_names import expand_output_name, overwrites_same_day

    now = datetime(2026, 10, 7, 6, 15, 30)
    name = expand_output_name(
        "{job}-{date}-{time}-{datetime}-{run_id}-{workbook}",
        job_name="Sales",
        run_id="r1",
        now=now,
        workbook="Plant A",
    )
    assert name == "Sales-20261007-061530-20261007_061530-r1-Plant A"
    assert overwrites_same_day("{job}_{date}")
    assert not overwrites_same_day("{job}_{date}_{time}")
    assert not overwrites_same_day("{job}_{datetime}")


def test_resolve_output_paths_no_pdf_when_no_sheet_wants_one(tmp_path):
    from datetime import datetime

    job = _job(tmp_path, generate_pdf=False)  # legacy flag -> every sheet pdf=False
    [(xlsx, pdf)] = resolve_output_paths(job, run_id="abc", now=datetime(2026, 7, 7))
    assert xlsx.name.endswith(".xlsx")
    assert pdf is None


def _two_workbooks(tmp_path, second: Path | None = None) -> list[dict]:
    return [
        {"input_excel_path": tmp_path / "Sales.xlsx", "sheets": [{"name": "Summary"}]},
        {
            "input_excel_path": second or tmp_path / "Stock.xlsx",
            "sheets": [{"name": "Detail", "pdf": False}],
        },
    ]


def test_resolve_output_paths_multi_workbook_names_each_output(tmp_path):
    from datetime import datetime

    job = JobConfig(
        name="daily",
        workbooks=_two_workbooks(tmp_path),
        output_dir=tmp_path / "out",
        output_name="{job}_{date}",
        prod=Recipients(to=["boss@corp.example.com"]),
        test=Recipients(to=["dev@corp.example.com"]),
    )
    outputs = resolve_output_paths(job, run_id="abc", now=datetime(2026, 7, 7))
    # Several outputs must not overwrite each other: _{workbook} is appended automatically.
    assert [x.name for x, _ in outputs] == [
        "daily_20260707_Sales.xlsx",
        "daily_20260707_Stock.xlsx",
    ]
    assert outputs[0][1] is not None and outputs[1][1] is None  # Stock wants no PDF


def test_resolve_output_paths_same_file_name_in_two_folders(tmp_path):
    from datetime import datetime

    other = tmp_path / "other" / "Sales.xlsx"
    job = JobConfig(
        name="daily",
        workbooks=_two_workbooks(tmp_path, second=other),
        output_dir=tmp_path / "out",
        prod=Recipients(to=["boss@corp.example.com"]),
        test=Recipients(to=["dev@corp.example.com"]),
    )
    outputs = resolve_output_paths(job, run_id="abc", now=datetime(2026, 7, 7))
    first, second = (x.name for x, _ in outputs)
    assert first != second and second == first.replace(".xlsx", "_2.xlsx")


def test_multi_workbook_run_attaches_every_output(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    job = _job(
        tmp_path,
        input_excel_path=None,
        sheet_names=None,
        workbooks=_two_workbooks(tmp_path),
        on_workbook_failure="send_partial",
    )
    launcher = _launcher(tmp_path, _config(job))
    slot, request, _ = launcher._prepare(_config(job), job, RunTrigger.DRY_RUN)
    launcher._forget(slot)  # only the request is looked at here
    assert request.continue_on_workbook_failure is True
    assert [w.input_excel_path.name for w in request.workbooks] == ["Sales.xlsx", "Stock.xlsx"]

    rec = launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)
    assert rec.status is RunStatus.SUCCESS
    assert len(rec.output_xlsx_paths) == 2 and rec.output_xlsx == rec.output_xlsx_paths[0]
    assert all(Path(p).exists() for p in rec.output_xlsx_paths)
    assert len(rec.pdf_paths) == 1  # only Sales' Summary asked for a PDF
    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None and stored.output_xlsx_paths == rec.output_xlsx_paths
    assert launcher._email_context(job, rec)["workbooks"] == ["Sales.xlsx", "Stock.xlsx"]


def test_testing_stage_run_emails_test_recipients(tmp_path, monkeypatch):
    """A testing-stage job's manual run emails ONLY the test recipients ([TEST] flow)."""
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    handler = _Capture()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        job = _job(tmp_path)  # stage defaults to "testing"
        launcher = _launcher(tmp_path, _config(job, smtp_port=port))
        rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)
    finally:
        controller.stop()

    assert rec.status is RunStatus.SUCCESS
    assert rec.is_test is True  # stage decides, not the caller
    assert rec.email_sent is True
    assert rec.email_note == "sent to 1 test recipient(s) — job is in Testing"
    assert handler.envelopes and set(handler.envelopes[0]) == {"dev@corp.example.com"}
    assert len(rec.pdf_paths) == 2
    assert Path(rec.output_xlsx).exists()


def test_scheduled_run_in_testing_also_emails_test_recipients(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    handler = _Capture()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        job = _job(tmp_path)
        launcher = _launcher(tmp_path, _config(job, smtp_port=port))
        rec = launcher.run_job_by_name("daily", RunTrigger.SCHEDULED)
    finally:
        controller.stop()

    assert rec.is_test is True
    assert handler.envelopes and set(handler.envelopes[0]) == {"dev@corp.example.com"}


def test_pdf_only_email_uses_manifest_and_keeps_local_excel(tmp_path, monkeypatch):
    from email import policy
    from email.parser import BytesParser

    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    handler = _Capture()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    job = _job(tmp_path)
    job.workbooks[0].pdf_mode = "combined"
    for sheet in job.workbooks[0].sheets:
        sheet.excel = False
    controller.start()
    try:
        launcher = _launcher(tmp_path, _config(job, smtp_port=port))
        rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)
    finally:
        controller.stop()
    assert rec.email_sent and Path(rec.output_xlsx).exists()
    message = BytesParser(policy=policy.default).parsebytes(handler.messages[0])
    attached_names = [part.get_filename() for part in message.iter_attachments()]
    assert attached_names == [Path(rec.pdf_paths[0]).name]
    assert rec.attachment_paths == rec.pdf_paths
    stored = launcher.run_store.get(rec.run_id)
    assert stored.attachment_paths == rec.attachment_paths
    context = launcher._email_context(job, stored)
    assert context["attachments"] == attached_names and context["attachment_count"] == 1
    assert handler.envelopes == [["dev@corp.example.com"]]


def test_no_attachments_builds_locally_without_attempting_email(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    job = _job(tmp_path)
    for sheet in job.workbooks[0].sheets:
        sheet.excel = sheet.pdf = False
    launcher = _launcher(tmp_path, _config(job, smtp_port=1))
    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)
    assert rec.status is RunStatus.SUCCESS and Path(rec.output_xlsx).exists()
    assert rec.attachment_paths == []
    assert not rec.email_sent and rec.email_note == "not sent — no attachments selected"


def test_live_stage_run_emails_production(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    handler = _Capture()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        job = _job(tmp_path, stage="live")
        launcher = _launcher(tmp_path, _config(job, smtp_port=port))
        rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)
    finally:
        controller.stop()

    assert rec.is_test is False
    assert rec.email_sent is True
    assert rec.email_note == "sent to 1 production recipient(s)"
    assert handler.envelopes and set(handler.envelopes[0]) == {"boss@corp.example.com"}


def test_dry_run_never_emails_even_when_live(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    job = _job(tmp_path, stage="live")
    launcher = _launcher(tmp_path, _config(job))

    rec = launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)

    assert rec.status is RunStatus.SUCCESS
    assert rec.email_sent is False
    assert rec.email_note == "not sent — build only"


def test_smtp_down_records_failed_note_without_failing_run(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    # SMTP points at a refused port -> send raises -> run still succeeds, note says failed.
    job = _job(tmp_path, stage="live")
    launcher = _launcher(tmp_path, _config(job, smtp_port=1))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.SUCCESS
    assert rec.email_sent is False
    assert (rec.email_note or "").startswith("failed:")


def test_fail_records_failed_and_no_email(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    job = _job(tmp_path, stage="live")
    launcher = _launcher(tmp_path, _config(job))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.FAILED
    assert rec.email_sent is False
    assert rec.email_note == "not sent — run did not succeed"
    assert "boom" in (rec.error_summary or "")


def test_crash_without_result_is_crashed(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "crash")
    launcher = _launcher(tmp_path, _config(_job(tmp_path)))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.CRASHED
    assert rec.exit_code == 3


def test_timeout_kills_and_records_timed_out(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "hang")
    job = _job(tmp_path)
    launcher = _launcher(tmp_path, _config(job, timeout=1))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.TIMED_OUT
    assert "timed out" in (rec.error_summary or "")
    # The history line says what to do about it.
    assert "raise Time limit in Edit → Advanced" in (rec.error_summary or "")


def test_warnings_surface_on_record_and_email_context(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "warn")
    job = _job(tmp_path)
    launcher = _launcher(tmp_path, _config(job))

    rec = launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)  # build only: no email try

    assert rec.status is RunStatus.SUCCESS  # delivered despite error cells
    assert rec.warnings and "#REF!" in rec.warnings[0]
    # The email template can render them too.
    ctx = launcher._email_context(job, rec)
    assert ctx["warnings"] == rec.warnings


def test_duration_lands_on_record_and_in_email_context(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    job = _job(tmp_path)
    launcher = _launcher(tmp_path, _config(job))

    rec = launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)

    assert isinstance(rec.duration_seconds, float) and rec.duration_seconds >= 0
    ctx = launcher._email_context(job, rec)
    # A real number renders (e.g. "3" or "3.4") — never the old "" that made "Duration  s".
    assert ctx["duration_seconds"] not in ("", "?", None)
    float(ctx["duration_seconds"])  # parseable
    # And it survives the SQLite round-trip along with warnings.
    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None and stored.duration_seconds == rec.duration_seconds


def test_run_history_persisted(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    config = _config(_job(tmp_path))
    launcher = _launcher(tmp_path, config)
    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None and stored.status is RunStatus.SUCCESS
    assert launcher.run_store.latest_for_job("daily").run_id == rec.run_id


def test_missing_linked_template_is_a_warning_not_a_silent_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    job = _job(tmp_path, stage="live", email_template_path=tmp_path / "moved-away.html")
    launcher = _launcher(tmp_path, _config(job, smtp_port=1))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.SUCCESS
    assert any("email template not found" in w for w in rec.warnings)


def test_stage_placeholder_says_production_for_a_promoted_job(tmp_path):
    """The stored value stays "live"; what people read is "Production" (0.12)."""
    from reportflow.core.state import RunRecord

    job = _job(tmp_path, stage="live")
    record = RunRecord(
        run_id="r1",
        job_name="daily",
        trigger=RunTrigger.MANUAL,
        status=RunStatus.SUCCESS,
        started_at="2026-11-20T06:00:00",
    )
    assert Launcher._email_context(job, record)["stage"] == "Production"
    assert Launcher._email_context(_job(tmp_path), record)["stage"] == "Testing"


def _old_report(launcher: Launcher, folder: Path, days_ago: int) -> Path:
    """A report an earlier run of 'daily' wrote ``days_ago`` days ago."""
    from datetime import datetime, timedelta

    from reportflow.core.report_cleanup import record_run_files

    folder.mkdir(parents=True, exist_ok=True)
    old = folder / "old_report.xlsx"
    old.write_bytes(b"PK old")
    when = (datetime.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")
    record_run_files(
        launcher.run_store, job_name="daily", run_id="old", finished_at=when, ok=True, files=[old]
    )
    return old


def test_a_run_records_its_files_and_deletes_old_reports_when_asked(tmp_path):
    job = _job(tmp_path, delete_reports_after_days=30)
    launcher = _launcher(tmp_path, _config(job))
    old = _old_report(launcher, tmp_path / "out", 45)
    recent = tmp_path / "out" / "keep_me.xlsx"
    recent.write_bytes(b"not ReportFlow's")

    rec = launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)
    assert rec.status is RunStatus.SUCCESS
    made = {*rec.output_xlsx_paths, *rec.pdf_paths, *(rec.attachment_paths or [])}
    assert made and all(Path(p).exists() for p in made)
    assert not old.exists()  # older than 30 days, and this run made a newer report
    assert recent.exists()
    tracked = {f.path for f in launcher.run_store.report_files("daily")}
    assert tracked == made


def test_old_reports_stay_when_the_job_does_not_ask(tmp_path):
    job = _job(tmp_path)  # off by default
    launcher = _launcher(tmp_path, _config(job))
    old = _old_report(launcher, tmp_path / "out", 400)
    rec = launcher.run_job_by_name("daily", RunTrigger.DRY_RUN)
    assert rec.status is RunStatus.SUCCESS and old.exists()
    assert len(launcher.run_store.report_files("daily")) > 1  # still recorded, in case it's on


def test_the_pi_datalink_auto_fix_setting_reaches_the_worker(tmp_path):
    job = _job(tmp_path)
    config = _config(job)
    launcher = _launcher(tmp_path, config)
    slot, request, _ = launcher._prepare(config, job, RunTrigger.DRY_RUN)
    launcher._forget(slot)
    assert request.auto_fix_pi_datalink is False  # off by default
    config.app.auto_fix_pi_datalink = True
    slot, request, _ = launcher._prepare(config, job, RunTrigger.DRY_RUN)
    launcher._forget(slot)
    assert request.auto_fix_pi_datalink is True
