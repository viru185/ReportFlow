"""SQLite-backed run history. The Service is the only writer; the UI reads via the API.

Uses WAL mode and a fresh short-lived connection per operation so it is safe to use from
multiple scheduler threads and the API event loop concurrently.
"""

from __future__ import annotations

import builtins
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from reportflow.core import paths
from reportflow.core.ipc.contract import FAILURE_STATUSES, RunStatus, RunStep
from reportflow.core.state.models import RunRecord, RunTrigger

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    job_name        TEXT NOT NULL,
    trigger         TEXT NOT NULL,
    status          TEXT NOT NULL,
    is_test         INTEGER NOT NULL DEFAULT 0,
    started_at      TEXT,
    finished_at     TEXT,
    duration_seconds REAL,
    exit_code       INTEGER,
    output_xlsx     TEXT,
    output_xlsx_paths TEXT NOT NULL DEFAULT '[]',
    pdf_paths       TEXT NOT NULL DEFAULT '[]',
    attachment_paths TEXT,
    error_summary   TEXT,
    warnings        TEXT NOT NULL DEFAULT '[]',
    worker_log_path TEXT,
    email_sent      INTEGER NOT NULL DEFAULT 0,
    email_note      TEXT,
    steps           TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_name);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
-- 0.16: every report file a run wrote, for "Delete this job's reports after N days". Kept
-- apart from the run history so the log purge never loses track of a report on disk.
CREATE TABLE IF NOT EXISTS report_files (
    path       TEXT PRIMARY KEY COLLATE NOCASE,
    job_name   TEXT NOT NULL,
    run_id     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    ok         INTEGER NOT NULL DEFAULT 0,
    mtime      REAL NOT NULL,
    size       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_report_files_job ON report_files(job_name);
"""

# Columns added after the first release; applied to pre-existing databases on open.
_MIGRATIONS = [
    "ALTER TABLE runs ADD COLUMN attachment_paths TEXT",
    "ALTER TABLE runs ADD COLUMN email_note TEXT",
    "ALTER TABLE runs ADD COLUMN duration_seconds REAL",
    # warnings existed on the model since 0.6.2 but was never persisted — run history read
    # back empty lists after a service restart. Backfilled as '[]'.
    "ALTER TABLE runs ADD COLUMN warnings TEXT NOT NULL DEFAULT '[]'",
    # 0.11: several workbooks per job -> several output files per run.
    "ALTER TABLE runs ADD COLUMN output_xlsx_paths TEXT NOT NULL DEFAULT '[]'",
    # 0.17: the run's steps (✓ ⚠ ✗ in the run history), JSON.
    "ALTER TABLE runs ADD COLUMN steps TEXT NOT NULL DEFAULT '[]'",
]


def _status(value: str) -> RunStatus:
    """A stored status; one this version doesn't know (a newer build wrote it) reads as failed
    rather than breaking the history."""
    try:
        return RunStatus(value)
    except ValueError:
        return RunStatus.FAILED


def _steps(value: str | None) -> list[RunStep]:
    """Stored steps; anything unreadable (a newer build's shape) reads as none."""
    try:
        return [RunStep.model_validate(s) for s in json.loads(value or "[]")]
    except (ValueError, TypeError):
        return []


@dataclass(frozen=True)
class ReportFile:
    """One file a run wrote (output workbook, email copy, PDF), as ReportFlow left it."""

    path: str
    job_name: str
    run_id: str
    created_at: str  # ISO, seconds — the run's finish time
    ok: bool  # the run succeeded
    mtime: float  # the file's modified time and size when the run finished: a file that
    size: int  # no longer matches was changed by someone and is never deleted


class RunStore:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (paths.state_dir() / "runs.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            for migration in _MIGRATIONS:
                try:
                    conn.execute(migration)
                except sqlite3.OperationalError:
                    pass  # column already exists (fresh schema or migrated earlier)

    def upsert(self, record: RunRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (run_id, job_name, trigger, status, is_test, started_at,
                                  finished_at, duration_seconds, exit_code, output_xlsx,
                                  output_xlsx_paths, pdf_paths, attachment_paths,
                                  error_summary, warnings,
                                  worker_log_path, email_sent, email_note, steps)
                VALUES (:run_id, :job_name, :trigger, :status, :is_test, :started_at,
                        :finished_at, :duration_seconds, :exit_code, :output_xlsx,
                        :output_xlsx_paths, :pdf_paths, :attachment_paths,
                        :error_summary, :warnings,
                        :worker_log_path, :email_sent, :email_note, :steps)
                ON CONFLICT(run_id) DO UPDATE SET
                    status=excluded.status,
                    finished_at=excluded.finished_at,
                    duration_seconds=excluded.duration_seconds,
                    exit_code=excluded.exit_code,
                    output_xlsx=excluded.output_xlsx,
                    output_xlsx_paths=excluded.output_xlsx_paths,
                    pdf_paths=excluded.pdf_paths,
                    attachment_paths=excluded.attachment_paths,
                    error_summary=excluded.error_summary,
                    warnings=excluded.warnings,
                    worker_log_path=excluded.worker_log_path,
                    email_sent=excluded.email_sent,
                    email_note=excluded.email_note,
                    steps=excluded.steps
                """,
                self._to_row(record),
            )

    @staticmethod
    def _to_row(r: RunRecord) -> dict:
        return {
            "run_id": r.run_id,
            "job_name": r.job_name,
            "trigger": str(r.trigger),
            "status": str(r.status),
            "is_test": int(r.is_test),
            "started_at": r.started_at,
            "finished_at": r.finished_at,
            "duration_seconds": r.duration_seconds,
            "exit_code": r.exit_code,
            "output_xlsx": r.output_xlsx,
            "output_xlsx_paths": json.dumps(r.output_xlsx_paths),
            "pdf_paths": json.dumps(r.pdf_paths),
            "attachment_paths": (
                json.dumps(r.attachment_paths) if r.attachment_paths is not None else None
            ),
            "error_summary": r.error_summary,
            "warnings": json.dumps(r.warnings),
            "worker_log_path": r.worker_log_path,
            "email_sent": int(r.email_sent),
            "email_note": r.email_note,
            "steps": json.dumps([s.model_dump() for s in r.steps]),
        }

    @staticmethod
    def _from_row(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            job_name=row["job_name"],
            trigger=RunTrigger(row["trigger"]),
            status=_status(row["status"]),
            is_test=bool(row["is_test"]),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            duration_seconds=row["duration_seconds"],
            exit_code=row["exit_code"],
            output_xlsx=row["output_xlsx"],
            # Pre-0.11 rows only have the single output column.
            output_xlsx_paths=json.loads(row["output_xlsx_paths"] or "[]")
            or ([row["output_xlsx"]] if row["output_xlsx"] else []),
            pdf_paths=json.loads(row["pdf_paths"]),
            attachment_paths=(
                json.loads(row["attachment_paths"]) if row["attachment_paths"] is not None else None
            ),
            error_summary=row["error_summary"],
            warnings=json.loads(row["warnings"] or "[]"),
            worker_log_path=row["worker_log_path"],
            email_sent=bool(row["email_sent"]),
            email_note=row["email_note"],
            steps=_steps(row["steps"]),
        )

    def get(self, run_id: str) -> RunRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return self._from_row(row) if row else None

    def list(self, job_name: str | None = None, limit: int = 50) -> list[RunRecord]:
        query = "SELECT * FROM runs"
        args: list = []
        if job_name:
            query += " WHERE job_name=?"
            args.append(job_name)
        # rowid breaks ties: two runs started in the same second keep their order.
        query += " ORDER BY COALESCE(started_at, '') DESC, rowid DESC LIMIT ?"
        args.append(limit)
        with self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._from_row(r) for r in rows]

    def latest_for_job(self, job_name: str) -> RunRecord | None:
        runs = self.list(job_name=job_name, limit=1)
        return runs[0] if runs else None

    def delete_before(self, cutoff_iso: str, *, keep_ids: set[str] | None = None) -> int:
        """Delete history rows started before ``cutoff_iso`` (ISO string; lexicographic
        compare matches chronological for our second-precision timestamps). Rows in
        ``keep_ids`` (active runs) survive regardless, and so does a run with an unfinished
        step: its failure alert is still to be sent. Returns the number deleted."""
        keep = sorted(keep_ids or ())
        placeholders = ",".join("?" for _ in keep)
        query = (
            "DELETE FROM runs WHERE COALESCE(started_at, '') < ? "
            "AND NOT instr(COALESCE(steps, ''), '\"running\"')"
        )
        if keep:
            query += f" AND run_id NOT IN ({placeholders})"
        with self._connect() as conn:
            cur = conn.execute(query, (cutoff_iso, *keep))
        return cur.rowcount

    def delete_all(self, *, keep_ids: set[str] | None = None) -> int:
        """Delete ALL history rows except ``keep_ids`` (active runs). Returns the count."""
        keep = sorted(keep_ids or ())
        placeholders = ",".join("?" for _ in keep)
        query = "DELETE FROM runs"
        if keep:
            query += f" WHERE run_id NOT IN ({placeholders})"
        with self._connect() as conn:
            cur = conn.execute(query, keep)
        return cur.rowcount

    def rename_job(self, old_name: str, new_name: str) -> int:
        """Re-point a renamed job's history (and its report files) at its new name. Returns
        the history rows moved."""
        with self._connect() as conn:
            cur = conn.execute("UPDATE runs SET job_name=? WHERE job_name=?", (new_name, old_name))
            conn.execute(
                "UPDATE report_files SET job_name=? WHERE job_name=?", (new_name, old_name)
            )
        return cur.rowcount

    def record_report_files(self, files: builtins.list[ReportFile]) -> None:
        """Remember the files a run wrote. A path written again (same name next run) now
        belongs to the newer run."""
        if not files:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO report_files (path, job_name, run_id, created_at, ok, mtime, size)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    job_name=excluded.job_name, run_id=excluded.run_id,
                    created_at=excluded.created_at, ok=excluded.ok,
                    mtime=excluded.mtime, size=excluded.size
                """,
                [
                    (f.path, f.job_name, f.run_id, f.created_at, int(f.ok), f.mtime, f.size)
                    for f in files
                ],
            )

    def report_files(self, job_name: str) -> builtins.list[ReportFile]:
        """Every remembered report file of ``job_name``, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM report_files WHERE job_name=? ORDER BY created_at, path",
                (job_name,),
            ).fetchall()
        return [
            ReportFile(
                path=r["path"],
                job_name=r["job_name"],
                run_id=r["run_id"],
                created_at=r["created_at"],
                ok=bool(r["ok"]),
                mtime=float(r["mtime"]),
                size=int(r["size"]),
            )
            for r in rows
        ]

    def forget_report_files(self, paths: builtins.list[str]) -> None:
        """Stop tracking these paths (deleted, gone, or changed by someone)."""
        if not paths:
            return
        with self._connect() as conn:
            conn.executemany("DELETE FROM report_files WHERE path=?", [(p,) for p in paths])

    def latest_failure_for_job(self, job_name: str) -> RunRecord | None:
        """The last failed run is preserved for visibility even after later successes."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM runs
                WHERE job_name=? AND status IN (?, ?, ?, ?)
                ORDER BY COALESCE(started_at, '') DESC, rowid DESC LIMIT 1
                """,
                (job_name, *sorted(FAILURE_STATUSES)),
            ).fetchone()
        return self._from_row(row) if row else None

    def list_by_status(self, status: RunStatus) -> builtins.list[RunRecord]:
        """Every run with ``status`` (e.g. the "running" rows a restart left behind)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE status=? ORDER BY COALESCE(started_at, '')",
                (status,),
            ).fetchall()
        return [self._from_row(r) for r in rows]

    def list_with_open_step(self, text: str) -> builtins.list[RunRecord]:
        """Runs with an unfinished step that starts with ``text``, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE instr(steps, ?) AND instr(steps, '\"running\"') "
                "ORDER BY COALESCE(started_at, ''), rowid",
                (json.dumps(text)[1:-1],),  # as it is stored: anything but ASCII is escaped
            ).fetchall()
        runs = [self._from_row(r) for r in rows]
        return [
            r
            for r in runs
            if any(s.text.startswith(text) and s.state == "running" for s in r.steps)
        ]

    def scheduled_since(self, job_name: str, since: str) -> builtins.list[RunRecord]:
        """The job's scheduled runs that started at or after ``since`` (local ISO time)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE job_name=? AND trigger=? AND started_at >= ?",
                (job_name, RunTrigger.SCHEDULED, since),
            ).fetchall()
        return [self._from_row(r) for r in rows]

    def latest_success_for_job(self, job_name: str) -> RunRecord | None:
        """The most recent successful run that produced an output file (for 'open last
        report' — a later failure must not hide the last good output)."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM runs
                WHERE job_name=? AND status=? AND output_xlsx IS NOT NULL
                ORDER BY COALESCE(started_at, '') DESC LIMIT 1
                """,
                (job_name, RunStatus.SUCCESS),
            ).fetchone()
        return self._from_row(row) if row else None
