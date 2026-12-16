"""Insert placeholder → Format…: pick the day and the format from examples (0.17)."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit

from reportflow.core import placeholders as ph
from reportflow.ui.placeholder_picker import (
    PlaceholderButton,
    PlaceholderPicker,
    email_placeholders,
    output_name_placeholders,
)

NOW = datetime(2026, 12, 16, 7, 45)


def _picker(qtbot, field, items, name="Subject"):
    picker = PlaceholderPicker(field, items, field_name=name)
    qtbot.addWidget(picker)
    picker.show()
    return picker


def _item(picker, token):
    return next(i for i in picker.items() if i.token == token)


def _choose(page, *, when=None, fmt=None):
    if when is not None:
        page.when.setCurrentIndex(page.when.findData(when))
    if fmt is not None:
        rows = [
            page.formats.item(i).data(Qt.ItemDataRole.UserRole) for i in range(page.formats.count())
        ]
        page.formats.setCurrentRow(rows.index(fmt))


def test_only_dates_and_times_offer_a_format(qtbot):
    picker = _picker(qtbot, QLineEdit(), email_placeholders(subject=True, now=NOW))
    rows = {row.item.token: row for _, row in picker._rows}
    assert rows["{date}"].format_button is not None
    assert rows["{month}"].format_button is not None
    assert rows["{job}"].format_button is None


def test_last_month_in_a_picked_format(qtbot):
    field = QLineEdit("Summary for ")
    qtbot.addWidget(field)
    field.end(False)
    picker = _picker(qtbot, field, email_placeholders(subject=True, now=NOW))
    picker.show_format(_item(picker, "{month}"))
    page = picker.format_page
    assert picker.pages.currentWidget() is page
    _choose(page, when=-1, fmt="mmm-yy")
    assert page.token() == "{month-1:mmm-yy}"
    assert page.preview.text().startswith("{month-1:mmm-yy}  →  ")
    page.done_button.click()
    assert field.text() == "Summary for {month-1:mmm-yy}"
    assert picker.pages.currentIndex() == 0  # back to the list, ready for the next one


def test_the_default_format_is_not_written_out(qtbot):
    picker = _picker(qtbot, QLineEdit(), email_placeholders(subject=True, now=NOW))
    picker.show_format(_item(picker, "{date}"))
    _choose(picker.format_page, when=-1, fmt="dd-mmm-yyyy")  # the email default
    assert picker.format_page.token() == "{date-1}"


def test_build_your_own_makes_the_users_format(qtbot):
    """The request that started this: 2026.12.16."""
    picker = _picker(qtbot, QLineEdit(), email_placeholders(subject=True, now=NOW))
    picker.show_format(_item(picker, "{date}"))
    page = picker.format_page
    page.build_mode.click()
    assert page.choice.currentIndex() == 1 and page.builder.isVisibleTo(page)
    builder = page.builder
    builder.order.setCurrentIndex(builder.order.findData("ymd"))
    builder.separator.setCurrentIndex(builder.separator.findData("."))
    assert page.token() == "{date:yyyy.mm.dd}"
    assert ph.example(page.token(), "text") == f"{datetime.now():%Y.%m.%d}"


def test_file_names_never_offer_slashes_or_colons(qtbot):
    picker = _picker(
        qtbot, QLineEdit(), output_name_placeholders(job_name="Sales", now=NOW), "File name"
    )
    picker.show_format(_item(picker, "{date}"))
    page = picker.format_page
    formats = [
        page.formats.item(i).data(Qt.ItemDataRole.UserRole) for i in range(page.formats.count())
    ]
    assert "dd/mm/yyyy" not in formats and "dd.mm.yyyy" in formats
    assert page.builder.separator.findData("/") == -1
    picker.show_format(_item(picker, "{time}"))
    formats = [
        page.formats.item(i).data(Qt.ItemDataRole.UserRole) for i in range(page.formats.count())
    ]
    assert "hh:mm" not in formats and "hh.mm" in formats


def test_the_cursor_on_a_placeholder_opens_change_format(qtbot):
    from reportflow.ui.placeholder_picker import email_placeholders as items

    field = QLineEdit("Report {date-1:dd.mm.yyyy} done")
    qtbot.addWidget(field)
    field.setCursorPosition(10)  # inside the placeholder
    button = PlaceholderButton(field, lambda: items(subject=True), field_name="Subject")
    qtbot.addWidget(button)
    picker = button.open_picker()
    qtbot.addWidget(picker)
    page = picker.format_page
    assert picker.pages.currentWidget() is page
    assert page.done_button.text() == "Replace"
    assert page.when.currentData() == -1
    assert page.formats.currentItem().data(Qt.ItemDataRole.UserRole) == "dd.mm.yyyy"
    _choose(page, fmt="yyyy-mm-dd")
    page.done_button.click()
    assert field.text() == "Report {date-1:yyyy-mm-dd} done"


def test_a_mistyped_placeholder_is_said_plainly():
    assert ph.unknown("Report {dat} for {{ today }} and {date:dd.mm}", "text") == ["{dat}"]
    assert ph.unknown("{{today}} {sheet}", "text") == ["{sheet}"]  # sheet: file names only
    assert ph.unknown("{job}_{date-1}", "file") == []
    assert "stays as written" in ph.unknown_message("{dat}", "file")
    assert ph.unknown_message("{date}", "file") == ""


def test_the_editor_warns_about_a_mistyped_placeholder(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    from .test_ui import FakeApi

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)
    dlg.subject.setText("Report {dat}")
    assert not dlg.subject_warning.isHidden() and "{dat}" in dlg.subject_warning.text()
    dlg.subject.setText("Report {date}")
    assert dlg.subject_warning.isHidden()
    dlg.output_name.setText("{job}_{dte}")
    assert "{dte}" in dlg.output_example.text()
