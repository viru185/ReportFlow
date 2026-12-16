"""Interaction regressions for the polished editor, independent of a live service."""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QScrollArea, QStyleOptionViewItem

from reportflow.ui.widgets import CenteredCheckDelegate
from reportflow.ui.windows.job_editor import JobEditorDialog, _SheetRow


@pytest.fixture
def themed_app(qapp):
    from PySide6.QtGui import QFont, QFontDatabase

    from reportflow.ui.style import apply_theme

    # Offscreen Qt does not discover Windows fonts automatically.
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/segoeui.ttf"
    font_id = QFontDatabase.addApplicationFont(str(font_path)) if font_path.exists() else -1
    old_font, old_palette, old_qss = qapp.font(), qapp.palette(), qapp.styleSheet()
    qapp.setFont(QFont("Segoe UI", 10))
    apply_theme(qapp)
    yield qapp
    qapp.setStyleSheet(old_qss)
    qapp.setPalette(old_palette)
    qapp.setFont(old_font)
    if font_id >= 0:
        QFontDatabase.removeApplicationFont(font_id)


def test_sheet_checkbox_center_mouse_and_keyboard(qtbot):
    dialog = JobEditorDialog(SimpleNamespace(get_config=lambda: {}))
    qtbot.addWidget(dialog)
    dialog._set_rows([_SheetRow("Summary", True)])
    dialog.show()
    table = dialog.sheets
    index = table.model().index(0, 2)
    option = QStyleOptionViewItem()
    option.widget = table
    option.rect = table.visualRect(index)
    center = CenteredCheckDelegate.indicator_rect(option).center()
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=center)
    assert table.item(0, 2).checkState() == Qt.CheckState.Unchecked
    table.setCurrentCell(0, 2)
    qtbot.keyClick(table, Qt.Key.Key_Space)
    assert table.item(0, 2).checkState() == Qt.CheckState.Checked
    table.item(0, 1).setCheckState(Qt.CheckState.Unchecked)
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=center)
    assert table.item(0, 2).checkState() == Qt.CheckState.Checked


def test_unticking_and_ticking_again_shows_the_tick(qtbot, themed_app):
    """0.14 hot fix: the stored state flipped, but a re-ticked box was drawn empty."""
    from PySide6.QtGui import QColor
    from tests.ui.test_ui import FakeApi, _sample_job_dict

    from reportflow.ui.style import ACCENT

    dialog = JobEditorDialog(FakeApi(), _sample_job_dict())  # one workbook: the table shows
    qtbot.addWidget(dialog)
    dialog.resize(900, 680)
    dialog.show()
    qtbot.waitExposed(dialog)
    table = dialog.sheets
    index = table.model().index(0, 1)  # Include
    option = QStyleOptionViewItem()
    option.widget = table
    option.rect = table.visualRect(index)
    box = CenteredCheckDelegate.indicator_rect(option)

    def drawn_ticked() -> bool:
        image = table.viewport().grab().toImage()
        ratio = image.devicePixelRatio()
        pixel = image.pixelColor(int((box.left() + 3) * ratio), int((box.top() + 3) * ratio))
        return pixel.name() == QColor(ACCENT).name()  # a ticked box is filled blue

    assert drawn_ticked()
    for expected in (False, True, False, True):
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=box.center())
        state = table.item(0, 1).checkState() == Qt.CheckState.Checked
        assert state is expected
        assert drawn_ticked() is expected  # what you see matches what will be saved
    assert dialog._rows()[0].include is True


def test_the_tick_columns_are_evenly_spaced_and_compact(qtbot, themed_app):
    """0.14.1: sized to their own titles the columns were 62/117/43/62 px wide, so the ticks
    sat at uneven gaps. Now they share one width, no wider than the widest short title."""
    from tests.ui.test_ui import FakeApi, _sample_job_dict

    dialog = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dialog)
    dialog.resize(900, 680)
    dialog.show()
    qtbot.waitExposed(dialog)
    table = dialog.sheets
    header = table.horizontalHeader()
    titles = [table.horizontalHeaderItem(c).text() for c in range(1, 5)]
    assert titles == ["Use in\nreport", "Email as\nExcel", "Email as\nPDF", "Hide in\nExcel"]
    widths = {header.sectionSize(c) for c in range(1, 5)}
    assert len(widths) == 1  # one width: the ticks are evenly spaced
    assert widths.pop() == max(header.sectionSizeHint(c) for c in range(1, 5))  # compact
    centres = [table.visualRect(table.model().index(0, c)).center().x() for c in range(1, 5)]
    gaps = {b - a for a, b in zip(centres, centres[1:], strict=False)}
    assert len(gaps) == 1
    assert "Excel file attached to the email" in table.horizontalHeaderItem(2).toolTip()
    assert table.horizontalScrollBar().maximum() == 0


def test_editor_pages_scroll_with_actions_outside_content(qtbot):
    dialog = JobEditorDialog(SimpleNamespace(get_config=lambda: {}))
    qtbot.addWidget(dialog)
    assert all(isinstance(dialog.tabs.widget(i), QScrollArea) for i in range(5))
    buttons = dialog.findChild(QDialogButtonBox)
    assert buttons.button(QDialogButtonBox.StandardButton.Save).property("variant") == "primary"


def test_schedule_pending_time_requires_add_and_duplicates_are_disabled(qtbot):
    """A time on screen is always a time that runs: "+ Add time" opens a picker that adds
    it and closes; a time already in the schedule can't be added twice."""
    from PySide6.QtCore import QTime

    from reportflow.ui.schedule_compile import ScheduleRule
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    schedule = ScheduleWidget()
    qtbot.addWidget(schedule)
    row = schedule.add_rule(ScheduleRule(kind="daily", times=["06:00"]))
    picker = row.open_time_picker()
    assert picker.time_edit.time() == QTime(7, 0)  # first guess: the next free hour
    picker.time_edit.setTime(QTime(6, 0))
    assert not picker.add_button.isEnabled()
    assert picker.error.text() == "06:00 is already in this schedule."
    picker.time_edit.setTime(QTime(18, 30))
    assert schedule.to_crons() == ["0 6 * * *"]  # nothing added until Add
    picker.submit()
    assert schedule.to_crons() == ["0 6 * * *", "30 18 * * *"]
    assert not picker.isVisible()
    row.pill("18:30").remove_button.click()
    assert schedule.to_crons() == ["0 6 * * *"]


def test_monthly_validation_remains_visible_and_recoverable(qtbot):
    from reportflow.ui.schedule_compile import ScheduleRule
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    schedule = ScheduleWidget()
    qtbot.addWidget(schedule)
    row = schedule.add_rule(ScheduleRule(kind="monthly", times=["06:00"], month_days=[1]))
    row.month_days.setText("32")
    assert schedule.summary.text().startswith("Check schedule:")
    row.month_days.setText("1, 15")
    assert schedule.to_crons() == ["0 6 1,15 * *"]
    assert not schedule.summary.styleSheet()


def test_schedule_overview_precedes_rules_and_tracks_added_times(qtbot):
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    schedule = ScheduleWidget()
    qtbot.addWidget(schedule)
    schedule.load(["0 6 * * *", "0 10 * * SUN"])
    schedule.show()
    first, second = schedule.rows()
    assert schedule.summary.y() < first.y() < second.y()
    assert "06:00" in schedule.summary.text() and "10:00" in schedule.summary.text()
    assert first.add_time("18:30")
    assert "18:30" in schedule.summary.text()
    first.kind.setCurrentIndex(first.kind.findData("cron"))
    assert first.times_row.isHidden() and not first.cron_edit.isHidden()


@pytest.mark.parametrize("size", [(640, 480), (960, 760)])
def test_editor_reflows_without_horizontal_scrolling_and_keeps_save_visible(
    qtbot, themed_app, size
):
    from PySide6.QtCore import QPoint
    from tests.ui.test_ui import FakeApi, _every_field_job

    job = _every_field_job().model_dump(mode="json")
    dialog = JobEditorDialog(FakeApi(), job)
    qtbot.addWidget(dialog)
    dialog.resize(*size)
    dialog.show()
    buttons = dialog.findChild(QDialogButtonBox)
    save = buttons.button(QDialogButtonBox.StandardButton.Save)
    for i in range(dialog.tabs.count()):
        dialog.tabs.setCurrentIndex(i)
        page = dialog.tabs.widget(i)
        qtbot.waitUntil(lambda page=page: page.horizontalScrollBar().maximum() == 0)
        page.verticalScrollBar().setValue(page.verticalScrollBar().maximum())
        assert save.isVisible()
        assert dialog.rect().contains(save.mapTo(dialog, QPoint(0, save.height() - 1)))
    assert dialog.payload()["workbooks"] == job["workbooks"]


_LONG_FOLDER = (
    r"C:\Users\someone\Work\projects\monthly_export\Weekly_Energy_Report_01_to_31_Oct"
    r"\Weekly_Energy_Report_01_to_31_Oct"
)
_SITES = ["Ashton", "Delta", "Harwick", "Maple", "Mira", "Ridgeway", "Riverside", "Upton"]
_SHEETS = ["Query 01", "Query 02", "PI Vision", "Monthly Energy Report — Production Line 1"] + [
    f"Sheet {i}" for i in range(11)
]


def _real_world_job() -> dict:
    """What the owner's laptop showed: 8 long-named workbooks, one on a UNC share, 15 sheets."""
    from tests.ui.test_ui import _sample_job_dict

    job = _sample_job_dict()
    job["workbooks"] = [
        {
            "input_excel_path": (
                r"\\REPORTSERVER03\Shared\Reports\Monthly\Weekly_Energy_Report_01_to_31_Oct"
                if site == "Upton"
                else _LONG_FOLDER
            )
            + f"\\{site}_PI_Vision_01_Oct_to_31_Oct.xlsx",
            "sheets": [
                {"name": s, "excel": True, "pdf": True, "hidden": False} for s in _SHEETS[:3]
            ],
            "unselected_sheets": "remove",
        }
        for site in _SITES
    ]
    return job


@pytest.mark.parametrize("width", [640, 900, 1280, 1920])
def test_long_real_world_names_never_scroll_the_general_tab_sideways(qtbot, themed_app, width):
    from tests.ui.test_ui import FakeApi

    dialog = JobEditorDialog(FakeApi(sheets=_SHEETS), _real_world_job())
    qtbot.addWidget(dialog)
    dialog.resize(width, 720)
    dialog.show()
    qtbot.waitExposed(dialog)
    page = dialog.tabs.widget(0)
    for index in range(len(_SITES)):
        dialog._show_workbook(index)
        qtbot.waitUntil(lambda: page.horizontalScrollBar().maximum() == 0)
        content = page.widget()
        assert content.minimumSizeHint().width() <= page.viewport().width()
    # The names in the list keep both their start and their extension.
    name = dialog.wb_list.rows()[0].name
    assert name.full_text() == "Ashton_PI_Vision_01_Oct_to_31_Oct.xlsx"


@pytest.mark.parametrize("stage", ["live", "testing"])
@pytest.mark.parametrize("enabled", [False, True])
def test_job_card_run_status_and_stage_alignment(qtbot, themed_app, stage, enabled):
    from datetime import datetime

    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QLabel, QPushButton
    from tests.ui.test_ui import FakeApi, _sample_job_dict

    from reportflow.ui.windows.main_window import MainWindow

    job = dict(_sample_job_dict(), stage=stage, enabled=enabled)
    api = FakeApi(jobs=[job])
    window = MainWindow(api)
    qtbot.addWidget(window)
    window.show()
    for status, edge in [("running", "running"), ("success", "success"), ("failed", "failed")]:
        now = datetime.now().isoformat()
        # 0.16: "running" is the service's live run, not just the last row's status.
        live = {"run_id": "r1", "phase": "running", "step": "Refreshing data", "step_since": now}
        job.update(
            last_status=status, last_run_at=now, active=live if status == "running" else None
        )
        window.refresh()
        card = window.jobs_layout.itemAt(0).widget()
        # A paused card dims to a grey edge — unless a manual run is in progress on it.
        assert card.property("edge") == (edge if enabled or status == "running" else "muted")
        assert bool(card.property("paused")) == (not enabled)
        assert card.graphicsEffect() is None
        labels = card.findChildren(QLabel)
        assert not any("PAUSED" in label.text() for label in labels)
        assert any("running ·" in label.text() for label in labels) == (status == "running")
        run = next(b for b in card.findChildren(QPushButton) if b.text() == "Run")
        assert run.isEnabled() == (status != "running")
        # While it runs, Stop takes Build only's place (0.16).
        second = "Stop" if status == "running" else "Build only"
        assert next(b for b in card.findChildren(QPushButton) if b.text() == second).isEnabled()
        badge = card.findChild(QLabel, "jobStage")
        qtbot.waitUntil(lambda badge=badge: badge.isVisible() and badge.height() > 0)
        badge_center = badge.mapTo(card, QPoint(0, badge.height() // 2)).y()
        run_center = run.mapTo(card, QPoint(0, run.height() // 2)).y()
        assert abs(badge_center - run_center) <= 1


def test_job_card_double_click_text_opens_edit_but_actions_stay_separate(qtbot, monkeypatch):
    from PySide6.QtWidgets import QLabel, QPushButton
    from tests.ui.test_ui import FakeApi, _sample_job_dict

    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[_sample_job_dict()])
    window = MainWindow(api)
    qtbot.addWidget(window)
    edits = []
    actions = []
    monkeypatch.setattr(window, "_edit_job", edits.append)
    monkeypatch.setattr(window, "_trigger", lambda name, **kwargs: actions.append(name))
    window.show()
    card = window.jobs_layout.itemAt(0).widget()
    name = next(label for label in card.findChildren(QLabel) if label.text() == "daily")
    qtbot.mouseClick(name, Qt.MouseButton.LeftButton)
    assert edits == []
    qtbot.mouseDClick(name, Qt.MouseButton.LeftButton)
    assert edits == ["daily"]
    edits.clear()
    qtbot.mouseDClick(card, Qt.MouseButton.LeftButton)
    assert edits == ["daily"]
    edits.clear()
    run = next(button for button in card.findChildren(QPushButton) if button.text() == "Run")
    qtbot.mouseDClick(run, Qt.MouseButton.LeftButton)
    assert edits == []
    qtbot.mouseClick(run, Qt.MouseButton.LeftButton)
    assert actions == ["daily"]


def test_job_card_context_menu_uses_existing_actions_and_defers_refresh(qtbot, monkeypatch):
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication, QLabel, QToolButton
    from tests.ui.test_ui import FakeApi, _sample_job_dict

    from reportflow.ui.windows.main_window import MainWindow

    job = _sample_job_dict()
    window = MainWindow(FakeApi(jobs=[job]))
    qtbot.addWidget(window)
    window.show()
    card = window.jobs_layout.itemAt(0).widget()
    menu = card.findChild(QToolButton).menu()
    edits = []
    monkeypatch.setattr(window, "_edit_job", edits.append)
    name = next(label for label in card.findChildren(QLabel) if label.text() == "daily")
    pos = name.rect().center()
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, name.mapToGlobal(pos))
    QApplication.sendEvent(name, event)
    qtbot.waitUntil(menu.isVisible)
    assert QApplication.activePopupWidget() is menu
    assert edits == []
    job["last_status"] = "running"
    window.refresh()
    assert window._refresh_pending
    assert window.jobs_layout.itemAt(0).widget() is card
    menu.close()
    qtbot.waitUntil(lambda: window.jobs_layout.itemAt(0).widget() is not card)
    card = window.jobs_layout.itemAt(0).widget()
    menu = card.findChild(QToolButton).menu()
    card.setFocus()
    qtbot.keyClick(card, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(menu.isVisible)
    edit = next(action for action in menu.actions() if "Edit" in action.text())
    edit.trigger()
    menu.close()
    assert edits == ["daily"]


def test_a_long_one_line_tooltip_is_shown_wrapped(qtbot, themed_app):
    """0.17: Qt shows a plain tooltip on one line — a long one ran off the screen (the
    Subject field's did). Shown as wrapping rich text; the widget's text is unchanged."""
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QLineEdit, QToolTip

    from reportflow.ui.kit.chrome import WRAP_AFTER, wrapped_tooltip

    assert wrapped_tooltip("Short and sweet.") is None
    assert wrapped_tooltip("<b>rich</b> " + "x" * 200) is None  # Qt wraps rich text itself
    assert wrapped_tooltip("line one\nline two") is None
    long = "Email subject; Testing-stage runs start with [TEST]. " * 4
    assert len(long) > WRAP_AFTER
    wrapped = wrapped_tooltip(long + "\na < b", 7)
    assert wrapped is not None and 'width="448"' in wrapped
    assert wrapped.endswith(long + "<br>a &lt; b</td></tr></table>")

    field = QLineEdit()
    field.setToolTip(long)
    qtbot.addWidget(field)
    field.show()
    qtbot.waitExposed(field)
    themed_app.sendEvent(
        field, QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), field.mapToGlobal(QPoint(5, 5)))
    )
    assert QToolTip.isVisible() and "<td>Email subject" in QToolTip.text()
    assert field.toolTip() == long
    QToolTip.hideText()
