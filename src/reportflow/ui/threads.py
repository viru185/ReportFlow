"""Background threads that may outlive the window that started them.

Qt ends the whole program ("ReportFlow has stopped working") when a ``QThread`` is destroyed
while it is still running. That happened when the window owning one went away early: *Later*
while an update was downloading, or closing the app while a request was still waiting for the
network. So such a thread gets no parent; :func:`start` keeps it until it has finished, and the
UI's ``main()`` calls :func:`finish` before Qt is torn down. A closed window simply no longer
receives its signals.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QThread

_running: set[QThread] = set()  # started and not finished yet


def start(thread: QThread) -> None:
    """Start ``thread`` (made without a parent) and keep it alive until it has finished.

    It is deleted then: drop your own reference on ``finished``, don't ask it anything later.
    """
    _running.add(thread)
    thread.finished.connect(lambda: _running.discard(thread))
    thread.finished.connect(thread.deleteLater)
    thread.start()


def finish(seconds: float = 2.0) -> bool:
    """Ask the threads still running to stop and wait for them, ``seconds`` in all.

    False when one is stuck in a call that can't be interrupted (a server that doesn't answer):
    the caller must then end the process without letting Qt destroy the thread.
    """
    deadline = time.monotonic() + seconds
    threads = [t for t in _running if t.isRunning()]
    for thread in threads:
        thread.requestInterruption()
    return all(t.wait(max(0, int((deadline - time.monotonic()) * 1000))) for t in threads)
