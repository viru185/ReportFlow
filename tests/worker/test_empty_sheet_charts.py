"""A sheet of charts only is not "empty" (field, Dec 2026: a "GRAPHS" sheet failed every
run with "came out EMPTY") — but a logo on a data sheet doesn't make up for its missing data
(0.17.1). CI tests use fake shapes; the ``excel`` ones build a real workbook."""

from __future__ import annotations

from types import SimpleNamespace

import openpyxl
import pytest
from openpyxl.chart import BarChart, Reference

from reportflow.core import explain
from reportflow.core.ipc import RunStatus, SheetTask
from reportflow.worker.excel import ExcelJobError, ExcelRun, _brings_data, _drawn_content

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
    run._blank_at_opening = dict.fromkeys(("GRAPHS", "Blank", "ButtonOnly"), "no")
    book = _book(
        Data=([[1, 2], [3, 4]], ()),
        GRAPHS=(None, (CHART, CHART)),
        Blank=(None, ()),
        ButtonOnly=([[None, ""]], (FORM_CONTROL,)),
    )
    assert run.validate_sheets_not_empty(book, ["Data", "GRAPHS"]) == []  # and no error
    for name in ("Blank", "ButtonOnly"):
        with pytest.raises(ExcelJobError, match=rf"sheet '{name}' came out EMPTY .*no cell"):
            run.validate_sheets_not_empty(book, ["Data", name])


def test_a_logo_does_not_excuse_a_data_sheet_that_came_out_empty():
    run = ExcelRun()
    run._blank_at_opening = {"Cover": "no"}
    book = _book(Cover=(None, (PICTURE,)), Data=([[None]], (PICTURE, CHART, PICTURE)))
    run.validate_sheets_not_empty(book, ["Cover"])
    with pytest.raises(ExcelJobError) as error:
        run.validate_sheets_not_empty(book, ["Cover", "Data"])
    assert "(no cell values, only 2 picture(s), 1 chart(s))" in str(error.value)
    said = explain.failure(str(error.value))
    assert said.headline == "Sheet “Data” came out empty — its data source returned nothing."


def test_a_chart_page_with_blank_formulas_is_sent_with_a_warning():
    """It was sent without a word in 0.17.0. The formulas (a heading, say) showed nothing at
    opening either, so nothing proves that data is missing — with a logo only, it is too likely."""
    run = ExcelRun()
    run._blank_at_opening = {"GRAPHS": "maybe", "Data": "maybe", "Query": "yes"}
    book = _book(GRAPHS=([[""]], (CHART,)), Data=([[""]], (PICTURE,)), Query=([[""]], (CHART,)))
    (warning,) = run.validate_sheets_not_empty(book, ["GRAPHS"])
    said = explain.warning(warning)
    assert (
        said.headline == "“GRAPHS” shows its charts but not one value: its formulas gave nothing."
    )
    for name in ("Data", "Query"):
        with pytest.raises(ExcelJobError, match=f"'{name}' came out EMPTY"):
            run.validate_sheets_not_empty(book, [name])


def _sheet(value=None, formulas: object = False, queries: int = 0, tables: int = 0):
    api = SimpleNamespace(
        UsedRange=SimpleNamespace(HasFormula=formulas),
        QueryTables=SimpleNamespace(Count=queries),
        ListObjects=SimpleNamespace(Count=tables),
    )
    return SimpleNamespace(used_range=SimpleNamespace(value=value), api=api)


def test_what_could_have_brought_data():
    assert _brings_data(_sheet()) == "no"
    assert _brings_data(_sheet(formulas=True)) == "maybe"
    assert _brings_data(_sheet(formulas=None)) == "maybe"  # Excel's answer for "some cells"
    assert _brings_data(_sheet(value=[["Tag", 1]])) == "yes"  # the first count had failed
    assert _brings_data(_sheet(queries=1)) == "yes"  # "remove data before saving the workbook"
    assert _brings_data(_sheet(formulas=True, tables=1)) == "yes"
    assert _brings_data(SimpleNamespace()) == "yes"  # can't be read: be strict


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


@pytest.mark.excel
@pytest.mark.parametrize("cell", ['=IF(1=1,"","no data")', 12])
def test_a_chart_page_that_loses_its_values_fails_and_a_blank_one_warns(tmp_path, cell):
    """A value the refresh takes away: data is missing. A formula that showed nothing at opening
    either: the report goes out, with a warning."""
    from reportflow.worker.runner import run_job

    from .test_worker_excel import _request

    path = tmp_path / "template.xlsx"
    _chart_workbook(path)
    workbook = openpyxl.load_workbook(path)
    workbook["GRAPHS"]["A1"] = cell
    workbook.save(path)
    sheets = [SheetTask(name="GRAPHS", pdf=False)]
    if cell == 12:
        run = ExcelRun()
        with run, pytest.raises(ExcelJobError, match="only 1 chart"):
            book = run.open_workbook(path, ["GRAPHS"])
            book.sheets["GRAPHS"].range("A1").clear_contents()
            run.validate_sheets_not_empty(book, ["GRAPHS"])
        return
    result = run_job(_request(tmp_path, sheets, fail_if_sheet_empty=True))
    assert result.status is RunStatus.SUCCESS, result.message
    assert any("'GRAPHS' has no cell values, only 1 chart(s)" in w for w in result.warnings)
