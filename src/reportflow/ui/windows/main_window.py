"""Dashboard main window: slim header + stat strip + job cards, with a menu bar.

Talks only to the local API. Presentation lives here; all actions go through the same
ApiClient methods regardless of where they're triggered (menu, card button, …).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from reportflow import __about__ as about
from reportflow.core import paths
from reportflow.core.ipc.contract import FAILURE_STATUSES
from reportflow.ui import threads
from reportflow.ui.api_client import ApiClient, ApiError
from reportflow.ui.assets import asset_icon, logo_pixmap
from reportflow.ui.feedback import restore_geometry, save_geometry, toast
from reportflow.ui.fs_util import reveal, save_start_path
from reportflow.ui.kit import Button, ElidedLabel, IconButton, Menu, Reorder, ScrollArea, Tag
from reportflow.ui.schedule_compile import ago_text, describe, friendly_time, problem_lines
from reportflow.ui.style import (
    card_frame,
    connection_pill,
    stage_badge,
    status_badge,
    status_edge,
)
from reportflow.ui.updater import UpdateInfo, check_latest
from reportflow.ui.windows import whats_new_dialog
from reportflow.ui.windows.about_dialog import AboutDialog
from reportflow.ui.windows.config_problem import (
    NOT_NOW,
    STATUS_TEXT,
    config_problem,
    confirm_start_empty,
    problem_card,
)
from reportflow.ui.windows.help_dialog import HelpDialog
from reportflow.ui.windows.job_editor import JobEditorDialog
from reportflow.ui.windows.log_view import RunHistoryDialog
from reportflow.ui.windows.log_viewer_dialog import LogViewerDialog
from reportflow.ui.windows.settings_dialog import SettingsDialog
from reportflow.ui.windows.transfer_dialogs import (
    export_jobs_flow,
    export_settings_flow,
    import_jobs_flow,
    import_settings_flow,
)
from reportflow.ui.windows.update_dialog import UpdateDialog


def _elapsed_text(started_at: str | None) -> str:
    """Human elapsed time since an ISO timestamp — '38s', '2m 10s'; '' when unknown."""
    if not started_at:
        return ""
    try:
        seconds = int((datetime.now() - datetime.fromisoformat(started_at)).total_seconds())
    except ValueError:
        return ""
    if seconds < 0:
        return ""
    if seconds < 120:
        return f"{seconds}s"
    return f"{seconds // 60}m {seconds % 60}s"


def _live_line(active: dict[str, Any]) -> str:
    """The running card's detail line: what the run is doing, and for how long."""
    if active.get("phase") == "queued":
        why = active.get("waiting_for") or "for a free slot"
        return f"Waiting — {why}"
    step = active.get("step")
    if active.get("stop_requested_by") or active.get("phase") == "stopping":
        return f"Stopping — {step}" if step else "Stopping…"
    if not step:
        return "Starting…"
    since = active.get("step_since")
    return f"{step} · {_elapsed_text(since)}" if since else str(step)


class _UpdateCheckThread(QThread):
    found = Signal(object)  # UpdateInfo

    def __init__(self, *, silent: bool) -> None:
        super().__init__()  # no parent: the app may be closed first (see ui/threads.py)
        self.silent = silent  # not asked for by the user: say nothing when there is none
        self.reported = False  # an update was found and shown

    def run(self) -> None:
        info = check_latest()
        if info is not None:
            self.found.emit(info)


class _JobCard(QFrame):
    edit_requested = Signal()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Menu or (
            event.key() == Qt.Key.Key_F10 and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.customContextMenuRequested.emit(self.rect().center())
            event.accept()
        else:
            super().keyPressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, api: ApiClient | None = None) -> None:
        super().__init__()
        self._api = api or ApiClient()
        self._connected = False
        self._update_thread: _UpdateCheckThread | None = None
        # Card rebuild bookkeeping: skip identical rebuilds, and defer them while a popup
        # (a card's ⋯ menu) is open — rebuilding destroys the menu under the cursor.
        self._cards_signature: str | None = None
        self._refresh_pending = False
        # Why the service can't read its settings file (see config_problem.py), or None.
        self._config_problem: dict[str, Any] | None = None
        self._job_count = 0
        self.setWindowTitle(about.NAME)
        self.resize(920, 620)
        self._build_menu()
        self._build()
        restore_geometry(self, "main_window")

        self._timer = QTimer(self)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        # The window's own timer, stopped when it closes: a window closed within the delay
        # must not pop "What's new" up afterwards (it did, in the tests, over later windows).
        self._whats_new_timer = QTimer(self)
        self._whats_new_timer.setSingleShot(True)
        self._whats_new_timer.timeout.connect(self._whats_new_after_update)
        self._whats_new_timer.start(800)
        QTimer.singleShot(1500, self._startup_update_check)

    # -- construction ------------------------------------------------------------

    def _build_menu(self) -> None:
        bar = self.menuBar()

        # File — job actions, tidy Import/Export submenus, settings, exit.
        file_menu = bar.addMenu("&File")
        new_job = file_menu.addAction("New Job…", self._new_job)
        file_menu.addAction("Refresh", self.refresh)
        file_menu.addSeparator()
        import_menu = file_menu.addMenu("Import")
        import_menu.addAction("Jobs…", self._import_jobs)
        import_menu.addAction("Settings…", self._import_settings)
        export_menu = file_menu.addMenu("Export")
        export_menu.addAction("Jobs…", self._export_jobs)
        export_menu.addAction("Settings…", self._export_settings)
        file_menu.addSeparator()
        file_menu.addAction("Settings…", self._open_settings)
        file_menu.addSeparator()
        file_menu.addAction("Exit", self.close)
        file_menu.setToolTipsVisible(True)

        # Logs — everything diagnostics-related in one place.
        logs_menu = bar.addMenu("&Logs")
        app_logs = logs_menu.addAction("Application logs (technical)…", self._open_app_logs)
        # 0.17: most people want a job's own history, which says what happened plainly.
        app_logs.setToolTip(
            "The service's and the app's own logs, for support. To see what a job's runs did, "
            "in plain words, use Logs on the job's card (⋯)."
        )
        logs_menu.setToolTipsVisible(True)
        logs_menu.addSeparator()
        logs_menu.addAction("Export logs to zip…", self._export_logs)
        send_logs = logs_menu.addAction("Send logs to support…", self._send_support_logs)
        logs_menu.addSeparator()
        old_logs = logs_menu.addAction("Delete old logs…", self._purge_old_logs)
        logs_menu.addAction("Delete ALL logs…", self._purge_all_logs)
        logs_menu.addSeparator()
        logs_menu.addAction("Open data folder", self._open_data_folder)
        # What reads the settings (which email server? how old is an old log?) or saves to them.
        self._needs_config: list[QAction] = [
            new_job,
            import_menu.menuAction(),
            export_menu.menuAction(),
            send_logs,
            old_logs,
        ]

        help_menu = bar.addMenu("&Help")
        help_guide = help_menu.addAction("Help guide", self._open_help)
        help_guide.setShortcut(QKeySequence(Qt.Key.Key_F1))
        help_menu.addAction("What's new", self._open_whats_new)
        help_menu.addSeparator()
        help_menu.addAction("Check for updates…", self._manual_update_check)
        help_menu.addAction(f"About {about.NAME}", self._open_about)

    def _build(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(16)

        # Header: logo + title + stat strip + actions + connection pill, one tight row.
        header = QHBoxLayout()
        header.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(logo_pixmap(24))
        title = QLabel(about.NAME)
        title.setProperty("size", "title")
        header.addWidget(logo)
        header.addWidget(title)
        header.addSpacing(16)

        self.card_jobs = self._stat_pill("Jobs")
        self.card_active = self._stat_pill("Active")
        self.card_failures = self._stat_pill("Failures")
        for pill, _value in (self.card_jobs, self.card_active, self.card_failures):
            header.addWidget(pill)
        header.addStretch()
        new_btn = Button("+ New Job", variant="primary")
        new_btn.clicked.connect(self._new_job)
        refresh_btn = IconButton(
            asset_icon("refresh.svg"),
            "Refresh now — the dashboard auto-refreshes every 4 seconds.",
            variant="tool",
            size=0,
        )
        refresh_btn.clicked.connect(self.refresh)
        # 0.17: the guide in plain sight — "Help" in the menu bar went unnoticed.
        self.guide_btn = Button("Guide", icon=asset_icon("book.svg"))
        self.guide_btn.setToolTip(
            "The user guide: how to set up a job, read its runs, and fix\n"
            "common problems (F1 opens it too)."
        )
        self.guide_btn.clicked.connect(self._open_help)
        header.addWidget(self.guide_btn)
        header.addWidget(new_btn)
        self.new_btn = new_btn
        header.addWidget(refresh_btn)
        header.addSpacing(8)
        self.conn_label = QLabel(connection_pill(False))
        header.addWidget(self.conn_label)
        root.addLayout(header)

        # Warning banner shown when the service runs as LocalSystem (VSTO/PI add-ins can't
        # load there → reports come out #NAME?). Hidden until refresh() detects it.
        self.system_banner = QFrame()
        self.system_banner.setProperty("banner", "danger")
        banner_row = QHBoxLayout(self.system_banner)
        banner_row.setContentsMargins(10, 4, 10, 4)
        banner_label = QLabel(
            "⚠ ReportFlow is running as LocalSystem — PI DataLink can't load. "
            "Set a Windows account to fix it."
        )
        banner_label.setWordWrap(True)
        banner_fix = Button("Set account…", variant="primary")
        banner_fix.clicked.connect(self._open_service_account)
        banner_row.addWidget(banner_label, 1)
        banner_row.addWidget(banner_fix)
        self.system_banner.setVisible(False)
        root.addWidget(self.system_banner)

        # Job cards in a scroll area
        self.jobs_container = QWidget()
        self.jobs_layout = QVBoxLayout(self.jobs_container)
        self.jobs_layout.setContentsMargins(0, 0, 0, 0)
        self.jobs_layout.setSpacing(12)
        self.jobs_layout.addStretch()
        # Cards are listed in the saved order: drag a card's grip (left edge), Alt+Up/Down,
        # or Move up / Move down in its menu (0.15).
        self._jobs_reorder = Reorder(self.jobs_container, self._cards)
        self._jobs_reorder.moved.connect(self._move_job)

        scroll = ScrollArea(self.jobs_container)
        root.addWidget(scroll, 1)

        self.setCentralWidget(central)
        # The window opens with focus on + New Job, as before 0.17 — not on Guide, the first
        # button in the row, whose focus ring would look like a highlight. (Only once the
        # central widget is in the window does the focus stick.)
        self.new_btn.setFocus(Qt.FocusReason.OtherFocusReason)
        self.statusBar().showMessage("Starting…")

    @staticmethod
    def _stat_pill(label: str) -> tuple[QFrame, QLabel]:
        pill = card_frame()
        lay = QHBoxLayout(pill)
        lay.setContentsMargins(10, 3, 10, 3)
        lay.setSpacing(6)
        value_label = QLabel("0")
        value_label.setProperty("size", "stat")
        word = QLabel(label)
        word.setProperty("muted", True)
        word.setProperty("size", "small")
        lay.addWidget(value_label)
        lay.addWidget(word)
        return pill, value_label

    # -- data --------------------------------------------------------------------

    def refresh(self) -> None:
        try:
            status = self._api.system_status()
            jobs = self._api.list_jobs()
        except ApiError as e:
            self._connected = False
            self.conn_label.setText(connection_pill(False))
            self.conn_label.setToolTip(str(e))
            self.statusBar().showMessage("Disconnected — is the ReportFlow service running?")
            return
        self._connected = True
        self._job_count = len(jobs)
        self.conn_label.setText(connection_pill(True))
        self.conn_label.setToolTip("")
        self.system_banner.setVisible(bool(status.get("service_account_is_system")))

        failures = sum(1 for j in jobs if (j.get("last_status") or "") in FAILURE_STATUSES)
        self.card_jobs[1].setText(str(len(jobs)))
        self.card_active[1].setText(str(len(status.get("active_runs", []))))
        self.card_failures[1].setText(str(failures))

        self._config_problem = config_problem(status)
        self._enable_config_actions(self._config_problem is None)
        if self._config_problem:
            self.statusBar().showMessage(STATUS_TEXT)
            self.conn_label.setToolTip(STATUS_TEXT)
        elif status.get("restart_needed"):
            self.statusBar().showMessage(f"⚠ {status['restart_needed']}")
            self.conn_label.setToolTip(str(status["restart_needed"]))
        else:
            self.statusBar().showMessage(
                f"Connected · v{status.get('version')} · "
                f"{len(status.get('scheduled_jobs', []))} trigger(s) scheduled"
            )

        if QApplication.activePopupWidget() is not None or self._jobs_reorder.dragging:
            # A card's ⋯ menu is open (or a card is being dragged): the 4 s rebuild used to
            # delete the card — and the menu — out from under the user. Rebuild after.
            self._refresh_pending = True
            return
        self._refresh_pending = False
        # Relative texts ("5m ago", "next: today 18:00") change by the minute and a running
        # card's elapsed badge by the second — fold those into the signature so an idle
        # dashboard isn't torn down and rebuilt every 4 s for nothing.
        running = any((j.get("last_status") or "") == "running" for j in jobs)
        clock = datetime.now().strftime("%Y%m%d%H%M%S" if running else "%Y%m%d%H%M")
        signature = repr(self._config_problem or (clock, jobs))
        if signature == self._cards_signature:
            return
        self._cards_signature = signature
        self._populate(jobs)

    def _enable_config_actions(self, readable: bool) -> None:
        """Grey out what needs the settings file while the service can't read it, and say why."""
        items: list[QWidget | QAction] = [self.new_btn, *self._needs_config]
        for item in items:
            item.setEnabled(readable)
            item.setToolTip("" if readable else NOT_NOW)

    def _start_empty(self) -> None:
        if self._config_problem is None or not confirm_start_empty(self, self._config_problem):
            return
        try:
            copy = self._api.start_with_empty_settings().get("copy")
        except ApiError as e:
            toast(self, str(e), "error")
        else:
            logger.info("Started with empty settings; the old file is kept as {}", copy)
            kept = f" The old file is kept as {Path(copy).name}." if copy else ""
            toast(
                self,
                f"ReportFlow has empty settings now.{kept}",
                "success",
                action=("Show in folder", lambda: reveal(copy)) if copy else None,
            )
        self.refresh()

    def _on_card_menu_closed(self) -> None:
        if self._refresh_pending:
            # Deferred so the menu finishes closing (and its action fires) first.
            QTimer.singleShot(0, self.refresh)

    def _cards(self) -> list[_JobCard]:
        """The job cards, top to bottom."""
        cards = []
        for i in range(self.jobs_layout.count()):
            item = self.jobs_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if isinstance(widget, _JobCard):
                cards.append(widget)
        return cards

    def _card_index(self, card: _JobCard) -> int:
        cards = self._cards()
        return cards.index(card) if card in cards else -1

    def _move_job(self, source: int, target: int) -> None:
        """Move a card at once, then save the order; a refusal (another window changed the
        jobs meanwhile) reloads the dashboard."""
        cards = self._cards()
        if not (0 <= source < len(cards) and 0 <= target < len(cards)):
            return
        names = [str(card.property("jobName")) for card in cards]
        names.insert(target, names.pop(source))
        card = cards[source]
        self.jobs_layout.removeWidget(card)
        self.jobs_layout.insertWidget(target, card)
        card.setFocus(Qt.FocusReason.OtherFocusReason)
        try:
            self._api.reorder_jobs(names)
        except ApiError as e:
            toast(self, f"Couldn't save the new order: {e}", "error")
        self._cards_signature = None
        self.refresh()

    def _populate(self, jobs: list[dict]) -> None:
        # The card with the keyboard keeps it across the rebuild (e.g. after Alt+Down).
        focus = QApplication.focusWidget()
        focused = next(
            (
                card.property("jobName")
                for card in self._cards()
                if focus is not None and (focus is card or card.isAncestorOf(focus))
            ),
            None,
        )
        # Clear existing cards (keep the trailing stretch).
        while self.jobs_layout.count() > 1:
            item = self.jobs_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

        if self._config_problem:
            card = problem_card(self._config_problem, self._start_empty)
            self.jobs_layout.insertWidget(0, card)
            return
        if not jobs:
            empty = QLabel("No jobs yet — click “+ New Job” to create your first report job.")
            empty.setProperty("muted", True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.jobs_layout.insertWidget(0, empty)
            return

        for i, job in enumerate(jobs):
            card = self._job_card(job, index=i, count=len(jobs))
            self.jobs_layout.insertWidget(i, card)
            if focused is not None and card.property("jobName") == focused:
                card.show()  # a layout shows new widgets a moment later; focus needs it now
                card.setFocus(Qt.FocusReason.OtherFocusReason)

    def _job_card(self, job: dict[str, Any], *, index: int = 0, count: int = 1) -> QFrame:
        enabled = bool(job.get("enabled", True))
        # 0.16: "in flight" comes from the service's live run (waiting, running, stopping),
        # not from the last row's status — a row a crash left "running" no longer locks the
        # card forever.
        active: dict[str, Any] | None = job.get("active") or None
        running = active is not None
        phase = (active or {}).get("phase")
        stopping = bool(active and (active.get("stop_requested_by") or phase == "stopping"))

        # Scheduling and run status are independent: paused jobs can still run manually.
        # A paused card is dimmed as a whole — muted text, stage pill and grey edge — with no
        # extra status pill (owner's call, 0.12); a manual run on it still shows amber.
        paused = not enabled
        card = _JobCard()
        card.setProperty("card", True)
        card.setProperty("paused", paused)
        last = job.get("last_status")
        if running:
            edge = "running"
        elif paused or last == "running":  # a "running" row with no run behind it
            edge = "muted"
        else:
            edge = status_edge(last)
        card.setProperty("edge", edge)
        card.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        card.setAccessibleName(f"Job {job.get('name', '')}")
        card.setProperty("jobName", str(job.get("name", "")))
        card.setToolTip("Double-click to edit. Right-click for job options.")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)  # the left margin holds the drag grip
        lay.setSpacing(12)
        # Inset past the card's 3 px status edge.
        self._jobs_reorder.attach(card, inset=4)
        self._jobs_reorder.keys(card, partial(self._card_index, card))

        info = QVBoxLayout()
        info.setSpacing(8)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name = QLabel(str(job.get("name", "")))
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setWordWrap(True)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name_font = name.font()
        name_font.setBold(True)
        name.setFont(name_font)
        if paused:
            name.setProperty("muted", True)
            name.setToolTip("Paused — scheduled runs are off; ▸ Resume turns them back on.")
        # Ignored size policy permits wrapping, but it needs a stretch allocation:
        # a trailing spacer previously took all the width and made the name disappear.
        name_row.addWidget(name, 1)
        if job.get("last_email_failed"):
            email_warn = Tag("Email failed", kind="danger")
            email_warn.setToolTip(
                job.get("last_email_note") or "The last run's report email failed to send."
            )
            name_row.addWidget(email_warn)
        info.addLayout(name_row)

        parts: list[str] = []
        if running:
            parts.append(_live_line(active or {}))
        elif enabled:
            next_at = friendly_time(job.get("next_run_at"))
            parts.append(
                f"next: {next_at}" if next_at else describe(job.get("schedule_crons") or [])
            )
        last_status = job.get("last_status")
        if running:
            pass  # the live line above says what it's doing
        elif last_status:
            ago = ago_text(job.get("last_run_at"))
            status_text = str(last_status).replace("_", " ")
            parts.append(f"last: {status_text} {ago}" if ago else f"last: {status_text}")
        else:
            parts.append("no runs yet")
        sheets = f"{job.get('sheet_count') or 0} sheet(s)"
        workbooks = int(job.get("workbook_count") or 1)
        if not running:
            parts.append(f"{workbooks} files · {sheets}" if workbooks > 1 else sheets)
        detail = QLabel(" · ".join(parts))
        detail.setWordWrap(True)
        detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        detail.setProperty("muted", True)
        info.addWidget(detail)
        headline = job.get("last_headline")
        if not running and headline and last_status in FAILURE_STATUSES:
            # 0.17: why it failed, in the run history's words — the full story is in Logs.
            why = ElidedLabel(str(headline), mode=Qt.TextElideMode.ElideRight, max_hint=2000)
            why.setObjectName("jobWhy")
            why.setProperty("tone", "danger")
            todo = job.get("last_todo") or ""
            why.setToolTip(f"{headline}\n\n{todo}\n\nLogs (⋯) has what happened, step by step.")
            info.addWidget(why)
        schedule_problems = job.get("schedule_problems") or []
        if schedule_problems:
            # The service skips a rule that can't run: its runs just don't come, and with another,
            # good rule in the job even "next: …" looks fine — so the card has to say it.
            text = f"Schedule problem: {schedule_problems[0]} Edit the job to fix it."
            skipped = ElidedLabel(text, mode=Qt.TextElideMode.ElideRight, max_hint=2000)
            skipped.setObjectName("jobScheduleProblem")
            skipped.setTextFormat(Qt.TextFormat.PlainText)  # it quotes the rule as typed
            skipped.setProperty("tone", "warning")
            skipped.setToolTip(
                "The job never runs on a schedule rule that can't be used:\n"
                f"{problem_lines(schedule_problems)}\n\n"
                "To fix it, edit the job and open the Schedule tab."
            )
            info.addWidget(skipped)
        lay.addLayout(info, 1)
        if running:
            # Elapsed time rides the dashboard's existing refresh timer.
            word = "stopping" if stopping else "waiting" if phase == "queued" else "running"
            since = (active or {}).get("worker_started_at") or job.get("last_run_at")
            badge = status_badge(word, f"· {_elapsed_text(since)}")
            lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(
            stage_badge(job.get("stage", "testing"), muted=paused), 0, Qt.AlignmentFlag.AlignVCenter
        )

        def _btn(
            label: str,
            tip: str,
            slot,
            *,
            icon: str,
            accent: bool = False,
            active: bool = True,
        ) -> Button:
            primary = accent and enabled
            b = Button(
                label,
                variant="primary" if primary else "secondary",
                icon=asset_icon(icon, disabled="play-muted.svg" if icon == "play.svg" else None),
                tooltip=tip,
            )
            if not active:
                b.setEnabled(False)
                b.setToolTip("Already running — stop it, or wait for it to finish.")
            b.clicked.connect(slot)
            return b

        job_name = job.get("name", "")
        card.edit_requested.connect(lambda: self._edit_job(job_name))
        testing = job.get("stage", "testing") != "live"
        # Daily actions stay single-click; everything occasional lives behind ⋯ (an
        # owner-approved amendment to the single-click policy — keeps cards scannable).
        run_tip = (
            "Builds the report and emails the TEST recipients (job is in Testing)."
            if testing
            else "Builds the report and emails the Production recipients (job is in Production)."
        )
        lay.addWidget(
            _btn(
                "Run",
                run_tip,
                lambda *_: self._trigger(job_name, mode="run"),
                icon="play.svg" if enabled else "play-muted.svg",
                accent=True,
                active=not running,
            )
        )
        if running:
            # Stop takes Build only's place while the job runs (owner's choice, 0.16).
            stop = Button(
                "Stopping…" if stopping else "Stop",
                variant="stop",
                icon=asset_icon("stop.svg"),
                tooltip="Stop this run: its Excel is closed and nothing is emailed.",
            )
            stop.setEnabled(not stopping)
            stop.clicked.connect(lambda *_, j=job: self._stop_run(j))
            lay.addWidget(stop)
        else:
            lay.addWidget(
                _btn(
                    "Build only",
                    "Builds the report without emailing anyone. Enable Require PI DataLink in "
                    "Advanced to require add-in connection.",
                    lambda *_: self._trigger(job_name, mode="dry"),
                    icon="eye.svg",
                )
            )
        if not enabled:
            resume = _btn(
                "Resume",
                "Re-enable scheduling for this job (one click).",
                lambda *_: self._set_enabled(job_name, True),
                icon="play.svg",
            )
            resume.set_variant("primary")  # THE call-to-action on a paused card
            lay.addWidget(resume)
        elif testing:
            lay.addWidget(
                _btn(
                    "Move to production",
                    "Promote this job: future runs (incl. scheduled) email the Production "
                    "recipients instead of the Test recipients.",
                    lambda *_: self._go_live(job),
                    icon="promote.svg",
                )
            )

        more = IconButton(asset_icon("more.svg"), "More actions", variant="tool", size=0)
        more.setPopupMode(IconButton.ToolButtonPopupMode.InstantPopup)
        menu = Menu(more)
        if running and not stopping:
            menu.addAction(asset_icon("stop.svg"), "Stop run", lambda *_, j=job: self._stop_run(j))
            menu.addSeparator()
        menu.addAction(
            asset_icon("folder.svg"),
            "Open last report",
            lambda *_, j=job: self._open_last_report(j),
        ).setToolTip("Open the last report's folder (file selected).")
        menu.addAction(asset_icon("edit.svg"), "Edit", lambda *_: self._edit_job(job_name))
        menu.addAction(asset_icon("list.svg"), "Logs", lambda *_: self._view_logs(job_name))
        menu.addAction(
            asset_icon("copy.svg"), "Duplicate", lambda *_: self._duplicate_job(job_name)
        )
        if testing and not enabled:
            # Promote is normally a visible button; on a paused card Resume takes that
            # slot, so keep Go live reachable here.
            menu.addAction(
                asset_icon("promote.svg"),
                "Move to production",
                lambda *_, j=job: self._go_live(j),
            )
        if enabled:
            menu.addAction(
                asset_icon("pause.svg"), "Pause", lambda *_: self._set_enabled(job_name, False)
            )
        if count > 1:
            menu.addSeparator()
            # After a tab, Qt shows the text in the menu's key column. Only a hint: the
            # card's own Alt+Up/Down does the work — a shortcut on every card's menu would
            # make the key ambiguous, and Qt then runs none of them.
            up = menu.addAction(
                asset_icon("move-up.svg"),
                "Move up\tAlt+↑",
                lambda *_, c=card: self._jobs_reorder.step(self._card_index(c), -1),
            )
            up.setEnabled(index > 0)
            down = menu.addAction(
                asset_icon("move-down.svg"),
                "Move down\tAlt+↓",
                lambda *_, c=card: self._jobs_reorder.step(self._card_index(c), 1),
            )
            down.setEnabled(index < count - 1)
        menu.addSeparator()
        menu.addAction(asset_icon("trash.svg"), "Delete", lambda *_: self._delete_job(job_name))
        menu.aboutToHide.connect(self._on_card_menu_closed)
        more.setMenu(menu)
        card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        card.customContextMenuRequested.connect(lambda pos: menu.popup(card.mapToGlobal(pos)))
        lay.addWidget(more)

        return card

    # -- job actions --------------------------------------------------------------

    def _new_job(self) -> None:
        dlg = JobEditorDialog(
            self._api, None, self, save_handler=lambda d: self._save(d, create=True)
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._saved(dlg, create=True)

    def _edit_job(self, name: str) -> None:
        try:
            job = self._api.get_job(name)["job"]
        except ApiError as e:
            toast(self, f"Couldn't open {name}: {e}", "error")
            return
        dlg = JobEditorDialog(
            self._api, job, self, save_handler=lambda d: self._save(d, create=False)
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._saved(dlg, create=False)

    def _save(self, dlg: JobEditorDialog, *, create: bool) -> str | None:
        """Store the editor's job (called by the open editor). Returns the service's
        refusal to show in the editor — which then stays open — or None."""
        payload = dlg.payload()
        logger.info("{} job {!r}", "Creating" if create else "Updating", payload.get("name"))
        # Saved under its ORIGINAL name: a changed name in the payload is a rename.
        original = dlg.original_name() or payload["name"]
        try:
            if create:
                self._api.create_job(payload)
            else:
                self._api.update_job(original, payload)
            template = dlg.template_html()
            if template is not None:
                self._api.put_email_template(payload["name"], template)
        except ApiError as e:
            return str(e)
        return None

    def _saved(self, dlg: JobEditorDialog, *, create: bool) -> None:
        payload = dlg.payload()
        original = dlg.original_name() or payload["name"]
        self.refresh()
        if not create and original != payload["name"]:
            self.statusBar().showMessage(
                f"Renamed {original!r} to {payload['name']!r} — its run history came along."
            )
        if create:
            self.statusBar().showMessage(
                f"Job {payload.get('name')!r} created in Testing — click ▶ Run to build it "
                "and email the test recipients; Move to production when you're happy with it."
            )

    def _delete_job(self, name: str) -> None:
        confirm = QMessageBox.question(self, "Delete", f"Delete job {name!r}?")
        if confirm != QMessageBox.StandardButton.Yes:
            return
        logger.info("Deleting job {!r}", name)
        try:
            self._api.delete_job(name)
        except ApiError as e:
            toast(self, f"Couldn't delete {name}: {e}", "error")
            return
        toast(self, f"Deleted {name}.", "success")
        self.refresh()

    def _stop_run(self, job: dict[str, Any]) -> None:
        """Ask, then stop the job's in-flight run (waiting or running)."""
        name = str(job.get("name", ""))
        run_id = (job.get("active") or {}).get("run_id")
        if not run_id:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Stop run")
        box.setText(f"Stop '{name}'?")
        box.setInformativeText(
            "Excel is closed, nothing is emailed, and the run is recorded as Stopped. "
            "You can run it again whenever you like."
        )
        stop = box.addButton("Stop run", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is not stop:
            return
        try:
            self._api.stop_run(run_id)
        except ApiError as e:
            toast(self, f"Couldn't stop {name}: {e}", "error")
            return
        logger.info("Stop requested for {!r} (run {})", name, run_id)
        toast(self, f"Stopping {name}…", "info")
        self._cards_signature = None
        self.refresh()

    def _trigger(self, name: str, *, mode: str = "run") -> None:
        api_call = {"run": self._api.run_job, "dry": self._api.dry_run_job}[mode]
        kind = {"run": "Run", "dry": "Build only"}[mode]
        try:
            resp = api_call(name)
        except ApiError as e:
            toast(self, f"{kind} didn't start: {e}", "error")
            return
        logger.info("{} started for {!r}: run {}", kind, name, resp.get("run_id"))
        self.statusBar().showMessage(f"{kind} started for {name} (run {resp['run_id']})")
        RunHistoryDialog(self._api, name, self).exec()

    def _go_live(self, job: dict[str, Any]) -> None:
        """Promote a testing job to live after an explicit, recipient-naming confirmation."""
        name = job.get("name", "")
        recipients = ", ".join(job.get("prod_recipients") or []) or "the Production recipients"
        confirm = QMessageBox.question(
            self,
            "Move to production",
            f"Move {name!r} to production?\n\n"
            f"Future runs — including scheduled ones — will email:\n{recipients}\n\n"
            "You can move it back to Testing from the job editor's Email tab.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            self._api.set_job_stage(name, "live")
        except ApiError as e:
            toast(self, f"Couldn't move {name} to production: {e}", "error")
            return
        logger.info("Job {!r} promoted to live", name)
        self.statusBar().showMessage(
            f"{name} is now in Production — future runs email the Production recipients."
        )
        self.refresh()

    def _set_enabled(self, name: str, enabled: bool) -> None:
        """One-click Pause/Resume: flip `enabled` through the normal update path (the
        service re-validates and re-schedules)."""
        try:
            job = self._api.get_job(name)["job"]
            job["enabled"] = enabled
            self._api.update_job(name, job)
        except ApiError as e:
            toast(self, f"Couldn't {'resume' if enabled else 'pause'} {name}: {e}", "error")
            return
        logger.info("Job {!r} {}", name, "resumed" if enabled else "paused")
        self.statusBar().showMessage(
            f"{name} resumed — next run per its schedule."
            if enabled
            else f"{name} paused — scheduling is off; manual runs still work."
        )
        self.refresh()

    def _open_last_report(self, job: dict[str, Any]) -> None:
        """Open Explorer at the last successful report, file pre-selected."""
        path_text = job.get("last_output_xlsx")
        if not path_text:
            self.statusBar().showMessage("No successful report yet — run the job first.")
            return
        path = Path(path_text)
        if path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])  # noqa: S603,S607
        elif path.parent.exists():
            os.startfile(str(path.parent))  # noqa: S606 — deliberate shell open
        else:
            self.statusBar().showMessage(f"Last report no longer exists: {path}")

    def _duplicate_job(self, name: str) -> None:
        """New job pre-filled with EVERYTHING from an existing one, template included
        (fresh name, starts in Testing)."""
        try:
            job = self._api.get_job(name)["job"]
            template = self._api.get_email_template(name)
        except ApiError as e:
            toast(self, f"Couldn't duplicate {name}: {e}", "error")
            return
        linked = template.get("path") if template.get("linked") else None
        dlg = JobEditorDialog(
            self._api,
            None,
            self,
            save_handler=lambda d: self._save(d, create=True),
            prefill=job,
            prefill_template=None if linked else (template.get("content") or None),
            prefill_template_link=linked,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._saved(dlg, create=True)

    def _view_logs(self, name: str | None = None) -> None:
        RunHistoryDialog(self._api, name, self).exec()

    # -- file menu actions ---------------------------------------------------------

    def _open_settings(self) -> None:
        SettingsDialog(self._api, self).exec()

    def _open_service_account(self) -> None:
        dlg = SettingsDialog(self._api, self, focus_service_account=True)
        if dlg.exec():
            self.refresh()

    def _open_app_logs(self) -> None:
        LogViewerDialog(self._api, self).exec()

    def _open_data_folder(self) -> None:
        os.startfile(str(paths.data_root()))  # noqa: S606 — deliberate shell open

    def _export_jobs(self) -> None:
        export_jobs_flow(self._api, self)

    def _import_jobs(self) -> None:
        if import_jobs_flow(self._api, self):
            self.refresh()

    def _export_settings(self) -> None:
        export_settings_flow(self._api, self)

    def _import_settings(self) -> None:
        import_settings_flow(self._api, self)

    def _ask_dev_note(self, title: str) -> str | None:
        """Prompt for an optional problem description. Returns the note, or None if cancelled."""
        note, ok = QInputDialog.getMultiLineText(
            self,
            title,
            "Describe the problem for the developer (optional — leave blank to skip):",
        )
        return note if ok else None

    def _export_logs(self) -> None:
        """Build the diagnostic zip and let the user save it locally (email may be down)."""
        note = self._ask_dev_note("Export logs to zip")
        if note is None:
            return
        try:
            resp = self._api.export_logs(note)
        except ApiError as e:
            toast(self, f"Couldn't export the logs: {e}", "error")
            return
        source = Path(resp.get("bundle", ""))
        if not source.exists():
            toast(self, "The service didn't produce a log bundle.", "error")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save logs to zip", save_start_path(None, source.name), "Zip archive (*.zip)"
        )
        if not dest:
            return
        try:
            shutil.copyfile(source, dest)
        except OSError as e:
            toast(self, f"Couldn't save the zip: {e}", "error")
            return
        logger.info("Exported diagnostic logs to {}", dest)
        toast(
            self,
            f"Logs saved to {Path(dest).name}.",
            "success",
            action=("Show in folder", lambda: reveal(dest)),
        )

    def _send_support_logs(self) -> None:
        try:
            recipients = ", ".join(
                self._api.get_config().get("test", {}).get("developer_bundle_recipients", [])
            )
        except ApiError:
            recipients = "the configured support email"
        note, ok = QInputDialog.getMultiLineText(
            self,
            "Send logs to support",
            "Send the full diagnostic bundle (logs + sanitized settings, no passwords) "
            f"to {recipients or 'the configured support email'}.\n\n"
            "Describe the problem for the developer (optional):",
        )
        if not ok:
            return
        try:
            resp = self._api.send_dev_logs(note)
        except ApiError as e:
            toast(self, f"Couldn't send the logs: {e}", "error")
            return
        toast(self, f"Logs sent to {', '.join(resp.get('recipients', []))}.", "success")

    @staticmethod
    def _purge_summary(stats: dict) -> str:
        def n(count: int, word: str) -> str:
            return f"{count} {word}{'' if count == 1 else 's'}"

        mb = stats.get("bytes_freed", 0) / 1e6
        return (
            f"Freed {mb:.1f} MB — {n(stats.get('run_dirs', 0), 'run folder')}, "
            f"{n(stats.get('bundles', 0), 'bundle')}, {n(stats.get('log_files', 0), 'log file')}, "
            f"{n(stats.get('db_rows', 0), 'history row')}."
        )

    def _purge_old_logs(self) -> None:
        try:
            days = int(self._api.get_config().get("app", {}).get("log_retention_days", 30))
        except ApiError:
            days = 30
        confirm = QMessageBox.question(
            self,
            "Delete old logs",
            f"Delete run folders, log files, and diagnostic bundles older than {days} days "
            f"(the retention setting)?\n\nRun history rows that old are removed too. "
            "Active runs are never touched.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            stats = self._api.purge_logs(days)
        except ApiError as e:
            toast(self, f"Couldn't delete the logs: {e}", "error")
            return
        toast(self, f"Old logs deleted. {self._purge_summary(stats)}", "success")

    def _purge_all_logs(self) -> None:
        confirm = QMessageBox.warning(
            self,
            "Delete ALL logs",
            "This permanently deletes ALL run history, run folders, log files, and "
            "diagnostic bundles — regardless of age. Only runs currently in progress "
            "are kept.\n\nThere is no undo. Delete everything?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            stats = self._api.purge_logs(everything=True)
        except ApiError as e:
            toast(self, f"Couldn't delete the logs: {e}", "error")
            return
        toast(self, f"All logs deleted. {self._purge_summary(stats)}", "success")
        self.refresh()

    # -- help menu actions ----------------------------------------------------------

    def _open_help(self) -> None:
        HelpDialog(self).exec()

    def _open_whats_new(self) -> None:
        whats_new_dialog.WhatsNewDialog(self).exec()

    def _whats_new_after_update(self) -> None:
        """The first time a new version runs, show what changed — once. Without the job list (no
        service, or it can't read its settings file) it waits for the next start: this is the
        only time the jobs whose weekdays moved are named."""
        if not self._connected or self._config_problem:
            return
        seen = whats_new_dialog.recall(whats_new_dialog.SEEN_KEY)
        try:
            jobs = self._api.list_jobs()
        except ApiError:
            return  # the next start, too: it must be able to name the jobs to check
        if not whats_new_dialog.should_show_after_update(has_jobs=self._job_count > 0):
            return
        note = whats_new_dialog.weekday_note(jobs, seen=seen)
        dialog = whats_new_dialog.WhatsNewDialog(self, note=note)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()  # window-modal, but no nested event loop at startup

    def closeEvent(self, event: QCloseEvent) -> None:
        self._whats_new_timer.stop()
        save_geometry(self, "main_window")  # reopen where the user left it
        super().closeEvent(event)

    def _open_about(self) -> None:
        AboutDialog(
            self,
            api=self._api,
            on_help=self._open_help,
            on_whats_new=self._open_whats_new,
            on_check_updates=self._manual_update_check,
        ).exec()

    # -- updates ---------------------------------------------------------------------

    def _startup_update_check(self) -> None:
        try:
            enabled = bool(
                self._api.get_config().get("ui", {}).get("check_updates_on_startup", False)
            )
        except ApiError:
            enabled = False  # config unavailable — stick to the default (off)
        if not enabled:
            return
        self._run_update_check(silent=True)

    def _manual_update_check(self) -> None:
        self._run_update_check(silent=False)

    def _run_update_check(self, *, silent: bool) -> None:
        if self._update_thread is not None:
            return  # one is still waiting for its answer
        thread = _UpdateCheckThread(silent=silent)
        thread.found.connect(self._on_update_found)
        thread.finished.connect(self._on_update_checked)
        self._update_thread = thread
        threads.start(thread)

    def _on_update_checked(self) -> None:
        thread, self._update_thread = self._update_thread, None
        # Manual check with no newer version found -> tell the user explicitly.
        if thread is not None and not thread.silent and not thread.reported:
            toast(self, f"You're on the latest version ({about.VERSION}).", "success")

    def _on_update_found(self, info: UpdateInfo) -> None:
        logger.info("Update available: v{} (current v{})", info.version, about.VERSION)
        if self._update_thread is not None:
            self._update_thread.reported = True
        UpdateDialog(info, self).exec()
