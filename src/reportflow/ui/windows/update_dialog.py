"""Update-available dialog: shows release notes; downloads with progress and launches
the installer silently on the user's explicit click (the upgrade itself is automatic).
"""

from __future__ import annotations

import contextlib
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import IO

import httpx
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from reportflow import __about__ as about
from reportflow.ui import threads
from reportflow.ui.kit import Button
from reportflow.ui.updater import UpdateInfo
from reportflow.ui.widgets import space_layout


class _DownloadThread(QThread):
    """Downloads ``url`` to ``dest``; ``requestInterruption()`` stops it without a word.

    It writes to a file of its own that gets the real name only when it is complete, so a
    stopped or broken download never leaves something that looks like an installer. What one
    leaves when the app is closed in the middle of it, the next one removes.
    """

    PATIENCE = 10.0  # seconds a finished file may be held by a virus scanner

    progress = Signal(int, int)  # received, total
    done = Signal(str)  # file path
    failed = Signal(str)

    def __init__(self, url: str, dest: Path) -> None:
        super().__init__()  # no parent: the dialog may be closed first (see ui/threads.py)
        self._url = url
        self._dest = dest

    def run(self) -> None:
        # Not mkstemp: in a folder it may not write to, it goes on trying for days.
        part = self._dest.with_name(f"{self._dest.stem}-{uuid.uuid4().hex}.part")
        try:
            for old in self._dest.parent.glob("ReportFlow-Setup-*.part"):
                with contextlib.suppress(OSError):  # in use: another download is still ending
                    old.unlink()
            with part.open("xb") as fh:
                self._fetch(fh)
            if not self.isInterruptionRequested():
                self._patiently(lambda: part.replace(self._dest))
                self.done.emit(str(self._dest))
        except Exception as e:  # noqa: BLE001 — surfaced in the dialog
            if not self.isInterruptionRequested():
                self.failed.emit(str(e))
        finally:
            with contextlib.suppress(OSError):
                self._patiently(lambda: part.unlink(missing_ok=True))

    def _patiently(self, act: Callable[[], object]) -> None:
        """A virus scanner opens a file that was just written: wait until it lets go."""
        deadline = time.monotonic() + self.PATIENCE
        while True:
            try:
                act()
                return
            except PermissionError:
                if time.monotonic() > deadline or self.isInterruptionRequested():
                    raise
                time.sleep(0.2)

    def _fetch(self, fh: IO[bytes]) -> None:
        with httpx.stream("GET", self._url, follow_redirects=True, timeout=60) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length", 0))
            received = 0
            for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                if self.isInterruptionRequested():
                    return
                fh.write(chunk)
                received += len(chunk)
                self.progress.emit(received, total)


class UpdateDialog(QDialog):
    def __init__(self, info: UpdateInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._info = info
        self._thread: _DownloadThread | None = None  # while a download is wanted
        self.setWindowTitle(f"Update available — v{about.VERSION} → v{info.version}")
        self.resize(520, 420)

        layout = QVBoxLayout(self)
        headline = QLabel(
            f"<b>{about.NAME} update: v{about.VERSION} &nbsp;→&nbsp; v{info.version}</b><br>"
            f"You are currently on version {about.VERSION}."
        )
        headline.setWordWrap(True)
        layout.addWidget(headline)

        notes = QTextBrowser()
        notes.setMarkdown(info.notes or "_No release notes._")
        layout.addWidget(notes, 1)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setProperty("muted", True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.update_btn = Button("Update now", variant="primary")
        self.update_btn.setToolTip(
            "Download the installer and upgrade automatically. The app closes and reopens "
            "when the update finishes; your jobs, settings, and logs are preserved."
        )
        self.update_btn.clicked.connect(self._start)
        later = Button("Later")
        later.clicked.connect(self.reject)
        buttons.addStretch()
        buttons.addWidget(later)
        buttons.addWidget(self.update_btn)
        layout.addLayout(buttons)
        space_layout(layout)

        if info.installer_url is None:
            self.update_btn.setEnabled(False)
            self.status.setText("The release has no installer asset yet — try again shortly.")

    def _start(self) -> None:
        assert self._info.installer_url is not None
        self.update_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.status.setText("Downloading update…")

        self.status.setText(
            f"Updating from v{about.VERSION} to v{self._info.version} — downloading…"
        )
        dest = Path(tempfile.gettempdir()) / f"ReportFlow-Setup-{self._info.version}.exe"
        thread = _DownloadThread(self._info.installer_url, dest)
        thread.progress.connect(self._on_progress)
        thread.done.connect(self._on_done)
        thread.failed.connect(self._on_failed)
        self._thread = thread
        threads.start(thread)

    def _on_progress(self, received: int, total: int) -> None:
        if self._thread is None:
            return  # Later was clicked meanwhile (the same in the two below)
        if total > 0:
            self.progress.setMaximum(total)
            self.progress.setValue(received)
            self.status.setText(f"Downloading update… {received / 1e6:.1f} / {total / 1e6:.1f} MB")
        else:
            self.progress.setMaximum(0)  # busy indicator

    def _on_done(self, path: str) -> None:
        if self._thread is None:
            return
        self._thread = None
        self.status.setText("Download complete — updating and reopening ReportFlow…")
        # /SILENT: automatic upgrade with a progress window only (no wizard). The
        # installer stops the service, replaces files, preserves ProgramData, restarts.
        try:
            subprocess.Popen([path, "/SILENT"], close_fds=True)  # noqa: S603
        except OSError as e:
            QMessageBox.warning(self, "Update", f"Could not start the installer: {e}")
            self.update_btn.setEnabled(True)
            return
        os_quit = QApplication.instance()
        if os_quit is not None:
            os_quit.quit()  # release our files so the installer can replace them

    def _on_failed(self, error: str) -> None:
        if self._thread is None:
            return
        self._thread = None
        QMessageBox.warning(self, "Update failed", f"Download failed: {error}")
        self.progress.setVisible(False)
        self.update_btn.setEnabled(True)
        self.status.setText("")

    def reject(self) -> None:  # Later, Esc or X: a running download stops by itself
        if self._thread is not None:
            self._thread.requestInterruption()
            self._thread = None
        super().reject()
