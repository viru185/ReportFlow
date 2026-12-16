"""Fix PI DataLink automatically before each run (0.17, off by default) — without Excel."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from reportflow.core import excel_disabled, pi_fix, vsto_trust
from reportflow.core.ipc import SheetTask, WorkbookTask, WorkerRequest
from reportflow.worker import runner
from reportflow.worker.excel import ExcelRun

ACCOUNT = r"CORP\svc-reports"


def _trust_rows(result: str) -> list[dict]:
    return [
        {"name": "PI DataLink", "label": "PI DataLink (64-bit Excel)", "manifest": "E:/PI.vsto",
         "result": result},
        {"name": "PIAFBuilder", "label": "PIAFBuilder", "manifest": "E:/AF.vsto",
         "result": "already trusted"},
    ]  # fmt: skip


def _fix(monkeypatch, *, trust="already trusted", reenabled=(), failed=()):
    monkeypatch.setattr(vsto_trust, "trust_pi_addins", lambda: _trust_rows(trust))
    monkeypatch.setattr(
        excel_disabled, "reenable_pi_addins", lambda: (list(reenabled), list(failed))
    )
    return pi_fix.fix_pi_datalink()


def test_nothing_to_fix_says_nothing(monkeypatch):
    fix = _fix(monkeypatch)
    assert not fix.changed and fix.notes(ACCOUNT) == []


def test_an_add_in_excel_switched_off_is_switched_back_on_and_said(monkeypatch):
    fix = _fix(monkeypatch, reenabled=["PI DataLink"])
    [note] = fix.notes(ACCOUNT)
    assert fix.changed
    assert note.startswith("PI DataLink had been switched off by Excel for CORP")
    assert "switched it back on before this run" in note


def test_newly_trusted_and_failures_are_each_said(monkeypatch):
    fix = _fix(
        monkeypatch,
        trust="failed: the add-in's manifest has no signing key",
        failed=["PI DataLink: access denied"],
    )
    [note] = fix.notes(ACCOUNT)
    assert "Could not fix PI DataLink automatically" in note
    assert "PI DataLink (64-bit Excel): the add-in's manifest has no signing key" in note
    assert "PI DataLink: access denied" in note and "Settings → Service account" in note
    trusted = _fix(monkeypatch, trust="trusted")
    assert trusted.trusted == ["PI DataLink (64-bit Excel)"]
    assert "wasn't trusted for" in trusted.notes(ACCOUNT)[0]


@pytest.fixture
def excel_start(monkeypatch):
    """What happens, in order, when a run enters its Excel session (Excel itself is faked:
    starting it records "excel" and stops there)."""
    calls: list[str] = []

    def start(self):
        calls.append("excel")
        raise RuntimeError("stop here")

    monkeypatch.setattr(ExcelRun, "_create_app_with_retry", start)
    monkeypatch.setattr("reportflow.worker.diagnostics.windows_identity", lambda: ACCOUNT)
    return calls


def test_the_fix_runs_before_excel_starts(monkeypatch, excel_start):
    def fix():
        excel_start.append("fix")
        return pi_fix.PiFix(reenabled=["PI DataLink"])

    monkeypatch.setattr(pi_fix, "fix_pi_datalink", fix)
    run = ExcelRun(auto_fix_pi=True)
    with pytest.raises(RuntimeError):
        run.__enter__()
    assert excel_start == ["fix", "excel"]  # Excel reads its Disabled Items when it starts
    assert run.pi_fix_notes and "switched it back on" in run.pi_fix_notes[0]


def test_off_by_default_nothing_is_checked(monkeypatch, excel_start):
    monkeypatch.setattr(pi_fix, "fix_pi_datalink", lambda: excel_start.append("fix"))
    with pytest.raises(RuntimeError):
        ExcelRun().__enter__()
    assert excel_start == ["excel"]


def test_a_failing_fix_never_stops_the_run(monkeypatch, excel_start):
    def broken():
        raise OSError("registry unavailable")

    monkeypatch.setattr(pi_fix, "fix_pi_datalink", broken)
    run = ExcelRun(auto_fix_pi=True)
    with pytest.raises(RuntimeError):
        run.__enter__()
    assert excel_start == ["excel"]  # Excel still started
    assert run.pi_fix_notes == ["Could not fix PI DataLink automatically: registry unavailable"]


def test_what_the_fix_did_becomes_a_run_warning(tmp_path, monkeypatch):
    made: dict = {}

    class FakeRun:
        def __init__(self, **kwargs):
            made.update(kwargs)
            self.pi_fix_notes = ["PI DataLink had been switched off by Excel … back on"]
            self.failed_addins: list[str] = []
            self.excel_pid, self.excel_pid_reaped = 1, True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    out = tmp_path / "report.xlsx"
    monkeypatch.setattr(runner, "ExcelRun", FakeRun)
    monkeypatch.setattr(runner, "_build_workbook", lambda *a: (out, [], [], []))
    request = WorkerRequest(
        run_id="r",
        job_name="j",
        workbooks=[
            WorkbookTask(
                input_excel_path=tmp_path / "s.xlsx",
                output_xlsx_path=out,
                sheets=[SheetTask(name="Report", pdf=False)],
            )
        ],
        timeout_seconds=60,
        auto_fix_pi_datalink=True,
        result_path=tmp_path / "result.json",
        log_path=tmp_path / "worker.log",
    )
    outcome = runner._Attempt()
    runner._execute_once(request, 1e12, outcome, Mock())
    assert made["auto_fix_pi"] is True
    assert outcome.warnings == ["PI DataLink had been switched off by Excel … back on"]
