"""A chart on its own tab (a chart sheet) is a tab like any other (0.17.1).

xlwings' ``book.sheets`` has the worksheets only, so a chart tab was never removed or hidden —
it went out in the emailed Excel file and in every PDF although nobody had ticked it — and a
ticked one failed the run as "not found in workbook". Fakes first, real Excel below."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import openpyxl
import pytest
from openpyxl.chart import BarChart, Reference
from pypdf import PdfReader

from reportflow.core import explain
from reportflow.core.ipc import RunStatus, SheetTask
from reportflow.worker.cleanup import blank_out_values
from reportflow.worker.excel import (
    ExcelJobError,
    ExcelRun,
    _chart_sources,
    _is_pivot_chart,
    _sheets_in_formula,
    _ungroup_tabs,
)

# -- what a chart tab reads from ----------------------------------------------------------


@pytest.mark.parametrize(
    ("formula", "sheets"),
    [
        ("=SERIES(,Data!$A$1:$A$6,Data!$B$1:$B$6,1)", ["Data"]),
        ("=SERIES('Raw Data'!$B$1,,'Raw Data'!$B$2:$B$6,1)", ["Raw Data"]),
        ("=SERIES(,,'Bob''s #1'!$A$1:$A$3,1)", ["Bob's #1"]),
        ("=SERIES(Data!$B$1,'Raw Data'!$A$1:$A$6,(Data!$B$2,Data!$B$4),1)", ["Data", "Raw Data"]),
        ("=SERIES(,Report.xlsx!days,Report.xlsx!values,1)", []),  # defined names
        ("=SERIES(,{1,2},{3,4},1)", []),
    ],
)
def test_the_sheets_a_series_reads_from(formula, sheets):
    names = ["Data", "Raw Data", "ta", "Bob's #1"]
    assert _sheets_in_formula(formula, names) == sheets


def test_a_chart_that_does_not_say_what_it_reads_from():
    class Unreadable:
        @property
        def Formula(self):  # noqa: N802 — COM name
            raise RuntimeError("no formula")

    readable = SimpleNamespace(Formula="=SERIES(,,Data!$A$1,1)")
    chart = SimpleNamespace(SeriesCollection=lambda: [Unreadable(), readable])
    assert _chart_sources(chart, ["Data"]) == ["Data"]
    assert _chart_sources(SimpleNamespace(), ["Data"]) == []


def _run_with_trend() -> ExcelRun:
    run = ExcelRun()
    run._tabs_without_cells = {"Trend"}
    run._chart_tab_sources = {"Trend": ["Data", "Raw"]}
    return run


def test_waiting_for_data_watches_the_sheets_a_chart_tab_reads_from():
    run = _run_with_trend()
    assert run._sheets_to_watch(["Trend"]) == ["Data", "Raw"]
    assert run._sheets_to_watch(["Data", "Trend"]) == ["Data", "Raw"]
    assert run._sheets_to_watch(["Data"]) == ["Data"]


def test_a_chart_tab_sent_without_its_data_is_a_warning():
    run = _run_with_trend()

    def emailed(*tabs):
        return run.broken_chart_warnings(list(tabs), list(tabs), "emailed")

    assert emailed("Trend", "Data", "Raw") == []
    assert emailed("Data") == []  # the chart isn't sent
    (text,) = emailed("Trend", "Data")
    said = explain.warning(text)
    assert said is not None
    assert "“Trend” is broken in the emailed Excel file" in said.headline
    assert "“Raw”" in said.headline
    assert "Hide in Excel" in said.todo
    assert "recipients can unhide it" in said.todo  # never send raw data unnoticed


def test_a_chart_tab_saved_without_its_data_is_a_warning_of_its_own():
    run = _run_with_trend()
    assert run.broken_chart_warnings([], ["Trend"], "saved") == []  # it is emailed as well
    (text,) = run.broken_chart_warnings(["Trend"], ["Trend", "Data"], "saved")
    said = explain.warning(text)
    assert said is not None
    assert "“Trend” is broken in the Excel file in the output folder" in said.headline
    assert "“Raw”" in said.headline
    assert "Keep them, hidden" in said.todo
    assert "Email as Excel" not in said.todo


def test_a_pivot_chart_is_right_without_its_data():
    """Excel turns it into fixed values, and its pivot sheet would send all the raw data."""
    run = _run_with_trend()
    run._pivot_charts = {"Trend"}
    assert run.broken_chart_warnings(["Trend"], ["Trend"], "emailed") == []
    assert run.broken_chart_warnings(["Trend"], ["Trend"], "saved") == []
    assert run._sheets_to_watch(["Trend"]) == ["Data", "Raw"]  # its data still has to arrive
    assert _is_pivot_chart(SimpleNamespace(PivotLayout=object()))
    assert not _is_pivot_chart(SimpleNamespace(PivotLayout=None))
    assert not _is_pivot_chart(SimpleNamespace())  # a macro sheet


def test_a_chart_tab_has_no_cells_to_check_or_freeze():
    run = _run_with_trend()
    run._chart_tab_sources = {}  # some chart types don't say what they read from
    book = SimpleNamespace(sheets={})  # touching a cell of "Trend" would raise KeyError
    run.validate_sheets_not_empty(book, ["Trend"])
    assert run.scan_error_cells(book, ["Trend"]) == {}


def _book(**values):
    """A fake book of worksheets, given their cells ("Trend" itself has none)."""
    return SimpleNamespace(
        sheets={
            name: SimpleNamespace(used_range=SimpleNamespace(value=cells), api=name)
            for name, cells in values.items()
        }
    )


def test_a_chart_tab_whose_data_went_missing_fails_like_a_sheet():
    """Only the chart is ticked, and its data comes back empty: it went out as a success."""
    run = _run_with_trend()
    run.baseline_counts = {"Data": 12, "Raw": 0}
    with pytest.raises(ExcelJobError, match="came out EMPTY") as failed:
        run.validate_sheets_not_empty(_book(Data=None, Raw=[[None, ""]]), ["Trend"])
    assert "“Data” came out empty" in explain.failure(str(failed.value)).headline
    assert run.validate_sheets_not_empty(_book(Data=None, Raw=[[1]]), ["Trend"]) == []


def test_a_chart_tab_without_data_from_the_start_is_a_warning():
    run = _run_with_trend()
    run.baseline_counts = {"Data": 0, "Raw": 0}
    (text,) = run.validate_sheets_not_empty(_book(Data=None, Raw=None), ["Trend"])
    said = explain.warning(text)
    assert said is not None and said.headline.startswith("The chart “Trend” is empty")
    assert run.validate_sheets_not_empty(_book(Data=None, Raw=None), []) == []


def test_error_cells_behind_a_chart_tab_are_found(monkeypatch):
    run = _run_with_trend()
    errors = {"Data": (4, ["#NAME?", "#N/A"]), "Raw": (9, ["#N/A"])}
    monkeypatch.setattr(run, "_sheet_error_cells", lambda api: errors[api])
    book = _book(Data=None, Raw=None)
    # #N/A alone is how a chart is told to leave a gap; on a ticked sheet it still counts.
    assert run.scan_error_cells(book, ["Trend"]) == {"Data": errors["Data"]}
    assert run.scan_error_cells(book, ["Trend", "Raw"]) == errors


# -- tabs selected together ---------------------------------------------------------------


class _Windows:
    """The windows of a workbook, given the tabs selected in each, as Excel has them: Select
    works on the active window, and fails for a hidden tab."""

    def __init__(self, *selected, hidden_tabs=()):
        self.hidden_tabs = hidden_tabs
        self.all = [self._window(list(names)) for names in selected]
        self.active = None
        sheets = SimpleNamespace(Item=self._tab)
        self.book = SimpleNamespace(api=SimpleNamespace(Windows=self.all, Sheets=sheets))

    def _window(self, names):
        window = SimpleNamespace(Visible=True, names=names)
        window.Activate = lambda: setattr(self, "active", window)
        window.SelectedSheets = SimpleNamespace(
            Count=len(names), Item=lambda i: self._tab(window.names[i - 1])
        )
        return window

    def _tab(self, name):
        def select(replace):
            assert self.active is not None
            assert self.active.Visible, "selecting in a hidden window can crash Excel"
            assert replace is True
            if name in self.hidden_tabs:
                raise RuntimeError("Select method of Worksheet class failed")
            self.active.names = [name]

        return SimpleNamespace(Name=name, Select=select)


def test_only_windows_with_several_selected_tabs_are_touched():
    windows = _Windows(["Old"], ["Old"], ["Data", "Trend"], ["Data", "Trend"])
    for window in windows.all[1::2]:
        window.Visible = False
    _ungroup_tabs(windows.book, "Data")
    assert [w.names for w in windows.all] == [["Old"], ["Old"], ["Data"], ["Data"]]
    assert [w.Visible for w in windows.all] == [True, False, True, False]


def test_a_hidden_tab_among_the_selected_ones_does_not_stop_the_run():
    """Hiding a selected tab leaves it selected, in Excel and in files written by scripts."""
    windows = _Windows(["Raw", "Data"], ["Raw", "Old"], hidden_tabs=["Raw", "Old"])
    _ungroup_tabs(windows.book, "Data")
    assert [w.names for w in windows.all] == [["Data"], ["Data"]]


# -- the clean-up of the saved file -------------------------------------------------------


def _states(path: Path) -> dict[str, str]:
    """Tab name -> visible / hidden / veryHidden, as Excel reads it."""
    with ZipFile(path) as archive:
        xml = archive.read("xl/workbook.xml").decode()
    tabs = {}
    for tag in re.findall(r"<(?:\w+:)?sheet [^>]*>", xml):
        name = re.search(r'name="([^"]*)"', tag)
        state = re.search(r'state="(\w+)"', tag)
        assert name is not None
        tabs[name.group(1).replace("&apos;", "'")] = state.group(1) if state else "visible"
    return tabs


def _chart_sizes(path: Path) -> list[tuple[int, int]]:
    with ZipFile(path) as archive:
        xml = "".join(
            archive.read(n).decode() for n in archive.namelist() if "drawings/drawing" in n
        )
    found = re.findall(r'absoluteAnchor.*?ext cx="(\d+)" cy="(\d+)"', xml, re.DOTALL)
    return [(int(x), int(y)) for x, y in found]


def test_blanking_values_keeps_chart_tabs_hidden_and_at_their_size(tmp_path):
    from openpyxl.drawing.spreadsheet_drawing import AbsoluteAnchor
    from openpyxl.drawing.xdr import XDRPositiveSize2D

    workbook = openpyxl.Workbook()
    data = workbook.active
    data.title = "Data"
    for i in range(1, 5):
        data.append([i, "bad" if i == 2 else i])
    for name, state in (("Trend", "visible"), ("Old", "hidden"), ("Older", "veryHidden")):
        tab = workbook.create_chartsheet(name)
        chart = BarChart()
        chart.add_data(Reference(data, min_col=1, min_row=1, max_row=4))
        tab.add_chart(chart)
        chart.anchor = AbsoluteAnchor(ext=XDRPositiveSize2D(9292980, 6065064))  # as Excel does
        tab.sheet_state = state
    path = tmp_path / "out.xlsx"
    workbook.save(path)
    before = _states(path), _chart_sizes(path)
    assert before[1] == [(9292980, 6065064)] * 3
    assert blank_out_values(path, ["bad"]) == 1
    assert (_states(path), _chart_sizes(path)) == before
    assert openpyxl.load_workbook(path)["Data"]["B2"].value is None


# -- real Excel ---------------------------------------------------------------------------

ORDINARY = ["Data", "Bob's #2", "Übersicht €"]
CHARTS = {"Trend": "visible", "Bob's chart": "visible", "Old": "hidden", "Older": "veryHidden"}


@pytest.fixture(scope="module")
def workbooks(tmp_path_factory):
    """Built with Excel: worksheets and chart tabs, saved plain, with tabs selected together
    (also with the first of them hidden) and with a protected structure; and the PDFs 0.17.0
    made of the ordinary sheets."""
    import xlwings as xw

    folder = tmp_path_factory.mktemp("charts")
    app = xw.App(visible=False, add_book=False)
    try:
        app.api.DisplayAlerts = False
        book = app.books.add()
        api = book.api
        while api.Worksheets.Count < 5:
            api.Worksheets.Add(After=api.Worksheets(api.Worksheets.Count))
        for i, name in enumerate([*ORDINARY, "#1 Furnace", "Raw"], start=1):
            sheet = api.Worksheets(i)
            sheet.Name = name
            for row in range(1, 7):
                sheet.Range(f"A{row}").Value2 = f"{name} {row}"
                sheet.Range(f"B{row}").Formula = f"=ROW()*{i}"
            sheet.PageSetup.CenterFooter = "&A, page &P of &N"
        api.Worksheets("Data").Range("A7:A120").Formula = "=ROW()"  # more than one page
        for name, state in CHARTS.items():
            chart = api.Charts.Add(After=api.Sheets(api.Sheets.Count))
            source = "Bob's #2" if name == "Bob's chart" else "Data"
            chart.SetSourceData(api.Worksheets(source).Range("A1:B6"))
            chart.Name = name
            chart.Visible = {"visible": -1, "hidden": 0, "veryHidden": 2}[state]
        api.Sheets("Data").Select(True)
        book.save(str(folder / "plain.xlsx"))
        api.Sheets(["Data", "Bob's #2", "Trend"]).Select()
        book.save(str(folder / "grouped.xlsx"))
        api.Protect("pw", True)
        book.save(str(folder / "protected.xlsx"))
        api.Unprotect("pw")
        api.Sheets("Data").Visible = 0
        assert api.Windows(1).SelectedSheets.Item(1).Name == "Data"  # Excel leaves it selected
        book.save(str(folder / "hidden first.xlsx"))
        api.Sheets("Data").Visible = -1
        api.Sheets("Data").Select(True)
        for name in CHARTS:
            api.Sheets(name).Visible = -1
            api.Sheets(name).Delete()
        api.Worksheets("#1 Furnace").Delete()  # exported with every other sheet by 0.17.0
        for name in ORDINARY:
            book.sheets[name].to_pdf(str(folder / f"{name}.pdf"))
        book.close()
    finally:
        app.quit()
    return folder


_CHART_PART = re.compile(r"charts/chart\d+\.xml$")


def _pages(path: Path) -> list[str]:
    return [" ".join(page.extract_text().split()) for page in PdfReader(path).pages]


def _run(workbooks, tmp_path, sheets, *, book="plain", **over):
    from reportflow.worker.runner import run_job

    from .test_worker_excel import _request

    source = workbooks / f"{book}.xlsx"
    over.setdefault("input_excel_path", source)
    result = run_job(_request(tmp_path, sheets, **over))
    assert result.status is RunStatus.SUCCESS, result.message
    # Add-ins of this computer that didn't load are not what these tests are about.
    result.warnings = [w for w in result.warnings if not w.startswith("add-in ")]
    return result


@pytest.mark.excel
@pytest.mark.parametrize("mode", ["remove", "hide", "keep"])
def test_a_chart_tab_nobody_ticked_is_not_sent(workbooks, tmp_path, mode):
    result = _run(workbooks, tmp_path, ["Data"], unselected_sheets=mode)
    assert _states(tmp_path / "out_email.xlsx") == {"Data": "visible"}
    assert _pages(tmp_path / "Data.pdf") == _pages(workbooks / "Data.pdf")
    local = _states(tmp_path / "out.xlsx")
    others = set(local) - {"Data"}
    assert local["Data"] == "visible"
    if mode == "remove":
        assert not others
    elif mode == "hide":
        assert others >= set(CHARTS)
        assert {local[name] for name in others} == {"veryHidden"}
    else:
        assert {name: local[name] for name in CHARTS} == CHARTS
    assert result.warnings == []


@pytest.mark.excel
def test_ticked_chart_tabs_are_sent_like_sheets(workbooks, tmp_path):
    """Awkward names, tabs saved selected together, a hidden chart tab, one combined PDF."""
    names = ["Data", "Trend", "Bob's #2", "#1 Furnace", "Übersicht €", "Bob's chart", "Older"]
    result = _run(workbooks, tmp_path, names, book="grouped", pdf_mode="combined")
    assert list(_states(tmp_path / "out_email.xlsx")) == [
        n for n in [*ORDINARY, "#1 Furnace", *CHARTS] if n in names
    ]
    pages = _pages(tmp_path / "out.pdf")
    data = _pages(workbooks / "Data.pdf")
    assert len(data) > 1
    assert pages[: len(data)] == data
    trend, bob, furnace, overview, bobs_chart, older = pages[len(data) :]
    assert bob == _pages(workbooks / "Bob's #2.pdf")[0]
    assert overview == _pages(workbooks / "Übersicht €.pdf")[0]
    assert furnace.endswith("#1 Furnace, page 1 of 1")
    assert "Data 1" in trend
    assert "Data 6" in trend
    assert "Bob's #2 1" in bobs_chart
    assert older == trend
    assert result.warnings == []


@pytest.mark.excel
def test_a_hidden_tab_selected_with_others_does_not_disturb(workbooks, tmp_path):
    """Excel can't select a hidden tab: the first try at ungrouping failed every such run."""
    names = ["Bob's #2", "Übersicht €"]
    result = _run(workbooks, tmp_path, names, book="hidden first")
    assert _states(tmp_path / "out_email.xlsx") == dict.fromkeys(names, "visible")
    for name in names:
        assert _pages(tmp_path / f"{name}.pdf") == _pages(workbooks / f"{name}.pdf")
    assert result.warnings == []


@pytest.mark.excel
def test_a_pivot_chart_is_sent_whole_without_its_data(tmp_path):
    """Raw data -> a pivot table on "Pivot" -> its chart on a tab of its own."""
    import xlwings as xw

    source = tmp_path / "pivot.xlsx"
    app = xw.App(visible=False, add_book=False)
    try:
        app.api.DisplayAlerts = False
        book = app.books.add()
        book.sheets[0].name = "Raw"
        rows = [[f"Unit {i % 3}", f"secret {i}", i * 11] for i in range(1, 13)]
        book.sheets[0].range("A1").value = [["Unit", "Note", "MW"], *rows]
        sheet = book.sheets.add("Pivot", after="Raw").api
        cache = book.api.PivotCaches().Create(SourceType=1, SourceData="Raw!R1C1:R13C3")
        table = cache.CreatePivotTable(TableDestination="Pivot!R3C1", TableName="PT")
        table.PivotFields("Unit").Orientation = 1
        table.AddDataField(table.PivotFields("MW"), "Sum of MW", -4157)
        chart = book.api.Charts.Add(After=book.api.Sheets(2))
        chart.SetSourceData(sheet.Range("A3:B7"))
        chart.Name = "Pivot chart"
        book.save(str(source))
        book.close()
    finally:
        app.quit()
    result = _run(tmp_path, tmp_path, ["Pivot chart"], input_excel_path=source)
    assert result.warnings == []
    for path in (tmp_path / "out.xlsx", tmp_path / "out_email.xlsx"):
        assert _states(path) == {"Pivot chart": "visible"}
        with ZipFile(path) as archive:
            parts = {
                name: archive.read(name).decode(errors="replace") for name in archive.namelist()
            }
        (chart,) = (xml for name, xml in parts.items() if _CHART_PART.search(name))
        assert "#REF!" not in chart
        assert all(f">{total}<" in chart for total in (330, 242, 286))
        assert not [name for name, xml in parts.items() if "secret" in xml]


@pytest.mark.excel
def test_a_chart_tab_alone_with_its_data_hidden_or_missing(workbooks, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    alone = _run(workbooks, tmp_path / "a", ["Trend"], post_refresh_wait_seconds=9)
    assert _states(tmp_path / "a" / "out_email.xlsx") == {"Trend": "visible"}
    assert len(_pages(tmp_path / "a" / "Trend.pdf")) == 1
    assert "Data 6" in _pages(tmp_path / "a" / "Trend.pdf")[0]  # made before its data went
    (warning,) = alone.warnings
    assert "'Trend' reads from sheet 'Data'" in warning
    both = [SheetTask(name="Trend"), SheetTask(name="Data", pdf=False, hidden=True)]
    result = _run(workbooks, tmp_path / "b", both)
    assert _states(tmp_path / "b" / "out_email.xlsx") == {"Data": "hidden", "Trend": "visible"}
    assert result.warnings == []


@pytest.mark.excel
def test_a_chart_tab_sent_as_pdf_only_is_broken_in_the_saved_file(workbooks, tmp_path):
    result = _run(workbooks, tmp_path, [SheetTask(name="Trend", excel=False)])
    assert "Data 6" in _pages(tmp_path / "Trend.pdf")[0]
    with ZipFile(tmp_path / "out.xlsx") as archive:
        charts = [archive.read(n).decode() for n in archive.namelist() if _CHART_PART.search(n)]
    assert "#REF!" in charts[0]
    (warning,) = result.warnings
    assert "'Trend' reads from sheet 'Data', which is not in the saved Excel file" in warning


@pytest.mark.excel
def test_a_protected_workbook_still_works(workbooks, tmp_path):
    """Its chart tabs can't be taken out: they stay in the file, as before, with a warning."""
    names = [*ORDINARY, "#1 Furnace", "Raw"]
    result = _run(workbooks, tmp_path, names, book="protected")
    assert [w.split(" is not ticked")[0] for w in result.warnings] == [
        "tab 'Trend'",
        'tab "Bob\'s chart"',
        "tab 'Old'",
        "tab 'Older'",
    ]
    assert _pages(tmp_path / "Data.pdf") == _pages(workbooks / "Data.pdf")


@pytest.mark.excel
def test_old_macro_and_dialog_sheets_do_not_disturb(tmp_path):
    import xlwings as xw

    source = tmp_path / "old.xlsm"
    app = xw.App(visible=False, add_book=False)
    try:
        app.api.DisplayAlerts = False
        book = app.books.add()
        book.sheets[0].name = "Data"
        book.sheets[0].range("A1").value = [["Zone", 1], ["Zone", 2]]
        book.api.Sheets.Add(Type=3).Name = "Macro"  # xlExcel4MacroSheet
        book.api.DialogSheets.Add().Name = "Dialog"
        book.api.Sheets("Macro").Visible = 2
        book.api.SaveAs(str(source), FileFormat=52)
        book.close()
    finally:
        app.quit()
    result = _run(tmp_path, tmp_path, ["Data"], input_excel_path=source)
    assert _states(tmp_path / "out_email.xlsx") == {"Data": "visible"}
    assert len(_pages(tmp_path / "Data.pdf")) == 1
    assert result.warnings == []
    # The editor lists them, so somebody may tick them.
    result = _run(tmp_path, tmp_path, ["Data", "Macro", "Dialog"], input_excel_path=source)
    assert set(_states(tmp_path / "out_email.xlsx")) == {"Data", "Macro", "Dialog"}
    assert result.warnings == []


@pytest.mark.excel
def test_blanking_values_leaves_a_real_chart_tab_as_it_was(workbooks, tmp_path):
    result = _run(
        workbooks,
        tmp_path,
        ["Data", "Trend", SheetTask(name="Old", hidden=True, pdf=False)],
        blank_out_values=["Data 3"],
    )
    for path in (tmp_path / "out.xlsx", tmp_path / "out_email.xlsx"):
        assert _states(path) == {"Data": "visible", "Trend": "visible", "Old": "hidden"}
        assert len(_chart_sizes(path)) == 2
        assert all(x > 1_000_000 and y > 1_000_000 for x, y in _chart_sizes(path))
        assert openpyxl.load_workbook(path)["Data"]["A3"].value is None
    assert result.warnings == []
