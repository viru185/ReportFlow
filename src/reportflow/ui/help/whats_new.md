# What's new in ReportFlow

## 0.17.1

### Please check

- **Weekday numbers in a custom schedule** now mean the usual days: 1 is Monday, 5 is Friday,
  0 or 7 is Sunday. Until now every number ran a day late, so `1-5` ran Tuesday to Saturday. If
  you had set the numbers one lower to make up for it, change them back. Names such as `MON-FRI`
  were always right. A job's Schedule tab now shows the days in words.
- **A chart on its own tab** is now sent only when you tick it, like any other sheet. Until now it
  was always in the emailed Excel file and in the PDFs, and ticking it failed the run.

### Fixed

**Reports and Excel**

- When a report finished, ReportFlow could close other people's Excel on the same server, with
  their unsaved work. It now closes only the Excel it started itself.
- Two jobs that save the same file name in the same folder could email each other's report. The
  second one now gets its job's name added, and the run says so.
- A data sheet that comes out empty fails the run again, even when a logo or chart is still on it.

**Schedules and failure alerts**

- A scheduled report that couldn't start because the computer was off or asleep, or because
  ReportFlow wasn't running, now shows as failed and sends a failure alert. Until now it was
  silently skipped. If ReportFlow is back within 5 minutes, the report still starts.
- A scheduled run that was cut off by a restart or an update now sends its failure alert once
  ReportFlow is running again. So does one that ReportFlow couldn't start at all, for example
  because an antivirus had removed one of its files.
- A custom schedule that can't run, such as hour 25 or 31 February, can't be saved any more: the
  editor says what is wrong. If a job already has one, its card says **Schedule problem**.

**Emails and recipients**

- When the mail server refuses some of the recipients, the run now names them and says how many
  people got the report. Until now it said everybody did.
- **Enter** in a recipient box adds exactly the address you typed, not a similar one from the list.
- Clicks right after changing an address in place no longer get lost.

**Jobs and settings**

- Run, Edit, Delete and the other buttons work for jobs with `#` or `%` in their name. Until now
  they could reach a different job.
- If the settings file is damaged, ReportFlow no longer overwrites it and your jobs are not lost.
  The dashboard says what is wrong, and loads the jobs by itself once the file is repaired.
- Settings opened while the ReportFlow service was restarting showed standard values, and Save then
  replaced your real settings with them. Save is now switched off there.
- Curly brackets in a sheet name no longer make the job list disappear.
- **Later** while an update is downloading no longer closes ReportFlow.

## 0.17.0

### New

- **Run history in plain words.** Logs on a job card now says what happened and what to do
  — "Excel couldn't start because nobody was logged on to the server" instead of an error
  code — with a Learn more link into the guide. Below it: things to check, each step with
  ✓ ⚠ ✗ and how long it took, and the files and email. The full technical log is still
  there, folded under **Technical log (for support)**. A failed job's card says why in one line.
- **Failure alerts.** When a scheduled run fails, the job's **Test recipients** get an email
  saying what happened and what to do, and another when it works again. Production
  recipients never get these. On by default; File → Settings → Email.
- **Any date format, without codes.** In **Insert placeholder**, click **Format…** next to a
  date: pick the day (today, yesterday, last month, last week…), then a ready format such as
  2026.12.16 or 16-Dec-2026, or build your own. The same placeholders now work in the file
  name, the subject and the email body: `{date:dd.mm.yyyy}`, `{month-1}`. A typo such as
  `{dat}` is pointed out.
- **Fix PI DataLink automatically before each run** — a tick next to the Fix PI DataLink
  button (Settings → Service account). Off by default.
- **The guide is easier to find:** a **Guide** button on the main window, and
  **? Help for this tab** in a job's editor and in Settings.

### Changed

- The sheet columns are now called **Use in report**, **Email as Excel**, **Email as PDF** and
  **Hide in Excel**, with an example under the table.
- The Email tab starts with the subject and the email's content; Cc and Bcc are folded behind
  **+ Cc** / **+ Bcc** until you need them.
- Long tooltips wrap instead of running off the screen.

### Fixed

- A sheet with only charts on it no longer fails the run as "empty".
- A run no longer fails when Windows reports a wrong number for Excel (seen when Excel is set
  to start as the logged-on user).

## 0.16.0

### New

- **Stop a running job.** While a job runs, **Stop** takes the place of *Build only* on its
  card — also in the card's ⋯ menu and in the run history. ReportFlow asks first, closes
  Excel, emails nothing, and records the run as *Stopped*, with who stopped it and when.
- **See what a run is doing.** A running card shows the current step and how long it has
  taken ("Freezing values on 'Problem Points' · 3m 40s"); a waiting card says what it is
  waiting for. The run history keeps the last step of a run that was stopped, timed out or
  interrupted.
- **A private copy of each workbook.** Each run copies the latest saved workbook into its own
  folder and builds from that copy. Someone having the file open no longer makes the run
  read-only, and the original is never changed. On by default (job → Advanced).
- **Delete old reports.** Optional, per job (Output tab): delete the reports ReportFlow made
  for the job once they are a number of days old. The newest report is always kept, and
  nothing else in the folder is ever touched. Off by default.
- **What's new** — this window, under Help. It also opens once after an update.

### Fixed

- A run could hang for good while freezing formulas to values — for example with a filter
  on a sheet. Values are now frozen without the Windows clipboard, so that step can't block.
- A run that timed out or was stopped now closes its Excel, so the next run no longer finds
  the workbook still open (and opens it read-only).
- A run cut off by a service restart is marked *Interrupted*, with the step it was at,
  instead of showing "running" forever.
- Jobs that use the same workbook take turns instead of colliding, and a job can't be
  started again while it is still running or waiting.
- Stopping or updating the service ends its runs cleanly.
- **PI DataLink switched off by Excel.** After Excel crashes while loading PI DataLink, it
  silently stops loading it for that account — reports then go out with last-saved PI values.
  Settings now says so, runs warn about it, and **Fix PI DataLink** (formerly *Trust PI
  DataLink*) switches it back on along with trusting it.

## 0.15.0

### New

- **Drag to reorder** workbooks, schedules and job cards — a grip shows on hover, and the
  ⋯ menus have Move up and Move down.
- **Recipients keep their order.** Drag email chips within and between To, Cc and Bcc,
  double-click a typed address to edit it, and right-click a chip for more.

## 0.14.1

### Fixed

- A sheet ticked again shows its tick, and the tick columns in the sheets table are evenly
  spaced.

## 0.14.0

### New

- **Email groups**, with suggestions as you type addresses, groups and concurrency groups.
- The promoted stage is called **Production**; paused job cards are dimmed.
- **Trust PI DataLink** for the service account from Settings.
- Add several workbooks in one go, with a warning for duplicates.
- **Insert placeholder** for the email subject and the output file name.
- A large **template editor** with a live preview, as the Testing or the Production email.
- The **Help guide**, with sections, search and "Learn more" links from field errors.
- An **"Each run creates"** card on the Output tab, and schedule clashes on the job card.
- Fading notices instead of OK pop-ups, and forms that ask before discarding edits.

### Fixed

- The service restarts after the account is changed in the app.
- The 32- and 64-bit PI DataLink copies are labelled by their Excel.

## 0.11

### New

- **Several workbooks per job**, with per-sheet PDF and hidden options.
- **Several schedules per job.**
- Rename a job from its editor.
- Date placeholders such as `{{ today }}`, also in the subject.
- Load the email template from an .html file, optionally kept linked.
- The run time in the default output file name.
