"""0.17: the worker's step history — ✓ ⚠ ✗ for the run history, also in progress.json."""

from __future__ import annotations

from reportflow.core.ipc import read_progress
from reportflow.worker.progress import Progress


def test_steps_close_as_the_next_begins_and_the_run_ends(tmp_path):
    progress = Progress("r1", tmp_path / "result.json")
    progress.step("Starting Excel")
    progress.step("Opening a.xlsx", workbook="a.xlsx")
    progress.warn("a.xlsx opened read-only")
    progress.step("Refreshing data")
    progress.end(False, "boom")

    steps = progress.steps()
    assert [(s.text, s.state) for s in steps] == [
        ("Starting Excel", "ok"),
        ("Opening a.xlsx", "warning"),
        ("Refreshing data", "failed"),
    ]
    assert steps[1].note == "a.xlsx opened read-only"
    assert steps[2].note == "boom" and all(s.ended for s in steps)
    on_disk = read_progress(tmp_path / "progress.json")
    assert on_disk is not None and [s.text for s in on_disk.steps] == [s.text for s in steps]
    assert on_disk.step == "Finishing"


def test_a_repeated_step_is_not_a_new_one(tmp_path):
    progress = Progress("r1", tmp_path / "result.json")
    progress.step("Refreshing data")
    progress.step("Refreshing data")
    progress.end(True)
    assert [(s.text, s.state) for s in progress.steps()] == [("Refreshing data", "ok")]
