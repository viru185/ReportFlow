"""0.17: a run's steps reach the run history — the worker's, the wait and the email."""

from __future__ import annotations

import sqlite3

from reportflow.core.ipc.contract import RunStatus, RunStep
from reportflow.core.state import RunRecord, RunStore, RunTrigger

from .test_launcher import _config, _job, _launcher


def _texts(record):
    return [(s.text, s.state) for s in record.steps]


def test_a_run_keeps_its_steps_folded_with_the_email(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "warn")
    launcher = _launcher(tmp_path, _config(_job(tmp_path), smtp_port=1))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.SUCCESS
    assert _texts(rec) == [
        ("Starting Excel", "ok"),
        ("Opening t.xlsx", "ok"),
        ("Freezing values on 2 sheets", "warning"),  # two per-sheet steps, one line
        ("Saving report.xlsx", "ok"),
        ("Emailing the report", "failed"),  # SMTP refused: the step says so
    ]
    assert "error cell" in rec.steps[2].note
    stored = launcher.run_store.get(rec.run_id)
    assert stored is not None and _texts(stored) == _texts(rec)


def test_a_failed_run_keeps_the_step_it_failed_on(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "fail")
    launcher = _launcher(tmp_path, _config(_job(tmp_path)))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert _texts(rec) == [("Starting Excel", "ok"), ("Refreshing data", "failed")]


def test_a_timed_out_run_ends_on_its_open_step(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "hang_excel")
    launcher = _launcher(tmp_path, _config(_job(tmp_path), timeout=2))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.TIMED_OUT
    assert _texts(rec) == [
        ("Starting Excel", "ok"),
        ("Freezing values on 'Problem Points'", "failed"),
    ]
    assert rec.steps[-1].ended is not None
    assert "time limit" in rec.steps[-1].note


def test_a_crashed_run_shows_how_far_it_got(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "crash")
    launcher = _launcher(tmp_path, _config(_job(tmp_path)))

    rec = launcher.run_job_by_name("daily", RunTrigger.MANUAL)

    assert rec.status is RunStatus.CRASHED
    assert rec.steps == []  # crashed before it wrote any progress: nothing invented


def test_old_databases_gain_the_steps_column(tmp_path):
    db = tmp_path / "runs.db"
    with sqlite3.connect(db) as conn:  # a 0.16 table without the column
        conn.execute(
            "CREATE TABLE runs (run_id TEXT PRIMARY KEY, job_name TEXT NOT NULL, trigger TEXT "
            "NOT NULL, status TEXT NOT NULL, is_test INTEGER NOT NULL DEFAULT 0, started_at "
            "TEXT, finished_at TEXT, exit_code INTEGER, output_xlsx TEXT, pdf_paths TEXT NOT "
            "NULL DEFAULT '[]', error_summary TEXT, worker_log_path TEXT, email_sent INTEGER "
            "NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO runs (run_id, job_name, trigger, status) "
            "VALUES ('old', 'daily', 'manual', 'success')"
        )
    store = RunStore(db)
    assert store.get("old").steps == []
    store.upsert(
        RunRecord(
            run_id="new",
            job_name="daily",
            trigger=RunTrigger.MANUAL,
            status=RunStatus.SUCCESS,
            steps=[RunStep(text="Starting Excel", started="2026-12-16T10:00:00", state="ok")],
        )
    )
    assert [s.text for s in store.get("new").steps] == ["Starting Excel"]
