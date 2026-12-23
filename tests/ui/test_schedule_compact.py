"""The compact schedule cards: pills with their own x, a picker that adds and closes — and what a
custom rule that can't run looks like, from its card to the dashboard and an import."""

from __future__ import annotations

from contextlib import contextmanager

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import QWidget

from reportflow.ui.schedule_compile import ScheduleRule
from reportflow.ui.windows.schedule_widget import ScheduleWidget


def _schedule(qtbot, rule):
    widget = ScheduleWidget()
    qtbot.addWidget(widget)
    return widget, widget.add_rule(rule)


def test_enter_in_the_picker_adds_the_time_and_closes_it(qtbot):
    widget, row = _schedule(qtbot, ScheduleRule(kind="daily", times=["06:00"]))
    picker = row.open_time_picker()
    picker.time_edit.setTime(QTime(14, 15))
    qtbot.keyClick(picker.time_edit, Qt.Key.Key_Return)
    assert row.times() == ["06:00", "14:15"] and not picker.isVisible()
    assert row.pill("14:15").property("flash") is True  # it shows where it landed
    assert widget.to_crons() == ["0 6 * * *", "15 14 * * *"]


def test_the_first_guess_is_the_next_free_hour(qtbot):
    _widget, row = _schedule(qtbot, ScheduleRule(kind="daily"))
    assert row.open_time_picker().time_edit.time() == QTime(6, 0)
    row.add_time("06:00")
    row.add_time("07:00")
    assert row._next_free_time() == QTime(8, 0)
    row.add_time("23:30")
    assert row._next_free_time() == QTime(0, 30)  # wraps past midnight


def test_pills_stay_in_time_order_and_only_the_x_removes(qtbot):
    _widget, row = _schedule(qtbot, ScheduleRule(kind="daily", times=["18:00", "06:00"]))
    row.add_time("12:00")
    assert row.times() == ["06:00", "12:00", "18:00"]
    assert row.no_times.isHidden()
    for t in list(row.times()):
        row.pill(t).remove_button.click()
    assert row.times() == [] and not row.no_times.isHidden()


def test_an_invalid_schedule_turns_the_overview_amber(qtbot):
    widget, row = _schedule(qtbot, ScheduleRule(kind="daily"))
    assert widget.summary.text().startswith("Check schedule:")
    assert widget.summary.property("state") == "warning"
    row.add_time("06:00")
    assert widget.summary.property("state") == ""
    assert widget.summary.text() == "Daily at 06:00"


def test_weekdays_are_a_one_row_toggle(qtbot):
    widget, row = _schedule(qtbot, ScheduleRule(kind="weekly", times=["05:00"]))
    row.weekday_checks["TUE"].click()
    row.weekday_checks["WED"].click()
    assert widget.to_crons() == ["0 5 * * TUE,WED"]
    assert [b.text() for b in row.weekday_checks.values()] == [
        "Mon",
        "Tue",
        "Wed",
        "Thu",
        "Fri",
        "Sat",
        "Sun",
    ]


def test_a_duplicate_schedule_is_outlined_live_and_blocks_save(qtbot):
    from reportflow.ui.feedback import tabs_with_errors
    from reportflow.ui.schedule_compile import ScheduleRule
    from reportflow.ui.windows.job_editor import JobEditorDialog

    from .test_ui import FakeApi, _sample_job_dict

    dlg = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dlg)
    schedule = dlg.schedule
    schedule.load(["0 5 * * *"])
    copy = schedule.add_rule(ScheduleRule(kind="daily", times=["05:00"]))
    # Shown as soon as it exists, on the card itself — not merged away on Save.
    assert copy.property("invalid") is True
    assert copy.conflict.text() == "Same as the schedule above (Daily at 05:00) — remove one."
    assert schedule.summary.property("state") == "warning"
    assert schedule.rows()[0].property("invalid") in (None, False)
    dlg._on_save()
    assert dlg.result() == 0 and dlg.tabs.currentIndex() == 2
    assert 2 in tabs_with_errors(dlg.tabs)
    # Changing the time clears it.
    copy.remove_time("05:00")
    copy.add_time("07:00")
    assert not copy.conflict.text() and copy.property("invalid") is False


# -- custom rules that can't run (0.17.1: they were saved as normal and never started the job) --


def _editor(qtbot, crons, **kw):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    from .test_ui import FakeApi, _sample_job_dict

    dlg = JobEditorDialog(FakeApi(), dict(_sample_job_dict(), schedule_crons=crons), **kw)
    qtbot.addWidget(dlg)
    return dlg


def test_a_custom_rule_that_cant_run_blocks_save_at_its_card(qtbot):
    from reportflow.ui.feedback import tabs_with_errors

    saved = []
    dlg = _editor(qtbot, ["0 6 * * *"], save_handler=lambda d: saved.append(d.payload()))
    row = dlg.schedule.add_rule(ScheduleRule(kind="cron"))
    row.cron_edit.setPlainText("0 6 * * MON-FRI\n0 25 * * *")
    says = "“0 25 * * *” — the hour (2nd part) must be 0-23, not “25”."
    assert dlg.schedule.summary.text() == f"Check schedule: {says}"
    assert dlg.schedule.summary.property("state") == "warning"
    assert row.conflict.text() == says and row.property("invalid") is True
    assert not dlg.schedule.rows()[0].conflict.text()  # the daily one is fine

    dlg.show()
    qtbot.waitExposed(dlg)
    dlg._on_save()
    assert not saved and dlg.result() == 0 and dlg.isVisible()
    assert dlg.tabs.currentIndex() == 2 and 2 in tabs_with_errors(dlg.tabs)
    assert dlg.focusWidget() is row.cron_edit  # the text to correct, not the kind

    row.cron_edit.setPlainText("0 6 * * 1-5\n0 23 * * *")
    assert not row.conflict.text() and row.property("invalid") is False
    assert dlg.schedule.summary.property("state") == ""
    dlg._on_save()
    assert [p["schedule_crons"] for p in saved] == [["0 6 * * *", "0 6 * * 1-5", "0 23 * * *"]]


def test_a_rule_being_typed_is_outlined_when_save_asks_not_at_the_first_key(qtbot):
    dlg = _editor(qtbot, [])
    row = dlg.schedule.add_rule(ScheduleRule(kind="cron"))
    dlg.tabs.setCurrentIndex(2)
    dlg.show()
    dlg.activateWindow()
    row.cron_edit.setFocus()
    qtbot.waitUntil(row.cron_edit.hasFocus)
    qtbot.keyClicks(row.cron_edit, "0 25 * * *")
    assert dlg.schedule.summary.property("state") == "warning"  # the overview keeps up
    assert not row.conflict.text()
    dlg.save_form()  # Ctrl+S, the cursor still in the box
    assert "must be 0-23" in row.conflict.text()
    for _ in range(7):
        qtbot.keyClick(row.cron_edit, Qt.Key.Key_Backspace)
    qtbot.keyClicks(row.cron_edit, "3 * * *")
    assert row.to_rule().crons == ["0 23 * * *"] and not row.conflict.text()


def test_a_job_saved_with_a_bad_rule_opens_unchanged_and_can_be_fixed(qtbot, monkeypatch):
    from reportflow.ui import feedback

    asked = []
    monkeypatch.setattr(feedback, "confirm_discard", lambda *_a, **_k: asked.append(1) or False)
    saved = []
    crons = ["0 7 * * MON", "0 6 * * MON#9", "0 6 31 2 *"]
    dlg = _editor(qtbot, crons, save_handler=lambda d: saved.append(d.payload()))
    weekly, custom = dlg.schedule.rows()
    assert custom.cron_edit.toPlainText().splitlines() == crons[1:]
    assert len(custom.conflict.text().splitlines()) == 2  # shown at once, each on its line
    assert dlg.schedule.summary.property("state") == "warning"
    assert not dlg.is_dirty()
    dlg.show()
    qtbot.waitExposed(dlg)
    dlg.reject()
    assert not asked and not dlg.isVisible()  # nothing changed: closes without a question

    dlg.show()
    custom.cron_edit.setPlainText("0 6 1-7 * MON\n0 6 last 2 *")
    assert dlg.is_dirty()
    dlg._on_save()
    [payload] = saved
    assert payload["schedule_crons"] == ["0 7 * * MON", "0 6 1-7 * MON", "0 6 last 2 *"]


def test_edits_on_other_tabs_count_while_the_schedule_cant_be_saved(qtbot):
    """They were dropped on Cancel without a question: with a schedule that can't be saved, the
    form had the same text to compare before and after any edit."""
    for crons in (["0 25 * * *"], ["0 6 * * *", "0 6 1 * *"]):  # a bad rule; two that clash
        dlg = _editor(qtbot, crons)
        assert dlg.schedule.summary.property("state") == "warning" and not dlg.is_dirty()
        dlg.subject.setText("Boiler report")
        assert dlg.is_dirty()
        dlg.subject.setText("")
        assert not dlg.is_dirty()
        dlg.schedule.rows()[-1].kind.setCurrentIndex(1)
        assert dlg.is_dirty()


def test_characters_nobody_can_see_are_not_saved(qtbot):
    """A web page or chat adds them. Between two spaces one counts as a sixth part: the editor
    read past it, called the rule fine, and Save showed the service's raw refusal."""
    saved = []
    with _service_with() as api:
        dlg = _editor(qtbot, [], save_handler=lambda d: saved.append(api.create_job(d.payload())))
        row = dlg.schedule.add_rule(ScheduleRule(kind="cron"))
        row.cron_edit.setPlainText("0 6 * * MON \u200b\n\u200b\n0 7 \u200e * * 1\u20135\u2060")
        assert dlg.schedule.summary.property("state") == "" and not row.conflict.text()
        dlg._on_save()
        assert saved == [{"ok": True, "name": "daily"}]
        rules = api.get_job("daily")["job"]["schedule_crons"]
        assert [rule.split() for rule in rules] == [
            ["0", "6", "*", "*", "MON"],
            ["0", "7", "*", "*", "1\u20135"],  # what can be seen stays as typed
        ]
        assert api.list_jobs()[0]["schedule_problems"] == []


def _schedule_line(window, name):
    """What the job's card says about its schedule ("" when nothing is wrong), and the tooltip."""
    from reportflow.ui.kit import ElidedLabel

    card = next(c for c in window._cards() if c.property("jobName") == name)
    label = card.findChild(ElidedLabel, "jobScheduleProblem")
    return ("", "") if label is None else (label.full_text(), label.toolTip())


def _job(name, *crons):
    from reportflow.core.config.models import JobConfig

    return JobConfig(
        name=name,
        workbooks=[{"input_excel_path": "C:/t.xlsx", "sheets": [{"name": "Summary"}]}],
        schedule_crons=list(crons),
        prod={"to": ["boss@corp.example.com"]},
        test={"to": ["dev@corp.example.com"]},
    )


@contextmanager
def _service_with(*jobs):
    """The UI's own client on the real service, started with these jobs in its config file."""
    from fastapi.testclient import TestClient

    from reportflow.core.config.loader import save_config
    from reportflow.core.config.models import AppConfig, UiSettings
    from reportflow.service.api import ServiceState, create_app
    from reportflow.ui.api_client import ApiClient

    save_config(AppConfig(ui=UiSettings(check_updates_on_startup=False), job=list(jobs)))
    with TestClient(create_app(ServiceState())) as service:
        api = ApiClient("http://testserver")
        api._client = service
        yield api


def test_the_dashboard_says_which_saved_rule_is_skipped(qtbot):
    """A job saved by 0.17.0 with a rule that can't run beside a good one looked fine: "next: …"
    and nothing else."""
    from reportflow.ui.windows.main_window import MainWindow

    mixed = _job("mixed", "0 6 * * 1", "0 25 * * *")
    with _service_with(mixed, _job("never", "0 6 31 2 *"), _job("good", "0 6 * * *")) as api:
        window = MainWindow(api)
        qtbot.addWidget(window)
        line, tip = _schedule_line(window, "mixed")
        assert line == (
            "Schedule problem: “0 25 * * *” — the hour (2nd part) must be 0-23, not “25”. "
            "Edit the job to fix it."
        )
        assert "“0 25 * * *”" in tip and "Schedule tab" in tip
        assert "no day 31 in month 2" in _schedule_line(window, "never")[0]
        assert _schedule_line(window, "good") == ("", "")

        window._set_enabled("mixed", False)  # Pause works, and the card still says it
        assert not api.get_job("mixed")["job"]["enabled"]
        assert _schedule_line(window, "mixed")[0] == line

        fixed = api.get_job("mixed")["job"]
        fixed["schedule_crons"] = ["0 6 * * 1", "0 23 * * *"]
        api.update_job("mixed", fixed)
        window.refresh()
        assert _schedule_line(window, "mixed") == ("", "")
        window.close()


def test_an_import_leaves_out_only_the_job_with_a_rule_that_cant_run(qtbot, tmp_path, monkeypatch):
    import json

    from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

    from reportflow.ui.transfer import export_jobs
    from reportflow.ui.windows import transfer_dialogs

    jobs = [_job("bad", "0 25 * * *"), _job("good", "0 6 * * 1-5")]
    file = tmp_path / "jobs.json"
    file.write_text(json.dumps(export_jobs([j.model_dump(mode="json") for j in jobs])))
    shown = []
    accept = QDialog.DialogCode.Accepted
    monkeypatch.setattr(transfer_dialogs._SelectListDialog, "exec", lambda _self: accept)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: (str(file), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: shown.append(text))
    parent = QWidget()
    qtbot.addWidget(parent)
    with _service_with() as api:
        assert transfer_dialogs.import_jobs_flow(api, parent)
        assert [job["name"] for job in api.list_jobs()] == ["good"]
    says = "• bad: “0 25 * * *” — the hour (2nd part) must be 0-23, not “25”."
    assert shown == [f"Imported 1 job.\n\nThese could not be imported:\n{says}"]


def test_the_schedule_problem_stays_on_the_card_during_a_run(qtbot):
    from datetime import datetime

    from reportflow.ui.windows.main_window import MainWindow

    from .test_ui import FakeApi, _sample_job_dict

    now = datetime.now().isoformat()
    live = {"run_id": "r1", "phase": "running", "step": "Refreshing data", "step_since": now}
    job = dict(_sample_job_dict(), schedule_problems=["“x” — wrong."], last_status="running")
    window = MainWindow(FakeApi(jobs=[dict(job, active=live)]))
    qtbot.addWidget(window)
    assert _schedule_line(window, "daily")[0] == (
        "Schedule problem: “x” — wrong. Edit the job to fix it."
    )
