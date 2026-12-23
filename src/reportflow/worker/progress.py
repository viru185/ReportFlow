"""The worker's ``progress.json`` writer (0.16): what the run is doing right now, and which
Excel processes it started. Best effort — it never fails a run.

0.17: it also keeps every step (when it began and ended, and whether it went well), for the
run history's ✓ ⚠ ✗ list — in ``progress.json`` too, so a run that is stopped or crashes
still shows how far it got."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from reportflow.core.ipc import (
    ProcessRef,
    RunStep,
    WorkerProgress,
    progress_path,
    write_progress,
)
from reportflow.core.procs import process_ref


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Progress:
    def __init__(self, run_id: str, result_path: Path) -> None:
        self.path = progress_path(result_path)
        self.data = WorkerProgress(
            run_id=run_id, step="Starting", since=_now(), worker=process_ref()
        )
        self._write()

    def step(self, text: str, *, workbook: str | None = None) -> None:
        """A new step (``workbook``: the file being built, kept until the next one)."""
        if text == self.data.step and (workbook is None or workbook == self.data.workbook):
            return
        now = _now()
        self._close(now)
        self.data.steps.append(RunStep(text=text, started=now))
        self.data.step = text
        self.data.since = now
        if workbook is not None:
            self.data.workbook = workbook
        self._write()

    def warn(self, note: str) -> None:
        """The current step went through, but with something to check (its ⚠)."""
        current = self._current()
        if current is None:
            return
        current.state = "warning"
        current.note = f"{current.note}; {note}" if current.note else note
        self._write()

    def end(self, ok: bool, note: str = "") -> None:
        """The run is over: its last step ends as done (``ok``) or as where it failed."""
        current = self._current()
        now = _now()
        if current is not None:
            current.ended = now
            if not ok:
                current.state = "failed"
                current.note = note or current.note
            elif current.state == "running":
                current.state = "ok"
        self.data.step = "Finishing"
        self.data.since = now
        self._write()

    def steps(self) -> list[RunStep]:
        return [s.model_copy() for s in self.data.steps]

    def _current(self) -> RunStep | None:
        steps = self.data.steps
        return steps[-1] if steps and steps[-1].ended is None else None

    def _close(self, now: str) -> None:
        current = self._current()
        if current is not None:
            current.ended = now
            if current.state == "running":
                current.state = "ok"

    def add_excel(self, pid: int | None) -> None:
        """Record an Excel this run started — the service closes it on Stop or a timeout."""
        ref = process_ref(pid) if pid else None
        if ref is not None and all(r.pid != ref.pid for r in self.data.excels):
            self.data.excels.append(ref)
            self._write()

    def excels(self) -> list[ProcessRef]:
        return list(self.data.excels)

    def set_excels(self, known: list[ProcessRef], pids: list[int]) -> None:
        """``known`` plus these: which Excels are this run's while one is still starting."""
        found = [ref for pid in pids if (ref := process_ref(pid)) is not None]
        excels = [*known, *(ref for ref in found if all(r.pid != ref.pid for r in known))]
        if excels != self.data.excels:
            self.data.excels = excels
            self._write()

    def _write(self) -> None:
        write_progress(self.data, self.path)
