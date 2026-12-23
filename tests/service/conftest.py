"""Fixtures for the tests that run a real launcher."""

from __future__ import annotations

import pytest

from reportflow.service.launcher import Launcher


@pytest.fixture(autouse=True)
def every_launcher_is_shut_down(monkeypatch):
    """As the service does it. A launcher keeps trying to send an alert while the mail server
    can't be reached, and in most tests there is none: its thread would go on into later tests
    and call what those have put in place of the real thing."""
    launchers: list[Launcher] = []
    init = Launcher.__init__

    def remembered(self, *args, **kwargs):
        init(self, *args, **kwargs)
        launchers.append(self)

    monkeypatch.setattr(Launcher, "__init__", remembered)
    yield
    for launcher in launchers:
        launcher.shutdown()
        if launcher.recovery_alerts is not None:
            launcher.recovery_alerts.join(10)
