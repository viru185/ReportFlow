"""The dashboard while the service can't read its settings file, ``reportflow.toml`` (0.17.1).

It takes the place of the job cards: what is wrong, where the file and its copy are, and the
way out if the file can't be repaired. "No jobs yet" and "re-save from Settings", which the
dashboard said before, ended in an empty file over every job.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from reportflow.core import paths
from reportflow.ui.feedback import show_help
from reportflow.ui.fs_util import reveal
from reportflow.ui.kit import Button, PathLabel, WrapLabel
from reportflow.ui.style import card_frame

STATUS_TEXT = "⚠ ReportFlow can't read its settings file: no jobs are loaded and nothing runs."
NOT_NOW = "Not available while ReportFlow can't read its settings file."


def config_problem(status: dict[str, Any]) -> dict[str, Any] | None:
    """Why the service can't read its settings file, from ``GET /system/status``, or None.

    A service still on 0.17.0 (it wasn't restarted after the update) only gives the technical
    text. Saving anything there replaces the unreadable file, so it counts as well."""
    problem = status.get("config_problem")
    if problem or not status.get("config_error"):
        return problem or None
    return {
        "reason": str(status["config_error"]),
        "file": str(paths.config_file()),
        "old_service": True,
    }


def problem_card(problem: dict[str, Any], on_start_empty: Callable[[], None]) -> QFrame:
    """``problem`` comes from :func:`config_problem`."""
    card = card_frame(edge="failed")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(12)
    lay.addWidget(QLabel("<b>ReportFlow can't read its settings file</b>"))
    lay.addWidget(
        WrapLabel(
            "No jobs are loaded and nothing runs until it can. ReportFlow hasn't changed the file."
        )
    )

    reason = WrapLabel()
    reason.setTextFormat(Qt.TextFormat.PlainText)  # it can quote a job's name
    reason.setText(str(problem["reason"]))
    reason.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    facts: list[tuple[str, QWidget]] = [
        ("What is wrong", reason),
        ("The file", PathLabel(str(problem["file"]), open_button=False, muted=False)),
    ]
    if problem.get("copy"):
        kept = PathLabel(str(problem["copy"]), open_button=False, muted=False)
        facts.append(("Kept copy", kept))
    grid = QGridLayout()
    grid.setHorizontalSpacing(16)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)
    for row, (name, widget) in enumerate(facts):
        label = QLabel(name)
        label.setProperty("muted", True)
        top = Qt.AlignmentFlag.AlignTop if widget is reason else Qt.AlignmentFlag.AlignVCenter
        grid.addWidget(label, row, 0, top)
        grid.addWidget(widget, row, 1)
    lay.addLayout(grid)

    locked = bool(problem.get("locked"))
    old_service = bool(problem.get("old_service"))
    if old_service:
        way_out = (
            "The ReportFlow service is still an older version. Restart it, or this computer, "
            "first: this page then says what to do."
        )
    elif locked:
        way_out = (
            "ReportFlow tries again every few seconds and loads the jobs by itself as soon as it "
            "can open the file. No restart is needed."
        )
    else:
        way_out = (
            "It is a text file: correct it in Notepad and save it. ReportFlow notices within "
            "a few seconds and loads the jobs by itself. No restart is needed."
        )
    hint = WrapLabel(f'{way_out} <a href="settings-file">Learn more</a>')
    hint.linkActivated.connect(lambda anchor: show_help(card, anchor))
    lay.addWidget(hint)

    buttons = QHBoxLayout()
    buttons.setSpacing(8)
    folder = Button(
        "Open folder",
        variant="primary",
        tooltip="Show the settings file in Explorer.",
    )
    folder.clicked.connect(lambda: reveal(str(problem["file"])))
    buttons.addWidget(folder)
    if not locked and not old_service:  # an unread file can't be copied first
        empty = Button(
            "Start with empty settings…",
            variant="danger",
            tooltip="Only if the file can't be repaired: set ReportFlow up again from nothing.",
        )
        empty.clicked.connect(on_start_empty)
        buttons.addWidget(empty)
    buttons.addStretch(1)
    lay.addLayout(buttons)
    return card


def confirm_start_empty(parent: QWidget, problem: dict[str, Any]) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Start with empty settings")
    box.setText("Start with empty settings?")
    box.setInformativeText(
        "All jobs, the email server, the email groups and every other setting are then gone from "
        "ReportFlow, and nothing runs until you set it up again.\n\n"
        "The file that can't be read stays as a copy in this folder:\n"
        f"{Path(problem['file']).parent}"
    )
    start = box.addButton("Start with empty settings", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.exec()
    return box.clickedButton() is start
