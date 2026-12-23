"""Help → What's new, and its one-time showing after an update (0.16)."""

from __future__ import annotations

from reportflow.ui.feedback import recall, remember
from reportflow.ui.windows import whats_new_dialog
from reportflow.ui.windows.whats_new_dialog import (
    SEEN_KEY,
    WhatsNewDialog,
    base_version,
    load_notes,
    note_versions,
    weekday_note,
)
from reportflow.ui.windows.whats_new_dialog import (
    should_show_after_update as real_should_show,  # the conftest switches it off
)

from .test_ui import FakeApi


def test_base_version_reads_every_spelling():
    for version in ("0.16.0", "0.16.0-beta", "0.16.0b0", "0.16.0+local"):
        assert base_version(version) == "0.16.0"


def test_the_installed_version_is_marked(tmp_path):
    notes = tmp_path / "whats_new.md"
    notes.write_text("# What's new\n\n## 0.16.0\n\n- a\n\n## 0.15.0\n\n- b\n", encoding="utf-8")
    assert "## 0.16.0 — this version\n" in load_notes(notes, installed="0.16.0")
    assert "## 0.16.0 — this version (beta)\n" in load_notes(notes, installed="0.16.0-beta")
    assert "## 0.16.0 — this version (beta)\n" in load_notes(notes, installed="0.16.0b0")
    marked = load_notes(notes, installed="0.15.0")
    assert "## 0.15.0 — this version\n" in marked and "## 0.16.0\n" in marked
    assert note_versions(load_notes(notes, installed="9.9.9")) == ["0.16.0", "0.15.0"]
    assert "missing" in load_notes(tmp_path / "gone.md")


def test_it_shows_once_per_new_version():
    assert recall(SEEN_KEY) is None
    # A fresh install with no jobs: nothing is "new" to someone just starting.
    assert real_should_show(installed="0.16.0", has_jobs=False) is False
    assert recall(SEEN_KEY) == "0.16.0"
    assert real_should_show(installed="0.16.0", has_jobs=True) is False  # already seen
    # The next update shows once, betas included.
    assert real_should_show(installed="0.17.0-beta", has_jobs=False) is True
    assert real_should_show(installed="0.17.0-beta", has_jobs=False) is False


def test_an_update_from_before_0_16_shows_it():
    """Nothing recorded yet, but there are jobs: this install was in use before 0.16."""
    assert real_should_show(installed="0.16.0", has_jobs=True) is True
    assert recall(SEEN_KEY) == "0.16.0"


def test_the_window_shows_the_bundled_notes(qtbot):
    dialog = WhatsNewDialog()
    qtbot.addWidget(dialog)
    text = dialog.browser.toPlainText()
    assert "What's new in ReportFlow" in text
    assert "Stop a running job." in text
    assert note_versions(whats_new_dialog.NOTES_PATH.read_text(encoding="utf-8"))[0] in text


def test_help_menu_and_about_open_it(qtbot, monkeypatch):
    from reportflow.ui.windows.about_dialog import AboutDialog
    from reportflow.ui.windows.main_window import MainWindow

    opened = []
    monkeypatch.setattr(WhatsNewDialog, "exec", lambda self: opened.append(self) or 0)
    window = MainWindow(FakeApi())
    qtbot.addWidget(window)
    from PySide6.QtGui import QAction

    action = next(a for a in window.findChildren(QAction) if a.text() == "What's new")
    action.trigger()
    assert len(opened) == 1
    about = AboutDialog(window, on_whats_new=window._open_whats_new)
    qtbot.addWidget(about)
    from reportflow.ui.kit import Button

    button = next(b for b in about.findChildren(Button) if b.text() == "What's new")
    button.click()
    assert len(opened) == 2


def test_it_opens_by_itself_after_an_update(qtbot, monkeypatch):
    from reportflow.ui.windows.main_window import MainWindow

    calls = []

    def after_update(**kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(whats_new_dialog, "should_show_after_update", after_update)
    window = MainWindow(FakeApi())
    qtbot.addWidget(window)
    window._whats_new_after_update()
    dialog = window.findChild(WhatsNewDialog)
    assert dialog is not None and dialog.isVisible()
    assert calls == [{"has_jobs": window._job_count > 0}]
    dialog.close()


def _opened_after_update(qtbot, monkeypatch, api, *, seen):
    """What the window that opens by itself says, updated from version ``seen``."""
    from reportflow.ui.windows.main_window import MainWindow

    monkeypatch.setattr(whats_new_dialog, "should_show_after_update", lambda **_k: True)
    remember(SEEN_KEY, seen)
    window = MainWindow(api)
    qtbot.addWidget(window)
    window._whats_new_after_update()
    dialog = window.findChild(WhatsNewDialog)
    text = dialog.browser.toPlainText() if dialog else None
    if dialog:
        dialog.close()
    window.close()
    remember(SEEN_KEY, None)
    return text


def test_an_update_names_the_jobs_whose_weekday_numbers_moved(qtbot, monkeypatch):
    """0.17.1 made 0 Sunday. A job whose numbers had been set to fit 0.17.0 changes its days:
    its owner must hear it from the app, by the job's name."""
    from .test_ui import _sample_job_dict

    def job(name, *crons):
        return dict(_sample_job_dict(), name=name, schedule_crons=list(crons))

    odd = "Boiler *2* <b>_x_</b> [a](b)"  # a name is text, whatever Markdown makes of it
    jobs = [job("Weekday report", "0 6 * * 0-4"), job(odd, "0 6 * * *", "0 7 1-7 * 1")]
    jobs += [job("Named days", "0 6 * * MON-FRI"), job("Every day", "0 6 * * 0-6")]
    text = _opened_after_update(qtbot, monkeypatch, FakeApi(jobs=jobs), seen="0.17.0")
    first, rest = text.split("Not the days you want?")
    assert "What's new in ReportFlow\nCheck the days of these jobs\n" in first
    assert "Weekday report: Mon, Tue, Wed, Thu, Sun (0 6 * * 0-4)" in first
    assert f"{odd}: Mon (0 7 1-7 * 1)" in first
    assert "Named days" not in first and "Every day" not in first
    assert "Stop a running job." in rest  # the notes follow, whole

    plain = _opened_after_update(qtbot, monkeypatch, FakeApi(jobs=jobs[2:]), seen="0.17.0")
    assert "Check the days" not in plain and "Stop a running job." in plain
    later = _opened_after_update(qtbot, monkeypatch, FakeApi(jobs=jobs), seen="0.17.1")
    assert "Check the days" not in later


def test_the_jobs_to_check_depend_on_the_version_before():
    jobs = [{"name": "a", "schedule_crons": ["0 6 * * 1"]}]
    for before in (None, "0.16.0", "0.17.0"):  # None: an update from before 0.16
        assert "**a**: Mon (`0 6 * * 1`)" in weekday_note(jobs, seen=before)
    for since in ("0.17.1", "0.17.10", "0.18.0", "1.0"):
        assert weekday_note(jobs, seen=since) == ""


def test_schedules_that_no_longer_run_are_named_too():
    """ReportFlow 0.17.0 took "MON-" for Monday. Now the job just doesn't come."""
    from reportflow.core import cron

    rules = ["0 6 * * MON-", "0 6 * * *"]
    job = {"name": "Weekly *A*", "schedule_crons": rules, "schedule_problems": cron.problems(rules)}
    note = weekday_note([job], seen="0.17.0")
    assert note.count("- **") == 1 and "These schedules don't run" in note
    assert "MON" in note and "Check the days" not in note
    dialog = WhatsNewDialog(note=note)
    text = dialog.browser.toPlainText()
    assert "Weekly *A*: " in text and cron.problems(rules)[0] in text
    assert weekday_note([job], seen="0.17.1") == ""


def test_the_jobs_to_check_are_not_lost_when_the_service_is_slow(qtbot, monkeypatch):
    """The window opens once: without the job list it waits for the next start."""
    from reportflow.ui.api_client import ApiError

    class Slow(FakeApi):
        calls = 0

        def list_jobs(self):
            self.calls += 1
            if self.calls > 1:  # the dashboard has its jobs, this one times out
                raise ApiError("timed out")
            return super().list_jobs()

    shown = []
    monkeypatch.setattr(
        whats_new_dialog, "should_show_after_update", lambda **_k: shown.append(1) or True
    )
    from reportflow.ui.windows.main_window import MainWindow

    window = MainWindow(Slow())
    qtbot.addWidget(window)
    window._whats_new_after_update()
    assert window.findChild(WhatsNewDialog) is None
    assert shown == []  # not asked, so not recorded as seen
    window.close()


def test_the_jobs_to_check_are_not_lost_while_the_settings_file_is_damaged(qtbot, monkeypatch):
    """The service then answers with no jobs at all, which is not an error."""
    from reportflow.ui.windows.main_window import MainWindow

    shown = []
    monkeypatch.setattr(
        whats_new_dialog, "should_show_after_update", lambda **_k: shown.append(1) or True
    )
    api = FakeApi()
    api.config_error = "There is a mistake just above line 3."
    window = MainWindow(api)
    qtbot.addWidget(window)
    window._whats_new_after_update()
    assert window.findChild(WhatsNewDialog) is None and shown == []
    window.close()


def test_without_the_service_it_waits_for_the_next_start(qtbot, monkeypatch):
    from reportflow.ui.windows.main_window import MainWindow

    window = MainWindow(FakeApi())
    qtbot.addWidget(window)
    window._connected = False
    monkeypatch.setattr(whats_new_dialog, "should_show_after_update", real_should_show)
    window._whats_new_after_update()
    assert window.findChild(WhatsNewDialog) is None
    assert recall(SEEN_KEY) is None  # nothing recorded: it can still show next time
    remember(SEEN_KEY, None)


def test_a_window_closed_early_never_pops_it_up_later(qtbot, monkeypatch):
    """A closed window's pending check fired during later tests and left a modal What's new
    over them (the flaky re-read test in test_workbooks.py)."""
    from reportflow.ui.windows.main_window import MainWindow

    monkeypatch.setattr(whats_new_dialog, "should_show_after_update", lambda **_k: True)
    window = MainWindow(FakeApi())
    qtbot.addWidget(window)
    assert window._whats_new_timer.isActive()
    window.close()
    assert not window._whats_new_timer.isActive()
    qtbot.wait(900)
    assert window.findChild(WhatsNewDialog) is None
