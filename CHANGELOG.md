# Changelog

All notable changes to ReportFlow are documented here.
## [0.17.1] - 2026-12-23

### Bug Fixes
- Enter in a recipient box never adds a lookalike
- Later during an update download no longer ends the app
- Read custom schedules as standard cron, so 1 is Monday
- Refuse custom rules that can't run, show saved ones
- Keep every saved rule that ran on the right dates
- Name the days of weekday numbers after the update
- A job action reaches the job it names, whatever is in the name
- Braces in a sheet name no longer empty the dashboard
- A settings file changed by hand never stops the service
- Nothing is saved over a settings file that can't be read
- No email group is edited while the settings file can't be read
- A run names the recipients the mail server refused
- Two jobs running at once never share report files
- A run cut off by the service stopping still sends its alert
- A scheduled start that never happened is recorded and alerted
- Starts come in a fixed order, and none is lost on the way
- The run history follows a run until its emails are out
- A weekend switched off no longer drops a failure alert
- Never close other Excel programs
- Treat a chart on its own tab like a sheet
- A logo no longer hides an empty data sheet
- Export PDFs when a hidden tab is selected with others
- Say only where a chart on its own tab is really broken
- Send a chart page with blank formulas with a warning
- No errors from a window that was just closed
- A chart on its own tab without its data is not a success
- Never save settings that could not be loaded
- A closed run history stops asking, and shows sheet names as they are
- Keep a clashing report off source workbooks, and alerts to one each
- Say it plainly for sheets with an apostrophe in their name too
- Always alert when ReportFlow couldn't start a report

### Chores
- Prepare 0.17.1

### Documentation
- Weekday numbers, refused rules and the Schedule problem line
- What's new 0.17.1

### Tests
- Give the fake worker time to start on a busy computer
- The stand-in Excel answers the empty-sheet check
- Never end an Excel that has the developer's add-ins loaded
- Run the two tests that end an Excel by force only when asked

## [0.17.0] - 2026-12-17

### Bug Fixes
- A sheet of charts only is not "empty"
- Never fail a run on a bogus Excel PID
- The dashboard opens with focus on + New Job, not Guide

### Chores
- Prepare 0.17.0

### Documentation
- 0.17 — one placeholder syntax, plain run history, failure alerts

### Features
- Fix PI DataLink automatically before each run (off by default)
- One placeholder registry, with any date format, for every field
- Pick a date's day and format in Insert placeholder
- Record each run's steps and say what happened in plain words
- Run history tells each run's story in plain words
- Email a job's Test recipients when a scheduled run fails
- Plain sheet columns, Email tab content first, the guide in sight

## [0.16.0] - 2026-11-24

### Bug Fixes
- Freeze formulas to values without the clipboard

### Chores
- 0.16.0-beta
- Prepare 0.16.0

### Documentation
- The 0.16 round in the user guide, the README and the project guide

### Features
- Stopped and interrupted runs
- Stop a run, one queue, close Excel on stop and timeout
- Stop and what a run is doing, on the card and in the history
- Recover runs cut off by a restart; stop runs cleanly
- Open a private copy of each workbook
- Delete a job's old reports after N days (off by default)
- What's new, under Help and once after an update
- Fix PI DataLink also switches it back on in Excel

## [0.15.0] - 2026-11-21

### Chores
- 0.15.0-beta
- Prepare 0.15.0

### Documentation
- The 0.15 ordering round in the project guide
- Ordering and in-place editing in the README

### Features
- Recipients keep their order; arrange, move and edit chips
- Drag to reorder workbooks, schedules and job cards

## [0.14.1] - 2026-11-21

### Bug Fixes
- A sheet ticked again shows its tick
- Evenly spaced tick columns in the sheets table

### Chores
- Prepare 0.14.1

## [0.14.0] - 2026-11-21

### Bug Fixes
- Restart the service after an in-app account change
- Label the 32- and 64-bit PI DataLink copies by Excel
- One Enter adds one suggestion; edit a group from its chip
- Tab panel corners are drawn whole; no empty pill on "Saved in"

### Build
- One uv command for local exe and installer builds
- Run the build as the reportflow-build console script
- Bundle every icon in assets/, not a hand-kept list

### Chores
- Prepare 0.12.0-beta
- 0.13.0-beta
- 0.14.0-beta
- Prepare 0.14.0

### Documentation
- Email groups, Production stage, PI trust and 0.12 changes
- The 0.13 UI round in the README and the project guide
- The 0.14 UI round in the README, the user guide and the project guide

### Features
- Trust PI DataLink for the service account from Settings
- Email groups, recipient autocomplete and concurrency-group suggestions
- Call the promoted stage "Production" and dim paused job cards
- Preview the template as the Testing or the Production email
- Add several workbooks in one go and warn about duplicates
- Forms never close on Enter, ask before discarding edits, and fix dropdown corners
- Recipient chips with their own x, one person per list, focused suggestions
- Insert placeholder picker for the subject and the output file name
- A large template editor with a live, side-by-side preview
- Workbook list with automatic sheets, drag-and-drop, Replace and Remove
- Compact cards; + Add time opens a picker, so every time shown runs
- Problems shown on their fields, fading notices instead of OK popups
- A Markdown user guide with sections, search and callouts
- One component kit for every window
- A useful About page, and tabs that join their page
- Placeholder popover and Send test from the template editor
- An "Each run creates" card, and schedule clashes on the card
- "Learn more" on field errors opens the matching Help section

### Tests
- Put the repo root on pytest's path so CI collects the suite again

## [0.11.4] - 2026-11-16

### Bug Fixes
- Keep a job card's ⋯ menu open across the dashboard auto-refresh
- Duplicate copies everything, including the email template
- Align job indicators and show paused job run status
- Limit beta notes to changes since the previous release

### CI/CD
- Publish beta tags (vX.Y.Z-beta.N) as GitHub pre-releases

### Chores
- Un-numbered betas (vX.Y.Z-beta); version 0.11.0-beta
- Prepare 0.11.2-beta release
- Prepare 0.11.3-beta release
- Prepare 0.11.4-beta
- Prepare 0.11.4

### Documentation
- 0.11 — workbooks, per-sheet options, schedules, placeholders, beta releases; bump version to 0.11.0-beta.1

### Features
- Several workbooks per job, with per-sheet PDF and hidden options
- Put the run time in the default output filename
- Explain the time limit and the add-in wait right on the Advanced tab
- Combine several schedules in one job, delete times and rules in one click
- Rename a job from its editor
- Date placeholders like {{ today }}, placeholders in the subject, and a how-to guide
- Load the email template from an .html file, optionally kept linked
- Turn the startup update check off by default; order betas correctly
- Add job card edit and context menu shortcuts

### Tests
- Make the purge db-rows test independent of today's date

## [0.10.1] - 2026-07-23

### Bug Fixes
- Two WizardSilent guards in reportflow.iss — on a silent upgrade the account is already configured from the prior install, so leave it untouched:

## [0.10.0] - 2026-07-23

### Documentation
- 0.10.0 — card edge/⋯ menu and two-column Settings in README/help; bump version

### Features
- Declutter job cards — status edge, one pill, 3 buttons + ⋯ menu
- Two-column Settings dialog so it fits on screen

## [0.9.0] - 2026-07-22

### Features
- Job summaries expose next run time and last successful report
- Unmissable disabled cards; running lockout; pause/resume, open-report, duplicate

## [0.8.0] - 2026-07-22

### Bug Fixes
- Add spacing to log switcher buttons (service, ui, worker)
- Report emails render a real Duration; persist warnings across restarts
- Per-sheet settle with opening baselines; collapse output selection to A1

### CI/CD
- Actually update CHANGELOG.md — regenerate + commit back on release

### Documentation
- Add CLAUDE.md — project guide that travels with the repo
- 0.8.0 — lifecycle, log cleanup, duration in help/README/CLAUDE.md; bump version

### Features
- Testing→Live job lifecycle replaces the email opt-in checkbox
- New-job sheet discovery ticks all sheets by default
- Log cleanup — auto-purge on retention, Delete old / Delete ALL actions

## [0.7.0] - 2026-07-12

### Features
- 0.7.0 — in-app service-account setup, upgrade/version fixes, UI simplification

## [0.6.2] - 2026-07-11

### Features
- 0.6.2 — deliver despite error cells, openable output, complete PI data

## [0.6.1] - 2026-07-11

### Bug Fixes
- Installer [Code] compile errors (service-account page + update banner)

### Build
- Bundle set-service-account.ps1 in the installer

### Features
- 0.6.1 UI polish — coloured/searchable logs, decluttered menus, smarter browse, installer UX

## [0.6.0] - 2026-07-11

### Features
- Fix PI DataLink #NAME? at the root — run-as-user + honest error-cell validation

## [0.5.0] - 2026-07-09

### Bug Fixes
- Capture sheet name before deleting it (COM object dies on delete)

### Chores
- Hardcorded wait time is removed.
- Ignore local build binary.
- : bump version 0.4.1 > 0.5.0

### Documentation
- Document the new output-safety and debug options in the in-app help

### Features
- PI-parity worker recipe, output safety, debug logging, no-auth SMTP test

### Refactor
- Single-source the version in pyproject.toml

## [0.4.3] - 2026-07-07

### Bug Fixes
- Trying to fix the empty excel problem

### Chores
- Bump version to 0.4.3

## [0.4.2] - 2026-07-07

### Chores
- Bump version to 0.4.2

### Features
- Add fail_if_sheet_empty option and enable debug logging in job settings

## [0.4.1] - 2026-07-07

### Chores
- Hardcord 10 sec wait
- Bump version to 0.4.1

## [0.4.0] - 2026-07-07

### Chores
- Bump version to 0.4.0

### Features
- PI DataLink support (COM add-ins + full rebuild) and email transparency

## [0.3.1] - 2026-07-07

### Bug Fixes
- Resolve the worker exe from the installed layout (WinError 2 in the field)

### Chores
- Bump version to 0.3.1

## [0.3.0] - 2026-07-07

### Bug Fixes
- Bypass system proxies for the local API client

### Chores
- Bump version to 0.3.0

### Features
- SMTP test, compact tabbed editor, import/export, updater, and UX batch

## [0.2.1] - 2026-07-06

### Bug Fixes
- Dark theme with explicit colors for all widgets

### Chores
- Bump version to 0.2.1

## [0.2.0] - 2026-07-06

### CI/CD
- Fetch NSSM via Chocolatey (nssm.cc returns frequent 503s)

### Chores
- Bump version to 0.2.0

### Documentation
- Add complete user and developer guide to README

### Features
- UI/UX overhaul — dashboard, visual scheduler, settings, in-app help **(breaking)**

## [0.1.0] - 2026-07-06

### Build
- Slim the UI PyInstaller bundle (680MB -> 134MB)

### Features
- Initial ReportFlow implementation

