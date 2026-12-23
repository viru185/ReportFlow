"""0.17: the plain-language catalogue — real field texts in, plain words out."""

from __future__ import annotations

from string import Formatter

import pytest
from loguru import logger

from reportflow.core import explain

# Error summaries exactly as the field run histories recorded them.
DCOM_IDENTITY = (
    "could not start Excel after 3 attempts: (-2146959334, 'The server process could not be "
    "started because the configured identity is incorrect. Check the username and password.', "
    "None, None)"
)
GARBAGE_PID = "pid must be a positive integer (got -1491794384)"
EMPTY_SHEET = (
    "sheet 'GRAPHS' came out EMPTY after refresh — the data source produced nothing. Check the "
    "worker log's COM add-in list and whether the service account has access to the data "
    "source (e.g. PI)."
)
SHEET_VISIBILITY = (
    "(-2147352567, 'Exception occurred.', (0, 'Microsoft Excel', 'Unable to set the Visible "
    "property of the Worksheet class', 'xlmain11.chm', 0, -2146827284), None)"
)


@pytest.mark.parametrize(
    ("error", "says", "anchor"),
    [
        (DCOM_IDENTITY, "nobody was logged on", "excelidentity"),
        (GARBAGE_PID, "another Windows session", "excelidentity"),
        (EMPTY_SHEET, "Sheet “GRAPHS” came out empty", "pidatalink-fails"),
        (SHEET_VISIBILITY, "wouldn't show or hide", "attachments"),
        (
            "PI DataLink is required but Excel has switched it off for CORP\\svc (its Disabled "
            "Items list, after an Excel crash). Open Settings → Service account → Fix PI "
            "DataLink, then run again.",
            "switched off in Excel",
            "pidatalink",
        ),
        (
            "selected sheet(s) contain Excel error cells: 'Data' (4 cell(s): #NAME?). #NAME? "
            "means an add-in such as PI DataLink did not load",
            "#NAME?",
            "pidatalink-fails",
        ),
        (
            "selected sheet(s) contain Excel error cells: 'Data' (4 cell(s): #REF!).",
            "error cells",
            "advanced",
        ),
        (
            "selected sheet(s) not found in workbook: ['Old'] (available: ['New'])",
            "isn't in the workbook any more: 'Old'",
            "jobs",
        ),
        (r"workbook template not found: \\srv\share\a.xlsx", r"\\srv\share\a.xlsx", "jobs"),
        (
            "could not read a.xlsx — it may be being saved or locked by another program: x",
            "a.xlsx was locked",
            "runs",
        ),
        ("worker produced no result (crashed)", "stopped unexpectedly", "exportlogs"),
        ("output files have the same path: x; choose distinct output names", "same name", "output"),
    ],
)
def test_known_failures_are_said_plainly(error, says, anchor):
    plain = explain.failure(error)
    assert says in plain.headline
    assert plain.help == anchor
    assert plain.todo  # every known failure says what to do
    assert not plain.detail


def test_a_failed_workbook_is_named():
    plain = explain.failure(f"Action plan.xlsx: {EMPTY_SHEET}")
    assert plain.headline.startswith("Action plan.xlsx: Sheet “GRAPHS” came out empty")


def test_unknown_text_falls_back_to_the_step_and_keeps_the_first_line():
    plain = explain.failure("Something odd happened\nTraceback ...", step="Refreshing data")
    assert plain.headline == "ReportFlow stopped while refreshing data."
    assert plain.detail == "Something odd happened"
    assert "Export logs" in plain.todo


def test_microsoft_add_ins_are_noise_but_pi_is_not():
    noise = "add-in 'Microsoft Power Map for Excel' did not connect — automatic data refresh"
    assert explain.warning(noise) is None
    assert explain.warning("add-in 'Inquire' did not connect — x") is None
    pi = explain.warning("add-in 'PI DataLink' did not connect — automatic data refresh may")
    assert pi is not None and "PI DataLink didn't start" in pi.headline


def test_error_cells_delivered_anyway():
    plain = explain.warning("sheet 'Detailed report': 27 error cell(s) (#REF!) — delivered anyway")
    assert plain is not None
    assert (
        plain.headline == "27 cells on “Detailed report” show Excel errors (#REF!) — sent anyway."
    )
    one = explain.warning("sheet 'X': 1 error cell(s) (#DIV/0!) — delivered anyway")
    assert one is not None and one.headline.startswith("1 cell on “X” shows")


@pytest.mark.parametrize("sheet", ["Unit {A}", "{}", "{0}", "{n}", "{", "}", "{{x}}", "{n.real}"])
def test_braces_in_a_sheet_name_are_just_letters(sheet):
    """0.17.0 formatted the finished sentence once more: a sheet called "Unit {A}" raised
    KeyError, and the dashboard showed no job at all."""
    cells = explain.warning(f"sheet '{sheet}': 3 error cell(s) (#REF!) — delivered anyway")
    assert cells is not None
    assert cells.headline == f"3 cells on “{sheet}” show Excel errors (#REF!) — sent anyway."
    empty = explain.failure(f"sheet '{sheet}' came out EMPTY after refresh — x")
    assert empty.headline.startswith(f"Sheet “{sheet}” came out empty")


def test_every_fixed_sentence_fills_in_only_what_its_pattern_finds():
    for rule in (*explain._FAILURES, *explain._WARNINGS):
        if not callable(rule.headline):
            fields = {part[1] for part in Formatter().parse(rule.headline)} - {None}
            assert fields <= set(rule.pattern.groupindex), rule.headline


def test_a_run_the_catalogue_trips_over_shows_its_own_first_line(monkeypatch):
    def trip(_record):
        raise KeyError("A")

    monkeypatch.setattr(explain, "run", trip)
    monkeypatch.setattr(explain, "_ODD_RUNS", set())
    logged: list[str] = []
    sink = logger.add(logged.append, format="{message}")
    try:
        failed = _run(run_id="r1", status="failed", error_summary="\n Excel said no \nTraceback")
        for _ in range(3):  # the dashboard asks every few seconds
            plain = explain.run_or_raw(failed)
        assert (plain.headline, plain.tone) == ("Excel said no", "error")
        warned = explain.run_or_raw(_run(run_id="r2", warnings=["", "sheet 'A{': odd"]))
        assert (warned.headline, warned.tone) == ("sheet 'A{': odd", "warning")
        nothing = explain.run_or_raw(_run(run_id="r3", status="timed_out"))
        assert (nothing.headline, nothing.tone) == ("Timed out.", "error")
        stopped = explain.run_or_raw(_run(run_id="r4", status="stopped", error_summary="By maria"))
        assert (stopped.headline, stopped.tone) == ("By maria", "info")
    finally:
        logger.remove(sink)
    assert [line.splitlines()[0] for line in logged] == [
        f"Could not put run {run_id} into plain words" for run_id in ("r1", "r2", "r3", "r4")
    ]


def test_warnings_drop_noise_and_repeat_nothing():
    plain = explain.warnings(
        [
            "add-in 'Microsoft Data Streamer for Excel' did not connect — x",
            "add-in 'PI DataLink' did not connect — x",
            "add-in 'PI DataLink' did not connect — x",
            "something new the catalogue doesn't know",
        ]
    )
    assert [p.headline for p in plain] == [
        "PI DataLink didn't start, so PI cells may show old values.",
        "something new the catalogue doesn't know",
    ]


@pytest.mark.parametrize(
    ("note", "says", "tone"),
    [
        ("sent to 4 test recipient(s) — job is in Testing", "Emailed to 4 people", "success"),
        ("sent to 1 production recipient(s)", "Emailed to 1 person.", "success"),
        (
            "failed: (535, b'5.7.3 Authentication unsuccessful')",
            "refused the sign-in",
            "error",
        ),
        ("failed: [Errno 11001] getaddrinfo failed", "couldn't be found", "error"),
        (
            "failed: timed out — but it may have been sent all the same",
            "may or may not have arrived",
            "error",
        ),
        ("not sent — no attachments selected", "nothing is ticked to attach", "warning"),
        ("not sent — build only", "Build only", "info"),
    ],
)
def test_email_notes(note, says, tone):
    plain = explain.email(note)
    assert plain is not None and says in plain.headline and plain.tone == tone


def test_an_email_the_server_took_for_some_people_only():
    """0.17.1: it was sent, but the run names who didn't get it."""
    from reportflow.core.email import refused_text, refused_warning

    refused = {
        "a@corp.example.com": "550 5.1.1 <a@corp.example.com>: user unknown (in reply to RCPT)",
        "b@corp.example.com": "450 4.2.0 try again later",
    }
    note = f"sent to 1 of 3 production recipient(s) — refused: {refused_text(refused)}"
    mail = explain.email(note)
    assert mail is not None and mail.tone == "warning"
    assert mail.headline == (
        "Emailed to 1 of 3 people — the mail server refused a@corp.example.com, b@corp.example.com."
    )
    run = _run(email_note=note, warnings=[refused_warning(refused, 3)])
    assert explain.run(run).headline == (
        "Built and emailed to 1 of 3 people, with 1 thing to check."
    )
    assert explain.run(run).tone == "warning"
    (check,) = explain.warnings(run["warnings"])
    assert check.headline == (
        "The mail server refused a@corp.example.com, b@corp.example.com, so only 1 of 3 people "
        "got the email."
    )
    assert "Email groups" in check.todo and check.help == "email"

    one = {"a@corp.example.com": "550 5.1.1 user unknown"}
    testing = explain.email(
        f"sent to 2 of 3 test recipient(s) — job is in Testing — refused: {refused_text(one)}"
    )
    assert testing is not None and testing.headline == (
        "Emailed to 2 of 3 people — the job's Test recipients (it is in Testing). The mail "
        "server refused a@corp.example.com."
    )
    many = {f"u{i}@corp.example.com": "550 no" for i in range(9)}
    crowd = explain.email(
        f"sent to 1 of 10 production recipient(s) — refused: {refused_text(many)}"
    )
    assert crowd is not None and crowd.headline.endswith("u4@corp.example.com and 4 more.")


def _run(**over):
    base = {"status": "success", "error_summary": None, "warnings": [], "email_note": None}
    return {**base, **over}


def test_the_whole_run_in_one_line():
    sent = _run(email_note="sent to 4 test recipient(s) — job is in Testing")
    assert explain.run(sent).headline == "Built and emailed to 4 people (Test recipients)."
    assert explain.run(sent).tone == "success"
    warned = _run(
        email_note="sent to 2 production recipient(s)",
        warnings=["sheet 'A': 2 error cell(s) (#REF!) — delivered anyway"],
    )
    assert explain.run(warned).headline == "Built and emailed to 2 people, with 1 thing to check."
    assert explain.run(warned).tone == "warning"
    failed_mail = explain.run(_run(email_note="failed: [Errno 11001] getaddrinfo failed"))
    assert failed_mail.tone == "error" and "the email failed" in failed_mail.headline
    stopped = explain.run(
        _run(status="stopped", error_summary="Stopped by maria at 10:39 while: Refreshing data")
    )
    assert stopped.headline == "Stopped by maria at 10:39." and stopped.tone == "info"
    timed_out = explain.run(
        _run(
            status="timed_out",
            error_summary="timed out after 1 h (the job's time limit). Last step: Refreshing "
            "data. If the report is just large, raise Time limit in Edit → Advanced.",
        )
    )
    assert timed_out.headline == (
        "The report took longer than its time limit (1 h), while refreshing data."
    )
    interrupted = explain.run(
        _run(status="interrupted", error_summary="Interrupted — the ReportFlow service stopped")
    )
    assert "stopped or restarted" in interrupted.headline
    failed = explain.run(_run(status="failed", error_summary=DCOM_IDENTITY))
    assert "nobody was logged on" in failed.headline


@pytest.mark.parametrize("name", ["Bob's", 'A "B" c', "Unit {A}", "Plain"])
def test_sheets_with_quotes_in_their_names_are_known_too(name):
    """The worker writes names with repr(): "Bob's" gets double quotes, and no rule knew it."""
    failed = [
        f"sheet {name!r} came out EMPTY after refresh (no cell values) — nothing",
        f"sheet {name!r} is protected, so its formulas can't be frozen to values",
    ]
    warned = [
        f"sheet {name!r}: 3 error cell(s) (#REF!) — delivered anyway",
        f"sheet '{name}' has 0 populated cells but the workbook opened with 4 — async data",
    ]
    for plain in [*map(explain.failure, failed), *map(explain.warning, warned)]:
        assert plain is not None and f"“{name}”" in plain.headline and not plain.detail


def test_a_warning_with_a_semicolon_inside_stays_one_warning():
    from reportflow.worker.excel import ExcelRun

    run = ExcelRun()
    run._chart_tab_sources = {"Trend": ["Data"]}
    (broken,) = run.broken_chart_warnings(["Trend"], ["Trend"], "emailed")
    cells = "sheet 'A': 2 error cell(s) (#REF!) — delivered anyway"
    assert "; " in broken
    assert explain.split_notes(f"{broken}; {cells}; {broken}") == [broken, cells, broken]
    assert explain.split_notes("nobody knows this; nor this") == ["nobody knows this; nor this"]
    (one,) = explain.warnings(explain.split_notes(broken))
    assert one.headline.endswith("“Data”, isn't in that file.")


def test_every_message_the_worker_writes_is_known():
    """Each failure the code can raise has a catalogue entry (no technical fallback)."""
    messages = [
        "Excel startup access denied (0x80070005) for X\\y.",
        "could not start Excel after 3 attempts: boom",
        "timed out before completing: refresh",
        "workbook template not found: C:\\a.xlsx",
        "sheet 'S' is protected, so its formulas can't be frozen to values — unprotect it",
        "output path equals the input workbook (C:\\a.xlsx) — refusing to overwrite",
        "output path equals an input workbook (C:\\a.xlsx) — refusing to overwrite",
        "Excel attachment sheet selection failed: expected ['A'], got ['A', 'B']",
        "every workbook failed: x",
        "PI DataLink is required but Windows has not trusted it for X\\y, so it cannot load.",
        "PI DataLink is required but did not connect under X\\y.",
        "worker executable not found: C:\\x.exe — reinstall ReportFlow",
        "launcher error: boom",
    ]
    for message in messages:
        assert not explain.failure(message).detail, message


def test_per_sheet_steps_fold_and_read_in_the_past_tense():
    steps = [
        {
            "text": "Refreshing data",
            "started": "2026-12-16T10:00:00",
            "ended": "2026-12-16T10:02:10",
            "state": "ok",
        },
        *(
            {
                "text": f"Freezing values on '{n}'",
                "started": "2026-12-16T10:02:10",
                "ended": "2026-12-16T10:03:20",
                "state": "ok",
            }
            for n in range(40)
        ),
        {
            "text": "Exporting PDF of 'A'",
            "started": "2026-12-16T10:03:20",
            "ended": "2026-12-16T10:03:30",
            "state": "warning",
            "note": "x",
        },
    ]
    folded = explain.fold_steps(steps)
    assert [s["text"] for s in folded] == [
        "Refreshing data",
        "Freezing values on 40 sheets",
        "Exporting PDF of 'A'",  # one PDF: nothing to fold
    ]
    assert explain.step_seconds(folded[0]) == 130
    assert explain.step_label(folded[1]["text"], "ok") == "Froze values on 40 sheets"
    assert explain.step_label("Refreshing data", "failed") == "Refreshing data"
    assert explain.step_label("Waiting: same workbook as 'A' (a.xlsx)", "ok").startswith("Waited:")


def test_every_learn_more_link_has_a_guide_section():
    from pathlib import Path

    import reportflow.ui

    guide = (Path(reportflow.ui.__file__).parent / "help" / "user_guide.md").read_text("utf-8")
    anchors = {rule.help for rule in (*explain._FAILURES, *explain._WARNINGS) if rule.help}
    anchors |= {"logs", "stop", "advanced", "attachments", "email", "emailalerts"}
    missing = sorted(a for a in anchors if "{#" + a + "}" not in guide)
    assert not missing, missing
