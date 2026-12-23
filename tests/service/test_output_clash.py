"""0.17.1: two jobs in flight at once whose reports would get the same file names. Both used
to write the same files, and one job's recipients were emailed the other job's report."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
from aiosmtpd.controller import Controller

from reportflow.core import explain
from reportflow.core.config.models import AppConfig, Recipients
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunTrigger
from reportflow.service import launcher as launcher_module
from reportflow.service.launcher import Launcher, _file_key, _files_written
from reportflow.service.scheduler import SchedulerService

from .test_launcher import _Capture, _config, _free_port, _job, _launcher
from .test_stop_and_queue import _wait


def _site_job(tmp_path: Path, site: str, **over):
    """One template per site, one report folder, no {job} in the Filename: same names."""
    base = dict(
        name=site,
        input_excel_path=tmp_path / site / "Action Plan.xlsx",
        output_name="{workbook}",
        prod=Recipients(to=[f"{site.split()[0].lower()}@corp.example.com"]),
        subject=site,
        stage="live",
    )
    return _job(tmp_path, **{**base, **over})


def _two(tmp_path: Path, *jobs, port: int = 1) -> tuple[AppConfig, Launcher]:
    config = _config(jobs[0], smtp_port=port)
    config.jobs = list(jobs)
    return config, _launcher(tmp_path, config)


def _names(request) -> list[str]:
    return [task.output_xlsx_path.name for task in request.workbooks]


def test_two_jobs_at_once_never_share_a_file_or_an_email(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "slow")
    monkeypatch.setenv("REPORTFLOW_FAKE_LOG", str(tmp_path))
    monkeypatch.setenv("REPORTFLOW_FAKE_SLEEP", "0.5")
    handler, port = _Capture(), _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        _, launcher = _two(
            tmp_path, _site_job(tmp_path, "Ashton"), _site_job(tmp_path, "Upton"), port=port
        )
        ids = [launcher.submit_job_by_name(n, RunTrigger.SCHEDULED) for n in ("Ashton", "Upton")]
        end = time.monotonic() + 40
        while launcher.inflight_run_ids() and time.monotonic() < end:
            time.sleep(0.05)
    finally:
        controller.stop()
    first, second = (launcher.run_store.get(i) for i in ids)
    assert first is not None and second is not None
    assert first.status is second.status is RunStatus.SUCCESS
    mine = {*first.output_xlsx_paths, *first.pdf_paths, *(first.attachment_paths or [])}
    theirs = {*second.output_xlsx_paths, *second.pdf_paths, *(second.attachment_paths or [])}
    assert mine and theirs and not mine & theirs
    assert all(Path(p).exists() for p in mine | theirs)

    mails = [BytesParser(policy=policy.default).parsebytes(m) for m in handler.messages]
    attached = {m["Subject"]: {p.get_filename() for p in m.iter_attachments()} for m in mails}
    assert attached["Ashton"] == {
        "Action Plan_email.xlsx",
        "Action Plan_Summary.pdf",
        "Action Plan_Detail.pdf",
    }
    assert attached["Upton"] == {
        "Action Plan_Upton_email.xlsx",
        "Action Plan_Upton_Summary.pdf",
        "Action Plan_Upton_Detail.pdf",
    }
    # The run that had to give way says so, in plain words; the other has nothing to say.
    assert first.warnings == []
    (check,) = explain.warnings(second.warnings)
    assert check.headline == (
        "“Ashton” was making a file with the same name at the same time, so this run named its "
        "report “Action Plan_Upton.xlsx”."
    )
    assert "add {job} to the Filename" in check.todo and check.help == "output"


def test_of_two_jobs_due_together_always_the_same_one_keeps_the_name(tmp_path, monkeypatch):
    """Else the file people open from the folder is one site's today and the other's tomorrow."""
    far = ["0 0 1 1 *"]  # not during this test (New Year's night aside)
    config, launcher = _two(
        tmp_path,
        _site_job(tmp_path, "Upton", schedule_crons=far),
        _site_job(tmp_path, "Ashton", schedule_crons=far),
    )
    files, over, resolve = {}, threading.Event(), Launcher._resolve_is_test

    def run(slot, config, job, request, record):
        files[job.name] = _names(request)
        over.wait(20)
        launcher._forget(slot)

    def a_busy_computer(job, trigger):
        if job.name == "Ashton":
            time.sleep(0.3)  # plenty of time for Upton to overtake it
        return resolve(job, trigger)

    monkeypatch.setattr(launcher, "_run_slot", run)
    monkeypatch.setattr(launcher, "_resolve_is_test", a_busy_computer)
    service = SchedulerService(launcher)
    service.start()
    try:
        service.rebuild(config)
        service.scheduler.pause()
        now = datetime.now(UTC)
        for job in config.jobs:
            service.scheduler.get_job(f"{job.name}#0").modify(next_run_time=now)
        service.scheduler.resume()
        _wait(lambda: len(files) == 2)
    finally:
        over.set()
        service.shutdown()
    assert files == {"Ashton": ["Action Plan.xlsx"], "Upton": ["Action Plan_Upton.xlsx"]}


def test_the_names_are_held_until_the_email_is_out(tmp_path, monkeypatch):
    """The email reads the files after the next run was let in, so admission is too short."""
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    config, launcher = _two(tmp_path, _site_job(tmp_path, "Ashton"), _site_job(tmp_path, "Upton"))
    seen = []

    def while_emailing(*args, **kwargs):
        assert launcher.queued_run_ids() == [] and launcher._admitted == []
        slot, request, _ = launcher._prepare(config, config.jobs[1], RunTrigger.SCHEDULED)
        launcher._forget(slot)
        seen.extend(_names(request))
        return ["ashton@corp.example.com"], {}

    monkeypatch.setattr(launcher_module, "send_report", while_emailing)
    record = launcher.run_job_by_name("Ashton", RunTrigger.SCHEDULED)
    assert record.email_sent and seen == ["Action Plan_Upton.xlsx"]
    # Over: the names are free again, and Upton gets the plain one.
    slot, request, later = launcher._prepare(config, config.jobs[1], RunTrigger.SCHEDULED)
    launcher._forget(slot)
    assert _names(request) == ["Action Plan.xlsx"] and later.warnings == []


def test_a_note_about_the_name_stays_beside_the_workers_warnings(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "warn")
    config, launcher = _two(tmp_path, _site_job(tmp_path, "Ashton"), _site_job(tmp_path, "Upton"))
    holder, _, _ = launcher._prepare(config, config.jobs[0], RunTrigger.DRY_RUN)
    record = launcher.run_job_by_name("Upton", RunTrigger.DRY_RUN)
    launcher._forget(holder)
    stored = launcher.run_store.get(record.run_id)
    assert stored is not None and len(stored.warnings) == 2
    assert "“Action Plan_Upton.xlsx” instead" in stored.warnings[0]
    assert "#REF!" in stored.warnings[1]


def test_a_run_that_never_started_says_nothing_about_file_names(tmp_path):
    config, launcher = _two(tmp_path, _site_job(tmp_path, "Ashton"), _site_job(tmp_path, "Upton"))
    holder, _, _ = launcher._prepare(config, config.jobs[0], RunTrigger.SCHEDULED)
    slot, _, record = launcher._prepare(config, config.jobs[1], RunTrigger.SCHEDULED)
    assert record.warnings
    slot.stop_by = "CORP\\tester"
    launcher._record_not_started(config, config.jobs[1], record, slot)
    stored = launcher.run_store.get(record.run_id)
    assert stored is not None and stored.status is RunStatus.STOPPED and stored.warnings == []
    launcher._forget(slot)
    launcher._forget(holder)


def test_a_run_that_cannot_be_prepared_gives_its_names_back(tmp_path, monkeypatch):
    config, launcher = _two(tmp_path, _site_job(tmp_path, "Ashton"), _site_job(tmp_path, "Upton"))

    def no_database(record):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(launcher.run_store, "upsert", no_database)
        with pytest.raises(OSError, match="disk full"):
            launcher._prepare(config, config.jobs[0], RunTrigger.SCHEDULED)
    slot, request, _ = launcher._prepare(config, config.jobs[1], RunTrigger.SCHEDULED)
    launcher._forget(slot)
    assert _names(request) == ["Action Plan.xlsx"]


def _prepared(launcher: Launcher, config: AppConfig):
    """Every job of ``config`` submitted one after the other, none of them finished."""
    runs = [launcher._prepare(config, job, RunTrigger.SCHEDULED) for job in config.jobs]
    for slot, _, _ in runs:
        launcher._forget(slot)
    return [(_names(request), record.warnings) for _, request, record in runs]


def test_the_same_file_is_recognised_however_its_folder_is_written(tmp_path):
    folder = tmp_path / "Reports"
    config, launcher = _two(
        tmp_path,
        _site_job(tmp_path, "Ashton", output_dir=folder, output_name="Daily"),
        _site_job(
            tmp_path,
            "Upton",
            output_dir=f"{str(tmp_path).upper()}/x/../REPORTS",
            output_name="DAILY",
        ),
    )
    (first, _), (second, notes) = _prepared(launcher, config)
    assert first == ["Daily.xlsx"] and second == ["DAILY_Upton.xlsx"] and len(notes) == 1


def test_different_names_and_folders_stay_exactly_as_configured(tmp_path):
    config, launcher = _two(
        tmp_path,
        _site_job(tmp_path, "Ashton", output_name="Daily"),
        _site_job(tmp_path, "Upton", output_name="Daily", output_dir=tmp_path / "elsewhere"),
        _site_job(tmp_path, "Weston", output_name="Weekly"),
    )
    assert _prepared(launcher, config) == [
        (["Daily.xlsx"], []),
        (["Daily.xlsx"], []),
        (["Weekly.xlsx"], []),
    ]


@pytest.mark.parametrize(
    ("first", "second", "becomes"),
    [
        # The attachment copy of one job is the full copy of the other…
        ("Daily", "Daily_email", "Daily_email_Upton.xlsx"),
        # …and a sheet's PDF is the other job's combined PDF.
        ("Daily", "Daily_Summary", "Daily_Summary_Upton.xlsx"),
    ],
)
def test_attachments_and_pdfs_are_kept_apart_too(tmp_path, first, second, becomes):
    upton = _site_job(tmp_path, "Upton", output_name=second)
    upton.workbooks[0].pdf_mode = "combined"
    config, launcher = _two(tmp_path, _site_job(tmp_path, "Ashton", output_name=first), upton)
    assert [names for names, _ in _prepared(launcher, config)] == [["Daily.xlsx"], [becomes]]


def test_a_name_that_is_taken_as_well_gets_a_number(tmp_path):
    config, launcher = _two(
        tmp_path,
        _site_job(tmp_path, "Ashton", output_name="Daily"),
        _site_job(tmp_path, "Weston", output_name="Daily_Upton"),
        _site_job(tmp_path, "Upton", output_name="Daily"),
    )
    assert [names for names, _ in _prepared(launcher, config)] == [
        ["Daily.xlsx"],
        ["Daily_Upton.xlsx"],
        ["Daily_Upton_2.xlsx"],
    ]


def test_the_new_name_is_never_a_source_workbook(tmp_path):
    """No output folder: the reports go where the workbooks are, and "Plan_<job name>.xlsx" is
    just how people name those. The run failed there — or wrote over a third job's workbook."""

    def beside(job, source):
        return _site_job(
            tmp_path,
            job,
            input_excel_path=tmp_path / source,
            output_name="Action Plan",
            output_dir=None,
        )

    config, launcher = _two(
        tmp_path,
        beside("Ashton", "Action Plan_Ashton.xlsx"),
        beside("Upton", "Upton.xlsx"),
        beside("Weston", "action plan_UPTON.xlsx"),
    )
    assert [names for names, _ in _prepared(launcher, config)] == [
        ["Action Plan.xlsx"],
        ["Action Plan_Upton_2.xlsx"],
        ["Action Plan_Weston.xlsx"],
    ]


def test_a_very_long_path_gets_only_a_number(tmp_path):
    """Excel can't save to a path over 218 characters: the job's name must not cause that."""
    room = 218 - len(str(tmp_path / "out" / "_email.xlsx"))
    stem = "R" * (room - 10)
    config, launcher = _two(
        tmp_path,
        _site_job(tmp_path, "Ashton", output_name=stem),
        _site_job(tmp_path, "Upton north and south", output_name=stem),
    )
    assert _prepared(launcher, config)[1][0] == [f"{stem}_2.xlsx"]


def test_several_workbooks_are_one_note(tmp_path):
    def books(site: str) -> list[dict]:
        return [
            {"input_excel_path": tmp_path / site / f"{n}.xlsx", "sheets": [{"name": "Summary"}]}
            for n in ("Sales", "Stock", site)
        ]

    over = dict(input_excel_path=None, sheet_names=None)
    config, launcher = _two(
        tmp_path,
        _site_job(tmp_path, "Ashton", workbooks=books("Ashton"), **over),
        _site_job(tmp_path, "Upton", workbooks=books("Upton"), **over),
    )
    (_, _), (names, notes) = _prepared(launcher, config)
    assert names == ["Sales_Upton.xlsx", "Stock_Upton.xlsx", "Upton.xlsx"]  # the third is free
    (check,) = explain.warnings(notes)
    assert check.headline.endswith("named its report “Sales_Upton.xlsx” (and 1 more).")


@pytest.mark.parametrize("pdf_mode", ["separate", "combined"])
def test_the_files_held_are_the_files_the_worker_writes(tmp_path, pdf_mode):
    """``_files_written`` repeats the worker's naming (the service can't import the Excel
    code): this fails when one of them changes alone."""
    from reportflow.worker.excel import _pdf_path_for_sheet
    from reportflow.worker.runner import _email_xlsx_path

    job = _site_job(tmp_path, "Ashton", output_name="Daily 2026.12.23")
    job.workbooks[0].pdf_mode = pdf_mode
    job.workbooks[0].sheets[0].name = 'Q1|Q2 <"net">'
    config, launcher = _two(tmp_path, job)
    slot, request, _ = launcher._prepare(config, job, RunTrigger.DRY_RUN)
    launcher._forget(slot)
    (task,) = request.workbooks
    written = [task.output_xlsx_path, _email_xlsx_path(task)]
    if pdf_mode == "combined":
        written.append(task.output_xlsx_path.with_suffix(".pdf"))
    else:
        pattern = task.output_pdf_path
        assert pattern is not None
        written += [_pdf_path_for_sheet(pattern, s.name, single=False) for s in task.sheets]
    held = _files_written(job.workbooks[0], task.output_xlsx_path, task.output_pdf_path)
    assert [str(p) for p in held] == [str(p) for p in written]
    assert slot.outputs == {_file_key(p) for p in written}
