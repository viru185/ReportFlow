"""xlwings/COM automation for a single job run, with guaranteed teardown.

Reliability is the whole point of this module:

* A dedicated, hidden, isolated Excel instance is created per run; its PID is captured
  immediately so we can reap it no matter what goes wrong.
* Teardown runs in ``__exit__`` for every exit path: close books -> ``app.quit()`` -> end the
  recorded PID if it is still there. Each step is isolated so one failing step cannot skip
  the others. This is what prevents ghost ``EXCEL.EXE``.
* The workbook template owns all print layout — we never touch PageSetup; each sheet is
  exported by Excel itself, which honors the sheet's stored print settings.
* Only the Excel this run started is ever closed (see ``_leave_other_excels_alone``).
"""

from __future__ import annotations

import gc
import os
import re
import stat
import threading
import time
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

import psutil
import pythoncom
import win32api
import win32con
import win32event
import win32security
import xlwings as xw
from loguru import logger

from reportflow.worker.diagnostics import VstoDiagnostics, redact_diagnostic_text, windows_identity
from reportflow.worker.freeze import freeze_sheet
from reportflow.worker.progress import Progress


def _leave_other_excels_alone() -> None:
    """Stands in for xlwings' ``Apps.cleanup``, which ends every EXCEL.EXE whose window it
    can't see — after every quit()/kill() and again when Python exits. From a service that is
    a parallel run's Excel that is still starting, and the Excel of everyone else logged on to
    the server, unsaved work included. A run closes only its own Excel, by its process id."""


try:
    from xlwings import _xlwindows

    _xlwindows.Apps.cleanup = staticmethod(  # type: ignore[method-assign]
        _leave_other_excels_alone
    )
except (ImportError, AttributeError) as e:  # another xlwings: test_other_excels.py notices
    logger.warning("Could not switch off xlwings' Excel clean-up: {}", e)

# Excel COM constants (avoid importing the type library).
_XL_CALC_DONE = 0  # xlDone
_XL_CALC_MANUAL = -4135  # xlCalculationManual
_CALC_POLL_SECONDS = 0.15

# Error-cell detection (Range.SpecialCells).
_XL_CELLTYPE_CONSTANTS = 2  # xlCellTypeConstants
_XL_CELLTYPE_FORMULAS = -4123  # xlCellTypeFormulas
_XL_ERRORS = 16  # xlErrors
_NO_CELLS_FOUND_HRESULT = -2146827284  # 0x800A03EC — SpecialCells matched nothing
_ERROR_SAMPLE_LIMIT = 200  # cap cells scanned when collecting distinct error texts

_XL_SHEET_HIDDEN = 0  # xlSheetHidden — recipients can unhide it
_XL_SHEET_VERY_HIDDEN = 2  # xlSheetVeryHidden — only VBA can unhide it
_XL_TYPE_PDF = 0  # xlTypePDF
_XL_QUALITY_STANDARD = 0  # xlQualityStandard

# Adaptive settle: keep recalculating until every selected sheet's populated-cell count is
# unchanged AND at least back to its opening baseline (the template's cached values). PI
# archive pulls (PINCompDat & co.) routinely exceed small budgets, so a still-lagging sheet
# earns ONE bounded grace extension before we give up and warn.
_SETTLE_STEP_SECONDS = 4.0
_SETTLE_STABLE_ROUNDS = 2
_SETTLE_GRACE_SECONDS = 30.0

# Launching several Excel instances at the exact same moment races the COM/DCOM
# registration and yields "RPC server is unavailable". We serialize only the brief
# startup+open across worker processes with a named mutex, and retry the create a few
# times. Everything after open still runs fully in parallel.
#
# The name is session-local (unqualified), NOT "Global\\": a Global object needs
# SeCreateGlobalPrivilege which a normal user lacks. All workers the Service launches share
# session 0, and interactive dev runs share the interactive session, so a per-session mutex
# serializes exactly the processes that would otherwise collide.
_STARTUP_MUTEX_NAME = "ReportFlowExcelStartup"
_STARTUP_WAIT_MS = 120_000
_APP_START_ATTEMPTS = 4
_APP_START_BACKOFF_SECONDS = 0.75

# Held by a run that waited too long for the mutex and starts Excel without it: until it is
# done, a new EXCEL.EXE may be that run's.
_UNLOCKED_START_NAME = "ReportFlowExcelStartupUnlocked"
_START_WATCH_SECONDS = 0.5
_AUTOMATION_SWITCHES = frozenset({"/automation", "/embedding", "-embedding"})


class ExcelJobError(RuntimeError):
    """A DETERMINISTIC run failure (bad path, missing sheet). Not worth retrying."""


# HRESULTs that mean "Excel/COM was transiently unavailable" — safe to retry a fresh session.
_TRANSIENT_HRESULTS = frozenset(
    {
        -2147023174,  # 0x800706BA RPC_S_SERVER_UNAVAILABLE
        -2147023170,  # 0x800706BE RPC_S_CALL_FAILED
        -2146959355,  # 0x80080005 CO_E_SERVER_EXEC_FAILURE ("Server execution failed")
        -2147417846,  # 0x8001010A RPC_E_SERVERCALL_RETRYLATER
        -2147418111,  # 0x80010001 RPC_E_CALL_REJECTED
        -2147023169,  # 0x800706BF RPC_S_CALL_FAILED_DNE
    }
)


def is_transient_com_error(exc: BaseException) -> bool:
    """True if ``exc`` looks like a transient Excel/COM activation failure worth retrying.

    Deterministic :class:`ExcelJobError` (missing sheet/template) is never transient.
    """
    if isinstance(exc, ExcelJobError):
        return False
    hresult = getattr(exc, "args", [None])
    if hresult and isinstance(hresult[0], int) and hresult[0] in _TRANSIENT_HRESULTS:
        return True
    text = str(exc).lower()
    return (
        "rpc server is unavailable" in text
        or "server execution failed" in text
        or ("remote procedure call failed" in text)
    )


def _has_any_value(values: object) -> bool:
    """True when a used-range payload contains at least one non-empty cell value."""
    if values is None:
        return False
    if isinstance(values, list):
        return any(_has_any_value(v) for v in values)
    if isinstance(values, str):
        return bool(values.strip())
    return True  # numbers, datetimes, bools — real data


# Office MsoShapeType values that are report content: a chart, a group (which can hold
# charts), a picture (linked or not), an SVG graphic. Buttons, form controls, comments and
# lines are not — a sheet with only a "Refresh" button and no data is still empty.
_CONTENT_SHAPES = {3: "chart", 6: "group", 11: "picture", 13: "picture", 28: "graphic"}


def _drawn_content(sheet_api: Any) -> list[str]:
    """What a worksheet shows besides cell values: ["chart", "chart", "picture"]. A sheet of
    charts only (a "GRAPHS" sheet, field, Dec 2026) has no cells at all but is not empty.
    Best effort: an unreadable shape list counts as nothing."""
    found: list[str] = []
    try:
        shapes = sheet_api.Shapes
        for i in range(1, int(shapes.Count) + 1):
            kind = _CONTENT_SHAPES.get(int(shapes.Item(i).Type))
            if kind:
                found.append(kind)
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not read the shapes of a sheet: {}", e)
    return found


def _excel_pids() -> dict[int, float]:
    """Every running EXCEL.EXE: {pid: create time} (other users' too — names are readable)."""
    found: dict[int, float] = {}
    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").lower() != "excel.exe":
            continue
        try:
            # Asked for Excel only: for other accounts' processes Windows takes about 40 ms
            # each — 20 s for the whole list on a busy PC, before every run.
            found[proc.pid] = float(proc.create_time())
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, TypeError, ValueError):
            found[proc.pid] = 0.0
    return found


def _started_by_a_program(pid: int) -> bool:
    """True when Windows started this Excel for a program (COM) — a person's has no such switch."""
    try:
        return any(a.lower() in _AUTOMATION_SWITCHES for a in psutil.Process(pid).cmdline()[1:])
    except (psutil.Error, OSError):
        return False


def _logon(pid: int) -> tuple[Any, Any] | None:
    """Who runs a process: its logon and its Windows session. Finer than the user name — a
    scheduled task of the same account has a logon of its own. None when it can't be read."""
    try:
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
        stats = win32security.GetTokenInformation(token, win32security.TokenStatistics)
        session = win32security.GetTokenInformation(token, win32security.TokenSessionId)
        return stats["AuthenticationId"], session
    except Exception:  # noqa: BLE001 — another user's process, or it just ended
        return None


def _another_run_starts_unlocked() -> bool:
    """True while a run that didn't get the startup mutex has its Excel (see the name)."""
    try:
        return bool(win32event.OpenEvent(win32con.SYNCHRONIZE, False, _UNLOCKED_START_NAME))
    except Exception:  # noqa: BLE001 — no such event: nobody does
        return False


def _is_excel(pid: int | None) -> bool:
    """True when ``pid`` is a live EXCEL.EXE (False for None, 0, negative or another program)."""
    if not pid or pid <= 0:
        return False
    try:
        return (psutil.Process(pid).name() or "").lower() == "excel.exe"
    except (psutil.Error, ValueError, OverflowError):
        return False


def _count_values(values: object) -> int:
    """Count non-empty cells in a used-range payload — the 'populated' signature used to
    detect when async add-in data (PI DataLink) has stopped arriving."""
    if values is None:
        return 0
    if isinstance(values, list):
        return sum(_count_values(v) for v in values)
    if isinstance(values, str):
        return 1 if values.strip() else 0
    return 1  # numbers, datetimes, bools — real data


# Excel's tabs: ``book.sheets`` (xlwings) knows the worksheets only. A chart on its own tab (a
# chart sheet) and the old macro/dialog sheets are in ``Workbook.Sheets`` as well.


def tab_names(book: xw.Book) -> list[str]:
    """Every tab of the workbook, in order: worksheets, chart tabs and the rest."""
    return [str(tab.Name) for tab in book.api.Sheets]


def _tab(book: xw.Book, name: str) -> Any:
    """A tab of any kind, by name (the COM object)."""
    return book.api.Sheets.Item(name)


def _sheets_in_formula(formula: str, sheet_names: Iterable[str]) -> list[str]:
    """Which sheets a chart series reads from: ``=SERIES(,'My data'!$A$1:$A$9,…)``."""
    found = []
    for name in sheet_names:
        quoted = "'" + name.replace("'", "''") + "'"
        if re.search(rf"[(,](?:{re.escape(name)}|{re.escape(quoted)})!", formula):
            found.append(name)
    return found


def _chart_sources(chart: Any, sheet_names: list[str]) -> list[str]:
    """The worksheets a chart tab draws from (best effort: some chart types don't say)."""
    found: dict[str, None] = {}
    try:
        for series in chart.SeriesCollection():
            try:
                formula = str(series.Formula)
            except Exception:  # noqa: BLE001
                continue
            found.update(dict.fromkeys(_sheets_in_formula(formula, sheet_names)))
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not read what a chart tab draws from: {}", e)
    return list(found)


def _is_pivot_chart(chart: Any) -> bool:
    """True for the chart of a pivot table. When its pivot sheet goes, Excel turns it into fixed
    values: unlike any other chart it stays right without its data."""
    try:
        return chart.PivotLayout is not None
    except Exception:  # noqa: BLE001 — a macro or dialog sheet
        return False


def _brings_data(sheet: xw.Sheet) -> Literal["no", "maybe", "yes"]:
    """Could this worksheet, which shows no value yet, still bring data? "no": it has no
    formula, query or table, so it may stay without values (charts only, a cover picture).
    "maybe": only formulas, and they showed nothing when the workbook was saved either.
    Anything that can't be read counts as "yes"."""
    try:
        api = sheet.api
        if (
            _has_any_value(sheet.used_range.value)
            or int(api.QueryTables.Count)  # "remove data before saving" leaves it blank
            or int(api.ListObjects.Count)
        ):
            return "yes"
        return "no" if api.UsedRange.HasFormula is False else "maybe"  # None: some cells have one
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not tell whether a sheet can bring data: {}", e)
        return "yes"


def _ungroup_tabs(book: xw.Book, keep: str) -> None:
    """Leave one tab selected: ``keep``, a visible one. A workbook saved with several tabs
    selected together prints all of them for each one, so a PDF would show sheets nobody ticked.
    Not simply the first selected one: hidden tabs can be selected too, and Excel refuses those."""
    for window in book.api.Windows:
        if int(window.SelectedSheets.Count) < 2:
            continue
        hidden = not window.Visible
        if hidden:  # selecting in a hidden window fails, and can crash Excel
            window.Visible = True
        window.Activate()
        _tab(book, keep).Select(True)  # in the active window
        if hidden:
            window.Visible = False
        logger.info("Ungrouped the selected tabs before the PDF export")


def _count_values_by_sheet(book: xw.Book, sheet_names: list[str]) -> dict[str, int]:
    """Populated cells per selected sheet (best-effort; a COM read error counts 0).

    Per-sheet, not summed: a fast sheet's large stable count must never mask a slow
    sheet whose async spill is still empty (the Equipment/Sensor field bug).
    """
    counts: dict[str, int] = {}
    for name in sheet_names:
        try:
            counts[name] = _count_values(book.sheets[name].used_range.value)
        except Exception as e:  # noqa: BLE001 — a transient read must not abort settling
            logger.debug("Could not read used range of {!r} for settle signature: {}", name, e)
            counts[name] = 0
    return counts


def _settle_verdict(
    counts: dict[str, int],
    prev: dict[str, int] | None,
    baselines: dict[str, int],
    stable_rounds: int,
) -> tuple[int, list[str]]:
    """Pure settle predicate: ``(new_stable_rounds, lagging_sheets)``.

    A round is stable only when EVERY sheet's populated count is exactly unchanged. A
    decrease is a dynamic-array spill collapsed mid-recalc — instability, never
    convergence (the old ``sig <= prev`` check froze half-loaded sheets). Sheets still
    below their opening baseline (the template's cached values) are "lagging": async data
    has not caught back up to what the workbook held when it was opened.
    """
    lagging = [n for n, c in counts.items() if c < baselines.get(n, 0)]
    if prev is None or any(counts[n] != prev.get(n, -1) for n in counts):
        return 0, lagging
    return stable_rounds + 1, lagging


def format_error_cell_message(
    findings: dict[str, tuple[int, list[str]]], failed_addins: list[str], account: str
) -> str:
    """Build the failure message for sheets that contain Excel error cells.

    Pure (no COM) so it is unit-testable. ``#NAME?`` gets the pointed add-in/account hint,
    since it specifically means an add-in (e.g. PI DataLink) never loaded.
    """
    all_texts: dict[str, None] = {}
    parts: list[str] = []
    for name, (count, texts) in findings.items():
        for text in texts:
            all_texts.setdefault(text, None)
        listed = ", ".join(texts) if texts else "errors"
        parts.append(f"{name!r} ({count} cell(s): {listed})")
    hint = ""
    if "#NAME?" in all_texts:
        addin = f" ({', '.join(failed_addins)})" if failed_addins else ""
        hint = (
            f" #NAME? means an add-in{addin} such as PI DataLink did not load — the "
            "ReportFlow service must run as a Windows user that has the add-in installed "
            f"and data access (currently running as {account})."
        )
    return (
        f"selected sheet(s) contain Excel error cells: {'; '.join(parts)}.{hint} "
        "See Help → PI DataLink."
    )


def format_error_cell_warnings(findings: dict[str, tuple[int, list[str]]]) -> list[str]:
    """One 'delivered anyway' warning per sheet with error cells (non-strict mode)."""
    warnings: list[str] = []
    for name, (count, texts) in findings.items():
        listed = ", ".join(texts) if texts else "errors"
        warnings.append(f"sheet {name!r}: {count} error cell(s) ({listed}) — delivered anyway")
    return warnings


def _sanitize_for_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "sheet"


def _pdf_path_for_sheet(template: Path, sheet_name: str, *, single: bool) -> Path:
    """Resolve the output PDF path for one sheet from the job's pattern."""
    text = str(template)
    safe = _sanitize_for_filename(sheet_name)
    if "{sheet}" in text:
        return Path(text.replace("{sheet}", safe))
    if single:
        return template
    # Multiple sheets but no token: put the sheet name before the suffix as a safety net.
    return template.with_name(f"{template.stem}_{safe}{template.suffix}")


class ExcelRun:
    """Context manager that owns a single disposable Excel instance for one run."""

    # The last opened workbook came up read-only (someone has it open, or it's read-only on
    # disk) — the runner reports it as a run warning.
    opened_read_only: bool = False

    def __init__(
        self,
        *,
        deadline: float | None = None,
        diagnostics: VstoDiagnostics | None = None,
        progress: Progress | None = None,
        auto_fix_pi: bool = False,
    ) -> None:
        self._deadline = deadline
        self.diagnostics = diagnostics
        self.progress = progress
        self.auto_fix_pi = auto_fix_pi
        # What the PI DataLink auto-fix did before Excel started (run warnings).
        self.pi_fix_notes: list[str] = []
        self.pi_datalink_connected = False
        self._source_paths: dict[int, tuple[Path, ...]] = {}
        self.opened_read_only = False
        self._com_initialized = False
        self._startup_mutex: int | None = None
        self._owns_start = False  # this run holds the mutex: no other run is starting Excel
        self._unlocked_start: Any = None
        self._excels_before: dict[int, float] | None = None
        self.app: xw.App | None = None
        self.excel_pid: int | None = None
        self.excel_pid_reaped: bool = False
        # Add-ins that failed to activate — surfaced even when cached cells look healthy.
        self.failed_addins: list[str] = []
        # Per-sheet populated counts captured at open (the template's cached values) —
        # the settle loop's "expected shape" for each selected sheet of the OPEN workbook.
        self.baseline_counts: dict[str, int] = {}
        # Of the open workbook: worksheets that showed no value (see _brings_data), tabs
        # without cells (chart tabs), and which worksheets each included chart tab draws from.
        self._blank_at_opening: dict[str, str] = {}
        self._tabs_without_cells: set[str] = set()
        self._chart_tab_sources: dict[str, list[str]] = {}
        self._pivot_charts: set[str] = set()
        # Deliver-anyway notes when settling gave up (sheets still lagging/changing) for the
        # open workbook; the runner merges these into the run's warnings.
        self.settle_warnings: list[str] = []

    # -- lifecycle ---------------------------------------------------------------

    def __enter__(self) -> ExcelRun:
        pythoncom.CoInitialize()
        self._com_initialized = True
        self._acquire_startup_lock()
        try:
            if self.auto_fix_pi:
                self._auto_fix_pi()
            self._step("Starting Excel")
            before = self._excels_before = _excel_pids()
            with self._noting_new_excels():
                self.app = self._create_app_with_retry()
                self.excel_pid = self._resolve_excel_pid(before)
            if self.progress is not None and self.excel_pid:
                self.progress.add_excel(self.excel_pid)  # Stop / a timeout can close it
            logger.info("Excel session started (pid={})", self.excel_pid)
            if self.diagnostics is not None:
                self.diagnostics.excel(self.app, pid=self.excel_pid)
            self._harden(self.app)
            self._connect_com_addins(self.app)
        except Exception:
            # Entry failed: __exit__ will NOT be called, so clean up here.
            self._teardown()
            raise
        return self

    def _auto_fix_pi(self) -> None:
        """Settings → "Fix automatically before each run" (0.17): trust PI DataLink and take
        it off Excel's Disabled Items for this account — BEFORE Excel starts, since Excel reads
        that list at startup. Inside the startup lock, so parallel runs never fix at once.
        Never fails the run."""
        from reportflow.core.pi_fix import fix_pi_datalink
        from reportflow.worker.diagnostics import windows_identity

        self._step("Checking PI DataLink")
        try:
            fix = fix_pi_datalink()
        except Exception as e:  # noqa: BLE001 — a check before the run, never its failure
            logger.warning("PI DataLink auto-fix failed: {}", e)
            self.pi_fix_notes = [f"Could not fix PI DataLink automatically: {e}"]
            self._warn(self.pi_fix_notes[0])
            return
        self.pi_fix_notes = fix.notes(windows_identity())
        for note in self.pi_fix_notes:
            logger.warning("PI DataLink auto-fix: {}", note)
            self._warn(note)
        if not self.pi_fix_notes:
            logger.info("PI DataLink auto-fix: trusted and enabled — nothing to fix")

    def _step(self, text: str, *, workbook: str | None = None) -> None:
        """Tell the service what the run is doing (shown on the dashboard)."""
        if self.progress is not None:
            self.progress.step(text, workbook=workbook)

    def _warn(self, note: str) -> None:
        """The current step has something to check (its ⚠ in the run history)."""
        if self.progress is not None:
            self.progress.warn(note)

    def _connect_com_addins(self, app: xw.App) -> None:
        """Connect COM add-ins (e.g. PI DataLink) in this automation instance.

        Excel does NOT load COM add-ins when started via automation, so add-in worksheet
        functions (PI DataLink, Bloomberg, …) silently return nothing and the output
        comes out empty. Best-effort: every failure is logged and skipped. The INFO log
        of names + states is deliberate — support bundles must show whether the add-in
        the workbook depends on actually loaded.

        Every failed connection is recorded in ``self.failed_addins`` so healthy-looking
        cached values cannot suppress a run warning. VSTO diagnostics capture the
        underlying loader failure in the worker security context.
        """
        try:
            addins = app.api.COMAddIns
        except Exception as e:  # noqa: BLE001 — no COMAddIns collection: nothing to do
            logger.info("COM add-ins unavailable in this Excel instance: {}", e)
            return
        try:
            count = int(addins.Count)
        except Exception:  # noqa: BLE001
            count = 0
        if count == 0:
            logger.info("No COM add-ins registered for this account (COMAddIns is empty)")
            return
        for i in range(1, count + 1):
            name = f"#{i}"
            details: dict[str, Any] = {}
            try:
                addin = addins.Item(i)
                name = str(addin.Description or addin.ProgId)
                details.update(name=name, progid=str(addin.ProgId), before=bool(addin.Connect))
                if not addin.Connect:
                    addin.Connect = True
                connected = bool(addin.Connect)
                details["after"] = connected
                logger.info("COM add-in {!r}: connected={}", name, connected)
                key = re.sub(r"[^a-z0-9]", "", (name + details["progid"]).lower())
                if "pidatalink" in key:
                    self.pi_datalink_connected |= connected
                if not connected:
                    self.failed_addins.append(name)
            except Exception as e:  # one failed add-in must not suppress the others
                details.update(
                    name=name,
                    error=redact_diagnostic_text(repr(e)),
                    traceback=redact_diagnostic_text(traceback.format_exc()),
                )
                logger.warning(
                    "COM add-in {!r} could not be connected: {}",
                    name,
                    redact_diagnostic_text(str(e)),
                )
                self.failed_addins.append(name)
            finally:
                if self.diagnostics is not None:
                    self.diagnostics.addin(details)

    def _acquire_startup_lock(self) -> None:
        try:
            self._startup_mutex = win32event.CreateMutex(None, False, _STARTUP_MUTEX_NAME)
            waited = win32event.WaitForSingleObject(self._startup_mutex, _STARTUP_WAIT_MS)
            self._owns_start = waited in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
            if not self._owns_start:
                self._unlocked_start = win32event.CreateEvent(
                    None, True, False, _UNLOCKED_START_NAME
                )
        except Exception as e:  # noqa: BLE001 — never let locking failure abort a run
            logger.debug("Could not acquire Excel startup mutex: {}", e)
            self._startup_mutex = None

    def _release_startup_lock(self) -> None:
        handle = self._startup_mutex
        if handle is None:
            return
        self._startup_mutex = None
        self._owns_start = False
        try:
            win32event.ReleaseMutex(handle)
        except Exception as e:  # noqa: BLE001
            logger.debug("ReleaseMutex failed: {}", e)
        try:
            win32api.CloseHandle(handle)
        except Exception as e:  # noqa: BLE001
            logger.debug("CloseHandle(mutex) failed: {}", e)

    def _own_new_excels(self) -> list[int]:
        """The Excels that are surely this run's although it has no handle to them: they came
        after its start began, Windows started them for a program, under this run's own logon,
        and no other run can be starting one. Anything in doubt is left out."""
        before = self._excels_before
        if before is None or not self._owns_start:
            return []
        me = _logon(os.getpid())
        new = [
            pid
            for pid, started in _excel_pids().items()
            if started - before.get(pid, 0.0) > 1.0  # also a reused process id
            and _started_by_a_program(pid)
            and me is not None
            and _logon(pid) == me
        ]
        # Asked last: a run without the lock says so before its Excel exists.
        return [] if new and _another_run_starts_unlocked() else new

    @contextmanager
    def _noting_new_excels(self) -> Iterator[None]:
        """While Excel starts, record it the moment its process exists. A worker ended in the
        middle of that (Stop, a time-out) has no handle to it yet, and an Excel that lost its
        caller stays in memory: the service closes what is on record here."""
        progress = self.progress
        if progress is None or not self._owns_start:
            yield
            return
        known = progress.excels()
        started = threading.Event()

        def watch() -> None:
            while not started.wait(_START_WATCH_SECONDS):
                try:
                    progress.set_excels(known, self._own_new_excels())
                except Exception as e:  # noqa: BLE001 — best effort, never the run's failure
                    logger.debug("Could not note the starting Excel: {}", e)

        watcher = threading.Thread(target=watch, name="excel-start", daemon=True)
        watcher.start()
        try:
            yield
        finally:
            started.set()
            watcher.join()
        progress.set_excels(known, [self.excel_pid] if self.excel_pid else [])

    def _close_failed_starts(self, keep: int | None = None) -> None:
        """End the Excels that failed start attempts left behind (``keep``: the one we got).
        Called inside the startup lock, and only after an attempt failed."""
        try:
            leftovers = [pid for pid in self._own_new_excels() if pid != keep]
        except Exception as e:  # noqa: BLE001 — tidying up must not fail the start
            logger.debug("Could not look for leftover Excels: {}", e)
            return
        for pid in leftovers:
            logger.warning("Closing EXCEL.EXE pid {} left by a failed start", pid)
            self._reap_pid(pid)

    def _resolve_excel_pid(self, before: dict[int, float]) -> int | None:
        """The EXCEL.EXE this run started — never a made-up number.

        xlwings asks Windows which process owns Excel's window. When Excel opens in another
        user's session (Excel's DCOM identity set to "The interactive user" — field,
        Dec 2026) Windows can't answer and xlwings returns garbage, sometimes negative; 0.16
        then failed the run. Trust the reported PID only if it is a live EXCEL.EXE, else take
        the EXCEL.EXE that appeared while this run started Excel (inside the startup lock, so
        no other run started one at the same moment), else carry on without one.
        """
        assert self.app is not None
        try:
            reported: int | None = int(self.app.pid)
        except Exception:  # noqa: BLE001
            reported = None
        if _is_excel(reported):
            return reported
        new = {pid: started for pid, started in _excel_pids().items() if pid not in before}
        hint = (
            "Excel may be opening in another user's session — check Excel's DCOM identity "
            "(dcomcnfg → Microsoft Excel Application → Identity → The launching user)"
        )
        if new:
            pid = max(new, key=lambda p: new[p])  # the newest, if a retry left another
            logger.warning(
                "Windows reported Excel's process as {}, which is not Excel; using EXCEL.EXE "
                "pid {} that started with this run. {}",
                reported,
                pid,
                hint,
            )
            return pid
        logger.warning(
            "Could not tell which EXCEL.EXE belongs to this run (Windows reported {}): Stop "
            "and time-outs may not be able to close it. {}",
            reported,
            hint,
        )
        return None

    def _create_app_with_retry(self) -> xw.App:
        last_error: Exception | None = None
        for attempt in range(1, _APP_START_ATTEMPTS + 1):
            app: xw.App | None = None
            try:
                app = xw.App(visible=False, add_book=False)
                pid = int(app.pid)  # force the COM attach now so an RPC error surfaces here
                if attempt > 1 and _is_excel(pid):  # else we can't tell which one is ours
                    self._close_failed_starts(keep=pid)
                return app
            except Exception as e:  # noqa: BLE001 — transient COM/RPC startup failure
                last_error = e
                logger.warning(
                    "Excel startup attempt {}/{} failed: {}", attempt, _APP_START_ATTEMPTS, e
                )
                if app is not None:
                    try:
                        app.kill()
                    except Exception:  # noqa: BLE001
                        pass
                if getattr(e, "hresult", e.args[0] if e.args else None) == -2147024891:
                    self._close_failed_starts()
                    raise ExcelJobError(
                        f"Excel startup access denied (0x80070005) for {windows_identity()}. "
                        "Check Excel launch permissions for this service account; "
                        "this occurs before PI DataLink activation."
                    ) from e
                if attempt < _APP_START_ATTEMPTS:
                    # An Excel that is just slow is left to finish: it can serve the next try.
                    time.sleep(_APP_START_BACKOFF_SECONDS * attempt)
        self._close_failed_starts()
        raise ExcelJobError(
            f"could not start Excel after {_APP_START_ATTEMPTS} attempts: {last_error}"
        )

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        self._teardown()
        return False  # never suppress exceptions

    def _harden(self, app: xw.App) -> None:
        # Every set is best-effort and individually guarded: a transient COM hiccup on one
        # property must not abort the run or skip the others.
        #
        # DELIBERATELY NOT disabled: macros (AutomationSecurity) and EnableEvents. Data
        # workbooks in the field (PI DataLink & co.) rely on macros/event hooks to
        # populate their data; force-disabling them produced empty reports. Excel's
        # automation default (macros allowed) matches the customer's proven legacy script.
        for attr, value in (
            ("DisplayAlerts", False),
            ("ScreenUpdating", False),
            ("AskToUpdateLinks", False),
            ("AlertBeforeOverwriting", False),
        ):
            try:
                setattr(app.api, attr, value)
            except Exception as e:  # noqa: BLE001 — best-effort hardening
                logger.debug("Could not set Application.{} = {!r}: {}", attr, value, e)

    def _teardown(self) -> None:
        """Guaranteed cleanup. Every step isolated so one failure cannot skip the rest."""
        self._release_startup_lock()  # safety net: normally released after open_workbook
        app = self.app
        book: xw.Book | None = None
        if app is not None:
            try:
                for book in list(app.books):
                    try:
                        book.close()
                    except Exception as e:  # noqa: BLE001
                        logger.debug("book.close failed: {}", e)
            except Exception as e:  # noqa: BLE001
                logger.debug("enumerating books failed: {}", e)

            try:
                app.quit()
            except Exception as e:  # noqa: BLE001
                logger.debug("app.quit failed: {}", e)

        # Not app.kill(): it ends whatever process has the number xlwings noted, and that is
        # not Excel's when Excel opened in another user's session.
        self.excel_pid_reaped = self._reap_pid(self.excel_pid)

        # Release proxies while this thread still has a COM apartment. Exception
        # tracebacks can otherwise release them after CoUninitialize and emit RPC faults.
        self.app = None
        app = None
        book = None
        gc.collect()

        if self._com_initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception as e:  # noqa: BLE001
                logger.debug("CoUninitialize failed: {}", e)
            self._com_initialized = False

        logger.info(
            "Excel session torn down (pid={}, reaped={})",
            self.excel_pid,
            self.excel_pid_reaped,
        )

    @staticmethod
    def _reap_pid(pid: int | None) -> bool:
        """Return True if the Excel PID is gone. As a last resort, kill it if it is still a
        live EXCEL.EXE (guarding against PID reuse by checking the process name)."""
        if pid is None:
            return True
        try:
            proc = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return True
        try:
            if "excel" not in (proc.name() or "").lower():
                return True  # PID reused by an unrelated process; ours already gone
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            return True
        except psutil.NoSuchProcess:
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to reap Excel pid {}: {}", pid, e)
            return False

    # -- steps -------------------------------------------------------------------

    def _check_deadline(self, what: str) -> None:
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise ExcelJobError(f"timed out before completing: {what}")

    @staticmethod
    def _clear_read_only_attribute(path: Path) -> None:
        """Drop the filesystem read-only flag: Excel would open the file read-only and
        add-ins like PI DataLink then refuse to refresh their data into it."""
        try:
            if path.stat().st_mode & stat.S_IWRITE:
                return
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            logger.info("Cleared the read-only attribute on {}", path)
        except OSError as e:
            logger.warning("Could not clear read-only attribute on {}: {}", path, e)

    def open_workbook(
        self, template_path: Path, sheet_names: list[str], *, source: Path | None = None
    ) -> xw.Book:
        """Open ``template_path`` — a private copy, when ``source`` names the original the
        save guard must protect as well (0.16)."""
        assert self.app is not None
        if not template_path.exists():
            raise ExcelJobError(f"workbook template not found: {template_path}")
        self._step(f"Opening {template_path.name}", workbook=template_path.name)
        logger.info("Opening workbook: {}", template_path)
        book = self.app.books.open(
            str(template_path),
            update_links=False,
            read_only=False,
            ignore_read_only_recommended=True,
        )
        self.opened_read_only = False
        try:
            if bool(book.api.ReadOnly):
                self.opened_read_only = True
                logger.warning(
                    "Workbook opened READ-ONLY despite requesting write access — live "
                    "data refresh may not work (is the file open elsewhere?)"
                )
        except Exception as e:  # noqa: BLE001
            logger.debug("Could not query ReadOnly state: {}", e)

        # The save guard protects the original AND the copy that was opened.
        self._source_paths[id(book)] = tuple(
            {p.resolve() for p in (template_path, source or template_path)}
        )
        existing = tab_names(book)
        worksheets = [s.name for s in book.sheets]
        missing = [n for n in sheet_names if n not in existing]
        if missing:
            self.close_book(book)
            del book
            raise ExcelJobError(
                f"selected sheet(s) not found in workbook: {missing} (available: {existing})"
            )
        # The template's cached values are the settle loop's "expected shape": after the
        # refresh, a selected sheet holding fewer values than it OPENED with means async
        # data (PI archive pulls) hasn't caught up yet — keep waiting, then warn.
        # Output visibility is configured later; PDF export needs these sheets visible now.
        for name in sheet_names:
            _tab(book, name).Visible = -1
        self._tabs_without_cells = set(existing) - set(worksheets)
        self._chart_tab_sources = {
            name: _chart_sources(_tab(book, name), worksheets)
            for name in sheet_names
            if name in self._tabs_without_cells
        }
        self._pivot_charts = {n for n in self._chart_tab_sources if _is_pivot_chart(_tab(book, n))}
        self.baseline_counts = _count_values_by_sheet(book, self._sheets_to_watch(sheet_names))
        self._blank_at_opening = {
            name: _brings_data(book.sheets[name])
            for name in self._with_cells(sheet_names)
            if not self.baseline_counts[name]
        }
        self.settle_warnings = []  # per-workbook, like the baselines
        logger.info("Opening populated-cell baselines: {}", self.baseline_counts)
        # The fragile startup+open is done; let other worker processes start their Excel now.
        self._release_startup_lock()
        return book

    def _with_cells(self, sheet_names: list[str]) -> list[str]:
        """The worksheets among these tabs — a chart tab has no cells to read or freeze."""
        return [n for n in sheet_names if n not in self._tabs_without_cells]

    def _sheets_to_watch(self, sheet_names: list[str]) -> list[str]:
        """The worksheets whose values tell whether the data has arrived. For a chart tab
        these are the sheets it draws from, ticked or not: it has no values of its own."""
        watched = dict.fromkeys(self._with_cells(sheet_names))
        for name in sheet_names:
            watched.update(dict.fromkeys(self._chart_tab_sources.get(name, ())))
        return list(watched)

    def broken_chart_warnings(
        self, charts: list[str], kept: list[str], file: Literal["emailed", "saved"]
    ) -> list[str]:
        """One warning per tab in ``charts`` whose data isn't in a file with only the ``kept``
        tabs: Excel shows a wrong chart there (a single bar), not the last values."""
        advice = {
            "emailed": "tick that sheet too, with Hide in Excel (recipients can unhide it), or "
            "send the chart as PDF only",
            "saved": "set Sheets not used to Keep them, hidden (PDFs are not affected)",
        }[file]
        return [
            f"chart tab {name!r} reads from sheet {source!r}, which is not in the {file} "
            f"Excel file — the chart is broken there; {advice}"
            for name in charts
            if name not in self._pivot_charts
            for source in self._chart_tab_sources.get(name, ())
            if source not in kept
        ]

    def refresh_and_wait(
        self, book: xw.Book, sheet_names: list[str], post_refresh_wait_seconds: int = 0
    ) -> None:
        """Force a synchronous refresh of connections/Power Query, then wait for calc."""
        self._step("Refreshing data")
        # Make every query synchronous so RefreshAll blocks instead of returning early.
        try:
            for conn in book.api.Connections:
                for sub in ("OLEDBConnection", "ODBCConnection"):
                    try:
                        getattr(conn, sub).BackgroundQuery = False
                    except Exception:  # noqa: BLE001 — connection type may lack this sub-object
                        pass
        except Exception as e:  # noqa: BLE001
            logger.debug("Could not enumerate workbook connections: {}", e)

        logger.info("Refreshing external data / Power Query…")
        # Let any COM error propagate unwrapped so the runner can classify it as transient
        # (retryable) vs. deterministic.
        book.api.RefreshAll()

        assert self.app is not None
        try:
            self.app.api.CalculateUntilAsyncQueriesDone()
        except Exception as e:  # noqa: BLE001
            logger.debug("CalculateUntilAsyncQueriesDone unavailable: {}", e)

        # Full rebuild forces re-evaluation of EVERY formula — essential for add-in
        # functions (PI DataLink & co.) whose add-in was only just connected and whose
        # cached results are stale or empty.
        try:
            self.app.api.CalculateFullRebuild()
            logger.info("CalculateFullRebuild issued")
        except Exception as e:  # noqa: BLE001
            logger.debug("CalculateFullRebuild unavailable ({}); using normal calculate", e)
            self.app.calculate()
        self._wait_for_calc()

        if post_refresh_wait_seconds > 0:
            self._adaptive_settle(
                book, self._sheets_to_watch(sheet_names), post_refresh_wait_seconds
            )

    def _adaptive_settle(self, book: xw.Book, sheet_names: list[str], budget_seconds: int) -> None:
        """Wait for asynchronous add-in data (PI DataLink & co.) to finish arriving.

        PI cells keep filling AFTER Excel reports calculation done, and different sheets
        resolve at different rates — archive-history pulls (PINCompDat) are far slower than
        snapshot reads. Per-sheet counts + opening baselines decide convergence (see
        :func:`_settle_verdict`); a sheet still below its baseline at the budget earns ONE
        bounded grace extension, then a deliver-anyway warning naming the sheet.
        """
        self._step("Waiting for add-in data (PI DataLink …)")
        assert self.app is not None
        logger.info("Settling async add-in data (budget {}s)…", budget_seconds)
        deadline = time.monotonic() + budget_seconds
        baselines = self.baseline_counts
        prev: dict[str, int] | None = None
        counts: dict[str, int] = {}
        stable = 0
        rounds = 0
        graced = False
        while True:
            self._check_deadline("adaptive settle")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                counts = counts or _count_values_by_sheet(book, sheet_names)
                lagging = [n for n, c in counts.items() if c < baselines.get(n, 0)]
                if not graced and (lagging or stable < _SETTLE_STABLE_ROUNDS):
                    # Archive pulls routinely outlive small budgets; extend exactly once.
                    graced = True
                    deadline = time.monotonic() + _SETTLE_GRACE_SECONDS
                    logger.info(
                        "Settle budget elapsed with sheets still lagging/changing {} — "
                        "extending once by {}s",
                        lagging or "(counts not yet stable)",
                        int(_SETTLE_GRACE_SECONDS),
                    )
                    continue
                break
            time.sleep(min(_SETTLE_STEP_SECONDS, remaining))
            # Nudge the add-in to pull any late data, then let the calc chain settle.
            try:
                self.app.api.CalculateFullRebuild()
            except Exception:  # noqa: BLE001
                self.app.calculate()
            try:
                self.app.api.CalculateUntilAsyncQueriesDone()
            except Exception as e:  # noqa: BLE001
                logger.debug("CalculateUntilAsyncQueriesDone unavailable: {}", e)
            self._wait_for_calc()

            counts = _count_values_by_sheet(book, sheet_names)
            rounds += 1
            stable, lagging = _settle_verdict(counts, prev, baselines, stable)
            prev = counts
            logger.debug(
                "Settle round {}: counts={} stable={} lagging={}", rounds, counts, stable, lagging
            )
            if stable >= _SETTLE_STABLE_ROUNDS and not lagging:
                logger.info(
                    "Data settled after {} round(s) ({} populated cells)",
                    rounds,
                    sum(counts.values()),
                )
                return

        # Budget + grace exhausted: deliver anyway, but say exactly which sheet is short.
        for name, count in counts.items():
            baseline = baselines.get(name, 0)
            if count < baseline:
                self.settle_warnings.append(
                    f"sheet '{name}' has {count} populated cells but the workbook opened "
                    f"with {baseline} — async data (e.g. PI) may not have finished; raise "
                    "'Wait for add-in data' (Edit → Advanced) for this job"
                )
        if not self.settle_warnings:
            self.settle_warnings.append(
                f"data was still changing when the settle budget (+{int(_SETTLE_GRACE_SECONDS)}s "
                "grace) elapsed — output may be incomplete; raise 'Wait for add-in data'"
            )
        for warning in self.settle_warnings:
            logger.warning("{}", warning)
            self._warn(warning)

    def _wait_for_calc(self) -> None:
        assert self.app is not None
        iterations = 0
        while True:
            self._check_deadline("waiting for calculation")
            try:
                state = int(self.app.api.CalculationState)
            except Exception as e:  # noqa: BLE001
                logger.debug("CalculationState unavailable ({}); assuming done", e)
                return
            if state == _XL_CALC_DONE:
                logger.info("Calculation complete after {} poll(s)", iterations)
                return
            iterations += 1
            time.sleep(_CALC_POLL_SECONDS)

    def freeze_sheets(self, book: xw.Book, sheet_names: list[str]) -> list[str]:
        """Convert formulas to static values on the SELECTED sheets only, without the
        clipboard (``worker/freeze.py`` — 0.16: the old Copy → PasteSpecial hung inside a
        service, and concurrent runs shared one clipboard). Returns run warnings.

        Calculation is manual while freezing (no recalculation after every write, and a later
        sheet can't change once an earlier one is frozen) and restored afterwards — the mode
        is saved into the file, so it must never stay manual.
        """
        assert self.app is not None
        app = self.app.api
        calculation = None
        try:
            calculation = app.Calculation
            app.Calculation = _XL_CALC_MANUAL
        except Exception as e:  # noqa: BLE001 — best effort: freezing works either way
            logger.debug("Could not switch calculation to manual: {}", e)
        warnings: list[str] = []
        try:
            for name in self._with_cells(sheet_names):
                self._check_deadline(f"freezing sheet {name}")
                self._step(f"Freezing values on '{name}'")
                sheet = book.sheets[name].api
                if sheet.UsedRange.HasFormula is not False and sheet.ProtectContents:
                    raise ExcelJobError(
                        f"sheet {name!r} is protected, so its formulas can't be frozen to "
                        'values — unprotect it in the workbook, or turn off "Freeze formulas '
                        'to values" for this job'
                    )
                report = freeze_sheet(
                    sheet, check=self._check_deadline, is_transient=is_transient_com_error
                )
                if not report.blocks:
                    logger.info("Sheet {!r} has no formulas — nothing to freeze", name)
                else:
                    logger.info(
                        "Froze formulas to values on sheet {!r}: {} cell(s) in {} block(s), "
                        "{} re-quoted, {} array(s), {:.2f}s",
                        name,
                        report.frozen,
                        report.blocks,
                        report.requoted,
                        report.arrays,
                        report.seconds,
                    )
                for table in report.resized_tables:
                    logger.info("Kept table {!r} on sheet {!r} at its size", table, name)
                warnings.extend(report.warnings())
        finally:
            if calculation is not None:
                try:
                    app.Calculation = calculation
                except Exception as e:  # noqa: BLE001
                    logger.warning("Could not restore calculation mode {}: {}", calculation, e)
        return warnings

    def collapse_selection(self, book: xw.Book, sheet_names: list[str]) -> None:
        """Select A1 on every selected sheet and finish on the first one.

        The old PasteSpecial freeze left the whole used range selected (0.16 freezes without
        it, but refresh and user selections can still be anywhere), and Excel PERSISTS the
        per-sheet selection into the saved file — recipients opened the report with the
        entire sheet highlighted. Walk the sheets in reverse so the last activation is
        the FIRST selected sheet: that's the tab the workbook opens on. Cosmetic —
        every step is best-effort.
        """
        for name in reversed(sheet_names):
            try:
                sheet = _tab(book, name)
                sheet.Activate()
                if name in self._tabs_without_cells:
                    continue
                sheet.Range("A1").Select()
                window = book.app.api.ActiveWindow
                window.ScrollRow = 1
                window.ScrollColumn = 1
            except Exception as e:  # noqa: BLE001 — never fail a run over selection tidy-up
                logger.debug("Could not collapse selection on {!r}: {}", name, e)

    def validate_sheets_not_empty(self, book: xw.Book, sheet_names: list[str]) -> list[str]:
        """Fail loudly when a selected sheet produced no data at all. Returns the warnings about
        sheets that may be right without values.

        An all-empty used range means the refresh silently yielded nothing (add-in not
        loaded, no data access for this account, …) — shipping a blank report as
        "success" is the one outcome the user must never see.

        Charts and pictures excuse only a page that never had anything to fill (a GRAPHS
        sheet, a cover): a logo on a data sheet doesn't make up for the missing data.
        """
        warnings: list[str] = []
        for name in self._with_cells(sheet_names):
            self._check_deadline(f"validating sheet {name}")
            sheet = book.sheets[name]
            values = sheet.used_range.value
            if _has_any_value(values):
                continue
            drawn = _drawn_content(sheet.api)
            shows = ", ".join(f"{drawn.count(k)} {k}(s)" for k in dict.fromkeys(drawn))
            brings = self._blank_at_opening.get(name, "yes")
            if drawn and brings == "no":
                logger.info("Sheet {!r} has no cell values but shows {} — not empty", name, shows)
                continue
            if brings == "maybe" and not {"chart", "group"}.isdisjoint(drawn):
                # A page of charts with, say, a heading formula: it was as blank as this when the
                # workbook was saved, so nothing shows that data is missing. Not certain: say so.
                warnings.append(
                    f"sheet {name!r} has no cell values, only {shows} — sent anyway: its formulas "
                    "showed nothing when the workbook was opened either"
                )
                continue
            left = f"no cell values, only {shows}" if drawn else "no cell values"
            raise ExcelJobError(
                f"sheet {name!r} came out EMPTY after refresh ({left}) — "
                "the data source produced nothing. Check the worker log's COM "
                "add-in list and whether the service account has access to the data source "
                "(e.g. PI)."
            )
        for name in sheet_names:  # a chart tab has no cells: the sheets it reads from count
            sources = self._chart_tab_sources.get(name, [])
            self._check_deadline(f"validating chart tab {name}")
            if not sources or any(_has_any_value(book.sheets[s].used_range.value) for s in sources):
                continue
            lost = next((s for s in sources if self.baseline_counts.get(s)), None)
            if lost is not None:
                raise ExcelJobError(
                    f"sheet {lost!r} came out EMPTY after refresh (no cell values), so chart tab "
                    f"{name!r}, which reads from it, is empty — the data source produced nothing. "
                    "Check the worker log's COM add-in list and whether the service account has "
                    "access to the data source (e.g. PI)."
                )
            warnings.append(
                f"chart tab {name!r} has no data: {', '.join(map(repr, sources))} had no values, "
                "when the workbook was opened either — sent anyway"
            )
        return warnings

    def scan_error_cells(
        self, book: xw.Book, sheet_names: list[str]
    ) -> dict[str, tuple[int, list[str]]]:
        """Return ``{sheet: (error_cell_count, distinct_error_texts)}`` for sheets that
        contain Excel error cells (``#NAME?``, ``#REF!``, …).

        ``#NAME?`` is the decisive signal that an add-in (e.g. PI DataLink) did not load:
        its worksheet functions are unregistered, so every formula that calls them errors.
        Run this while the formulas are still present (before freeze).

        The sheets a chart tab reads from are scanned too, ticked or not. ``#N/A`` alone is no
        finding there: charts use it on purpose, for a gap in a line.
        """
        self._step("Checking for error cells")
        findings: dict[str, tuple[int, list[str]]] = {}
        for name in self._sheets_to_watch(sheet_names):
            self._check_deadline(f"scanning {name} for error cells")
            count, texts = self._sheet_error_cells(book.sheets[name].api)
            if name not in sheet_names and set(texts) <= {"#N/A"}:
                continue
            if count:
                findings[name] = (count, texts)
                logger.warning("Sheet {!r} has {} error cell(s): {}", name, count, ", ".join(texts))
        return findings

    @staticmethod
    def _sheet_error_cells(sheet_api: Any) -> tuple[int, list[str]]:
        """Count error cells on a sheet and sample their distinct error strings."""
        used = sheet_api.UsedRange
        total = 0
        texts: dict[str, None] = {}
        for cell_type in (_XL_CELLTYPE_FORMULAS, _XL_CELLTYPE_CONSTANTS):
            try:
                rng = used.SpecialCells(cell_type, _XL_ERRORS)
            except Exception as e:  # noqa: BLE001 — 0x800A03EC == none of that type; else skip
                args = getattr(e, "args", [None])
                if not (args and args[0] == _NO_CELLS_FOUND_HRESULT):
                    logger.debug("SpecialCells({}, errors) failed: {}", cell_type, e)
                continue
            try:
                total += int(rng.Count)
            except Exception as e:  # noqa: BLE001
                logger.debug("Could not count error cells: {}", e)
            scanned = 0
            try:
                for area in rng.Areas:
                    for cell in area.Cells:
                        if scanned >= _ERROR_SAMPLE_LIMIT:
                            break
                        scanned += 1
                        try:
                            text = str(cell.Text).strip()
                        except Exception:  # noqa: BLE001
                            continue
                        if text.startswith("#"):
                            texts.setdefault(text, None)
                    if scanned >= _ERROR_SAMPLE_LIMIT:
                        break
            except Exception as e:  # noqa: BLE001 — sampling is best-effort
                logger.debug("Enumerating error cells failed: {}", e)
        return total, list(texts)

    def drop_unselected_sheets(
        self, book: xw.Book, sheet_names: list[str], *, mode: str = "remove"
    ) -> None:
        """Make the output contain only the selected sheets.

        ``mode="remove"`` deletes the others (smaller file) then purges broken ``#REF!``
        defined names they orphaned — otherwise Office File Validation can refuse to open the
        output. ``mode="hide"`` makes them very-hidden instead: references stay intact so the
        file always opens, at the cost of the raw data remaining inside it.

        Runs AFTER freeze, so selected sheets hold static values.
        """
        self._step("Removing the sheets not included")
        keep = set(sheet_names)
        # Capture names FIRST: the COM object is unusable after delete().
        doomed = [name for name in tab_names(book) if name not in keep]
        if mode == "hide":
            for name in doomed:
                try:
                    _tab(book, name).Visible = _XL_SHEET_VERY_HIDDEN
                    logger.info("Hid unselected sheet in output: {!r}", name)
                except Exception as e:  # noqa: BLE001
                    logger.warning("Could not hide sheet {!r}: {}", name, e)
            return

        self._log_name_references(book, doomed)
        try:
            book.api.Application.DisplayAlerts = False  # Delete must never ask
        except Exception as e:  # noqa: BLE001 — _harden has set it already
            logger.debug("Could not set Application.DisplayAlerts: {}", e)
        for name in doomed:
            try:
                # Excel can refuse Delete on very-hidden sheets. The local copy is
                # already saved before pruning the email copy; expose only in memory.
                tab = _tab(book, name)
                tab.Visible = -1
                tab.Delete()
                logger.info("Deleted unselected sheet from output: {!r}", name)
            except Exception as e:  # noqa: BLE001 — a stubborn sheet must not fail the run
                logger.warning("Could not delete sheet {!r}: {}", name, e)
        self._purge_broken_names(book)

    @staticmethod
    def _log_name_references(book: xw.Book, doomed: list[str]) -> None:
        """DEBUG: record which defined names point at a soon-deleted sheet (proves the
        cause of any 'cannot be opened' output)."""
        if not doomed:
            return
        try:
            for nm in book.api.Names:
                refers = str(nm.RefersTo)
                if any(d in refers for d in doomed):
                    logger.debug("Defined name references a deleted sheet: {}", refers)
        except Exception as e:  # noqa: BLE001
            logger.debug("Could not enumerate defined names for diagnostics: {}", e)

    @staticmethod
    def _purge_broken_names(book: xw.Book) -> None:
        """Delete defined names whose target became ``#REF!`` (the common Office File
        Validation trigger that makes a saved workbook refuse to open)."""
        try:
            names = book.api.Names
            count = int(names.Count)
        except Exception as e:  # noqa: BLE001 — no Names collection: nothing to purge
            logger.debug("No defined-names collection to purge: {}", e)
            return
        purged = 0
        # Delete high -> low so indices don't shift under us.
        for i in range(count, 0, -1):
            try:
                nm = names.Item(i)
                if "#REF!" in str(nm.RefersTo):
                    nm.Delete()
                    purged += 1
            except Exception as e:  # noqa: BLE001 — one stubborn name must not stop the rest
                logger.debug("Could not delete a broken defined name: {}", e)
        if purged:
            logger.info("Purged {} broken (#REF!) defined name(s) from the output", purged)

    def export_pdfs(
        self, book: xw.Book, sheet_names: list[str], output_pdf_path: Path
    ) -> list[Path]:
        """One PDF per selected sheet, honoring each sheet's own PageSetup.

        Each tab is exported by itself. xlwings' ``Sheet.to_pdf`` exports the whole workbook
        with the other worksheets hidden, which put every chart tab into every PDF and failed
        for a sheet whose name starts with ``#``.
        """
        single = len(sheet_names) == 1
        _ungroup_tabs(book, sheet_names[0])  # open_workbook made it visible
        produced: list[Path] = []
        for name in sheet_names:
            self._check_deadline(f"exporting PDF for {name}")
            self._step(f"Exporting PDF of '{name}'")
            pdf_path = _pdf_path_for_sheet(output_pdf_path, name, single=single)
            pdf_path.parent.mkdir(parents=True, exist_ok=True)
            _tab(book, name).ExportAsFixedFormat(
                Type=_XL_TYPE_PDF,
                Filename=os.path.realpath(pdf_path),
                Quality=_XL_QUALITY_STANDARD,
                IncludeDocProperties=True,
                IgnorePrintAreas=False,
                OpenAfterPublish=False,
            )
            logger.info("Exported PDF: {}", pdf_path)
            produced.append(pdf_path)
        return produced

    def hide_sheets(self, book: xw.Book, sheet_names: list[str]) -> None:
        """Hide included sheets the job marked Hidden (normal hidden, unhide-able).

        Runs AFTER PDF export (Excel cannot export a hidden sheet) and after
        collapse_selection (which must activate only visible sheets).
        """
        for name in sheet_names:
            try:
                _tab(book, name).Visible = _XL_SHEET_HIDDEN
                logger.info("Hid sheet in output: {!r}", name)
            except Exception as e:  # noqa: BLE001 — e.g. Excel refusing to hide the last sheet
                logger.warning("Could not hide sheet {!r}: {}", name, e)

    @staticmethod
    def close_book(book: xw.Book) -> None:
        """Close a finished (or abandoned) workbook so the next one starts clean."""
        try:
            book.close()
        except Exception as e:  # noqa: BLE001 — teardown closes leftovers anyway
            logger.debug("Closing workbook failed: {}", e)

    def save_output(self, book: xw.Book, output_xlsx_path: Path) -> Path:
        """Save-as to the output path. The SOURCE file is never written.

        Hard guard: refuse to save onto the input file even if a job misconfiguration
        resolves the output to the same path.
        """
        self._step(f"Saving {output_xlsx_path.name}")
        sources = self._source_paths.get(id(book), (Path(str(book.api.FullName)),))
        for source in sources:
            if output_xlsx_path.resolve() == source.resolve():
                raise ExcelJobError(
                    f"output path equals the input workbook ({source}) — refusing to "
                    "overwrite the source file. Choose a different output folder/filename."
                )
        output_xlsx_path.parent.mkdir(parents=True, exist_ok=True)
        book.save(str(output_xlsx_path))
        logger.info("Saved output workbook: {}", output_xlsx_path)
        return output_xlsx_path
