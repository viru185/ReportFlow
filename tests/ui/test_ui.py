"""Offscreen PySide6 tests with a mock API client (no service, no Excel)."""

from __future__ import annotations

from pathlib import Path

import pytest

from reportflow.ui.api_client import ApiError


class FakeApi:
    base_url = "http://127.0.0.1:8787"

    def __init__(self, *, jobs=None, sheets=None, connected=True, is_system=False, runs=None):
        self._jobs = jobs or []
        self._sheets = sheets or ["Summary", "Detail"]
        self._connected = connected
        self._is_system = is_system
        self._runs = runs or []
        self.saved_settings = None
        self.saved_template = None
        self.triggered = []
        self.exported = False

    def _check(self):
        if not self._connected:
            raise ApiError("service not reachable")

    config_error = None  # why the service can't read its settings file
    config_locked = False
    restart_needed = None  # the settings file names another port than the service listens on
    config_file = r"C:\ProgramData\ReportFlow\config\reportflow.toml"
    started_empty = 0

    def _config_problem(self):
        if self.config_error is None:
            return None
        copy = None if self.config_locked else f"{self.config_file}.invalid-20261223_060000"
        return {
            "reason": self.config_error,
            "locked": self.config_locked,
            "file": self.config_file,
            "copy": copy,
        }

    def start_with_empty_settings(self):
        self.started_empty += 1
        copy = self._config_problem()["copy"]
        self.config_error = None
        return {"ok": True, "copy": copy}

    def system_status(self, *, quiet=False):
        self._check()
        return {
            "version": "0.2.0",
            "active_runs": ["r1"],
            "scheduled_jobs": ["a#0", "a#1"],
            "config_error": self.config_error,
            "config_problem": self._config_problem(),
            "restart_needed": self.restart_needed,
            "service_account": "WORKGROUP\\HOST$" if self._is_system else "CORP\\pi_reports",
            "service_account_is_system": self._is_system,
        }

    def run_job(self, name):
        self.triggered.append(("run", name))
        return {"run_id": "r-run"}

    def dry_run_job(self, name):
        self.triggered.append(("dry", name))
        return {"run_id": "r-dry"}

    def set_job_stage(self, name, stage):
        self.staged = (name, stage)
        return {"ok": True, "name": name, "stage": stage}

    def list_runs(self, job=None, limit=50):
        return self._runs

    def get_run_log(self, run_id):
        return {"log": "line\n" * 200}

    def get_run(self, run_id):
        run = next((r for r in self._runs if r.get("run_id") == run_id), {})
        return {**run, "live": getattr(self, "live", None)}

    def stop_run(self, run_id):
        self.stopped = getattr(self, "stopped", []) + [run_id]
        return {"run_id": run_id, "status": "stopping"}

    def export_logs(self, note=""):
        self.exported = True
        self.export_note = note
        return {"bundle": self._bundle}

    def send_dev_logs(self, note=""):
        self.sent_note = note
        return {"recipients": ["dev@x.com"]}

    def purge_logs(self, older_than_days=None, *, everything=False):
        self.purged = (older_than_days, everything)
        return {
            "ok": True,
            "run_dirs": 3,
            "bundles": 1,
            "log_files": 2,
            "db_rows": 3,
            "bytes_freed": 5_000_000,
        }

    def get_service_account(self):
        return {
            "account": "WORKGROUP\\HOST$" if self._is_system else "CORP\\pi_reports",
            "is_system": self._is_system,
        }

    def set_service_account(self, user, password):
        self.applied_account = (user, password)
        return {"ok": True, "account": user, "restarting": True}

    pi_trusted = False

    # PI's usual install: one PI DataLink per Excel, one PIAFBuilder file for both.
    _PI_ADDINS = (
        ("PI DataLink", "PI DataLink (64-bit Excel)", "C:/x64/PI.vsto"),
        ("PI DataLink", "PI DataLink (32-bit Excel)", "C:/x86/PI.vsto"),
        ("PIAFBuilder", "PIAFBuilder", "C:/x86/PIAFBuilder.vsto"),
    )

    pi_disabled: tuple[str, ...] = ()  # PI add-ins Excel switched off after a crash

    def pi_trust_status(self):
        return {
            "account": r"CORP\pi_reports",
            "addins": [
                {
                    "name": n,
                    "label": label,
                    "manifest": m,
                    "trusted": self.pi_trusted,
                    "disabled": n in self.pi_disabled,
                }
                for n, label, m in self._PI_ADDINS
            ],
            "disabled": list(self.pi_disabled),
        }

    def fix_pi_datalink(self):
        already = self.pi_trusted
        self.pi_trusted = True
        reenabled, self.pi_disabled = list(self.pi_disabled), ()
        return {
            "account": r"CORP\pi_reports",
            "results": [
                {
                    "name": n,
                    "label": label,
                    "manifest": m,
                    "result": "already trusted" if already else "trusted",
                }
                for n, label, m in self._PI_ADDINS
            ],
            "reenabled": reenabled,
            "reenable_failed": [],
        }

    def list_jobs(self):
        self._check()
        return self._jobs

    def get_job(self, name):
        for j in self._jobs:
            if j.get("name") == name:
                return {"job": dict(j)}
        raise ApiError(f"unknown job: {name}", 404)

    def update_job(self, name, job):
        self.updated_job = (name, job)
        return {"ok": True, "name": name}

    def delete_job(self, name):
        self.deleted_job = name
        return {"ok": True}

    def create_job(self, job):
        self.created_job = job
        return {"ok": True, "name": job.get("name")}

    def workbook_sheets(self, path):
        return self._sheets

    def sheet_reader(self):
        return self.workbook_sheets

    # Sheets are read straight away in tests (the app reads them on a thread pool).
    from reportflow.ui.sheet_loader import InlineExecutor as _Inline

    sheet_executor = _Inline()

    def get_config(self):
        return {
            "smtp": {
                "host": "smtp.x.com",
                "port": 587,
                "use_starttls": True,
                "from_address": "rf@x.com",
                "username": "rf@x.com",
            },
            "test": {"developer_bundle_recipients": ["dev@x.com"]},
            "app": {
                "api_host": "127.0.0.1",
                "api_port": 8787,
                "max_global_concurrency": 4,
                "default_timeout_seconds": 900,
                "log_retention_days": 30,
            },
            # Startup update checks stay off in tests so no thread hits the network.
            "ui": {"api_base_url": "http://127.0.0.1:8787", "check_updates_on_startup": False},
        }

    def smtp_password_status(self):
        return True

    def smtp_test(self, smtp):
        self.smtp_tested = smtp
        return {"ok": True}

    def update_settings(self, sections):
        self.saved_settings = sections
        return {"ok": True}

    def get_email_template(self, job_name):
        return {"content": "", "exists": False}

    def check_email_template(self, path):
        self.checked_template = path
        if "unreachable" in path:
            raise ApiError("the ReportFlow service cannot read " + path, 400)
        return {"ok": True}

    def put_email_template(self, job_name, content):
        self.saved_template = (job_name, content)
        return {"ok": True}

    def system_logs(self, process="service", tail=500):
        return f"log line from {process}"


def _type(field, text):
    """Type into a RecipientField and add it, as Enter would."""
    field.edit.setText(text)
    return field.commit_pending()


def _check_all(dialog):
    """Include every sheet of the workbook shown in the editor."""
    from PySide6.QtCore import Qt

    for r in range(dialog.sheets.rowCount()):
        dialog.sheets.item(r, 1).setCheckState(Qt.CheckState.Checked)


def _sheet_cell(dialog, sheet, col):
    """The sheet table's checkbox item for ``sheet`` in column 1 Include / 2 PDF / 3 Hidden."""
    for r in range(dialog.sheets.rowCount()):
        if dialog.sheets.item(r, 0).text() == sheet:
            return dialog.sheets.item(r, col)
    raise AssertionError(f"no row for sheet {sheet!r}")


def _sample_job_dict():
    # Doubles as the API's job (editor) and its summary (dashboard card).
    return {
        "name": "daily",
        "enabled": True,
        "stage": "testing",
        "prod_recipients": ["boss@corp.example.com"],
        "workbooks": [
            {
                "input_excel_path": "C:/t.xlsx",
                "sheets": [{"name": "Summary", "excel": True, "pdf": True, "hidden": False}],
                "unselected_sheets": "remove",
            }
        ],
        "workbook_count": 1,
        "sheet_count": 1,
        "output_dir": "C:/reports",
        "output_name": "{job}_{date}",
        "schedule_crons": ["0 6 * * *", "0 18 * * *"],
        "prod": {"to": ["boss@corp.example.com"], "cc": ["ops@corp.example.com"]},
        "test": {"to": ["dev@corp.example.com"]},
        "notes": "hello",
        "last_status": "success",
        "last_run_at": "2026-07-07T06:00:00",
    }


# -- job editor -----------------------------------------------------------------


def test_editor_builds_payload_with_new_fields(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)

    dlg.name.setText("daily")
    dlg.add_workbooks(["C:/t.xlsx"])  # its sheets are read straight away
    dlg.output_dir.setText("C:/reports")
    _check_all(dlg)
    _type(dlg.prod_to, "boss@corp.example.com, mgr@corp.example.com")
    _type(dlg.test_to, "dev@corp.example.com")
    _type(dlg.test_cc, "qa@corp.example.com")
    dlg.schedule.load(["0 6 * * *"])

    payload = dlg.payload()
    [wb] = payload["workbooks"]
    assert wb["input_excel_path"] == "C:/t.xlsx"
    assert payload["output_dir"] == "C:/reports"
    assert payload["output_name"] is None  # left empty -> default stem
    assert [s["name"] for s in wb["sheets"]] == ["Summary", "Detail"]
    assert all(s["pdf"] and not s["hidden"] for s in wb["sheets"])  # PDF on, visible
    assert payload["on_workbook_failure"] == "fail_run"
    assert payload["schedule_crons"] == ["0 6 * * *"]
    assert payload["prod"]["to"] == ["boss@corp.example.com", "mgr@corp.example.com"]
    assert payload["test"]["cc"] == ["qa@corp.example.com"]
    assert payload["prod"]["bcc"] == []
    assert payload["timeout_seconds"] is None
    assert payload["concurrency_group"] is None


def test_editor_loads_existing_job(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dlg)

    assert dlg.name.text() == "daily"
    assert not dlg.name.isReadOnly()  # renaming is allowed (history/template follow)
    assert dlg.original_name() == "daily"
    assert dlg.output_dir.text() == "C:/reports"
    assert dlg.prod_cc.emails() == ["ops@corp.example.com"]
    assert dlg._checked_sheet_names() == ["Summary"]
    assert dlg.payload()["notes"] == "hello"
    # schedule round-trips through the widget
    assert dlg.payload()["schedule_crons"] == ["0 6 * * *", "0 18 * * *"]


def test_editor_new_job_discovery_checks_all_sheets(qtbot):
    from PySide6.QtCore import Qt

    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)
    dlg.add_workbooks(["C:/t.xlsx"])
    # A workbook just added: everything ticked (export-all is the common case).
    assert dlg._checked_sheet_names() == ["Summary", "Detail"]

    # A deliberate partial selection survives reading the file again.
    _sheet_cell(dlg, "Detail", 1).setCheckState(Qt.CheckState.Unchecked)
    dlg._request_read(dlg._workbooks[0], force=True)
    assert dlg._checked_sheet_names() == ["Summary"]


def test_editor_output_example_updates(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)
    dlg.name.setText("sales")
    dlg.output_name.setText("{job}_custom")
    assert "sales_custom.xlsx" in dlg.output_example.text()
    assert "overwrites" in dlg.output_example.text()  # no time token -> same-day warning
    dlg.output_name.setText("{job}_{date}_{time}")
    assert "overwrites" not in dlg.output_example.text()
    dlg.output_name.clear()  # the default carries the time
    assert "overwrites" not in dlg.output_example.text()


# -- schedule widget -------------------------------------------------------------


def test_schedule_widget_round_trip(qtbot):
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    w = ScheduleWidget()
    qtbot.addWidget(w)

    w.load(["0 6 * * MON,WED", "30 18 * * MON,WED"])
    [rule] = w.to_rules()
    assert rule.kind == "weekly"
    assert rule.weekdays == ["MON", "WED"]
    assert rule.times == ["06:00", "18:30"]
    assert w.to_crons() == ["0 6 * * MON,WED", "30 18 * * MON,WED"]


def test_schedule_widget_manual_default(qtbot):
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    w = ScheduleWidget()
    qtbot.addWidget(w)
    assert w.to_crons() == []
    assert not w.manual_hint.isHidden()


def test_schedule_widget_advanced_fallback(qtbot):
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    w = ScheduleWidget()
    qtbot.addWidget(w)
    w.load(["*/5 * * * *"])
    assert [r.kind for r in w.to_rules()] == ["cron"]
    assert w.to_crons() == ["*/5 * * * *"]


def test_schedule_widget_combines_rules_and_deletes_in_one_click(qtbot):
    from reportflow.ui.schedule_compile import ScheduleRule
    from reportflow.ui.windows.schedule_widget import ScheduleWidget

    w = ScheduleWidget()
    qtbot.addWidget(w)
    daily = w.add_rule(ScheduleRule(kind="daily"))
    assert daily.add_time("06:00") and daily.add_time("18:00")
    assert not daily.add_time("06:00")  # already there
    sunday = w.add_rule(ScheduleRule(kind="weekly"))
    sunday.weekday_checks["SUN"].setChecked(True)
    sunday.add_time("10:00")
    assert w.to_crons() == ["0 6 * * *", "0 18 * * *", "0 10 * * SUN"]
    assert w.summary.text() == "Daily at 06:00, 18:00; Weekly Sun at 10:00"

    # Each time pill deletes itself with its own × — the pill body does nothing.
    daily.pill("18:00").remove_button.click()
    assert daily.times() == ["06:00"]

    # A whole rule goes with its own Remove.
    from PySide6.QtWidgets import QPushButton

    remove = next(b for b in sunday.findChildren(QPushButton) if b.text() == "Remove")
    remove.click()
    assert w.to_crons() == ["0 6 * * *"]

    # An overlap is explained on the clashing card (and flagged above), and blocks saving.
    clash = w.add_rule(ScheduleRule(kind="weekly", weekdays=["SUN"], times=["06:00"]))
    assert "Sun 06:00 is already in the schedule above" in clash.conflict.text()
    assert "outlined in red" in w.summary.text()
    clash.remove_requested.emit(clash)
    assert w.summary.text() == "Daily at 06:00"


def test_main_window_dashboard_cards(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[_sample_job_dict()]))
    qtbot.addWidget(win)

    assert win.card_jobs[1].text() == "1"
    assert win.card_active[1].text() == "1"
    assert win.card_failures[1].text() == "0"
    # one job card + trailing stretch
    assert win.jobs_layout.count() == 2
    assert "Connected" in win.conn_label.text()


def test_main_window_card_counts_files_and_sheets(qtbot):
    from PySide6.QtWidgets import QLabel

    from reportflow.ui.windows.main_window import MainWindow

    multi = dict(_sample_job_dict(), workbook_count=2, sheet_count=7)
    win = MainWindow(FakeApi(jobs=[multi]))
    qtbot.addWidget(win)
    assert any("2 files · 7 sheet(s)" in w.text() for w in win.findChildren(QLabel))


def test_main_window_failure_count(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    failed = dict(_sample_job_dict(), name="bad", last_status="failed")
    win = MainWindow(FakeApi(jobs=[_sample_job_dict(), failed]))
    qtbot.addWidget(win)
    assert win.card_failures[1].text() == "1"


def test_main_window_disconnected_state(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(connected=False))
    qtbot.addWidget(win)
    assert "not reachable" in win.conn_label.text()


def _card_frames(win):
    from PySide6.QtWidgets import QFrame

    return [f for f in win.jobs_container.findChildren(QFrame) if f.property("card")]


def _card_menu(win):
    """The ⋯ menu of the first job card."""
    from PySide6.QtWidgets import QToolButton

    buttons = win.jobs_container.findChildren(QToolButton)
    assert buttons, "job card has no ⋯ menu button"
    return buttons[0].menu()


def test_main_window_testing_card_buttons_and_pill(qtbot):
    from PySide6.QtWidgets import QLabel, QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[_sample_job_dict()]))  # stage: testing
    qtbot.addWidget(win)
    labels = [b.text() for b in win.jobs_container.findChildren(QPushButton)]
    # Daily single-click actions + the promote button; nothing else visible on the card.
    assert any("Run" in t for t in labels)
    assert any("Build only" in t for t in labels)
    assert any("Move to production" in t for t in labels)
    assert len(labels) == 3  # everything occasional lives behind ⋯
    assert any(w.text() == "Testing" for w in win.findChildren(QLabel))
    # The last-run status lives on the card edge + detail line, not in a pill.
    assert _card_frames(win)[0].property("edge") == "success"
    assert not any(w.text().startswith("success") for w in win.findChildren(QLabel))


def test_main_window_card_more_menu_holds_occasional_actions(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[_sample_job_dict()]))  # enabled, testing
    qtbot.addWidget(win)
    texts = [a.text() for a in _card_menu(win).actions() if a.text()]
    assert texts == ["Open last report", "Edit", "Logs", "Duplicate", "Pause", "Delete"]
    # Icons, not emoji: each action carries the app's own line icon.
    assert all(not a.icon().isNull() for a in _card_menu(win).actions() if a.text())


def test_main_window_card_menu_delete_action_wired(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.main_window import MainWindow

    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    api = FakeApi(jobs=[_sample_job_dict()])
    win = MainWindow(api)
    qtbot.addWidget(win)
    delete = next(a for a in _card_menu(win).actions() if "Delete" in a.text())
    delete.trigger()
    assert api.deleted_job == "daily"


def test_main_window_refresh_keeps_open_card_menu(qtbot, monkeypatch):
    """The 4 s auto-refresh must not rebuild the cards while a ⋯ menu is open (it used
    to delete the card — and the open menu with it — under the user's cursor)."""
    from PySide6.QtWidgets import QApplication

    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[_sample_job_dict()])
    win = MainWindow(api)
    qtbot.addWidget(win)
    rebuilds = []
    original_populate = win._populate

    def counting_populate(jobs):
        rebuilds.append(1)
        original_populate(jobs)

    monkeypatch.setattr(win, "_populate", counting_populate)

    api._jobs = [dict(_sample_job_dict(), last_status="failed")]  # data changed meanwhile
    monkeypatch.setattr(QApplication, "activePopupWidget", staticmethod(lambda: object()))
    win.refresh()
    assert rebuilds == []  # deferred while the menu is open
    assert win.card_failures[1].text() == "1"  # header stats still update

    monkeypatch.setattr(QApplication, "activePopupWidget", staticmethod(lambda: None))
    _card_menu(win).aboutToHide.emit()
    qtbot.waitUntil(lambda: rebuilds == [1])  # the pending rebuild runs once it closes


def test_main_window_refresh_skips_identical_rebuild(qtbot, monkeypatch):
    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[_sample_job_dict()]))
    qtbot.addWidget(win)
    rebuilds = []
    monkeypatch.setattr(win, "_populate", lambda jobs: rebuilds.append(1))
    win.refresh()  # may rebuild once if the minute rolled over since the constructor
    rebuilds.clear()
    win.refresh()
    assert rebuilds == []  # nothing changed -> no teardown/rebuild


def test_main_window_live_card_hides_go_live(qtbot):
    from PySide6.QtWidgets import QLabel, QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    live = dict(_sample_job_dict(), stage="live")
    win = MainWindow(FakeApi(jobs=[live]))
    qtbot.addWidget(win)
    labels = [b.text() for b in win.findChildren(QPushButton)]
    assert not any("Move to production" in t for t in labels)
    assert any(w.text() == "Production" for w in win.findChildren(QLabel))


def test_main_window_paused_card_is_dimmed_with_no_extra_status(qtbot):
    """Owner (0.12): a paused job needs a visual cue — dimmed/muted — not another pill."""
    from PySide6.QtWidgets import QLabel, QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    disabled = dict(_sample_job_dict(), enabled=False)
    win = MainWindow(FakeApi(jobs=[disabled]))
    qtbot.addWidget(win)

    frames = _card_frames(win)
    assert frames and frames[0].graphicsEffect() is None
    assert frames[0].property("paused") is True and frames[0].property("edge") == "muted"
    name = next(w for w in frames[0].findChildren(QLabel) if w.text() == "daily")
    assert name.property("muted") is True
    stage = frames[0].findChild(QLabel, "jobStage")
    assert stage.text() == "Testing" and stage.property("badge") == "muted"  # greyed, not amber
    labels = [w.text() for w in win.findChildren(QLabel)]
    assert not any("PAUSED" in t for t in labels)
    assert any("last: success" in t for t in labels)  # the last result is still readable
    buttons = [b.text() for b in win.jobs_container.findChildren(QPushButton)]
    assert any("Resume" in t for t in buttons)
    # Pause disappears from the menu; promotion stays reachable there (Resume took its slot).
    texts = [a.text() for a in _card_menu(win).actions() if a.text()]
    assert "Pause" not in texts
    assert "Move to production" in texts


def test_main_window_enabled_card_not_dimmed_and_has_pause(qtbot):
    from PySide6.QtWidgets import QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[_sample_job_dict()]))
    qtbot.addWidget(win)
    frames = _card_frames(win)
    assert frames and frames[0].graphicsEffect() is None
    texts = [a.text() for a in _card_menu(win).actions() if a.text()]
    assert "Pause" in texts
    buttons = [b.text() for b in win.jobs_container.findChildren(QPushButton)]
    assert not any("Resume" in t for t in buttons)


def test_main_window_rename_saves_under_the_original_name(qtbot, monkeypatch):
    from reportflow.ui.windows import main_window as mw

    api = FakeApi(jobs=[_sample_job_dict()])
    win = mw.MainWindow(api)
    qtbot.addWidget(win)
    dlg = mw.JobEditorDialog(api, api.get_job("daily")["job"], win)
    qtbot.addWidget(dlg)
    dlg.name.setText("daily sales")
    assert win._save(dlg, create=False) is None  # saved while the editor is still open
    name, payload = api.updated_job
    assert name == "daily" and payload["name"] == "daily sales"
    win._saved(dlg, create=False)
    assert "Renamed" in win.statusBar().currentMessage()


def test_a_refused_save_keeps_the_editor_open_with_its_edits(qtbot):
    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows import main_window as mw

    api = FakeApi(jobs=[_sample_job_dict()])

    def refuse(name, job):
        raise ApiError("a job named 'weekly' already exists", 409)

    api.update_job = refuse
    win = mw.MainWindow(api)
    qtbot.addWidget(win)
    dlg = mw.JobEditorDialog(
        api,
        api.get_job("daily")["job"],
        win,
        save_handler=lambda d: win._save(d, create=False),
    )
    qtbot.addWidget(dlg)
    dlg.name.setText("weekly")
    dlg._on_save()
    assert dlg.result() == 0 and dlg.name.text() == "weekly"  # still open, edits intact
    assert any("already exists" in t for t in toasts(dlg))


def test_main_window_pause_and_resume_flip_enabled(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[_sample_job_dict()])
    win = MainWindow(api)
    qtbot.addWidget(win)

    win._set_enabled("daily", False)
    name, payload = api.updated_job
    assert name == "daily" and payload["enabled"] is False

    win._set_enabled("daily", True)
    _, payload = api.updated_job
    assert payload["enabled"] is True


def test_main_window_running_card_locks_run_buttons(qtbot):
    from datetime import datetime

    from PySide6.QtWidgets import QLabel, QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    now = datetime.now().isoformat(timespec="seconds")
    running = dict(
        _sample_job_dict(),
        last_status="running",
        last_run_at=now,
        active={
            "run_id": "r9",
            "phase": "running",
            "step": "Refreshing data",
            "step_since": now,
            "worker_started_at": now,
        },
    )
    win = MainWindow(FakeApi(jobs=[running]))
    qtbot.addWidget(win)

    by_text = {b.text(): b for b in win.jobs_container.findChildren(QPushButton)}
    assert not by_text["Run"].isEnabled()
    assert "Build only" not in by_text and by_text["Stop"].isEnabled()  # Stop takes its place
    # Occasional actions in ⋯ stay usable while a run is in flight.
    edit = next(a for a in _card_menu(win).actions() if "Edit" in a.text())
    assert edit.isEnabled()
    # The badge carries a live elapsed suffix (e.g. "running · 3s"); the edge turns amber.
    assert any("running ·" in w.text() for w in win.findChildren(QLabel))
    assert _card_frames(win)[0].property("edge") == "running"


def test_main_window_open_last_report(qtbot, tmp_path, monkeypatch):
    from reportflow.ui.windows import main_window as mw

    report = tmp_path / "MD DPR_20260722.xlsx"
    report.write_bytes(b"PK\x03\x04")
    opened = []
    monkeypatch.setattr(mw.subprocess, "Popen", lambda args, **k: opened.append(args) or None)
    win = mw.MainWindow(FakeApi(jobs=[]))
    qtbot.addWidget(win)

    win._open_last_report({"last_output_xlsx": str(report)})
    assert opened and opened[0][0] == "explorer" and str(report) in opened[0]

    win._open_last_report({"last_output_xlsx": None})
    assert "No successful report yet" in win.statusBar().currentMessage()


def test_duplicate_prefills_editor_as_fresh_testing_job(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    source = dict(
        _sample_job_dict(),
        stage="live",
        enabled=False,
        email_template_path="C:/ProgramData/ReportFlow/templates/jobs/daily.html",
    )
    dlg = JobEditorDialog(FakeApi(), None, prefill=source, prefill_template="<p>{{ today }}</p>")
    qtbot.addWidget(dlg)

    assert dlg.name.text() == "" and not dlg.name.isReadOnly()  # fresh, editable name
    assert dlg.stage.currentData() == "testing" and not dlg.stage.isEnabled()
    assert not dlg.enabled.isChecked()  # copied as-is (it was paused)
    assert dlg.output_dir.text() == "C:/reports"  # settings copied
    dlg.name.setText("daily_copy")
    payload = dlg.payload()
    assert payload["stage"] == "testing"
    assert "email_template_path" not in payload  # the FILE is never shared between jobs…
    assert dlg.template_html() == "<p>{{ today }}</p>"  # …but its content is copied
    assert "copied from daily" in dlg.template_status.text()


def _every_field_job():
    """A job with a NON-default value in every JobConfig field."""
    from reportflow.core.config.models import JobConfig

    values = {
        "name": "src",
        "enabled": False,
        "workbooks": [
            {
                "input_excel_path": "C:/a.xlsx",
                "sheets": [
                    {"name": "Summary", "excel": True, "pdf": False, "hidden": False},
                    {"name": "Raw", "excel": True, "pdf": True, "hidden": True},
                ],
                "unselected_sheets": "hide",
            },
            {
                "input_excel_path": "C:/b.xlsx",
                "sheets": [{"name": "Detail", "excel": False, "pdf": True, "hidden": False}],
                "unselected_sheets": "keep",
                "pdf_mode": "combined",
            },
        ],
        "on_workbook_failure": "send_partial",
        "email_template_path": "C:/ProgramData/ReportFlow/templates/jobs/src.html",
        "output_dir": "C:/reports",
        "output_name": "{job}_{time}",
        "delete_reports_after_days": 45,
        "freeze_values": False,
        "schedule_crons": ["0 6 * * *", "0 10 * * SUN"],
        "timeout_seconds": 2700,
        "concurrency_group": "pi",
        "post_refresh_wait_seconds": 120,
        "fail_if_sheet_empty": False,
        "fail_if_sheet_has_errors": True,
        "require_pi_datalink": True,
        "private_copy": False,
        "blank_out_values": ["Tag not found"],
        "subject": "Daily {{ today }}",
        "prod": {
            "to": ["boss@corp.example.com"],
            "cc": ["c@corp.example.com"],
            "bcc": [],
            "to_groups": ["Plant leads"],
            "cc_groups": [],
            "bcc_groups": ["Audit"],
        },
        "test": {
            "to": ["dev@corp.example.com"],
            "cc": [],
            "bcc": ["b@corp.example.com"],
            "to_groups": [],
            "cc_groups": ["QA"],
            "bcc_groups": [],
        },
        "stage": "live",
        "notes": "notes",
    }
    # A new JobConfig field must be added above — or Duplicate could silently drop it.
    assert set(values) == set(JobConfig.model_fields), set(JobConfig.model_fields) ^ set(values)
    return JobConfig.model_validate(values)


def test_duplicate_copies_every_job_field(qtbot):
    from reportflow.core.config.models import JobConfig
    from reportflow.ui.windows.job_editor import JobEditorDialog

    source = _every_field_job()
    dlg = JobEditorDialog(
        FakeApi(), None, prefill=source.model_dump(mode="json"), prefill_template="<p>x</p>"
    )
    qtbot.addWidget(dlg)
    dlg.name.setText("copy")
    copy = JobConfig.model_validate(dlg.payload())

    # Only these differ by design: a new name, Testing first, and its own template file.
    expected = source.model_copy(
        update={"name": "copy", "stage": "testing", "email_template_path": None}
    )
    assert copy == expected
    assert dlg.template_html() == "<p>x</p>"


def test_editor_round_trips_every_job_field(qtbot):
    """Opening a job and saving it unchanged must not alter anything."""
    from reportflow.core.config.models import JobConfig
    from reportflow.ui.windows.job_editor import JobEditorDialog

    source = _every_field_job()
    dlg = JobEditorDialog(FakeApi(), source.model_dump(mode="json"))
    qtbot.addWidget(dlg)
    assert JobConfig.model_validate(dlg.payload()) == source


def test_deleting_old_reports_is_off_until_ticked(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(), None)
    qtbot.addWidget(dlg)
    assert not dlg.delete_old.isChecked() and not dlg.delete_days.isEnabled()
    assert dlg.payload()["delete_reports_after_days"] is None  # off by default
    dlg.delete_old.setChecked(True)
    assert dlg.delete_days.isEnabled()
    assert dlg.payload()["delete_reports_after_days"] == 30
    dlg.delete_days.setValue(1)
    assert dlg.delete_days.text() == "1 day"
    dlg.delete_old.setChecked(False)
    assert dlg.payload()["delete_reports_after_days"] is None  # the number is ignored when off


def test_main_window_duplicate_fetches_the_template(qtbot, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from reportflow.ui.windows import main_window as mw

    api = FakeApi(jobs=[_sample_job_dict()])
    api.get_email_template = lambda name: {"content": f"<p>{name}</p>", "exists": True}
    seen = {}

    def fake_exec(dlg):
        seen["template"] = dlg.template_html()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(mw.JobEditorDialog, "exec", fake_exec)
    win = mw.MainWindow(api)
    qtbot.addWidget(win)
    win._duplicate_job("daily")
    assert seen["template"] == "<p>daily</p>"


def test_main_window_go_live_confirms_and_calls_api(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.main_window import MainWindow

    asked = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.Yes),
    )
    api = FakeApi(jobs=[_sample_job_dict()])
    win = MainWindow(api)
    qtbot.addWidget(win)
    win._go_live(_sample_job_dict())
    # The confirm names the production recipients; the API gets the promote.
    assert asked and "boss@corp.example.com" in asked[0][2]
    assert api.staged == ("daily", "live")


def test_main_window_dry_run_triggers_api(qtbot, monkeypatch):
    from reportflow.ui.windows import main_window as mw

    class _StubDialog:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return 0

    monkeypatch.setattr(mw, "RunHistoryDialog", _StubDialog)
    api = FakeApi(jobs=[_sample_job_dict()])
    win = mw.MainWindow(api)
    qtbot.addWidget(win)
    win._trigger("daily", mode="dry")
    assert ("dry", "daily") in api.triggered


def test_main_window_system_banner_reflects_account(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    sys_win = MainWindow(FakeApi(jobs=[_sample_job_dict()], is_system=True))
    qtbot.addWidget(sys_win)
    assert sys_win.system_banner.isHidden() is False

    ok_win = MainWindow(FakeApi(jobs=[_sample_job_dict()], is_system=False))
    qtbot.addWidget(ok_win)
    assert ok_win.system_banner.isHidden() is True


def test_main_window_email_failed_badge(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    job = dict(_sample_job_dict(), last_email_failed=True, last_email_note="failed: refused")
    win = MainWindow(FakeApi(jobs=[job]))
    qtbot.addWidget(win)
    from PySide6.QtWidgets import QLabel

    assert any(w.text() == "Email failed" for w in win.findChildren(QLabel))


def test_main_window_export_logs_saves_zip(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

    from reportflow.ui.windows import main_window as mw

    src = tmp_path / "reportflow_logs_x.zip"
    src.write_bytes(b"PK\x03\x04zip")
    api = FakeApi(jobs=[])
    api._bundle = str(src)
    dest = tmp_path / "saved.zip"
    monkeypatch.setattr(
        QInputDialog, "getMultiLineText", staticmethod(lambda *a, **k: ("NORTH is empty", True))
    )
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(dest), "zip"))
    )
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
    )
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))

    win = mw.MainWindow(api)
    qtbot.addWidget(win)
    win._export_logs()
    assert api.exported and dest.exists()
    assert api.export_note == "NORTH is empty"  # the user's note rides along


def test_main_window_purge_old_and_all_logs(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows import main_window as mw

    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )

    api = FakeApi(jobs=[])
    win = mw.MainWindow(api)
    qtbot.addWidget(win)

    win._purge_old_logs()
    assert api.purged == (30, False)  # retention days from config
    assert any("5.0 MB" in t and "3 run folders, 1 bundle" in t for t in toasts(win))

    win._purge_all_logs()
    assert api.purged == (None, True)


def test_main_window_export_logs_cancel_aborts(qtbot, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from reportflow.ui.windows import main_window as mw

    api = FakeApi(jobs=[])
    monkeypatch.setattr(QInputDialog, "getMultiLineText", staticmethod(lambda *a, **k: ("", False)))
    win = mw.MainWindow(api)
    qtbot.addWidget(win)
    win._export_logs()
    assert api.exported is False  # cancelling the note prompt aborts the export


def test_run_history_says_a_failed_email_plainly(qtbot):
    """0.17: a failed report email is the card's headline (red), with what to do — the
    0.16 banner said the same in technical words."""
    from reportflow.ui.windows.log_view import RunHistoryDialog

    runs = [
        {
            "run_id": "rF",
            "status": "success",
            "started_at": "2026-12-16T10:39:00",
            "email_note": "failed: [Errno 11001] getaddrinfo failed",
        }
    ]
    dlg = RunHistoryDialog(FakeApi(runs=runs), "daily")
    qtbot.addWidget(dlg)
    dlg._show_selected()
    assert "the email failed" in dlg.headline.text()
    assert dlg.card.property("tone") == "error"
    assert "Send test" in dlg.todo.text()
    assert "getaddrinfo" in dlg.details.text()  # the technical text is still there


def test_run_history_shows_warnings(qtbot):
    from reportflow.ui.windows.log_view import RunHistoryDialog

    runs = [
        {
            "run_id": "r1",
            "status": "success",
            "started_at": "t",
            "warnings": ["sheet 'Detailed report': 12 error cell(s) (#REF!) — delivered anyway"],
        }
    ]
    dlg = RunHistoryDialog(FakeApi(runs=runs), "daily")
    qtbot.addWidget(dlg)
    dlg._show_selected()
    assert "warnings:" in dlg.details.text()
    assert "#REF!" in dlg.details.text()


def test_run_history_skips_resetting_unchanged_log(qtbot):
    """The live-log poll must not re-set identical text — that reset yanks the view to the
    top on every refresh (the auto-scroll bug)."""
    from reportflow.ui.windows.log_view import RunHistoryDialog

    runs = [{"run_id": "r1", "status": "success", "started_at": "t"}]
    dlg = RunHistoryDialog(FakeApi(runs=runs), "daily")
    qtbot.addWidget(dlg)

    content = "\n".join(f"line {i}" for i in range(100))
    dlg.log.setPlainText(content)
    dlg._api.get_run_log = lambda rid: {"log": content}
    calls = []
    real = dlg.log.setPlainText
    dlg.log.setPlainText = lambda t: calls.append(t) or real(t)

    dlg._show_selected()
    assert calls == []  # unchanged -> not re-set (scroll preserved)

    dlg._api.get_run_log = lambda rid: {"log": content + "\nnew"}
    dlg._show_selected()
    assert calls  # changed -> re-set


# -- dialogs ----------------------------------------------------------------------


def test_settings_dialog_loads_and_collects(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)

    assert dlg.smtp_host.text() == "smtp.x.com"
    assert dlg.dev_recipients.text() == "dev@x.com"

    dlg.smtp_host.setText("smtp.new.com")
    dlg._save()
    assert api.saved_settings["smtp"]["host"] == "smtp.new.com"
    assert api.saved_settings["app"]["api_port"] == 8787  # preserved from base
    # The default time limit is edited in minutes and stored in seconds.
    assert dlg.default_timeout.value() == 15
    dlg.default_timeout.setValue(40)
    dlg._save()
    assert api.saved_settings["app"]["default_timeout_seconds"] == 2400


def test_email_template_dialog_simple_wrap_and_preview(qtbot):
    from reportflow.ui.windows.email_template_dialog import EmailTemplateDialog

    dlg = EmailTemplateDialog()
    qtbot.addWidget(dlg)
    dlg.tabs.setCurrentWidget(dlg.simple_edit)
    dlg.simple_edit.setPlainText("Hello {{ job_name }},\n\nStatus: {{ status }}")

    html = dlg.result_html()
    assert "<p>Hello {{ job_name }},</p>" in html
    assert "{% if is_test %}" in html  # scaffold retained

    dlg._preview()
    assert "Sample Job" in dlg.preview.toHtml()


def test_email_template_dialog_placeholder_list_inserts_on_click(qtbot):
    """The template editor uses the same Insert-placeholder picker as the subject."""
    from reportflow.ui.windows.email_template_dialog import EmailTemplateDialog

    dlg = EmailTemplateDialog(existing_html="<p>x</p>")
    qtbot.addWidget(dlg)
    picker = dlg.insert_placeholder.open_picker()
    qtbot.addWidget(picker)
    groups = list(dict.fromkeys(p.group for p in picker.items()))
    assert groups == ["Dates", "Run", "Files", "Blocks"]
    today = next(p for p in picker.items() if p.token == "{date}")
    assert today.example  # shows what it becomes

    dlg.html_edit.moveCursor(dlg.html_edit.textCursor().MoveOperation.End)
    picker.insert(today)
    assert dlg.result_html().endswith("{date}")
    # Linked to a file: the editor is read-only, so inserting explains instead.
    dlg._file_path = "C:/t.html"
    dlg.keep_linked.setChecked(True)
    picker.insert(today)
    assert dlg.result_html().endswith("{date}") and "linked" in picker.notice.plain


def test_help_has_placeholder_guide_and_opens_at_it(qtbot):
    from reportflow.ui.windows.help_dialog import HelpDialog

    dlg = HelpDialog(anchor="placeholders")
    qtbot.addWidget(dlg)
    text = dlg.browser.toPlainText()
    assert "Email placeholders" in text
    assert "{yesterday}" in text and "06-Oct-2026" in text
    assert "{date:dd.mm.yyyy}" in text and "07.10.2026" in text  # your own format
    assert "Daily production report — 07-Oct-2026" in text  # a recipe with its result


def test_editor_rejects_a_broken_subject_placeholder(qtbot):
    from reportflow.ui.feedback import field_error, tabs_with_errors
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dlg)
    dlg.subject.setText("Daily — {{ today }}")
    assert dlg._validation_error() is None
    dlg.subject.setText("Daily — {{ today")
    _, message = dlg._validation_error()
    assert message.startswith("A placeholder is missing its closing }}")
    dlg._on_save()  # shown under the Subject, with a dot on the Email tab — no popup
    assert field_error(dlg.subject).startswith("A placeholder is missing its closing }}")
    assert tabs_with_errors(dlg.tabs) == {3} and dlg.tabs.currentIndex() == 3


def test_email_template_dialog_html_mode(qtbot):
    from reportflow.ui.windows.email_template_dialog import EmailTemplateDialog

    dlg = EmailTemplateDialog(existing_html="<p>{{ job_name }}</p>")
    qtbot.addWidget(dlg)
    assert dlg.tabs.currentWidget() is dlg.html_edit
    assert dlg.result_html() == "<p>{{ job_name }}</p>"


def test_log_viewer_loads(qtbot):
    from reportflow.ui.windows.log_viewer_dialog import LogViewerDialog

    dlg = LogViewerDialog(FakeApi())
    qtbot.addWidget(dlg)
    assert "log line from service" in dlg.text.toPlainText()


def test_log_viewer_one_click_process_switch(qtbot):
    from reportflow.ui.windows.log_viewer_dialog import LogViewerDialog

    dlg = LogViewerDialog(FakeApi())
    qtbot.addWidget(dlg)
    assert dlg._process == "service"
    dlg._switch_process("worker")
    assert dlg._process == "worker"
    assert "log line from worker" in dlg.text.toPlainText()


def test_log_viewer_level_filter_and_search(qtbot):
    from reportflow.ui.windows.log_viewer_dialog import LogViewerDialog

    dlg = LogViewerDialog(FakeApi())
    qtbot.addWidget(dlg)
    dlg._raw = "2026 | INFO     | m:f:1 - alpha\n2026 | ERROR    | m:f:2 - beta"

    dlg.level.setCurrentText("Error")  # triggers _render
    shown = dlg.text.toPlainText()
    assert "beta" in shown and "alpha" not in shown

    dlg.level.setCurrentText("All")
    dlg.search.setText("alpha")
    shown = dlg.text.toPlainText()
    assert "alpha" in shown and "beta" not in shown


def test_main_window_has_logs_menu(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[]))
    qtbot.addWidget(win)
    titles = [a.text() for a in win.menuBar().actions()]
    assert "&File" in titles and "&Logs" in titles and "&Help" in titles


def test_about_dialog_shows_metadata(qtbot):
    from PySide6.QtWidgets import QLabel

    from reportflow import __about__ as about
    from reportflow.ui.windows.about_dialog import AboutDialog

    dlg = AboutDialog(api=FakeApi())
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg.service_state.text().startswith("● Connected"))
    assert about.AUTHOR == "Viren Hirpara"
    assert "viru185/ReportFlow" in about.REPO_URL
    visible_text = "\n".join(label.text() for label in dlg.findChildren(QLabel))
    assert about.NAME in visible_text and about.VERSION in visible_text
    assert all(
        value not in visible_text
        for value in (about.AUTHOR, about.REPO_URL, about.GITHUB_URL, about.LINKEDIN_URL)
    )


def test_help_dialog_builds(qtbot):
    from reportflow.ui.windows.help_dialog import HelpDialog

    dlg = HelpDialog()
    qtbot.addWidget(dlg)
    text = dlg.browser.toPlainText()
    assert "ReportFlow user guide" in text
    assert "Concurrency group" in text
    assert "Time limit" in text and "Wait for add-in data" in text


def test_editor_time_limit_in_minutes_with_visible_help(qtbot):
    from PySide6.QtWidgets import QLabel

    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)
    # "Default" names the actual Settings default (900 s), not just "(use default)".
    assert dlg.timeout.specialValueText() == "Default (15 min)"
    assert dlg.payload()["timeout_seconds"] is None
    dlg.timeout.setValue(45)
    assert dlg.payload()["timeout_seconds"] == 2700
    # The explanation is on screen, not only in a tooltip.
    texts = [w.text() for w in dlg.findChildren(QLabel)]
    assert any("raise this if runs end as Timed out" in t for t in texts)
    assert any("Raise it if sheets arrive partly empty" in t for t in texts)

    # An older job stored in seconds keeps its exact value unless the limit is changed.
    old = JobEditorDialog(FakeApi(), dict(_sample_job_dict(), timeout_seconds=90))
    qtbot.addWidget(old)
    assert old.timeout.value() == 2  # shown rounded up
    assert old.payload()["timeout_seconds"] == 90
    old.timeout.setValue(30)
    assert old.payload()["timeout_seconds"] == 1800


def test_editor_stage_and_refresh_wait(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)

    # New jobs are locked to Testing — promotion happens from the card's Move to production.
    assert dlg.stage.currentData() == "testing"
    assert not dlg.stage.isEnabled()

    # Extra wait plumbs into the payload; stage rides along.
    dlg.name.setText("j")
    dlg.add_workbooks(["C:/t.xlsx"])  # its sheets are read straight away
    _check_all(dlg)
    _type(dlg.prod_to, "a@x.com")
    _type(dlg.test_to, "b@x.com")
    dlg.post_refresh_wait.setValue(120)
    assert dlg.payload()["post_refresh_wait_seconds"] == 120
    assert dlg.payload()["stage"] == "testing"


def test_editor_stage_editable_for_existing_job(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    live = dict(_sample_job_dict(), stage="live")
    dlg = JobEditorDialog(FakeApi(), live)
    qtbot.addWidget(dlg)
    assert dlg.stage.isEnabled()
    assert dlg.stage.currentData() == "live"
    # Demote back to testing round-trips through the payload.
    dlg.stage.setCurrentIndex(dlg.stage.findData("testing"))
    assert dlg.payload()["stage"] == "testing"


def test_editor_advanced_output_safety_fields(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)
    dlg.name.setText("j")
    dlg.add_workbooks(["C:/t.xlsx"])  # its sheets are read straight away
    _check_all(dlg)
    _type(dlg.prod_to, "a@x.com")
    _type(dlg.test_to, "b@x.com")

    # Defaults: empty-check on, error-strict OFF (deliver), sheets not included -> Remove.
    payload = dlg.payload()
    assert payload["fail_if_sheet_empty"] is True
    assert payload["fail_if_sheet_has_errors"] is False
    assert payload["workbooks"][0]["unselected_sheets"] == "remove"
    assert payload["post_refresh_wait_seconds"] == 10
    assert payload["blank_out_values"] == []

    # One dropdown covers "keep or remove" and "if kept, hidden or visible".
    for key in ("hide", "keep", "remove"):
        dlg.nonselected_mode.setCurrentIndex(dlg.nonselected_mode.findData(key))
        assert dlg.payload()["workbooks"][0]["unselected_sheets"] == key

    dlg.blank_values.setText("Tag not found, #REF!")
    dlg.fail_if_empty.setChecked(False)
    payload = dlg.payload()
    assert payload["blank_out_values"] == ["Tag not found", "#REF!"]
    assert payload["fail_if_sheet_empty"] is False


def test_editor_loads_legacy_single_workbook_job(qtbot):
    """A pre-0.11 job dict (one file, job-wide flags) still opens correctly."""
    from reportflow.ui.windows.job_editor import JobEditorDialog

    legacy = {k: v for k, v in _sample_job_dict().items() if k != "workbooks"}
    legacy.update(input_excel_path="C:/t.xlsx", sheet_names=["Summary"], generate_pdf=False)

    job = dict(legacy, keep_only_selected_sheets=False, unselected_sheets_mode="remove")
    dlg = JobEditorDialog(FakeApi(), job)
    qtbot.addWidget(dlg)
    assert dlg.nonselected_mode.currentData() == "keep"
    assert dlg._workbooks[0].path == "C:/t.xlsx" and dlg.wb_path.text() == "C:/t.xlsx"
    assert dlg.payload()["workbooks"][0]["sheets"] == [
        {"name": "Summary", "excel": True, "pdf": False, "hidden": False}
    ]

    job2 = dict(legacy, keep_only_selected_sheets=True, unselected_sheets_mode="hide")
    dlg2 = JobEditorDialog(FakeApi(), job2)
    qtbot.addWidget(dlg2)
    assert dlg2.nonselected_mode.currentData() == "hide"


def test_editor_per_sheet_pdf_and_hidden(qtbot):
    from PySide6.QtCore import Qt

    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(sheets=["Summary", "Detail", "Raw"]))
    qtbot.addWidget(dlg)
    dlg.add_workbooks(["C:/t.xlsx"])  # its sheets are read straight away
    _sheet_cell(dlg, "Detail", 3).setCheckState(Qt.CheckState.Unchecked)  # no PDF
    _sheet_cell(dlg, "Raw", 4).setCheckState(Qt.CheckState.Checked)  # hidden
    sheets = dlg.payload()["workbooks"][0]["sheets"]
    assert sheets == [
        {"name": "Summary", "excel": True, "pdf": True, "hidden": False},
        {"name": "Detail", "excel": True, "pdf": False, "hidden": False},
        {"name": "Raw", "excel": True, "pdf": True, "hidden": True},
    ]

    # Excluding a sheet greys out its PDF/Hidden boxes and drops it from the payload.
    _sheet_cell(dlg, "Raw", 1).setCheckState(Qt.CheckState.Unchecked)
    assert not _sheet_cell(dlg, "Raw", 3).flags() & Qt.ItemFlag.ItemIsEnabled
    assert [s["name"] for s in dlg.payload()["workbooks"][0]["sheets"]] == ["Summary", "Detail"]

    # Clicking a column title ticks/unticks the whole column (included sheets only).
    dlg._toggle_column(3)
    assert _sheet_cell(dlg, "Detail", 3).checkState() == Qt.CheckState.Checked
    dlg._toggle_column(3)
    assert _sheet_cell(dlg, "Summary", 3).checkState() == Qt.CheckState.Unchecked
    assert _sheet_cell(dlg, "Raw", 3).checkState() == Qt.CheckState.Checked  # excluded: untouched


def test_editor_requires_one_visible_sheet(qtbot):
    from PySide6.QtCore import Qt

    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dlg)
    assert dlg._validation_error() is None
    _sheet_cell(dlg, "Summary", 4).setCheckState(Qt.CheckState.Checked)  # hide the only one
    tab, message = dlg._validation_error()
    assert tab == 0 and "must stay visible" in message


def test_editor_attachment_choices_survive_switch_and_rediscovery(qtbot):
    from PySide6.QtCore import Qt

    from reportflow.core.config.models import JobConfig
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(sheets=["Summary", "Detail"]), _sample_job_dict())
    qtbot.addWidget(dlg)  # its workbook is read on open
    _sheet_cell(dlg, "Summary", 2).setCheckState(Qt.CheckState.Unchecked)
    assert not _sheet_cell(dlg, "Summary", 4).flags() & Qt.ItemFlag.ItemIsEnabled
    dlg.combine_pdf.setChecked(True)
    dlg.require_pi.setChecked(True)
    dlg.add_workbooks(["C:/second.xlsx"])
    assert not dlg.combine_pdf.isChecked()
    dlg.wb_list.list.setCurrentRow(0)  # back to the first workbook
    dlg._request_read(dlg._workbooks[0], force=True)
    assert dlg.combine_pdf.isChecked()
    assert _sheet_cell(dlg, "Summary", 2).checkState() == Qt.CheckState.Unchecked
    job = JobConfig.model_validate(dlg.payload())
    assert job.require_pi_datalink
    assert job.workbooks[0].pdf_mode == "combined"
    assert not job.workbooks[0].sheets[0].excel
    assert job.workbooks[1].pdf_mode == "separate"


def test_editor_multiple_workbooks(qtbot):
    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows.job_editor import JobEditorDialog

    api = FakeApi(sheets=["Summary", "Detail"])
    dlg = JobEditorDialog(api, _sample_job_dict())
    qtbot.addWidget(dlg)
    assert dlg.wb_list.count() == 1
    assert not dlg._output_form.isRowVisible(dlg.on_failure)

    dlg.add_workbooks(["C:/data/Stock.xlsx"])  # shows it and reads its sheets
    assert dlg.wb_list.count() == 2
    assert dlg.wb_list.rows()[1].name.full_text() == "Stock.xlsx"
    assert dlg.wb_title.text() == "Stock.xlsx" and dlg._current().path == "C:/data/Stock.xlsx"
    assert dlg._checked_sheet_names() == ["Summary", "Detail"]
    assert dlg.wb_list.rows()[1].status.text() == "2 of 2 sheets"
    assert dlg._output_form.isRowVisible(dlg.on_failure)
    dlg.on_failure.setCurrentIndex(dlg.on_failure.findData("send_partial"))
    assert "_Stock" in dlg.output_example.text()  # outputs get told apart by workbook

    # Selecting another workbook shows its own state.
    dlg.wb_list.list.setCurrentRow(0)
    assert dlg._current().path == "C:/t.xlsx"
    assert dlg._checked_sheet_names() == ["Summary"]
    payload = dlg.payload()
    assert [w["input_excel_path"] for w in payload["workbooks"]] == [
        "C:/t.xlsx",
        "C:/data/Stock.xlsx",
    ]
    assert payload["on_workbook_failure"] == "send_partial"

    # The same file twice (e.g. from an imported config) is refused at save.
    dlg._workbooks[1].path = "C:/t.xlsx"
    tab, message = dlg._validation_error()
    assert tab == 1 and "twice" in message
    dlg._workbooks[1].path = "C:/data/Stock.xlsx"

    # Remove is one click, with Undo instead of an "are you sure?".
    dlg._remove_workbook(1)
    assert dlg.wb_list.count() == 1 and len(dlg.payload()["workbooks"]) == 1
    assert "Removed Stock.xlsx." in toasts(dlg)
    dlg._restore_workbook(1, dlg._workbooks[0].__class__(path="C:/data/Stock.xlsx"))
    assert dlg.wb_list.count() == 2


def test_settings_debug_toggle_saves(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    assert dlg.debug_logging.isChecked() is False
    dlg.debug_logging.setChecked(True)
    dlg._save()
    assert api.saved_settings["app"]["debug_logging"] is True


def test_update_dialog_shows_from_and_to_versions(qtbot):
    from reportflow import __about__ as about
    from reportflow.ui.updater import UpdateInfo
    from reportflow.ui.windows.update_dialog import UpdateDialog

    info = UpdateInfo(version="9.9.9", notes="", installer_url="https://x/s.exe", size=1)
    dlg = UpdateDialog(info)
    qtbot.addWidget(dlg)
    assert about.VERSION in dlg.windowTitle()
    assert "9.9.9" in dlg.windowTitle()


def test_editor_is_tabbed_with_scrollable_pages(qtbot):
    from PySide6.QtWidgets import QScrollArea, QTabWidget

    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi())
    qtbot.addWidget(dlg)
    assert isinstance(dlg.tabs, QTabWidget)
    assert dlg.tabs.count() == 5  # General / Output / Schedule / Email / Advanced
    assert len(dlg.findChildren(QScrollArea)) == 5  # actions stay outside page scrolling


def test_settings_smtp_test_uses_form_values(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows import settings_dialog as sd

    # Message boxes are modal and would hang the offscreen test run.
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))

    api = FakeApi()
    dlg = sd.SettingsDialog(api)
    qtbot.addWidget(dlg)
    dlg.smtp_host.setText("smtp.other.com")
    dlg.smtp_password.setText("secret")
    dlg._test_connection()
    assert api.smtp_tested["host"] == "smtp.other.com"
    assert api.smtp_tested["password"] == "secret"


def test_settings_password_eye_toggle(qtbot):
    from PySide6.QtWidgets import QLineEdit

    from reportflow.ui.windows.settings_dialog import SettingsDialog

    dlg = SettingsDialog(FakeApi())
    qtbot.addWidget(dlg)
    assert dlg.smtp_password.echoMode() == QLineEdit.EchoMode.Password
    dlg._pw_toggle.setChecked(True)
    assert dlg.smtp_password.echoMode() == QLineEdit.EchoMode.Normal
    dlg._pw_toggle.setChecked(False)
    assert dlg.smtp_password.echoMode() == QLineEdit.EchoMode.Password


def test_settings_service_account_prefill_and_apply(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.settings_dialog import SettingsDialog

    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    monkeypatch.setenv("USERDOMAIN", "CORP")
    monkeypatch.setenv("USERNAME", "pi_user")

    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)

    dlg._fill_current_user()
    assert dlg.account_user.text() == "CORP\\pi_user"

    dlg.account_password.setText("pw")
    monkeypatch.setattr("reportflow.ui.windows.settings_dialog._RESTART_WAIT_SECONDS", 0.2)
    monkeypatch.setattr("reportflow.ui.windows.settings_dialog._RESTART_POLL_MS", 20)
    dlg._apply_service_account()
    assert api.applied_account == ("CORP\\pi_user", "pw")
    assert dlg.account_password.text() == ""  # cleared after apply


@pytest.mark.parametrize("comes_back", [True, False])
def test_settings_service_account_waits_for_the_restart(qtbot, monkeypatch, comes_back):
    """The service restarts to switch accounts: say when it's back as the new account, or
    that it isn't (field 0.11.4: it silently never restarted)."""
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows import settings_dialog as sd

    monkeypatch.setattr(sd, "_RESTART_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(sd, "_RESTART_POLL_MS", 20)
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    said = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a: said.append(a[2])))

    api = FakeApi()
    dlg = sd.SettingsDialog(api)
    qtbot.addWidget(dlg)
    polls = []

    def status(**_kw):
        polls.append(1)
        if len(polls) == 1:
            raise ApiError("service not reachable")  # down while Windows restarts it
        account = "CORP\\SVC_PI" if comes_back else "CORP\\old_account"
        return {"service_account": account, "service_account_is_system": False}

    monkeypatch.setattr(api, "system_status", status)
    dlg.account_user.setText(".\\svc_pi")  # comes back as CORP\SVC_PI: user part matches
    dlg.account_password.setText("pw")
    dlg._apply_service_account()

    if comes_back:
        from reportflow.ui.feedback import toasts

        assert any("now running as" in t for t in toasts(dlg)) and not said
    else:
        assert "hasn't come back" in said[-1] and "Restart the 'ReportFlow' service" in said[-1]


def test_settings_service_account_needs_both_fields(qtbot):
    from reportflow.ui.feedback import field_error
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    dlg.account_user.setText("CORP\\pi_user")  # no password
    dlg._apply_service_account()
    assert field_error(dlg.account_password) == "Enter the account's password."
    assert not field_error(dlg.account_user) and not hasattr(api, "applied_account")


def test_settings_saves_update_toggle(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    assert dlg.check_updates.isChecked() is False  # from FakeApi config
    dlg.check_updates.setChecked(True)
    dlg._save()
    assert api.saved_settings["ui"]["check_updates_on_startup"] is True
    assert api.saved_settings["ui"]["api_base_url"]  # base section preserved


def test_update_dialog_builds_from_info(qtbot):
    from reportflow.ui.updater import UpdateInfo
    from reportflow.ui.windows.update_dialog import UpdateDialog

    info = UpdateInfo(
        version="9.9.9", notes="# Big changes", installer_url="https://x/setup.exe", size=1
    )
    dlg = UpdateDialog(info)
    qtbot.addWidget(dlg)
    assert dlg.update_btn.isEnabled()

    no_asset = UpdateInfo(version="9.9.9", notes="", installer_url=None, size=None)
    dlg2 = UpdateDialog(no_asset)
    qtbot.addWidget(dlg2)
    assert not dlg2.update_btn.isEnabled()


# -- theme -------------------------------------------------------------------------


def test_apply_theme_runs_and_sets_dark_palette(qtbot):
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication

    from reportflow.ui.style import BG, TEXT, apply_theme

    app = QApplication.instance()
    apply_theme(app)
    palette = app.palette()
    assert palette.color(QPalette.ColorRole.Window).name() == BG
    assert palette.color(QPalette.ColorRole.WindowText).name() == TEXT
    assert app.styleSheet()  # QSS applied


def test_status_edge_mapping():
    from reportflow.ui.style import status_edge

    assert status_edge("success") == "success"
    assert status_edge("failed") == "failed"
    assert status_edge("timed_out") == "failed"
    assert status_edge("crashed") == "failed"
    assert status_edge("running") == "running"
    assert status_edge(None) == "muted"


def test_status_colors_cover_all_run_states():
    from reportflow.core.ipc.contract import RunStatus
    from reportflow.ui.style import STATUS_COLORS, status_colors

    for status in RunStatus:
        assert status.value in STATUS_COLORS, f"missing status color for {status.value}"
    assert status_colors(None) == STATUS_COLORS["never"]
    assert status_colors("unknown-thing") == STATUS_COLORS["never"]


def test_email_template_dialog_load_and_keep_linked(qtbot, tmp_path):
    from reportflow.ui.windows.email_template_dialog import EmailTemplateDialog

    tpl = tmp_path / "mine.html"
    tpl.write_text("<p>Hi {{ today }}</p>", encoding="utf-8")
    checked = []
    dlg = EmailTemplateDialog(check_path=checked.append)
    qtbot.addWidget(dlg)
    assert not dlg.keep_linked.isEnabled()  # nothing to link to yet

    dlg.load_file(str(tpl))  # import: content lands in the HTML editor
    assert dlg.result_html() == "<p>Hi {{ today }}</p>"
    assert dlg.linked_path() is None and "copy" in dlg.file_label.text()

    dlg.keep_linked.setChecked(True)
    assert dlg.linked_path() == str(tpl)
    assert dlg.html_edit.isReadOnly()  # the FILE is the template now
    assert not dlg.tabs.isTabEnabled(dlg.tabs.indexOf(dlg.simple_edit))
    dlg._on_save()
    assert checked == [str(tpl)]  # the service was asked before linking


def test_email_template_dialog_refuses_a_link_the_service_cannot_read(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.email_template_dialog import EmailTemplateDialog

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: shown.append(a[2])))

    def deny(path):
        raise RuntimeError("the ReportFlow service cannot read it")

    dlg = EmailTemplateDialog("<p>x</p>", linked_path="C:/Users/me/mine.html", check_path=deny)
    qtbot.addWidget(dlg)
    assert dlg.keep_linked.isChecked() and dlg.linked_path() == "C:/Users/me/mine.html"
    dlg._on_save()
    assert dlg.result() != dlg.DialogCode.Accepted
    assert shown and "untick 'Keep linked'" in shown[0]


def test_editor_saves_a_linked_template_path(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QDialog

    from reportflow.ui.windows import job_editor as je

    tpl = tmp_path / "mine.html"
    tpl.write_text("<p>{{ job_name }}</p>", encoding="utf-8")

    def accept_linked(dlg):
        dlg.load_file(str(tpl))
        dlg.keep_linked.setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(je.EmailTemplateDialog, "exec", accept_linked)
    dlg = je.JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dlg)
    dlg._edit_template()
    assert dlg.payload()["email_template_path"] == str(tpl)
    assert dlg.template_html() is None  # nothing to upload: the file IS the template
    assert "Linked to mine.html" in dlg.template_status.text()


def test_editor_detects_an_existing_link_on_load(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    api = FakeApi()
    api.get_email_template = lambda name: {
        "content": "<p>x</p>",
        "linked": True,
        "path": "\\\\share\\reports\\daily.html",
    }
    job = dict(_sample_job_dict(), email_template_path="\\\\share\\reports\\daily.html")
    dlg = JobEditorDialog(api, job)
    qtbot.addWidget(dlg)
    assert "Linked to" in dlg.template_status.text()
    assert dlg.payload()["email_template_path"] == "\\\\share\\reports\\daily.html"


def test_duplicate_of_a_linked_job_links_the_same_file(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(
        FakeApi(), None, prefill=_sample_job_dict(), prefill_template_link="S:/reports/daily.html"
    )
    qtbot.addWidget(dlg)
    dlg.name.setText("copy")
    assert dlg.payload()["email_template_path"] == "S:/reports/daily.html"
    assert dlg.template_html() is None


def test_settings_save_never_applies_pending_service_credentials(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    dialog = SettingsDialog(api)
    qtbot.addWidget(dialog)
    dialog.account_user.setText("OTHER\\pending")
    dialog.account_password.setText("not-applied")
    dialog._save()
    assert api.saved_settings is not None
    assert not hasattr(api, "applied_account")
    assert dialog.settings_tabs.count() == 4  # Email, Application, Service account, Email groups


def test_dashboard_long_job_names_are_plain_text_and_wrap(qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    from reportflow.ui.windows.main_window import MainWindow

    job = _sample_job_dict()
    job["name"] = "<b>Daily & monthly</b> " * 20
    window = MainWindow(FakeApi(jobs=[job]))
    qtbot.addWidget(window)
    labels = [x for x in window.findChildren(QLabel) if x.text() == job["name"]]
    assert len(labels) == 1
    assert labels[0].textFormat() == Qt.TextFormat.PlainText
    assert labels[0].wordWrap()
    window.resize(920, 620)
    window.show()
    qtbot.waitUntil(lambda: labels[0].width() > 100)
    assert labels[0].height() >= labels[0].fontMetrics().height()


def test_settings_trust_pi_datalink_for_the_service_account(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.settings_dialog import SettingsDialog

    shown = []
    monkeypatch.setattr(
        QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2]))
    )
    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    # Untrusted is called out in plain words, with the consequence; the two PI DataLink
    # copies are told apart by the Excel that loads them.
    assert (
        r"For CORP\pi_reports — not trusted: PI DataLink (64-bit Excel), "
        "PI DataLink (32-bit Excel), PIAFBuilder"
    ) in dlg.pi_trust_status.text()
    assert "last-saved values" in dlg.pi_trust_status.text()

    dlg._fix_pi_datalink()
    assert api.pi_trusted
    from reportflow.ui.feedback import toasts

    [message] = toasts(dlg)
    assert (
        "PI DataLink (64-bit Excel), PI DataLink (32-bit Excel), PIAFBuilder" in message
    ) and not shown  # a success is a notice, not an OK popup
    assert dlg.pi_trust_status.text().startswith("✓ Trusted and enabled for CORP\\pi_reports")


def test_settings_auto_fix_tick_is_off_by_default_and_saved_with_the_app_settings(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    dlg = SettingsDialog(FakeApi())
    qtbot.addWidget(dlg)
    assert dlg.auto_fix_pi.text() == "Fix automatically before each run"
    assert not dlg.auto_fix_pi.isChecked()
    assert dlg._sections()["app"]["auto_fix_pi_datalink"] is False
    before = dlg.dirty_key()
    dlg.auto_fix_pi.setChecked(True)
    assert dlg._sections()["app"]["auto_fix_pi_datalink"] is True
    assert dlg.dirty_key() != before  # unsaved: Cancel asks before discarding it

    class On(FakeApi):
        def get_config(self):
            cfg = super().get_config()
            cfg["app"]["auto_fix_pi_datalink"] = True
            return cfg

    again = SettingsDialog(On())
    qtbot.addWidget(again)
    assert again.auto_fix_pi.isChecked()


def test_with_auto_fix_on_the_status_says_the_next_run_fixes_it(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    api.pi_trusted = True
    api.pi_disabled = ("PI DataLink",)
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    assert "until you click Fix PI DataLink" in dlg.pi_trust_status.text()
    assert dlg.pi_trust_status.property("tone") == "danger"
    dlg.auto_fix_pi.setChecked(True)  # not saved yet
    status = dlg.pi_trust_status.text()
    assert "The next run fixes this by itself once you Save" in status
    assert dlg.pi_trust_status.property("tone") == "warning"
    dlg.auto_fix_pi.setChecked(False)
    assert "until you click Fix PI DataLink" in dlg.pi_trust_status.text()


def test_settings_fix_pi_datalink_switches_it_back_on_in_excel(qtbot, monkeypatch):
    """Trusted, but Excel had put PI DataLink on its Disabled Items list."""
    from PySide6.QtWidgets import QPushButton

    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    api.pi_trusted = True
    api.pi_disabled = ("PI DataLink",)
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    status = dlg.pi_trust_status.text()
    assert "switched off by Excel after a crash: PI DataLink" in status
    assert "not trusted" not in status and dlg.pi_trust_status.property("tone") == "danger"
    fix = next(b for b in dlg.findChildren(QPushButton) if b.text() == "Fix PI DataLink")
    fix.click()
    assert api.pi_disabled == ()
    [message] = toasts(dlg)
    assert "switched PI DataLink back on in Excel" in message
    assert dlg.pi_trust_status.text().startswith("✓ Trusted and enabled")


# -- email groups, recipient chips, suggestions ---------------------------------------


def _groups_config():
    return {
        "email": {
            "groups": [
                {"name": "Plant leads", "members": ["a@corp.example.com", "b@corp.example.com"]},
                {"name": "Energy team", "members": ["b@corp.example.com", "c@corp.example.com"]},
            ]
        },
        "job": [
            {
                "name": "daily",
                "concurrency_group": "pi-server",
                "prod": {"to": ["boss@corp.example.com"], "to_groups": ["Plant leads"]},
                "test": {"to": ["dev@corp.example.com"], "cc": ["qa@corp.example.com"]},
            },
            {"name": "weekly", "concurrency_group": "PI-Server", "prod": {}, "test": {}},
        ],
        "test": {"developer_bundle_recipients": ["support@corp.example.com"]},
    }


def test_suggestions_know_every_address_group_and_concurrency_group():
    from reportflow.ui import suggestions

    cfg = _groups_config()
    assert suggestions.known_addresses(cfg) == [
        "a@corp.example.com",
        "b@corp.example.com",
        "boss@corp.example.com",
        "c@corp.example.com",
        "dev@corp.example.com",
        "qa@corp.example.com",
        "support@corp.example.com",
    ]
    assert suggestions.concurrency_groups(cfg) == ["pi-server"]  # case-insensitive unique
    assert suggestions.jobs_using_group(cfg, "plant LEADS") == ["daily"]
    assert suggestions.jobs_using_group(cfg, "Energy team") == []


def test_recipient_field_chips(qtbot):
    from PySide6.QtCore import Qt

    from reportflow.ui.feedback import InlineNotice
    from reportflow.ui.recipient_field import RecipientField

    field = RecipientField()
    qtbot.addWidget(field)
    field.notice = InlineNotice()
    field.set_suggestions(["a@corp.example.com"], {"Plant leads": ["a@x.com", "b@x.com"]})

    # A pasted list is split; groups are recognised by name (any case); a duplicate is refused
    # with a visible note instead of vanishing silently.
    assert _type(field, "x@corp.example.com; plant leads, X@corp.example.com") is None
    assert field.emails() == ["x@corp.example.com"]
    assert field.groups() == ["Plant leads"]
    assert "already added" in field.notice.plain
    # The completer's "👥 Name" form is recognised too (and refused: already there).
    field._on_completed("👥 Plant leads")
    assert field.groups() == ["Plant leads"]

    # Text that is neither a group nor an address stays put, flagged — never dropped.
    problem = _type(field, "y@corp.example.com, not-an-address")
    assert problem and "not-an-address" in problem
    assert field.edit.text() == "not-an-address" and field.property("invalid")
    assert field.emails() == ["x@corp.example.com", "y@corp.example.com"]

    # Backspace in the empty box removes the chip that is visually last.
    field.edit.clear()
    qtbot.keyClick(field.edit, Qt.Key.Key_Backspace)
    assert field.emails() == ["x@corp.example.com"] and field.groups() == ["Plant leads"]


def test_editor_uses_groups_in_recipient_lists(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    api = FakeApi()
    api.get_config = lambda: {**FakeApi().get_config(), **_groups_config()}
    dlg = JobEditorDialog(api)
    qtbot.addWidget(dlg)
    assert _type(dlg.prod_to, "Plant leads, boss@corp.example.com") is None
    # Two groups may share people (b@): each person is still emailed once by the sender.
    assert _type(dlg.prod_cc, "Energy team") is None
    assert not hasattr(dlg, "prod_unique")  # the unique-count line is gone
    _type(dlg.test_to, "dev@corp.example.com")
    payload = dlg.payload()
    # In the order typed: the email lists people that way.
    assert payload["prod"]["to"] == [{"group": "Plant leads"}, "boss@corp.example.com"]
    assert payload["prod"]["cc"] == [{"group": "Energy team"}]
    # Concurrency groups already in use are offered while typing.
    model = dlg.group.completer().model()
    assert [model.index(i, 0).data() for i in range(model.rowCount())] == ["pi-server"]


def test_editor_requires_a_to_and_rejects_unknown_text(qtbot):
    from reportflow.ui.feedback import field_error
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(dlg)
    assert dlg._validation_error() is None
    dlg.prod_cc.edit.setText("nobody")  # typed, never added
    dlg._on_save()
    assert "nobody" in field_error(dlg.prod_cc) and dlg.result() == 0
    dlg.prod_cc.edit.clear()
    dlg.prod_to.set_value([])
    dlg._on_save()
    assert field_error(dlg.prod_to) == "Add at least one address or email group."
    # Fixing it clears the mark as you go (no need to press Save again to find out).
    dlg.prod_to.set_value(["boss@corp.example.com"])
    qtbot.waitUntil(lambda: not field_error(dlg.prod_to), timeout=2000)


def test_settings_email_groups_tab(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    api.get_config = lambda: {**FakeApi().get_config(), **_groups_config()}
    sent = {}
    api.put_email_groups = lambda groups: sent.setdefault("groups", groups)
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    assert dlg.group_list.count() == 2
    assert dlg.group_used.text() == "Used by 1 job: daily"

    # A group in use can't be deleted — its jobs would lose recipients. Said in place.
    dlg._delete_group()
    assert "daily" in dlg.group_notice.plain and dlg.group_list.count() == 2

    # Rename the used group, empty the other one out of existence, add a new one.
    dlg.group_name.setText("Plant managers")
    dlg._group_name_edited("Plant managers")
    dlg.group_list.setCurrentRow(1)
    dlg._delete_group()
    dlg._new_group()
    dlg.group_name.setText("Shift leads")
    dlg._group_name_edited("Shift leads")
    _type(dlg.group_members, "s1@corp.example.com, s2@corp.example.com")
    dlg._save()
    assert sent["groups"] == [
        {
            "name": "Plant managers",
            "members": ["a@corp.example.com", "b@corp.example.com"],
            "renamed_from": "Plant leads",  # jobs follow the rename
        },
        {
            "name": "Shift leads",
            "members": ["s1@corp.example.com", "s2@corp.example.com"],
            "renamed_from": None,
        },
    ]


def test_settings_email_groups_need_a_name_and_members(qtbot):
    from reportflow.ui.feedback import field_error, tabs_with_errors
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    dlg._new_group()
    dlg._save()
    assert field_error(dlg.group_name) == "Give the group a name."
    assert api.saved_settings is None and tabs_with_errors(dlg.settings_tabs) == {3}
    dlg.group_name.setText("Empty")
    dlg._group_name_edited("Empty")
    dlg._save()
    assert field_error(dlg.group_members) == "Add at least one address."


def test_template_preview_as_testing_or_production(qtbot):
    """The preview shows the email as recipients get it: subject, To/Cc, body — for either
    stage, one click apart."""
    from reportflow.ui.windows.email_template_dialog import EmailTemplateDialog

    job = {
        "name": "Daily Energy",
        "subject": "Daily energy — {{ job_name }}",
        "stage": "live",
        "sheets": ["Summary"],
        "workbooks": ["Energy.xlsx"],
        "recipients": {
            "testing": {"to": ["dev@corp.example.com"], "cc": []},
            "live": {"to": ["boss@corp.example.com"], "cc": ["ops@corp.example.com"]},
        },
    }
    template = "<html><body><p>{{ stage }}</p>{% if is_test %}TEST RUN{% endif %}</body></html>"
    dlg = EmailTemplateDialog(template, "Daily Energy", preview_job=job)
    qtbot.addWidget(dlg)
    assert dlg.preview_production.isChecked()  # opens on the job's own stage

    dlg._preview()
    production = dlg.preview.toPlainText()
    assert "Daily energy — Daily Energy" in production and "[TEST]" not in production
    assert "boss@corp.example.com" in production and "ops@corp.example.com" in production
    assert "Production" in production and "TEST RUN" not in production

    dlg.preview_testing.click()  # one click re-renders as Testing
    testing = dlg.preview.toPlainText()
    assert "[TEST] Daily energy — Daily Energy" in testing
    assert "dev@corp.example.com" in testing and "boss@corp.example.com" not in testing
    assert "TEST RUN" in testing


def test_editor_hands_the_template_preview_this_job(qtbot, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from reportflow.ui.windows import job_editor as je

    seen = {}

    def capture(dlg):
        seen.update(dlg._preview_job)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(je.EmailTemplateDialog, "exec", capture)
    api = FakeApi()
    api.get_config = lambda: {**FakeApi().get_config(), **_groups_config()}
    dlg = je.JobEditorDialog(api, _sample_job_dict())
    qtbot.addWidget(dlg)
    _type(dlg.prod_cc, "Plant leads, boss@corp.example.com")
    dlg.subject.setText("Daily — {{ today }}")
    dlg._edit_template()
    assert seen["name"] == "daily" and seen["subject"] == "Daily — {{ today }}"
    assert seen["stage"] == "testing" and seen["sheets"] == ["Summary"]
    # boss@ is in To already, so Cc does not repeat that address — exactly like the real email.
    assert seen["recipients"]["live"] == {
        "to": ["boss@corp.example.com"],
        "cc": ["ops@corp.example.com", "a@corp.example.com", "b@corp.example.com"],
    }


def test_add_several_workbooks_at_once_and_skip_duplicates(qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows.job_editor import JobEditorDialog

    picked = ["C:/data/Sales.xlsx", "C:/data/Stock.xlsx", "C:/data/Energy.xlsx"]
    monkeypatch.setattr(
        QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: (picked, "Excel"))
    )
    dlg = JobEditorDialog(FakeApi(sheets=["Summary"]))
    qtbot.addWidget(dlg)
    assert dlg.wb_stack.currentWidget() is dlg.empty_zone  # a new job starts empty

    dlg._pick_workbooks()  # one dialog, three files
    assert [wb.path for wb in dlg._workbooks] == picked
    assert dlg.wb_list.count() == 3 and not toasts(dlg)
    assert dlg.wb_stack.currentWidget() is dlg.wb_split

    # Files already in the job (any spelling) are skipped, with one notice naming them.
    picked = ["c:\\DATA\\sales.xlsx", "C:/data/New.xlsx"]
    dlg._pick_workbooks()
    assert [Path(wb.path).name for wb in dlg._workbooks][-1] == "New.xlsx"
    assert len(dlg._workbooks) == 4
    assert any("Already in this job: sales.xlsx" in t for t in toasts(dlg))


def test_browse_refuses_a_workbook_another_tab_has(qtbot):
    """Replace refuses a file another workbook already has, and keeps sheet choices."""
    from PySide6.QtCore import Qt

    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows.job_editor import JobEditorDialog

    dlg = JobEditorDialog(FakeApi(), _sample_job_dict())  # workbook 1: C:/t.xlsx
    qtbot.addWidget(dlg)
    dlg.add_workbooks(["C:/data/Other.xlsx"])
    dlg.replace_workbook(1, "C:\\T.xlsx")
    assert dlg._workbooks[1].path == "C:/data/Other.xlsx"  # unchanged
    assert "T.xlsx is already in this job." in toasts(dlg)

    # Next month's file: same sheets, same choices.
    _sheet_cell(dlg, "Detail", 1).setCheckState(Qt.CheckState.Unchecked)
    dlg.replace_workbook(1, "C:/data/Other_Nov.xlsx")
    assert dlg._workbooks[1].path == "C:/data/Other_Nov.xlsx"
    assert dlg._checked_sheet_names() == ["Summary"]


# -- 0.16: Stop and what a run is doing -------------------------------------------------


def _live_job(phase="running", **live):
    from datetime import datetime, timedelta

    now = datetime.now()
    started = (now - timedelta(minutes=4, seconds=12)).isoformat(timespec="seconds")
    step_since = (now - timedelta(minutes=3, seconds=40)).isoformat(timespec="seconds")
    active = {
        "run_id": "r9",
        "phase": phase,
        "waiting_for": None,
        "step": "Freezing values on 'Problem Points'",
        "step_since": step_since,
        "worker_started_at": started,
        "stop_requested_by": None,
        **live,
    }
    return dict(_sample_job_dict(), last_status="running", last_run_at=started, active=active)


def _card_texts(win):
    from PySide6.QtWidgets import QLabel

    return [w.text() for w in win.jobs_container.findChildren(QLabel)]


def test_a_running_card_shows_its_step_and_a_stop_button(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[_live_job()])
    win = MainWindow(api)
    qtbot.addWidget(win)
    texts = _card_texts(win)
    # The clock may tick between building the job and drawing the card: 3m 40s or 41s.
    assert any(
        t in texts
        for t in (
            "Freezing values on 'Problem Points' · 3m 40s",
            "Freezing values on 'Problem Points' · 3m 41s",
        )
    )
    assert any(t.startswith("running · 4m") for t in texts)
    stop = next(b for b in win.jobs_container.findChildren(QPushButton) if b.text() == "Stop")
    assert stop.property("variant") == "stop"
    assert any(a.text() == "Stop run" for a in _card_menu(win).actions())
    # Stop asks first; Cancel changes nothing, "Stop run" stops it.
    answers = iter(["cancel", "stop"])

    def fake_exec(box):
        wanted = next(answers)
        for button in box.buttons():
            if (wanted == "stop") == (button.text() == "Stop run"):
                box._clicked = button
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._clicked)
    stop.click()
    assert getattr(api, "stopped", []) == []
    win._stop_run(_live_job())
    assert api.stopped == ["r9"]


def test_a_waiting_run_says_why(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    job = _live_job(
        "queued",
        step=None,
        worker_started_at=None,
        waiting_for="same workbook as 'Daily KPI' (Plant.xlsx)",
    )
    win = MainWindow(FakeApi(jobs=[job]))
    qtbot.addWidget(win)
    texts = _card_texts(win)
    assert "Waiting — same workbook as 'Daily KPI' (Plant.xlsx)" in texts
    assert any(t.startswith("waiting ·") for t in texts)


def test_a_stopping_run_cannot_be_stopped_twice(qtbot):
    from PySide6.QtWidgets import QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[_live_job(stop_requested_by="CORP\\me")]))
    qtbot.addWidget(win)
    stop = next(b for b in win.jobs_container.findChildren(QPushButton) if "Stop" in b.text())
    assert stop.text() == "Stopping…" and not stop.isEnabled()
    assert not any(a.text() == "Stop run" for a in _card_menu(win).actions())
    assert any(t.startswith("Stopping — Freezing values") for t in _card_texts(win))


def test_a_running_row_with_no_run_behind_it_does_not_lock_the_card(qtbot):
    from PySide6.QtWidgets import QPushButton

    from reportflow.ui.windows.main_window import MainWindow

    stale = dict(_sample_job_dict(), last_status="running", active=None)
    win = MainWindow(FakeApi(jobs=[stale]))
    qtbot.addWidget(win)
    by_text = {b.text(): b for b in win.jobs_container.findChildren(QPushButton)}
    assert by_text["Run"].isEnabled() and by_text["Build only"].isEnabled()
    assert _card_frames(win)[0].property("edge") == "muted"


def test_the_run_history_can_stop_a_live_run(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.windows.log_view import RunHistoryDialog

    runs = [
        {
            "run_id": "r9",
            "job_name": "daily",
            "status": "running",
            "trigger": "manual",
            "started_at": "2026-11-24T12:26:18",
        }
    ]
    api = FakeApi(runs=runs)
    api.live = {
        "run_id": "r9",
        "phase": "running",
        "step": "Saving out.xlsx",
        "step_since": "2026-11-24T12:30:00",
        "stop_requested_by": None,
    }
    dlg = RunHistoryDialog(api, "daily")
    qtbot.addWidget(dlg)
    dlg.runs.setCurrentRow(0)
    dlg._show_selected()
    assert dlg.stop_button.isVisibleTo(dlg) and "now:" in dlg.details.text()
    assert "Saving out.xlsx" in dlg.details.text()
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    dlg.stop_button.click()
    assert api.stopped == ["r9"]


def test_settings_failure_alerts_are_on_by_default_and_saved_with_the_app_settings(qtbot):
    """0.17: one switch; who gets the alerts is each job's Test recipients."""
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    dlg = SettingsDialog(FakeApi())
    qtbot.addWidget(dlg)
    assert dlg.failure_alerts.isChecked()
    assert "Test recipients" in dlg.failure_alerts.text()
    assert "never" in dlg.failure_alerts.toolTip()
    assert dlg._sections()["app"]["failure_alerts"] is True
    dlg.failure_alerts.setChecked(False)
    assert dlg._sections()["app"]["failure_alerts"] is False

    class Off(FakeApi):
        def get_config(self):
            cfg = super().get_config()
            cfg["app"]["failure_alerts"] = False
            return cfg

    again = SettingsDialog(Off())
    qtbot.addWidget(again)
    assert not again.failure_alerts.isChecked()


def test_email_tab_puts_the_content_first_and_folds_empty_cc_and_bcc(qtbot):
    """0.17: the template was missed below six recipient boxes; Cc/Bcc fold until wanted."""
    from reportflow.ui.windows.job_editor import JobEditorDialog

    job = _sample_job_dict()
    job["prod"] = {"to": ["boss@corp.example.com"], "bcc": ["audit@corp.example.com"]}
    job["test"] = {"to": ["dev@corp.example.com"]}
    dlg = JobEditorDialog(FakeApi(), job)
    qtbot.addWidget(dlg)
    form = dlg._email_form
    order = [form.itemAt(i, form.ItemRole.LabelRole) for i in range(form.rowCount())]
    labels = [item.widget().text() for item in order if item is not None and item.widget()]
    assert labels[:3] == ["Stage", "Subject", "Email content"]
    assert form.isRowVisible(dlg.prod_bcc)  # has someone: open
    assert not form.isRowVisible(dlg.prod_cc) and not form.isRowVisible(dlg.test_cc)
    assert not dlg._fold_links[dlg.prod_cc].isHidden()
    assert dlg._fold_links[dlg.prod_bcc].isHidden()
    dlg._fold_links[dlg.test_cc].click()
    assert form.isRowVisible(dlg.test_cc)
    assert dlg._fold_links[dlg.test_cc].isHidden()
    assert dlg.payload()["test"]["cc"] == []  # folding changes nothing that is saved


def test_the_dashboard_opens_with_focus_on_new_job_not_guide(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    win = MainWindow(FakeApi(jobs=[]))
    qtbot.addWidget(win)
    assert win.focusWidget() is win.new_btn


def test_the_guide_is_in_plain_sight(qtbot, monkeypatch):
    """0.17: a Guide button on the dashboard and "? Help for this tab" in the editor and
    Settings, each opening the guide where it helps."""
    from PySide6.QtWidgets import QDialog

    from reportflow.ui.windows import help_dialog
    from reportflow.ui.windows.job_editor import JobEditorDialog
    from reportflow.ui.windows.main_window import MainWindow
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    opened: list[str | None] = []
    monkeypatch.setattr(
        help_dialog.HelpDialog,
        "__init__",
        lambda self, parent=None, anchor=None: (opened.append(anchor), QDialog.__init__(self))[1],
    )
    monkeypatch.setattr(help_dialog.HelpDialog, "exec", lambda self: 0)
    window = MainWindow(FakeApi())
    qtbot.addWidget(window)
    assert window.guide_btn.text() == "Guide"
    window.guide_btn.click()
    editor = JobEditorDialog(FakeApi(), _sample_job_dict())
    qtbot.addWidget(editor)
    editor.tabs.setCurrentIndex(3)  # Email
    editor.tab_help.click()
    settings = SettingsDialog(FakeApi())
    qtbot.addWidget(settings)
    settings.settings_tabs.setCurrentIndex(2)  # Service account
    settings.tab_help.click()
    assert opened == [None, "email", "pidatalink"]


# -- a settings file the service can't read (0.17.1) ---------------------------------------------

_WRONG = "There is a mistake on line 48: a closing quote is missing."
_COPY = "reportflow.toml.invalid-20261223_060000"
_NEEDS_THE_FILE = {"New Job…", "Import", "Export", "Send logs to support…", "Delete old logs…"}


def _dashboard_text(win) -> str:
    from PySide6.QtWidgets import QLabel

    win.jobs_container.layout().activate()
    labels = win.jobs_container.findChildren(QLabel)
    return "\n".join(w.text() for w in labels if w.parent() is not None)


def _menu_actions(win) -> dict:
    """The menu bar's entries by name. (Not through ``QAction.menu()``: PySide would own the
    menu then, and delete it with the last reference.)"""
    from PySide6.QtWidgets import QMenu

    menus = [m for m in win.menuBar().findChildren(QMenu) if m.title() in ("&File", "&Logs")]
    assert len(menus) == 2
    return {a.text(): a for menu in menus for a in menu.actions() if a.text()}


def test_an_unreadable_settings_file_is_explained_where_the_jobs_were(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[])
    api.config_error = _WRONG
    win = MainWindow(api)
    qtbot.addWidget(win)

    text = _dashboard_text(win)
    for part in (_WRONG, api.config_file, rf"C:\ProgramData\ReportFlow\config\{_COPY}"):
        assert part in text
    assert "No jobs are loaded and nothing runs until it can" in text
    assert "No jobs yet" not in text  # and nobody is told to click + New Job
    assert "can't read its settings file" in win.statusBar().currentMessage()
    everywhere = text + win.statusBar().currentMessage() + win.conn_label.toolTip()
    assert "re-save" not in everywhere  # that advice wiped every job until 0.17.1

    # What can't work is greyed out and says why; the rest stays.
    assert not win.new_btn.isEnabled()
    actions = _menu_actions(win)
    assert {name for name, a in actions.items() if not a.isEnabled()} == _NEEDS_THE_FILE
    for item in (win.new_btn, *(actions[name] for name in _NEEDS_THE_FILE)):
        assert "can't read its settings file" in item.toolTip()

    # Repaired: the jobs are back, and so is everything that was greyed out.
    api.config_error = None
    api._jobs = [_sample_job_dict()]
    win.refresh()
    assert len(win._cards()) == 1 and win.statusBar().currentMessage().startswith("Connected")
    assert win.new_btn.isEnabled() and not win.new_btn.toolTip()
    assert all(a.isEnabled() for a in _menu_actions(win).values())


def _problem_button(win, text: str):
    from PySide6.QtWidgets import QPushButton

    found = [b for b in win.jobs_container.findChildren(QPushButton) if b.text() == text]
    return found[-1] if found else None


def test_open_folder_shows_the_settings_file(qtbot, monkeypatch):
    from reportflow.ui.windows import config_problem
    from reportflow.ui.windows.main_window import MainWindow

    shown = []
    monkeypatch.setattr(config_problem, "reveal", shown.append)
    api = FakeApi(jobs=[])
    api.config_error = _WRONG
    win = MainWindow(api)
    qtbot.addWidget(win)
    _problem_button(win, "Open folder").click()
    assert shown == [api.config_file]


def test_start_with_empty_settings_asks_first_and_names_the_copy(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[])
    api.config_error = _WRONG
    win = MainWindow(api)
    qtbot.addWidget(win)
    questions = []
    answer = "Cancel"

    def fake_exec(box):
        questions.append(f"{box.text()} {box.informativeText()}")
        assert box.defaultButton().text() == "Cancel"
        box._clicked = next(b for b in box.buttons() if b.text() == answer)

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._clicked)

    _problem_button(win, "Start with empty settings…").click()
    assert "All jobs, the email server" in questions[0]
    assert r"C:\ProgramData\ReportFlow\config" in questions[0]
    assert api.started_empty == 0 and not toasts(win)

    answer = "Start with empty settings"
    _problem_button(win, "Start with empty settings…").click()
    assert api.started_empty == 1
    assert any(_COPY in t for t in toasts(win))
    assert "No jobs yet" in _dashboard_text(win) and win.new_btn.isEnabled()


def test_start_with_empty_settings_shows_why_it_was_refused(qtbot, monkeypatch):
    from reportflow.ui.feedback import toasts
    from reportflow.ui.windows import main_window

    api = FakeApi(jobs=[])
    api.config_error = _WRONG
    win = main_window.MainWindow(api)
    qtbot.addWidget(win)

    def repaired_meanwhile():
        api.config_error = None
        api._jobs = [_sample_job_dict()]
        raise ApiError("ReportFlow can read its settings file, so nothing was changed.", 409)

    monkeypatch.setattr(api, "start_with_empty_settings", repaired_meanwhile)
    monkeypatch.setattr(main_window, "confirm_start_empty", lambda *_: True)
    _problem_button(win, "Start with empty settings…").click()
    assert any("so nothing was changed" in t for t in toasts(win))
    assert len(win._cards()) == 1


def test_a_locked_settings_file_only_needs_time(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    api = FakeApi(jobs=[])
    api.config_error, api.config_locked = "Another program has the file open.", True
    win = MainWindow(api)
    qtbot.addWidget(win)
    text = _dashboard_text(win)
    assert "tries again every few seconds" in text and "correct it in Notepad" not in text
    assert "Kept copy" not in text
    assert _problem_button(win, "Start with empty settings…") is None
    assert _problem_button(win, "Open folder") is not None


def test_another_port_in_the_settings_file_is_said_in_the_status_bar(qtbot):
    from reportflow.ui.windows.main_window import MainWindow

    said = "The settings file names another port (9123). Restart the ReportFlow service once."
    api = FakeApi(jobs=[_sample_job_dict()])
    api.config_error, api.restart_needed = _WRONG, None
    win = MainWindow(api)
    qtbot.addWidget(win)
    api.config_error, api.restart_needed = None, said  # repaired
    win.refresh()
    assert win.statusBar().currentMessage() == f"⚠ {said}" and win.conn_label.toolTip() == said
    assert len(win._cards()) == 1 and win.new_btn.isEnabled()  # everything works meanwhile
    api.restart_needed = None
    win.refresh()
    assert win.statusBar().currentMessage().startswith("Connected") and not win.conn_label.toolTip()


def test_settings_are_not_saved_over_a_file_that_cannot_be_read(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    api.config_error = _WRONG
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    save = dlg._save_button_widget
    assert not dlg.config_notice.isHidden() and not save.isEnabled()
    assert "can't read its settings file" in save.toolTip()
    # Repaired while the window is open: it still shows standard values, not the settings.
    api.config_error = None
    save.click()
    dlg.save_shortcut.activated.emit()
    assert api.saved_settings is None

    again = SettingsDialog(api)
    qtbot.addWidget(again)
    assert again.config_notice.isHidden() and again._save_button_widget.isEnabled()
    again._save_button_widget.click()
    assert api.saved_settings is not None


def test_settings_that_could_not_be_loaded_are_never_saved(qtbot):
    """Opened while the service restarts, the window holds standard values. Saved once the
    service was back, they wiped the email server and set every job's time limit to 1 minute."""
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi(connected=False)
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    save = dlg._save_button_widget
    assert not dlg.config_notice.isHidden() and not save.isEnabled()
    assert "couldn't be loaded: service not reachable" in dlg.config_notice.text()
    assert "Close this window and open it again" in save.toolTip()
    api._connected = True
    save.click()
    dlg.save_shortcut.activated.emit()
    dlg._save()
    assert api.saved_settings is None


def test_an_older_service_that_cannot_read_its_file_counts_as_well(qtbot, monkeypatch):
    """0.17.0 (not restarted after the update) has no ``config_problem``. "No jobs yet" and
    + New Job would end in an empty file over every job there."""
    from reportflow.ui.windows.main_window import MainWindow
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi(jobs=[])
    api.config_error = _WRONG
    monkeypatch.setattr(api, "_config_problem", lambda: None)
    win = MainWindow(api)
    qtbot.addWidget(win)
    text = _dashboard_text(win)
    assert "can't read its settings file" in text and "still an older version" in text
    assert "No jobs yet" not in text and not win.new_btn.isEnabled()
    assert _problem_button(win, "Start with empty settings…") is None  # it can't do that yet
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    assert not dlg._save_button_widget.isEnabled()


def test_settings_ask_for_the_state_of_the_file_before_the_settings(qtbot, monkeypatch):
    """The status call makes the service take a repaired file up. Asked the other way round,
    the window held standard values with Save enabled."""
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    calls = []
    for name in ("system_status", "get_config"):
        real = getattr(api, name)
        monkeypatch.setattr(
            api, name, lambda *a, _n=name, _r=real, **k: (calls.append(_n), _r(*a, **k))[1]
        )
    qtbot.addWidget(SettingsDialog(api))
    assert calls[:2] == ["system_status", "get_config"]
