"""Closing a window, or the app, while a background thread of it is still running."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from contextlib import nullcontext

import pytest

from reportflow.ui import threads
from reportflow.ui.updater import UpdateInfo

INFO = UpdateInfo(version="9.9.9", notes="", installer_url="https://x/setup.exe", size=4)


@pytest.fixture
def download(qtbot, tmp_path, monkeypatch):
    """An update dialog whose download halts half-way until ``go`` is set, in a temp folder of
    its own. ``said`` collects what the user would get: an installer started, a message."""
    from reportflow.ui.windows import update_dialog as ud

    class Download:
        go = threading.Event()
        half_way = threading.Event()
        said: list[str] = []
        folder = tmp_path / "temp"
        error: Exception | None = None

    class Response:
        headers = {"Content-Length": "4"}

        def raise_for_status(self) -> None: ...

        def iter_bytes(self, chunk_size: int):
            yield b"MZ"
            Download.half_way.set()
            Download.go.wait(10)
            if Download.error is not None:
                raise Download.error
            yield b"00"

    monkeypatch.setattr(ud.httpx, "stream", lambda *a, **k: nullcontext(Response()))
    monkeypatch.setattr(ud.tempfile, "gettempdir", lambda: str(Download.folder))
    monkeypatch.setattr(ud.subprocess, "Popen", lambda args, **k: Download.said.append(args[0]))
    monkeypatch.setattr(ud.QMessageBox, "warning", lambda *a: Download.said.append(a[-1]))
    monkeypatch.setattr(ud.QApplication, "quit", lambda *a: Download.said.append("quit"))
    Download.folder.mkdir()
    Download.go.clear()
    Download.half_way.clear()
    Download.said, Download.error = [], None
    Download.dialog = ud.UpdateDialog(INFO)
    qtbot.addWidget(Download.dialog)
    yield Download
    Download.go.set()
    qtbot.waitUntil(lambda: not threads._running, timeout=5000)


def test_a_finished_download_starts_the_installer(qtbot, download):
    download.dialog._start()
    download.go.set()
    qtbot.waitUntil(lambda: bool(download.said), timeout=5000)
    installer = download.folder / "ReportFlow-Setup-9.9.9.exe"
    assert download.said == [str(installer), "quit"] and installer.read_bytes() == b"MZ00"
    assert [f.name for f in download.folder.iterdir()] == [installer.name]


@pytest.mark.parametrize("ending", ["ends well", "breaks off"])
def test_later_during_a_download_stops_it_without_a_word(qtbot, download, ending):
    """It used to end the whole app: the dialog took its running thread down with it."""
    download.dialog._start()
    thread = download.dialog._thread
    assert download.half_way.wait(5)
    download.dialog.reject()
    assert thread.parent() is None and thread in threads._running and thread.isRunning()
    if ending == "breaks off":
        download.error = OSError("connection reset")
    download.go.set()
    qtbot.waitUntil(lambda: not threads._running, timeout=5000)
    qtbot.wait(20)
    assert download.said == []  # no installer, no "Update failed"
    assert list(download.folder.iterdir()) == []  # and nothing left behind


def test_later_just_as_the_download_completes_does_not_install(qtbot, download):
    download.dialog._start()
    thread = download.dialog._thread
    download.go.set()
    assert thread.wait(5000)  # done: its signal is waiting to be delivered ...
    download.dialog.reject()  # ... but the user is faster
    qtbot.waitUntil(lambda: not threads._running, timeout=5000)
    assert download.said == []


def test_a_failed_download_can_be_tried_again(qtbot, download):
    download.error = OSError("connection reset")
    download.dialog._start()
    download.go.set()
    qtbot.waitUntil(lambda: bool(download.said), timeout=5000)
    assert download.said == ["Download failed: connection reset"]
    assert download.dialog.update_btn.isEnabled() and list(download.folder.iterdir()) == []
    download.said, download.error = [], None
    download.dialog._start()
    qtbot.waitUntil(lambda: "quit" in download.said, timeout=5000)


def test_a_virus_scanner_holding_the_finished_file_is_waited_for(qtbot, download, monkeypatch):
    from pathlib import Path

    real, busy = Path.replace, [1, 2]

    def replace(self, target):
        if busy and busy.pop():
            raise PermissionError(13, "The process cannot access the file")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    download.dialog._start()
    download.go.set()
    qtbot.waitUntil(lambda: bool(download.said), timeout=5000)
    assert download.said[-1] == "quit" and busy == []


def test_what_a_closed_app_left_behind_is_removed(qtbot, download):
    (download.folder / "ReportFlow-Setup-9.9.8-0a1b.part").write_bytes(b"MZ")
    download.dialog._start()
    download.go.set()
    qtbot.waitUntil(lambda: bool(download.said), timeout=5000)
    assert [f.name for f in download.folder.iterdir()] == ["ReportFlow-Setup-9.9.9.exe"]


def test_a_temp_folder_without_write_access_is_said_at_once(qtbot, download, monkeypatch):
    from pathlib import Path

    def refuse(self, *a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "open", refuse)
    download.dialog._start()
    qtbot.waitUntil(lambda: bool(download.said), timeout=3000)
    assert "Permission denied" in download.said[0]


def test_checking_for_updates_twice(qtbot, monkeypatch):
    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows import main_window as mw

    from .test_ui import FakeApi

    window = mw.MainWindow(FakeApi(jobs=[]))
    qtbot.addWidget(window)
    window.show()
    found: list[UpdateInfo | None] = [None, INFO]
    shown: list[str] = []
    monkeypatch.setattr(mw, "check_latest", lambda: found.pop(0))
    monkeypatch.setattr(mw.UpdateDialog, "exec", lambda self: shown.append(self.windowTitle()))
    window._manual_update_check()
    qtbot.waitUntil(lambda: window._update_thread is None, timeout=5000)
    assert any("latest version" in text for text in toasts(window)) and shown == []
    before = toasts(window)
    window._manual_update_check()
    qtbot.waitUntil(lambda: window._update_thread is None, timeout=5000)
    assert len(shown) == 1 and "9.9.9" in shown[0]
    assert toasts(window) == before  # not "you're on the latest version" as well


_CLOSED_EARLY = """
import sys, threading
from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QWidget
from reportflow.ui import __main__ as entry, threads

class Stuck(QThread):
    def run(self):
        threading.Event().wait()  # a server that never answers

class Window(QWidget):
    def __init__(self):
        super().__init__()
        threads.start(Stuck())
        QTimer.singleShot(100, self.close)

entry.MainWindow = Window
patience = threads.finish
threads.finish = lambda: patience(0.2)
sys.exit(entry.main(["reportflow"]))
"""


def test_closing_the_app_while_a_request_hangs_is_not_a_crash(tmp_path):
    env = {**os.environ, "REPORTFLOW_DATA_DIR": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"}
    began = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", _CLOSED_EARLY], env=env, capture_output=True, text=True, timeout=60
    )
    # Ended by itself, at once. A crash has a huge code (0xC0000409); 15 is SIGTERM.
    assert done.returncode in (0, 15), (hex(done.returncode & 0xFFFFFFFF), done.stderr)
    assert time.monotonic() - began < 45
    log = (tmp_path / "logs" / "ui" / "ui.log").read_text(encoding="utf-8")
    assert "still waiting for its server" in log
