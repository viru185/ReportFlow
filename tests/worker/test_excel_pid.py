"""The Excel PID a run records is never a made-up number (Mahan server, Dec 2026).

When Excel's DCOM identity is "The interactive user", Excel opens in another user's session and
xlwings' ``app.pid`` is garbage — on the Mahan server 1943143984, -1491794384, … (all 0x…0630).
A negative one made 0.16 fail the run ("pid must be a positive integer")."""

from __future__ import annotations

import os
from types import SimpleNamespace

from reportflow.core.procs import process_ref
from reportflow.worker import excel
from reportflow.worker.excel import ExcelRun


def test_a_negative_or_huge_pid_is_no_process():
    assert process_ref(-1491794384) is None
    assert process_ref(2**40) is None
    assert process_ref(os.getpid()) is not None


def _run(reported_pid):
    run = ExcelRun()
    run.app = SimpleNamespace(pid=reported_pid)
    return run


def test_a_real_excel_pid_is_kept(monkeypatch):
    monkeypatch.setattr(excel, "_is_excel", lambda pid: pid == 4321)
    monkeypatch.setattr(excel, "_excel_pids", lambda: {4321: 10.0})
    assert _run(4321)._resolve_excel_pid(before={}) == 4321


def test_garbage_falls_back_to_the_excel_that_started_with_the_run(monkeypatch):
    monkeypatch.setattr(excel, "_is_excel", lambda pid: False)
    # 111 was already running (someone's own Excel); 222 and 333 started during this run's
    # start (a retry): the newest is this run's.
    monkeypatch.setattr(excel, "_excel_pids", lambda: {111: 1.0, 222: 50.0, 333: 60.0})
    assert _run(-1491794384)._resolve_excel_pid(before={111: 1.0}) == 333


def test_with_no_way_to_tell_the_run_carries_on_without_a_pid(monkeypatch):
    monkeypatch.setattr(excel, "_is_excel", lambda pid: False)
    monkeypatch.setattr(excel, "_excel_pids", lambda: {111: 1.0})
    assert _run(1943143984)._resolve_excel_pid(before={111: 1.0}) is None


def test_is_excel_rejects_nonsense():
    assert not excel._is_excel(None)
    assert not excel._is_excel(0)
    assert not excel._is_excel(-247396816)
    assert not excel._is_excel(os.getpid())  # this is python, not Excel
