"""Post-save output cleanup (openpyxl — no Excel/COM needed, unit-testable).

Blanks out configured junk values (PI DataLink error strings like "Tag not found",
"#REF!", …) from the OUTPUT workbook, mirroring the customer's legacy clean-up step.
Operates only on the saved output file, never the source.
"""

from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

from loguru import logger
from openpyxl import Workbook
from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
from openpyxl.packaging.relationship import get_dependents, get_rels_path
from openpyxl.reader.drawings import find_images
from openpyxl.reader.excel import ExcelReader


def _load(path: Path) -> Workbook:
    """``load_workbook``, plus what it forgets about a chart tab (a chart on its own sheet):
    that it is hidden, and its size — saved again without one, the chart is a blank page."""
    reader = ExcelReader(path)
    reader.read()
    workbook = reader.wb
    if not workbook.chartsheets:
        return workbook
    with ZipFile(path) as archive:
        for sheet, rel in reader.parser.find_sheets():
            tab = workbook[sheet.name]
            if tab not in workbook.chartsheets:
                continue
            tab.sheet_state = sheet.state
            drawings = get_dependents(archive, get_rels_path(rel.target))
            for drawing in drawings.find(SpreadsheetDrawing._rel_type):
                charts, _images = find_images(archive, drawing.target)
                for chart, original in zip(tab._charts, charts, strict=False):
                    chart.anchor = original.anchor
    return workbook


def blank_out_values(output_xlsx: Path, values: list[str]) -> int:
    """Replace any cell whose text equals one of ``values`` with an empty cell.

    Returns the number of cells blanked. Comparison is against the cell's string form,
    stripped — matching how the junk strings appear in practice.
    """
    targets = {v.strip() for v in values if v.strip()}
    if not targets:
        return 0

    workbook = _load(output_xlsx)
    blanked = 0
    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is None:
                        continue
                    if str(cell.value).strip() in targets:
                        cell.value = None
                        blanked += 1
        if blanked:
            workbook.save(output_xlsx)
    finally:
        workbook.close()
    logger.info("Blanked {} junk cell(s) in {}", blanked, output_xlsx.name)
    return blanked
