"""The placeholder registry (0.17): Excel-style formats, offsets, and nothing old changing."""

from __future__ import annotations

from datetime import datetime

import pytest

from reportflow.core import placeholders as ph
from reportflow.core.placeholders import Values, expand, format_moment

AT = datetime(2026, 12, 16, 7, 45, 9)  # a Wednesday, ISO week 51, Q4, FY 2026-27


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("dd.mm.yyyy", "16.12.2026"),
        ("yyyy.mm.dd", "2026.12.16"),  # the user's request
        ("DD.MM.YYYY", "16.12.2026"),  # not case-sensitive
        ("d-m-yy", "16-12-26"),
        ("dd-mmm-yyyy", "16-Dec-2026"),
        ("dddd, d mmmm yyyy", "Wednesday, 16 December 2026"),
        ("ddd", "Wed"),
        ("mmmmm", "D"),
        ("hh:mm", "07:45"),  # mm after hh = minutes
        ("hh.mm.ss", "07.45.09"),
        ("mm:ss", "45:09"),  # mm before ss = minutes
        ("yyyymmdd_hhmmss", "20261216_074509"),
        ("h:mm AM/PM", "7:45 AM"),
        ("h am/pm", "7 am"),
        ("h A/P", "7 A"),
        ('"Report "dd.mm', "Report 16.12"),
        ("\\d dd", "d 16"),  # escaped literal
        ("ww", "51"),
        ('"Q"q', "Q4"),
    ],
)
def test_excel_style_codes(fmt, expected):
    assert format_moment(AT, fmt) == expected


def test_afternoon_on_a_twelve_hour_clock():
    assert format_moment(datetime(2026, 12, 16, 15, 5), "h:mm AM/PM") == "3:05 PM"
    assert format_moment(datetime(2026, 12, 16, 0, 5), "h:mm AM/PM") == "12:05 AM"


def _v(now=AT, **kw):
    return Values(now=now, job="Daily report", run_id="a1b2c3d4", workbook="Sales", **kw)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{date-1:dd.mm.yyyy}", "15.12.2026"),
        ("{yesterday:dd.mm.yyyy}", "15.12.2026"),
        ("{yesterday-1:dd.mm.yyyy}", "14.12.2026"),
        ("{month-1:mmmm yyyy}", "November 2026"),
        ("{month+1:mmm-yy}", "Jan-27"),  # across the year end
        ("{month_start:dd.mm.yyyy} – {month_end:dd.mm.yyyy}", "01.12.2026 – 31.12.2026"),
        ("{month_end-10:dd.mm.yyyy}", "28.02.2026"),  # February 2026
        ("{week_start:dd.mm} – {week_end:dd.mm}", "14.12 – 20.12"),
        ("{week_start-1:dd.mm.yyyy}", "07.12.2026"),
        ("{week}", "51"),
        ('{week:"W"ww}', "W51"),
        ("{quarter}", "Q4"),
        ('{quarter-1:"Q"q yyyy}', "Q3 2026"),
        ('{quarter+1:"Q"q yyyy}', "Q1 2027"),
        ("{year-1}", "2025"),
        ("{fy}", "2026-27"),
        ('{fy-1:"FY "yyyy-yy}', "FY 2025-26"),
        ("{fy:yyyy-yyyy}", "2026-2027"),
        ("{weekday}", "Wednesday"),
    ],
)
def test_offsets_and_formats_in_text(text, expected):
    assert expand(text, _v(), "text") == expected


def test_leap_day_and_financial_year_edges():
    leap = datetime(2028, 2, 29, 9, 0)
    assert expand("{month_end:dd.mm.yyyy}", _v(leap), "text") == "29.02.2028"
    assert expand("{month+12:dd.mm.yyyy}", _v(leap), "text") == "01.02.2029"
    # 31 March is still last financial year; 1 April starts a new one.
    assert expand("{fy}", _v(datetime(2027, 3, 31)), "text") == "2026-27"
    assert expand("{fy}", _v(datetime(2027, 4, 1)), "text") == "2027-28"
    # ISO week 1 of 2027 starts on Monday 4 January.
    assert expand('{week:yyyy-"W"ww}', _v(datetime(2027, 1, 4)), "text") == "2027-W01"


def test_nothing_written_before_017_changes_in_file_names():
    """Golden: the 0.16 file-name tokens give exactly what they gave."""
    old = "{job}_{date}_{time}_{datetime}_{run_id}_{workbook}"
    expected = f"Daily report_{AT:%Y%m%d}_{AT:%H%M%S}_{AT:%Y%m%d_%H%M%S}_a1b2c3d4_Sales"
    assert expand(old, _v(), "file") == expected


def test_email_defaults_match_the_jinja_placeholders():
    from reportflow.core.email.render import date_context

    jinja = date_context(AT)
    assert expand("{date}", _v(), "text") == jinja["today"]
    assert expand("{yesterday}", _v(), "text") == jinja["yesterday"]
    assert expand("{datetime}", _v(), "text") == jinja["now"]
    assert expand("{weekday}", _v(), "text") == jinja["weekday"]
    assert expand("{month}", _v(), "text") == jinja["month"]
    assert expand("{month-1}", _v(), "text") == jinja["previous_month"]
    assert expand("{week}", _v(), "text") == jinja["week_number"]


def test_file_names_never_get_forbidden_characters():
    assert expand("{date:dd/mm/yyyy} {time:hh:mm}", _v(), "file") == "16-12-2026 07-45"
    assert expand("{date:dd/mm/yyyy}", _v(), "text") == "16/12/2026"


def test_what_is_not_a_known_placeholder_is_left_alone():
    css = "p {margin:0} .x {color:red} {Unknown} {time-1} {status}"
    # status is email-only; time has no offset; CSS and unknown names untouched.
    assert expand(css, _v(), "file") == css
    assert ph.unknown(css, "file") == [
        "{margin:0}",
        "{color:red}",
        "{Unknown}",
        "{time-1}",
        "{status}",
    ]


def test_a_value_not_known_yet_stays_for_later():
    """The launcher names files before the worker knows the sheet: {sheet} is kept."""
    assert expand("{job}_{sheet}", _v(), "file") == "Daily report_{sheet}"


def test_email_body_values_are_html_escaped():
    values = _v()
    values.job = "R&D <ops>"
    assert ph.expand_html("<b>{job}</b>", values) == "<b>R&amp;D &lt;ops&gt;</b>"


def test_token_and_token_at():
    assert ph.token("date") == "{date}"
    assert ph.token("date", -1, "dd.mm.yyyy") == "{date-1:dd.mm.yyyy}"
    text = "Report {date-1:dd.mm.yyyy} for {job}"
    match = ph.token_at(text, 10)
    assert match is not None and match.group(0) == "{date-1:dd.mm.yyyy}"
    assert ph.token_at(text, 2) is None


def test_every_preset_renders_and_every_spec_has_a_label():
    values = ph.sample_values(AT)
    for spec in ph.SPECS:
        assert spec.label and spec.description
        for fmt in spec.presets:
            written = ph.token(spec.name, 0, fmt)
            assert expand(written, values, "text") != written
