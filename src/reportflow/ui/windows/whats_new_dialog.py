"""Help → What's new: the user-facing notes in ``ui/help/whats_new.md`` (0.16).

Written by hand for people who use the app — New / Fixed per version, newest first — and
bundled with it (CHANGELOG.md is regenerated after each build, so a bundled copy of it would
always be one release behind). A test keeps its newest entry in step with pyproject.toml.

The window also opens once by itself the first time a new version runs (see
:func:`should_show_after_update`), then with a list of the jobs to check when the update moved
their days (:func:`weekday_note`).
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QTextBrowser, QVBoxLayout, QWidget

from reportflow import __about__ as about
from reportflow.core import cron as cron_rules
from reportflow.ui.feedback import recall, remember, restore_geometry, save_geometry
from reportflow.ui.kit import Button
from reportflow.ui.windows.help_dialog import style_document

NOTES_PATH = Path(__file__).resolve().parents[1] / "help" / "whats_new.md"
SEEN_KEY = "whats_new/seen"
_VERSION_HEADING = re.compile(r"^## (\d+(?:\.\d+)*)\s*$", re.MULTILINE)
_MARKDOWN = re.compile(f"[{re.escape(string.punctuation)}]")


def base_version(version: str) -> str:
    """``0.16.0`` for ``0.16.0``, ``0.16.0-beta`` or ``0.16.0b0``."""
    match = re.match(r"\d+(?:\.\d+)*", version)
    return match.group(0) if match else version


def note_versions(markdown: str) -> list[str]:
    """The versions the notes cover, newest first."""
    return _VERSION_HEADING.findall(markdown)


def load_notes(path: Path = NOTES_PATH, *, installed: str = about.VERSION) -> str:
    """The notes, with the installed version's heading marked."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "# What's new\n\nThe release notes are missing from this installation."
    base = base_version(installed)
    beta = " (beta)" if installed != base and not installed.startswith(base + "+") else ""
    return re.sub(
        rf"^## {re.escape(base)}\s*$",
        f"## {base} — this version{beta}",
        text,
        count=1,
        flags=re.MULTILINE,
    )


def should_show_after_update(*, installed: str = about.VERSION, has_jobs: bool) -> bool:
    """Open What's new once for each new version. A fresh install (nothing seen before, no
    jobs yet) just records the version — there is nothing "new" to someone just starting."""
    base = base_version(installed)
    seen = recall(SEEN_KEY)
    if seen == base:
        return False
    remember(SEEN_KEY, base)
    return bool(seen) or has_jobs


def weekday_note(jobs: Iterable[dict[str, Any]], *, seen: object) -> str:
    """What to check in the custom schedules, for the first look after an update from ``seen``
    (None = before 0.16); "" when there is nothing. 0.17.1 moved the weekday numbers to their
    usual meaning, and a job whose numbers had been set to fit the old one changes its days
    without any other sign. And a rule that can't be right ("MON-") was guessed at before: now
    it is skipped until someone corrects it."""
    if seen and [int(n) for n in re.findall(r"\d+", base_version(str(seen)))] >= [0, 17, 1]:
        return ""
    found, skipped = [], []
    for job in jobs:
        name = _MARKDOWN.sub(r"\\\g<0>", " ".join(str(job.get("name", "")).split()))  # as typed
        for cron in job.get("schedule_crons") or []:
            if days := cron_rules.numbered_days(cron):
                found.append(f"- **{name}**: {days} (`{cron}`)")
        for problem in job.get("schedule_problems") or []:
            skipped.append(f"- **{name}**: " + _MARKDOWN.sub(r"\\\g<0>", str(problem)))
    note = []
    if skipped:
        note += [
            "## These schedules don't run\n",
            "ReportFlow now skips a custom schedule it can't read, where it used to guess. Edit "
            "the job and correct it on the Schedule tab:\n",
            *skipped,
            "",
        ]
    if found:
        note += [
            "## Check the days of these jobs\n",
            "Weekday numbers in a custom schedule now mean what they mean everywhere else: 0 or 7 "
            "is Sunday, 1 is Monday. Up to ReportFlow 0.17.0, 0 was Monday, so every number was a "
            "day later. These jobs use numbers and now run on:\n",
            *found,
            "\nNot the days you want? Edit the job and write them as names on the Schedule tab, "
            "for example `0 6 * * MON-FRI`.\n",
        ]
    return "\n".join(note)


class WhatsNewDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, *, note: str = "") -> None:
        """``note`` (Markdown) goes between the title and the newest version."""
        super().__init__(parent)
        self.setWindowTitle(f"What's new in {about.NAME}")
        self.resize(760, 680)
        self.setMinimumSize(520, 420)

        self.browser = QTextBrowser()
        self.browser.setObjectName("helpBrowser")  # the Help guide's look
        self.browser.setOpenExternalLinks(True)
        title, *versions = load_notes().split("\n## ")
        self.browser.setMarkdown("\n## ".join([f"{title}\n{note}" if note else title, *versions]))
        doc = self.browser.document()
        doc.setDocumentMargin(24)
        style_document(doc)

        # No Close button: the title bar has one, and Esc closes it.
        changelog = Button("Full changelog on GitHub")
        changelog.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(f"{about.REPO_URL}/blob/main/CHANGELOG.md"))
        )
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(changelog)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self.browser, 1)
        layout.addLayout(actions)
        restore_geometry(self, "whats_new")

    def done(self, result: int) -> None:
        save_geometry(self, "whats_new")
        super().done(result)
