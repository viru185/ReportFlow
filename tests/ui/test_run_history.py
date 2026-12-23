"""0.17 run history: the run's story in plain words first, the technical log folded."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt

from reportflow.ui.kit import WrapLabel
from reportflow.ui.windows.log_view import RunHistoryDialog, run_summary_line, took, when

from .test_ui import FakeApi

FAILED = {
    "run_id": "4f1c0e2a9b7d",
    "job_name": "Action plan",
    "status": "failed",
    "trigger": "scheduled",
    "is_test": False,
    "started_at": "2026-12-16T07:00:02",
    "finished_at": "2026-12-16T07:00:31",
    "duration_seconds": 29,
    "email_note": "not sent — run did not succeed",
    "error_summary": "could not start Excel after 3 attempts: (-2146959334, 'The server "
    "process could not be started because the configured identity is incorrect. Check the "
    "username and password.', None, None)",
    "warnings": ["add-in 'Microsoft Power Map for Excel' did not connect — x"],
    "steps": [
        {
            "text": "Checking PI DataLink",
            "started": "2026-12-16T07:00:02",
            "ended": "2026-12-16T07:00:03",
            "state": "ok",
        },
        {
            "text": "Starting Excel",
            "started": "2026-12-16T07:00:03",
            "ended": "2026-12-16T07:00:31",
            "state": "failed",
            "note": "could not start Excel",
        },
    ],
}
GOOD = {
    "run_id": "9a8b7c6d5e4f",
    "job_name": "Action plan",
    "status": "success",
    "trigger": "manual",
    "started_at": "2026-12-16T10:39:00",
    "finished_at": "2026-12-16T10:41:20",
    "duration_seconds": 140,
    "output_xlsx_paths": [r"\\\\srv\\reports\\Action plan_20261216.xlsx"],
    "pdf_paths": [],
    "attachment_paths": [r"\\\\srv\\reports\\Action plan_20261216_email.xlsx"],
    "email_note": "sent to 3 production recipient(s)",
    "warnings": ["sheet 'Detailed report': 27 error cell(s) (#REF!) — delivered anyway"],
    "steps": [
        {
            "text": "Starting Excel",
            "started": "2026-12-16T10:39:00",
            "ended": "2026-12-16T10:39:05",
            "state": "ok",
        },
        *(
            {
                "text": f"Freezing values on 'S{i}'",
                "started": "2026-12-16T10:39:05",
                "ended": "2026-12-16T10:40:15",
                "state": "ok",
            }
            for i in range(40)
        ),
        {
            "text": "Checking for error cells",
            "started": "2026-12-16T10:40:15",
            "ended": "2026-12-16T10:40:20",
            "state": "warning",
            "note": "sheet 'Detailed report': 27 error cell(s) (#REF!) — delivered anyway",
        },
    ],
}


def _dialog(qtbot, runs, row=0):
    dlg = RunHistoryDialog(FakeApi(runs=runs), "Action plan")
    qtbot.addWidget(dlg)
    dlg.runs.setCurrentRow(row)
    dlg._show_selected()
    return dlg


def _texts(layout):
    out = []
    for i in range(layout.count()):
        widget = layout.itemAt(i).widget()
        if widget is not None and not widget.isHidden() and hasattr(widget, "text"):
            out.append(widget.text())
    return out


def test_durations_and_times_read_naturally():
    assert took(9) == "9 s" and took(130) == "2 min 10 s" and took(3900) == "1 h 5 min"
    now = datetime(2026, 12, 16, 12, 0)
    assert when("2026-12-16T10:39:00", now) == "Today, 10:39"
    assert when("2026-12-15T18:00:00", now) == "Yesterday, 18:00"
    assert when("2026-12-09T07:00:00", now) == "Wed 9 Dec, 07:00"
    assert when("2025-12-09T07:00:00", now) == "Tue 9 Dec 2025, 07:00"
    assert run_summary_line(FAILED) == "scheduled · 29 s"


def test_a_failed_run_says_what_happened_and_what_to_do(qtbot):
    dlg = _dialog(qtbot, [FAILED])
    assert dlg.headline.text() == "Excel couldn't start because nobody was logged on to the server."
    assert "The launching user" in dlg.todo.text()
    assert not dlg.learn_more.isHidden() and dlg._help == "excelidentity"
    assert dlg.card.property("tone") == "error"
    steps = _texts(dlg.steps_grid)
    assert "Checked PI DataLink" in steps and "Starting Excel" in steps  # ✗ keeps "-ing"
    assert "✗" in steps and "✓" in steps
    # Microsoft add-ins only an admin could switch on: not shown to the user...
    assert dlg.checks_box.isHidden()
    # ...but the technical log keeps every word, folded by default.
    assert dlg.tech.isHidden()
    assert "Power Map" in dlg.details.text() and "-2146959334" in dlg.details.text()
    dlg.set_technical(True)
    assert not dlg.tech.isHidden() and dlg.tech_toggle.text().startswith("▾")


def test_an_alert_still_to_be_sent_says_when_it_goes_out(qtbot):
    """0.17.1: a run cut off by the service stopping is alerted after the next start."""
    alert = {
        "text": "Emailing a failure alert to 2 test people",
        "started": "2026-12-16T07:00:31",
        "ended": None,
        "state": "running",
        "note": "it goes out as soon as ReportFlow is running and can reach the mail server",
    }
    dlg = _dialog(qtbot, [{**FAILED, "steps": [*FAILED["steps"], alert]}])
    steps = _texts(dlg.steps_grid)
    assert "Emailing a failure alert to 2 test people…" in steps
    assert "It goes out as soon as ReportFlow is running and can reach the mail server." in steps
    closed = {**alert, "ended": alert["started"], "state": "stopped", "note": "not sent — why"}
    dlg = _dialog(qtbot, [{**FAILED, "steps": [*FAILED["steps"], closed]}])
    assert "Not sent — why." in _texts(dlg.steps_grid)


def test_the_window_follows_a_run_until_its_emails_are_out(qtbot, monkeypatch):
    """0.17.1: a run is over before its report or its failure alert is emailed. The window stopped
    looking then, and said for good that the alert was still waiting."""
    alert = {
        "text": "Emailing a failure alert to 2 test people",
        "started": "2026-12-16T07:00:31",
        "ended": None,
        "state": "running",
        "note": "",
    }
    sent = {**alert, "ended": "2026-12-16T07:00:36", "state": "ok"}
    failing = {**FAILED, "steps": [*FAILED["steps"], alert]}
    dlg = _dialog(qtbot, [failing, {**GOOD, "email_note": None}])
    drawn = []
    show = dlg._show_selected
    monkeypatch.setattr(dlg, "_show_selected", lambda: (drawn.append(1), show()))
    dlg._poll()
    assert "Emailing a failure alert to 2 test people…" in _texts(dlg.steps_grid)
    assert drawn == []  # no news: what someone is marking to copy it stays marked
    dlg._api._runs = [{**FAILED, "steps": [*FAILED["steps"], sent]}, {**GOOD, "email_note": None}]
    dlg._poll()
    assert "Emailed a failure alert to 2 test people" in _texts(dlg.steps_grid) and drawn == [1]

    dlg.runs.setCurrentRow(1)
    assert dlg.headline.text() == "Built, with 1 thing to check."
    dlg._api._runs = [FAILED, GOOD]
    dlg._poll()
    assert dlg.headline.text() == "Built and emailed to 3 people, with 1 thing to check."
    drawn.clear()
    monkeypatch.setattr(dlg._api, "get_run", lambda run_id: drawn.append("asked"))
    dlg._poll()  # over for good
    assert drawn == []


def test_a_closed_window_stops_asking(qtbot):
    """It lives on in memory: each one asked every two seconds for as long as the app was open."""
    dlg = _dialog(qtbot, [FAILED])
    dlg.show()
    assert dlg._timer.isActive()
    dlg.close()
    assert not dlg._timer.isActive()


def test_a_sheet_name_with_tags_is_shown_as_it_is(qtbot):
    warning = "sheet 'T<b>r</b>end': 3 error cell(s) (#REF!) — delivered anyway"
    step = {**GOOD["steps"][0], "state": "warning", "note": warning}
    dlg = _dialog(qtbot, [{**GOOD, "warnings": [warning], "steps": [step]}])
    said = [dlg.headline, dlg.detail, dlg.todo]
    said += [w for box in (dlg.checks_box, dlg.steps_box) for w in box.findChildren(WrapLabel)]
    assert sum("T<b>r</b>end" in w.text() for w in said) >= 2
    assert all(w.textFormat() == Qt.TextFormat.PlainText for w in said)


def test_a_start_that_never_happened_has_no_steps_and_no_log(qtbot):
    """0.17.1: the computer slept through it. Nothing is missing from the history then."""
    missed = {
        **FAILED,
        "started_at": "2026-12-16T07:00:00",
        "finished_at": None,
        "duration_seconds": None,
        "error_summary": "missed start — due 2026-12-16 07:00, but the scheduler only got to it "
        "at 2026-12-16 08:12 — the computer was asleep, or too busy",
        "warnings": [],
        "steps": [],
    }
    dlg = _dialog(qtbot, [missed])
    assert dlg.headline.text().startswith("This report didn't start: the computer was off")
    assert "click Run on the job's card" in dlg.todo.text() and dlg.detail.isHidden()
    assert _texts(dlg.steps_grid) == ["This run never started, so it has no steps."]
    assert dlg.log.toPlainText() == "(This run never started, so it has no log.)"
    assert dlg.when_label.text() == f"{when('2026-12-16T07:00:00')} · scheduled"
    assert "2026-12-16 08:12" in dlg.details.text()  # support still sees when it woke up


def test_the_card_of_a_job_that_did_not_start_says_so(qtbot):
    from reportflow.core import explain
    from reportflow.ui.kit import ElidedLabel
    from reportflow.ui.windows.main_window import MainWindow

    from .test_ui import _sample_job_dict

    plain = explain.failure("missed start — due 2026-12-16 07:00, but ReportFlow wasn't running")
    job = {
        **_sample_job_dict(),
        "last_status": "failed",
        "last_headline": plain.headline,
        "last_todo": plain.todo,
    }
    win = MainWindow(FakeApi(jobs=[job]))
    qtbot.addWidget(win)
    why = win.findChild(ElidedLabel, "jobWhy")
    assert why.full_text() == plain.headline and plain.todo in why.toolTip()


def test_a_report_some_people_were_refused_says_who(qtbot):
    """0.17.1: the mail server took it for two of three addresses."""
    from reportflow.core.email import refused_text, refused_warning

    refused = {"gone@corp.example.com": "550 5.1.1 user unknown"}
    warning = refused_warning(refused, 3)
    mailed = {
        "text": "Emailing 2 of 3 people",
        "started": "2026-12-16T10:41:20",
        "ended": "2026-12-16T10:41:22",
        "state": "warning",
        "note": warning,
    }
    run = {
        **GOOD,
        "email_note": f"sent to 2 of 3 production recipient(s) — refused: {refused_text(refused)}",
        "warnings": [warning],
        "steps": [*GOOD["steps"][:1], mailed],
    }
    dlg = _dialog(qtbot, [run])
    assert dlg.headline.text() == "Built and emailed to 2 of 3 people, with 1 thing to check."
    said = "The mail server refused gone@corp.example.com, so only 2 of 3 people got the email."
    steps = _texts(dlg.steps_grid)
    assert "Emailed 2 of 3 people" in steps and said in steps
    assert "Emailed to 2 of 3 people — the mail server refused gone@corp.example.com." in _texts(
        dlg.files_grid
    )
    assert "550 5.1.1 user unknown" in dlg.details.text()  # the server's words, for support


def test_a_good_run_shows_its_steps_files_and_things_to_check(qtbot):
    dlg = _dialog(qtbot, [GOOD])
    assert dlg.headline.text() == "Built and emailed to 3 people, with 1 thing to check."
    assert dlg.card.property("tone") == "warning"
    steps = _texts(dlg.steps_grid)
    assert "Froze values on 40 sheets" in steps  # 40 per-sheet steps, one line
    assert "1 min 10 s" in steps
    assert "Checked for error cells" in steps
    files = _texts(dlg.files_grid)
    assert "Saved" in files and "Email" in files and "Emailed to 3 people." in files
    checks = " ".join(
        lbl.text() for lbl in dlg.checks_box.findChildren(type(dlg.headline)) if lbl.text()
    )
    assert "27 cells on “Detailed report” show Excel errors (#REF!)" in checks


def test_the_run_list_says_when_and_how(qtbot):
    dlg = _dialog(qtbot, [GOOD, FAILED])
    row = dlg.runs.itemWidget(dlg.runs.item(1))
    assert row.status.text() == "Failed" and row.status.property("tone") == "danger"
    assert row.sub.text() == "scheduled · 29 s"
    good = dlg.runs.itemWidget(dlg.runs.item(0))
    assert good.status.text() == "Done ⚠"


def test_a_sheet_name_with_braces_opens_like_any_other(qtbot):
    braces = {**GOOD, "warnings": ["sheet 'Unit {A}': 3 error cell(s) (#REF!) — delivered anyway"]}
    dlg = _dialog(qtbot, [braces, FAILED])
    assert dlg.runs.count() == 2
    checks = " ".join(
        lbl.text() for lbl in dlg.checks_box.findChildren(type(dlg.headline)) if lbl.text()
    )
    assert "3 cells on “Unit {A}” show Excel errors (#REF!)" in checks


def test_one_odd_run_never_hides_the_others(qtbot, monkeypatch):
    from reportflow.core import explain

    plain_words = explain.run

    def trip_over_good(run):
        if run["run_id"] == GOOD["run_id"]:
            raise ValueError("odd")
        return plain_words(run)

    monkeypatch.setattr(explain, "run", trip_over_good)
    dlg = _dialog(qtbot, [GOOD, FAILED])
    assert dlg.runs.itemWidget(dlg.runs.item(1)).status.text() == "Failed"
    assert dlg.runs.itemWidget(dlg.runs.item(0)).status.text() == "Done ⚠"
    # The odd run opens too, with its own words.
    assert dlg.headline.text() == GOOD["warnings"][0]
    assert "Emailed to 3 people." in _texts(dlg.files_grid)


def test_an_old_run_without_steps_says_so(qtbot):
    old = {k: v for k, v in GOOD.items() if k != "steps"}
    dlg = _dialog(qtbot, [old])
    assert any("0.17" in t for t in _texts(dlg.steps_grid))


def test_a_live_run_shows_its_steps_so_far(qtbot):
    running = {
        "run_id": "r9",
        "job_name": "Action plan",
        "status": "running",
        "trigger": "manual",
        "started_at": "2026-12-16T12:26:18",
    }
    api = FakeApi(runs=[running])
    api.live = {
        "run_id": "r9",
        "phase": "running",
        "step": "Refreshing data",
        "step_since": "2026-12-16T12:27:00",
        "stop_requested_by": None,
        "steps": [
            {
                "text": "Starting Excel",
                "started": "2026-12-16T12:26:18",
                "ended": "2026-12-16T12:26:30",
                "state": "ok",
            },
            {"text": "Refreshing data", "started": "2026-12-16T12:26:30", "state": "running"},
        ],
    }
    dlg = RunHistoryDialog(api, "Action plan")
    qtbot.addWidget(dlg)
    dlg.runs.setCurrentRow(0)
    dlg._show_selected()
    assert dlg.headline.text() == "Running — refreshing data."
    assert "Refreshing data…" in _texts(dlg.steps_grid)
    assert not dlg.stop_button.isHidden()
