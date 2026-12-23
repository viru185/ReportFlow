# ReportFlow — project guide for Claude

Windows desktop automation for Excel-based reporting.

Public-repository privacy: use fictional identities and generic examples only. Never
commit customer names, domains, accounts, server names, identifying paths, or diagnostic
output. Keep operational evidence outside tracked files and release artifacts.
A job = "open these workbooks, refresh their data, freeze formulas to values, export per-sheet
PDFs, email the result — on a schedule". A job has one or more workbooks
(`JobConfig.workbooks`), each with per-sheet options (`SheetOptions`: excel / pdf / hidden) and what
happens to the sheets it doesn't include (`unselected_sheets`: remove / hide / keep). One run
builds every workbook in ONE Excel session and sends ONE email.

## Architecture: three executables, one package

Single `src`-layout package `reportflow`, three entry points (see `pyproject.toml`):

| Exe | Module | Stack | Runs as |
|---|---|---|---|
| UI | `reportflow.ui` | PySide6, dark theme only | interactive user |
| Service | `reportflow.service` | FastAPI + APScheduler, hosted by **NSSM** | a Windows service account |
| Worker | `reportflow.worker` | xlwings / pywin32 COM | spawned per run by the service |

Flow: **UI → HTTP (localhost:8787) → Service → spawns one disposable Worker per run.**
The UI never touches Excel or config directly — everything goes through `ui/api_client.py`.
A job's name goes into a URL only through its `_job_path` (quoted whole): raw, Delete on the job
"Boiler#2" deleted the job "Boiler" (0.17.1).
The service writes `request.json`, the worker writes `result.json` (`core/ipc/contract.py`
is the schema; it is the contract between the two processes — `WorkerRequest.workbooks`
in, `WorkerResult.output_xlsx_paths` for local reports and `attachment_paths` for email out). Service and worker ship in one installer, so the
contract can change freely; the CONFIG cannot — old job shapes must keep loading.

- Data root: `%ProgramData%\ReportFlow` (config / logs / state / runs / templates) so the
  service and the interactive user resolve to the **same** dir — never `%APPDATA%`.
  Override with `REPORTFLOW_DATA_DIR` (tests/dev use this). See `core/paths.py`.
- Version is single-sourced from `pyproject.toml`, read at runtime via
  `importlib.metadata.version("reportflow")` (`src/reportflow/__init__.py`). PyInstaller
  specs bundle it with `copy_metadata("reportflow")`. **Never hardcode a version.**

## Hard rules (do not break these)

1. **Never modify or save the SOURCE workbook.** The output is always a copy. There is a
   deliberate guard in `worker/excel.py::save_output` — keep it.
2. **Secrets never touch the config file.** SMTP + service-account passwords go through
   DPAPI/keyring (`core/secrets.py`). Never log a password; never return one from the API.
3. **A testing-stage/test-flagged run can never email production.** The recipient guard
   lives in exactly one place (`core/email/sender.py::resolve_recipients`). Keep it that
   way. Jobs have a lifecycle `stage` ("testing" → "live", `JobConfig.stage`): testing
   jobs email ONLY the Test recipients on every run (manual and scheduled); promotion to
   live (card "Move to production" / `POST /jobs/{name}/stage`) switches runs to production.
   The launcher resolves `is_test` from the stage at fire time (`Launcher._resolve_is_test`).
   Users see the stage through `core/config/models.py::STAGE_LABELS` — "live" is shown as
   **Production** (0.12; "Live" read as "running now" on a paused job). Never show "Live".
4. **Non-mandatory settings stay optional.** `To` is required (an address or an email group);
   `Cc`/`Bcc` optional. Don't make a new setting mandatory without asking.
5. **Every address is emailed once.** Email groups are expanded in exactly one place,
   `core/email/recipients.py::resolve` (To > Cc > Bcc, case-insensitive). The sender and the
   template preview follow that rule; the editor additionally refuses overlaps as they are
   typed (`RecipientSet`, below), with `resolve` as the safety net for old jobs. **Order is
   kept** (0.15): `Recipients.to/cc/bcc` are ONE ordered list each — an address is a string, a
   group `{group = "..."}` (`GroupRef`) — and the email lists people in that order, a group's
   members at its place. Pre-0.15 `to_groups`/`cc_groups`/`bcc_groups` fold in after the
   addresses (`Recipients._fold_legacy_groups`), which is how they were sent. Likewise the
   subject (`[TEST] ` prefix included) comes only from `core/email/render.py::final_subject`,
   which the sender and the template preview share — don't build a subject anywhere else.

## Field-proven gotchas (each cost real debugging — don't regress them)

- **Excel's DCOM identity must be "The launching user" (0.17).** Set to *The interactive
  user*, scheduled runs fail with `0x8000401A` ("the configured identity is incorrect") when
  nobody is logged on, and when someone is, Excel starts in THEIR session and xlwings hands back
  a garbage PID (`pid must be a positive integer (got -1491794384)`). Fixed on the server, not in
  code: dcomcnfg → Microsoft Excel Application → Identity. The worker only records a PID that is
  a live EXCEL.EXE (`worker/excel.py`, 939022e); the plain words are in `core/explain.py`, the
  how-to in the guide's `{#excelidentity}`.
- **A sheet of charts only is not empty (0.17) — a data sheet with a logo is (0.17.1).** Drawings
  excuse a sheet without values only when nothing on it could have brought data when the workbook
  was opened: no values, formulas, queries or tables (`worker/excel.py::_brings_data`, read at
  opening because freezing removes the formulas). Letting any drawing count emailed empty reports.
  In doubt (charts, and formulas that showed nothing at opening either) it is sent with a warning.
- **xlwings closes other people's Excel (0.17.1).** Its `Apps.cleanup` runs `taskkill` on every
  EXCEL.EXE whose window it can't see, after each quit()/kill() and at exit: parallel runs that are
  still starting, everyone else on the server. `worker/excel.py` replaces it on import. We end only
  recorded PIDs, and after a FAILED start those that are surely ours (`_own_new_excels`: new,
  started by COM, our logon, startup mutex held). An Excel whose client dies while it starts stays
  (still there 18 minutes later), so it is in `progress.json` before the run has a handle to it.
- **`book.sheets` is worksheets only (0.17.1).** A chart on its own tab was never removed, hidden
  or found. Use `tab_names()` / `_tab()` (`Workbook.Sheets`) for whatever is about tabs, and
  `_with_cells()` for whatever reads cells. PDFs: export the tab itself, never `Sheet.to_pdf` (it
  prints the whole workbook with the other worksheets hidden), and ungroup first — Excel prints all
  tabs that are selected together. Never `Select` a hidden tab (it fails, and `SelectedSheets` can
  list some) or in a hidden workbook window (Excel can crash). A chart loses its data with its
  sheet, except a pivot chart: don't warn there, its pivot sheet would email all the raw data.
  The sheets a ticked chart reads from stand in for it in the wait, empty and error-cell checks
  (`_sheets_to_watch()`), ticked or not; `#N/A` alone is no error there (a gap in the line).

- **PI DataLink returns `#NAME?` under LocalSystem.** It's a *VSTO* add-in using
  Windows-integrated security: it cannot load with no user profile (the account shows as
  `COMPUTERNAME$`). Every PI cell becomes `#NAME?` — **broken, not empty**, which is why an
  empty-sheet check never caught it. Fix = run the service as a real PI-enabled user
  (in-app: Settings → Service account; or NSSM `ObjectName`). See
  `service/service_account.py`.
- **A real service account is not enough for PI DataLink: VSTO must TRUST it for that
  account** (field, 2026). VSTO refused the add-in — "has not been granted trust …
  not on the inclusion list" — because trust is per account and a service never sees the
  one-time prompt. Every "successful" run then emailed the workbook's last-saved PI values.
  `core/vsto_trust.py` (Settings → Service account → Fix PI DataLink) writes the same
  `HKCU\Software\Microsoft\VSTO\Security\Inclusion\<guid>` entry (`Url`, `PublicKey`) the
  prompt would — verified against Microsoft's `UserInclusionList` — only for HKLM-registered
  PI add-ins, and only inside the service process (its HKCU is the service account's).
- **Trusted is not enough either: Excel can switch PI DataLink off for good (field,
  2026).** Excel crashed (busy 3-job starts, a startup retry killing a hung Excel) while loading
  PI DataLink, so it put PI DataLink on the account's `HKCU\Software\Microsoft\Office\<ver>\
  Excel\Resiliency\DisabledItems` and never loaded it again: `COMAddIn.Connect = True` →
  E_ABORT `0x80004004`, no VSTO message, two months of stale PI reports; clicking Trust fixed
  only PIAFBuilder. `core/excel_disabled.py` removes PI entries (and their `StartupItems` crash
  markers) — never others: the list also holds documents. Matched by text, not by the
  REG_BINARY layout. Same button as trust ("Fix PI DataLink", in the service process). Stop and
  timeouts kill Excel too — a run warning names this cause first. The opt-in "Fix automatically
  before each run" (0.17, `core/pi_fix.py`, shared with the button) runs in `ExcelRun.__enter__`
  INSIDE the startup mutex and BEFORE Excel starts: Excel reads Disabled Items at startup, and
  parallel runs must not fix at once. It never fails a run.
- **The service can't restart itself from inside its own process tree.** NSSM kills the
  tree on stop, so the 0.11 `cmd /c timeout … & nssm restart` helper never restarted it
  after an account change. Now `service_account.schedule_restart` exits with code 75; the
  installer maps that to a stop with an error (`nssm set ReportFlow AppExit 75 Exit`) and
  enables recovery for it (`sc failure` + `sc failureflag 1`), so Windows starts the
  service again under the new logon. Keep those three installer lines with the code.
- **Version looked stale after an in-place upgrade.** Each frozen app bundles a
  *version-stamped* `reportflow-<ver>.dist-info`; Inno's `[Files]` only adds/overwrites and
  never deleted the old folder, so `importlib.metadata` could return the older one. Fixed by
  `[InstallDelete]` in `packaging/innosetup/reportflow.iss`. If you add a new frozen dir,
  add its dist-info to that section.
- **Never save over a `reportflow.toml` that can't be read (0.17.1).** The service then runs on an
  empty default, and "re-save from Settings" — the app's own advice — wiped every job. While
  `ServiceState.config_error` is set every save goes through `require_config()` (409), and so does
  any endpoint before it reads the job list (empty now, the real one a moment later); log clean-up
  waits too. A new save path must do the same, and a window that shows settings and saves them
  asks `system_status()` first (`GET /config` answers with the empty default). The file is kept
  once per content (`.invalid-<date>`) and read again (`recheck_config`) by the 4 s status call when
  its time or size changed, and once a minute whatever they say — a restored backup keeps its date —
  but never while it is still being written. Only `start_empty` replaces it, after one more read.
  A blank file is unreadable, not "no jobs". `ConfigError.reason` is the text users see; keep
  pydantic's copy of the rejected input out of it (someone may have typed a password there).
- **Error cells are delivered, not fatal.** `fail_if_sheet_has_errors` defaults **False**:
  pre-existing `#REF!` etc. are reported as run *warnings* and the report still goes out.
  Strict failing is opt-in. (Real jobs have permanent `#REF!` cells; failing blocked
  delivery.)
- **"Office has detected a problem with this file."** Removing non-selected sheets orphans
  defined names/charts → broken `#REF!` → Office File Validation blocks the file. We purge
  broken `#REF!` defined names after removal; the per-job **Hide** mode (very-hidden sheets)
  is the guaranteed-openable fallback. On the *input* side the same message means
  Mark-of-the-Web → Unblock / Trusted Location (automation still opens it).
- **PI data arrives AFTER Excel says calculation is done — and a spill can COLLAPSE
  mid-recalc.** A fixed sleep froze sheets half-populated (0.6.2 added adaptive settle);
  then a report shipped one sheet empty because the settle judged
  stability with `sig <= prev` over a SUMMED count — a collapsed `PINCompDat` dynamic-array
  spill (count *drops*) read as "stable". The settle now tracks counts **per sheet**
  against **opening baselines** (the template's cached values, captured in
  `open_workbook`): stable = exactly unchanged everywhere, a decrease resets, no sheet may
  sit below its baseline, one bounded 30 s grace past the budget, then a deliver-anyway
  warning naming the lagging sheet. Pure predicate: `worker/excel.py::_settle_verdict`.
- **Never freeze through the clipboard (0.16).** Copy → PasteSpecial hung inside the service
  (session 0: Office's clipboard use is unsupported; every run shares one clipboard, so two
  runs could also paste each other's data) — the 2026-11-24 server hangs all sat in it.
  `worker/freeze.py` reads the used range first (bulk `Formula` + `Value2`; replacing a spill
  anchor clears its children), writes formula results back as values in rectangles, quotes any
  text Excel would re-read when written (a digit, `= + - @ ' #`, TRUE/FALSE — "1-2" became a
  date AND got a date format), and freezes leftovers one by one (a write overlapping part of a
  legacy array is ignored WITHOUT an error). A sheet without formulas is never written.
  Calculation is manual while freezing and always restored (the mode is saved in the file).
- **Stopping a run: kill the worker FIRST, then its Excel — by verified PID (0.16).** Excel is
  started by COM (DCOM launches it), not as the worker's child, so a process-tree kill of the
  worker never reached it: a timed-out run left EXCEL.EXE holding the workbook, and the next run
  opened it read-only. Kill Excel first and the worker's COM retry just starts a new one. The
  worker records itself and every Excel it starts (a retry starts another) in
  `runs/<id>/progress.json`; `core/procs.py::kill_verified` kills one only if PID + image name +
  create time all match (PIDs are reused). Same path for Stop, timeout, service shutdown and
  restart recovery (`Launcher.recover_interrupted`: RUNNING rows the new service doesn't own →
  *interrupted*). Shutdown needs NSSM `AppStopMethodConsole 15000` (installer) to get its time.
- **One admission queue (0.16).** `service/launcher.py` admits a run only when it can take ALL
  its resources at once — its input files (normalised paths), its concurrency group, a global
  slot (cap read live) — first come first served with reservations, so two jobs never open the
  same workbook together (field: both hung) and nothing deadlocks. One run per job
  (`JobBusyError` → 409; the scheduler logs a skip). A waiting run's `waiting_for` is what the
  card shows. Purge must spare `inflight_run_ids()` — queued runs too.
- **A run holds its OUTPUT names until its email is out (0.17.1).** Two jobs with one output
  folder and no `{job}` in the Filename wrote the same files, and one job's recipients were
  emailed the other's report. `_reserve_outputs` looks the names up and takes them in one go
  (`_Slot.outputs`, under `_cv`), from submit to `_forget` — admission is released before
  emailing, and the email reads the files. The later run gets `_<job name>` and a warning; with no
  clash the names are exactly the configured ones. `_files_written` repeats the worker's naming
  (a test compares them): change both together. The scheduler makes its starts on ONE thread
  (`SchedulerService.__init__`; the nightly clean-up has its own): with APScheduler's ten it was
  a race which of two jobs due together got the plain name, another one from day to day.
- **Each run opens a PRIVATE COPY of its workbook (0.16).** A workbook open on someone's PC
  made runs open it read-only (133 runs on the customer server). `worker/private_copy.py`
  copies the last saved file to `runs/<id>/inputs/<n>/<same name>` (share-read works while it
  is open) and rewrites same-folder external links in `xl/externalLinks/_rels/*.rels` to the
  original folder BEFORE opening (no `ChangeLink`: it refreshes and can prompt). The save guard
  protects original and copy. `inputs/` is deleted after the run and by the launcher after
  stop/timeout/recovery, and "Export logs" never includes it (customer data). Opt-out per job
  (`private_copy`) for macros that use `ThisWorkbook.Path`.
- **Old reports are deleted only from `report_files` (0.16).** "Delete this job's reports
  after N days" deletes nothing it didn't record: each run's outputs go into `runs.db`'s
  `report_files` (path NOCASE, mtime, size), kept apart from the run history so the log purge
  can't lose them. A file whose mtime/size changed is someone's — kept and forgotten; the
  newest run's and newest successful run's files are always kept. `core/report_cleanup.py`.
- **Excel persists each sheet's selection into the file** — recipients once opened reports
  with everything highlighted. `collapse_selection` selects A1 per sheet and leaves the first
  selected sheet active before every save.
- **Real-Excel tests: assert after the Excel session ends.** A failing assert inside it keeps
  COM proxies alive in the traceback past CoUninitialize and breaks the next test with RPC
  faults (`tests/worker/test_freeze_excel.py::_freeze_and_measure`). A run's teardown calls
  CoUninitialize on the TEST thread too, so a second Excel the test itself opened is cut off —
  hold a workbook "open elsewhere" from a subprocess (`test_private_copy_excel.py`).
- **A wrapped QLabel next to a nested layout in a form is too tall.** Its size hint assumes a
  narrow width, and a QFormLayout row whose field is a box layout is laid out at that hint —
  a 2-line hint got room for 5 (gap, page scrolling for nothing). Use `kit.WrapLabel` for
  wrapped help text: its hint is its height at its real width.
- **The old `send_report_email` checkbox is gone (0.8.0).** Legacy configs migrate via a
  `JobConfig` before-validator: `send_report_email=True` → `stage="live"`, else testing.
  Never re-add the key; never persist it.
- **Pre-0.11 jobs are single-workbook** (`input_excel_path`, `sheet_names`, job-wide
  `generate_pdf`, `keep_only_selected_sheets`/`unselected_sheets_mode`).
  `core/config/models.py::migrate_legacy_job` turns them into `workbooks[0]` — used by the
  JobConfig validator (config files, imports) and by the editor's `_load`. Never write the old
  keys back.
- **PDF before hiding.** Excel cannot export a hidden sheet, so per workbook the worker runs:
  freeze → empty-check → drop/hide not-included sheets → PDFs → `collapse_selection` over the
  VISIBLE included sheets → hide the included sheets marked Hidden → save
  (`worker/runner.py::_build_workbook`). At least one included sheet must stay visible
  (validated in the model and the editor).
- **Overlapping schedule rules double-fire.** Each cron is its own APScheduler trigger, so
  "daily 06:00" + "Sunday 06:00" would start two runs (two emails). `ui/schedule_compile.py::
  compile_rules` refuses that; keep the check when touching schedules.
- **Never build a job's trigger with `CronTrigger.from_crontab`.** APScheduler counts weekdays from
  0 = Monday and ignores what it can't read after a name, so "1-5" ran Tue–Sat and "MON#1" every
  Monday (0.17.0). `core/cron.py::parse` is the one reading of a rule (standard cron, except that
  day and weekday must both match; errors in plain words), `service/scheduler.py::trigger_for`
  the one way to a trigger. Rules are checked where they are written — the editor and the
  create/update calls, only rules new to the job — never in `JobConfig`: it also validates the
  file at start-up, where one bad rule would drop every job. A saved bad rule is skipped and shown
  on the job's card (`schedule_problems`). Because the numbers moved a day in 0.17.1,
  `cron.numbered_days` puts their days in words into the editor's overview, service.log and, once
  after that update, a list of the jobs at the top of What's new (`weekday_note`).
- **Duplicate / editor round-trip guard.** `tests/ui/test_ui.py::_every_field_job` sets every
  `JobConfig` field and asserts Duplicate and an open-and-save round trip lose nothing. A new
  JobConfig field must be added there (the test fails until it is) — that's the point.
- **Log/dir growth is bounded by `core/maintenance.py::purge_logs`** — startup + nightly
  (03:30) via APScheduler. `SchedulerService.rebuild()` wipes ALL jobs, so the maintenance
  job (and the heartbeat below) is re-registered inside `rebuild`; keep that invariant. Live
  per-process log files and active runs are never deleted.
- **A scheduled start that doesn't happen is recorded (0.17.1).** APScheduler drops one it gets to
  over 5 minutes late (the PC slept) and never sees one that fell due while the service was down:
  the report just didn't come. Both become a FAILED run at the time it was due
  (`Launcher.record_missed_start`, "missed start — …", no log, no steps) with the normal failure
  alert (none when the next start comes within `SOON`: a 15-minute job on a PC that is off at night
  would "fail" every morning) — from the `EVENT_JOB_MISSED` listener, and from `catch_up` after start-up, which looks
  back to the `state/scheduler.alive` mark (`service/missed_starts.py`). Reported, never run late.
  The internal once-a-minute heartbeat touches the mark and also keeps APScheduler's waits short:
  Windows doesn't count the hours asleep, so one long wait ended hours late. (Hence APScheduler's
  limit is 5 minutes plus that one.) Internal ids go in `_INTERNAL_JOB_IDS`. While the settings
  file can't be read there are no jobs: the look-back, the mark and owed alerts then wait for the
  `rebuild` with the real ones. A start that comes late asks the history first (`_made_before`):
  a clock set right after a boot brings the same minute twice.
- **A waiting alert is sent again only while the mail server can't have it (0.17.1).** Once it was
  given the message (`MaybeSentError`: a timeout after DATA) it is over, or a slow server gets the
  same email for two days.
- **Inno Setup / ISPP:** a `{code:Fn}` scripted constant *must* be
  `function Fn(Param: String): String`. Any line whose first non-whitespace char is `#` is
  read as a preprocessor directive — never start a continuation line with `#13#10`.

## Dev workflow

```bash
uv sync --all-extras         # deps (plain `uv sync` removes ruff/mypy/pytest/PyInstaller)
uv run reportflow-service    # run service locally
uv run reportflow-ui         # run the UI
uv run reportflow-build [worker|service|ui|installer|all ...]   # local build
```

**The gate — all four must pass before committing:**

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -m "not excel"
```

- `-m "not excel"` is the CI/default suite. The `excel` marker means "needs a real local
  Excel install"; run `uv run pytest -m excel` locally when touching `worker/excel.py`
  (~2 min, spawns real Excel). Never let a test kill an Excel that has add-ins loaded: Excel then
  puts them on its Disabled Items list, for the developer's own Excel too. The two tests that
  must are skipped unless `REPORTFLOW_TEST_ENDS_EXCEL=1`; look at that list after running them.
- UI tests are pytest-qt offscreen with a `FakeApi` stub (`tests/ui/test_ui.py`) — no
  service, no Excel. Service tests use `tests/service/fake_worker.py` (modes:
  success/fail/crash/hang/warn) and `aiosmtpd` for SMTP.
- Line length 100. Ruff lint: `E,F,I,UP,B,W`.

## Release

New features ship as a **beta first** (owner's workflow since 0.11):

1. Bump `version` in `pyproject.toml` (single source) — `X.Y.Z-beta` for a beta, `X.Y.Z`
   for the final release. `release.yml` fails if the tag disagrees
   (`scripts/check_release_tag.py`).
2. Write the version's section at the top of `src/reportflow/ui/help/whats_new.md`
   (Help → What's new; New / Fixed / Faster, for users). `uv run python scripts/whats_new.py
   X.Y.Z` drafts it from the feat/fix/perf commits — rewrite it. A test fails when the file's
   newest section is older than `pyproject.toml`, and when `ui.spec` misses a help file.
3. Gate green + `uv run pytest -m excel`.
4. Validate the installer builds: `uv run reportflow-build all` (exes + installer;
   finds Inno Setup 7/6 itself, passes the version and the numeric file version a beta
   needs, and refuses `dist\` exes from another version). CI still calls ISCC directly
   (`release.yml`, the runner's preinstalled Inno Setup 6).
5. **Beta:** tag `vX.Y.Z-beta` (any branch) and push it → published as a GitHub
   **pre-release**, never "latest", no CHANGELOG commit. **Final:** merge to `main`, tag
   `vX.Y.Z`, push both → normal release. The in-app updater reads the LATEST release (betas
   are invisible to it) and runs the setup exe with `/SILENT` (so installer wizard pages,
   incl. the welcome page, never show on that path). Beta release notes cover changes since the previous release tag. Final release notes cover
   changes since the previous stable tag. `scripts/release_notes.py` generates one version
   section and omits internal commit categories. A final release
   regenerates `CHANGELOG.md` and commits it to `main` as the actions bot (`[skip ci]`) —
   don't edit that file by hand.

Betas are **never numbered** (owner's rule): a fix to `v0.11.0-beta` ships as
`v0.11.1-beta` — bump the version, don't use `-beta.2`.

Commits: author Viren Hirpara, **no co-author trailer**.

Repo: `github.com/viru185/ReportFlow` · Inno AppId `{7F3C6A20-9B4E-4E2A-9C1D-REPORTFLOW01}`
(the uninstall registry key is that AppId + `_is1`).

## Conventions

- Comments explain *why* / non-obvious constraints, not what the next line does. Match the
  surrounding density — this codebase comments the reasoning behind field fixes.
- Docstrings on modules explain the module's role and the reasoning behind its design.
- User-facing copy avoids jargon: prefer "Build only" over "Dry run", say exactly what will
  and won't happen (see the email hint in `ui/windows/job_editor.py`).
- UI principle (from the product owner): simple, functional, minimum wasted space, any level
  of user should manage. **If one click can do the job, don't make it two** — no dropdown
  menus for primary actions. Owner-approved amendment (2026-07-23): *occasional* job-card
  actions (Open report / Edit / Logs / Duplicate / Pause / Delete) live behind the card's ⋯
  menu; only daily actions (Run, Build only, Move to production/Resume) stay as visible
  buttons. Don't
  "fix" that back to a button row — 9+ visible buttons per card was the problem.
- **The owner is very sensitive to unpolished UI.** After ANY UI change: run the full gate,
  then render the changed screens (offscreen `QWidget.grab()` with the real Windows fonts) in
  their empty / typical / many-items / error states at the editor default 900×680, 1280×800
  and the dialog's minimum size, check them (8/12/16 spacing, no clipping or sideways scroll,
  no overlapping corners, colours only from `style.py` tokens), fix, and only then move on.
  When there are several reasonable designs, ask; suggest extra UX improvements for the owner
  to decide rather than slipping them in. Use REALISTIC data (8+ long-named workbooks, a long or
  UNC path, 15 sheets, long addresses) and also render at 150% (`QT_SCALE_FACTOR=1.5`, the
  owner's laptop) — 0.13 passed QC on `C:/a.xlsx` fixtures and broke on real names. Grab the
  popups too (menus, tooltips, dropdown / completer lists, popovers).

## UI building blocks (0.13, kit in 0.14)

- **Build UI from `ui/kit`, never raw widgets.** `Button(variant=primary|secondary|quiet|danger|
  quiet-danger|dashed)`, `SegmentButton`+`segmented`, `IconButton(variant=icon|icon-danger|close|
  dismiss|tool)`, `ComboBox` (rounded drop-below list, middle-elided text, wheel only when
  focused), `SpinBox`/`TimeEdit`, `ListWidget`/`TableWidget`/`ScrollArea` (pixel + smooth
  scroll, never sideways), `Menu`, `Popover` (frameless Qt.Popup panel under its anchor: Esc or
  a click outside closes it — the app's replacement for small dialogs), `ElidedLabel`,
  `PathLabel`, `Tag`, `breakable()`, `Reorder` (0.15, below). The look stays in `style.py`, keyed by the `variant` /
  `tag` / `badge` / `tone` / `banner` properties — colours only from its tokens.
  `tests/ui/test_kit_usage.py` fails on raw `QPushButton(`, `QComboBox(`, `QMenu(`… or
  `setStyleSheet(` outside `kit/` and `style.py` (an inline stylesheet also restyles that
  widget's tooltip — the 0.13 amber square tooltip).
- **Rounded popups need translucent windows, set BEFORE the first show** (`kit.popups.
  round_popup`); `kit.chrome.install_chrome` (run by `apply_theme`) does it for Qt's own menus
  and tooltips at Polish time. A translucent top-level QAbstractScrollArea paints NO stylesheet
  background — so a QCompleter gets `kit.views.PopupList`, which paints its own panel
  (`styled_completer`). QCompleter.setPopup replaces the item delegate: set yours after it.
- **Never let QCompleter handle Enter in a field that rebuilds its model on change.** It
  forwards Return to the line edit (editingFinished) and then completes a remembered row number
  — after the first add rebuilt the list, the next address had moved into that row (0.13: one
  Enter added two people). `RecipientField` filters the popup's Return/Enter/Tab itself, and
  commits typed text on FocusOut, not editingFinished. `_enter_row()` decides what Enter adds and
  is also what is drawn highlighted: row 0 only for a part of a name, never for a whole address
  (0.17.1: "ian.smith@…" + Enter added brian.smith@…).

- **Feedback, `ui/feedback.py`.** Information and success → `toast()` (fades, stacks, optional
  Undo action). Validation → `set_field_error(widget, message, help_anchor)` under the field
  (with a "Learn more" link to that Help section) + `mark_tab_errors()` dots; the dialog switches
  to the first bad tab. `field_error()` returns the plain message. Decisions (delete / discard / move to production) and
  errors with long details stay `QMessageBox`. Don't add OK pop-ups for good news.
- **`FormDialog`** (job editor, Settings, template editor): Enter is swallowed (it never closes
  a form — the owner's bug report), Ctrl+S saves, F1 opens Help at `help_anchor()`, Esc / Cancel
  / × go through `confirm_discard` when the canonical `_dirty_key()` changed, and geometry is
  remembered (QSettings, IniFormat). `tests/ui/conftest.py` isolates QSettings and auto-answers
  the discard prompt so qtbot teardown never blocks.
- **Recipients, `ui/recipient_field.py::RecipientSet`.** One coordinator per To/Cc/Bcc set:
  `vet()` refuses duplicates and addresses a group in the set already covers, a new group
  removes the chips it covers (with Undo, back in place) but never demotes from a higher field,
  and the completers leave out everything already included. `set_entries()` NEVER applies these
  rules — loading a job must not change it (or fire the unsaved-changes prompt). Chips (0.15):
  drag within / between boxes of one set, double-click or F2 edits an address in place, a
  right-click menu, ←/→/Alt+←/→/Delete. A move or an edit goes through `vet(..., ignore=chip)`;
  chips are rebuilt only AFTER `QDrag.exec` / `Menu.exec` return (never inside the nested
  loop). The in-place editor's QSS `min-height` must keep it at the chip's 24 px — a min above
  its fixed height broke the box's height-for-width (rows clipped). Double-clicking a group
  chip opens `ui/group_editor.py::EmailGroupDialog` (saves to Settings at once; the editor renames
  its chips); `group_name_problem` is the one name rule, shared with Settings. There is no global
  test-recipient fallback (removed 0.14; `TestSettings` drops an old `recipients` key on load).
- **Workbooks.** `_WorkbookState` is the single source of truth: table edits write straight
  into the current workbook's state (no commit-on-switch — a background result merged into the
  visible workbook would be overwritten). Sheets are read by `ui/sheet_loader.py`: `PoolExecutor`
  (2 threads, one short-lived `ApiClient` per read, results via an app-lifetime bridge — never a
  QThread per request: destroying a running QThread aborts the process); the newest request per
  workbook wins; mark "reading" BEFORE requesting (an inline result can arrive first). 404 =
  missing, other errors = unreadable, no response = offline (a stopped service must never mark
  files missing). `merge_sheets` keeps included sheets that vanished as `missing` rows and only
  auto-ticks a fresh workbook. Tests use `InlineExecutor` / `ManualExecutor`.
- **Output card** (`ui/windows/output_preview.py`): `plan_outputs()` mirrors the service's
  naming (the `_{workbook}` suffix, `_email.xlsx`, `_<sheet>.pdf` or one combined `.pdf`) for the
  workbook chosen on the card — change both together.
- **Reordering lists, `ui/kit/reorder.py::Reorder`** (0.15: workbooks, schedules, job cards):
  the host gives `rows()` and handles `moved(from, to)`; `attach(row, inset=…)` puts the grip
  in the row's left margin (rows keep a 16 px left margin for it), `keys()` adds Alt+↑/↓.
  `moved` is emitted on the next loop turn, so a host may rebuild the rows (and their
  shortcuts) safely; while `dragging`, don't rebuild (the dashboard defers its refresh). Show
  shortcut keys in menus as text after a tab (`"Move up	Alt+↑"`), never `setShortcut` — the
  same key on every card's menu is ambiguous and Qt then runs none of them. The dashboard order
  is saved by `POST /jobs/reorder` (all names once, else 409 → reload).
- **Schedules:** `schedule_compile.find_conflicts()` is the one clash rule (same rule twice,
  daily vs any dated rule at that time, same weekday/day-of-month, identical crons); the card
  shows it (or what is wrong with a custom rule) and Save refuses. Weekly-vs-monthly dates that
  only sometimes meet are allowed — the service's `SchedulerService._fire` starts a job at most
  once per minute.
- **Send test email:** `POST /email/send-test` → `core.email.sender.send_template_test` (sample
  context like the preview, `[TEST]` subject, no attachments). The UI sends on a
  parentless QThread started with `ui/threads.py::start` (as every QThread must be: destroying a
  running one ends the app without a word — *Later* during an update download did).
- **Placeholders (0.17): one registry, `core/placeholders.py`** — name, group, value, default
  format per target (`file` / `text`), presets. `{name}`, `{name±N}` (in the placeholder's unit),
  `{name:format}` with Excel TEXT() codes. `OUTPUT_NAME_TOKENS` and `render.PLACEHOLDERS` are
  views of it; the launcher's file names, the email context, the picker
  (`ui/placeholder_picker.py`: Format… page, ready formats, Build your own, Replace with the
  cursor on a token), the Help tables and the "Each run creates" card all read it — add a
  placeholder there, nowhere else. Single-brace tokens in subject/body expand AFTER Jinja; the
  old `{{ today }}` forms must keep giving byte-identical text (golden test). File names go
  through `sanitize_file`; `unknown_message` is the one "{dat} isn't a placeholder" sentence.
- **Plain-language runs (0.17):** `core/explain.py` is the one catalogue that turns an error,
  warning or email note into `Plain(headline, todo, help, tone, detail)` — rules built from real
  field strings (tests use them verbatim). Add a rule there for a new known failure, with a
  `help` anchor that exists in the guide (a test checks every one). Never drop technical text:
  the run history's folded Technical log shows it all. Steps: `worker/progress.py` records
  `RunStep`s (`step()` / `warn()` / `end()`), the launcher adds waits and email, `RunRecord.steps`
  is a JSON column; per-sheet steps fold in `explain.fold_steps`. `explain.last_step` skips the
  alert steps the service appends after a run. A rule's fixed headline is a `str.format` template;
  a callable's result is a finished sentence and is never formatted again (a sheet named
  "Unit {A}" emptied the dashboard, 0.17.1). Lists and alerts call `explain.run_or_raw`, so one
  odd run can't take the others with it.
- **Failure alerts (0.17):** `core/email/alerts.py` — scheduled runs only, FAILURE_STATUSES,
  the job's TEST recipients via `resolve_recipients(is_test=True)` (never production), same
  problem not repeated within 24 h, one "working again". State is only the run history: an
  alert is a step on the failed run. Switch: `[app] failure_alerts` (default on).
- **An alert that is due is saved before it is sent (0.17.1).** `Launcher._owe_alert` adds it to
  the run as an OPEN step (state "running"). A stopping service must not send (it has seconds) and
  leaves the step open — a run cut off by an update or a Windows restart used to alert nobody. The
  next start sends every open one on a thread (`Launcher.recovery_alerts`), tries again while the
  mail server can't be reached, and closes the ones with no point any more (`alerts.not_needed`;
  its two days count only since the service is up: a weekend switched off must not eat an alert).
  A run without an open step is never alerted later: history from 0.17.0 must stay quiet.
- **A mail server can refuse SOME recipients (0.17.1).** `smtplib.sendmail` raises only when it
  refuses all of them; otherwise it RETURNS the refused ones. `send_message` passes them on —
  never ignore its return value: runs said "sent to 3" when one address had got nothing. The run
  stays a success with `email_sent`, a warning and "sent to 2 of 3 … — refused: …" as its note.
- **Tooltips:** a plain tooltip line over 90 characters is shown wrapped by the app filter in
  `ui/kit/chrome.py`; the widget's own text is untouched (tests compare it).
- **Help** is `ui/help/user_guide.md` (bundled via `ui.spec` datas). Headings carry ids
  (`## Schedules {#schedule}`) used by F1, "? Help for this tab" (`FormDialog.footer_with_help`),
  Learn more links and `#links`; `<!-- placeholders -->`, `<!-- recipes -->`,
  `<!-- output-tokens -->`, `<!-- date-formats -->` are filled at load. Don't write `<job>` in
  prose: the Markdown renderer takes it for a tag and swallows what follows. `tests/ui/test_help.py`
  guards every anchor and a list of facts the old guide taught — keep both when editing it.


## Attachment and PI activation invariants (0.11.1 beta)

- Email uses only the worker's explicit `attachment_paths`, never local `output_xlsx_paths`.
  The local `.xlsx` is retained; the `_email.xlsx` contains exactly Excel-ticked sheets.
  Removal is verified before delivery. PDF exports run before sheet pruning/hiding so
  formula dependencies and print layout are intact. Combined PDFs are per workbook.
- `require_pi_datalink` is optional and separate from ordinary error-cell strictness.
  Failure to activate PI can never be considered successful when this setting is enabled,
  including workbooks containing cached or manually pasted values.
- VSTO diagnostics run under the existing worker token, use process-local environment
  settings, suppress dialogs, and capture only current PI-related, redacted evidence.
  A real service-account identity alone is not proof that VSTO activation works.
- Keep the original input path across SaveAs operations; every save must preserve it.
  Historical run records have `attachment_paths=None`; a new empty list means explicitly
  no attachments. Never fall back from an empty delivery manifest to local Excel files.
