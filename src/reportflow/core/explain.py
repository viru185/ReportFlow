"""Plain words for a run: what happened, and what to do about it (0.17).

One catalogue turns the technical text a run records — its error summary, warnings, email
note and steps — into a sentence a plant user understands and the next thing to try. The
technical text itself is never changed or dropped: the run history keeps it, word for word,
under "Technical log (for support)", and the log files are untouched.

Built from real field runs and from every message the worker and the service can write. Text
the catalogue doesn't know falls back to "ReportFlow stopped while <step>" with the first line
of the technical text.

Pure (no Qt, no I/O but a log line): the run history, the dashboard card and the failure email
all use it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from loguru import logger

Tone = Literal["success", "warning", "error", "info"]

# Fixes the catalogue points at, said the same way everywhere.
_FIX_PI = (
    "Open Settings → Service account → Fix PI DataLink (or tick “Fix automatically before "
    "each run” there), then run the job again."
)
_EXPORT_LOGS = "If it happens again, use Logs → Export logs to zip and send the file to support."
_TIMEOUT_TODO = (
    "If the report is simply large, raise Time limit in Edit → Advanced. If it usually "
    "finishes quickly, run it by hand and watch what it waits for."
)
_DCOM = (
    "Ask IT to set Excel's DCOM identity to “The launching user”: run dcomcnfg → Component "
    "Services → Computers → My Computer → DCOM Config → Microsoft Excel Application → "
    "Properties → Identity."
)


@dataclass(frozen=True)
class Plain:
    """One thing said plainly: a headline, what to do, and the guide section for more."""

    headline: str
    todo: str = ""
    help: str | None = None  # user-guide anchor ("Learn more")
    tone: Tone = "error"
    detail: str = ""  # the first line of technical text the catalogue didn't know


@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern[str]
    headline: str | Callable[[re.Match[str]], str]
    todo: str = ""
    help: str | None = None

    def apply(self, text: str, tone: Tone) -> Plain | None:
        match = self.pattern.search(text)
        if match is None:
            return None
        # Only the catalogue's own fixed text is a template. A callable's sentence is finished
        # and already holds the user's names: formatting it again failed on a sheet called
        # "Unit {A}". (``todo`` is never one either — "add {workbook} to the file name".)
        if callable(self.headline):
            headline = self.headline(match)
        else:
            headline = self.headline.format(**match.groupdict())
        return Plain(headline, self.todo, self.help, tone)


def _rule(
    pattern: str,
    headline: str | Callable[[re.Match[str]], str],
    todo: str = "",
    help: str | None = None,
) -> _Rule:
    return _Rule(re.compile(pattern, re.IGNORECASE | re.DOTALL), headline, todo, help)


def _cells(match: re.Match[str]) -> str:
    n = int(match.group("n"))
    sheet = match.group("sheet")
    kinds = match.group("kinds")
    cells = f"{n} cell{'' if n == 1 else 's'}"
    verb = "shows" if n == 1 else "show"
    return f"{cells} on “{sheet}” {verb} Excel errors ({kinds}) — sent anyway."


# A sheet's name as the worker writes it: repr() puts "Bob's" in double quotes.
_SHEET = r"sheet (?P<q>['\"])(?P<sheet>.+?)(?P=q)"

# How the error of a scheduled start that never happened begins (Launcher.record_missed_start).
MISSED_START = "missed start"
NOT_STARTED = "could not be started"  # … when ReportFlow was there and failed to

# Why a run failed — first match wins, so the specific comes before the general.
_FAILURES: list[_Rule] = [
    _rule(
        rf"^{MISSED_START}\b.*{NOT_STARTED}",
        "ReportFlow couldn't start this report.",
        "Click Run on the job's card to try again. " + _EXPORT_LOGS,
        "troubleshooting",
    ),
    _rule(
        rf"^{MISSED_START}\b.*settings file",
        "This report didn't start: ReportFlow couldn't read its settings file when it was due.",
        "If you still need it, click Run on the job's card.",
        "schedule",
    ),
    _rule(
        # Without the times: alerts take the same headline for the same problem.
        rf"^{MISSED_START}\b",
        "This report didn't start: the computer was off, asleep or too busy when it was due, or "
        "ReportFlow wasn't running.",
        "If you still need it, click Run on the job's card. So that reports come on time, leave "
        "the ReportFlow computer on and turn off sleep in its Windows power settings.",
        "schedule",
    ),
    _rule(
        r"configured identity is incorrect|0x8000401A|-2146959334",
        "Excel couldn't start because nobody was logged on to the server.",
        _DCOM + " Scheduled runs need it; nothing else changes.",
        "excelidentity",
    ),
    _rule(
        r"pid must be a positive integer",
        "Excel opened in another Windows session, so ReportFlow lost track of it.",
        "This version copes with it — run the job again. To stop it for good: " + _DCOM,
        "excelidentity",
    ),
    _rule(
        r"Excel startup access denied|0x80070005",
        "Windows didn't let the service account start Excel.",
        "Ask IT to allow the service account to launch Excel (dcomcnfg → Microsoft Excel "
        "Application → Properties → Security).",
        "troubleshooting",
    ),
    _rule(
        r"RPC server is unavailable|-2147023174|rejected by callee|-2147418111|-2147417848"
        r"|disconnected from its clients",
        "Excel stopped responding during the run.",
        "Run the job again. If it keeps happening, check nothing else uses Excel on the "
        "server at report time.",
        "troubleshooting",
    ),
    _rule(
        r"could not start Excel",
        "Excel didn't start.",
        "Run the job again. If it keeps failing, check Excel opens normally on the server for "
        "the service account. " + _EXPORT_LOGS,
        "troubleshooting",
    ),
    _rule(
        r"PI DataLink is required but Excel has switched it off",
        "PI DataLink is switched off in Excel for the service account, and this job needs it.",
        _FIX_PI,
        "pidatalink",
    ),
    _rule(
        r"PI DataLink is required but Windows has not trusted it",
        "Windows hasn't trusted PI DataLink for the service account, so it can't load.",
        _FIX_PI,
        "pidatalink",
    ),
    _rule(
        r"PI DataLink is required but did not connect",
        "PI DataLink didn't start, and this job needs it.",
        _FIX_PI + " " + _EXPORT_LOGS,
        "pidatalink-fails",
    ),
    _rule(
        r"error cells.*#NAME\?",
        "Some cells show #NAME? — an Excel add-in such as PI DataLink didn't load.",
        _FIX_PI,
        "pidatalink-fails",
    ),
    _rule(
        r"contain Excel error cells",
        "Some sheets have Excel error cells (#REF!, #DIV/0!…), and this job stops on them.",
        "Fix those formulas in the workbook, or untick “Fail the run if an included sheet has "
        "error cells” in Edit → Advanced.",
        "advanced",
    ),
    _rule(
        _SHEET + r" came out EMPTY",
        "Sheet “{sheet}” came out empty — its data source returned nothing.",
        "Open the workbook on the server as the service account and refresh it: the data "
        "connection (e.g. PI) must work for that account.",
        "pidatalink-fails",
    ),
    _rule(
        r"selected sheet\(s\) not found in workbook: \[(?P<sheets>[^\]]*)\]",
        "A sheet this job uses isn't in the workbook any more: {sheets}.",
        "Edit the job: untick the missing sheet, or tick its new name.",
        "jobs",
    ),
    _rule(
        r"workbook template not found: (?P<path>[^\n]+)",
        "The workbook isn't where the job expects it: {path}",
        "Check the file is still there and its network drive is reachable — or Edit the job "
        "and replace the workbook.",
        "jobs",
    ),
    _rule(
        r"could not read (?P<name>.+?) — it may be being saved or locked",
        "{name} was locked by another program, so it couldn't be read.",
        "Run the job again in a minute. If someone keeps it open for editing at report time, "
        "ask them to close it.",
        "runs",
    ),
    _rule(
        _SHEET + r" is protected, so its formulas can't be frozen",
        "Sheet “{sheet}” is protected, so its formulas couldn't be frozen to values.",
        "Unprotect the sheet in the workbook, or untick “Freeze formulas to values” on the "
        "job's Output tab.",
        "output",
    ),
    _rule(
        r"output path equals (?:the|an) input workbook",
        "The report would have overwritten its own workbook, so it wasn't saved.",
        "Edit the job → Output: choose another output folder or file name.",
        "output",
    ),
    _rule(
        r"output files have the same path",
        "Two of this job's report files would get the same name.",
        "Edit the job → Output: add {workbook} to the file name.",
        "output",
    ),
    _rule(
        r"Unable to set the Visible property|must contain at least one visible",
        "Excel wouldn't show or hide one of the sheets.",
        "Check the workbook isn't protected (Review → Protect Workbook) and that at least one "
        "emailed sheet stays visible.",
        "attachments",
    ),
    _rule(
        r"Excel attachment sheet selection failed",
        "The Excel attachment couldn't be made with just the chosen sheets.",
        "Run the job again. " + _EXPORT_LOGS,
        "attachments",
    ),
    _rule(
        r"every workbook failed",
        "None of this job's workbooks could be built.",
        "The technical log below says why for each one.",
        "jobs",
    ),
    _rule(
        r"worker executable not found",
        "ReportFlow's files are incomplete on this computer.",
        "Reinstall ReportFlow (run the installer again).",
        "updates",
    ),
    _rule(
        r"worker produced no result|launcher error",
        "ReportFlow's report builder stopped unexpectedly.",
        "Run the job again. " + _EXPORT_LOGS,
        "exportlogs",
    ),
    _rule(
        r"timed out",
        "The report took longer than its time limit.",
        _TIMEOUT_TODO,
        "advanced",
    ),
]

# Add-ins only an administrator can switch on, which reports never use: dropped from the
# plain view (still in the technical log).
_NOISE_ADDINS = re.compile(r"^(Microsoft\b|Inquire$|Analysis ToolPak|Solver)", re.IGNORECASE)

_WARNINGS: list[_Rule] = [
    _rule(
        r"add-in '(?P<name>[^']*PI[^']*)' did not connect: Excel has switched it off",
        "PI DataLink is switched off in Excel, so PI cells kept their last-saved values.",
        _FIX_PI,
        "pidatalink",
    ),
    _rule(
        r"add-in '(?P<name>[^']*PI[^']*)' did not connect: Windows has not trusted it",
        "Windows hasn't trusted PI DataLink, so PI cells kept their last-saved values.",
        _FIX_PI,
        "pidatalink",
    ),
    _rule(
        r"add-in '(?P<name>[^']*PI[^']*)' did not connect",
        "PI DataLink didn't start, so PI cells may show old values.",
        _FIX_PI,
        "pidatalink-fails",
    ),
    _rule(
        r"add-in '(?P<name>[^']+)' did not connect",
        "The Excel add-in “{name}” didn't start, so its data may not have refreshed.",
        "",
        "pidatalink",
    ),
    _rule(
        _SHEET + r": (?P<n>\d+) error cell\(s\) \((?P<kinds>[^)]*)\) — delivered",
        _cells,
        "Check those formulas in the workbook.",
        "advanced",
    ),
    _rule(
        _SHEET + r" has \d+ populated cells but the workbook opened with",
        "Sheet “{sheet}” may be incomplete — its data was still loading when time ran out.",
        "Raise “Wait for add-in data” in Edit → Advanced.",
        "advanced",
    ),
    _rule(
        r"data was still changing when the settle budget",
        "Data was still changing when ReportFlow stopped waiting, so the report may be incomplete.",
        "Raise “Wait for add-in data” in Edit → Advanced.",
        "advanced",
    ),
    _rule(
        r"(?P<name>[^:]+?) opened read-only",
        "{name} opened read-only — someone may have had it open, so live data may not have "
        "refreshed.",
        "Tick “Work on a private copy of each workbook” in Edit → Advanced, or ask whoever "
        "has it open to close it at report time.",
        "advanced",
    ),
    _rule(
        _SHEET + r": (?P<n>\d+) cell\(s\) could not be frozen",
        "{n} cells on “{sheet}” still hold formulas (a data table or array formula couldn't "
        "be frozen).",
        "Recipients without your data connections may see errors there.",
        "output",
    ),
    _rule(
        _SHEET + r": (?P<n>\d+) error cell\(s\) such as #SPILL! were frozen",
        "{n} cells on “{sheet}” showed errors and were sent as text.",
        "Check those formulas in the workbook.",
        "output",
    ),
    _rule(
        _SHEET + r" has no cell values, only .+ — sent anyway",
        "“{sheet}” shows its charts but not one value: its formulas gave nothing.",
        "Open the report and check that the charts are right. If this page is meant to look like "
        "that, untick “Fail the run if an included sheet comes out empty” on the Advanced tab.",
        "advanced",
    ),
    _rule(
        r"chart tab (?P<q>['\"])(?P<sheet>.+?)(?P=q) has no data",
        "The chart “{sheet}” is empty: the sheet it reads from has no values.",
        "Open the report and check that chart. If it should show something, open the workbook on "
        "the server and look at the sheet it reads from.",
        "advanced",
    ),
    _rule(
        r"chart tab (?P<q>['\"])(?P<sheet>.+?)(?P=q) reads from sheet "
        r"(?P<p>['\"])(?P<source>.+?)(?P=p), which is not in the saved",
        "The chart “{sheet}” is broken in the Excel file in the output folder: the sheet it "
        "reads from, “{source}”, isn't in that file.",
        "PDFs are fine. To repair the Excel file too, edit the job: General tab → “Sheets not "
        "used” → “Keep them, hidden”.",
        "attachments",
    ),
    _rule(
        r"chart tab (?P<q>['\"])(?P<sheet>.+?)(?P=q) reads from sheet "
        r"(?P<p>['\"])(?P<source>.+?)(?P=p), which is not in the emailed",
        "The chart “{sheet}” is broken in the emailed Excel file: the sheet it reads from, "
        "“{source}”, isn't in that file.",
        "Edit the job: tick “Email as Excel” and “Hide in Excel” for that sheet too (recipients "
        "can unhide it), or send the chart as PDF only.",
        "attachments",
    ),
    _rule(
        r"tab (?P<q>['\"])(?P<sheet>.+?)(?P=q) is not ticked but could not be removed",
        "“{sheet}” isn't ticked, but Excel couldn't take it out of the emailed Excel file.",
        "Unprotect the workbook (Review → Protect Workbook) — or tick it if it should be there.",
        "attachments",
    ),
    _rule(
        r"workbook '(?P<name>[^']+)' failed — not attached",
        "{name} couldn't be built, so it was left out of the email.",
        "",
        "jobs",
    ),
    _rule(
        r"job “(?P<other>.+?)” was making “(?P<file>.+?)” at the same time — this run used "
        r"“(?P<new>.+?)”(?P<more>(?: \(and \d+ more\))?) instead",
        "“{other}” was making a file with the same name at the same time, so this run named its "
        "report “{new}”{more}.",
        "To keep the two jobs' files apart, edit one of them → Output and add {job} to the "
        "Filename.",
        "output",
    ),
    _rule(
        r"the mail server refused (?P<who>.+?) — the email reached (?P<n>\d+) of (?P<total>\d+)",
        "The mail server refused {who}, so only {n} of {total} people got the email.",
        "Check the address on the job's Email tab, or in Settings → Email groups. If they need "
        "this report now, forward it to them.",
        "email",
    ),
    _rule(
        r"email template not found",
        "The job's email template file is missing, so the default template was used.",
        "Edit the job → Email → Edit email template… and pick it again.",
        "template",
    ),
    _rule(
        r"switched (?:it )?back on before this run|ReportFlow switched it back on",
        "Excel had switched PI DataLink off; ReportFlow switched it back on before the run.",
        "Nothing to do — this is what “Fix automatically before each run” is for.",
        "pidatalink",
    ),
    _rule(
        r"ReportFlow trusted it before this run",
        "Windows hadn't trusted PI DataLink; ReportFlow trusted it before the run.",
        "Nothing to do.",
        "pidatalink",
    ),
    _rule(
        r"Could not fix PI DataLink automatically",
        "ReportFlow couldn't fix PI DataLink automatically before the run.",
        "Open Settings → Service account → Fix PI DataLink.",
        "pidatalink",
    ),
]


def _first_line(text: str) -> str:
    return (text or "").strip().splitlines()[0].strip() if (text or "").strip() else ""


def failure(error: str, *, step: str | None = None) -> Plain:
    """Why a run failed, plainly. ``step``: the step it was on (for unknown text)."""
    for rule in _FAILURES:
        plain = rule.apply(error or "", "error")
        if plain is not None:
            prefix = _workbook_prefix(error)
            if prefix and prefix not in plain.headline:
                plain = replace(plain, headline=f"{prefix}: {plain.headline}")
            return plain
    while_ = f" while {_lower_first(step)}" if step else ""
    return Plain(
        f"ReportFlow stopped{while_}.",
        "The technical log below has the details. " + _EXPORT_LOGS,
        "logs",
        "error",
        detail=_first_line(error),
    )


def warning(text: str) -> Plain | None:
    """A run warning, plainly — None for noise only an administrator could act on."""
    noise = re.search(r"add-in '(?P<name>[^']+)' did not connect", text or "")
    if noise and _NOISE_ADDINS.search(noise.group("name")):
        return None
    for rule in _WARNINGS:
        plain = rule.apply(text or "", "warning")
        if plain is not None:
            prefix = _workbook_prefix(text)
            if prefix and prefix not in plain.headline:
                plain = replace(plain, headline=f"{prefix}: {plain.headline}")
            return plain
    return Plain(_first_line(text), tone="warning")


def warnings(texts: Iterable[str]) -> list[Plain]:
    """Plain warnings, noise dropped, each said once."""
    seen: set[str] = set()
    out: list[Plain] = []
    for text in texts:
        plain = warning(text)
        if plain is not None and plain.headline not in seen:
            seen.add(plain.headline)
            out.append(plain)
    return out


def split_notes(note: str) -> list[str]:
    """The warnings in a step's note, which holds them joined with "; " — and some have one
    inside ("… is broken there; tick that sheet too"). A piece no rule knows belongs to the
    warning before it."""
    parts: list[str] = []
    for piece in note.split("; "):
        known = any(rule.apply(piece, "warning") for rule in _WARNINGS)
        if known or not parts:
            parts.append(piece)
        else:
            parts[-1] += f"; {piece}"
    return parts


_WORKBOOK_PREFIX = re.compile(r"^(?P<file>[^:\n'\"]+\.xls[xmb]?): ", re.IGNORECASE)


def _workbook_prefix(text: str) -> str:
    match = _WORKBOOK_PREFIX.match(text or "")
    return match.group("file") if match else ""


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text and not text[:2].isupper() else text


# -- email --------------------------------------------------------------------------------


def email(note: str | None) -> Plain | None:
    """The run's email outcome, plainly (None when nothing was recorded)."""
    note = (note or "").strip()
    if not note:
        return None
    sent = re.match(r"sent to (?P<n>\d+)(?: of (?P<total>\d+))? (?P<kind>test|production)", note)
    if sent:
        n = int(sent.group("n"))
        people = f"{n} {'person' if n == 1 else 'people'}"
        testing = sent.group("kind") == "test"
        if sent.group("total"):  # 0.17.1: the mail server refused the others
            reached = f"Emailed to {n} of {sent.group('total')} people"
            why = f"mail server refused {_refused(note)}."
            if testing:
                reached += " — the job's Test recipients (it is in Testing). The "
            else:
                reached += " — the "
            return Plain(reached + why, tone="warning", help="email")
        if testing:
            return Plain(
                f"Emailed to {people} — the job's Test recipients (it is in Testing).",
                tone="success",
                help="email",
            )
        return Plain(f"Emailed to {people}.", tone="success", help="email")
    if note.startswith("failed") and "may have been sent" in note:  # sender.MaybeSentError
        return Plain(
            "The mail server didn't confirm the email in time, so it may or may not have arrived.",
            "Ask one of the recipients before you run the job again: they could get it twice.",
            "emailalerts",
            "error",
        )
    if note.startswith("failed"):
        return Plain(
            f"The email couldn't be sent: {_smtp_reason(note)}",
            "Check Settings → Email and use Send test there, then run the job again.",
            "emailalerts",
            "error",
        )
    known: dict[str, tuple[str, Tone]] = {
        "not sent — build only": ("Not emailed — this was a Build only run.", "info"),
        "not sent — run did not succeed": ("Not emailed — the report wasn't built.", "info"),
        "not sent — stopped": ("Not emailed — the run was stopped.", "info"),
        "not sent — interrupted": ("Not emailed — the run was interrupted.", "info"),
        "not sent — no attachments selected": (
            "Not emailed — nothing is ticked to attach (Email as Excel or PDF).",
            "warning",
        ),
    }
    if note in known:
        text, tone = known[note]
        return Plain(text, tone=tone, help="attachments" if "attach" in text else "email")
    return Plain(note[:1].upper() + note[1:], tone="info")


def _refused(note: str) -> str:
    """The addresses in "… — refused: a@corp.example.com (550 …), b@… (550 …) and 3 more"."""
    text = note.partition(" — refused: ")[2]
    names = re.findall(r"(?:^|\), )(\S+@\S+) \(", text)
    more = re.search(r"\)( and \d+ more)$", text)
    return ", ".join(names) + (more.group(1) if more else "") if names else "the others"


def _smtp_reason(note: str) -> str:
    text = note.lower()
    if "535" in text or "authentication" in text or "username and password" in text:
        return "the mail server refused the sign-in."
    if "getaddrinfo" in text or "name or service" in text or "nodename" in text:
        return "the mail server's name couldn't be found."
    if "timed out" in text or "10060" in text or "refused" in text and "recipient" not in text:
        return "the mail server couldn't be reached."
    if "recipient" in text or "550" in text or "553" in text:
        return "the mail server refused a recipient address."
    if "certificate" in text or "ssl" in text or "tls" in text:
        return "the secure connection to the mail server failed."
    return _first_line(note.removeprefix("failed:").strip()) or "unknown reason."


# -- the whole run --------------------------------------------------------------------------


def _get(run: Mapping[str, Any] | Any, key: str, default: Any = None) -> Any:
    if isinstance(run, Mapping):
        return run.get(key, default)
    value = getattr(run, key, default)
    return value.value if hasattr(value, "value") and key in ("status", "trigger") else value


# Steps the service adds after the run is over (core/email/alerts.py) — never "where it
# stopped".
ALERT_STEP = "Emailing a failure alert"
RECOVERY_STEP = "Emailing “working again”"


def last_step(run: Mapping[str, Any] | Any) -> str | None:
    for step in reversed(_get(run, "steps") or []):
        text = str(step.get("text") if isinstance(step, Mapping) else step.text)
        if not text.startswith((ALERT_STEP, RECOVERY_STEP)):
            return text
    return None


def never_started(run: Mapping[str, Any] | Any) -> bool:
    """A scheduled start that didn't happen: no steps and no log, and nothing is wrong with
    that."""
    return str(_get(run, "error_summary") or "").startswith(MISSED_START)


def run(run: Mapping[str, Any] | Any) -> Plain:
    """The one-line story of a run — its history card's headline and what to do."""
    status = str(_get(run, "status") or "")
    error = str(_get(run, "error_summary") or "")
    note = _get(run, "email_note")
    count = len(warnings(_get(run, "warnings") or []))
    if status == "running":
        step = last_step(run)
        said = f"Running — {_lower_first(step)}." if step else "Waiting to start."
        return Plain(said, tone="info")
    if status == "success":
        mail = email(note)
        things = f", with {count} thing{'' if count == 1 else 's'} to check" if count else ""
        tone: Tone = "warning" if count else "success"
        if mail is not None and mail.tone == "error":
            said = f"The report was built, but the email failed{things}."
            return Plain(said, mail.todo, mail.help, "error")
        if mail is not None and mail.headline.startswith("Emailed to "):
            people = re.match(
                r"Emailed to (?P<who>(?:\d+ of )?\d+ (?:person|people))", mail.headline
            )
            to = people.group("who") if people else "its recipients"
            test = " (Test recipients)" if "Test recipients" in mail.headline else ""
            tone = "warning" if count else mail.tone
            return Plain(f"Built and emailed to {to}{test}{things}.", tone=tone)
        if note == "not sent — no attachments selected":
            said = "Built, but not emailed — nothing is ticked to attach."
            return Plain(said, "", "attachments", "warning")
        built = "Built — not emailed (Build only)" if note == "not sent — build only" else "Built"
        return Plain(f"{built}{things}.", tone=tone)
    if status == "stopped":
        who = re.match(r"Stopped by (?P<who>.+?) at (?P<at>\d{1,2}:\d{2})", error)
        said = f"Stopped by {who.group('who')} at {who.group('at')}." if who else "Stopped."
        todo = (
            "The report was built but not emailed — run it again to send it."
            if "built but not emailed" in error
            else ""
        )
        return Plain(said, todo, "stop", "info")
    if status == "interrupted":
        was_built = "after this report was built" in error
        return Plain(
            "The ReportFlow service stopped or restarted during this run"
            + (", after the report was built but before it was emailed." if was_built else "."),
            "Nothing was emailed — run the job again.",
            "stop",
            "error",
        )
    if status == "timed_out":
        limit = re.search(r"timed out after (?P<limit>[^(]+?) \(", error)
        at = re.search(r"Last step: (?P<step>[^.]+)\.", error)
        head = "The report took longer than its time limit"
        if limit:
            head += f" ({limit.group('limit')})"
        head += f", while {_lower_first(at.group('step'))}." if at else "."
        return Plain(head, _TIMEOUT_TODO, "advanced", "error")
    return failure(error, step=last_step(run))


_ODD_RUNS: set[str] = set()  # the runs run_or_raw logged: the dashboard asks every 4 s


def run_or_raw(record: Mapping[str, Any] | Any) -> Plain:
    """:func:`run` for lists and alerts. Should the catalogue trip over one run, that run
    shows the first line of its own technical text — it never takes the others with it."""
    try:
        return run(record)
    except Exception as e:  # noqa: BLE001 — whatever it was, every other run must still show
        run_id = str(_get(record, "run_id"))
        if run_id not in _ODD_RUNS:
            _ODD_RUNS.add(run_id)
            logger.opt(exception=e).error("Could not put run {} into plain words", run_id)
    status = str(_get(record, "status") or "")
    texts = [_get(record, "error_summary"), *(_get(record, "warnings") or [])]
    raw = next((line for line in (_first_line(str(t or "")) for t in texts) if line), "")
    tone: Tone = "error"
    if status in ("success", "running", "stopped"):
        tone = "warning" if status == "success" else "info"
    return Plain(raw or f"{status.replace('_', ' ').capitalize()}.", tone=tone, help="logs")


# -- steps -----------------------------------------------------------------------------------

# Steps that repeat per sheet fold into one line in the history.
_FOLDS = [
    (re.compile(r"^Freezing values on '.+'$"), "Freezing values on {n} sheets"),
    (re.compile(r"^Exporting PDF of '.+'$"), "Making {n} PDFs"),
]

# Done steps read in the past tense: "Refreshed data · 2m 10s".
_PAST = [
    ("Starting Excel", "Started Excel"),
    ("Checking PI DataLink", "Checked PI DataLink"),
    ("Copying ", "Copied "),
    ("Opening ", "Opened "),
    ("Refreshing data", "Refreshed data"),
    ("Waiting for add-in data", "Waited for add-in data"),
    ("Checking for error cells", "Checked for error cells"),
    ("Freezing values on ", "Froze values on "),
    ("Exporting PDF of ", "Made the PDF of "),
    ("Removing the sheets not included", "Removed the sheets not used"),
    ("Saving ", "Saved "),
    ("Making ", "Made "),
    ("Emailing ", "Emailed "),
    ("Waiting: ", "Waited: "),
]


def step_label(text: str, state: str) -> str:
    """A step as the history shows it — past tense once it is done."""
    if state in ("ok", "warning"):
        for now, past in _PAST:
            if text.startswith(now):
                return past + text[len(now) :]
    return text


def fold_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold runs of per-sheet steps into one ("Froze values on 40 sheets"). Dicts in the
    :class:`~reportflow.core.ipc.RunStep` shape; the worst state of a fold wins."""
    rank = {"ok": 0, "running": 1, "warning": 2, "stopped": 3, "failed": 4}
    out: list[dict[str, Any]] = []
    for step in steps:
        text = str(step.get("text", ""))
        fold = next((f for f in _FOLDS if f[0].match(text)), None)
        prev = out[-1] if out else None
        if fold is not None and prev is not None and prev.get("_fold") is fold:
            prev["count"] = int(prev.get("count", 1)) + int(step.get("count", 1))
            prev["ended"] = step.get("ended")
            if rank.get(step.get("state", "ok"), 0) > rank.get(prev.get("state", "ok"), 0):
                prev["state"] = step.get("state")
            notes = [n for n in (prev.get("note"), step.get("note")) if n]
            prev["note"] = "; ".join(dict.fromkeys(notes))
            prev["_texts"].append(text)
            continue
        item = dict(step)
        if fold is not None:
            item["_fold"] = fold
            item["_texts"] = [text]
        out.append(item)
    for item in out:
        fold = item.pop("_fold", None)
        texts = item.pop("_texts", None)
        if fold is not None and texts is not None and len(texts) > 1:
            template = fold[1]
            item["text"] = template.format(n=len(texts))
    return out


def step_seconds(step: Mapping[str, Any]) -> float | None:
    try:
        started = datetime.fromisoformat(str(step.get("started")))
        ended = datetime.fromisoformat(str(step.get("ended")))
    except (TypeError, ValueError):
        return None
    return max(0.0, (ended - started).total_seconds())
