"""Placeholders — the ONE list every field uses (0.17).

A placeholder is ``{name}``, optionally with an offset and a format: ``{date-1:dd.mm.yyyy}``.
The same syntax works in the output file name, the email subject and the email body, and the
Insert placeholder popover, the Help guide and every preview are built from :data:`SPECS` — add or
change a placeholder here and it changes everywhere.

**Formats are Excel's TEXT() codes**, so they read like what users type in Excel — but users pick
them in the popover from live examples, they never have to type one. Codes are not
case-sensitive:

    yyyy 2026 · yy 26 · m 1 · mm 01 · mmm Dec · mmmm December · mmmmm D
    d 6 · dd 06 · ddd Wed · dddd Wednesday
    h 7 · hh 07 · m / mm minutes (right after an hour, or right before seconds — Excel's rule)
    s 5 · ss 05 · AM/PM, am/pm, A/P (12-hour clock) · "quoted text" or \\x stays as written

Three additions Excel doesn't have: ``w`` / ``ww`` the ISO week number (51 / 05), ``q`` the
quarter (1–4), and in ``{fy}`` the first year code is the year the financial year starts, the
second the year it ends (``yyyy-yy`` → 2026-27).

**Offsets** count in the placeholder's own unit: ``{date-1}`` yesterday, ``{month-1}`` last month,
``{week_start-1}`` last week's Monday, ``{fy-1}`` last financial year.

**Nothing written before 0.17 changes**: ``{date}``, ``{time}``, ``{datetime}``, ``{job}``,
``{run_id}`` and ``{workbook}`` give exactly what they gave in file names, and the Jinja
placeholders (``{{ today }}``, …) are untouched — each placeholder has a default format per target
that reproduces the old output. An unknown ``{name}`` is left exactly as written (so CSS braces in
an email body never change).
"""

from __future__ import annotations

import calendar
import html
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

Target = Literal["file", "text"]
FY_START_MONTH = 4  # financial year April–March (India)
_FILE_FORBIDDEN = re.compile(r'[\\/:*?"<>|]')
TOKEN = re.compile(r"\{(?P<name>[A-Za-z_]+)(?P<offset>[+-]\d{1,4})?(?::(?P<fmt>[^{}\r\n]*))?\}")
_MONTHS = list(calendar.month_name)
_DAYS = list(calendar.day_name)  # Monday first


# ---------------------------------------------------------------------------------------
# Excel-style formatting
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Code:
    kind: str  # "lit", "y", "m", "d", "h", "min", "s", "ampm", "ap", "w", "q"
    width: int = 0
    text: str = ""


def _tokenize(fmt: str) -> list[_Code]:
    codes: list[_Code] = []
    i, n = 0, len(fmt)
    while i < n:
        ch = fmt[i]
        low = ch.lower()
        if ch == '"':
            end = fmt.find('"', i + 1)
            end = n if end == -1 else end
            codes.append(_Code("lit", text=fmt[i + 1 : end]))
            i = end + 1
            continue
        if ch == "\\" and i + 1 < n:
            codes.append(_Code("lit", text=fmt[i + 1]))
            i += 2
            continue
        if fmt[i : i + 5].lower() == "am/pm":
            codes.append(_Code("ampm", text=fmt[i : i + 5]))
            i += 5
            continue
        if fmt[i : i + 3].lower() == "a/p":
            codes.append(_Code("ap", text=fmt[i : i + 3]))
            i += 3
            continue
        if low in "ymdhswq":
            j = i
            while j < n and fmt[j].lower() == low:
                j += 1
            codes.append(_Code(low, width=j - i))
            i = j
            continue
        codes.append(_Code("lit", text=ch))
        i += 1
    # Excel's rule: m/mm right after an hour, or right before seconds, means minutes.
    real = [k for k, c in enumerate(codes) if c.kind != "lit"]
    for pos, k in enumerate(real):
        if codes[k].kind != "m" or codes[k].width > 2:
            continue
        before = codes[real[pos - 1]].kind if pos > 0 else ""
        after = codes[real[pos + 1]].kind if pos + 1 < len(real) else ""
        if before == "h" or after == "s":
            codes[k] = _Code("min", width=codes[k].width)
    return codes


def format_moment(moment: datetime, fmt: str, *, fiscal: bool = False) -> str:
    """``moment`` in an Excel-style format (see the module docstring)."""
    codes = _tokenize(fmt)
    twelve = any(c.kind in ("ampm", "ap") for c in codes)
    years_seen = 0
    out: list[str] = []
    for c in codes:
        if c.kind == "lit":
            out.append(c.text)
        elif c.kind == "y":
            year = moment.year
            if fiscal:
                year += 1 if years_seen % 2 else 0  # start year, then end year
                years_seen += 1
            out.append(f"{year % 100:02d}" if c.width <= 2 else f"{year:04d}")
        elif c.kind == "m":
            month = moment.month
            out.append(
                str(month)
                if c.width == 1
                else f"{month:02d}"
                if c.width == 2
                else _MONTHS[month][:3]
                if c.width == 3
                else _MONTHS[month]
                if c.width == 4
                else _MONTHS[month][0]
            )
        elif c.kind == "d":
            day = moment.day
            out.append(
                str(day)
                if c.width == 1
                else f"{day:02d}"
                if c.width == 2
                else _DAYS[moment.weekday()][:3]
                if c.width == 3
                else _DAYS[moment.weekday()]
            )
        elif c.kind == "h":
            hour = moment.hour
            if twelve:
                hour = hour % 12 or 12
            out.append(str(hour) if c.width == 1 else f"{hour:02d}")
        elif c.kind == "min":
            out.append(str(moment.minute) if c.width == 1 else f"{moment.minute:02d}")
        elif c.kind == "s":
            out.append(str(moment.second) if c.width == 1 else f"{moment.second:02d}")
        elif c.kind == "ampm":
            word = "AM" if moment.hour < 12 else "PM"
            out.append(word.lower() if c.text[:2].islower() else word)
        elif c.kind == "ap":
            letter = "A" if moment.hour < 12 else "P"
            out.append(letter.lower() if c.text[0].islower() else letter)
        elif c.kind == "w":
            week = moment.isocalendar().week
            out.append(str(week) if c.width == 1 else f"{week:02d}")
        elif c.kind == "q":
            out.append(str((moment.month - 1) // 3 + 1))
    return "".join(out)


# ---------------------------------------------------------------------------------------
# Values a run provides
# ---------------------------------------------------------------------------------------


@dataclass
class Values:
    """What the placeholders of one run (or a preview) stand for."""

    now: datetime
    job: str = ""
    run_id: str = ""
    workbook: str | None = None  # None: not known here — the token stays for later
    sheet: str | None = None  # None: the worker fills it per PDF
    stage: str = ""
    status: str = ""
    host: str = ""
    started: datetime | None = None
    finished: datetime | None = None
    duration: str = ""
    warning_count: int = 0
    attachments: list[str] = field(default_factory=list)
    workbooks: list[str] = field(default_factory=list)
    sheets: list[str] = field(default_factory=list)

    @classmethod
    def from_context(cls, context: Mapping[str, Any]) -> Values:
        """From an email context (``launcher._email_context`` / ``render.sample_context``)."""

        def moment(key: str) -> datetime | None:
            value = context.get(key)
            if isinstance(value, datetime):
                return value
            try:
                return datetime.fromisoformat(str(value)) if value else None
            except ValueError:
                return None

        now = context.get("run_at") if isinstance(context.get("run_at"), datetime) else None
        attachments = list(context.get("attachments") or [])
        return cls(
            now=now or moment("started_at") or datetime.now(),
            job=str(context.get("job_name") or ""),
            run_id=str(context.get("run_id") or ""),
            workbook=None,
            stage=str(context.get("stage") or ""),
            status=str(context.get("status") or ""),
            host=str(context.get("hostname") or ""),
            started=moment("started_at"),
            finished=moment("finished_at"),
            duration=str(context.get("duration_seconds") or ""),
            warning_count=int(context.get("warning_count") or 0),
            attachments=[str(a) for a in attachments],
            workbooks=[str(w) for w in context.get("workbooks") or []],
            sheets=[str(s) for s in context.get("sheet_names") or []],
        )


def _add_months(day: date, months: int) -> date:
    total = day.year * 12 + day.month - 1 + months
    year, month = divmod(total, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _at(day: date, like: datetime) -> datetime:
    return datetime.combine(day, like.time())


def _month_start(v: Values, n: int) -> datetime:
    return _at(_add_months(v.now.date().replace(day=1), n), v.now)


def _month_end(v: Values, n: int) -> datetime:
    start = _add_months(v.now.date().replace(day=1), n)
    return _at(start.replace(day=calendar.monthrange(start.year, start.month)[1]), v.now)


def _week_monday(v: Values, n: int) -> date:
    day = v.now.date() + timedelta(weeks=n)
    return day - timedelta(days=day.weekday())


def _quarter_start(v: Values, n: int) -> datetime:
    first = v.now.date().replace(day=1)
    first = first.replace(month=(first.month - 1) // 3 * 3 + 1)
    return _at(_add_months(first, 3 * n), v.now)


def _fy_start(v: Values, n: int) -> datetime:
    today = v.now.date()
    year = today.year if today.month >= FY_START_MONTH else today.year - 1
    return _at(date(year + n, FY_START_MONTH, 1), v.now)


# ---------------------------------------------------------------------------------------
# The placeholders
# ---------------------------------------------------------------------------------------

Kind = Literal["moment", "text"]


@dataclass(frozen=True)
class Spec:
    name: str
    group: str  # "Dates", "Run", "Files"
    label: str
    description: str
    kind: Kind
    value: Callable[[Values, int], Any]  # (values, offset) → datetime | str | int | list | None
    unit: str | None = None  # offsets count in this ("day", "week", …); None: no offset
    file_format: str | None = None  # default format in file names; None: not for file names
    text_format: str = ""  # default format in subject/body (moments only)
    presets: tuple[str, ...] = ()  # formats the popover offers (moments only)
    fiscal: bool = False
    level: str = ""  # what a "build your own" format is made of: "day", "month", "time"
    only: Target | None = None  # usable in this target only

    @property
    def offsets(self) -> bool:
        return self.unit is not None

    def targets(self) -> tuple[Target, ...]:
        if self.only is not None:
            return (self.only,)
        return ("file", "text") if self.file_format is not None else ("text",)


_DAY_PRESETS = (
    "dd.mm.yyyy",
    "dd-mm-yyyy",
    "dd/mm/yyyy",
    "yyyy.mm.dd",
    "yyyy-mm-dd",
    "yyyymmdd",
    "ddmmyyyy",
    "dd-mmm-yyyy",
    "d mmm yyyy",
    "d mmmm yyyy",
    "dddd, d mmmm yyyy",
    "ddd dd-mmm-yy",
    "mmm d, yyyy",
    "mm/dd/yyyy",
    "dd.mm.yy",
    "dd-mmm-yy",
)
_MONTH_PRESETS = (
    "mmmm yyyy",
    "mmm yyyy",
    "mmm-yy",
    "mmm-yyyy",
    "mm.yyyy",
    "mm-yyyy",
    "yyyy-mm",
    "yyyymm",
    "mmmm",
    "mmm",
)
_TIME_PRESETS = ("hh:mm", "hh.mm", "hh-mm", "hhmm", "hh:mm:ss", "hhmmss", "h:mm AM/PM", "h AM/PM")
_DATETIME_PRESETS = (
    "dd-mmm-yyyy hh:mm",
    "dd.mm.yyyy hh:mm",
    "dd.mm.yyyy hh.mm",
    "yyyy-mm-dd hh-mm",
    "yyyymmdd_hhmmss",
    "yyyymmdd_hhmm",
    "d mmm yyyy, h:mm AM/PM",
)


SPECS: list[Spec] = [
    # -- dates --
    Spec("date", "Dates", "Run date", "the day the report runs", "moment",
         lambda v, n: v.now + timedelta(days=n), "day", "yyyymmdd", "dd-mmm-yyyy",
         _DAY_PRESETS, level="day"),
    Spec("yesterday", "Dates", "Yesterday", "the day before the run — for yesterday's data",
         "moment", lambda v, n: v.now + timedelta(days=n - 1), "day", "yyyymmdd",
         "dd-mmm-yyyy", _DAY_PRESETS, level="day"),
    Spec("time", "Dates", "Run time", "the time the report runs", "moment",
         lambda v, n: v.now, None, "hhmmss", "hh:mm", _TIME_PRESETS, level="time"),
    Spec("datetime", "Dates", "Run date and time", "the day and time the report runs",
         "moment", lambda v, n: v.now + timedelta(days=n), "day", "yyyymmdd_hhmmss",
         "dd-mmm-yyyy hh:mm", _DATETIME_PRESETS),
    Spec("weekday", "Dates", "Weekday", "the run's day of the week", "moment",
         lambda v, n: v.now + timedelta(days=n), "day", "ddd", "dddd", ("dddd", "ddd")),
    Spec("week", "Dates", "Week number", "the ISO week number of the run", "moment",
         lambda v, n: _at(_week_monday(v, n) + timedelta(days=3), v.now), "week", "ww", "w",
         ("w", "ww", '"W"ww', '"Week "w', 'yyyy-"W"ww')),
    Spec("week_start", "Dates", "Week start", "Monday of the run's week", "moment",
         lambda v, n: _at(_week_monday(v, n), v.now), "week", "yyyymmdd", "dd-mmm-yyyy",
         _DAY_PRESETS, level="day"),
    Spec("week_end", "Dates", "Week end", "Sunday of the run's week", "moment",
         lambda v, n: _at(_week_monday(v, n) + timedelta(days=6), v.now), "week",
         "yyyymmdd", "dd-mmm-yyyy", _DAY_PRESETS, level="day"),
    Spec("month", "Dates", "Month", "the run's month — {month-1} for last month", "moment",
         _month_start, "month", "yyyymm", "mmmm yyyy", _MONTH_PRESETS, level="month"),
    Spec("month_start", "Dates", "Month start", "the first day of the run's month", "moment",
         _month_start, "month", "yyyymmdd", "dd-mmm-yyyy", _DAY_PRESETS, level="day"),
    Spec("month_end", "Dates", "Month end", "the last day of the run's month", "moment",
         _month_end, "month", "yyyymmdd", "dd-mmm-yyyy", _DAY_PRESETS, level="day"),
    Spec("quarter", "Dates", "Quarter", "the run's quarter (January–March is Q1)", "moment",
         _quarter_start, "quarter", '"Q"q', '"Q"q', ('"Q"q', "q", '"Q"q yyyy', 'yyyy-"Q"q')),
    Spec("year", "Dates", "Year", "the run's year", "moment",
         lambda v, n: _at(date(v.now.year + n, 1, 1), v.now), "year", "yyyy", "yyyy",
         ("yyyy", "yy")),
    Spec("fy", "Dates", "Financial year", "April–March financial year of the run", "moment",
         _fy_start, "year", "yyyy-yy", "yyyy-yy",
         ("yyyy-yy", '"FY "yyyy-yy', '"FY"yy-yy', "yyyy-yyyy", "yy-yy"), fiscal=True),
    # -- the run --
    Spec("job", "Run", "Job name", "the job's name", "text", lambda v, n: v.job,
         file_format=""),
    Spec("stage", "Run", "Stage", "Testing or Production", "text", lambda v, n: v.stage,
         file_format=""),
    Spec("run_id", "Run", "Run ID", "the run's id — a new file name for every run", "text",
         lambda v, n: v.run_id, file_format=""),
    Spec("status", "Run", "Status", "the run's outcome", "text", lambda v, n: v.status),
    Spec("started", "Run", "Started", "when the run started", "moment",
         lambda v, n: v.started, None, None, "dd-mmm-yyyy hh:mm", _DATETIME_PRESETS),
    Spec("finished", "Run", "Finished", "when the run finished", "moment",
         lambda v, n: v.finished, None, None, "dd-mmm-yyyy hh:mm", _DATETIME_PRESETS),
    Spec("duration", "Run", "Duration", "how long the run took", "text",
         lambda v, n: v.duration),
    Spec("host", "Run", "Computer", "the computer that built the report", "text",
         lambda v, n: v.host, file_format=""),
    Spec("warning_count", "Run", "Warning count", "how many warnings the run has", "text",
         lambda v, n: str(v.warning_count)),
    # -- files --
    Spec("workbook", "Files", "Workbook", "the input workbook's file name", "text",
         lambda v, n: v.workbook, file_format=""),
    Spec("sheet", "Files", "Sheet", "the sheet's name (PDF file names)", "text",
         lambda v, n: v.sheet, file_format="", only="file"),
    Spec("attachments", "Files", "Attachments", "the attached file names", "text",
         lambda v, n: ", ".join(v.attachments)),
    Spec("attachment_count", "Files", "Attachment count", "how many files are attached",
         "text", lambda v, n: str(len(v.attachments))),
    Spec("workbooks", "Files", "Workbooks", "the input workbooks", "text",
         lambda v, n: ", ".join(v.workbooks)),
    Spec("sheets", "Files", "Sheets", "the included sheets", "text",
         lambda v, n: ", ".join(v.sheets)),
    Spec("sheet_count", "Files", "Sheet count", "how many sheets are included", "text",
         lambda v, n: str(len(v.sheets))),
]  # fmt: skip
BY_NAME = {s.name: s for s in SPECS}


def specs_for(target: Target) -> list[Spec]:
    return [s for s in SPECS if target in s.targets()]


def token(name: str, offset: int = 0, fmt: str | None = None) -> str:
    """The text to insert: ``{date}``, ``{date-1}``, ``{date-1:dd.mm.yyyy}``."""
    shift = f"{offset:+d}" if offset else ""
    return "{" + name + shift + (f":{fmt}" if fmt else "") + "}"


def render_one(
    spec: Spec, values: Values, target: Target, offset: int = 0, fmt: str | None = None
) -> str | None:
    """One placeholder's text, or None when its value isn't known here (the token stays)."""
    raw = spec.value(values, offset)
    if raw is None:
        return None
    if spec.kind == "moment":
        default = spec.file_format if target == "file" else spec.text_format
        text = format_moment(raw, fmt if fmt else (default or ""), fiscal=spec.fiscal)
    else:
        text = str(raw)
    if target == "file":
        text = sanitize_file(text)
    return text


def sanitize_file(text: str) -> str:
    """``text`` with the characters Windows forbids in file names (\\ / : * ? " < > |) as -."""
    return _FILE_FORBIDDEN.sub("-", text)


def expand(
    text: str,
    values: Values,
    target: Target,
    *,
    escape: Callable[[str], str] | None = None,
) -> str:
    """Replace every known placeholder in ``text``. Unknown names, an offset on a placeholder
    that has none, a file-name-only miss and not-yet-known values are left as written."""

    def replace(match: re.Match[str]) -> str:
        spec = BY_NAME.get(match.group("name").lower())
        if spec is None or target not in spec.targets():
            return match.group(0)
        offset = int(match.group("offset") or 0)
        if offset and not spec.offsets:
            return match.group(0)
        rendered = render_one(spec, values, target, offset, match.group("fmt"))
        if rendered is None:
            return match.group(0)
        return escape(rendered) if escape else rendered

    return TOKEN.sub(replace, text)


def expand_html(text: str, values: Values) -> str:
    """For an email body: values are HTML-escaped."""
    return expand(text, values, "text", escape=lambda s: html.escape(s, quote=False))


_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)


def unknown(text: str, target: Target) -> list[str]:
    """Placeholder-looking tokens that won't be replaced — for a field's warning (Jinja
    ``{{ … }}`` in an email is left to Jinja's own check)."""
    bad: list[str] = []
    if target == "text":
        text = _JINJA.sub("", text)
    for match in TOKEN.finditer(text):
        spec = BY_NAME.get(match.group("name").lower())
        if spec is None or target not in spec.targets():
            bad.append(match.group(0))
        elif match.group("offset") and int(match.group("offset")) and not spec.offsets:
            bad.append(match.group(0))
    return list(dict.fromkeys(bad))


def unknown_message(text: str, target: Target) -> str:
    """A plain sentence about :func:`unknown` tokens, or "" when there are none."""
    bad = unknown(text, target)
    if not bad:
        return ""
    listed = ", ".join(bad)
    verb = "isn't a placeholder" if len(bad) == 1 else "aren't placeholders"
    return (
        f"{listed} {verb} here, so it stays as written. "
        "Insert placeholder lists the ones that work."
    )


def token_at(text: str, position: int) -> re.Match[str] | None:
    """The known placeholder the cursor at ``position`` is in (for "Change format")."""
    for match in TOKEN.finditer(text):
        if match.start() <= position <= match.end() and match.group("name").lower() in BY_NAME:
            return match
    return None


def sample_values(now: datetime | None = None, **over: Any) -> Values:
    """Values for previews and examples."""
    base = Values(
        now=now or datetime.now(),
        job="Daily report",
        run_id="a1b2c3d4",
        workbook="Sales",
        sheet="Summary",
        stage="Testing",
        status="success",
        host="REPORTFLOW-HOST",
        duration="1m 12s",
        attachments=["Daily report_20261216_074500.xlsx", "Daily report_Summary.pdf"],
        workbooks=["Sales.xlsx"],
        sheets=["Summary", "Detail"],
    )
    base.started = base.now
    base.finished = base.now + timedelta(seconds=72)
    for key, value in over.items():
        setattr(base, key, value)
    return base


def example(text: str, target: Target, now: datetime | None = None, **over: Any) -> str:
    """What ``text`` becomes for a sample run (picker, Help, previews)."""
    return expand(text, sample_values(now, **over), target)
