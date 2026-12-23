"""Failures must never deliver sheets/formats the user excluded."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from reportflow.core import explain
from reportflow.core.ipc import SheetTask, WorkbookTask, WorkerRequest
from reportflow.worker import runner
from reportflow.worker.excel import ExcelJobError, ExcelRun
from reportflow.worker.runner import _build_workbook, _validate_output_paths


def _request(tmp_path, **over):
    task = WorkbookTask(
        input_excel_path=tmp_path / "source.xlsx",
        output_xlsx_path=tmp_path / "report.xlsx",
        output_pdf_path=tmp_path / "{sheet}.pdf",
        sheets=[SheetTask(name="Report", pdf=False)],
    )
    values = dict(
        run_id="r",
        job_name="j",
        workbooks=[task],
        timeout_seconds=60,
        private_copy=False,  # Excel is mocked here: there is no source file to copy
        result_path=tmp_path / "result.json",
        log_path=tmp_path / "worker.log",
    )
    values.update(over)
    return WorkerRequest(**values)


def _book(*worksheets, chart_tabs=()):
    """A fake book: xlwings' ``sheets`` has the worksheets, Excel's ``Sheets`` every tab."""
    tabs = [SimpleNamespace(Name=name) for name in (*worksheets, *chart_tabs)]
    return SimpleNamespace(
        sheets=[SimpleNamespace(name=name) for name in worksheets],
        api=SimpleNamespace(Sheets=tabs),
    )


def test_required_pi_fails_before_using_pasted_or_cached_workbook(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "disabled_pi_addins", lambda: [])  # not this computer's Excel
    monkeypatch.setattr(runner, "untrusted_pi_addins", lambda: [])
    request = _request(tmp_path, require_pi_datalink=True, fail_if_sheet_has_errors=False)
    run = Mock(spec=ExcelRun)
    run.pi_datalink_connected = False
    with pytest.raises(ExcelJobError, match="Cached or pasted values do not prove a refresh"):
        _build_workbook(run, request, request.workbooks[0])
    run.open_workbook.assert_not_called()


def test_failed_sheet_removal_cannot_produce_an_excel_email_attachment(tmp_path):
    request = _request(tmp_path)
    task = request.workbooks[0]
    run = Mock(spec=ExcelRun)
    run.open_workbook.return_value = _book("Report", "Private data")
    run.scan_error_cells.return_value = {}
    run.settle_warnings = []
    run.freeze_sheets.return_value = []  # 0.16: the freeze reports its warnings
    run.validate_sheets_not_empty.return_value = []
    run.broken_chart_warnings.return_value = []
    run.save_output.return_value = task.output_xlsx_path
    with pytest.raises(ExcelJobError, match="sheet selection failed"):
        _build_workbook(run, request, task)
    # Only the local report was saved; failure prevents returning a delivery manifest.
    assert run.save_output.call_count == 1
    run.close_book.assert_called_once()


def test_a_chart_tab_excel_will_not_remove_is_a_warning_not_a_failure(tmp_path):
    """A workbook with a protected structure keeps its tabs. Such a job worked before 0.17.1
    (the chart tab went out unnoticed), so it goes on working and says so."""
    request = _request(tmp_path)
    task = request.workbooks[0]
    run = Mock(spec=ExcelRun)
    run.open_workbook.return_value = _book("Report", chart_tabs=["Trend"])
    run.scan_error_cells.return_value = {}
    run.settle_warnings = []
    run.freeze_sheets.return_value = []
    run.validate_sheets_not_empty.return_value = []
    run.broken_chart_warnings.return_value = []
    run.opened_read_only = False
    run.save_output.return_value = task.output_xlsx_path
    _, _, _, warnings = _build_workbook(run, request, task)
    assert len(warnings) == 1
    said = explain.warning(warnings[0])
    assert said is not None
    assert said.headline.startswith("“Trend” isn't ticked")


def test_a_broken_chart_is_reported_for_the_file_it_is_broken_in(tmp_path):
    """A chart that isn't emailed as Excel is still in the file in the output folder."""
    request = _request(tmp_path)
    task = request.workbooks[0]
    task.sheets = [SheetTask(name="Report"), SheetTask(name="Trend", excel=False)]
    run = Mock(spec=ExcelRun)
    run.open_workbook.return_value = _book("Report", chart_tabs=["Trend"])
    run.scan_error_cells.return_value = {}
    run.settle_warnings = []
    run.freeze_sheets.return_value = []
    run.validate_sheets_not_empty.return_value = []
    run.export_pdfs.return_value = []
    run.opened_read_only = False
    run.broken_chart_warnings.side_effect = lambda charts, kept, file: [f"{file} chart"]
    run.save_output.return_value = task.output_xlsx_path
    _, _, _, warnings = _build_workbook(run, request, task)
    tabs = ["Report", "Trend"]  # this fake book keeps every tab
    assert run.broken_chart_warnings.call_args_list == [
        call(["Trend"], tabs, "saved"),
        call(tabs, tabs, "emailed"),
    ]
    assert warnings[0] == "saved chart"
    assert warnings[-1] == "emailed chart"


def test_output_cannot_overwrite_another_input(tmp_path):
    request = _request(tmp_path)
    other = request.workbooks[0].model_copy(
        update={
            "input_excel_path": request.workbooks[0].output_xlsx_path,
            "output_xlsx_path": tmp_path / "other.xlsx",
        }
    )
    request.workbooks.append(other)
    with pytest.raises(ExcelJobError, match="refusing to overwrite"):
        _validate_output_paths(request)


def test_sanitized_pdf_name_collisions_are_rejected_before_output(tmp_path):
    request = _request(tmp_path)
    request.workbooks[0].sheets = [SheetTask(name="A<B"), SheetTask(name="A>B")]
    with pytest.raises(ExcelJobError, match="same path"):
        _validate_output_paths(request)
    assert not list(Path(tmp_path).glob("*.pdf"))


def test_combined_pdf_keeps_distinct_sheets_with_same_sanitized_name(tmp_path):
    from pypdf import PdfReader, PdfWriter

    request = _request(tmp_path)
    task = request.workbooks[0]
    task.pdf_mode = "combined"
    task.sheets = [SheetTask(name="A<B", excel=False), SheetTask(name="A>B", excel=False)]
    run = Mock(spec=ExcelRun)
    run.open_workbook.return_value = _book()
    run.broken_chart_warnings.return_value = []
    run.scan_error_cells.return_value = {}
    run.settle_warnings = []
    run.freeze_sheets.return_value = []  # 0.16: the freeze reports its warnings
    run.validate_sheets_not_empty.return_value = []
    run.save_output.return_value = task.output_xlsx_path

    def export(book, names, output):
        with PdfWriter() as writer:
            writer.add_blank_page(width=100 if names[0] == "A<B" else 200, height=300)
            writer.write(output)
        return [output]

    run.export_pdfs.side_effect = export
    _, pdfs, attachments, _ = _build_workbook(run, request, task)
    assert attachments == pdfs
    assert [float(page.mediabox.width) for page in PdfReader(pdfs[0]).pages] == [100, 200]
