"""A sheet of charts only is not "empty" (Mahan server, Dec 2026: the "GRAPHS" sheet failed every
run with "came out EMPTY"). CI tests use fake shapes; the ``excel`` ones build a real workbook."""

from __future__ import annotations

from types import SimpleNamespace

import openpyxl
import pytest
from openpyxl.chart import BarChart, Reference

from reportflow.core.ipc import RunStatus, SheetTask
from reportflow.worker.excel import ExcelJobError, ExcelRun, _drawn_content

# Office MsoShapeType values used below.
CHART, GROUP, FORM_CONTROL, PICTURE, AUTOSHAPE, COMMENT = 3, 6, 8, 13, 1, 4


def _sheet_api(*types: int, broken: bool = False):
    if broken:

        class Unreadable:
            @property
            def Shapes(self):  # noqa: N802 — COM name
                raise RuntimeError("RPC server unavailable")

        return Unreadable()
    items = [SimpleNamespace(Type=t) for t in types]
    shapes = SimpleNamespace(Count=len(items), Item=lambda i: items[i - 1])
    return SimpleNamespace(Shapes=shapes)


def test_charts_pictures_and_groups_are_content():
    assert _drawn_content(_sheet_api(CHART, CHART, PICTURE)) == ["chart", "chart", "picture"]
    assert _drawn_content(_sheet_api(GROUP)) == ["group"]


def test_buttons_comments_and_plain_shapes_are_not_content():
    assert _drawn_content(_sheet_api(FORM_CONTROL, COMMENT, AUTOSHAPE)) == []
    assert _drawn_content(_sheet_api()) == []
    assert _drawn_content(_sheet_api(broken=True)) == []  # unreadable: nothing, never a crash


def _book(**sheets):
    """A fake book: name -> (cell values, shape types)."""
    return SimpleNamespace(
        sheets={
            name: SimpleNamespace(used_range=SimpleNamespace(value=values), api=_sheet_api(*types))
            for name, (values, types) in sheets.items()
        }
    )


def test_the_check_passes_a_chart_only_sheet_and_still_fails_a_blank_one():
    run = ExcelRun()
    book = _book(
        Data=([[1, 2], [3, 4]], ()),
        GRAPHS=(None, (CHART, CHART)),
        Blank=(None, ()),
        ButtonOnly=([[None, ""]], (FORM_CONTROL,)),
    )
    run.validate_sheets_not_empty(book, ["Data", "GRAPHS"])  # no error
    for name in ("Blank", "ButtonOnly"):
        with pytest.raises(ExcelJobError, match=rf"sheet '{name}' came out EMPTY .*no cell"):
            run.validate_sheets_not_empty(book, ["Data", name])


# -- real Excel ---------------------------------------------------------------------------


def _chart_workbook(path) -> None:
    """Data on one sheet, a chart of it on "GRAPHS" (no cells at all), and a blank sheet."""
    wb = openpyxl.Workbook()
    data = wb.active
    data.title = "Data"
    data.append(["Zone", "Value"])
    for i in range(1, 6):
        data.append([f"Z{i}", i * 10])
    graphs = wb.create_sheet("GRAPHS")
    chart = BarChart()
    chart.add_data(Reference(data, min_col=2, min_row=1, max_row=6), titles_from_data=True)
    chart.set_categories(Reference(data, min_col=1, min_row=2, max_row=6))
    graphs.add_chart(chart, "B2")
    wb.create_sheet("Blank")
    wb.save(path)


@pytest.mark.excel
def test_a_run_with_a_chart_only_sheet_succeeds(tmp_path):
    from reportflow.worker.runner import run_job

    from .test_worker_excel import _request

    _chart_workbook(tmp_path / "template.xlsx")
    sheets = [SheetTask(name=n, pdf=False) for n in ("Data", "GRAPHS")]
    result = run_job(_request(tmp_path, sheets, fail_if_sheet_empty=True))
    assert result.status is RunStatus.SUCCESS, result.message
    out = openpyxl.load_workbook(tmp_path / "out.xlsx")
    assert out["GRAPHS"]._charts  # the chart is still in the report


@pytest.mark.excel
def test_a_blank_sheet_still_fails_the_run(tmp_path):
    from reportflow.worker.runner import run_job

    from .test_worker_excel import _request

    _chart_workbook(tmp_path / "template.xlsx")
    sheets = [SheetTask(name=n, pdf=False) for n in ("Data", "Blank")]
    result = run_job(_request(tmp_path, sheets, fail_if_sheet_empty=True))
    assert result.status is RunStatus.FAILED
    assert "sheet 'Blank' came out EMPTY" in (result.message or "")
