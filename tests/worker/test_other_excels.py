"""A run closes only the Excel it started (0.17.1).

xlwings ends every EXCEL.EXE whose window it can't see, each time an Excel is closed and once
more when Python exits. From the service that was a parallel run's Excel that was just
starting, and the Excel of everybody else logged on to the server. The worker switches that
off, and looks after the leftovers of its own failed starts itself."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from xlwings import _xlwindows

from reportflow.core.ipc import ProcessRef, RunStatus, read_progress
from reportflow.core.procs import kill_verified
from reportflow.worker import excel, progress
from reportflow.worker.excel import ExcelJobError, ExcelRun
from reportflow.worker.progress import Progress

# -- xlwings' own clean-up ----------------------------------------------------------------


def test_xlwings_clean_up_is_switched_off():
    assert _xlwindows.Apps.cleanup is excel._leave_other_excels_alone


def test_closing_an_excel_ends_no_other_process(monkeypatch):
    """Through xlwings' real code: a new xlwings that cleans up in another way fails here."""
    commands: list[object] = []
    killed: list[int] = []

    def run(command, **_):
        commands.append(command)
        return SimpleNamespace(stdout="\n\n\nEXCEL.EXE 4321 Services 0 90,000 K")

    monkeypatch.setattr(_xlwindows.subprocess, "run", run)
    monkeypatch.setattr(_xlwindows.win32api, "OpenProcess", lambda access, inherit, pid: pid)
    monkeypatch.setattr(_xlwindows.win32api, "TerminateProcess", lambda h, code: killed.append(h))
    monkeypatch.setattr(_xlwindows.win32api, "CloseHandle", lambda h: None)
    app = object.__new__(_xlwindows.App)
    app._xl = SimpleNamespace(DisplayAlerts=True, Quit=lambda: None)
    app._pid = 1234
    app.quit()
    app.kill()
    _xlwindows.cleanup()  # what runs when Python exits
    assert commands == []
    assert killed == [1234]


# -- leftovers of a failed start ----------------------------------------------------------

PERSON, OLDER, OTHER_USER, OTHER_SESSION, OURS, KEPT = 11, 22, 33, 44, 55, 66


@pytest.fixture
def excels(monkeypatch):
    """Everyone's Excel on one server while a run starts its own. Returns what was closed."""
    me = ("logon-1", 0)
    logons = {
        PERSON: me,
        OLDER: me,
        OTHER_USER: ("logon-2", 0),
        OTHER_SESSION: ("logon-1", 2),
        OURS: me,
        KEPT: me,
        os.getpid(): me,
    }
    closed: list[int] = []
    everyone = {OLDER: 50.0, PERSON: 101.0, OTHER_USER: 102.0, OTHER_SESSION: 103.0}
    everyone |= {OURS: 104.0, KEPT: 105.0}
    monkeypatch.setattr(excel, "_excel_pids", lambda: dict(everyone))
    monkeypatch.setattr(excel, "_started_by_a_program", lambda pid: pid != PERSON)
    monkeypatch.setattr(excel, "_logon", logons.get)
    monkeypatch.setattr(excel, "_is_excel", lambda pid: pid in everyone)
    monkeypatch.setattr(excel, "_another_run_starts_unlocked", lambda: False)
    monkeypatch.setattr(excel.time, "sleep", lambda _: None)
    monkeypatch.setattr(ExcelRun, "_reap_pid", staticmethod(closed.append))
    return SimpleNamespace(closed=closed, logons=logons)


def _starting_run() -> ExcelRun:
    run = ExcelRun()
    run._owns_start = True
    run._excels_before = {OLDER: 50.0}
    return run


def _starts(monkeypatch, *results) -> None:
    outcomes = iter(results)

    def app(**_):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(excel.xw, "App", app)


GOT_ONE = SimpleNamespace(pid=KEPT)
FAILED = RuntimeError(-2146959355, "Server execution failed")


def test_only_what_a_failed_start_left_is_closed(excels, monkeypatch):
    _starts(monkeypatch, FAILED, GOT_ONE)
    assert _starting_run()._create_app_with_retry() is GOT_ONE
    assert excels.closed == [OURS]


def test_a_start_that_never_works_leaves_nothing_behind(excels, monkeypatch):
    _starts(monkeypatch, *[FAILED] * 4)
    with pytest.raises(ExcelJobError, match="could not start Excel"):
        _starting_run()._create_app_with_retry()
    assert excels.closed == [OURS, KEPT]  # none was kept: both are this run's


def test_a_refused_start_leaves_nothing_behind(excels, monkeypatch):
    _starts(monkeypatch, RuntimeError(-2147024891, "Access is denied"))
    with pytest.raises(ExcelJobError, match="access denied"):
        _starting_run()._create_app_with_retry()
    assert excels.closed == [OURS, KEPT]


def test_a_normal_start_never_even_looks(excels, monkeypatch):
    monkeypatch.setattr(excel, "_excel_pids", lambda: pytest.fail("looked for leftovers"))
    _starts(monkeypatch, GOT_ONE)
    assert _starting_run()._create_app_with_retry() is GOT_ONE


def test_nothing_is_closed_while_another_run_may_be_starting_excel(excels, monkeypatch):
    _starts(monkeypatch, *[FAILED] * 12)
    without_the_lock = _starting_run()
    without_the_lock._owns_start = False
    with pytest.raises(ExcelJobError):
        without_the_lock._create_app_with_retry()
    monkeypatch.setattr(excel, "_another_run_starts_unlocked", lambda: True)
    with pytest.raises(ExcelJobError):
        _starting_run()._create_app_with_retry()
    assert excels.closed == []


def test_nothing_is_closed_when_it_is_unclear_whose_it_is(excels, monkeypatch):
    _starts(monkeypatch, FAILED, SimpleNamespace(pid=-1491794384))  # which one did we get?
    _starting_run()._create_app_with_retry()
    excels.logons.clear()  # Windows won't say who runs what
    _starts(monkeypatch, *[FAILED] * 4)
    with pytest.raises(ExcelJobError):
        _starting_run()._create_app_with_retry()
    assert excels.closed == []


def test_a_process_started_for_a_program_and_its_logon_are_recognised():
    def python(*switches):
        code = "import sys; print(flush=True); sys.stdin.read()"
        return subprocess.Popen(
            [sys.executable, "-c", code, *switches],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    for switches, expected in ((["/automation", "-Embedding"], True), (["report.xlsx"], False)):
        with python(*switches) as process:
            assert process.stdout is not None
            process.stdout.readline()
            assert excel._started_by_a_program(process.pid) is expected
            assert excel._logon(process.pid) == excel._logon(os.getpid()) is not None
            process.communicate()
    assert excel._logon(4) != excel._logon(os.getpid())  # Windows itself
    assert excel._logon(2**30) is None
    assert not excel._started_by_a_program(2**30)


def test_a_run_that_gives_up_on_the_lock_says_so(monkeypatch):
    """With real Windows objects: the marker is there exactly while that run has its Excel."""
    monkeypatch.setattr(excel, "_STARTUP_MUTEX_NAME", f"ReportFlowTest{os.getpid()}")
    monkeypatch.setattr(excel, "_UNLOCKED_START_NAME", f"ReportFlowTestUnlocked{os.getpid()}")
    monkeypatch.setattr(excel, "_STARTUP_WAIT_MS", 50)
    held, done = threading.Event(), threading.Event()
    first = ExcelRun()

    def hold():
        first._acquire_startup_lock()
        held.set()
        done.wait(10)
        first._release_startup_lock()

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        assert first._owns_start
        assert not excel._another_run_starts_unlocked()
        second = ExcelRun()
        second._acquire_startup_lock()
        assert not second._owns_start
        assert excel._another_run_starts_unlocked()
        second._release_startup_lock()
        assert excel._another_run_starts_unlocked()  # its Excel is still running
        del second
        assert not excel._another_run_starts_unlocked()
    finally:
        done.set()
        holder.join()
    assert not first._owns_start


# -- a worker ended while Excel starts ----------------------------------------------------


def test_a_starting_excel_is_on_record_before_the_run_has_it(tmp_path, excels, monkeypatch):
    monkeypatch.setattr(excel, "_START_WATCH_SECONDS", 0.01)
    monkeypatch.setattr(
        progress, "process_ref", lambda pid=0: ProcessRef(pid=pid, create_time=1, image="excel.exe")
    )
    run = _starting_run()
    run.progress = Progress("r", tmp_path / "result.json")
    run.progress.add_excel(7)  # of an earlier try of this run

    def on_record() -> list[int]:
        found = read_progress(run.progress.path)
        return [ref.pid for ref in found.excels] if found else []

    with run._noting_new_excels():
        waiting = threading.Event()
        for _ in range(500):
            if on_record() == [7, OURS, KEPT]:
                break
            waiting.wait(0.01)
        assert on_record() == [7, OURS, KEPT]
        run.excel_pid = KEPT
    assert on_record() == [7, KEPT]  # the other one was not this run's after all
    assert not any(t.name == "excel-start" for t in threading.enumerate())


# -- real Excel ---------------------------------------------------------------------------

# Excel is there, but the call that starts it doesn't come back: the run has no handle to it.
_WORKER_THAT_STARTS_EXCEL = """
import sys, time
from pathlib import Path
from reportflow.worker.excel import ExcelRun
from reportflow.worker.progress import Progress
start = ExcelRun._create_app_with_retry
def never_comes_back(run):
    app = start(run)
    print(app.pid, flush=True)
    time.sleep(300)
ExcelRun._create_app_with_retry = never_comes_back
ExcelRun(progress=Progress("r", Path(sys.argv[1]))).__enter__()
"""


@pytest.mark.excel
@pytest.mark.skipif(
    not os.environ.get("REPORTFLOW_TEST_ENDS_EXCEL"),
    reason="ends Excel while it starts, and Excel then switches off the add-ins of whoever runs "
    "this (File > Options > Add-ins > Manage: Disabled Items). To run it, set "
    "REPORTFLOW_TEST_ENDS_EXCEL=1 and look there afterwards.",
)
def test_a_worker_ended_while_excel_starts_leaves_no_excel(tmp_path):
    from .test_worker_excel import _excel_pids

    before = _excel_pids()
    worker = subprocess.Popen(
        [sys.executable, "-c", _WORKER_THAT_STARTS_EXCEL, str(tmp_path / "result.json")],
        stdout=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert worker.stdout is not None
    pid = int(worker.stdout.readline() or 0)  # nothing: the worker failed
    try:
        found = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (found and found.excels):
            time.sleep(0.05)
            found = read_progress(tmp_path / "progress.json")
        family = [*psutil.Process(worker.pid).children(recursive=True), psutil.Process(worker.pid)]
        for process in family:  # a venv's python is a launcher with the real one below it
            process.kill()
        worker.communicate(timeout=10)
        assert found is not None
        assert [ref.pid for ref in found.excels] == [pid]
        for ref in found.excels:  # what the service does after a Stop
            assert kill_verified(ref, images={"excel.exe"})
        assert not (_excel_pids() - before)
    finally:  # the test failed: don't leave this Excel behind
        if pid in _excel_pids():
            psutil.Process(pid).kill()


@pytest.mark.excel
def test_another_persons_excel_survives_a_run(tmp_path):
    """Someone else's Excel with unsaved work. A second desktop stands in for the other
    person's session: as there, its windows can't be seen from here."""
    import openpyxl
    import win32gui
    import win32process
    import win32service

    from reportflow.worker.runner import run_job

    from .test_worker_excel import _request

    # A new name each time: Excel asks before it opens a file it was ended with (last run).
    theirs = tmp_path / f"their work {time.time_ns()}.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active["A1"] = "=NOW()"  # recalculated when it is opened, so never "saved"
    workbook.save(theirs)
    installed = (
        Path(os.environ[root]) / r"Microsoft Office\root\Office16\EXCEL.EXE"
        for root in ("ProgramFiles", "ProgramFiles(x86)")
    )
    program = next(path for path in installed if path.exists())
    name = f"reportflow-test-{os.getpid()}"
    desktop = win32service.CreateDesktop(name, 0, 0x10000000, None)  # GENERIC_ALL
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = f"winsta0\\{name}"
    # /safe: without add-ins. This Excel is killed at the end, and Excel blames that on the add-ins
    # it had loaded: PI DataLink was switched off for whoever ran this test.
    pid = win32process.CreateProcess(
        None, f'"{program}" /safe "{theirs}"', None, None, False, 0, None, None, startup
    )[2]

    def their_workbook_is_open() -> bool:
        try:
            windows = desktop.EnumDesktopWindows()
        except win32service.error:  # no window yet
            return False
        for window in windows:
            with contextlib.suppress(win32gui.error):  # it closed in the meantime
                if "their work" in win32gui.GetWindowText(window):
                    return True
        return False

    try:
        deadline = time.monotonic() + 60
        while not their_workbook_is_open() and time.monotonic() < deadline:
            time.sleep(0.25)
        assert their_workbook_is_open()
        result = run_job(_request(tmp_path, ["Summary"]))
        assert result.status is RunStatus.SUCCESS, result.message
        assert result.excel_pid != pid
        assert their_workbook_is_open(), "the run closed somebody else's Excel"
    finally:
        if psutil.pid_exists(pid) and psutil.Process(pid).name().lower() == "excel.exe":
            psutil.Process(pid).kill()
        desktop.CloseDesktop()
