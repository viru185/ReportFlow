"""A job's run history: what each run did, in plain words — and the full technical log.

0.17: the right side tells the run's story first — a "What happened" card (headline, what
to do, Learn more), the steps (✓ ⚠ ✗ with how long each took), the files and the email,
and the things to check. The technical detail (run id, raw error and warnings, the worker
log with its level filter and search) is unchanged, folded under "Technical log (for
support)". Doubles as the live run monitor (polls while a run is in flight).
Log colouring/filtering is shared with the application-log viewer via ``log_format``.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from reportflow.core import explain
from reportflow.core.ipc.contract import FINAL_STATUSES
from reportflow.ui.api_client import ApiClient, ApiError
from reportflow.ui.assets import asset_icon
from reportflow.ui.feedback import show_help, toast
from reportflow.ui.kit import (
    Button,
    ComboBox,
    ElidedLabel,
    IconButton,
    ListWidget,
    ScrollArea,
    WrapLabel,
)
from reportflow.ui.log_format import LogHighlighter, filter_log_text
from reportflow.ui.style import WARNING, status_badge
from reportflow.ui.widgets import section_title

_TERMINAL_STATUSES = FINAL_STATUSES
_LEVELS = ("All", "Debug", "Info", "Success", "Warning", "Error")
_ROLE = 0x0100  # Qt.UserRole: the run's dict

_STATUS_WORDS = {
    "success": "Done",
    "failed": "Failed",
    "timed_out": "Timed out",
    "crashed": "Failed",
    "stopped": "Stopped",
    "interrupted": "Interrupted",
    "running": "Running",
}
_TRIGGER_WORDS = {
    "scheduled": "scheduled",
    "manual": "by hand",
    "test": "test run",
    "dry_run": "Build only",
}
# A plain tone -> the QLabel[tone] colour.
_TONE_LABEL = {"success": "success", "warning": "warning", "error": "danger", "info": "info"}
_STEP_MARKS = {
    "ok": ("✓", "success"),
    "warning": ("⚠", "warning"),
    "failed": ("✗", "danger"),
    "stopped": ("■", "muted"),
    "running": ("●", "info"),
}


def _said(text: str = "") -> WrapLabel:
    """A sentence about a run, shown as it is: it can quote a sheet called "T<b>1</b>"."""
    label = WrapLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    return label


def _live_text(live: dict) -> str:
    """What an in-flight run is doing, for the technical details."""
    if not live:
        return ""
    if live.get("phase") == "queued":
        return f"waiting — {live.get('waiting_for') or 'for a free slot'}"
    if live.get("stop_requested_by"):
        return f"stopping (asked by {live['stop_requested_by']})"
    step = live.get("step")
    since = live.get("step_since")
    return f"{step} (since {since[11:]})" if step and since else str(step or "starting")


def took(seconds: float | None) -> str:
    """A duration the way people say it: "9 s", "2 min 10 s", "1 h 5 min"."""
    if seconds is None:
        return ""
    total = int(round(seconds))
    if total < 60:
        return f"{total} s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} min {secs} s" if secs else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def when(started: str | None, now: datetime | None = None) -> str:
    """When a run started: "Today, 10:39", "Yesterday, 18:00", "Tue 9 Dec, 07:00"."""
    try:
        moment = datetime.fromisoformat(started or "")
    except ValueError:
        return started or "—"
    now = now or datetime.now()
    clock = f"{moment:%H:%M}"
    if moment.date() == now.date():
        return f"Today, {clock}"
    if moment.date() == (now - timedelta(days=1)).date():
        return f"Yesterday, {clock}"
    day = f"{moment:%a} {moment.day} {moment:%b}"
    if moment.year != now.year:
        day += f" {moment.year}"
    return f"{day}, {clock}"


def _seconds(run: dict) -> float | None:
    value = run.get("duration_seconds")
    if isinstance(value, int | float):
        return float(value)
    try:
        return (
            datetime.fromisoformat(run.get("finished_at") or "")
            - datetime.fromisoformat(run.get("started_at") or "")
        ).total_seconds()
    except ValueError:
        return None


def run_summary_line(run: dict) -> str:
    """The run list's second line: "by hand · 9 s"."""
    trigger = str(run.get("trigger") or "")
    parts = [_TRIGGER_WORDS.get(trigger, trigger)]
    if run.get("status") != "running":
        parts.append(took(_seconds(run)))
    return " · ".join(p for p in parts if p)


class _RunRow(QWidget):
    """One run in the list: when it started and how it ended, then how it ran and how long."""

    def __init__(self, run: dict, now: datetime) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.when = QLabel(when(run.get("started_at"), now))
        self.when.setObjectName("runWhen")
        top.addWidget(self.when, 1)
        status = str(run.get("status") or "")
        plain = explain.run_or_raw(run)
        word = _STATUS_WORDS.get(status, status.replace("_", " ").capitalize())
        if status == "success" and plain.tone == "warning":
            word = "Done ⚠"
        self.status = QLabel(word)
        self.status.setProperty("tone", _TONE_LABEL.get(plain.tone, ""))
        top.addWidget(self.status)
        lay.addLayout(top)
        self.sub = QLabel(run_summary_line(run))
        self.sub.setProperty("muted", True)
        self.sub.setProperty("size", "small")
        lay.addWidget(self.sub)


class RunHistoryDialog(QDialog):
    def __init__(self, api: ApiClient, job_name: str | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._api = api
        self._job = job_name
        self._raw_log = ""
        self._help: str | None = None
        self.setWindowTitle(f"Run history — {job_name}" if job_name else "Run history")
        self.resize(1040, 680)

        # -- left: the runs --
        self.runs = ListWidget()
        self.runs.setObjectName("runList")
        self.runs.setSpacing(0)
        self.runs.setResizeMode(ListWidget.ResizeMode.Adjust)
        self.runs.currentItemChanged.connect(lambda *_: self._show_selected())
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(8)
        runs_head = QHBoxLayout()
        runs_head.addWidget(section_title("Runs"), 1)
        refresh = IconButton(asset_icon("refresh.svg"), "Refresh the list of runs")
        refresh.clicked.connect(self.reload)
        runs_head.addWidget(refresh)
        left_lay.addLayout(runs_head)
        left_lay.addWidget(self.runs, 1)

        # -- right, top: the run's story --
        story = QWidget()
        story_lay = QVBoxLayout(story)
        story_lay.setContentsMargins(0, 0, 8, 0)
        story_lay.setSpacing(10)

        self.card = QFrame()
        self.card.setObjectName("runStory")
        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(16, 12, 16, 14)
        card_lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.status_badge_holder = QHBoxLayout()  # swapped badge widget lives here
        self._badge: QLabel | None = None
        head.addLayout(self.status_badge_holder)
        self.when_label = QLabel("")
        self.when_label.setProperty("muted", True)
        head.addWidget(self.when_label, 1)
        self.stop_button = Button(
            "Stop run",
            variant="stop",
            icon=asset_icon("stop.svg"),
            tooltip="Stop this run: its Excel is closed and nothing is emailed.",
        )
        self.stop_button.clicked.connect(self._stop_selected)
        self.stop_button.hide()
        head.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignTop)
        card_lay.addLayout(head)
        self.headline = _said("Select a run")
        self.headline.setObjectName("runHeadline")
        card_lay.addWidget(self.headline)
        self.detail = _said()
        self.detail.setProperty("muted", True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card_lay.addWidget(self.detail)
        self.todo = _said()
        self.todo.setObjectName("runTodo")
        card_lay.addWidget(self.todo)
        # A link, not a button: it lines up with the text above it.
        self.learn_more = QLabel('<a href="help">Learn more</a>')
        self.learn_more.setObjectName("runLearnMore")
        self.learn_more.setToolTip("Open the user guide at this topic")
        self.learn_more.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.learn_more.linkActivated.connect(lambda *_: show_help(self, self._help))
        card_lay.addWidget(self.learn_more)
        story_lay.addWidget(self.card)

        # Right under the card: the headline counts them ('1 thing to check').
        self.checks_title = section_title("Things to check")
        story_lay.addWidget(self.checks_title)
        self.checks_box = QWidget()
        self.checks_lay = QVBoxLayout(self.checks_box)
        self.checks_lay.setContentsMargins(4, 0, 0, 0)
        self.checks_lay.setSpacing(8)
        story_lay.addWidget(self.checks_box)

        self.steps_title = section_title("Steps")
        story_lay.addWidget(self.steps_title)
        self.steps_box = QWidget()
        self.steps_grid = QGridLayout(self.steps_box)
        self.steps_grid.setContentsMargins(4, 0, 0, 0)
        self.steps_grid.setHorizontalSpacing(10)
        self.steps_grid.setVerticalSpacing(4)
        self.steps_grid.setColumnStretch(1, 1)
        story_lay.addWidget(self.steps_box)

        self.files_title = section_title("Files and email")
        story_lay.addWidget(self.files_title)
        self.files_box = QWidget()
        self.files_grid = QGridLayout(self.files_box)
        self.files_grid.setContentsMargins(4, 0, 0, 0)
        self.files_grid.setHorizontalSpacing(10)
        self.files_grid.setVerticalSpacing(4)
        self.files_grid.setColumnStretch(1, 1)
        story_lay.addWidget(self.files_box)

        story_lay.addStretch(1)

        self.story_scroll = ScrollArea(story)

        # -- right, bottom: the technical log, folded --
        self.tech_toggle = Button("▸  Technical log (for support)", small=True, variant="quiet")
        self.tech_toggle.setObjectName("techToggle")
        self.tech_toggle.setToolTip(
            "The run's id, its exact error and warnings, and the full worker log — what "
            "support needs. Nothing is left out."
        )
        self.tech_toggle.clicked.connect(self._toggle_technical)
        self.tech = QWidget()
        tech_lay = QVBoxLayout(self.tech)
        tech_lay.setContentsMargins(0, 0, 0, 0)
        tech_lay.setSpacing(10)
        self.details = QLabel("")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        tech_lay.addWidget(self.details)
        self.level = ComboBox(min_chars=7)
        self.level.addItems(_LEVELS)
        self.level.setToolTip("Only show log lines at or above this level.")
        self.level.currentIndexChanged.connect(lambda *_: self._render_log())
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Filter to matching lines and highlight the text.")
        self.search.textChanged.connect(lambda *_: self._render_log())
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        filter_row.addWidget(QLabel("Level:"))
        filter_row.addWidget(self.level)
        filter_row.addWidget(self.search, 1)
        tech_lay.addLayout(filter_row)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log.setFont(mono)
        self._highlighter = LogHighlighter(self.log.document())
        tech_lay.addWidget(self.log, 1)
        self.tech.hide()

        right = QWidget()
        self._right = QVBoxLayout(right)
        self._right.setContentsMargins(0, 0, 0, 0)
        self._right.setSpacing(8)
        self._right.addWidget(self.story_scroll, 1)
        toggle_row = QHBoxLayout()
        toggle_row.addWidget(self.tech_toggle)
        toggle_row.addStretch(1)
        self._right.addLayout(toggle_row)
        self._right.addWidget(self.tech, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([250, 760])
        splitter.setHandleWidth(12)

        # No Close button: the title bar has one, and Esc closes the window too.
        root = QVBoxLayout(self)
        root.addWidget(splitter, 1)
        root.setContentsMargins(16, 16, 16, 16)

        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self.finished.connect(self._timer.stop)  # a closed window lives on in memory

        self.reload()

    # -- the list --

    def reload(self) -> None:
        try:
            runs = self._api.list_runs(self._job, limit=50)
        except ApiError as e:
            self.headline.setText(f"Couldn't load the runs: {e}")
            return
        current = self._current_run_id()
        now = datetime.now()
        self.runs.blockSignals(True)
        self.runs.clear()
        for r in runs:
            item = QListWidgetItem()
            item.setData(_ROLE, r)
            row = _RunRow(r, now)
            item.setToolTip(f"{r.get('started_at', '')} · run {r.get('run_id', '')}")
            item.setSizeHint(row.sizeHint())
            self.runs.addItem(item)
            self.runs.setItemWidget(item, row)
            if r["run_id"] == current:
                self.runs.setCurrentItem(item)
        self.runs.blockSignals(False)
        if self.runs.currentItem() is None and self.runs.count():
            self.runs.setCurrentRow(0)
        elif not self.runs.count():
            self._show_empty()

    def _current_run_id(self) -> str | None:
        item = self.runs.currentItem()
        return item.data(_ROLE)["run_id"] if item else None

    def _show_empty(self) -> None:
        self.headline.setText("No runs yet — they appear here once the job has run.")
        for widget in (
            self.detail,
            self.todo,
            self.learn_more,
            self.stop_button,
            self.steps_title,
            self.steps_box,
            self.files_title,
            self.files_box,
            self.checks_title,
            self.checks_box,
        ):
            widget.hide()

    def _set_badge(self, status: str | None) -> None:
        if self._badge is not None:
            # Out of the layout and hidden now: deleteLater only runs on the next loop turn,
            # and until then the old pill showed beside the new one.
            self.status_badge_holder.removeWidget(self._badge)
            self._badge.hide()
            self._badge.deleteLater()
        self._badge = status_badge(status)
        # The same word as the run list ("Done", not "success").
        word = _STATUS_WORDS.get(str(status or ""))
        if word:
            self._badge.setText(word)
        self.status_badge_holder.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignVCenter)

    # -- the selected run --

    def _show_selected(self) -> None:
        item = self.runs.currentItem()
        if item is None:
            return
        r = item.data(_ROLE)
        live: dict[str, Any] = {}
        if r.get("status") == "running":
            try:
                live = self._api.get_run(r["run_id"]).get("live") or {}
            except ApiError:
                live = {}
            self.stop_button.setVisible(bool(live))
            self.stop_button.setEnabled(not live.get("stop_requested_by"))
            self.stop_button.setText("Stopping…" if live.get("stop_requested_by") else "Stop run")
        else:
            self.stop_button.hide()
        self._set_badge(r.get("status"))
        self._show_story(r, live)
        never_started = explain.never_started(r)
        self._show_steps(
            live.get("steps") if live else r.get("steps"),
            running=bool(live),
            never_started=never_started,
        )
        self._show_files(r)
        self._show_checks(r)
        self._show_technical(r, live)
        if never_started:
            self._raw_log = "(This run never started, so it has no log.)"
        else:
            try:
                self._raw_log = self._api.get_run_log(r["run_id"]).get("log", "")
            except ApiError as e:
                self._raw_log = f"(could not load log: {e})"
        self._render_log(live=r.get("status") == "running")

    def _show_story(self, r: dict, live: dict) -> None:
        if live and r.get("status") == "running":
            plain = explain.run_or_raw({**r, "steps": live.get("steps") or []})
            if live.get("phase") == "queued":
                why = live.get("waiting_for") or "for a free slot"
                plain = explain.Plain(f"Waiting to start — {why}.", tone="info")
            elif live.get("stop_requested_by"):
                who = live["stop_requested_by"]
                plain = explain.Plain(f"Stopping — asked by {who}.", tone="info")
        else:
            plain = explain.run_or_raw(r)
        self.card.setProperty("tone", plain.tone)
        self.card.style().unpolish(self.card)
        self.card.style().polish(self.card)
        parts = [when(r.get("started_at")), run_summary_line(r)]
        self.when_label.setText(" · ".join(p for p in parts if p))
        self.headline.setText(plain.headline)
        self.detail.setText(plain.detail)
        self.detail.setVisible(bool(plain.detail))
        self.todo.setText(plain.todo)
        self.todo.setVisible(bool(plain.todo))
        self._help = plain.help
        self.learn_more.setVisible(bool(plain.help) and plain.tone in ("error", "warning"))

    @staticmethod
    def _clear(layout: QGridLayout | QVBoxLayout) -> None:
        while layout.count():
            child = layout.takeAt(0)
            widget = child.widget() if child is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _show_steps(
        self, steps: list[dict] | None, *, running: bool, never_started: bool = False
    ) -> None:
        self._clear(self.steps_grid)
        folded = explain.fold_steps([dict(s) for s in steps or []])
        self.steps_title.show()
        self.steps_box.show()
        if not folded:
            note = WrapLabel(
                "This run is still starting."
                if running
                else "This run never started, so it has no steps."
                if never_started
                else "Steps are recorded for runs from ReportFlow 0.17 on — the technical "
                "log below has everything about this one."
            )
            note.setProperty("muted", True)
            self.steps_grid.addWidget(note, 0, 0, 1, 3)
            return
        row = 0
        for step in folded:
            state = str(step.get("state") or "ok")
            mark, tone = _STEP_MARKS.get(state, ("•", "muted"))
            icon = QLabel(mark)
            icon.setObjectName("stepMark")
            icon.setProperty("tone", tone)
            icon.setProperty("muted", tone == "muted")
            icon.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            text = explain.step_label(str(step.get("text") or ""), state)
            label = _said(f"{text}…" if state == "running" else text)
            seconds = explain.step_seconds(step)
            length = QLabel(took(seconds) if seconds is not None and state != "running" else "")
            length.setProperty("muted", True)
            length.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            self.steps_grid.addWidget(icon, row, 0)
            self.steps_grid.addWidget(label, row, 1)
            self.steps_grid.addWidget(length, row, 2)
            row += 1
            why = self._step_note(step, state)
            if why:
                note = _said(why)
                note.setProperty("muted", True)
                note.setProperty("size", "small")
                self.steps_grid.addWidget(note, row, 1, 1, 2)
                row += 1

    @staticmethod
    def _step_note(step: dict, state: str) -> str:
        """A plain line under a ⚠ or ■ step (a ✗ step is the card's headline already), or
        under an alert that is still to be sent."""
        note = str(step.get("note") or "")
        waiting = state == "running" and str(step.get("text")).startswith(explain.ALERT_STEP)
        if not note or not (waiting or state in ("warning", "stopped")):
            return ""
        if waiting or state == "stopped":
            return note[:1].upper() + note[1:] + "."
        return " ".join(p.headline for p in explain.warnings(explain.split_notes(note)))

    def _caption(self, row: int, text: str, *, centred: bool = False) -> None:
        caption = QLabel(text)
        caption.setProperty("muted", True)
        align = Qt.AlignmentFlag.AlignVCenter if centred else Qt.AlignmentFlag.AlignTop
        self.files_grid.addWidget(caption, row, 0, align)

    def _file_row(self, row: int, what: str, path: str) -> None:
        self._caption(row, what, centred=True)
        name = ElidedLabel(Path(path).name)
        name.setToolTip(path)
        self.files_grid.addWidget(name, row, 1)
        show = IconButton(asset_icon("folder.svg"), "Show it in its folder")
        show.clicked.connect(lambda: _reveal(path))
        self.files_grid.addWidget(show, row, 2)

    def _show_files(self, r: dict) -> None:
        self._clear(self.files_grid)
        outputs = r.get("output_xlsx_paths") or ([r["output_xlsx"]] if r.get("output_xlsx") else [])
        row = 0
        for path in outputs:
            self._file_row(row, "Saved", path)
            row += 1
        for path in r.get("pdf_paths") or []:
            self._file_row(row, "PDF", path)
            row += 1
        attachments = r.get("attachment_paths")
        if attachments is not None and r.get("status") == "success":
            self._caption(row, "Attached")
            names = ", ".join(Path(p).name for p in attachments) or "nothing"
            self.files_grid.addWidget(_said(names), row, 1, 1, 2)
            row += 1
        mail = explain.email(r.get("email_note"))
        if mail is not None:
            self._caption(row, "Email")
            value = _said(mail.headline)
            # "Not emailed — …" is a plain fact, not news: grey, not blue.
            value.setProperty("tone", _TONE_LABEL.get(mail.tone, "") if mail.tone != "info" else "")
            value.setProperty("muted", mail.tone == "info")
            self.files_grid.addWidget(value, row, 1, 1, 2)
            row += 1
        self.files_title.setVisible(row > 0)
        self.files_box.setVisible(row > 0)

    def _show_checks(self, r: dict) -> None:
        self._clear(self.checks_lay)
        plain = explain.warnings(r.get("warnings") or [])
        for p in plain:
            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            head = _said(f"⚠  {p.headline}")
            head.setProperty("tone", "warning")
            lay.addWidget(head)
            if p.todo:
                todo = _said(p.todo)
                todo.setProperty("muted", True)
                todo.setContentsMargins(22, 0, 0, 0)
                lay.addWidget(todo)
            self.checks_lay.addWidget(box)
        self.checks_title.setVisible(bool(plain))
        self.checks_box.setVisible(bool(plain))

    def _show_technical(self, r: dict, live: dict) -> None:
        """The run exactly as recorded — for support (unchanged from 0.16)."""
        warnings = r.get("warnings") or []
        warn_line = (
            f"<br><span style='color:{WARNING};'>warnings: "
            f"{html.escape('; '.join(warnings))}</span>"
            if warnings
            else ""
        )
        duration = r.get("duration_seconds")
        took_line = f" · took {duration:.0f}s" if isinstance(duration, int | float) else ""
        outputs = r.get("output_xlsx_paths") or ([r["output_xlsx"]] if r.get("output_xlsx") else [])
        attachments = r.get("attachment_paths")
        attachment_line = (
            f"<br>attachments: {html.escape(', '.join(attachments) or 'none selected')}"
            if attachments is not None
            else ""
        )
        now = _live_text(live)
        live_line = f"<br><b>now:</b> {html.escape(now)}" if now else ""
        error = r.get("error_summary")
        output_lines = "<br>&nbsp;&nbsp;".join(html.escape(o) for o in outputs) or "—"
        self.details.setText(
            f"<b>{r['run_id']}</b> · trigger: {r.get('trigger')} · test: {r.get('is_test')}"
            f"{live_line}<br>"
            f"started: {r.get('started_at')} · finished: {r.get('finished_at') or '—'}"
            f"{took_line}<br>"
            f"output: {output_lines}<br>"
            f"email: {html.escape(r.get('email_note') or '—')}{attachment_line}"
            f"{('<br>error: ' + html.escape(error)) if error else ''}"
            f"{warn_line}"
        )

    def _toggle_technical(self) -> None:
        self.set_technical(self.tech.isHidden())

    def set_technical(self, shown: bool) -> None:
        """Unfold (or fold) the technical log; unfolded it gets most of the height."""
        self.tech.setVisible(shown)
        self.tech_toggle.setText(("▾" if shown else "▸") + "  Technical log (for support)")
        self._right.setStretchFactor(self.story_scroll, 1)
        self._right.setStretchFactor(self.tech, 2 if shown else 0)
        if shown:
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _stop_selected(self) -> None:
        item = self.runs.currentItem()
        if item is None:
            return
        run = item.data(_ROLE)
        answer = QMessageBox.question(
            self,
            "Stop run",
            f"Stop this run of '{run.get('job_name', '')}'?\n\nExcel is closed, nothing is "
            "emailed, and the run is recorded as Stopped.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._api.stop_run(run["run_id"])
        except ApiError as e:
            toast(self, f"Couldn't stop the run: {e}", "error")
            return
        toast(self, "Stopping the run…", "info")
        self.reload()
        self._show_selected()

    def _render_log(self, *, live: bool = False) -> None:
        min_level = self.level.currentText()
        min_level = "" if min_level == "All" else min_level
        search = self.search.text().strip()
        shown = filter_log_text(self._raw_log, min_level=min_level, search=search)
        self._highlighter.set_search(search)
        if shown == self.log.toPlainText():
            return
        bar = self.log.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        self.log.setPlainText(shown)
        if at_bottom or live:
            bar.setValue(bar.maximum())

    def _poll(self) -> None:
        """Follow the selected run for as long as something can still happen to it. A run that is
        over still emails its report, and its failure alert can go out much later: until 0.17.1 the
        window stopped before that, and went on saying what was no longer true."""
        item = self.runs.currentItem()
        if item is None:
            return
        run = item.data(_ROLE)
        if run["status"] != "running":
            alerting = any(step.get("state") == "running" for step in run.get("steps") or [])
            if run.get("email_note") and not alerting:
                return
            try:
                now = self._api.get_run(run["run_id"])
            except ApiError:
                return
            if all(now.get(key) == value for key, value in run.items()):
                return  # no news: drawing it again would take away what someone has marked
        self.reload()
        self._show_selected()


def _reveal(path: str) -> None:
    from reportflow.ui.fs_util import reveal

    reveal(path)
