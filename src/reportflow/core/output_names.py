"""Output filename tokens — shared by the launcher (real runs) and the job editor's preview.

A job's output name is a stem pattern such as ``{job}_{datetime}``. The default carries the
time of day: with a date-only stem a job run twice on the same day overwrote the first
report. ``{sheet}`` is not expanded here — the worker resolves it per PDF.
"""

from __future__ import annotations

import re
from datetime import datetime

from reportflow.core import placeholders as ph

DEFAULT_OUTPUT_STEM = "{job}_{datetime}"

# (label, token, what it is for) — a view of the placeholder registry (core/placeholders.py)
# for file names; {sheet} is added to PDF names automatically, so it isn't offered here.
OUTPUT_NAME_TOKENS: list[tuple[str, str, str]] = [
    (s.label, ph.token(s.name), s.description) for s in ph.specs_for("file") if s.name != "sheet"
]


def expand_output_name(
    pattern: str, *, job_name: str, run_id: str, now: datetime, workbook: str = ""
) -> str:
    """Expand the placeholders of an output name (``{sheet}`` is left for the worker)."""
    values = ph.Values(now=now, job=job_name, run_id=run_id, workbook=workbook)
    return ph.expand(pattern, values, "file")


def safe_sheet_name(name: str) -> str:
    """A sheet's name inside its PDF's file name — the same as the worker makes it
    (``worker/excel.py``), for the service, which must not import the Excel code."""
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "sheet"


def overwrites_same_day(pattern: str) -> bool:
    """True when two runs on one day would get the same name (and the second overwrites):
    the pattern is tried for two runs, morning and evening of one day."""
    names = {
        expand_output_name(pattern, job_name="job", run_id=run_id, now=now, workbook="wb")
        for run_id, now in (
            ("run-a", datetime(2026, 1, 15, 9, 30, 15)),
            ("run-b", datetime(2026, 1, 15, 17, 45, 40)),
        )
    }
    return len(names) == 1
